import Carbon.HIToolbox
import OSLog

/// Registers one key chord with macOS. It receives press/release events for
/// that chord and leaves the frontmost application active.
@MainActor
final class GlobalVoiceShortcut {
    private let logger = Logger(subsystem: "com.machina.notch", category: "dictation")
    private let onPress: () -> Void
    private let onRelease: () -> Void
    private var hotKey: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private var held = false

    init(onPress: @escaping () -> Void, onRelease: @escaping () -> Void) {
        self.onPress = onPress
        self.onRelease = onRelease
    }

    func start() {
        guard hotKey == nil else { return }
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
            logger.error("Could not install dictation shortcut handler. OSStatus \(installed)")
            return
        }
        let registered = RegisterEventHotKey(
            UInt32(kVK_ANSI_Grave), UInt32(cmdKey), EventHotKeyID(signature: 0x4D414B49, id: 1),
            target, 0, &hotKey
        )
        if registered == noErr {
            logger.notice("Global Command–Backtick dictation shortcut is registered")
        } else {
            stop()
            logger.error("Could not register global Command–Backtick. OSStatus \(registered)")
        }
    }

    func stop() {
        if let hotKey { UnregisterEventHotKey(hotKey) }
        if let handler { RemoveEventHandler(handler) }
        hotKey = nil
        handler = nil
        held = false
    }

    private func handle(pressed: Bool) {
        guard held != pressed else { return }
        held = pressed
        if pressed { onPress() }
        else { onRelease() }
    }
}
