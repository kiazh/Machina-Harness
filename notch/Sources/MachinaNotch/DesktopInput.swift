import AppKit
import Carbon.HIToolbox
import CoreGraphics

@MainActor
enum DesktopInput {
    static var delivering = false
    enum Failure: Error { case changed, unavailable, permission }

    static func run(
        _ steps: [DesktopStep], in bundle: String,
        stillAuthorized: () async throws -> Bool
    ) async -> (outcome: String, count: Int, observation: String?) {
        var done = 0
        var observation: String?
        do {
            for step in steps {
                guard try await stillAuthorized() else { throw Failure.changed }
                if step.action == "open" {
                    try await open(bundle)
                } else if step.action == "navigate" {
                    guard let address = step.url,
                          address.count <= 2_048,
                          let url = URL(string: address, encodingInvalidCharacters: false),
                          url.absoluteString == address,
                          let scheme = url.scheme, scheme == "http" || scheme == "https",
                          let host = url.host(), !host.isEmpty,
                          url.user() == nil, url.password() == nil,
                          url.port.map({ (1...65_535).contains($0) }) ?? true
                    else { throw Failure.unavailable }
                    try await open(bundle, url: url)
                } else if step.action == "read" {
                    let waitMs = step.waitMs ?? 250
                    if waitMs > 0 { try await Task.sleep(for: .milliseconds(waitMs)) }
                    guard try await stillAuthorized(),
                          let front = NSWorkspace.shared.frontmostApplication,
                          front.bundleIdentifier == bundle else { throw Failure.changed }
                    let text = try await ScreenCapture.readFrontWindow(pid: front.processIdentifier)
                    guard try await stillAuthorized() else { throw Failure.changed }
                    observation = String(text.prefix(2800))
                } else {
                    guard FocusedControl.isAuthorized else { throw Failure.permission }
                    guard let front = NSWorkspace.shared.frontmostApplication,
                          front.bundleIdentifier == bundle else { throw Failure.changed }
                    try input(step, pid: front.processIdentifier)
                }
                done += 1
                if done < steps.count && step.action != "open" && step.action != "navigate" {
                    try await Task.sleep(for: .milliseconds(55))
                }
            }
            return ("pressed", done, observation)
        } catch ScreenCaptureError.permissionRequired {
            return ("screen-permission", done, nil)
        } catch Failure.permission {
            return ("permission", done, nil)
        } catch Failure.changed {
            return ("changed", done, nil)
        } catch {
            return ("unknown", done, nil)
        }
    }

    private static func open(_ bundle: String, url: URL? = nil) async throws {
        let workspace = NSWorkspace.shared
        if url == nil && workspace.frontmostApplication?.bundleIdentifier == bundle { return }
        guard let appURL = workspace.urlForApplication(withBundleIdentifier: bundle) else {
            throw Failure.unavailable
        }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        let app = if let url {
            try await workspace.open([url], withApplicationAt: appURL, configuration: config)
        } else {
            try await workspace.openApplication(at: appURL, configuration: config)
        }
        for _ in 0..<24 {
            if workspace.frontmostApplication?.processIdentifier == app.processIdentifier { return }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw Failure.changed
    }

    private static func input(_ step: DesktopStep, pid: pid_t) throws {
        switch step.action {
        case "key":
            guard let key = step.key, let (code, flags) = keys[key] else { throw Failure.unavailable }
            try keyboard(code, flags: flags, pid: pid)
        case "type":
            guard let text = step.text else { throw Failure.unavailable }
            for character in text {
                try keyboard(0, text: Array(String(character).utf16), pid: pid)
            }
        case "move", "click":
            guard let x = step.x, let y = step.y else { throw Failure.unavailable }
            let point = CGPoint(x: x, y: y)
            guard owner(at: point) == pid else { throw Failure.changed }
            let events: [CGEventType] = step.action == "move" ? [.mouseMoved] : [.leftMouseDown, .leftMouseUp]
            for event in events {
                guard let input = CGEvent(mouseEventSource: nil, mouseType: event, mouseCursorPosition: point, mouseButton: .left) else {
                    throw Failure.unavailable
                }
                input.post(tap: .cghidEventTap)
            }
        case "scroll":
            guard let lines = step.lines, let point = CGEvent(source: nil)?.location,
                  owner(at: point) == pid else { throw Failure.changed }
            guard let input = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: Int32(lines), wheel2: 0, wheel3: 0) else {
                throw Failure.unavailable
            }
            input.post(tap: .cghidEventTap)
        default:
            throw Failure.unavailable
        }
    }

    private static func keyboard(_ code: CGKeyCode, flags: CGEventFlags = [], text: [UInt16] = [], pid: pid_t) throws {
        for pressed in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: pressed) else {
                throw Failure.unavailable
            }
            event.flags = flags
            if !text.isEmpty {
                text.withUnsafeBufferPointer {
                    event.keyboardSetUnicodeString(stringLength: $0.count, unicodeString: $0.baseAddress)
                }
            }
            event.postToPid(pid)
        }
    }

    private static func owner(at point: CGPoint) -> pid_t? {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        return windows?.first { window in
            guard let bounds = window[kCGWindowBounds as String] as? [String: Any],
                  let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary),
                  (window[kCGWindowAlpha as String] as? Double ?? 0) > 0 else { return false }
            return rect.contains(point)
        }?[kCGWindowOwnerPID as String] as? pid_t
    }

    private static let keys: [String: (CGKeyCode, CGEventFlags)] = [
        "cmd+l": (CGKeyCode(kVK_ANSI_L), .maskCommand), "cmd+a": (CGKeyCode(kVK_ANSI_A), .maskCommand),
        "cmd+f": (CGKeyCode(kVK_ANSI_F), .maskCommand), "cmd+t": (CGKeyCode(kVK_ANSI_T), .maskCommand),
        "cmd+w": (CGKeyCode(kVK_ANSI_W), .maskCommand), "return": (CGKeyCode(kVK_Return), []),
        "tab": (CGKeyCode(kVK_Tab), []), "shift+tab": (CGKeyCode(kVK_Tab), .maskShift),
        "escape": (CGKeyCode(kVK_Escape), []), "space": (CGKeyCode(kVK_Space), []),
        "backspace": (CGKeyCode(kVK_Delete), []), "up": (CGKeyCode(kVK_UpArrow), []),
        "down": (CGKeyCode(kVK_DownArrow), []), "left": (CGKeyCode(kVK_LeftArrow), []),
        "right": (CGKeyCode(kVK_RightArrow), []),
    ]
}
