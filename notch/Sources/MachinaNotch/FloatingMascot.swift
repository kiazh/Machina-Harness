import AppKit
import Carbon.HIToolbox
import SwiftUI

/// A small, non-activating companion that can leave the notch, sit near a
/// screen target, and return. The window is only as large as the mascot, so it
/// is clickable there and never blocks the rest of the screen.
@MainActor
final class FloatingMascotController {
    private let model: NotchModel
    private let panel: MascotPanel
    private var hideWork: DispatchWorkItem?
    private var flight = UUID()
    private var annotationPanel: NSPanel?
    private var annotationHideWork: DispatchWorkItem?
    private var roamTimer: Timer?
    private var perch = 0
    private var openTalk: (() -> Void)?
    private var bubble: DesktopBubblePanel?
    private var bubbleResignObserver: NSObjectProtocol?
    private let desktopVoice = VoiceInput()
    private var desktopKeyMonitor: Any?
    private var desktopShortcutHeld = false
    private var globalShortcutHeld = false
    private var desktopEnabled = false

    private let mascotSize: CGFloat = 76
    private static let desktopEnabledKey = "maki.desktopCompanion"

    var prefersDesktop: Bool {
        UserDefaults.standard.object(forKey: Self.desktopEnabledKey) as? Bool ?? true
    }

    init(model: NotchModel) {
        self.model = model
        panel = MascotPanel(
            contentRect: NSRect(x: 0, y: 0, width: mascotSize, height: mascotSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )

        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isMovable = false
        panel.isMovableByWindowBackground = false
        panel.hidesOnDeactivate = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.animationBehavior = .none
        panel.ignoresMouseEvents = false

        let host = IslandHostingView(
            rootView: FloatingMascotView(model: model, size: mascotSize) { [weak self] in self?.toggleBubble() }
                .frame(width: mascotSize, height: mascotSize)
        )
        host.frame = NSRect(x: 0, y: 0, width: mascotSize, height: mascotSize)
        host.autoresizingMask = [.width, .height]
        host.wantsLayer = true
        host.layer?.backgroundColor = NSColor.clear.cgColor
        host.layer?.cornerRadius = mascotSize / 2
        host.layer?.masksToBounds = true
        panel.contentView = host
        panel.orderOut(nil)
    }

    func startDesktop(openTalk: @escaping () -> Void) {
        self.openTalk = openTalk
        setDesktopVisible(prefersDesktop)
    }

    func toggleDesktop() {
        setDesktopEnabled(!prefersDesktop)
    }

    func setDesktopEnabled(_ enabled: Bool) {
        UserDefaults.standard.set(enabled, forKey: Self.desktopEnabledKey)
        setDesktopVisible(enabled)
    }

    func stopDesktop() {
        setDesktopVisible(false)
    }

    private func setDesktopVisible(_ enabled: Bool) {
        desktopEnabled = enabled
        roamTimer?.invalidate()
        roamTimer = nil
        if !enabled {
            closeBubble()
            hide()
            return
        }
        moveToPerch()
        roamTimer = Timer.scheduledTimer(withTimeInterval: 32, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.desktopEnabled, self.hideWork == nil,
                      self.bubble?.isVisible != true, !self.model.expanded,
                      !self.model.commitmentRunning, !self.model.listening,
                      self.model.approvals.isEmpty,
                      !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion,
                      hypot(NSEvent.mouseLocation.x - self.panel.frame.midX,
                            NSEvent.mouseLocation.y - self.panel.frame.midY) > 82 else { return }
                self.perch = (self.perch + 1) % 3
                self.moveToPerch()
            }
        }
    }

    private func moveToPerch() {
        guard let screen = panel.screen ?? NSScreen.main ?? NSScreen.screens.first else { return }
        flight = UUID()
        let visible = screen.visibleFrame
        let height = [0.18, 0.39, 0.27][perch]
        let point = CGPoint(x: visible.maxX - mascotSize / 2 - 10, y: visible.minY + visible.height * height)
        let frame = clampedFrame(center: point, in: screen)
        if panel.isVisible {
            animate(to: frame, alpha: 1)
        } else {
            panel.setFrame(frame, display: true)
            panel.alphaValue = 1
            panel.orderFrontRegardless()
        }
    }

    private func toggleBubble() {
        if bubble?.isVisible == true {
            closeBubble()
            SoundPlayer.shared.play(.dismiss)
            return
        }
        openBubble(focus: true)
        model.pet(playSound: false)
        SoundPlayer.shared.play(.greet)
    }

    func beginGlobalDictation() {
        guard !globalShortcutHeld, !desktopShortcutHeld, model.queuedMessageCount < 12, !model.listening,
              !desktopVoice.isStarting, !desktopVoice.isFinalizing else { return }
        if !panel.isVisible { moveToPerch() }
        openBubble(focus: false)
        guard bubble?.isVisible == true else { return }
        globalShortcutHeld = true
        desktopVoice.start()
    }

    func endGlobalDictation() {
        guard globalShortcutHeld else { return }
        globalShortcutHeld = false
        desktopVoice.stop()
    }

    private func openBubble(focus: Bool) {
        guard let screen = panel.screen ?? NSScreen.main else { return }
        hideWork?.cancel()
        hideWork = nil
        let window = bubble ?? makeBubble()
        bubble = window
        window.setFrame(bubbleFrame(in: screen, height: max(112, window.frame.height)), display: true)
        window.orderFrontRegardless()
        model.desktopConversationVisible = window.isVisible
        if focus { window.makeKey() }
    }

    private func bubbleFrame(in screen: NSScreen, height: CGFloat) -> NSRect {
        let visible = screen.visibleFrame.insetBy(dx: 8, dy: 8)
        let size = NSSize(width: min(310, visible.width), height: min(height, visible.height))
        let buddy = panel.frame
        let preferredX = buddy.minX - size.width - 8
        let x = preferredX >= visible.minX ? preferredX : buddy.maxX + 8
        return NSRect(
            x: min(x, visible.maxX - size.width),
            y: min(max(buddy.midY - size.height / 2, visible.minY), visible.maxY - size.height),
            width: size.width,
            height: size.height
        )
    }

    private func makeBubble() -> DesktopBubblePanel {
        let window = DesktopBubblePanel(
            contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered, defer: false
        )
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.hidesOnDeactivate = false
        window.level = .floating
        window.collectionBehavior = panel.collectionBehavior
        window.contentView = IslandHostingView(rootView: DesktopBubbleView(
            model: model,
            voice: desktopVoice,
            openTalk: { [weak self] in
                self?.closeBubble()
                self?.openTalk?()
            },
            close: { [weak self] in
                self?.closeBubble()
                SoundPlayer.shared.play(.dismiss)
            },
            resize: { [weak self] height in
                guard let self, let window = self.bubble, let screen = self.panel.screen else { return }
                window.setFrame(self.bubbleFrame(in: screen, height: height), display: true)
            }
        ))
        bubbleResignObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didResignKeyNotification, object: window, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                guard let self, !self.globalShortcutHeld else { return }
                self.cancelDesktopVoice()
            }
        }
        desktopKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp]) { [weak self] event in
            guard event.keyCode == UInt16(kVK_ANSI_Grave) else { return event }
            let pressed = event.type == .keyDown
            let commandOnly = event.modifierFlags.intersection([.command, .option, .control, .shift]) == .command
            let handled = MainActor.assumeIsolated {
                guard let self else { return false }
                if !pressed, self.desktopShortcutHeld {
                    self.desktopShortcutHeld = false
                    self.desktopVoice.stop()
                    return true
                }
                if pressed, self.desktopShortcutHeld { return true }
                guard pressed, self.bubble?.isKeyWindow == true, commandOnly,
                      !self.desktopShortcutHeld, !self.model.busy, !self.model.listening,
                      !self.desktopVoice.isStarting, !self.desktopVoice.isFinalizing else { return false }
                self.desktopShortcutHeld = true
                self.desktopVoice.start()
                return true
            }
            return handled ? nil : event
        }
        return window
    }

    private func closeBubble() {
        let wasVisible = bubble?.isVisible == true
        cancelDesktopVoice()
        bubble?.orderOut(nil)
        model.desktopConversationVisible = false
        if wasVisible && !desktopEnabled { scheduleHide(after: 2) }
    }

    private func cancelDesktopVoice() {
        desktopShortcutHeld = false
        globalShortcutHeld = false
        if desktopVoice.isRecording || desktopVoice.isStarting || desktopVoice.isFinalizing {
            desktopVoice.cancel()
            model.listening = false
        }
    }

    func show(at point: CGPoint) {
        guard bubble?.isVisible != true else { return }
        flight = UUID()
        hideWork?.cancel()
        let screen = NSScreen.screens.first { $0.frame.contains(point) }
            ?? NSScreen.screens.first { $0.safeAreaInsets.top > 0 }
            ?? NSScreen.main
            ?? NSScreen.screens.first
        guard let screen else { return }

        let target = clampedFrame(center: point, in: screen)
        if panel.isVisible {
            animate(to: target, alpha: 1)
        } else {
            let start = notchFrame(in: screen)
            panel.setFrame(start, display: true)
            panel.alphaValue = 0
            panel.orderFrontRegardless()
            animate(to: target, alpha: 1)
        }
        scheduleHide(after: 15)
    }

    func hide() {
        hideWork?.cancel()
        hideWork = nil
        if desktopEnabled {
            if bubble?.isVisible != true { moveToPerch() }
            return
        }
        if bubble?.isVisible == true { closeBubble() }
        guard panel.isVisible else { return }
        let screen = panel.screen ?? NSScreen.main
        guard let screen else {
            panel.orderOut(nil)
            return
        }
        let returning = UUID()
        flight = returning
        let target = notchFrame(in: screen)
        NSAnimationContext.runAnimationGroup { context in
            context.duration = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.26
            context.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            panel.animator().setFrame(target, display: true)
            panel.animator().alphaValue = 0
        } completionHandler: { [weak self] in
            Task { @MainActor in
                guard let self, self.flight == returning else { return }
                self.panel.orderOut(nil)
            }
        }
    }

    func annotate(rect: CGRect, label: String, detail: String) {
        annotationHideWork?.cancel()
        annotationPanel?.orderOut(nil)

        guard let screen = NSScreen.screens.first(where: { $0.frame.intersects(rect) })
            ?? NSScreen.main
            ?? NSScreen.screens.first
        else { return }

        let panel = NSPanel(
            contentRect: screen.frame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.animationBehavior = .none
        panel.ignoresMouseEvents = true

        // The annotation view lays out in window-local, top-left coordinates.
        let local = CGRect(
            x: rect.minX - screen.frame.minX,
            y: screen.frame.maxY - rect.maxY,
            width: rect.width,
            height: rect.height
        )
        panel.contentView = NSHostingView(
            rootView: AnnotationOverlay(
                rect: local,
                canvas: screen.frame.size,
                label: label,
                detail: detail
            )
        )
        panel.orderFrontRegardless()
        annotationPanel = panel

        let work = DispatchWorkItem { [weak self] in
            self?.annotationPanel?.orderOut(nil)
            self?.annotationPanel = nil
            self?.annotationHideWork = nil
        }
        annotationHideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 8, execute: work)
    }

    func hideAnnotation() {
        annotationHideWork?.cancel()
        annotationHideWork = nil
        annotationPanel?.orderOut(nil)
        annotationPanel = nil
    }

    private func scheduleHide(after seconds: TimeInterval) {
        hideWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.hide()
        }
        hideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    private func animate(to frame: NSRect, alpha: CGFloat) {
        NSAnimationContext.runAnimationGroup { context in
            context.duration = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.34
            context.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            panel.animator().setFrame(frame, display: true)
            panel.animator().alphaValue = alpha
        }
    }

    private func clampedFrame(center: CGPoint, in screen: NSScreen) -> NSRect {
        let visible = screen.visibleFrame.insetBy(dx: 8, dy: 8)
        let x = min(max(center.x - mascotSize / 2, visible.minX), visible.maxX - mascotSize)
        let y = min(max(center.y - mascotSize / 2, visible.minY), visible.maxY - mascotSize)
        return NSRect(x: x, y: y, width: mascotSize, height: mascotSize)
    }

    private func notchFrame(in screen: NSScreen) -> NSRect {
        NSRect(
            x: screen.frame.midX - mascotSize / 2,
            y: screen.frame.maxY - 38 - mascotSize - 6,
            width: mascotSize,
            height: mascotSize
        )
    }
}

/// The floating mascot should never take keyboard focus from the user's app.
private final class MascotPanel: NSPanel {
    nonisolated override var canBecomeKey: Bool { false }
    nonisolated override var canBecomeMain: Bool { false }
}

private final class DesktopBubblePanel: NSPanel {
    nonisolated override var canBecomeKey: Bool { true }
    nonisolated override var canBecomeMain: Bool { false }
}

private struct FloatingMascotView: View {
    @ObservedObject var model: NotchModel
    let size: CGFloat
    let talk: () -> Void

    var body: some View {
        Button(action: talk) {
            MascotView(state: model.mascot, size: size * 0.84, lowPower: true)
                .frame(width: size, height: size)
                .clipShape(Circle())
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help("Talk to Maki")
        .accessibilityLabel("Talk to Maki")
    }
}

private struct DesktopBubbleView: View {
    @ObservedObject var model: NotchModel
    @ObservedObject var voice: VoiceInput
    let openTalk: () -> Void
    let close: () -> Void
    let resize: (CGFloat) -> Void

    @State private var reply: String?
    @State private var pendingMessages = 0
    @FocusState private var focused: Bool

    private var recording: Bool { voice.isRecording || voice.isStarting || voice.isFinalizing }
    private var waiting: Bool { pendingMessages > 0 }
    private var latestObservation: String? {
        model.status?.life?.recent.first(where: {
            $0.status == "completed" && !$0.observation.isEmpty
        })?.observation
    }
    private var height: CGFloat {
        if !voice.error.isEmpty && voice.hasDeniedPermission { return 152 }
        if recording || waiting || !voice.error.isEmpty { return 128 }
        return reply != nil || latestObservation != nil ? 188 : 104
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Text("Maki").font(.system(size: 13, weight: .semibold))
                Spacer()
                Button(action: openTalk) { Image(systemName: "arrow.up.right") }
                    .help("Open full conversation")
                    .accessibilityLabel("Open Talk")
                Button(action: close) { Image(systemName: "xmark") }
                    .help("Close bubble")
                    .accessibilityLabel("Close bubble")
                    .keyboardShortcut(.escape, modifiers: [])
            }
            .buttonStyle(.plain)
            .foregroundStyle(.white.opacity(0.8))

            VStack(alignment: .leading, spacing: 3) {
                if !voice.error.isEmpty {
                    Text(voice.error).foregroundStyle(.orange)
                    if voice.hasDeniedPermission {
                        Button("Open macOS Settings", action: voice.openPermissionSettings)
                            .controlSize(.small)
                    }
                } else if recording {
                    Text(voice.isFinalizing ? "Finishing dictation…" : "Listening…")
                } else if waiting {
                    Text(model.approvals.isEmpty ? "Thinking…" : "Approval needed in Talk")
                } else if let reply {
                    ReplyText(text: reply, compact: true)
                } else if let latestObservation {
                    ReplyText(text: latestObservation, compact: true)
                }
            }
            .font(.system(size: 13))
            .foregroundStyle(.white.opacity(0.88))
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .clipped()

            HStack(spacing: 10) {
                TextField("Talk to Maki…", text: $model.draft)
                    .textFieldStyle(.plain)
                    .font(.system(size: 13))
                    .focused($focused)
                    .onSubmit { submit() }
                if model.activeReplyTurnID != nil {
                    Button { model.cancelTurn() } label: {
                        Image(systemName: "stop.circle")
                    }
                    .disabled(!model.canCancelReply)
                    .accessibilityLabel("Stop current reply")
                    .help("Stop current reply")
                }
                if waiting {
                    ProgressView().controlSize(.small)
                } else {
                    Button {
                        if recording {
                            voice.stop()
                        } else if !model.listening && !model.busy {
                            voice.start()
                        }
                    } label: {
                        Image(systemName: recording ? "stop.circle.fill" : "mic")
                            .foregroundStyle(recording ? .orange : .white.opacity(0.65))
                    }
                    .disabled(model.busy || voice.isFinalizing)
                    .accessibilityLabel(recording ? "Finish dictation and send" : "Start dictation")
                    .help("Hold Command–Backtick from any app, then release to send")
                    Button { submit() } label: {
                        Image(systemName: "arrow.up.circle.fill")
                    }
                    .disabled(recording || model.queuedMessageCount >= 12 || model.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .accessibilityLabel("Send message")
                }
            }
            .buttonStyle(.plain)
            .padding(9)
            .background(.white.opacity(0.075), in: RoundedRectangle(cornerRadius: 9))
        }
        .padding(13)
        .foregroundStyle(.white)
        .background(.black, in: RoundedRectangle(cornerRadius: 16))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(.white.opacity(0.16)))
        .environment(\.colorScheme, .dark)
        .defaultFocus($focused, true)
        .onChange(of: height, initial: true) { _, height in resize(height) }
        .onChange(of: voice.isRecording) { _, active in model.listening = active }
        .onAppear {
            voice.onFinal = { text in
                submit(dictation: text)
            }
            voice.onPartial = { text in
                model.draft = [model.draft, text].filter { !$0.isEmpty }.joined(separator: " ")
            }
        }
    }

    private func submit(dictation: String? = nil) {
        guard model.queuedMessageCount < 12, (!recording || dictation != nil),
              !(dictation ?? model.draft).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        pendingMessages += 1
        model.send(spoken: dictation != nil, dictation: dictation) { response in
            reply = response
            pendingMessages = max(0, pendingMessages - 1)
        }
    }
}

private struct AnnotationOverlay: View {
    let rect: CGRect
    let canvas: CGSize
    let label: String
    let detail: String

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.clear

            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(
                    LinearGradient(
                        colors: [amber, Color.white.opacity(0.85), amber],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 2
                )
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(amber.opacity(0.06))
                )
                .frame(width: rect.width, height: rect.height)
                .position(x: rect.midX, y: rect.midY)

            VStack(alignment: .leading, spacing: 2) {
                Text(label)
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .foregroundStyle(.white)
                if !detail.isEmpty {
                    Text(detail)
                        .font(.system(size: 10.5, design: .rounded))
                        .foregroundStyle(.white.opacity(0.65))
                        .lineLimit(2)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.black.opacity(0.82))
                    .overlay(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .stroke(amber.opacity(0.5), lineWidth: 0.8)
                    )
            )
            .fixedSize(horizontal: false, vertical: true)
            .position(
                x: min(max(rect.minX + 70, 90), canvas.width - 90),
                y: max(rect.minY - 24, 28)
            )
        }
        .frame(width: canvas.width, height: canvas.height)
        .ignoresSafeArea()
    }
}
