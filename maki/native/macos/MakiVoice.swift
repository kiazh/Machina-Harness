import AppKit
import AVFoundation
import Foundation
import Speech

// Maki Voice helper. Lives inside a tiny MakiVoice.app bundle so macOS
// attributes microphone and Speech Recognition permission to Maki itself.
// Writes JSON status updates to --out. In --continuous mode, keeps the mic
// open across turns: after a natural silence pause it commits an utterance
// with a monotonically increasing utteranceSeq and immediately starts a fresh
// recognition request so the user can converse and steer hands-free.

final class VoiceController: NSObject {
    let outPath: String
    let stopPath: String
    let maxSeconds: TimeInterval
    let silenceSeconds: TimeInterval
    let continuous: Bool
    private let recognizer = SFSpeechRecognizer(locale: Locale.current)
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var requestLock = NSLock()
    private var timer: Timer?
    private var timeoutWork: DispatchWorkItem?
    private var startedAt = Date()
    private var taskStartedAt = Date()
    private var lastSpeechAt: Date?
    private var transcript = ""
    private var lastUtterance = ""
    private var utteranceSeq: Int = 0
    private var taskGeneration: Int = 0
    private var finishing = false
    private var finished = false

    init(
        outPath: String,
        stopPath: String,
        maxSeconds: TimeInterval,
        silenceSeconds: TimeInterval,
        continuous: Bool
    ) {
        self.outPath = outPath
        self.stopPath = stopPath
        self.maxSeconds = maxSeconds
        self.silenceSeconds = silenceSeconds
        self.continuous = continuous
    }

    private func write(_ state: String, error: String? = nil, permission: String? = nil) {
        var payload: [String: Any] = [
            "state": state,
            "continuous": continuous,
            "transcript": transcript,
            "utteranceSeq": utteranceSeq,
        ]
        if !lastUtterance.isEmpty {
            payload["utterance"] = lastUtterance
        }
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

    private func startRecognitionTask() {
        guard let recognizer else { return }
        taskGeneration += 1
        let gen = taskGeneration
        let oldTask = task
        let oldReq = request
        let nextReq = SFSpeechAudioBufferRecognitionRequest()
        nextReq.shouldReportPartialResults = true
        nextReq.requiresOnDeviceRecognition = true
        requestLock.lock()
        request = nextReq
        requestLock.unlock()
        oldReq?.endAudio()
        oldTask?.cancel()
        taskStartedAt = Date()
        task = recognizer.recognitionTask(with: nextReq) { [weak self] result, error in
            DispatchQueue.main.async {
                self?.handle(generation: gen, result: result, error: error)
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
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            fail("No microphone is available.")
            return
        }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            guard let self else { return }
            self.requestLock.lock()
            let current = self.request
            self.requestLock.unlock()
            current?.append(buffer)
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            fail("Could not open the microphone.")
            return
        }
        self.engine = engine
        self.startedAt = Date()
        startRecognitionTask()
        write("listening")
        timer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            self?.tick()
        }
    }

    private func commitContinuousUtterance() {
        let committed = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        transcript = ""
        lastSpeechAt = nil
        if !committed.isEmpty {
            utteranceSeq += 1
            lastUtterance = committed
        }
        startRecognitionTask()
        write("listening")
    }

    private func handle(generation: Int, result: SFSpeechRecognitionResult?, error: Error?) {
        guard !finished, generation == taskGeneration else { return }
        if let result {
            let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty, text != transcript {
                transcript = text
                lastSpeechAt = Date()
                write(finishing ? "finishing" : "listening")
            }
            if result.isFinal {
                if continuous && !finishing {
                    commitContinuousUtterance()
                } else if finishing {
                    complete()
                } else {
                    finish()
                }
                return
            }
        }
        if let error {
            if continuous && !finishing {
                // On-device recognizer periodically ends a task on silence or limit;
                // commit anything spoken and rotate cleanly without dropping voice mode.
                commitContinuousUtterance()
                return
            }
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
        if continuous {
            if let last = lastSpeechAt, now.timeIntervalSince(last) >= silenceSeconds {
                commitContinuousUtterance()
                return
            }
            // Rotate the speech task before Apple's ~60s per-task limit when idle.
            if lastSpeechAt == nil, now.timeIntervalSince(taskStartedAt) >= 48.0 {
                startRecognitionTask()
            }
            return
        }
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
        requestLock.lock()
        let activeReq = request
        request = nil
        requestLock.unlock()
        activeReq?.endAudio()
        let work = DispatchWorkItem { [weak self] in
            self?.complete()
        }
        timeoutWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + (continuous ? 0.45 : 1.5), execute: work)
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

func printPermissionStatus() {
    let micStatus: String
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: micStatus = "authorized"
    case .denied: micStatus = "denied"
    case .restricted: micStatus = "restricted"
    case .notDetermined: micStatus = "notDetermined"
    @unknown default: micStatus = "unknown"
    }
    let speechStatus: String
    switch SFSpeechRecognizer.authorizationStatus() {
    case .authorized: speechStatus = "authorized"
    case .denied: speechStatus = "denied"
    case .restricted: speechStatus = "restricted"
    case .notDetermined: speechStatus = "notDetermined"
    @unknown default: speechStatus = "unknown"
    }
    let payload: [String: String] = ["microphone": micStatus, "speech": speechStatus]
    if let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
       let text = String(data: data, encoding: .utf8) {
        print(text)
        fflush(stdout)
    }
}

if CommandLine.arguments.contains("--check-permissions") {
    printPermissionStatus()
    exit(0)
}

if CommandLine.arguments.contains("--request-permissions") {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    DispatchQueue.main.async {
        let emit = {
            printPermissionStatus()
            exit(0)
        }
        let requestSpeech = {
            if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
                SFSpeechRecognizer.requestAuthorization { _ in
                    DispatchQueue.main.async { emit() }
                }
            } else {
                emit()
            }
        }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in
                DispatchQueue.main.async { requestSpeech() }
            }
        } else {
            requestSpeech()
        }
    }
    app.run()
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

guard let outPath = argument("--out"), let stopPath = argument("--stop") else {
    exit(2)
}
let continuous = CommandLine.arguments.contains("--continuous")
let maxSeconds = TimeInterval(argument("--max-seconds") ?? "30") ?? 30
let silenceSeconds = TimeInterval(argument("--silence") ?? "1.1") ?? 1.1
let controller = VoiceController(
    outPath: outPath,
    stopPath: stopPath,
    maxSeconds: min(60, max(5, maxSeconds)),
    silenceSeconds: min(4, max(0.5, silenceSeconds)),
    continuous: continuous
)
DispatchQueue.main.async {
    controller.start()
}
app.run()
