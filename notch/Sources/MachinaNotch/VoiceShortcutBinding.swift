import Foundation

/// A persisted hotkey choice. The values are Carbon virtual-key codes and
/// modifier masks, kept as plain integers so the native check can verify the
/// default without importing Carbon.
struct VoiceShortcutBinding: Equatable, Hashable {
    var keyCode: UInt32
    var modifiers: UInt32
    var label: String

    static let commandGrave = VoiceShortcutBinding(
        keyCode: 10, modifiers: 1 << 8, label: "Command–`"
    )
    static let optionGrave = VoiceShortcutBinding(
        keyCode: 10, modifiers: 1 << 11, label: "Option–`"
    )
    static let optionSpace = VoiceShortcutBinding(
        keyCode: 49, modifiers: 1 << 11, label: "Option–Space"
    )

    /// The nearest useful chords if macOS keeps the requested one for itself.
    static let fallbacks = [optionGrave, optionSpace]

    static var presets: [VoiceShortcutBinding] {
        [commandGrave, optionGrave, optionSpace]
    }

    private enum Defaults {
        static let keyCode = "maki.voiceShortcut.keyCode"
        static let modifiers = "maki.voiceShortcut.modifiers"
    }

    static var configured: VoiceShortcutBinding {
        let defaults = UserDefaults.standard
        guard defaults.object(forKey: Defaults.keyCode) != nil,
              defaults.object(forKey: Defaults.modifiers) != nil else {
            return .commandGrave
        }
        let keyCode = UInt32(bitPattern: Int32(defaults.integer(forKey: Defaults.keyCode)))
        let modifiers = UInt32(bitPattern: Int32(defaults.integer(forKey: Defaults.modifiers)))
        return presets.first { $0.keyCode == keyCode && $0.modifiers == modifiers }
            ?? VoiceShortcutBinding(
                keyCode: keyCode,
                modifiers: modifiers,
                label: "Custom (\(keyCode)/\(modifiers))"
            )
    }

    func persist() {
        UserDefaults.standard.set(Int(Int32(bitPattern: keyCode)), forKey: Self.Defaults.keyCode)
        UserDefaults.standard.set(Int(Int32(bitPattern: modifiers)), forKey: Self.Defaults.modifiers)
    }

    var candidateOrder: [VoiceShortcutBinding] {
        var result = [self]
        for fallback in Self.fallbacks where !result.contains(fallback) { result.append(fallback) }
        return result
    }
}

/// What the last registration attempt actually observed. A successful fallback
/// still preserves the exact OS refusal for the operator's requested chord.
struct VoiceShortcutStatus: Equatable {
    var active: VoiceShortcutBinding?
    var refusals: [String] = []
    var summary: String = "Registering…"

    private enum Defaults {
        static let keyCode = "maki.voiceShortcut.activeKeyCode"
        static let modifiers = "maki.voiceShortcut.activeModifiers"
        static let summary = "maki.voiceShortcut.status"
    }

    static func load() -> VoiceShortcutStatus {
        let defaults = UserDefaults.standard
        let active: VoiceShortcutBinding? = {
            guard defaults.object(forKey: Defaults.keyCode) != nil else { return nil }
            let keyCode = UInt32(bitPattern: Int32(defaults.integer(forKey: Defaults.keyCode)))
            let modifiers = UInt32(bitPattern: Int32(defaults.integer(forKey: Defaults.modifiers)))
            return VoiceShortcutBinding.presets.first {
                $0.keyCode == keyCode && $0.modifiers == modifiers
            }
        }()
        return VoiceShortcutStatus(
            active: active,
            summary: defaults.string(forKey: Defaults.summary) ?? "Not registered"
        )
    }

    func persist() {
        let defaults = UserDefaults.standard
        if let active {
            defaults.set(Int(Int32(bitPattern: active.keyCode)), forKey: Self.Defaults.keyCode)
            defaults.set(Int(Int32(bitPattern: active.modifiers)), forKey: Self.Defaults.modifiers)
        } else {
            defaults.removeObject(forKey: Self.Defaults.keyCode)
            defaults.removeObject(forKey: Self.Defaults.modifiers)
        }
        defaults.set(summary, forKey: Self.Defaults.summary)
    }
}
