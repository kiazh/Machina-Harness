import SwiftUI

struct MakiArtifactRef: Hashable, Identifiable {
    let workspace: String
    let artifact: String
    let revision: String
    let title: String
    let detail: String

    var id: String { "\(workspace)/\(artifact)/\(revision)" }
}

/// Tracks the bottom of the live conversation inside the page viewport. Only
/// this distance is read; no value is announced, so VoiceOver never receives a
/// per-frame scroll stream.
struct MakiChatBottomOffsetKey: PreferenceKey {
    static let defaultValue: CGFloat = .greatestFiniteMagnitude

    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = min(value, nextValue())
    }
}

@MainActor
struct MakiActions {
    let controller: NotchPanelController
    let go: (MakiPage) -> Void
    let back: () -> Void
    let openGoal: (String) -> Void
    let openProject: (String) -> Void
    let openInterest: (String) -> Void
    let openMemory: (String) -> Void
    let openJournal: (Int) -> Void
    let openArtifact: (MakiArtifactRef) -> Void
    let openCollection: (String) -> Void
    let reviewApproval: (String) -> Void
    let notify: (String) -> Void
    let stopListening: () -> Void
}

@MainActor
enum MakiHero {
    static func copy(for model: NotchModel) -> (label: String, heading: String, subtitle: String) {
        if model.status?.profile.paused == true {
            return ("Suspended", "Paused.", "Autonomous activity is off")
        }
        switch model.makiMood {
        case .offline:
            return ("Connection", "Reconnecting.", model.connectionDetail ?? "Machina is out of reach.")
        case .resting:
            let reason = model.status?.life?.reason
            return ("At rest", "Just here.", reason.map(NotchModel.sentence) ?? "Taking a little time to myself.")
        case .listening:
            return ("Attentive", "I’m listening.", "Say what’s on your mind.")
        case .working:
            return ("Focused", "Making progress.", model.currentWorkTitle ?? "Working for you")
        case .waiting:
            return ("Waiting for you", "A quick question.", "I need your approval before I continue.")
        case .sharing:
            return ("Something to share", "Hey, look.", model.readyInitiative?.summary ?? "I found something I think you’d like.")
        case .idle:
            return ("A little curious", "Exploring.", "On my own time")
        }
    }
}

enum MakiApprovalText {
    static func title(_ approval: ResidentApproval) -> String {
        if approval.desktopTarget != nil { return "May I use another app?" }
        let operation = approval.operation.lowercased()
        if operation.contains("message") || operation.contains("mail") || operation.contains("send") {
            return "May I send this message?"
        }
        if operation == "process.exec" { return "May I run this command?" }
        if operation.contains("file") { return "May I write this file?" }
        return "May I take this action?"
    }

    static func summary(_ approval: ResidentApproval) -> String {
        if let command = approval.command, !command.isEmpty { return command }
        if let target = approval.desktopTarget {
            return target.press ?? target.steps?.first?.summary ?? target.app
        }
        if !approval.target.isEmpty { return approval.target }
        return approval.operation.replacingOccurrences(of: "_", with: " ")
    }

    static func line(_ approval: ResidentApproval) -> String {
        switch approval.operation {
        case "process.exec": return "Run a command in Maki’s workspace"
        case "tool.resident_desktop_press", "tool.resident_desktop_run": return "Use another app on your behalf"
        default:
            let tool = approval.operation.replacingOccurrences(of: "_", with: " ")
            return tool.isEmpty ? "External action" : tool
        }
    }
}

enum MakiEmpty {
    static func line(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 12))
            .foregroundStyle(MakiPalette.muted)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 6)
    }
}
