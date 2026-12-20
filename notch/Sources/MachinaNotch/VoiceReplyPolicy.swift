import Foundation

/// Pure local-voice policy shared by the notch voice surface and tests.
/// Mirrors `machina/resident/voice.py` (`voice_state`, text bounds, fallback
/// labels) so the Swift and backend surfaces make the same decisions without
/// capturing audio or storing it.
struct VoicePreferences: Equatable {
    var outputEnabled: Bool = false
    var pushToTalk: Bool = true
    var reducedMotion: Bool = false
    var privacyIndicator: Bool = true

    static let outputEnabledKey = "maki.voice.outputEnabled"
    static let pushToTalkKey = "maki.voice.pushToTalk"
    static let privacyIndicatorKey = "maki.voice.privacyIndicator"
    static let reduceMotionKey = "maki.reduceMotion"

    static func resolved(
        outputEnabled: Bool?,
        pushToTalk: Bool?,
        reducedMotion: Bool,
        privacyIndicator: Bool?
    ) -> VoicePreferences {
        VoicePreferences(
            outputEnabled: outputEnabled ?? false,
            pushToTalk: pushToTalk ?? true,
            reducedMotion: reducedMotion,
            privacyIndicator: privacyIndicator ?? true
        )
    }
}

struct VoiceSurfaceSnapshot: Equatable {
    let state: String
    let reason: String
    let micOpen: Bool
    let indicatorVisible: Bool
    let waveform: String
    let animateWaveform: Bool
    let permission: String
    let permissionPrompt: String
    let ttsMode: String
}

enum VoiceReplyPolicy {
    static let maxSpeechCharacters = 600
    static let permissionStates: Set<String> = [
        "granted", "denied", "restricted", "not_determined", "unknown",
    ]

    static func normalizePermission(_ value: String) -> String {
        let normalized = value.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .replacingOccurrences(of: "-", with: "_")
        return permissionStates.contains(normalized) ? normalized : "unknown"
    }

    /// True only when local spoken replies are explicitly enabled, output is
    /// not muted, and there is something speakable. Text always remains visible.
    static func shouldSpeak(outputEnabled: Bool, muted: Bool, text: String) -> Bool {
        outputEnabled && !muted && !trimForSpeech(text).isEmpty
    }

    static func trimForSpeech(_ text: String, limit: Int = maxSpeechCharacters) -> String {
        let safeLimit = max(1, limit)
        var cleaned = ""
        cleaned.reserveCapacity(min(text.count, safeLimit))
        for rawLine in text.split(whereSeparator: \.isNewline) {
            var line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            while let first = line.first, "#>*-_`".contains(first) {
                line.removeFirst()
                line = line.trimmingCharacters(in: .whitespaces)
            }
            line = line.replacingOccurrences(of: "`", with: "")
                .replacingOccurrences(of: "**", with: "")
                .replacingOccurrences(of: "__", with: "")
            guard !line.isEmpty else { continue }
            if !cleaned.isEmpty { cleaned += " " }
            cleaned += line
        }
        // Drop control characters that would confuse the speech synthesizer.
        cleaned = String(cleaned.unicodeScalars.filter { scalar in
            scalar.value >= 32 || scalar == " "
        })
        if cleaned.count <= safeLimit {
            return cleaned.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let end = cleaned.index(cleaned.startIndex, offsetBy: safeLimit - 1)
        return String(cleaned[..<end]).trimmingCharacters(in: .whitespacesAndNewlines) + "…"
    }

    static func surface(
        listening: Bool,
        held: Bool,
        micPermission: String,
        sttAvailable: Bool,
        speaking: Bool,
        thinking: Bool,
        ttsAvailable: Bool = true,
        prefs: VoicePreferences
    ) -> VoiceSurfaceSnapshot {
        let permission = normalizePermission(micPermission)
        var state = "idle"
        var reason = ""
        if listening {
            if prefs.pushToTalk && !held {
                state = "blocked"
                reason = "push_to_talk_required"
            } else if !sttAvailable {
                state = "text_only_fallback"
                reason = "stt_unavailable"
            } else if permission != "granted" {
                state = "permission_required"
                reason = "mic_\(permission)"
            } else {
                state = "listening"
            }
        } else if thinking {
            state = "thinking"
        } else if speaking {
            if !prefs.outputEnabled {
                state = "idle"
                reason = "voice_output_disabled"
            } else if !ttsAvailable {
                state = "text_only_fallback"
                reason = "tts_unavailable"
            } else {
                state = "speaking"
            }
        }
        let micOpen = state == "listening"
        let prompt = (state == "permission_required" && permission == "not_determined")
            ? "request_microphone_and_speech" : ""
        let ttsMode: String
        if !prefs.outputEnabled {
            ttsMode = "disabled"
        } else if ttsAvailable {
            ttsMode = "local_tts"
        } else {
            ttsMode = "text_only"
        }
        return VoiceSurfaceSnapshot(
            state: state,
            reason: reason,
            micOpen: micOpen,
            indicatorVisible: prefs.privacyIndicator && micOpen,
            waveform: prefs.reducedMotion ? "reduced" : "full",
            animateWaveform: !prefs.reducedMotion && micOpen,
            permission: permission,
            permissionPrompt: prompt,
            ttsMode: ttsMode
        )
    }
}
