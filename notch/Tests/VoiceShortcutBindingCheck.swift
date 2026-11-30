import Foundation

enum VoiceShortcutBindingCheck {
    static func run() {
        let requested = VoiceShortcutBinding.commandGrave
        precondition(requested.keyCode == 50, "Command–` must use the ANSI grave key code (50)")
        precondition(requested.modifiers == 1 << 8, "Command–` must use the command modifier")
        precondition(requested.label == "Command–`", "Requested shortcut label drifted")

        let candidates = requested.candidateOrder
        precondition(candidates.first == requested, "The requested chord must be tried first")
        precondition(candidates.contains(.optionGrave), "Option–` must remain a configurable fallback")
        precondition(candidates.contains(.optionSpace), "Option–Space must remain a configurable fallback")

        // The exact OS refusal is kept as text by VoiceShortcutStatus; this
        // check locks the stable binding values used in that diagnostic.
        let status = VoiceShortcutStatus(active: .optionSpace, refusals: ["Command–`: OSStatus -50"])
        precondition(status.active == .optionSpace, "Fallback status lost its active binding")
        precondition(status.refusals.first?.contains("OSStatus") == true, "OS refusal text was discarded")
        print("Hold-to-talk shortcut configuration passed.")
    }
}
