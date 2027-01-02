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

// Persistent helper mode for latency-sensitive automation (one JSON request
// per line on stdin, one JSON reply per line on stdout). This avoids paying
// process spawn + helper cold start per cursor action. One-shot mode below is
// unchanged.
func writeServerReply(_ object: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: object),
       let text = String(data: data, encoding: .utf8) {
        FileHandle.standardOutput.write(Data((text + "\n").utf8))
    }
}

func serverRequest(_ object: [String: Any]) -> [String: Any] {
    guard AXIsProcessTrusted() else { return ["outcome": "permission", "detail": "Accessibility permission is required"] }
    guard let action = object["action"] as? String else { return ["outcome": "unavailable", "detail": "bad request"] }
    switch action {
    case "global_move":
        guard let x = number(object["x"]), let y = number(object["y"]) else { return ["outcome": "unavailable", "detail": "missing coordinates"] }
        glideMove(to: CGPoint(x: x, y: y))
        return ["outcome": "ok"]
    case "global_click":
        var target = CGEvent(source: nil)?.location ?? .zero
        if let x = number(object["x"]), let y = number(object["y"]) {
            target = CGPoint(x: x, y: y)
            glideMove(to: target)
        }
        let buttonName = (object["button"] as? String) ?? "left"
        let count = max(1, min(2, (object["count"] as? Int) ?? 1))
        let (downType, upType, button): (CGEventType, CGEventType, CGMouseButton) = {
            switch buttonName {
            case "right": return (.rightMouseDown, .rightMouseUp, .right)
            case "middle": return (.otherMouseDown, .otherMouseUp, .center)
            default: return (.leftMouseDown, .leftMouseUp, .left)
            }
        }()
        for index in 1...count {
            postButton(downType, at: target, button: button, clicks: Int64(index))
            usleep(16000)
            postButton(upType, at: target, button: button, clicks: Int64(index))
            if index < count { usleep(45000) }
        }
        usleep(7000)
        return ["outcome": "ok"]
    case "global_scroll":
        let dy = max(-200, min(200, (object["dy"] as? Int) ?? 0))
        let dx = max(-200, min(200, (object["dx"] as? Int) ?? 0))
        guard dy != 0 || dx != 0 else { return ["outcome": "unavailable", "detail": "bad scroll"] }
        guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: Int32(dy), wheel2: Int32(dx), wheel3: 0) else { return ["outcome": "unavailable", "detail": "scroll failed"] }
        event.post(tap: .cghidEventTap)
        return ["outcome": "ok"]
    case "global_key":
        guard let chord = object["chord"] as? String, !chord.isEmpty, pressChord(chord, holdMs: max(0, min(8000, (object["holdMs"] as? Int) ?? 0))) else { return ["outcome": "unavailable", "detail": "unknown key"] }
        return ["outcome": "ok"]
    case "global_key_down":
        guard let chord = object["chord"] as? String, let (code, flags) = parseChord(chord), postKey(code, flags: flags, down: true) else { return ["outcome": "unavailable", "detail": "unknown key"] }
        usleep(6000)
        return ["outcome": "ok"]
    case "global_key_up":
        guard let chord = object["chord"] as? String, let (code, flags) = parseChord(chord), postKey(code, flags: flags, down: false) else { return ["outcome": "unavailable", "detail": "unknown key"] }
        releaseModifiers(flags)
        return ["outcome": "ok"]
    case "global_type":
        guard let text = object["text"] as? String, !text.isEmpty, sendText(text) else { return ["outcome": "unavailable", "detail": "bad text"] }
        return ["outcome": "ok"]
    case "frontmost":
        let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        if let windows = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] {
            for window in windows {
                guard let layer = window[kCGWindowLayer as String] as? Int, layer == 0,
                      let pid = window[kCGWindowOwnerPID as String] as? Int32,
                      let app = NSRunningApplication(processIdentifier: pid) else { continue }
                let name = app.localizedName ?? (window[kCGWindowOwnerName as String] as? String) ?? ""
                let bundle = app.bundleIdentifier ?? ""
                if !name.isEmpty || !bundle.isEmpty {
                    return ["outcome": "ok", "name": name, "bundle_id": bundle]
                }
            }
        }
        return ["outcome": "unavailable", "detail": "no frontmost window"]
    default:
        return ["outcome": "unavailable", "detail": "unknown action"]
    }
}

func runServer() -> Never {
    while let line = readLine(strippingNewline: true) {
        if line.isEmpty { continue }
        guard let data = line.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            writeServerReply(["outcome": "unavailable", "detail": "bad request"])
            continue
        }
        writeServerReply(serverRequest(object))
    }
    exit(0)
}

if CommandLine.arguments.contains("--server") {
    runServer()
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

func releaseModifiers(_ flags: CGEventFlags) {
    let modifiers: [(CGEventFlags, CGKeyCode)] = [
        (.maskCommand, 55), (.maskShift, 56), (.maskAlternate, 58), (.maskControl, 59),
    ]
    for (flag, code) in modifiers where flags.contains(flag) {
        if let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) {
            up.flags = []
            up.post(tap: .cghidEventTap)
        }
    }
    usleep(12000)
}

func sendKey(_ name: String) -> Bool {
    guard let (code, flags) = keyTable[name] else { return false }
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else { return false }
        event.flags = flags
        event.post(tap: .cghidEventTap)
        usleep(12000)
    }
    releaseModifiers(flags)
    return true
}

// Maki's own cursor motion: a fast, human-looking glide (quick launch, long
// smooth deceleration, slight arc). Used when Maki acts for the operator;
// paint batches keep batchMove for deterministic stroke throughput.
func glideMove(to target: CGPoint) {
    let start = CGEvent(source: nil)?.location ?? target
    let dx = target.x - start.x
    let dy = target.y - start.y
    let distance = hypot(dx, dy)
    if distance < 0.6 {
        postButton(.mouseMoved, at: target, button: .left)
        return
    }
    let duration = min(0.21, max(0.06, 0.05 + Double(distance) * 0.00021))
    let frames = max(5, Int(duration * 120.0))
    let arcSign: CGFloat = (dx * 0.6 + dy) >= 0 ? 1 : -1
    let arc = min(20.0, distance * 0.04) * arcSign
    let nx = -dy / distance
    let ny = dx / distance
    let started = Date()
    for index in 1...frames {
        let t = CGFloat(index) / CGFloat(frames)
        // Fast ballistic launch with a soft, natural deceleration.
        let eased = 1 - pow(1 - t, 2.4)
        let bow = CGFloat(sin(Double.pi * Double(t)))
        let point = CGPoint(
            x: start.x + dx * eased + nx * arc * bow,
            y: start.y + dy * eased + ny * arc * bow
        )
        postButton(.mouseMoved, at: point, button: .left)
        let deadline = started.addingTimeInterval(duration * Double(t))
        let wait = deadline.timeIntervalSinceNow
        if wait > 0 { usleep(UInt32(min(wait, 0.02) * 1_000_000)) }
    }
    postButton(.mouseMoved, at: target, button: .left)
}

func glideCheck(to target: CGPoint) -> Bool {
    guard owner(at: target) == frontPid else { return false }
    glideMove(to: target)
    return owner(at: target) == frontPid
}

func smoothMove(to target: CGPoint, steps: Int = 14) {
    let start = CGEvent(source: nil)?.location ?? target
    for index in 1...steps {
        let t = 1 - pow(1 - Double(index) / Double(steps), 3)
        let point = CGPoint(x: start.x + (target.x - start.x) * t, y: start.y + (target.y - start.y) * t)
        if let event = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left) {
            event.post(tap: .cghidEventTap)
        }
        usleep(4500)
    }
}

func batchMove(to target: CGPoint, maxSteps: Int = 5) {
    let start = CGEvent(source: nil)?.location ?? target
    let distance = hypot(target.x - start.x, target.y - start.y)
    if distance < 0.75 {
        postButton(.mouseMoved, at: target, button: .left)
        usleep(1400)
        return
    }
    let steps = max(1, min(maxSteps, Int(distance / 44.0) + 1))
    for index in 1...steps {
        let t = CGFloat(index) / CGFloat(steps)
        let eased = 1 - pow(1 - t, 2)
        let point = CGPoint(x: start.x + (target.x - start.x) * eased, y: start.y + (target.y - start.y) * eased)
        postButton(.mouseMoved, at: point, button: .left)
        usleep(1300)
    }
}

func postButton(_ type: CGEventType, at point: CGPoint, button: CGMouseButton, clicks: Int64 = 1) {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: button) else { return }
    event.setIntegerValueField(.mouseEventClickState, value: clicks)
    event.post(tap: .cghidEventTap)
}

func keyCodeFor(_ token: String) -> CGKeyCode? {
    let lower = token.lowercased()
    if let (code, _) = keyTable[lower] { return code }
    let letters: [String: CGKeyCode] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
        "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
        "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
        "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36, "enter": 36,
        "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
        "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "delete": 51, "backspace": 51,
        "escape": 53, "esc": 53, "forwarddelete": 117, "home": 115, "end": 119,
        "pageup": 116, "pagedown": 121, "f1": 122, "f2": 120, "f3": 99, "f4": 118,
        "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    ]
    return letters[lower]
}

func parseChord(_ chord: String) -> (CGKeyCode, CGEventFlags)? {
    var flags: CGEventFlags = []
    var keyToken = ""
    for raw in chord.lowercased().split(separator: "+") {
        let token = String(raw).trimmingCharacters(in: .whitespaces)
        switch token {
        case "cmd", "command", "meta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "option", "opt": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        case "fn": flags.insert(.maskSecondaryFn)
        default: keyToken = token
        }
    }
    guard !keyToken.isEmpty, let code = keyCodeFor(keyToken) else { return nil }
    return (code, flags)
}

func postKey(_ code: CGKeyCode, flags: CGEventFlags, down: Bool) -> Bool {
    guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else { return false }
    event.flags = flags
    event.post(tap: .cghidEventTap)
    return true
}

func pressChord(_ chord: String, holdMs: Int = 0) -> Bool {
    guard let (code, flags) = parseChord(chord) else { return false }
    guard postKey(code, flags: flags, down: true) else { return false }
    usleep(UInt32(max(15000, holdMs * 1000)))
    guard postKey(code, flags: flags, down: false) else { return false }
    releaseModifiers(flags)
    return true
}

func number(_ value: Any?) -> Double? {
    if let number = value as? NSNumber { return number.doubleValue }
    return nil
}

func sendText(_ text: String) -> Bool {
    guard !text.isEmpty, text.utf8.count <= 4000 else { return false }
    // Chrome coalesces/drops synthetic unicode key events posted only ~1.5 ms
    // apart when the page is busy (observed: "Alex" arriving as "A").
    // A ~6 ms down/up cadence stays fast (160 chars/s) and types every glyph.
    for scalar in text.unicodeScalars {
        let units = Array(String(scalar).utf16)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down) else { return false }
            event.flags = []
            units.withUnsafeBufferPointer { buffer in
                event.keyboardSetUnicodeString(stringLength: buffer.count, unicodeString: buffer.baseAddress)
            }
            event.post(tap: .cghidEventTap)
            usleep(down ? 600 : 5200)
        }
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
    guard glideCheck(to: target) else { fail("changed", "target moved or changed owner") }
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
case "global_move":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    guard let x = number(object["x"]), let y = number(object["y"]) else { fail("unavailable", "missing coordinates") }
    glideMove(to: CGPoint(x: x, y: y))
    reply(["outcome": "ok"])
case "global_click":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    let buttonName = (object["button"] as? String) ?? "left"
    let count = max(1, min(2, (object["count"] as? Int) ?? 1))
    var target = CGEvent(source: nil)?.location ?? .zero
    if let x = number(object["x"]), let y = number(object["y"]) {
        target = CGPoint(x: x, y: y)
        glideMove(to: target)
    }
    let (downType, upType, button): (CGEventType, CGEventType, CGMouseButton) = {
        switch buttonName {
        case "right": return (.rightMouseDown, .rightMouseUp, .right)
        case "middle": return (.otherMouseDown, .otherMouseUp, .center)
        default: return (.leftMouseDown, .leftMouseUp, .left)
        }
    }()
    for click in 1...count {
        postButton(downType, at: target, button: button, clicks: Int64(click))
        usleep(24000)
        postButton(upType, at: target, button: button, clicks: Int64(click))
        if click < count { usleep(55000) }
    }
    reply(["outcome": "ok"])
case "global_scroll":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    let dy = max(-200, min(200, (object["dy"] as? Int) ?? 0))
    let dx = max(-200, min(200, (object["dx"] as? Int) ?? 0))
    guard dy != 0 || dx != 0 else { fail("unavailable", "bad scroll") }
    guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: Int32(dy), wheel2: Int32(dx), wheel3: 0) else { fail("unavailable", "scroll failed") }
    event.post(tap: .cghidEventTap)
    reply(["outcome": "ok"])
case "global_key":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    guard let chord = object["chord"] as? String, !chord.isEmpty else { fail("unavailable", "missing chord") }
    guard pressChord(chord) else { fail("unavailable", "unknown key") }
    reply(["outcome": "ok"])
case "global_type":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    guard let text = object["text"] as? String, !text.isEmpty, sendText(text) else { fail("unavailable", "bad text") }
    reply(["outcome": "ok"])
case "paint_batch":
    guard AXIsProcessTrusted() else { fail("permission", "Accessibility permission is required") }
    guard let actions = object["actions"] as? [[String: Any]], !actions.isEmpty, actions.count <= 1500 else { fail("unavailable", "bad paint batch") }
    let started = Date()
    func pointFrom(_ raw: Any) -> CGPoint? {
        guard let pair = raw as? [Any], pair.count >= 2, let x = number(pair[0]), let y = number(pair[1]) else { return nil }
        return CGPoint(x: x, y: y)
    }
    for action in actions {
        let kind = (action["kind"] as? String) ?? "click"
        let pause = max(0, min(80, (action["pauseMs"] as? Int) ?? 8))
        if kind == "click" {
            guard let x = number(action["x"]), let y = number(action["y"]) else { continue }
            let target = CGPoint(x: x, y: y)
            batchMove(to: target)
            postButton(.leftMouseDown, at: target, button: .left)
            usleep(2800)
            postButton(.leftMouseUp, at: target, button: .left)
            usleep(UInt32(pause) * 1000 + 700)
        } else if kind == "drag" {
            guard let rawPoints = action["points"] as? [Any] else { continue }
            let points = rawPoints.compactMap { pointFrom($0) }
            let precise = (action["precise"] as? Bool) ?? false
            guard let first = points.first, points.count >= 2 else { continue }
            batchMove(to: first, maxSteps: 4)
            usleep(800)
            postButton(.leftMouseDown, at: first, button: .left)
            usleep(1900)
            var last = first
            for point in points.dropFirst() {
                let distance = hypot(point.x - last.x, point.y - last.y)
                let steps = points.count > 2 ? 1 : max(1, min(2, Int(distance / 60.0) + 1))
                for index in 1...steps {
                    let t = CGFloat(index) / CGFloat(steps)
                    let current = CGPoint(x: last.x + (point.x - last.x) * t, y: last.y + (point.y - last.y) * t)
                    postButton(.leftMouseDragged, at: current, button: .left)
                    usleep(precise ? 8500 : 1200)
                }
                last = point
            }
            postButton(.leftMouseUp, at: last, button: .left)
            usleep(900)
            // Duplicate mouse-up: if WebKit coalesced the first one into the
            // last drag, this guarantees the stroke closes before the cursor
            // leaves the canvas.
            postButton(.leftMouseUp, at: last, button: .left)
            usleep(UInt32(pause) * 1000 + 700)
        }
    }
    let elapsed = Int(Date().timeIntervalSince(started) * 1000)
    reply(["outcome": "ok", "count": actions.count, "elapsedMs": elapsed])
case "screen":
    let screen = NSScreen.main ?? NSScreen.screens.first
    let frame = screen?.frame ?? .zero
    let safeTop = screen?.safeAreaInsets.top ?? 0
    let hasNotch = safeTop > 0
    var hardwareNotchWidth: CGFloat = 0
    var earWidth: CGFloat = 0
    var notchWidth: CGFloat = 156
    var notchHeight: CGFloat = 32
    if hasNotch {
        notchHeight = max(30, safeTop)
        if let left = screen?.auxiliaryTopLeftArea, let right = screen?.auxiliaryTopRightArea {
            hardwareNotchWidth = max(140, min(frame.width * 0.36, frame.width - left.width - right.width))
        } else {
            hardwareNotchWidth = min(210, max(160, frame.width * 0.13))
        }
        // Extend black eye wings outside both sides of the physical Apple notch
        // so Maki's eyes wrap cleanly around the camera housing instead of
        // being hidden underneath it.
        earWidth = 36
        notchWidth = min(frame.width * 0.46, hardwareNotchWidth + earWidth * 2)
    }
    reply([
        "outcome": "ok",
        "hasNotch": hasNotch,
        "hardwareNotchWidth": Double(hardwareNotchWidth),
        "earWidth": Double(earWidth),
        "notchWidth": Double(notchWidth),
        "notchHeight": Double(notchHeight),
        "screenWidth": Double(frame.width),
        "scale": Double(screen?.backingScaleFactor ?? 1),
    ])
default:
    fail("unavailable", "unknown action")
}
