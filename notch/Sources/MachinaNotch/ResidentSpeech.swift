import AVFoundation
import Combine
import Foundation
import OSLog

/// On-device spoken replies via AVSpeechSynthesizer. Off by default: replies
/// stay fully visible as text, and speech is only attempted when the operator
/// enables local voice output. Audio is never captured, recorded, or uploaded.
@MainActor
final class ResidentSpeech: ObservableObject {
    static let shared = ResidentSpeech()

    private let logger = Logger(subsystem: "com.machina.notch", category: "speech")
    private let synthesizer = AVSpeechSynthesizer()
    @Published private(set) var isSpeaking = false
    @Published private(set) var lastMode = "text_only"
    @Published private(set) var lastReason = "voice_output_disabled"
    private var finishTask: Task<Void, Never>?

    private init() {}

    static func currentPreferences(defaults: UserDefaults = .standard) -> VoicePreferences {
        let output = defaults.object(forKey: VoicePreferences.outputEnabledKey) as? Bool
        let pushToTalk = defaults.object(forKey: VoicePreferences.pushToTalkKey) as? Bool
        let privacy = defaults.object(forKey: VoicePreferences.privacyIndicatorKey) as? Bool
        let reduceMotion = defaults.bool(forKey: VoicePreferences.reduceMotionKey)
        return VoicePreferences.resolved(
            outputEnabled: output,
            pushToTalk: pushToTalk,
            reducedMotion: reduceMotion,
            privacyIndicator: privacy
        )
    }

    /// Speak one assistant reply locally when enabled; returns true when speech
    /// started. Every non-spoken path is an honest text-only fallback.
    @discardableResult
    func speakReply(_ text: String, muted: Bool? = nil) -> Bool {
        let prefs = Self.currentPreferences()
        let isMuted = muted ?? SoundPlayer.shared.muted
        let spoken = VoiceReplyPolicy.trimForSpeech(text)
        guard VoiceReplyPolicy.shouldSpeak(
            outputEnabled: prefs.outputEnabled, muted: isMuted, text: spoken
        ) else {
            let mode = VoiceReplyPolicy.surface(
                listening: false, held: false, micPermission: "unknown",
                sttAvailable: true, speaking: true, thinking: false,
                ttsAvailable: true, prefs: prefs
            )
            lastMode = mode.ttsMode
            lastReason = mode.reason.isEmpty ? "nothing_to_speak" : mode.reason
            return false
        }
        synthesizer.stopSpeaking(at: .immediate)
        finishTask?.cancel()
        let utterance = AVSpeechUtterance(string: spoken)
        utterance.voice = AVSpeechSynthesisVoice(language: Locale.current.identifier)
            ?? AVSpeechSynthesisVoice(language: "en-US")
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate
        utterance.volume = 1.0
        isSpeaking = true
        lastMode = "local_tts"
        lastReason = ""
        synthesizer.speak(utterance)
        let estimate = max(1.5, Double(spoken.count) / 14.0)
        finishTask = Task { @MainActor [weak self] in
            do { try await Task.sleep(for: .seconds(estimate)) } catch { return }
            guard let self else { return }
            if !self.synthesizer.isSpeaking {
                self.isSpeaking = false
            }
        }
        logger.debug("Speaking reply locally (\(spoken.count) characters)")
        return true
    }

    func stop() {
        finishTask?.cancel()
        finishTask = nil
        if synthesizer.isSpeaking {
            synthesizer.stopSpeaking(at: .immediate)
        }
        isSpeaking = false
    }
}
