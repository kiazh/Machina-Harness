import AppKit
import ApplicationServices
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
            var index = 0
            while index < steps.count {
                let step = steps[index]
                guard try await stillAuthorized() else { throw Failure.changed }
                // open → navigate is one activation, not two. The combined
                // call lands the complete URL directly in the requested app.
                if step.action == "open",
                   index + 1 < steps.count,
                   steps[index + 1].action == "navigate",
                   let address = steps[index + 1].url,
                   let url = webURL(address) {
                    try await open(bundle, url: url)
                    done += 2
                    index += 2
                    continue
                }
                if step.action == "open" {
                    try await open(bundle)
                } else if step.action == "navigate" {
                    guard let address = step.url, let url = webURL(address) else {
                        throw Failure.unavailable
                    }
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
                    try await input(step, pid: front.processIdentifier)
                }
                done += 1
                if done < steps.count && step.action != "open" && step.action != "navigate" {
                    try await Task.sleep(for: .milliseconds(55))
                }
                index += 1
            }
            return ("pressed", done, observation)
        } catch ScreenCaptureError.permissionRequired {
            return ("screen-permission", done, nil)
        } catch Failure.permission {
            return ("permission", done, nil)
        } catch Failure.changed {
            return ("changed", done, nil)
        } catch Failure.unavailable {
            return ("unavailable", done, nil)
        } catch {
            return ("unknown", done, nil)
        }
    }

    private static func webURL(_ address: String) -> URL? {
        guard address.count <= 2_048,
              let url = URL(string: address, encodingInvalidCharacters: false),
              url.absoluteString == address,
              let scheme = url.scheme, scheme == "http" || scheme == "https",
              let host = url.host(), !host.isEmpty,
              url.user() == nil, url.password() == nil,
              url.port.map({ (1...65_535).contains($0) }) ?? true
        else { return nil }
        return url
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
        // A cold browser launch can take more than a second on a busy Mac.
        // Wait up to three seconds before calling the activation a failure.
        for _ in 0..<60 {
            if workspace.frontmostApplication?.processIdentifier == app.processIdentifier { return }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw Failure.changed
    }

    private static func input(_ step: DesktopStep, pid: pid_t) async throws {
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
            let target = CGPoint(x: x, y: y)
            guard owner(at: target) == pid else { throw Failure.changed }
            let start = CGEvent(source: nil)?.location ?? target
            let bounds = windowRect(for: pid, containing: target)
            for (index, point) in pointerPath(from: start, to: target, inside: bounds).enumerated() {
                guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
                    throw Failure.changed
                }
                // A few honest owner checks along the path catch a window that
                // moved or lost key while the pointer was travelling.
                if index % 4 == 0, owner(at: point) != pid { throw Failure.changed }
                guard let move = CGEvent(
                    mouseEventSource: nil, mouseType: .mouseMoved,
                    mouseCursorPosition: point, mouseButton: .left
                ) else { throw Failure.unavailable }
                move.post(tap: .cghidEventTap)
                try await Task.sleep(for: .milliseconds(stepDelay))
            }
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
                  owner(at: target) == pid else { throw Failure.changed }
            if step.action == "click" {
                for type in [CGEventType.leftMouseDown, .leftMouseUp] {
                    guard let click = CGEvent(
                        mouseEventSource: nil, mouseType: type,
                        mouseCursorPosition: target, mouseButton: .left
                    ) else { throw Failure.unavailable }
                    click.post(tap: .cghidEventTap)
                }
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

    /// 12 small moves over ~160 ms, ease-out. Points are clamped to the target
    /// app's own window so a path from outside never lands an event on another
    /// app or the desktop.
    private static let pointerSteps = 12
    private static let stepDelay: Int64 = 14

    private static func pointerPath(
        from start: CGPoint, to target: CGPoint, inside bounds: CGRect?
    ) -> [CGPoint] {
        guard let bounds, bounds.width > 2, bounds.height > 2 else {
            return (1...pointerSteps).map { index in
                let t = easeOut(Double(index) / Double(pointerSteps))
                return CGPoint(
                    x: start.x + (target.x - start.x) * t,
                    y: start.y + (target.y - start.y) * t
                )
            }
        }
        let safe = bounds.insetBy(dx: 1, dy: 1)
        let origin = CGPoint(
            x: min(max(start.x, safe.minX), safe.maxX),
            y: min(max(start.y, safe.minY), safe.maxY)
        )
        return (1...pointerSteps).map { index in
            let t = easeOut(Double(index) / Double(pointerSteps))
            return CGPoint(
                x: origin.x + (target.x - origin.x) * t,
                y: origin.y + (target.y - origin.y) * t
            )
        }
    }

    private static func easeOut(_ t: Double) -> CGFloat {
        CGFloat(1 - pow(1 - min(max(t, 0), 1), 3))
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
        // Composited window bounds include transparent Dock and notch surfaces.
        // Ask macOS which accessibility element actually owns the point.
        var element: AXUIElement?
        guard AXUIElementCopyElementAtPosition(
            AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &element
        ) == .success, let element else { return nil }
        var pid: pid_t = 0
        guard AXUIElementGetPid(element, &pid) == .success, pid > 0 else { return nil }
        return pid
    }

    private static func windowRect(for pid: pid_t, containing point: CGPoint) -> CGRect? {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        return windows?.first { window in
            guard (window[kCGWindowOwnerPID as String] as? pid_t) == pid,
                  let bounds = window[kCGWindowBounds as String] as? [String: Any],
                  let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary),
                  (window[kCGWindowAlpha as String] as? Double ?? 0) > 0 else { return false }
            return rect.contains(point)
        }.flatMap { window in
            guard let bounds = window[kCGWindowBounds as String] as? [String: Any] else { return nil }
            return CGRect(dictionaryRepresentation: bounds as CFDictionary)
        }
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
