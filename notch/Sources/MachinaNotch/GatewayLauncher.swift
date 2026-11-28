import Foundation

/// Starts the local HTTP gateway when the notch is opened and no gateway is
/// listening. The notch is a client; this only ensures the brain is running.
@MainActor
final class GatewayLauncher {
    static let shared = GatewayLauncher()

    private var process: Process?
    private var checkingHealth = false
    private var nextCheck: TimeInterval = 0
    private var restartDelay: TimeInterval = 5
    private let base = URL(string: "http://127.0.0.1:8000/health")!

    func ensureRunning(recoveringManagedService: Bool = false) {
        guard !checkingHealth, ProcessInfo.processInfo.systemUptime >= nextCheck else { return }
        checkingHealth = true
        Task { @MainActor in
            defer { checkingHealth = false }
            if await reachable() {
                didConnect()
                // The HTTP server can be healthy while a client has an
                // expired token. Avoid probing it on every failed RPC.
                nextCheck = ProcessInfo.processInfo.systemUptime + 15
                return
            }
            if recoveringManagedService && !managedServiceShouldRecover() {
                nextCheck = ProcessInfo.processInfo.systemUptime + 15
                return
            }
            nextCheck = ProcessInfo.processInfo.systemUptime + restartDelay
            restartDelay = min(120, restartDelay * 2)
            start()
        }
    }

    func didConnect() {
        restartDelay = 5
        nextCheck = 0
    }

    private func managedServiceShouldRecover() -> Bool {
        let configured = (ProcessInfo.processInfo.environment["MACHINA_HOME"] ?? "") as NSString
        let home = configured.expandingTildeInPath
        let directory = home.hasPrefix("/")
            ? URL(fileURLWithPath: home)
            : FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".machina")
        let metadata = directory.appendingPathComponent("run/service.json")
        guard let bytes = try? Data(contentsOf: metadata),
              let record = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any],
              let port = record["port"] as? Int, port == base.port,
              let pid = record["pid"] as? Int, pid > 0 else { return false }
        return record["stopping"] as? Bool != true
    }

    func reachable() async -> Bool {
        var request = URLRequest(url: base)
        request.timeoutInterval = 1.5
        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            return (response as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    private func start() {
        guard process == nil || process?.isRunning == false else { return }
        let paths = [
            NSHomeDirectory() + "/.local/bin/machina",
            "/opt/homebrew/bin/machina",
            "/usr/local/bin/machina",
            FileManager.default.currentDirectoryPath + "/.venv/bin/machina",
        ]
        guard let executable = paths.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            return
        }
        let task = Process()
        task.executableURL = URL(fileURLWithPath: executable)
        task.arguments = ["service", "start", "--port", "8000"]
        task.standardOutput = FileHandle.nullDevice
        task.standardError = FileHandle.nullDevice
        do {
            try task.run()
            process = task
        } catch {
            process = nil
        }
    }
}
