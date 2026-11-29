import Foundation
import OSLog

/// Starts the local HTTP gateway when the notch is opened and no gateway is
/// listening. The notch is a client; this only ensures the brain is running.
@MainActor
final class GatewayLauncher {
    static let shared = GatewayLauncher()

    private var process: Process?
    private var checkingHealth = false
    private var nextCheck: TimeInterval = 0
    private var restartDelay: TimeInterval = 5
    private let base = GatewayClient.installedURL.appendingPathComponent("health")
    private let logger = Logger(subsystem: "com.machina.notch", category: "gateway-launch")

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
        let configured = (
            ProcessInfo.processInfo.environment["MACHINA_HOME"] ?? GatewayClient.setupPath("MachinaHome") ?? ""
        ) as NSString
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
        struct Health: Decodable { let status: String; let version: String }
        var request = URLRequest(url: base)
        request.timeoutInterval = 1.5
        do {
            let (data, response) = try await LocalGatewayHTTP.session.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let health = try? JSONDecoder().decode(Health.self, from: data) else { return false }
            return health.status == "ok" && !health.version.isEmpty
        } catch {
            return false
        }
    }

    private func start() {
        guard process == nil || process?.isRunning == false else { return }
        let bundleRoot = Bundle.main.bundleURL.deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        let checkout = FileManager.default.fileExists(atPath: bundleRoot.appendingPathComponent("notch/Package.swift").path)
            ? bundleRoot : nil
        let paths: [String] = [
            GatewayClient.setupPath("MachinaLauncher"),
            checkout?.appendingPathComponent(".venv/bin/machina").path,
            NSHomeDirectory() + "/.local/bin/machina",
            "/opt/homebrew/bin/machina",
            "/usr/local/bin/machina",
        ].compactMap { $0 }
        guard let executable = paths.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            logger.error("Machina executable was not found")
            return
        }
        let task = Process()
        task.executableURL = URL(fileURLWithPath: executable)
        var environment = ProcessInfo.processInfo.environment
        let setupSettings = [
            "MachinaHome": "MACHINA_HOME",
            "MachinaEnvFile": "MACHINA_ENV_FILE",
            "MachinaTokenFile": "MACHINA_NOTCH_TOKEN_FILE",
        ]
        for (key, variable) in setupSettings {
            if let value = GatewayClient.setupPath(key), environment[variable] == nil {
                environment[variable] = value
            }
        }
        task.environment = environment
        let envDirectory = GatewayClient.setupPath("MachinaEnvFile").map {
            URL(fileURLWithPath: $0).deletingLastPathComponent()
        }
        task.currentDirectoryURL = checkout ?? envDirectory
        task.arguments = ["service", "start", "--port", "8000"]
        task.standardOutput = FileHandle.nullDevice
        task.standardError = FileHandle.nullDevice
        let logger = self.logger
        task.terminationHandler = { process in
            logger.log("Gateway launcher exited with status \(process.terminationStatus)")
        }
        do {
            try task.run()
            process = task
        } catch {
            logger.error("Could not start the Machina service")
            process = nil
        }
    }
}
