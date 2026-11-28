import AppKit
@preconcurrency import ApplicationServices

/// Best-effort identity of the frontmost app. Screen pixels are only read
/// for an explicit capture and the app's selected text stays in that app.
@MainActor
enum ContextSensor {
    static func snapshot() -> [String: String] {
        guard let app = NSWorkspace.shared.frontmostApplication else { return [:] }
        return [
            "app": app.localizedName ?? "",
            "bundle": app.bundleIdentifier ?? "",
        ]
    }
}

@MainActor
struct FocusedControl: Identifiable {
    static var isAuthorized: Bool { AXIsProcessTrusted() }

    static func requestPermission() {
        guard !isAuthorized else { return }
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        _ = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
        guard let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") else { return }
        NSWorkspace.shared.open(url)
    }

    let id = UUID()
    let label: String
    let application: String
    private let pid: pid_t
    private let element: AXUIElement

    enum ControlError: LocalizedError {
        case permissionRequired, unavailable, changed, actionFailed

        var errorDescription: String? {
            switch self {
            case .permissionRequired: return "Allow Machina Notch in System Settings → Accessibility, then try again."
            case .unavailable: return "Focus a named button or checkbox in the other app first."
            case .changed: return "The focused control changed. Review the new target before pressing it."
            case .actionFailed: return "The application could not confirm the press."
            }
        }
    }

    static func capture(in app: NSRunningApplication?) throws -> FocusedControl {
        if !isAuthorized {
            requestPermission()
            throw ControlError.permissionRequired
        }
        guard let app, app.processIdentifier != ProcessInfo.processInfo.processIdentifier,
              let element = focused(in: app.processIdentifier),
              let role = attribute(element, kAXRoleAttribute) as? String,
              [kAXButtonRole, kAXCheckBoxRole, kAXRadioButtonRole].contains(role),
              let title = (attribute(element, kAXTitleAttribute) ?? attribute(element, kAXDescriptionAttribute)) as? String,
              !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw ControlError.unavailable
        }
        return FocusedControl(label: title, application: app.localizedName ?? "the application",
                              pid: app.processIdentifier, element: element)
    }

    func press(whileFrontmost: Bool = false) throws {
        guard Self.isAuthorized else { throw ControlError.permissionRequired }
        if whileFrontmost, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid {
            throw ControlError.changed
        }
        guard let current = Self.focused(in: pid), CFEqual(current, element),
              let currentLabel = (Self.attribute(current, kAXTitleAttribute)
                  ?? Self.attribute(current, kAXDescriptionAttribute)) as? String,
              currentLabel == label else { throw ControlError.changed }
        guard AXUIElementPerformAction(current, kAXPressAction as CFString) == .success else {
            throw ControlError.actionFailed
        }
    }

    private static func focused(in pid: pid_t) -> AXUIElement? {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.4)
        guard let value = attribute(app, kAXFocusedUIElementAttribute),
              CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        return unsafeDowncast(value, to: AXUIElement.self)
    }

    private static func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value
    }
}
