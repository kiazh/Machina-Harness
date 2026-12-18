import AppKit
import Combine
import os
import QuartzCore
import ServiceManagement
import SwiftUI

extension Notification.Name {
    /// Coalesced pointer updates replace a 70 ms polling loop in the eyes.
    static let makiPointerDidMove = Notification.Name("com.machina.notch.pointerDidMove")
}

private final class NotchPanel: NSPanel {
    /// Key status is only granted once the island is expanded. Hovering must
    /// never steal focus from the frontmost app.
    ///
    /// AppKit reads this from outside a Swift task (menu tracking restores the
    /// previous key window via a delayed perform), so the override must be
    /// nonisolated or Swift 6 injects a MainActor executor check that crashes.
    nonisolated(unsafe) var acceptsKeyStatus = false

    nonisolated override var canBecomeKey: Bool { acceptsKeyStatus }
    nonisolated override var canBecomeMain: Bool { false }
}

final class IslandHostingView<Content: View>: NSHostingView<Content> {
    private var frameLink: CADisplayLink?

    /// The panel is non-activating, so the first click must be delivered to
    /// the SwiftUI island rather than merely bringing the window forward.
    nonisolated override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        installFrameLinkIfNeeded()
        // Retry once the panel finishes assembling in case no screen was
        // resolvable during the first callback.
        guard frameLink == nil else { return }
        DispatchQueue.main.async { [weak self] in self?.installFrameLinkIfNeeded() }
    }

    private func installFrameLinkIfNeeded() {
        guard ProcessInfo.processInfo.environment["MACHINA_NOTCH_FRAME_LOG"] == "1" else { return }
        guard frameLink == nil else { return }
        // An NSView display link pauses when the panel is occluded (for
        // example by another always-on-top island). The screen link keeps
        // sampling the real main-thread cadence for the debug run.
        guard let screen = window?.screen ?? NSScreen.main else { return }
        let link = screen.displayLink(target: self, selector: #selector(frameTick(_:)))
        link.add(to: .main, forMode: .common)
        frameLink = link
    }

    @objc private func frameTick(_ link: CADisplayLink) {
        FrameMetrics.shared.record(link.timestamp)
    }
}

/// Debug-only main-thread frame source. Enabled with MACHINA_NOTCH_FRAME_LOG=1;
/// writes p95/max and >50 ms stalls to /tmp/machina-frames.log every 5 s.
@MainActor
final class FrameMetrics {
    static let shared = FrameMetrics()
    private var last: CFTimeInterval = 0
    private var intervals: [Double] = []
    private var lastFlush = Date()

    func record(_ timestamp: CFTimeInterval) {
        defer { last = timestamp }
        guard last > 0 else { return }
        let ms = (timestamp - last) * 1_000
        guard ms > 0, ms < 2_000 else { return }
        intervals.append(ms)
        if intervals.count >= 900 || Date().timeIntervalSince(lastFlush) >= 5 {
            flush()
        }
    }

    private func flush() {
        guard !intervals.isEmpty else { return }
        let sorted = intervals.sorted()
        let p95 = sorted[min(sorted.count - 1, Int(Double(sorted.count) * 0.95))]
        let stalls = intervals.filter { $0 > 50 }.count
        let line = String(
            format: "frames=%d p50=%.2fms p95=%.2fms max=%.2fms stalls>50ms=%d\n",
            intervals.count, sorted[sorted.count / 2], p95, sorted.last ?? 0, stalls
        )
        if let data = line.data(using: .utf8) {
            let url = URL(fileURLWithPath: "/tmp/machina-frames.log")
            if let handle = try? FileHandle(forWritingTo: url) {
                handle.seekToEndOfFile()
                handle.write(data)
                try? handle.close()
            } else {
                try? data.write(to: url)
            }
        }
        intervals.removeAll(keepingCapacity: true)
        lastFlush = Date()
    }
}

private final class HoverTrackingView: NSView {
    nonisolated(unsafe) var onHoverEvent: (@Sendable (Bool) -> Void)?

    init(frame: NSRect, onHoverEvent: @escaping @Sendable (Bool) -> Void) {
        self.onHoverEvent = onHoverEvent
        super.init(frame: frame)
        let area = NSTrackingArea(
            rect: .zero,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    // AppKit can deliver tracking callbacks outside a Swift task. These
    // overrides must be nonisolated; they only call a Sendable closure that
    // hops to the main runloop and never touches SwiftUI state themselves.
    nonisolated override func mouseEntered(with event: NSEvent) {
        onHoverEvent?(true)
    }

    nonisolated override func mouseExited(with event: NSEvent) {
        onHoverEvent?(false)
    }

    nonisolated override func mouseMoved(with event: NSEvent) {
        onHoverEvent?(true)
    }

    /// Keep clicks flowing to the SwiftUI hosting view underneath.
    nonisolated override func hitTest(_ point: NSPoint) -> NSView? {
        nil
    }
}

@MainActor
final class NotchPanelController: NSObject, NSMenuDelegate, DesktopPanelYielding {
    private let panel: NotchPanel
    private let model = NotchModel()
    private var statusItem: NSStatusItem?
    private var statusMenu: NSMenu?
    private var screen: NSScreen?
    private var metrics = IslandMetrics()
    private var monitors: [Any] = []
    private var systemObservers: [(center: NotificationCenter, token: NSObjectProtocol)] = []
    private var cancellables = Set<AnyCancellable>()
    private var glanceWork: DispatchWorkItem?
    private var glanceHideWork: DispatchWorkItem?
    private var collapseWork: DispatchWorkItem?
    private var menuOpen = false
    private var modalWindowOpen = false
    private var suppressHover = false
    private var previousApp: NSRunningApplication?
    private var lastInsideIsland: Bool?
    private var lastPointerPoint: NSPoint?
    private var lastPointerPostAt: TimeInterval = 0
    private var lastBlockedReason = ""
    private var cameraClickConsumed = false
    private var lastCameraEventTimestamp: TimeInterval = 0
    /// The only shell intent. SwiftUI reads `model.expanded`; every writer goes
    /// through `setExpanded`, so a rapid toggle retargets one transition instead
    /// of queuing another one on a later runloop turn.
    private var desiredExpanded = false
    private var pendingCameraPressEvent: Int?
    private var suppressActivationCollapseUntil: TimeInterval = 0
    private var hoverEvaluationScheduled = false
    private var shellSignpostWork: DispatchWorkItem?
    private var shellConvergenceWork: DispatchWorkItem?
    private var voiceReplyWatchWork: DispatchWorkItem?
    private var prewarmedShell = false
    private let shortcut = GlobalVoiceShortcut.shared

    private let glanceDelay: TimeInterval = 0.52
    private let glanceHideDelay: TimeInterval = 0.32
    private let hoverCollapseDelay: TimeInterval = 0.52
    private let debugEnabled = ProcessInfo.processInfo.environment["MACHINA_NOTCH_DEBUG"] == "1"
    private let measureMode = ProcessInfo.processInfo.environment["MACHINA_NOTCH_MEASURE"] == "1"
    private let signposter = OSSignposter(subsystem: "com.machina.notch", category: "island")

    func debugLog(_ message: @autoclosure () -> String) {
        // Autoclosure: callers pass interpolated diagnostics, and building
        // those strings is only acceptable when debugging is on.
        guard debugEnabled else { return }
        FileHandle.standardError.write(Data("[notch] \(message())\n".utf8))
    }

    override init() {
        let initialScreen = Self.preferredScreen()
        screen = initialScreen
        metrics = initialScreen.map(IslandMetrics.read(from:)) ?? IslandMetrics()
        panel = NotchPanel(
            contentRect: NSRect(origin: .zero, size: metrics.panelSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        super.init()

        shortcut.configure(
            onPress: { [weak self] in self?.startPushToTalk() },
            onRelease: { [weak self] in self?.finishPushToTalk() }
        )
        VoiceInput.shared.onFinal = { [weak self] text in
            guard let self else { return }
            self.model.send(spoken: true, dictation: text)
            self.showSpokenReply()
            self.model.voiceReplyPinned = true
            VoiceInput.shared.acknowledgeFinal()
        }
        VoiceInput.shared.onPartial = { [weak self] text in
            self?.model.draft = text
        }

        DesktopPressRequest.panelYielder = self
        configurePanel()
        model.metrics = metrics
        installStatusItem()
        observeModel()
        installMonitors()
        observeSystem()
        applyLayout()
        updateStatusItem()
    }

    // MARK: - Lifecycle

    func show() {
        applyLayout()
        NSApp.unhide(nil)
        panel.acceptsKeyStatus = false
        panel.orderFrontRegardless()
        model.start()
        shortcut.start()
        DispatchQueue.main.async { [weak self] in
            self?.scheduleHoverEvaluation()
            self?.prewarmExpandedShell()
        }
    }

    /// Build the expanded page once while the panel is transparent. This warms
    /// SwiftUI's first layout/font/glyph caches so the operator's first expand
    /// does not pay the full cold cost.
    private func prewarmExpandedShell() {
        guard !prewarmedShell else { return }
        prewarmedShell = true
        let alpha = panel.alphaValue
        panel.alphaValue = 0
        setExpanded(true, activate: false, restoreFocus: false)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.20) { [weak self] in
            guard let self else { return }
            self.setExpanded(false, activate: false, restoreFocus: false)
            self.panel.alphaValue = alpha
            self.scheduleHoverEvaluation()
        }
    }

    func hide() {
        collapse(restoreFocus: true)
        panel.orderOut(nil)
    }

    func shutDown() {
        shortcut.stop()
        model.stop()
        cancelCollapse()
        cancelVoiceReplyWatch()
        glanceWork?.cancel()
        glanceHideWork?.cancel()
        shellSignpostWork?.cancel()
        shellConvergenceWork?.cancel()
        for monitor in monitors { NSEvent.removeMonitor(monitor) }
        monitors.removeAll()
        for observer in systemObservers { observer.center.removeObserver(observer.token) }
        systemObservers.removeAll()
        cancellables.removeAll()
        if let statusItem {
            NSStatusBar.system.removeStatusItem(statusItem)
            self.statusItem = nil
            statusMenu = nil
        }
    }

    /// One physical-camera action, shared by the AppKit click monitors and the
    /// real SwiftUI buttons used by keyboard and VoiceOver. Global and local
    /// monitors can deliver the same click twice; the timestamp identifies one
    /// physical press, and the state change happens on this runloop turn.
    func toggleCamera(event: NSEvent? = nil) {
        if let event, event.timestamp > 0 {
            guard abs(event.timestamp - lastCameraEventTimestamp) > 0.0001 else { return }
            lastCameraEventTimestamp = event.timestamp
        }
        guard !cameraClickConsumed else { return }
        cameraClickConsumed = true
        if !desiredExpanded {
            // A camera click activates the panel. The activation observer must
            // not treat the resulting app handoff as "user switched away".
            suppressActivationCollapseUntil = Date().timeIntervalSinceReferenceDate + 0.6
        }
        setExpanded(!desiredExpanded, activate: !desiredExpanded, restoreFocus: false)
    }

    /// Global press: start the shared dictation session and expose the small
    /// listening surface without activating the panel or the app.
    private func startPushToTalk() {
        debugLog("push-to-talk press from page state")
        model.voiceReplyPinned = false
        cancelVoiceReplyWatch()
        model.hideGlance()
        if desiredExpanded {
            setExpanded(false, activate: false, restoreFocus: true)
        }
        VoiceInput.shared.start()
        panel.orderFrontRegardless()
        scheduleHoverEvaluation()
    }

    /// Global release: stop the microphone and let recognition deliver its
    /// final transcript to the shared send path.
    private func finishPushToTalk() {
        debugLog("push-to-talk release")
        VoiceInput.shared.stop()
    }

    /// A finished spoken turn opens Talk in the background so the reply is
    /// visible while the operator's own app keeps focus.
    func showSpokenReply() {
        model.shellWidth = metrics.expandedWidth
        setExpanded(true, activate: false, restoreFocus: false)
        model.showTalkTick += 1
        scheduleVoiceReplyWatch()
    }

    private func scheduleVoiceReplyWatch() {
        cancelVoiceReplyWatch()
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.model.voiceReplyPinned else { return }
            self.model.voiceReplyPinned = false
            self.voiceReplyWatchWork = nil
            if !self.panel.isKeyWindow { self.collapse(restoreFocus: false) }
        }
        voiceReplyWatchWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 45, execute: work)
    }

    private func cancelVoiceReplyWatch() {
        voiceReplyWatchWork?.cancel()
        voiceReplyWatchWork = nil
    }

    var isExpandedAndKey: Bool {
        model.expanded && panel.isKeyWindow
    }

    // MARK: - Panel

    private func configurePanel() {
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isMovable = false
        panel.isMovableByWindowBackground = false
        panel.hidesOnDeactivate = false
        panel.isFloatingPanel = true
        panel.becomesKeyOnlyIfNeeded = false
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue + 3)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.animationBehavior = .none
        panel.acceptsMouseMovedEvents = true
        panel.ignoresMouseEvents = true

        let container = NSView(frame: NSRect(origin: .zero, size: metrics.panelSize))
        container.wantsLayer = true
        container.layer?.backgroundColor = NSColor.clear.cgColor

        let hosting = IslandHostingView(rootView: NotchView(model: model, controller: self))
        hosting.frame = container.bounds
        hosting.autoresizingMask = [.width, .height]
        hosting.sizingOptions = []
        hosting.wantsLayer = true
        hosting.layer?.backgroundColor = NSColor.clear.cgColor
        container.addSubview(hosting)

        // Hover lives in AppKit, not SwiftUI. The tracking overlay sits above
        // the hosting view but returns nil from hitTest, so buttons still work.
        // Its callbacks only schedule a main-runloop evaluation.
        let tracking = HoverTrackingView(frame: container.bounds) { [weak self] _ in
            DispatchQueue.main.async { self?.scheduleHoverEvaluation() }
        }
        tracking.autoresizingMask = [.width, .height]
        container.addSubview(tracking)

        panel.contentView = container
        panel.contentView?.wantsLayer = true
        panel.contentView?.layer?.backgroundColor = NSColor.clear.cgColor
    }

    private func applyLayout() {
        screen = Self.preferredScreen()
        if let screen {
            metrics = IslandMetrics.read(from: screen)
        } else {
            metrics = IslandMetrics()
        }
        model.metrics = metrics
        updatePanelFrame()
        scheduleHoverEvaluation()
    }

    private func updatePanelFrame(compact: Bool = false) {
        guard let screen else { return }
        // Expanded always owns the full canvas. A desktop delivery may ask for
        // the smaller physical window, but that request must never win against
        // a live expand intent.
        let useCompact = ShellFramePolicy.useCompactFrame(
            requestedCompact: compact, expanded: desiredExpanded
        )
        let target = useCompact ? metrics.deliveryFrame(in: screen) : metrics.windowFrame(in: screen)
        if panel.frame.equalTo(target) { return }
        // The panel is one fixed canvas for every island state. Only layout
        // changes (screen/scale) or a delivery yield move it.
        panel.setFrame(target, display: true)
    }

    // MARK: - Expand / collapse

    func expand(activate: Bool = true) {
        setExpanded(true, activate: activate, restoreFocus: false)
    }

    func collapse(restoreFocus: Bool = true) {
        setExpanded(false, activate: false, restoreFocus: restoreFocus)
    }

    /// The single writer for shell state. `desiredExpanded` is the owner; the
    /// published model value is its mirror for SwiftUI. Callers never queue a
    /// delayed state change, so back-to-back clicks retarget the same morph.
    private func setExpanded(_ target: Bool, activate: Bool, restoreFocus: Bool) {
        MakiHoverCoordinator.shared.reset()
        model.suppressRefreshUntil = Date().addingTimeInterval(0.55)
        glanceWork?.cancel()
        glanceWork = nil
        glanceHideWork?.cancel()
        glanceHideWork = nil
        collapseWork?.cancel()
        collapseWork = nil
        shellConvergenceWork?.cancel()
        shellConvergenceWork = nil
        if !target {
            cancelVoiceReplyWatch()
            model.voiceReplyPinned = false
        }

        // An interrupted transition must not leave a stale "end" signpost.
        shellSignpostWork?.cancel()
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if target {
            signposter.emitEvent("island.expand.begin")
        } else {
            signposter.emitEvent("island.collapse.begin")
        }
        let work = DispatchWorkItem { [signposter] in
            if target {
                signposter.emitEvent("island.expand.end")
            } else {
                signposter.emitEvent("island.collapse.end")
            }
        }
        shellSignpostWork = work

        if desiredExpanded == target {
            // Even a redundant intent must repair a stale published value or a
            // frame left behind by an interrupted morph.
            shellSignpostWork?.cancel()
            shellSignpostWork = nil
            if model.expanded != target {
                withAnimation(nil) { model.expanded = target }
            }
            if target { updatePanelFrame(compact: false) }
            if target, activate { self.activate() }
            if !target {
                suppressHover = true
                panel.ignoresMouseEvents = true
            }
            scheduleShellConvergence(reduced: reduced)
            return
        }

        desiredExpanded = target
        model.hideGlance()
        withAnimation(reduced ? nil : IslandMotion.morph) {
            model.expanded = target
        }

        if target {
            // A compact delivery frame must grow again before the shell draws.
            updatePanelFrame(compact: false)
            suppressHover = false
            if activate {
                rememberFrontmost()
                panel.acceptsKeyStatus = true
                NSApp.activate(ignoringOtherApps: true)
                panel.makeKeyAndOrderFront(nil)
                model.focusComposerTick += 1
                SoundPlayer.shared.play(.wake)
            } else {
                // Hover expansion is deliberately non-key and non-activating.
                // A click still grants key status before any control action.
                panel.acceptsKeyStatus = false
                panel.orderFrontRegardless()
            }
        } else {
            suppressHover = true
            model.composerFocused = false
            panel.acceptsKeyStatus = false
            if panel.isKeyWindow { panel.resignKey() }
            panel.ignoresMouseEvents = true
            if restoreFocus { restorePreviousApp() }
        }

        scheduleHoverEvaluation()
        DispatchQueue.main.asyncAfter(
            deadline: .now() + (reduced ? 0.02 : 0.60),
            execute: work
        )
        scheduleShellConvergence(reduced: reduced)
    }

    /// After the morph, verify the one owner of shell state and the physical
    /// window frame still agree. Rapid toggles can otherwise leave a stale
    /// published expansion or a compact frame behind the full-width shell.
    private func scheduleShellConvergence(reduced: Bool) {
        shellConvergenceWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.shellConvergenceWork = nil
            self.convergeShell()
        }
        shellConvergenceWork = work
        DispatchQueue.main.asyncAfter(
            deadline: .now() + (reduced ? 0.06 : 0.72),
            execute: work
        )
    }

    private func convergeShell() {
        if model.expanded != desiredExpanded {
            debugLog("repairing stale shell state model=\(model.expanded) desired=\(desiredExpanded)")
            withAnimation(nil) { model.expanded = desiredExpanded }
        }
        if desiredExpanded {
            // `model.shellWidth` belongs to the visible page. Resetting it here
            // would break the deep-page hit region after a tab width animation.
            updatePanelFrame(compact: false)
        }
        scheduleHoverEvaluation()
    }

    /// A local file panel belongs to the notch workflow. It must sit above the
    /// always-on-top island and must not collapse the shell when it closes.
    func saveTextCopy(
        defaultName: String, text: String, completion: @escaping (Bool) -> Void
    ) {
        guard !modalWindowOpen else { return }
        let savePanel = NSSavePanel()
        savePanel.nameFieldStringValue = defaultName
        savePanel.canCreateDirectories = true
        savePanel.level = NSWindow.Level(rawValue: panel.level.rawValue + 1)
        modalWindowOpen = true
        cancelCollapse()
        if !NSApp.isActive { NSApp.activate(ignoringOtherApps: true) }
        savePanel.begin { [weak self] response in
            var saved = false
            if response == .OK, let url = savePanel.url {
                do {
                    try text.write(to: url, atomically: true, encoding: .utf8)
                    saved = true
                } catch {
                    saved = false
                }
            }
            Task { @MainActor in
                guard let self else { return }
                self.modalWindowOpen = false
                self.scheduleHoverEvaluation()
                if self.desiredExpanded {
                    self.activate()
                }
                completion(saved)
            }
        }
    }

    func activate() {
        guard desiredExpanded else { return }
        model.voiceReplyPinned = false
        cancelVoiceReplyWatch()
        debugLog("activate active=\(NSApp.isActive) key=\(panel.isKeyWindow) front=\(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?")")
        rememberFrontmost()
        panel.acceptsKeyStatus = true
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        debugLog("activated active=\(NSApp.isActive) key=\(panel.isKeyWindow) front=\(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?")")
    }

    /// Only resolves after the panel is expanded and key. If a click on an
    /// approval button is what granted key status, the decision is deferred by
    /// one runloop turn so it still runs against a key panel.
    func resolveApproval(_ approval: ResidentApproval, verdict: String, rememberConnector: Bool = false) {
        guard model.expanded else { return }
        if panel.isKeyWindow {
            model.resolve(approval, verdict: verdict, rememberConnector: rememberConnector)
        } else {
            activate()
            DispatchQueue.main.async { [weak self] in
                guard let self, self.model.expanded, self.panel.isKeyWindow else { return }
                self.model.resolve(approval, verdict: verdict, rememberConnector: rememberConnector)
            }
        }
    }

    private var canAutoCollapse: Bool {
        guard !menuOpen, !modalWindowOpen else { return false }
        // A spoken reply is intentionally visible in the background. Pointer
        // movement must not dismiss it before the operator can read it.
        guard !model.voiceReplyPinned else { return false }
        guard !panel.isKeyWindow else { return false }
        guard !model.composerFocused else { return false }
        guard model.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        return true
    }

    private func scheduleGlance() {
        guard !measureMode, !model.expanded, !model.glanceVisible,
              glanceWork == nil, !suppressHover,
              pendingCameraPressEvent == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.glanceWork = nil
            guard self.panel.isVisible, !self.model.expanded, let screen = self.screen else { return }
            let point = NSEvent.mouseLocation
            let island = self.metrics.islandRect(in: screen, expanded: false).insetBy(dx: -2, dy: -3)
            guard island.contains(point) else { return }
            self.model.showGlance()
        }
        glanceWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + glanceDelay, execute: work)
    }

    private func scheduleGlanceHide() {
        guard model.glanceVisible, !model.glancePinned, glanceHideWork == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.glanceHideWork = nil
            guard self.model.glanceVisible, !self.model.glancePinned, let screen = self.screen else { return }
            let point = NSEvent.mouseLocation
            let island = self.metrics.islandRect(in: screen, expanded: false, glance: true)
                .insetBy(dx: -2, dy: -3)
            guard !island.contains(point) else { return }
            self.model.hideGlance()
        }
        glanceHideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + glanceHideDelay, execute: work)
    }

    private func cancelGlanceHide() {
        glanceHideWork?.cancel()
        glanceHideWork = nil
    }

    private func scheduleCollapse() {
        guard model.expanded, collapseWork == nil else { return }
        guard canAutoCollapse else {
            if debugEnabled {
                let reason = "key=\(panel.isKeyWindow) menu=\(menuOpen) composer=\(model.composerFocused) draft=\(!model.draft.isEmpty) front=\(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?")"
                if reason != lastBlockedReason {
                    lastBlockedReason = reason
                    debugLog("collapse blocked \(reason)")
                }
            }
            return
        }
        lastBlockedReason = ""
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.collapseWork = nil
            guard self.model.expanded, self.canAutoCollapse else { return }
            guard let screen = self.screen else { return }
            let point = NSEvent.mouseLocation
            guard !self.islandContains(
                point, screen: screen, expanded: true,
                width: self.model.shellWidth, inset: 2
            ) else { return }
            self.collapse(restoreFocus: false)
        }
        collapseWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + hoverCollapseDelay, execute: work)
    }

    func cancelCollapse() {
        collapseWork?.cancel()
        collapseWork = nil
    }

    /// Hit-test the visible shell, not a bounding box. The expanded cap is only
    /// camera-wide; the area beside it must stay click-through.
    private func islandContains(
        _ point: NSPoint,
        screen: NSScreen,
        expanded: Bool,
        glance: Bool = false,
        width: CGFloat? = nil,
        inset: CGFloat = 0
    ) -> Bool {
        if expanded {
            return metrics.expandedHitRects(in: screen, width: width).contains { rect in
                DropdownGeometry.contains(
                    point,
                    in: rect.insetBy(dx: -inset, dy: -inset),
                    topRadius: IslandMetrics.expandedCornerRadius,
                    bottomRadius: IslandMetrics.expandedCornerRadius
                )
            }
        }
        return metrics.islandRect(in: screen, expanded: false, glance: glance)
            .insetBy(dx: -inset, dy: -inset)
            .contains(point)
    }

    // MARK: - Pointer tracking

    private func installMonitors() {
        let movedEvents: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged]

        // The tracking view needs mouse events, which a click-through window
        // does not receive. These event-driven monitors only wake a pointer
        // evaluation (no polling timer) so the window can toggle passthrough
        // when the cursor approaches the island.
        if let global = NSEvent.addGlobalMonitorForEvents(matching: movedEvents, handler: { [weak self] _ in
            DispatchQueue.main.async { self?.scheduleHoverEvaluation() }
        }) {
            monitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: movedEvents, handler: { [weak self] event in
            DispatchQueue.main.async { self?.scheduleHoverEvaluation() }
            return event
        }) {
            monitors.append(local)
        }

        // A scroll changes which rows sit under the pointer. Clear every row
        // highlight at once instead of waiting for a stale tracking area exit.
        if let localScroll = NSEvent.addLocalMonitorForEvents(matching: [.scrollWheel], handler: { event in
            DispatchQueue.main.async { MakiHoverCoordinator.shared.reset() }
            return event
        }) {
            monitors.append(localScroll)
        }
        if let globalScroll = NSEvent.addGlobalMonitorForEvents(matching: [.scrollWheel], handler: { _ in
            DispatchQueue.main.async { MakiHoverCoordinator.shared.reset() }
        }) {
            monitors.append(globalScroll)
        }

        if let globalClick = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown], handler: { [weak self] event in
            DispatchQueue.main.async { self?.handleMouseDown(event: event) }
        }) {
            monitors.append(globalClick)
        }
        if let localClick = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown], handler: { [weak self] event in
            DispatchQueue.main.async { self?.handleMouseDown(event: event) }
            return event
        }) {
            monitors.append(localClick)
        }

        // Mouse-up ends the one-toggle latch for the same physical press only.
        if let globalUp = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseUp], handler: { [weak self] event in
            DispatchQueue.main.async { self?.handleMouseUp(event: event) }
        }) {
            monitors.append(globalUp)
        }
        if let localUp = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseUp], handler: { [weak self] event in
            DispatchQueue.main.async { self?.handleMouseUp(event: event) }
            return event
        }) {
            monitors.append(localUp)
        }
    }

    /// Coalesce the burst of tracking/monitor callbacks into one evaluation on
    /// the next runloop turn. This is the only place hover state is changed.
    private func scheduleHoverEvaluation() {
        guard !hoverEvaluationScheduled else { return }
        hoverEvaluationScheduled = true
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.hoverEvaluationScheduled = false
            self.evaluatePointer()
        }
    }

    private func evaluatePointer() {
        guard panel.isVisible, !NSApp.isHidden else {
            cancelCollapse()
            glanceWork?.cancel()
            glanceWork = nil
            cancelGlanceHide()
            return
        }
        guard let screen else { return }

        let point = NSEvent.mouseLocation
        let now = ProcessInfo.processInfo.systemUptime
        let moved = lastPointerPoint.map { hypot(point.x - $0.x, point.y - $0.y) > 0.4 } ?? true
        if moved, now - lastPointerPostAt >= 1.0 / 120.0 {
            lastPointerPoint = point
            lastPointerPostAt = now
            NotificationCenter.default.post(
                name: .makiPointerDidMove,
                object: nil,
                userInfo: ["point": NSValue(point: point)]
            )
        }
        let expanded = desiredExpanded
        let glance = !expanded && model.glanceVisible
        // The listening/dictation surface is a separate compact state. It uses
        // the same glance-sized shell, so its X and Settings buttons must join
        // the hit region even when the glance card itself is not visible.
        let voiceSurface = !expanded && VoiceInput.shared.isSurfaceVisible
        let wideCompact = glance || voiceSurface
        let insideIsland = islandContains(
            point, screen: screen, expanded: expanded, glance: wideCompact,
            width: expanded ? model.shellWidth : nil, inset: 2
        )
        let inside = insideIsland

        let insideChanged = insideIsland != lastInsideIsland
        if insideChanged {
            lastInsideIsland = insideIsland
            debugLog("pointer insideIsland=\(insideIsland) expanded=\(expanded) glance=\(glance) voice=\(voiceSurface) visible=\(model.glanceVisible) ignores=\(panel.ignoresMouseEvents) suppress=\(suppressHover) key=\(panel.isKeyWindow)")
        }

        // Mouse tracking fires far more often than this state changes. Writing
        // the window-server passthrough flag or the cursor on every event is
        // redundant work on the main thread.
        let ignores = !inside
        if panel.ignoresMouseEvents != ignores { panel.ignoresMouseEvents = ignores }
        if insideChanged, inside { NSCursor.arrow.set() }

        if expanded {
            if insideIsland {
                cancelCollapse()
            } else {
                scheduleCollapse()
            }
        } else if voiceSurface {
            // The surface owns the whole compact shell. Never arm the glance
            // timer underneath it; after dismissal the operator is back to a
            // plain camera strip, not a surprise card.
            cancelGlanceHide()
        } else if glance {
            if insideIsland {
                cancelGlanceHide()
            } else {
                scheduleGlanceHide()
            }
        } else {
            if insideIsland && !suppressHover {
                scheduleGlance()
            } else if !insideIsland {
                glanceWork?.cancel()
                glanceWork = nil
                suppressHover = false
            }
        }
    }

    private func handleMouseUp(event: NSEvent? = nil) {
        // Global/local monitors can assign different event numbers to the same
        // physical click (especially synthesized events). Every mouse-up ends
        // the press; duplicate-down coalescing still guarantees one toggle.
        pendingCameraPressEvent = nil
        cameraClickConsumed = false
        scheduleHoverEvaluation()
    }

    private func handleMouseDown(event: NSEvent? = nil) {
        guard !measureMode else { return }
        guard let screen else { return }
        let point = NSEvent.mouseLocation
        debugLog("mouseDown #\(event?.eventNumber ?? 0) t=\(String(format: "%.6f", event?.timestamp ?? 0)) at \(point) expanded=\(desiredExpanded) key=\(panel.isKeyWindow) ignores=\(panel.ignoresMouseEvents) front=\(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?")")

        // Only the camera center toggles the shell. The glance wings and the
        // ambient eyes remain hover surfaces, never click-to-expand targets.
        if metrics.cameraRect(in: screen).contains(point) {
            // The camera accessibility targets do not hit-test mouse events, so
            // the AppKit monitors are the single owner of physical clicks.
            pendingCameraPressEvent = event?.eventNumber
            toggleCamera(event: event)
            return
        }

        if desiredExpanded {
            // The expanded camera cap is handled above; every other control or
            // surface keeps its own first click and must not be swallowed here.
            if islandContains(
                point, screen: screen, expanded: true,
                width: model.shellWidth, inset: 2
            ) {
                model.voiceReplyPinned = false
                cancelVoiceReplyWatch()
                if !panel.isKeyWindow { activate() }
            } else {
                collapse(restoreFocus: false)
            }
            return
        }

        if model.glanceVisible {
            let glance = metrics.islandRect(in: screen, expanded: false, glance: true)
            guard glance.contains(point) else { return }
            // The whole glance is a target. The global monitor sees the first
            // physical click even when the non-key panel would normally swallow
            // it, so body clicks expand here instead of waiting for activation.
            panel.ignoresMouseEvents = false
            switch glanceControl(at: point, screen: screen) {
            case .close:
                model.hideGlance()
            case .primary where glancePrimaryOpensTalk:
                expand(activate: true)
                model.showTalkTick += 1
            case .primary, .later:
                // Real control: grant key/focus first so its first click lands.
                activate()
            case nil:
                expand(activate: true)
            }
            return
        }

        if VoiceInput.shared.isSurfaceVisible {
            // Dictation controls are real SwiftUI buttons too. The hit region
            // above already made the compact shell accept this first click;
            // never swallow it for activation.
            return
        }
    }

    private enum GlanceControl {
        case close
        case primary
        case later
    }

    /// Mirrors MakiGlanceView's close button and footer row. Kept in one place
    /// so the AppKit hit test and the SwiftUI card cannot drift apart.
    private enum GlanceGeometry {
        static let sidePadding: CGFloat = 17
        static let cardTopPadding: CGFloat = 7
        static let closeButton: CGFloat = 28
        static let footerTop: CGFloat = 14
        static let primaryWidth: CGFloat = 180
        static let laterWidth: CGFloat = 130
        static let footerHeight: CGFloat = 34
    }

    private var glancePrimaryOpensTalk: Bool {
        model.status?.profile.paused != true
            && model.approvals.isEmpty
            && model.readyInitiative == nil
            && [.resting, .listening, .offline].contains(model.makiMood)
    }

    /// Control frames mirror MakiGlanceView's padding, X and bottom button row.
    /// Everything else in the glance is the expand target.
    private func glanceControl(at point: NSPoint, screen: NSScreen) -> GlanceControl? {
        let rect = metrics.islandRect(in: screen, expanded: false, glance: true)
        let geometry = GlanceGeometry.self
        // The glance surface starts below the compact camera strip.
        let cardTop = rect.maxY - metrics.compactHeight
        let close = NSRect(
            x: rect.maxX - geometry.sidePadding - geometry.closeButton,
            y: cardTop - geometry.cardTopPadding - geometry.closeButton,
            width: geometry.closeButton,
            height: geometry.closeButton
        )
        if close.contains(point) { return .close }
        let rowY = rect.minY + geometry.footerTop
        let primary = NSRect(
            x: rect.maxX - geometry.sidePadding - geometry.primaryWidth,
            y: rowY, width: geometry.primaryWidth, height: geometry.footerHeight
        )
        if primary.contains(point) { return .primary }
        if model.approvals.first != nil || model.readyInitiative != nil {
            let later = NSRect(
                x: rect.minX + geometry.sidePadding, y: rowY,
                width: geometry.laterWidth, height: geometry.footerHeight
            )
            if later.contains(point) { return .later }
        }
        return nil
    }

    // MARK: - Focus handoff

    private func rememberFrontmost() {
        guard !NSApp.isActive else { return }
        previousApp = NSWorkspace.shared.frontmostApplication
    }

    private func restorePreviousApp() {
        guard NSApp.isActive,
              let app = previousApp,
              app.processIdentifier != ProcessInfo.processInfo.processIdentifier
        else {
            previousApp = nil
            return
        }
        previousApp = nil
        app.activate(options: [])
    }

    /// Key loss, app switching and sleep are explicit collapse triggers. The
    /// pointer-on-camera guard keeps a click that is still being aimed at the
    /// notch from collapsing the shell it just opened.
    private var shouldCollapseOnFocusLoss: Bool {
        guard desiredExpanded, !menuOpen, !modalWindowOpen, pendingCameraPressEvent == nil else { return false }
        guard Date().timeIntervalSinceReferenceDate > suppressActivationCollapseUntil else { return false }
        if let screen, metrics.cameraRect(in: screen).contains(NSEvent.mouseLocation) { return false }
        return true
    }

    /// A claimed desktop sequence needs the real target window under the
    /// cursor and frontmost. The notch leaves the screen for the duration,
    /// then reappears compact if the expanded shell would cover a step target.
    func yieldForDesktop(targets: [CGPoint], body: @escaping @MainActor () async -> Void) async {
        let wasExpanded = desiredExpanded
        let restoreExpanded = wasExpanded && !expandedWouldCover(targets)

        setExpanded(false, activate: false, restoreFocus: false)
        updatePanelFrame(compact: true)
        panel.orderOut(nil)
        if panel.isKeyWindow { panel.resignKey() }
        if #available(macOS 14.0, *) { NSApp.deactivate() }
        cancelCollapse()
        cancelGlanceHide()
        shellConvergenceWork?.cancel()
        shellConvergenceWork = nil
        model.voiceReplyPinned = false
        cancelVoiceReplyWatch()
        glanceWork?.cancel()
        glanceWork = nil

        defer {
            // A delivery can overlap a real expand (for example the operator
            // clicks the camera while a sequence runs). The current intent, not
            // the value captured before the body, owns the final frame.
            let stillExpanded = desiredExpanded || model.expanded
            if restoreExpanded || stillExpanded {
                if !desiredExpanded {
                    setExpanded(true, activate: false, restoreFocus: false)
                }
                updatePanelFrame(compact: false)
            } else {
                // The normal fixed canvas would still cover the step target, so
                // keep the smaller physical window and the compact shell.
                updatePanelFrame(compact: true)
            }
            panel.orderFrontRegardless()
            scheduleHoverEvaluation()
            scheduleShellConvergence(reduced: true)
        }

        await body()
    }

    private func expandedWouldCover(_ targets: [CGPoint]) -> Bool {
        guard let screen else { return false }
        let mainHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
        let frame = DesktopYieldCoverage.desktopFrame(
            fromAppKit: screen.frame, mainDisplayHeight: mainHeight
        )
        return targets.contains { point in
            DesktopYieldCoverage.coversDesktop(point, metrics: metrics, in: frame)
        }
    }

    // MARK: - System observers

    private func observeSystem() {
        let workspaceCenter = NSWorkspace.shared.notificationCenter
        func observe(
            _ center: NotificationCenter, _ name: Notification.Name, object: Any? = nil,
            _ handler: @escaping @Sendable (Notification) -> Void
        ) {
            let token = center.addObserver(
                forName: name, object: object, queue: .main, using: handler
            )
            systemObservers.append((center, token))
        }

        observe(NotificationCenter.default, NSApplication.didChangeScreenParametersNotification) { [weak self] _ in
            Task { @MainActor in self?.applyLayout() }
        }

        observe(workspaceCenter, NSWorkspace.didActivateApplicationNotification) { [weak self] notification in
            let app = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            Task { @MainActor in
                guard let self else { return }
                guard app?.processIdentifier != ProcessInfo.processInfo.processIdentifier else { return }
                guard Date().timeIntervalSinceReferenceDate > self.suppressActivationCollapseUntil else {
                    self.debugLog("activation collapse suppressed for \(app?.localizedName ?? "?")")
                    return
                }
                // Keep the panel open while the pointer is still on the camera.
                // Shell/helper focus changes must not close a notch the user is
                // still aiming at; moving away still allows normal auto-collapse.
                if let screen = self.screen,
                   self.metrics.cameraRect(in: screen).contains(NSEvent.mouseLocation) {
                    self.debugLog("activation collapse suppressed (pointer on camera)")
                    return
                }
                if self.shouldCollapseOnFocusLoss {
                    self.collapse(restoreFocus: false)
                }
            }
        }

        // A window can lose key status without another app activating (a sheet,
        // a spaces switch, or a menu). Treat that as an explicit collapse too.
        observe(NotificationCenter.default, NSWindow.didResignKeyNotification, object: panel) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.shouldCollapseOnFocusLoss else { return }
                self.collapse(restoreFocus: false)
            }
        }

        for name in [NSWorkspace.willSleepNotification, NSWorkspace.didWakeNotification] {
            observe(workspaceCenter, name) { [weak self] _ in
                Task { @MainActor in
                    guard let self else { return }
                    self.pendingCameraPressEvent = nil
                    self.cameraClickConsumed = false
                    self.suppressActivationCollapseUntil = 0
                    self.setExpanded(false, activate: false, restoreFocus: false)
                }
            }
        }

        observe(workspaceCenter, NSWorkspace.accessibilityDisplayOptionsDidChangeNotification) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.updatePanelFrame()
            }
        }
    }

    private func observeModel() {
        model.$expanded
            .removeDuplicates()
            .sink { [weak self] expanded in
                guard let self else { return }
                if expanded { self.updatePanelFrame(compact: false) }
                self.scheduleHoverEvaluation()
            }
            .store(in: &cancellables)

        model.$banner
            .removeDuplicates()
            .sink { [weak self] banner in
                self?.debugLog("banner \(banner?.message ?? "nil")")
                self?.scheduleHoverEvaluation()
            }
            .store(in: &cancellables)

        model.$muted
            .removeDuplicates()
            .sink { [weak self] _ in self?.updateStatusItem() }
            .store(in: &cancellables)

        let signals: [AnyPublisher<Void, Never>] = [
            model.$approvals.map { _ in () }.eraseToAnyPublisher(),
            model.$busy.map { _ in () }.eraseToAnyPublisher(),
            model.$connection.map { _ in () }.eraseToAnyPublisher(),
            model.$status.map { _ in () }.eraseToAnyPublisher(),
        ]
        Publishers.MergeMany(signals)
            .sink { [weak self] _ in self?.updateStatusItem() }
            .store(in: &cancellables)

        // The dictation surface appears under a pointer that may not move
        // again. Re-evaluate when its visibility can change so the compact
        // shell starts accepting the X/Settings click immediately.
        VoiceInput.shared.surfaceChanges
            .sink { [weak self] _ in self?.scheduleHoverEvaluation() }
            .store(in: &cancellables)
    }

    // MARK: - Status item

    private func installStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        statusItem = item
        statusMenu = menu
    }

    private func updateStatusItem() {
        guard let button = statusItem?.button else { return }
        let count = model.approvals.count
        // An unbounded count widens the menu bar item and can shove other
        // status items off screen. The exact number stays in the menu and UI.
        button.title = count == 0 ? "◉" : (count > 99 ? "◉99+" : "◉\(count)")
        button.toolTip = "Maki · \(model.agentStateLabel)"
        button.font = .systemFont(ofSize: 13, weight: .semibold)
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()

        let state = NSMenuItem(
            title: "Maki · \(model.agentStateLabel)",
            action: nil,
            keyEquivalent: ""
        )
        state.isEnabled = false
        menu.addItem(state)

        let approvalCount = model.approvals.count
        let approvalsItem = NSMenuItem(
            title: approvalCount == 0
                ? "No approvals waiting"
                : "\(approvalCount) approval\(approvalCount == 1 ? "" : "s") waiting",
            action: approvalCount > 0 ? #selector(reviewApprovals) : nil,
            keyEquivalent: ""
        )
        approvalsItem.target = self
        approvalsItem.isEnabled = approvalCount > 0
        menu.addItem(approvalsItem)

        let gateway = NSMenuItem(
            title: "Gateway · \(model.connection == "live" ? "connected" : "offline")",
            action: nil,
            keyEquivalent: ""
        )
        gateway.isEnabled = false
        menu.addItem(gateway)

        let daemon = NSMenuItem(
            title: "Daemon · \(model.daemonLabel)",
            action: nil,
            keyEquivalent: ""
        )
        daemon.isEnabled = false
        menu.addItem(daemon)
        menu.addItem(.separator())

        let sound = NSMenuItem(
            title: "Sound effects",
            action: #selector(toggleSound),
            keyEquivalent: ""
        )
        sound.target = self
        sound.state = model.muted ? .off : .on
        menu.addItem(sound)

        let login = NSMenuItem(
            title: "Launch at Login",
            action: #selector(toggleLoginItem),
            keyEquivalent: ""
        )
        login.target = self
        login.state = SMAppService.mainApp.status == .enabled ? .on : .off
        menu.addItem(login)

        let visibility = NSMenuItem(
            title: panel.isVisible ? "Hide Maki" : "Show Maki",
            action: #selector(toggleFromMenu),
            keyEquivalent: ""
        )
        visibility.target = self
        menu.addItem(visibility)
        menu.addItem(.separator())

        let quit = NSMenuItem(
            title: "Quit Machina Notch",
            action: #selector(quit),
            keyEquivalent: "q"
        )
        quit.target = self
        menu.addItem(quit)
    }

    func menuWillOpen(_ menu: NSMenu) {
        menuOpen = true
        cancelCollapse()
    }

    func menuDidClose(_ menu: NSMenu) {
        menuOpen = false
        scheduleHoverEvaluation()
    }

    @objc private func toggleFromMenu() {
        if panel.isVisible {
            if model.expanded {
                collapse()
            } else {
                hide()
            }
        } else {
            show()
        }
    }

    @objc private func reviewApprovals() {
        if !panel.isVisible { show() }
        expand(activate: true)
    }

    @objc private func toggleSound() {
        model.toggleMute()
        updateStatusItem()
    }

    @objc private func toggleLoginItem() {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            NSSound.beep()
        }
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    // MARK: - Screen selection

    private static func preferredScreen() -> NSScreen? {
        NSScreen.screens.first { $0.safeAreaInsets.top > 0 }
            ?? NSScreen.main
            ?? NSScreen.screens.first
    }
}
