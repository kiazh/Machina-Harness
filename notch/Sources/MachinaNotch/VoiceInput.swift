import AppKit
import AVFoundation
import Combine
import Foundation
import OSLog
import Speech

/// Feeds audio buffers from CoreAudio's realtime thread into Speech. Isolated
/// in a Sendable box so the tap closure does not inherit `VoiceInput`'s
/// MainActor isolation (which Swift 6 checks on the audio thread and aborts).
private final class SpeechAudioFeeder: @unchecked Sendable {
    private let request: SFSpeechAudioBufferRecognitionRequest
    private let onLevel: @Sendable (Float) -> Void
    private var lastLevelAt: TimeInterval = 0

    init(request: SFSpeechAudioBufferRecognitionRequest, onLevel: @escaping @Sendable (Float) -> Void) {
        self.request = request
        self.onLevel = onLevel
    }

    nonisolated func append(_ buffer: AVAudioPCMBuffer) {
        request.append(buffer)
        let now = ProcessInfo.processInfo.systemUptime
        guard now - lastLevelAt >= 0.08 else { return }
        guard let channel = buffer.floatChannelData?[0] else { return }
        let count = Int(buffer.frameLength)
        guard count > 0 else { return }
        var sum: Float = 0
        for index in 0..<count {
            let sample = channel[index]
            sum += sample * sample
        }
        let rms = sqrt(sum / Float(count))
        lastLevelAt = now
        onLevel(min(1, max(0, rms * 8)))
    }
}

/// Push-to-talk dictation inspired by Handy: press, speak, release, and the
/// transcript lands in the composer. Recognition is on-device by default; the
/// microphone is never open unless the button is held.
@MainActor
final class VoiceInput: ObservableObject {
    static let shared = VoiceInput()

    private static weak var activeInput: VoiceInput?
    private let logger = Logger(subsystem: "com.machina.notch", category: "dictation")
    @Published var isRecording = false
    @Published private(set) var isFinalizing = false
    @Published private var startupID: UUID?
    @Published var transcript = ""
    @Published var error = ""
    @Published var level: Double = 0

    var onFinal: ((String) -> Void)?
    var onPartial: ((String) -> Void)?

    private let recognizer = SFSpeechRecognizer(locale: .current)
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var finalDelivered = false
    private var finalReceived = false
    private var tapInstalled = false
    private var finalization: Task<Void, Never>?
    private var recordingDeadline: Task<Void, Never>?
    private var recognitionID = UUID()
    /// A fast tap can release before the microphone finishes opening. Remember
    /// it so that press/release still produces one short dictation turn.
    private var releaseRequested = false

    private init() {}

    var isStarting: Bool { startupID != nil }
    var hasDeniedPermission: Bool { deniedPermission != nil }
    /// Visibility changes only. Microphone level is intentionally excluded so
    /// the window's hit region does not re-evaluate on every audio frame.
    var surfaceChanges: AnyPublisher<Void, Never> {
        let signals: [AnyPublisher<Void, Never>] = [
            $startupID.map { _ in () }.eraseToAnyPublisher(),
            $isRecording.map { _ in () }.eraseToAnyPublisher(),
            $isFinalizing.map { _ in () }.eraseToAnyPublisher(),
            $error.map { _ in () }.eraseToAnyPublisher(),
            $transcript.map { _ in () }.eraseToAnyPublisher(),
        ]
        return Publishers.MergeMany(signals).eraseToAnyPublisher()
    }
    /// The compact hold-to-talk surface stays up after a failed or empty turn
    /// so its honest message can be read and acted on.
    var isSurfaceVisible: Bool {
        isStarting || isRecording || isFinalizing || !error.isEmpty || !transcript.isEmpty
    }

    func dismissSurface() {
        // Invalidate in-flight startup/finalization callbacks first. A late
        // recognition result must not re-open a surface the operator closed,
        // and this must work while recognition is still finalizing.
        startupID = nil
        recognitionID = UUID()
        finalDelivered = true
        releaseRequested = false
        finalization?.cancel()
        finalization = nil
        task?.cancel()
        task = nil
        isRecording = false
        isFinalizing = false
        error = ""
        transcript = ""
        level = 0
        cleanup()
    }

    func acknowledgeFinal() {
        transcript = ""
        error = ""
        level = 0
    }

    private var deniedPermission: MakiSystemAccess.Kind? {
        if AVCaptureDevice.authorizationStatus(for: .audio) == .denied { return .microphone }
        if SFSpeechRecognizer.authorizationStatus() == .denied { return .speechRecognition }
        return nil
    }

    func openPermissionSettings() {
        guard let deniedPermission else { return }
        MakiSystemAccess.shared.openSettings(deniedPermission)
    }

    func start() {
        guard Self.activeInput == nil, !isRecording, !isStarting, !isFinalizing else { return }
        Self.activeInput = self
        let id = UUID()
        startupID = id
        error = ""
        transcript = ""
        level = 0
        finalDelivered = false
        finalReceived = false
        releaseRequested = false
        Task { @MainActor in
            guard startupID == id else { return }
            defer {
                if startupID == id {
                    startupID = nil
                    releaseIfIdle()
                }
            }
            let microphone = await microphoneAllowed()
            guard startupID == id else { return }
            guard microphone else {
                error = "Microphone permission is required for dictation."
                logger.notice("Dictation needs macOS microphone access")
                return
            }
            let speech = await speechAllowed()
            guard startupID == id else { return }
            guard speech else {
                error = "Speech recognition permission is required for dictation."
                logger.notice("Dictation needs macOS speech recognition access")
                return
            }
            guard let recognizer, recognizer.isAvailable else {
                error = "Speech recognition is unavailable right now."
                logger.notice("Dictation recognizer is unavailable")
                return
            }
            if recognizer.supportsOnDeviceRecognition {
                // On-device only keeps the privacy promise and avoids audio upload.
                begin(recognizer: recognizer, onDevice: true)
            } else {
                error = "On-device dictation is unavailable for this language."
                logger.notice("Current speech recognizer lacks on-device support")
            }
        }
    }

    /// Release the microphone immediately and let recognition finish the audio.
    func stop() {
        if isStarting {
            releaseRequested = true
            return
        }
        guard isRecording, !isFinalizing else { return }
        isFinalizing = true
        isRecording = false
        logger.debug("Dictation released; stopping the microphone and finishing recognition")
        level = 0
        stopAudio()
        if finalReceived {
            finish()
            return
        }
        request?.endAudio()
        task?.finish()
        finalization = Task { @MainActor [weak self] in
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            self?.keepPartial("Dictation didn’t finish. Review the draft before sending.")
        }
    }

    /// Abort recognition, discard the transcript, and tear everything down.
    func cancel() {
        startupID = nil
        releaseRequested = false
        guard isRecording || isFinalizing || engine != nil else {
            transcript = ""
            releaseIfIdle()
            return
        }
        finalDelivered = true
        task?.cancel()
        transcript = ""
        error = ""
        level = 0
        cleanup()
    }

    private func begin(recognizer: SFSpeechRecognizer, onDevice: Bool) {
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = onDevice
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            error = "No usable microphone input is available."
            return
        }
        let feeder = SpeechAudioFeeder(request: request) { [weak self] level in
            Task { @MainActor in
                guard let self, self.isRecording else { return }
                self.level = Double(level)
            }
        }
        input.installTap(onBus: 0, bufferSize: 1_024, format: format) { @Sendable buffer, _ in
            feeder.append(buffer)
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            tapInstalled = false
            self.error = "The microphone could not start."
            return
        }
        self.engine = engine
        self.request = request
        tapInstalled = true
        isRecording = true
        logger.debug("Dictation started with on-device recognition")
        let id = UUID()
        recognitionID = id
        recordingDeadline = Task { @MainActor [weak self] in
            do { try await Task.sleep(for: .seconds(60)) } catch { return }
            guard let self, self.recognitionID == id, self.isRecording else { return }
            self.logger.notice("Dictation stopped at the recording limit")
            self.keepPartial("Dictation reached its one-minute limit. Review the draft before sending.")
        }
        task = recognizer.recognitionTask(with: request) { @Sendable [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let isFinal = result?.isFinal ?? false
            let errorCode = error.map { ($0 as NSError).code }
            Task { @MainActor in
                guard let self, self.recognitionID == id, !self.finalDelivered else { return }
                if let text {
                    self.transcript = text
                    if isFinal {
                        self.finalReceived = true
                        if self.isFinalizing { self.finish() }
                    }
                }
                if let errorCode, !self.finalDelivered, !self.finalReceived {
                    self.logger.notice("Dictation ended before final recognition (code \(errorCode))")
                    self.keepPartial("Dictation stopped. Review the draft before sending.")
                }
            }
        }
        if releaseRequested {
            releaseRequested = false
            stop()
        }
    }

    private func finish() {
        guard !finalDelivered else { return }
        finalDelivered = true
        let text = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        request?.endAudio()
        task?.finish()
        cleanup()
        if text.isEmpty {
            error = "I didn’t hear any words. Hold the key and try again."
        } else {
            onFinal?(text)
        }
    }

    private func keepPartial(_ reason: String) {
        guard !finalDelivered else { return }
        finalDelivered = true
        error = reason
        let text = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        task?.cancel()
        cleanup()
        if !text.isEmpty { onPartial?(text) }
    }

    private func stopAudio() {
        recordingDeadline?.cancel()
        recordingDeadline = nil
        engine?.stop()
        if tapInstalled, let engine {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        engine = nil
    }

    private func cleanup() {
        recognitionID = UUID()
        finalization?.cancel()
        finalization = nil
        stopAudio()
        request = nil
        task = nil
        isRecording = false
        isFinalizing = false
        level = 0
        releaseIfIdle()
    }

    private func releaseIfIdle() {
        if Self.activeInput === self, !isStarting, !isRecording, !isFinalizing {
            Self.activeInput = nil
        }
    }

    private func microphoneAllowed() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { continuation in
                AVCaptureDevice.requestAccess(for: .audio) { @Sendable granted in
                    continuation.resume(returning: granted)
                }
            }
        default:
            return false
        }
    }

    private func speechAllowed() async -> Bool {
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { continuation in
                SFSpeechRecognizer.requestAuthorization { @Sendable status in
                    continuation.resume(returning: status == .authorized)
                }
            }
        default:
            return false
        }
    }
}
