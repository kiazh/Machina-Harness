import AppKit
import AVFoundation
@preconcurrency import ApplicationServices
import CoreGraphics
import Speech

/// Live macOS permission state for the four capabilities the notch actually
/// uses. Nothing here is a preference: values come from the same TCC APIs the
/// feature code uses, and "request" always goes through the real system prompt
/// or the matching Privacy & Security pane.
@MainActor
final class MakiSystemAccess: ObservableObject {
    static let shared = MakiSystemAccess()

    enum Kind: String, CaseIterable, Identifiable {
        case accessibility
        case screenRecording
        case microphone
        case speechRecognition

        var id: String { rawValue }

        var title: String {
            switch self {
            case .accessibility: return "Accessibility"
            case .screenRecording: return "Screen Recording"
            case .microphone: return "Microphone"
            case .speechRecognition: return "Speech Recognition"
            }
        }

        var detail: String {
            switch self {
            case .accessibility:
                return "Lets Maki read the focused control and press a reviewed button or checkbox for you."
            case .screenRecording:
                return "Lets Maki look at your screen when you use the camera button or approve a reviewed read."
            case .microphone:
                return "Opens the microphone only while you dictate."
            case .speechRecognition:
                return "Turns held-to-talk dictation into text on device."
            }
        }

        var pane: String {
            switch self {
            case .accessibility: return "Privacy_Accessibility"
            case .screenRecording: return "Privacy_ScreenCapture"
            case .microphone: return "Privacy_Microphone"
            case .speechRecognition: return "Privacy_SpeechRecognition"
            }
        }

        var requestedKey: String { "maki.systemAccess.requested.\(rawValue)" }
    }

    enum Status: Equatable {
        case granted
        case denied
        case notRequested
        case restricted
        case unknown

        var label: String {
            switch self {
            case .granted: return "Granted"
            case .denied: return "Denied"
            case .notRequested: return "Not requested"
            case .restricted: return "Restricted"
            case .unknown: return "Unknown"
            }
        }

        var isGranted: Bool { self == .granted }

        var needsRequest: Bool { self == .notRequested }
    }

    @Published private(set) var statuses: [Kind: Status] = [:]

    init() {
        refresh()
    }

    var grantedCount: Int {
        Kind.allCases.filter { statuses[$0]?.isGranted == true }.count
    }

    func status(_ kind: Kind) -> Status {
        statuses[kind] ?? .unknown
    }

    func refresh() {
        let next = Dictionary(uniqueKeysWithValues: Kind.allCases.map { ($0, read($0)) })
        // The permissions page refreshes every few seconds. Publishing an
        // identical dictionary would rebuild its whole body for nothing.
        if next != statuses { statuses = next }
    }

    /// Fire the real TCC prompt the first time, then fall back to the exact
    /// Privacy & Security pane. No API can grant these on the user's behalf.
    func request(_ kind: Kind) {
        switch kind {
        case .accessibility:
            if AXIsProcessTrusted() {
                refresh()
                return
            }
            if Self.wasRequested(kind) {
                openSettings(kind)
            } else {
                Self.markRequested(kind)
                let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
                _ = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
            }
        case .screenRecording:
            if CGPreflightScreenCaptureAccess() {
                refresh()
                return
            }
            if Self.wasRequested(kind) {
                openSettings(kind)
            } else {
                Self.markRequested(kind)
                if !CGRequestScreenCaptureAccess() { openSettings(kind) }
            }
        case .microphone:
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized:
                refresh()
            case .notDetermined:
                Self.markRequested(kind)
                AVCaptureDevice.requestAccess(for: .audio) { @Sendable _ in
                    Task { @MainActor [weak self] in self?.refresh() }
                }
            default:
                openSettings(kind)
            }
        case .speechRecognition:
            switch SFSpeechRecognizer.authorizationStatus() {
            case .authorized:
                refresh()
            case .notDetermined:
                Self.markRequested(kind)
                SFSpeechRecognizer.requestAuthorization { @Sendable _ in
                    Task { @MainActor [weak self] in self?.refresh() }
                }
            default:
                openSettings(kind)
            }
        }
        refresh()
        scheduleRefresh()
    }

    func openSettings(_ kind: Kind) {
        let modern = "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?\(kind.pane)"
        let legacy = "x-apple.systempreferences:com.apple.preference.security?\(kind.pane)"
        for path in [modern, legacy] {
            if let url = URL(string: path), NSWorkspace.shared.open(url) { return }
        }
        openPrivacySettings()
    }

    func openPrivacySettings() {
        let modern = "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension"
        let legacy = "x-apple.systempreferences:com.apple.preference.security?Privacy"
        for path in [modern, legacy] {
            if let url = URL(string: path), NSWorkspace.shared.open(url) { return }
        }
        if let fallback = URL(string: "x-apple.systempreferences:com.apple.preference.security") {
            NSWorkspace.shared.open(fallback)
        }
    }

    /// If macOS has not listed this copy of the app yet, the user can add the
    /// exact running bundle with the + button in System Settings.
    func showAppInFinder() {
        NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])
    }

    nonisolated static func markRequested(_ kind: Kind) {
        UserDefaults.standard.set(true, forKey: kind.requestedKey)
    }

    private static func wasRequested(_ kind: Kind) -> Bool {
        UserDefaults.standard.bool(forKey: kind.requestedKey)
    }

    private func read(_ kind: Kind) -> Status {
        switch kind {
        case .accessibility:
            if AXIsProcessTrusted() { return .granted }
            return Self.wasRequested(kind) ? .denied : .notRequested
        case .screenRecording:
            if CGPreflightScreenCaptureAccess() { return .granted }
            return Self.wasRequested(kind) ? .denied : .notRequested
        case .microphone:
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized: return .granted
            case .denied: return .denied
            case .notDetermined: return .notRequested
            case .restricted: return .restricted
            @unknown default: return .unknown
            }
        case .speechRecognition:
            switch SFSpeechRecognizer.authorizationStatus() {
            case .authorized: return .granted
            case .denied: return .denied
            case .notDetermined: return .notRequested
            case .restricted: return .restricted
            @unknown default: return .unknown
            }
        }
    }

    private func scheduleRefresh() {
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .milliseconds(800))
            self?.refresh()
            try? await Task.sleep(for: .seconds(2))
            self?.refresh()
        }
    }
}
