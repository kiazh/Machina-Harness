import AppKit
import ApplicationServices
import Carbon.HIToolbox
import Combine
import CoreGraphics
import Foundation
import OSLog

/// A pure matcher shared by Carbon, NSEvent monitors and the CGEvent tap. It
/// keeps the same physical chord from being interpreted differently depending
/// on which app owns the keyboard.
private final class ShortcutMatchBox: @unchecked Sendable {
    let binding: VoiceShortcutBinding

    init(_ binding: VoiceShortcutBinding) { self.binding = binding }

    private var keyCode: UInt16 { UInt16(truncatingIfNeeded: binding.keyCode) }
    var loggableKeyCode: Int64 { Int64(keyCode) }

    func matches(event: NSEvent) -> Bool {
        guard event.keyCode == keyCode else { return false }
        return event.modifierFlags.intersection([.command, .option, .control, .shift])
            == Self.nsFlags(binding.modifiers)
    }

    func matches(cgEvent event: CGEvent) -> Bool {
        guard event.getIntegerValueField(.keyboardEventKeycode) == Int64(keyCode) else { return false }
        return event.flags.intersection([.maskCommand, .maskAlternate, .maskControl, .maskShift])
            == Self.cgFlags(binding.modifiers)
    }

    static func nsFlags(_ raw: UInt32) -> NSEvent.ModifierFlags {
        var flags: NSEvent.ModifierFlags = []
        if raw & UInt32(cmdKey) != 0 { flags.insert(.command) }
        if raw & UInt32(optionKey) != 0 { flags.insert(.option) }
        return flags
    }

    static func cgFlags(_ raw: UInt32) -> CGEventFlags {
        var flags: CGEventFlags = []
        if raw & UInt32(cmdKey) != 0 { flags.insert(.maskCommand) }
        if raw & UInt32(optionKey) != 0 { flags.insert(.maskAlternate) }
        return flags
    }
}

/// Registers one global hold-to-talk chord with macOS. Carbon owns the primary
/// registration, while local/global NSEvent monitors and a listen-only CGEvent
/// tap route around apps or focused text fields that swallow the chord. Every
/// route funnels through the same `held` latch, so one physical press starts
/// exactly one dictation session and one release ends it.
@MainActor
final class GlobalVoiceShortcut: ObservableObject {
    static let shared = GlobalVoiceShortcut()

    private let logger = Logger(subsystem: "com.machina.notch", category: "shortcut")
    private var onPress: () -> Void = {}
    private var onRelease: () -> Void = {}
    private var hotKey: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private var held = false

    private var localKeyMonitor: Any?
    private var globalKeyMonitor: Any?
    private var keyTap: CFMachPort?
    private var tapSource: CFRunLoopSource?
    private var matchBox: ShortcutMatchBox?
    private let debugEnabled = ProcessInfo.processInfo.environment["MACHINA_NOTCH_DEBUG"] == "1"

    @Published private(set) var status: VoiceShortcutStatus = .load()

    private init() {}

    private func debugLog(_ message: String) {
        guard debugEnabled else { return }
        FileHandle.standardError.write(Data("[shortcut] \(message)\n".utf8))
    }

    /// A listen-only tap observes the chord before a text field or a modal can
    /// consume it. `userInfo` carries the immutable matcher; the callback never
    /// touches MainActor state directly.
    private static let tapCallback: CGEventTapCallBack = { _, type, event, userInfo in
        guard let userInfo else { return Unmanaged.passUnretained(event) }
        let box = Unmanaged<ShortcutMatchBox>.fromOpaque(userInfo).takeUnretainedValue()
        if event.getIntegerValueField(.keyboardEventKeycode) == box.loggableKeyCode {
            let seenType = type == .keyDown ? "down" : (type == .keyUp ? "up" : "other")
            let flags = event.flags.rawValue
            Task { @MainActor in
                GlobalVoiceShortcut.shared.debugLog("tap saw \(seenType) key=\(box.loggableKeyCode) flags=\(flags)")
            }
        }
        if box.matches(cgEvent: event) {
            let pressed = type == .keyDown
            Task { @MainActor in GlobalVoiceShortcut.shared.handleExternal(pressed: pressed) }
        }
        return Unmanaged.passUnretained(event)
    }

    func configure(onPress: @escaping () -> Void, onRelease: @escaping () -> Void) {
        self.onPress = onPress
        self.onRelease = onRelease
    }

    func start() {
        guard hotKey == nil else { return }
        let requested = VoiceShortcutBinding.configured
        debugLog("configured key=\(requested.keyCode) mods=\(requested.modifiers)")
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
                debugLog("registered key=\(binding.keyCode) mods=\(binding.modifiers)")
                let note = refusals.isEmpty
                    ? "\(binding.label) is registered"
                    : "\(binding.label) is registered after macOS refused \(refusals.joined(separator: "; "))"
                logger.notice("\(note, privacy: .public)")
                setStatus(VoiceShortcutStatus(active: binding, refusals: refusals, summary: note))
                debugLog("registered \(binding.label); installing fallbacks")
                installFallbacks(for: binding)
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
        removeFallbacks()
        removeHandler()
        held = false
    }

    /// Called by the Carbon handler, the NSEvent monitors and the CGEvent tap.
    /// The latch makes all of them idempotent for one physical press/release.
    func handleExternal(pressed: Bool) {
        handle(pressed: pressed)
    }

    private func installFallbacks(for binding: VoiceShortcutBinding) {
        removeFallbacks()
        let box = ShortcutMatchBox(binding)
        matchBox = box

        localKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp]) { [weak self] event in
            if box.matches(event: event) {
                Task { @MainActor in self?.handleExternal(pressed: event.type == .keyDown) }
            }
            return event
        }
        globalKeyMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.keyDown, .keyUp]) { [weak self] event in
            if box.matches(event: event) {
                Task { @MainActor in self?.handleExternal(pressed: event.type == .keyDown) }
            }
        }

        let mask: CGEventMask = (1 << CGEventType.keyDown.rawValue) | (1 << CGEventType.keyUp.rawValue)
        guard let port = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .listenOnly,
            eventsOfInterest: mask,
            callback: Self.tapCallback,
            userInfo: Unmanaged.passUnretained(box).toOpaque()
        ) else {
            // CGEventTapCreate has no NSError out-parameter. The precise reason
            // available here is that creation returned nil plus the current
            // Accessibility trust state, which is what gates the tap.
            let trusted = AXIsProcessTrusted()
            let detail = "CGEventTapCreate returned nil; AXIsProcessTrusted=\(trusted)"
            let note = "\(detail); using Carbon + global NSEvent monitor"
            logger.notice("Keyboard event tap unavailable: \(detail, privacy: .public)")
            debugLog(note)
            appendRouteNote(note)
            return
        }
        let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, port, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: port, enable: true)
        keyTap = port
        tapSource = source
        let enabled = CGEvent.tapIsEnabled(tap: port)
        let note = "CG tap \(enabled ? "active" : "disabled") · global NSEvent monitor \(globalKeyMonitor == nil ? "missing" : "active") · AXIsProcessTrusted=\(AXIsProcessTrusted())"
        debugLog(note)
        appendRouteNote(note)
    }

    /// Settings and diagnostics show one line that includes the Carbon result
    /// and every fallback route actually installed for this process.
    private func appendRouteNote(_ note: String) {
        let current = status
        let summary = current.summary.contains(note)
            ? current.summary
            : "\(current.summary) · \(note)"
        setStatus(VoiceShortcutStatus(
            active: current.active,
            refusals: current.refusals,
            summary: summary
        ))
    }

    private func removeFallbacks() {
        if let localKeyMonitor { NSEvent.removeMonitor(localKeyMonitor) }
        localKeyMonitor = nil
        if let globalKeyMonitor { NSEvent.removeMonitor(globalKeyMonitor) }
        globalKeyMonitor = nil
        if let keyTap {
            CGEvent.tapEnable(tap: keyTap, enable: false)
            if let tapSource { CFRunLoopRemoveSource(CFRunLoopGetMain(), tapSource, .commonModes) }
            CFMachPortInvalidate(keyTap)
        }
        keyTap = nil
        tapSource = nil
        matchBox = nil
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
        debugLog("event pressed=\(pressed) held=\(held)")
        guard held != pressed else { return }
        held = pressed
        if pressed { onPress() }
        else { onRelease() }
    }
}
