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
            "Memories, projects, Tasks and Maki’s self-model stay.",
            "let optimistic = ChatLine(text: text, fromUser: true)",
            "messages.append(optimistic)",
            "startDesktopPolling()",
            "DesktopPressRequest.deliver",
        ] {
            precondition(model.contains(marker), "Chat send path lost \(marker)")
        }
        for marker in [
            "func connectOrAuthorize(",
            "private func authorizeMcp(",
            "mcp.oauth.preview",
            "mcp.oauth.start",
            "mcp.oauth.status",
            "mcp.oauth.open",
            "mcp.oauth.cancel",
        ] {
            precondition(
                model.contains(marker) || client.contains(marker),
                "MCP browser authorization lost \(marker)"
            )
        }

        let connections = source("MakiConnectionsView.swift")
        for marker in [
            "Needs attention",
            "Not connected",
            "case oauth",
            "auth: .none",
            "model.mcpStatus",
            "model.mcpCanCancel",
            "Composio",
            "Hugging Face",
            "Postman",
            "Cloudflare",
        ] {
            precondition(connections.contains(marker), "Connections state split lost \(marker)")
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
            "Working on it…",
            "maki-chat-bottom",
            "frame(height: 30)",
        ] {
            precondition(home.contains(marker), "Now page widget lost \(marker)")
        }
        if let poll = home.range(of: "private func poll() async") {
            let startup = home[poll.upperBound...].prefix { $0 != "}" }
            precondition(
                !startup.contains("milliseconds(700)"),
                "Now Playing must request the first reading without waiting for the shell animation"
            )
        } else {
            preconditionFailure("Now Playing polling is missing")
        }

        let settings = source("MakiSettingsView.swift")
        for marker in [
            "Now page",
            "maki.widget.nowPlaying",
            "maki.widget.calendar",
            "Google Calendar",
            "MakiLinks.openInternetAccounts()",
        ] {
            precondition(settings.contains(marker), "Widget setting lost \(marker)")
        }

        let support = source("MakiPageSupport.swift")
        for marker in ["enum MakiLinks", "Internet-Accounts-Settings.extension"] {
            precondition(support.contains(marker), "Shared system link lost \(marker)")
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
        precondition(
            view.contains(".frame(minHeight: page == .chat ? viewport.size.height : nil, alignment: .top)"),
            "Talk must fill the viewport from the top when its transcript is short"
        )
        for marker in [
            "pinChatIfNeeded",
            "DispatchQueue.main.asyncAfter(deadline: .now() + 0.12)",
            "proxy.scrollTo(\"maki-chat-bottom\", anchor: .bottom)",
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
            "MakiPageTitle(title: \"Tasks\"",
            "currentTaskTitle",
            "MakiSectionLabel(text: sectionTitle",
            "case .active: return \"In progress\"",
            "MakiTaskStateStrip(",
            "func taskRunning(",
            "func taskProgress(",
            "if let progress {",
            "Color.clear.frame(height: 4)",
        ] {
            precondition(work.contains(marker), "Tasks surface lost \(marker)")
        }
        precondition(
            !work.contains("MakiSectionLabel(text: \"Plans\""),
            "OpenSpec plans must not appear on Maki's Tasks page"
        )
        precondition(
            !work.contains("MakiProgress(value: batch.flatMap"),
            "Interrupted tasks must not draw an invented progress bar"
        )

        let look = source("MakiLook.swift")
        for marker in [
            "var happy: CGFloat",
            "var surprised: CGFloat",
            "var thinking: CGFloat",
            "var processing: CGFloat",
            "ring.rotate(by:",
            "dash: [",
            "path.addQuadCurve(",
            "processing: processing",
        ] {
            precondition(look.contains(marker), "Maki face expression lost \(marker)")
        }
        for marker in [
            "struct MakiCodeText",
            "MakiPalette.codeAccent",
            "MakiPalette.codeQuiet",
            "struct MakiLandscapeArt",
            "let snowCount = animated",
            "static func seed(for text: String)",
            "case .resting: return 0.18",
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

        // The frame hook must be installable after the hosting view has a
        // window; the first callback arrives before the panel is assembled.
        for marker in ["installFrameLinkIfNeeded", "MACHINA_NOTCH_FRAME_LOG"] {
            precondition(panel.contains(marker), "Frame-log hook lost \(marker)")
        }
        // Background cadence lives in one pure helper, not inline thresholds.
        for marker in ["IslandCadence.statusDue(", "IslandCadence.statusPoll"] {
            precondition(model.contains(marker), "Poll cadence lost \(marker)")
        }
        precondition(!model.contains("due >= 45"), "Compact idle threshold drifted inline")

        // The live indicator must restart breathing when it goes offline.
        precondition(look.contains(".onChange(of: live)"), "Live dot did not observe live changes")
        // Formatters are shared instead of rebuilt for every rendered date.
        precondition(
            look.contains("ISO8601FormatStyle(includingFractionalSeconds: true)"),
            "Date parsing rebuilt an ISO8601 formatter per call"
        )
        // Dead pre-dropdown shell shapes must not come back.
        for dead in ["MakiCompactShape", "enum MakiRadius", "MakiMotion.pop"] {
            precondition(!look.contains(dead), "Dead shell/motion code returned: \(dead)")
        }

        // The calendar widget owns one event store across SwiftUI updates.
        precondition(
            home.contains("@StateObject private var calendarStore = MakiCalendarStore()"),
            "Calendar widget rebuilt its EKEventStore on every update"
        )
        precondition(
            !voice.contains("$transcript.map { _ in () }"),
            "Transcript text must not re-evaluate the compact hit region"
        )
        precondition(
            panel.contains("NSEvent.removeMonitor(monitor)"),
            "Event monitors must be released at shutdown"
        )

        let geometry = source("IslandGeometry.swift")
        for dead in ["bannerRect", "MakiCompactShape"] {
            precondition(!geometry.contains(dead), "Dead banner geometry returned: \(dead)")
        }
        precondition(!panel.contains("bannerRect"), "Dead banner hit-test branch returned")
        precondition(
            !panel.contains("insideBanner"),
            "Dead banner hit-test branch returned"
        )

        let workers = source("GatewayClient.swift")
        for marker in ["static let activeStatuses", "var isActive: Bool", "var workerIsActive"] {
            precondition(workers.contains(marker), "Worker activity helper lost \(marker)")
        }

        // Unread published state used to invalidate the whole notch on every
        // turn start/finish and every queued-message change.
        for dead in ["turnStartedAt", "queuedMessageCount"] {
            precondition(!model.contains(dead), "Unread published state returned: \(dead)")
        }
        let access = source("MakiSystemAccess.swift")
        precondition(
            access.contains("if next != statuses { statuses = next }"),
            "Permission refresh must not publish an unchanged status set"
        )

        print("Dictation hit region, transcript-only clear, Talk control, smooth pointer, task strip, calm code and animated project wave passed.")
    }
}
