import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import Vision

// Maki desktop input helper. One JSON request on stdin, one JSON reply on stdout.
// All input is bounded and checks that the intended app is still frontmost.

func reply(_ object: [String: Any]) -> Never {
    if let data = try? JSONSerialization.data(withJSONObject: object, options: []),
       let text = String(data: data, encoding: .utf8) {
        FileHandle.standardOutput.write(Data((text + "\n").utf8))
    }
    exit(0)
}

func fail(_ outcome: String, _ detail: String = "") -> Never {
    reply(["outcome": outcome, "detail": detail])
}

let raw = FileHandle.standardInput.readDataToEndOfFile()
guard let object = try? JSONSerialization.jsonObject(with: raw) as? [String: Any],
      let action = object["action"] as? String else {
    fail("unavailable", "bad request")
}

let bundle = (object["bundle"] as? String) ?? ""
let frontmost = NSWorkspace.shared.frontmostApplication
let frontBundle = frontmost?.bundleIdentifier ?? ""
let frontPid = frontmost?.processIdentifier ?? 0

func appURL(_ bundleID: String) -> URL? {
    NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID)
}

func waitFront(bundleID: String, timeout: TimeInterval = 3.0) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if NSWorkspace.shared.frontmostApplication?.bundleIdentifier == bundleID { return true }
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))
    }
    return NSWorkspace.shared.frontmostApplication?.bundleIdentifier == bundleID
}

func webURL(_ raw: String) -> URL? {
    guard raw.count <= 2048,
          let url = URL(string: raw),
          let scheme = url.scheme, ["http", "https"].contains(scheme),
          let host = url.host, !host.isEmpty,
          url.user == nil, url.password == nil else { return nil }
    return url
}

func openTarget(bundleID: String, url: URL?) -> Bool {
    guard let target = appURL(bundleID) else { return false }
    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    let semaphore = DispatchSemaphore(value: 0)
    if let url {
        NSWorkspace.shared.open([url], withApplicationAt: target, configuration: config) { _, _ in
            semaphore.signal()
        }
    } else {
        if frontBundle == bundleID { return true }
        NSWorkspace.shared.openApplication(at: target, configuration: config) { _, _ in
            semaphore.signal()
        }
    }
    _ = semaphore.wait(timeout: .now() + 4.0)
    return waitFront(bundleID: bundleID)
}

func requireFront() {
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    guard frontBundle == bundle, frontPid > 0 else { fail("changed", "target app is not frontmost") }
}

let keyTable: [String: (CGKeyCode, CGEventFlags)] = [
    "cmd+l": (37, .maskCommand),
    "cmd+a": (0, .maskCommand),
    "cmd+f": (3, .maskCommand),
    "cmd+t": (17, .maskCommand),
    "cmd+w": (13, .maskCommand),
    "return": (36, []),
    "escape": (53, []),
    "tab": (48, []),
    "shift+tab": (48, .maskShift),
    "space": (49, []),
    "backspace": (51, []),
    "up": (126, []),
    "down": (125, []),
    "left": (123, []),
    "right": (124, []),
]

func sendKey(_ name: String) -> Bool {
    guard let (code, flags) = keyTable[name] else { return false }
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else { return false }
        event.flags = flags
        event.post(tap: .cghidEventTap)
    }
    return true
}

func sendText(_ text: String) -> Bool {
    guard !text.isEmpty, text.utf8.count <= 4000 else { return false }
    for scalar in text.unicodeScalars {
        let units = Array(String(scalar).utf16)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down) else { return false }
            units.withUnsafeBufferPointer { buffer in
                event.keyboardSetUnicodeString(stringLength: buffer.count, unicodeString: buffer.baseAddress)
            }
            event.post(tap: .cghidEventTap)
        }
        usleep(1500)
    }
    return true
}

func owner(at point: CGPoint) -> pid_t? {
    var element: AXUIElement?
    guard AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &element) == .success,
          let element else { return nil }
    var pid: pid_t = 0
    guard AXUIElementGetPid(element, &pid) == .success, pid > 0 else { return nil }
    return pid
}

func windowRect(for pid: pid_t, containing point: CGPoint) -> CGRect? {
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
    return windows?.first { window in
        guard (window[kCGWindowOwnerPID as String] as? pid_t) == pid,
              (window[kCGWindowAlpha as String] as? Double ?? 0) > 0,
              let bounds = window[kCGWindowBounds as String] as? [String: Any],
              let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary),
              rect.contains(point) else { return false }
        return true
    }.flatMap { window in
        guard let bounds = window[kCGWindowBounds as String] as? [String: Any] else { return nil }
        return CGRect(dictionaryRepresentation: bounds as CFDictionary)
    }
}

func postMouse(_ type: CGEventType, at point: CGPoint, clicks: Int64 = 1) {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: .left) else { return }
    event.setIntegerValueField(.mouseEventClickState, value: clicks)
    event.post(tap: .cghidEventTap)
}

func movePointer(to target: CGPoint) -> Bool {
    guard owner(at: target) == frontPid else { return false }
    let start = CGEvent(source: nil)?.location ?? target
    let bounds = windowRect(for: frontPid, containing: target)
    let safe = bounds?.insetBy(dx: 1, dy: 1)
    let origin: CGPoint
    if let safe {
        origin = CGPoint(x: min(max(start.x, safe.minX), safe.maxX), y: min(max(start.y, safe.minY), safe.maxY))
    } else {
        origin = start
    }
    let steps = 12
    for index in 1...steps {
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == frontPid else { return false }
        let t = 1 - pow(1 - Double(index) / Double(steps), 3)
        let point = CGPoint(x: origin.x + (target.x - origin.x) * t, y: origin.y + (target.y - origin.y) * t)
        if index % 4 == 0, owner(at: point) != frontPid { return false }
        postMouse(.mouseMoved, at: point, clicks: 0)
        usleep(7000)
    }
    return owner(at: target) == frontPid
}

func focusedElement(pid: pid_t) -> AXUIElement? {
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.4)
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &value) == .success,
          let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return unsafeDowncast(value, to: AXUIElement.self)
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value
}

func readFrontWindowText() -> String? {
    let pid = frontPid
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
    guard let window = windows?.first(where: {
        ($0[kCGWindowOwnerPID as String] as? pid_t) == pid && ($0[kCGWindowLayer as String] as? Int) == 0
    }), let number = window[kCGWindowNumber as String] as? CGWindowID else { return nil }
    let temporary = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("maki-read-\(UUID().uuidString).png")
    let task = Process()
    task.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    task.arguments = ["-x", "-l", String(number), temporary.path]
    task.standardOutput = FileHandle.nullDevice
    task.standardError = FileHandle.nullDevice
    do { try task.run() } catch { return nil }
    task.waitUntilExit()
    defer { try? FileManager.default.removeItem(at: temporary) }
    guard task.terminationStatus == 0,
          let image = NSImage(contentsOf: temporary),
          let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
    do { try handler.perform([request]) } catch { return nil }
    let lines = (request.results ?? []).prefix(80).compactMap { $0.topCandidates(1).first?.string }
    let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    return text.isEmpty ? nil : String(text.prefix(2800))
}

switch action {
case "open":
    guard openTarget(bundleID: bundle, url: nil) else { fail("unavailable", "app unavailable") }
    reply(["outcome": "ok"])
case "navigate":
    guard let address = object["url"] as? String, let url = webURL(address) else { fail("unavailable", "bad url") }
    guard openTarget(bundleID: bundle, url: url) else { fail("unavailable", "app unavailable") }
    reply(["outcome": "ok"])
case "key":
    requireFront()
    guard let name = object["key"] as? String, sendKey(name) else { fail("unavailable", "unknown key") }
    reply(["outcome": "ok"])
case "type":
    requireFront()
    guard let text = object["text"] as? String, sendText(text) else { fail("unavailable", "bad text") }
    reply(["outcome": "ok"])
case "move", "click":
    requireFront()
    guard let x = object["x"] as? Int, let y = object["y"] as? Int else { fail("unavailable", "missing coordinates") }
    let target = CGPoint(x: x, y: y)
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == frontPid else { fail("changed", "focus moved") }
    guard movePointer(to: target) else { fail("changed", "target moved or changed owner") }
    if action == "click" {
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == frontPid else { fail("changed", "focus moved") }
        postMouse(.leftMouseDown, at: target, clicks: 1)
        usleep(18000)
        postMouse(.leftMouseUp, at: target, clicks: 1)
        reply(["outcome": "ok"])
    }
    reply(["outcome": "ok"])
case "scroll":
    requireFront()
    guard let lines = object["lines"] as? Int, lines != 0 else { fail("unavailable", "bad scroll") }
    guard let point = CGEvent(source: nil)?.location, owner(at: point) == frontPid else { fail("changed", "pointer not over target") }
    guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: Int32(lines), wheel2: 0, wheel3: 0) else { fail("unavailable", "scroll failed") }
    event.post(tap: .cghidEventTap)
    reply(["outcome": "ok"])
case "press_control":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    let label = (object["label"] as? String) ?? ""
    guard frontBundle == bundle else { fail("changed", "target app is not frontmost") }
    guard let element = focusedElement(pid: frontPid),
          let role = attribute(element, kAXRoleAttribute as String) as? String,
          [kAXButtonRole, kAXCheckBoxRole, kAXRadioButtonRole].contains(role),
          let title = (attribute(element, kAXTitleAttribute as String) ?? attribute(element, kAXDescriptionAttribute as String)) as? String,
          title == label else { fail("changed", "focused control changed") }
    guard AXUIElementPerformAction(element, kAXPressAction as CFString) == .success else { fail("unknown", "press failed") }
    reply(["outcome": "pressed"])
case "read":
    guard CGPreflightScreenCaptureAccess() else { fail("screen-permission", "Screen recording permission is required") }
    guard frontBundle == bundle else { fail("changed", "target app is not frontmost") }
    if let wait = object["waitMs"] as? Int, wait > 0 { usleep(UInt32(min(wait, 2500)) * 1000) }
    guard let text = readFrontWindowText() else { fail("screen-permission", "No readable window text") }
    reply(["outcome": "ok", "observation": text])
case "screen":
    let screen = NSScreen.main ?? NSScreen.screens.first
    let frame = screen?.frame ?? .zero
    let safeTop = screen?.safeAreaInsets.top ?? 0
    let hasNotch = safeTop > 0
    var notchWidth: CGFloat = 264
    var notchHeight: CGFloat = 32
    if hasNotch {
        notchHeight = max(30, safeTop)
        if let left = screen?.auxiliaryTopLeftArea, let right = screen?.auxiliaryTopRightArea {
            notchWidth = max(140, min(frame.width * 0.42, frame.width - left.width - right.width))
        } else {
            notchWidth = min(220, max(150, frame.width * 0.13))
        }
    }
    reply([
        "outcome": "ok",
        "hasNotch": hasNotch,
        "notchWidth": Double(notchWidth),
        "notchHeight": Double(notchHeight),
        "screenWidth": Double(frame.width),
        "scale": Double(screen?.backingScaleFactor ?? 1),
    ])
default:
    fail("unavailable", "unknown action")
}
