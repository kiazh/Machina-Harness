import AppKit
import CoreGraphics
import ScreenCaptureKit
import Vision

enum ScreenCaptureError: LocalizedError {
    case permissionRequired
    case noDisplay
    case encodingFailed
    case tooLarge
    case noReadableText

    var errorDescription: String? {
        switch self {
        case .permissionRequired: return "Allow Machina Notch in Screen & System Audio Recording, then try again."
        case .noDisplay: return "No display available for capture"
        case .encodingFailed: return "Could not encode the screenshot"
        case .tooLarge: return "Screenshot exceeds the 5 MiB attachment limit"
        case .noReadableText: return "I couldn’t read any text on that screen."
        }
    }
}

/// On-demand display capture. The macOS Screen Recording permission is
/// requested by ScreenCaptureKit on the first call; nothing is captured in the
/// background.
@MainActor
enum ScreenCapture {
    static var isAuthorized: Bool { CGPreflightScreenCaptureAccess() }

    static func requestPermission() {
        guard !isAuthorized, !CGRequestScreenCaptureAccess() else { return }
        guard let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") else { return }
        NSWorkspace.shared.open(url)
    }

    static func recognizedText(in jpeg: Data) async throws -> String {
        try await Task.detached(priority: .userInitiated) {
            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            let handler = VNImageRequestHandler(data: jpeg, options: [:])
            try handler.perform([request])
            let lines = (request.results ?? []).prefix(80)
                .compactMap { $0.topCandidates(1).first?.string }
            let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { throw ScreenCaptureError.noReadableText }
            return String(decoding: text.utf8.prefix(5_990), as: UTF8.self)
        }.value
    }

    static func jpeg() async throws -> Data {
        guard isAuthorized || CGRequestScreenCaptureAccess() else {
            throw ScreenCaptureError.permissionRequired
        }
        let content = try await SCShareableContent.excludingDesktopWindows(
            false,
            onScreenWindowsOnly: true
        )
        let location = NSEvent.mouseLocation
        let preferred = (NSScreen.screens.first { $0.frame.contains(location) } ?? NSScreen.main)?
            .deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
        guard let display = content.displays.first(where: { $0.displayID == preferred?.uint32Value })
            ?? content.displays.first else {
            throw ScreenCaptureError.noDisplay
        }
        let ownApp = content.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: ownApp, exceptingWindows: [])
        return try await captureJPEG(filter: filter, size: CGSize(width: display.width, height: display.height))
    }

    static func readFrontWindow(pid: pid_t) async throws -> String {
        guard isAuthorized else { throw ScreenCaptureError.permissionRequired }
        let rawWindows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        let windows = rawWindows as? [[String: Any]]
        let windowID = windows?.first {
            ($0[kCGWindowOwnerPID as String] as? pid_t) == pid && ($0[kCGWindowLayer as String] as? Int) == 0
        }?[kCGWindowNumber as String] as? CGWindowID
        guard let windowID else { throw ScreenCaptureError.noDisplay }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        guard let window = content.windows.first(where: { $0.windowID == windowID && $0.owningApplication?.processID == pid }),
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            throw ScreenCaptureError.noDisplay
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let jpeg = try await captureJPEG(filter: filter, size: window.frame.size)
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            throw ScreenCaptureError.noDisplay
        }
        return try await recognizedText(in: jpeg)
    }

    private static func captureJPEG(filter: SCContentFilter, size: CGSize) async throws -> Data {
        guard size.width > 0, size.height > 0 else { throw ScreenCaptureError.noDisplay }
        let configuration = SCStreamConfiguration()
        let scale = min(2, 2_560.0 / size.width, 1_600.0 / size.height)
        configuration.width = max(1, Int(size.width * scale))
        configuration.height = max(1, Int(size.height * scale))
        configuration.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(
            contentFilter: filter,
            configuration: configuration
        )
        let representation = NSBitmapImageRep(cgImage: image)
        guard let data = representation.representation(
            using: .jpeg,
            properties: [.compressionFactor: 0.72]
        ) else {
            throw ScreenCaptureError.encodingFailed
        }
        guard data.count <= 5 * 1024 * 1024 else {
            throw ScreenCaptureError.tooLarge
        }
        return data
    }
}
