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
            return ("At rest", "Just here.", "A quiet moment. Talk when you like.")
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

/// In-surface confirmation card. It deliberately never leaves the notch
/// window: system alerts from this always-on-top nonactivating panel could
/// open behind it, and dismissing one could hand focus back to the previous
/// app and collapse the shell mid-decision.
struct MakiConfirmationCard: View {
    let confirmation: NotchConfirmation
    let cancel: () -> Void
    let confirm: () -> Void

    var body: some View {
        ZStack {
            Color.black.opacity(0.62)
                .ignoresSafeArea()
            VStack(alignment: .leading, spacing: 9) {
                Text(confirmation.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                    .fixedSize(horizontal: false, vertical: true)
                Text(confirmation.message)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xBDBDBD))
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 8) {
                    Spacer(minLength: 0)
                    Button("Cancel", action: cancel)
                        .buttonStyle(MakiButtonStyle())
                    Button(confirmation.confirmLabel, action: confirm)
                        .buttonStyle(MakiButtonStyle(
                            kind: confirmation.destructive ? .danger : .primary
                        ))
                }
                .padding(.top, 4)
            }
            .padding(16)
            .frame(maxWidth: 400, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(Color(hex: 0x141414))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .stroke(Color(hex: 0x414141), lineWidth: 1)
            )
            .shadow(color: .black.opacity(0.5), radius: 18, y: 8)
            .padding(.horizontal, 24)
        }
        .transition(.opacity)
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isModal)
    }
}
