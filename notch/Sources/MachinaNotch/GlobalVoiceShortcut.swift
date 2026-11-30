import Carbon.HIToolbox
import Combine
import OSLog

/// Registers one global hold-to-talk chord with macOS. It receives press and
/// release events and leaves the frontmost application active. The requested
/// chord is Command–`; if macOS refuses it, the nearest configured alternatives
/// are tried and the exact OS refusal is preserved for the operator.
@MainActor
final class GlobalVoiceShortcut: ObservableObject {
    static let shared = GlobalVoiceShortcut()

    private let logger = Logger(subsystem: "com.machina.notch", category: "shortcut")
    private var onPress: () -> Void = {}
    private var onRelease: () -> Void = {}
    private var hotKey: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private var held = false

    @Published private(set) var status: VoiceShortcutStatus = .load()

    private init() {}

    func configure(onPress: @escaping () -> Void, onRelease: @escaping () -> Void) {
        self.onPress = onPress
        self.onRelease = onRelease
    }

    func start() {
        guard hotKey == nil else { return }
        let requested = VoiceShortcutBinding.configured
        let target = GetApplicationEventTarget()
        let eventTypes = [
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased)),
        ]
        let installed = InstallEventHandler(target, { _, event, userData in
            guard let event, let userData else { return OSStatus(eventNotHandledErr) }
            var key = EventHotKeyID()
            let result = GetEventParameter(
                event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                nil, MemoryLayout<EventHotKeyID>.size, nil, &key
            )
            guard result == noErr, key.signature == 0x4D414B49, key.id == 1 else {
                return OSStatus(eventNotHandledErr)
            }
            let kind = GetEventKind(event)
            let shortcut = Unmanaged<GlobalVoiceShortcut>.fromOpaque(userData).takeUnretainedValue()
            MainActor.assumeIsolated {
                shortcut.handle(pressed: kind == UInt32(kEventHotKeyPressed))
            }
            return noErr
        }, eventTypes.count, eventTypes, Unmanaged.passUnretained(self).toOpaque(), &handler)
        guard installed == noErr else {
            let summary = "Could not install shortcut handler (OSStatus \(installed))"
            logger.error("\(summary, privacy: .public)")
            setStatus(VoiceShortcutStatus(refusals: [summary], summary: summary))
            removeHandler()
            return
        }

        var refusals: [String] = []
        for binding in requested.candidateOrder {
            let registered = RegisterEventHotKey(
                binding.keyCode, binding.modifiers,
                EventHotKeyID(signature: 0x4D414B49, id: 1), target, 0, &hotKey
            )
            if registered == noErr {
                let note = refusals.isEmpty
                    ? "\(binding.label) is registered"
                    : "\(binding.label) is registered after macOS refused \(refusals.joined(separator: "; "))"
                logger.notice("\(note, privacy: .public)")
                setStatus(VoiceShortcutStatus(active: binding, refusals: refusals, summary: note))
                return
            }
            let refusal = "\(binding.label): OSStatus \(registered)"
            logger.error("macOS refused \(refusal, privacy: .public)")
            refusals.append(refusal)
        }

        removeHandler()
        let summary = "No hold-to-talk chord registered. \(refusals.joined(separator: "; "))"
        setStatus(VoiceShortcutStatus(refusals: refusals, summary: summary))
    }

    /// Re-register after the operator changes the configured chord.
    func restart() {
        stop()
        start()
    }

    func stop() {
        if let hotKey { UnregisterEventHotKey(hotKey) }
        removeHandler()
        held = false
    }

    private func removeHandler() {
        if let handler { RemoveEventHandler(handler) }
        hotKey = nil
        handler = nil
    }

    private func setStatus(_ status: VoiceShortcutStatus) {
        self.status = status
        status.persist()
    }

    private func handle(pressed: Bool) {
        guard held != pressed else { return }
        held = pressed
        if pressed { onPress() }
        else { onRelease() }
    }
}
