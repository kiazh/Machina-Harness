import Foundation

enum VoicePrivacyCheck {
    static func run() {
        let defaults = VoicePreferences.resolved(
            outputEnabled: false, pushToTalk: true, reducedMotion: false, privacyIndicator: true
        )
        // Voice output is opt-in; text-first remains the default.
        precondition(!VoiceReplyPolicy.shouldSpeak(outputEnabled: false, muted: false, text: "Hello"))
        precondition(!VoiceReplyPolicy.shouldSpeak(outputEnabled: true, muted: true, text: "Hello"))
        precondition(!VoiceReplyPolicy.shouldSpeak(outputEnabled: true, muted: false, text: "   "))
        precondition(VoiceReplyPolicy.shouldSpeak(outputEnabled: true, muted: false, text: "Hello there"))

        // Speech text is markdown-trimmed, control-free, and bounded.
        let cleaned = VoiceReplyPolicy.trimForSpeech("# Heading\n\n**Bold** and `code`\u{0007}")
        precondition(cleaned == "Heading Bold and code", "Unexpected speech cleanup: \(cleaned)")
        let long = String(repeating: "a", count: 1_000)
        let trimmed = VoiceReplyPolicy.trimForSpeech(long)
        precondition(trimmed.count == VoiceReplyPolicy.maxSpeechCharacters)
        precondition(trimmed.hasSuffix("…"))

        // Push-to-talk gates the microphone and permission states stay explicit.
        let blocked = VoiceReplyPolicy.surface(
            listening: true, held: false, micPermission: "granted", sttAvailable: true,
            speaking: false, thinking: false, prefs: defaults
        )
        precondition(blocked.state == "blocked" && blocked.reason == "push_to_talk_required")
        precondition(!blocked.micOpen && !blocked.indicatorVisible && !blocked.animateWaveform)

        let needsPermission = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "not_determined", sttAvailable: true,
            speaking: false, thinking: false, prefs: defaults
        )
        precondition(needsPermission.state == "permission_required")
        precondition(needsPermission.reason == "mic_not_determined")
        precondition(needsPermission.permissionPrompt == "request_microphone_and_speech")
        precondition(!needsPermission.micOpen)

        let denied = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "denied", sttAvailable: true,
            speaking: false, thinking: false, prefs: defaults
        )
        precondition(denied.state == "permission_required" && denied.reason == "mic_denied")

        let listening = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "granted", sttAvailable: true,
            speaking: false, thinking: false, prefs: defaults
        )
        precondition(listening.state == "listening" && listening.micOpen)
        precondition(listening.indicatorVisible && listening.animateWaveform)
        precondition(listening.waveform == "full")

        // Reduced motion disables waveform animation without closing the mic indicator.
        let calm = VoicePreferences.resolved(
            outputEnabled: true, pushToTalk: true, reducedMotion: true, privacyIndicator: true
        )
        let calmSurface = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "granted", sttAvailable: true,
            speaking: false, thinking: false, prefs: calm
        )
        precondition(calmSurface.waveform == "reduced" && !calmSurface.animateWaveform)
        precondition(calmSurface.micOpen && calmSurface.indicatorVisible)

        // Hiding the indicator preference never fakes an open mic.
        let noIndicator = VoicePreferences.resolved(
            outputEnabled: true, pushToTalk: true, reducedMotion: false, privacyIndicator: false
        )
        let hidden = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "granted", sttAvailable: true,
            speaking: false, thinking: false, prefs: noIndicator
        )
        precondition(hidden.micOpen && !hidden.indicatorVisible)

        // Unavailable recognizers fall back to text instead of silently listening.
        let noStt = VoiceReplyPolicy.surface(
            listening: true, held: true, micPermission: "granted", sttAvailable: false,
            speaking: false, thinking: false, prefs: defaults
        )
        precondition(noStt.state == "text_only_fallback" && noStt.reason == "stt_unavailable")
        precondition(!noStt.micOpen)

        // Spoken replies require explicit output enablement and fall back to text.
        let speakingDisabled = VoiceReplyPolicy.surface(
            listening: false, held: false, micPermission: "unknown", sttAvailable: true,
            speaking: true, thinking: false, ttsAvailable: true, prefs: defaults
        )
        precondition(speakingDisabled.state == "idle" && speakingDisabled.ttsMode == "disabled")
        let speaking = VoiceReplyPolicy.surface(
            listening: false, held: false, micPermission: "unknown", sttAvailable: true,
            speaking: true, thinking: false, ttsAvailable: true, prefs: calm
        )
        precondition(speaking.state == "speaking" && speaking.ttsMode == "local_tts")
        let noTts = VoiceReplyPolicy.surface(
            listening: false, held: false, micPermission: "unknown", sttAvailable: true,
            speaking: true, thinking: false, ttsAvailable: false, prefs: calm
        )
        precondition(noTts.state == "text_only_fallback" && noTts.ttsMode == "text_only")

        // Preferences resolve with safe defaults from optional stored values.
        let resolved = VoicePreferences.resolved(
            outputEnabled: nil, pushToTalk: nil, reducedMotion: true, privacyIndicator: nil
        )
        precondition(!resolved.outputEnabled && resolved.pushToTalk && resolved.privacyIndicator)
        precondition(resolved.reducedMotion)
        precondition(VoiceReplyPolicy.normalizePermission("not-determined") == "not_determined")
        precondition(VoiceReplyPolicy.normalizePermission("bogus") == "unknown")

        print("Voice reply policy, push-to-talk, permission, privacy indicator, and reduced-motion states passed.")
    }
}
