import AppKit
import OSLog

/// The notch owns the overlay window that can cover a desktop click target.
/// Delivery asks it to get out of the way while a claimed action runs.
@MainActor
protocol DesktopPanelYielding: AnyObject {
    func yieldForDesktop(targets: [CGPoint], body: @escaping @MainActor () async -> Void) async
}

extension ResidentApproval {
    var isDesktopAction: Bool {
        operation == "tool.resident_desktop_press" || operation == "tool.resident_desktop_run"
    }

    @MainActor
    var missingDesktopPermission: DesktopPermission? {
        guard isDesktopAction else { return nil }
        return missingDesktopPermission(
            accessibility: FocusedControl.isAuthorized,
            screenRecording: ScreenCapture.isAuthorized
        )
    }
}

extension ResidentApproval.DesktopPermission {
    @MainActor
    func request() {
        switch self {
        case .accessibility: FocusedControl.requestPermission()
        case .screenRecording: ScreenCapture.requestPermission()
        }
    }
}

extension DesktopPressRequest {
    /// Weak so the panel controller remains the only owner of shell state.
    @MainActor static weak var panelYielder: DesktopPanelYielding?

    @MainActor
    static func deliver(_ requests: [Self], using gateway: GatewayClient) async {
        guard !DesktopInput.delivering else { return }
        DesktopInput.delivering = true
        defer { DesktopInput.delivering = false }

        let targets = requests.flatMap { request -> [CGPoint] in
            (request.steps ?? []).compactMap { step in
                guard let x = step.x, let y = step.y else { return nil }
                return CGPoint(x: x, y: y)
            }
        }
        let body: @MainActor () async -> Void = {
            await deliverClaimed(requests, using: gateway)
        }
        if let panelYielder {
            await panelYielder.yieldForDesktop(targets: targets, body: body)
        } else {
            await body()
        }
    }

    @MainActor
    private static func deliverClaimed(_ requests: [Self], using gateway: GatewayClient) async {
        let logger = Logger(subsystem: "com.machina.notch", category: "DesktopControl")
        if let sequence = requests.first(where: { $0.steps != nil }), let steps = sequence.steps {
            do {
                guard let token = try await gateway.claimDesktopPress(sequence.id) else { return }
                let result = await DesktopInput.run(steps, in: sequence.bundle) {
                    try await gateway.desktopActionIsActive(sequence.id, token: token)
                }
                try await gateway.finishDesktopPress(
                    sequence.id, token: token, outcome: result.outcome,
                    stepsDone: result.count, observation: result.observation
                )
                logger.info("Desktop sequence receipt \(sequence.id, privacy: .public) outcome \(result.outcome, privacy: .public), steps \(result.count)")
            } catch {
                logger.warning("Desktop sequence receipt \(sequence.id, privacy: .public) did not complete")
            }
            return
        }
        guard let app = NSWorkspace.shared.frontmostApplication,
              let bundle = app.bundleIdentifier else { return }
        let candidates = requests.filter { $0.bundle == bundle }
        guard !candidates.isEmpty else { return }
        let canPress = FocusedControl.isAuthorized
        let current = canPress ? try? FocusedControl.capture(in: app) : nil
        guard let request = candidates.first(where: { !canPress || $0.label == current?.label }) else { return }

        let started = ProcessInfo.processInfo.systemUptime
        do {
            guard let token = try await gateway.claimDesktopPress(request.id) else { return }
            let outcome: String
            if try await !gateway.desktopActionIsActive(request.id, token: token) {
                outcome = "changed"
            } else if !FocusedControl.isAuthorized {
                outcome = "permission"
            } else if ProcessInfo.processInfo.systemUptime - started >= 2 {
                outcome = "changed"
            } else {
                do {
                    guard let current else { throw FocusedControl.ControlError.changed }
                    try current.press(whileFrontmost: true)
                    outcome = "pressed"
                } catch FocusedControl.ControlError.changed {
                    outcome = "changed"
                } catch FocusedControl.ControlError.permissionRequired {
                    outcome = "permission"
                } catch {
                    outcome = "unknown"
                }
            }
            try await gateway.finishDesktopPress(request.id, token: token, outcome: outcome)
            logger.info("Desktop receipt \(request.id, privacy: .public) outcome \(outcome, privacy: .public)")
        } catch {
            logger.warning("Desktop receipt \(request.id, privacy: .public) did not complete")
        }
    }
}
