import Foundation

/// Source-level guards for the final operator polish. The runtime UI and
/// gateway cannot run in this Foundation-only check, so these assertions stop a
/// later refactor from silently dropping the dictation hit region, the
/// transcript-only clear path, or the measured-performance affordances.
enum NotchPolishCheck {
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

        let panel = source("NotchPanelController.swift")
        for marker in [
            "let voiceSurface = !expanded && VoiceInput.shared.isSurfaceVisible",
            "let wideCompact = glance || voiceSurface",
            "glance: wideCompact",
            "} else if voiceSurface {",
            "VoiceInput.shared.isSurfaceVisible",
            "VoiceInput.shared.surfaceChanges",
        ] {
            precondition(panel.contains(marker), "Dictation hit region lost \(marker)")
        }

        let voice = source("VoiceInput.swift")
        for marker in [
            "func dismissSurface()",
            "finalization?.cancel()",
            "isFinalizing = false",
            "recognitionID = UUID()",
            "finalDelivered = true",
        ] {
            precondition(voice.contains(marker), "Reliable dictation dismissal lost \(marker)")
        }

        let client = source("GatewayClient.swift")
        precondition(
            client.contains("resident.chat.clear"),
            "Talk clear must call the local transcript-only RPC"
        )

        let model = source("NotchModel.swift")
        for marker in [
            "func requestClearChat()",
            "func clearChat()",
            "messages.removeAll()",
            "restoredConversationFor = sessionId",
            "Memories, projects, Work and Maki’s self-model stay.",
        ] {
            precondition(model.contains(marker), "Clear chat model path lost \(marker)")
        }

        let home = source("MakiHomeView.swift")
        for marker in [
            "Clear chat",
            "model.requestClearChat()",
            "title: \"Talk\"",
            "MakiNowPlayingWidget",
            "MakiSuggestedTasksWidget",
            "MakiCalendarWidget",
            "MakiNowPlayingArtwork",
            "artworkUrl",
            "Color.clear.frame(height: 0)",
            ".task { await poll() }",
            ".task { await refreshLoop() }",
            "Now Playing needs access",
            "Connect Calendar",
            "Connect Google Calendar",
            "openInternetAccounts()",
            "didBecomeActiveNotification",
            "No events this week",
        ] {
            precondition(home.contains(marker), "Now page widget lost \(marker)")
        }

        let settings = source("MakiSettingsView.swift")
        for marker in [
            "Now page",
            "maki.widget.nowPlaying",
            "maki.widget.calendar",
            "Google Calendar",
            "Internet-Accounts-Settings.extension",
        ] {
            precondition(settings.contains(marker), "Widget setting lost \(marker)")
        }

        // The desktop pointer must move in steps, not teleport.
        let desktop = source("DesktopInput.swift")
        for marker in [
            "pointerPath(",
            ".mouseMoved",
            "stepDelay",
            "easeOut",
            "owner(at: point) == pid",
        ] {
            precondition(desktop.contains(marker), "Smooth desktop pointer lost \(marker)")
        }

        let view = source("NotchView.swift")
        for marker in [
            "openExpanded()",
            "onTapGesture { openExpanded() }",
            "glanceControl(at:",
            "glancePrimaryOpensTalk",
            "expand(activate: true)",
        ] {
            precondition(view.contains(marker) || panel.contains(marker), "Glance body tap target lost \(marker)")
        }

        let work = source("MakiWorkPages.swift")
        for marker in [
            "MakiTaskStateStrip(",
            "func taskRunning(",
            "func taskProgress(",
            "if let progress {",
            "Color.clear.frame(height: 4)",
        ] {
            precondition(work.contains(marker), "Honest task state strip lost \(marker)")
        }
        precondition(
            !work.contains("MakiProgress(value: batch.flatMap"),
            "Interrupted tasks must not draw an invented progress bar"
        )

        let look = source("MakiLook.swift")
        for marker in [
            "struct MakiCodeText",
            "MakiPalette.codeAccent",
            "MakiPalette.codeQuiet",
            "struct MakiLandscapeArt",
            "let snowCount = animated",
            "static func seed(for text: String)",
            "case .resting: return 0.19",
            "private var still: Bool { reduced || mood == .offline }",
            "case .resting: amp = 0.13",
            "case .resting: return \"Maki is ready\"",
        ] {
            precondition(look.contains(marker), "Awake resting / calm code / mountain lost \(marker)")
        }
        precondition(!look.contains("Maki is resting"), "Maki must never announce a sleeping state")

        let world = source("MakiWorldPages.swift")
        for marker in [
            "MakiLandscapeArt(",
            "MakiLandscapeArt.seed(for: project.id + project.title)",
            "MakiCodeText(code: contents)",
            "Add memory",
            "model.addMemory(",
        ] {
            precondition(world.contains(marker), "Project/artifact/memory view lost \(marker)")
        }

        let landscape = source("MakiLook.swift")
        for marker in [
            "static func seed(for text: String)",
            "let snowCount = animated",
            "let starCount =",
        ] {
            precondition(landscape.contains(marker), "Seeded project art lost \(marker)")
        }

        print("Dictation hit region, transcript-only clear, Talk control, smooth pointer, task strip, calm code and animated project wave passed.")
    }
}
