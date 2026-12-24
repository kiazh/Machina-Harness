import AppKit
import AVFoundation
import Foundation
import Speech

// Maki Voice helper. Lives inside a tiny MakiVoice.app bundle so macOS
// attributes microphone and Speech Recognition permission to Maki itself.
// It writes JSON status updates to --out and finishes when --stop appears,
// after a short silence, or at --max-seconds.

final class VoiceController: NSObject {
    let outPath: String
    let stopPath: String
    let maxSeconds: TimeInterval
    let silenceSeconds: TimeInterval
    private let recognizer = SFSpeechRecognizer(locale: Locale.current)
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var timer: Timer?
    private var timeoutWork: DispatchWorkItem?
    private var startedAt = Date()
    private var lastSpeechAt: Date?
    private var transcript = ""
    private var finishing = false
    private var finished = false

    init(outPath: String, stopPath: String, maxSeconds: TimeInterval, silenceSeconds: TimeInterval) {
        self.outPath = outPath
        self.stopPath = stopPath
        self.maxSeconds = maxSeconds
        self.silenceSeconds = silenceSeconds
    }

    private func write(_ state: String, error: String? = nil, permission: String? = nil) {
        var payload: [String: Any] = ["state": state, "transcript": transcript]
        if let error { payload["error"] = error }
        if let permission { payload["permission"] = permission }
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
              let text = String(data: data, encoding: .utf8) else { return }
        let temp = outPath + ".tmp"
        do {
            try text.write(toFile: temp, atomically: false, encoding: .utf8)
            if FileManager.default.fileExists(atPath: outPath) {
                try FileManager.default.removeItem(atPath: outPath)
            }
            try FileManager.default.moveItem(atPath: temp, toPath: outPath)
        } catch {
            try? text.write(toFile: outPath, atomically: false, encoding: .utf8)
        }
    }

    func start() {
        write("starting")
        AVCaptureDevice.requestAccess(for: .audio) { [weak self] allowed in
            DispatchQueue.main.async {
                guard let self else { return }
                guard allowed else {
                    self.fail("Microphone access is needed for Maki to hear you.", permission: "microphone")
                    return
                }
                SFSpeechRecognizer.requestAuthorization { status in
                    DispatchQueue.main.async {
                        guard status == .authorized else {
                            if status == .denied || status == .restricted {
                                self.fail("Speech Recognition access is needed for Maki to hear you.", permission: "speech")
                            } else {
                                self.fail("Speech Recognition is not available right now.")
                            }
                            return
                        }
                        self.beginRecognition()
                    }
                }
            }
        }
    }

    private func beginRecognition() {
        guard let recognizer else {
            fail("Speech Recognition is not available right now.")
            return
        }
        guard recognizer.isAvailable else {
            fail("Speech Recognition is not available right now.")
            return
        }
        guard recognizer.supportsOnDeviceRecognition else {
            fail("On-device dictation is not available for this language.")
            return
        }
        let engine = AVAudioEngine()
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = true
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            fail("No microphone is available.")
            return
        }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            request.append(buffer)
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            fail("Could not open the microphone.")
            return
        }
        self.engine = engine
        self.request = request
        self.startedAt = Date()
        write("listening")
        let task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            DispatchQueue.main.async {
                self?.handle(result: result, error: error)
            }
        }
        self.task = task
        timer = Timer.scheduledTimer(withTimeInterval: 0.12, repeats: true) { [weak self] _ in
            self?.tick()
        }
    }

    private func handle(result: SFSpeechRecognitionResult?, error: Error?) {
        guard !finished else { return }
        if let result {
            let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty, text != transcript {
                transcript = text
                lastSpeechAt = Date()
                write(finishing ? "finishing" : "listening")
            }
            if result.isFinal {
                if finishing {
                    complete()
                } else {
                    finish()
                }
                return
            }
        }
        if let error {
            if finishing || !transcript.isEmpty {
                finish()
            } else {
                let message = error.localizedDescription.isEmpty ? "Speech recognition failed." : error.localizedDescription
                fail(message)
            }
        }
    }

    private func tick() {
        guard !finished, !finishing else { return }
        if FileManager.default.fileExists(atPath: stopPath) {
            try? FileManager.default.removeItem(atPath: stopPath)
            finish()
            return
        }
        let now = Date()
        if now.timeIntervalSince(startedAt) >= maxSeconds {
            finish()
            return
        }
        if let last = lastSpeechAt, now.timeIntervalSince(last) >= silenceSeconds {
            finish()
            return
        }
        if lastSpeechAt == nil, now.timeIntervalSince(startedAt) >= 10.0 {
            finish()
        }
    }

    private func finish() {
        guard !finished, !finishing else { return }
        finishing = true
        write("finishing")
        if let engine {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
        request?.endAudio()
        let work = DispatchWorkItem { [weak self] in
            self?.complete()
        }
        timeoutWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.9, execute: work)
    }

    private func complete() {
        guard !finished else { return }
        finished = true
        timeoutWork?.cancel()
        timeoutWork = nil
        timer?.invalidate()
        timer = nil
        task?.cancel()
        task = nil
        if let engine {
            engine.stop()
        }
        write("done")
        try? FileManager.default.removeItem(atPath: stopPath)
        exit(0)
    }

    private func fail(_ message: String, permission: String? = nil) {
        guard !finished else { return }
        finished = true
        timeoutWork?.cancel()
        timer?.invalidate()
        timer = nil
        task?.cancel()
        if let engine {
            engine.stop()
        }
        write("error", error: message, permission: permission)
        try? FileManager.default.removeItem(atPath: stopPath)
        exit(0)
    }
}

func argument(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
    return args[index + 1]
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

guard let outPath = argument("--out"), let stopPath = argument("--stop") else {
    exit(2)
}
let maxSeconds = TimeInterval(argument("--max-seconds") ?? "30") ?? 30
let silenceSeconds = TimeInterval(argument("--silence") ?? "1.5") ?? 1.5
let controller = VoiceController(
    outPath: outPath,
    stopPath: stopPath,
    maxSeconds: min(60, max(5, maxSeconds)),
    silenceSeconds: min(4, max(0.6, silenceSeconds))
)
DispatchQueue.main.async {
    controller.start()
}
app.run()
