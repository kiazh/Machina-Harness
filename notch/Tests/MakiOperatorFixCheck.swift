import Foundation

/// Source-level guards for the four operator fixes. The runtime pieces cannot
/// be exercised by the Foundation-only native check, but these assertions stop
/// a later refactor from silently dropping a routing path or a real-time
/// animation while the geometry and binding checks still pass.
enum MakiOperatorFixCheck {
    static func run() {
        let root = URL(
            fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true
        ).appendingPathComponent("Sources/MachinaNotch", isDirectory: true)

        func source(_ name: String) -> String {
            guard let text = try? String(contentsOf: root.appendingPathComponent(name), encoding: .utf8) else {
                preconditionFailure("Could not read \(name) from \(root.path)")
            }
            return text
        }

        let shortcut = source("GlobalVoiceShortcut.swift")
        for marker in [
            "addLocalMonitorForEvents",
            "addGlobalMonitorForEvents",
            "CGEvent.tapCreate",
            "AXIsProcessTrusted()",
            "appendRouteNote",
            "global NSEvent monitor",
            "handleExternal(pressed:",
            "GlobalVoiceShortcut.shared.handleExternal"
        ] {
            precondition(shortcut.contains(marker), "Shortcut routing lost \(marker)")
        }

        let look = source("MakiLook.swift")
        for marker in [
            "MakiHoverCoordinator",
            "MakiAsciiWave",
            "TimelineView(.animation(minimumInterval: 1 / 12",
            "MakiWaveField.density",
            "SoundPlayer.shared.play(.wake)",
            "SoundPlayer.shared.play(.happy)"
        ] {
            precondition(look.contains(marker), "Mascot/wave/hover implementation lost \(marker)")
        }

        let field = source("MakiWaveField.swift")
        for marker in ["let phase = time * 0.34", "let breathe = 1 + 0.07"] {
            precondition(field.contains(marker), "Wave field lost travelling phase or breathing")
        }

        let home = source("MakiHomeView.swift")
        precondition(home.contains("MakiAsciiWave("), "Hero must use the animated character wave")

        let panel = source("NotchPanelController.swift")
        precondition(panel.contains("[.scrollWheel]"), "Scroll must clear row highlights")
        precondition(panel.contains("MakiHoverCoordinator.shared.reset()"), "Expand/collapse must clear hover")

        let view = source("NotchView.swift")
        precondition(
            view.contains("MakiHoverCoordinator.shared.reset()"),
            "Page changes must clear exclusive hover"
        )

        // Two real-time frames must differ; the reduced-motion frame must be
        // stable. This is the same generator the canvas draws.
        let first = MakiWaveField.frame(time: 100, base: 0.20)
        let second = MakiWaveField.frame(time: 100.5, base: 0.20)
        let frozen = MakiWaveField.frame(time: 0, base: 0.20)
        let frozenAgain = MakiWaveField.frame(time: 0, base: 0.20)
        precondition(first != second, "ASCII wave frames must travel with real time")
        precondition(frozen == frozenAgain, "Reduced-motion wave must stay one honest frame")
        precondition(
            first.unicodeScalars.allSatisfy {
                $0 == "\n" || MakiWaveField.ramp.contains(Character($0))
            },
            "Wave must stay monochrome ASCII in the approved ramp"
        )
        print("Wave frame A (t=100):")
        print(first)
        print("Wave frame B (t=100.5):")
        print(second)
        print("Shortcut routing, exclusive hover, animated wave and wake reaction passed.")
    }
}
