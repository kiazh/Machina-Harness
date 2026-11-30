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
        MakiSystemAccess.shared.request(.screenRecording)
    }

    static func recognizedText(in jpeg: Data) async throws -> String {
        try await recognizedText(in: jpeg, window: nil)
    }

    private static func recognizedText(in jpeg: Data, window: CGRect?) async throws -> String {
        try await Task.detached(priority: .userInitiated) {
            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            let handler = VNImageRequestHandler(data: jpeg, options: [:])
            try handler.perform([request])
            let lines = (request.results ?? []).prefix(80).compactMap { observation -> String? in
                guard let text = observation.topCandidates(1).first?.string else { return nil }
                guard let window else { return text }
                let box = observation.boundingBox
                let x = window.minX + box.midX * window.width
                let y = window.minY + (1 - box.midY) * window.height
                return "[\(Int(x.rounded())), \(Int(y.rounded()))] \(text)"
            }
            let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { throw ScreenCaptureError.noReadableText }
            return String(decoding: text.utf8.prefix(5_990), as: UTF8.self)
        }.value
    }

    static func jpeg() async throws -> Data {
        guard isAuthorized else {
            // Only an undetermined TCC state may show the system prompt. A
            // denial goes through MakiSystemAccess's Settings path exactly once.
            if MakiSystemAccess.shared.status(.screenRecording).needsRequest {
                MakiSystemAccess.shared.request(.screenRecording)
            }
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
        guard let original = frontWindow(pid: pid) else { throw ScreenCaptureError.noDisplay }
        let windowID = original.id
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        guard let window = content.windows.first(where: { $0.windowID == windowID && $0.owningApplication?.processID == pid }),
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            throw ScreenCaptureError.noDisplay
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let jpeg = try await captureJPEG(filter: filter, size: window.frame.size, singleWindow: true)
        let text = try await recognizedText(in: jpeg, window: original.frame)
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              let current = frontWindow(pid: pid),
              current.id == original.id, current.frame == original.frame else {
            throw ScreenCaptureError.noDisplay
        }
        return text
    }

    private static func frontWindow(pid: pid_t) -> (id: CGWindowID, frame: CGRect)? {
        let rawWindows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        let windows = rawWindows as? [[String: Any]]
        guard let window = windows?.first(where: {
            ($0[kCGWindowOwnerPID as String] as? pid_t) == pid && ($0[kCGWindowLayer as String] as? Int) == 0
        }), let id = window[kCGWindowNumber as String] as? CGWindowID,
            let bounds = window[kCGWindowBounds as String] as? [String: Any],
            let frame = CGRect(dictionaryRepresentation: bounds as CFDictionary) else { return nil }
        return (id, frame)
    }

    private static func captureJPEG(
        filter: SCContentFilter, size: CGSize, singleWindow: Bool = false
    ) async throws -> Data {
        guard size.width > 0, size.height > 0 else { throw ScreenCaptureError.noDisplay }
        let configuration = SCStreamConfiguration()
        let scale = min(2, 2_560.0 / size.width, 1_600.0 / size.height)
        configuration.width = max(1, Int(size.width * scale))
        configuration.height = max(1, Int(size.height * scale))
        configuration.showsCursor = false
        configuration.ignoreShadowsSingleWindow = singleWindow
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
