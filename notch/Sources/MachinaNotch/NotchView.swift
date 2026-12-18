import Foundation
import SwiftUI

struct NotchView: View {
    @ObservedObject var model: NotchModel
    let controller: NotchPanelController

    @FocusState private var composerFocused: Bool
    @ObservedObject private var voice = VoiceInput.shared
    @State private var page: MakiPage = .home
    @State private var trail: [MakiPage] = []
    @State private var selectedGoalID: String?
    @State private var selectedProjectID: String?
    @State private var selectedInterest: String?
    @State private var selectedMemory: String?
    @State private var selectedJournal: Int?
    @State private var selectedArtifact: MakiArtifactRef?
    @State private var selectedCollection: String?
    @State private var selectedApprovalID: String?
    @State private var pageOffset: CGFloat = 0
    @State private var pageOpacity: Double = 1
    @State private var chatAtBottom = true
    @State private var chatMeasureEnabled = true
    @State private var micHeld = false
    @Namespace private var navNamespace
    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private static var launchPage: MakiPage? {
        let prefix = "--maki-page="
        for argument in ProcessInfo.processInfo.arguments where argument.hasPrefix(prefix) {
            return MakiPage(rawValue: String(argument.dropFirst(prefix.count)))
        }
        return nil
    }

    private var reduced: Bool { systemReduce || reducePreference }
    private var metrics: IslandMetrics { model.metrics }
    private var mood: MakiMood { model.makiMood }
    private var suspended: Bool { model.status?.profile.paused == true }
    /// The visible width animates; `NotchModel` owns the target so AppKit hit
    /// tests and the SwiftUI shell read the same value.
    private var shellWidth: CGFloat { model.shellWidth }

    var body: some View {
        ZStack(alignment: .top) {
            Color.clear
            if model.expanded {
                expanded
            } else {
                collapsed
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        // AppKit owns hover; there is deliberately no SwiftUI .onHover here.
        .onExitCommand(perform: handleEscape)
        .onAppear {
            updateShellWidth()
            // Test-only route selector. It opens a real page at launch; it does
            // not create or fake any resident data.
            if let initial = Self.launchPage {
                controller.expand(activate: true)
                go(initial)
            }
        }
        .onChange(of: model.expanded) { _, expanded in
            scheduleChatMeasure()
            guard expanded else { return }
            updateShellWidth()
        }
        .onChange(of: page) { _, _ in
            scheduleChatMeasure()
            MakiHoverCoordinator.shared.reset()
            updateShellWidth()
        }
        .onChange(of: model.metrics) { _, _ in
            updateShellWidth()
        }
        .onChange(of: model.focusComposerTick) { _, _ in
            guard model.expanded else { return }
            focusComposer(after: 0.16)
        }
        .onChange(of: model.showTalkTick) { _, _ in
            guard model.expanded else { return }
            go(.chat)
            // A spoken reply is shown without taking the keyboard away from the
            // operator's app. An explicit in-notch action can still focus.
            if controller.isExpandedAndKey { focusComposer(after: 0.16) }
        }
        .onChange(of: voice.isSurfaceVisible) { _, visible in
            if visible { model.hideGlance() }
        }
    }

    // MARK: - Ambient and glance

    private var voiceSurfaceVisible: Bool { voice.isSurfaceVisible }

    /// Amber/listening belongs only to an open microphone. Starting, finishing
    /// and failures use neutral states so the face never lies about recording.
    private var voiceMood: MakiMood {
        if voice.isRecording && voice.error.isEmpty { return .listening }
        if !voice.error.isEmpty { return .waiting }
        if voice.isStarting || voice.isFinalizing { return .working }
        return mood
    }

    private var collapsedWidth: CGFloat {
        voiceSurfaceVisible || model.glanceVisible ? metrics.glanceWidth : metrics.compactWidth
    }

    private var collapsed: some View {
        let top: CGFloat = metrics.hasNotch ? 0 : 6
        let wide = voiceSurfaceVisible || model.glanceVisible
        let bottom: CGFloat = wide ? 19 : 13
        let shape = MakiShellShape(topRadius: top, bottomRadius: bottom)
        return VStack(spacing: 0) {
            ZStack {
                MakiSplitEyes(
                    mood: voiceMood,
                    compactWidth: metrics.compactWidth,
                    wingWidth: metrics.wingWidth,
                    height: metrics.compactHeight,
                    suspended: suspended
                )
                cameraOpenButton
            }
            .frame(width: metrics.compactWidth, height: metrics.compactHeight)

            if voiceSurfaceVisible {
                MakiListeningSurface(
                    model: model,
                    voice: voice,
                    suspended: suspended,
                    close: { voice.dismissSurface() }
                )
                .frame(height: max(0, metrics.glanceHeight - metrics.compactHeight))
                .transition(.opacity.combined(with: .move(edge: .top)))
            } else if model.glanceVisible {
                MakiGlanceView(
                    model: model,
                    actions: actions,
                    level: 0,
                    suspended: suspended,
                    close: { model.hideGlance() }
                )
                .frame(height: max(0, metrics.glanceHeight - metrics.compactHeight))
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .frame(width: collapsedWidth, alignment: .top)
        .background(shape.fill(Color.black))
        .clipShape(shape)
        .overlay(MakiShellBorder(topRadius: metrics.hasNotch ? 0 : 6, bottomRadius: wide ? 19 : 13).stroke(Color(hex: 0x252525), lineWidth: wide ? 0.5 : 0))
        .shadow(
            color: wide ? .black.opacity(0.28) : .clear,
            radius: 14,
            y: 7
        )
        .animation(reduced ? nil : IslandMotion.slow, value: voiceSurfaceVisible)
        .animation(reduced ? nil : IslandMotion.slow, value: model.glanceVisible)
        .padding(.top, metrics.hasNotch ? 0 : 2)
        .frame(maxWidth: .infinity, alignment: .top)
    }

    /// The fixed camera-width, camera-height center is the only compact open
    /// target. Mouse clicks belong to the AppKit monitors; this element keeps a
    /// keyboard/VoiceOver action without consuming those clicks.
    private var cameraOpenButton: some View {
        Color.clear
            .frame(width: metrics.cameraWidth, height: metrics.cameraHeight)
            .contentShape(Rectangle())
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(ambientLabel)
            .accessibilityAddTraits(.isButton)
            .accessibilityAction { controller.expand(activate: true) }
            .help("Open Maki")
            .allowsHitTesting(false)
    }

    private var ambientLabel: String {
        if suspended { return "Maki is suspended. Open controls." }
        switch mood {
        case .waiting: return "Maki is waiting for approval. Click to review."
        case .listening: return "Maki is listening. Click to open."
        case .working: return "Maki is working. Click to open."
        case .sharing: return "Maki has something to share. Click to open."
        case .resting: return "Maki is ready. Click to open."
        case .offline: return "Maki is offline. Click to open."
        case .idle: return "Open Maki"
        }
    }

    // MARK: - Expanded surface

    private var expanded: some View {
        let shape = MakiExpandedShellShape(
            topRadius: IslandMetrics.expandedCornerRadius,
            bottomRadius: IslandMetrics.expandedCornerRadius
        )
        let edge = MakiExpandedShellEdge(
            topRadius: IslandMetrics.expandedCornerRadius,
            bottomRadius: IslandMetrics.expandedCornerRadius
        )
        let surface = VStack(spacing: 0) {
            // The expanded shell is attached to the physical screen edge. Its
            // rounded top corners curve inward below the edge.
            Color.clear.frame(height: metrics.expandedTop)
            VStack(spacing: 0) {
                chrome
                if let banner = model.banner {
                    bannerStrip(banner)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }
                viewport
                composer
            }
            .frame(width: shellWidth, height: metrics.expandedCardHeight, alignment: .top)
            .background(shape.fill(Color.black))
            .clipShape(shape)
            .overlay(edge.stroke(Color(hex: 0x303030), lineWidth: 0.7))
        }
        .frame(width: shellWidth, height: metrics.expandedHeight)
        // A plain tap gesture lets child controls and the mascot consume their
        // own taps; the old simultaneous gesture activated the panel for them.
        .onTapGesture { controller.activate() }

        return ZStack(alignment: .top) {
            ZStack(alignment: .bottom) {
                surface
                if let toast = model.toast {
                    Text(toast)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0x111111))
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                        .background(
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .fill(Color(hex: 0xE5E5E5))
                        )
                        .shadow(color: .black.opacity(0.3), radius: 15, y: 8)
                        .padding(.bottom, 98)
                        .transition(
                            .opacity.combined(with: .offset(y: 10))
                        )
                }
            }
            .frame(width: shellWidth, height: metrics.expandedHeight)

            // Physical camera clicks are owned by AppKit. This invisible target
            // only gives keyboard and VoiceOver a collapse action.
            Color.clear
                .frame(width: metrics.cameraWidth, height: 1)
                .contentShape(Rectangle())
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Collapse Maki")
                .accessibilityAddTraits(.isButton)
                .accessibilityAction { controller.collapse(restoreFocus: false) }
                .help("Collapse notch")
                .allowsHitTesting(false)
        }
        .frame(maxWidth: .infinity, alignment: .top)
        .animation(reduced ? nil : IslandMotion.medium, value: model.toast)
        .animation(reduced ? nil : IslandMotion.medium, value: model.banner)
    }

    private func bannerStrip(_ banner: NotchBanner) -> some View {
        HStack(alignment: .top, spacing: 8) {
            MakiDot(live: banner.style == .done, size: 5, breathing: false)
                .padding(.top, 4)
            VStack(alignment: .leading, spacing: 2) {
                Text(banner.title)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(1)
                    .truncationMode(.tail)
                if !banner.message.isEmpty {
                    Text(banner.message)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 6)
        }
        .padding(.horizontal, 22)
        .padding(.vertical, 7)
        .background(Color(hex: 0x111111))
        .overlay(alignment: .bottom) {
            Rectangle().fill(MakiPalette.line).frame(height: 1)
        }
    }

    private var chrome: some View {
        HStack(spacing: 7) {
            Button {
                go(.home)
            } label: {
                Text("maki.")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-1)
                    .foregroundStyle(MakiPalette.text)
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.96))
            .accessibilityLabel("Maki home")

            Spacer(minLength: 8)

            HStack(spacing: 6) {
                MakiDot(
                    live: model.connection == "live" && !suspended,
                    breathing: model.connection == "live" && !suspended
                )
                Text(statusText)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xBCBCBC))
                    .contentTransition(.opacity)
                    .animation(reduced ? nil : IslandMotion.fast, value: statusText)
            }

            Button {
                go(.settings)
            } label: {
                MakiIcon(name: "slider.horizontal.3", size: 16)
            }
            .buttonStyle(MakiIconButtonStyle(active: settingsPages.contains(page), rotateOnHover: true))
            .help("Settings")
            .accessibilityLabel("Settings")

            Button {
                controller.collapse()
            } label: {
                MakiIcon(name: "chevron.up", size: 16)
            }
            .buttonStyle(MakiIconButtonStyle())
            .help("Collapse notch")
            .accessibilityLabel("Collapse notch")
        }
        .padding(.horizontal, 22)
        .padding(.top, 7)
        .padding(.bottom, 8)
    }

    private var settingsPages: [MakiPage] { [.settings, .connections, .permissions, .inspector] }

    private var statusText: String {
        if suspended { return "Suspended" }
        if model.connection != "live" { return "Offline" }
        return model.status?.profile.autonomyMode == "ask" ? "Manual" : "Online"
    }

    // MARK: - Viewport

    private var viewport: some View {
        GeometryReader { viewport in
            ScrollViewReader { proxy in
                ZStack {
                    ScrollView {
                        Color.clear.frame(height: 0).id("maki-page-top")
                        Group {
                            switch page {
                            case .home:
                                MakiHomeView(model: model, actions: actions)
                            case .chat:
                                MakiChatView(
                                    model: model, actions: actions,
                                    measureBottom: chatMeasureEnabled
                                )
                            case .world:
                                MakiWorldView(model: model, actions: actions)
                            case .work:
                                MakiWorkView(model: model, actions: actions)
                            case .task:
                                MakiTaskView(model: model, actions: actions, goalID: selectedGoalID)
                            case .live:
                                MakiLiveView(model: model, actions: actions, goalID: selectedGoalID)
                            case .project:
                                MakiProjectView(model: model, actions: actions, projectID: selectedProjectID)
                            case .interests:
                                MakiInterestsView(model: model, actions: actions)
                            case .interestDetail:
                                MakiInterestView(model: model, actions: actions, topic: selectedInterest)
                            case .journal:
                                MakiJournalView(model: model, actions: actions)
                            case .journalDetail:
                                MakiJournalEntryView(model: model, actions: actions, index: selectedJournal)
                            case .selfDetail:
                                MakiSelfView(model: model, actions: actions)
                            case .memories:
                                MakiMemoriesView(model: model, actions: actions)
                            case .memoryDetail:
                                MakiMemoryView(model: model, actions: actions, key: selectedMemory)
                            case .settings:
                                MakiSettingsView(model: model, actions: actions)
                            case .connections:
                                MakiConnectionsView(model: model, actions: actions)
                            case .approval:
                                MakiApprovalView(model: model, actions: actions, requestID: selectedApprovalID)
                            case .inspector:
                                MakiInspectorView(model: model, actions: actions)
                            case .projects:
                                MakiProjectsView(model: model, actions: actions)
                            case .collections:
                                MakiCollectionsView(model: model, actions: actions)
                            case .collectionDetail:
                                MakiCollectionView(model: model, actions: actions, itemID: selectedCollection)
                            case .workspace:
                                MakiWorkspaceView(model: model, actions: actions)
                            case .artifact:
                                MakiArtifactView(model: model, actions: actions, ref: selectedArtifact)
                            case .permissions:
                                MakiPermissionsView(model: model, actions: actions)
                            }
                        }
                        .id(page)
                        .padding(.horizontal, 23)
                        .padding(.top, 8)
                        .padding(.bottom, 16)
                        // A short transcript fills the viewport from the top.
                        // Longer conversations can still open at their latest reply.
                        .frame(minHeight: page == .chat ? viewport.size.height : nil, alignment: .top)
                        .offset(x: pageOffset)
                        .opacity(pageOpacity)
                    }
                    .scrollIndicators(.hidden)
                    .defaultScrollAnchor(page == .chat ? .bottom : .top)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .coordinateSpace(name: "maki-viewport")
                    .onPreferenceChange(MakiChatBottomOffsetKey.self) { bottom in
                        guard chatMeasureEnabled else { return }
                        let threshold = page == .chat ? viewport.size.height + 180 : viewport.size.height + 24
                        let atBottom = bottom <= threshold
                        if chatAtBottom != atBottom { chatAtBottom = atBottom }
                    }
                    .onChange(of: page) { _, newPage in
                        if newPage == .chat {
                            chatAtBottom = true
                            DispatchQueue.main.async {
                                scrollTalk(proxy)
                            }
                            DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) {
                                scrollTalk(proxy)
                            }
                        } else {
                            proxy.scrollTo("maki-page-top", anchor: .top)
                            chatAtBottom = true
                        }
                    }
                    .onChange(of: model.messages.count) { _, count in
                        if page == .chat && count == 0 {
                            chatAtBottom = true
                            scrollTalk(proxy)
                        } else {
                            pinChatIfNeeded(proxy)
                        }
                    }
                    .onChange(of: model.busy) { _, _ in
                        pinChatIfNeeded(proxy)
                    }
                    .onChange(of: model.waitingToSend) { _, _ in
                        pinChatIfNeeded(proxy)
                    }

                    if let confirmation = model.confirmation {
                        MakiConfirmationCard(
                            confirmation: confirmation,
                            cancel: { model.dismissConfirmation() },
                            confirm: { model.confirmPendingAction() }
                        )
                        .zIndex(2)
                    }
                }
            }
        }
    }

    /// The chat bottom marker only needs to be live once the shell has settled.
    /// Detaching it during the morph removes a preference graph traversal from
    /// every animation frame while keeping the marker for scroll-to-bottom.
    private func scheduleChatMeasure() {
        chatMeasureEnabled = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) {
            chatMeasureEnabled = true
        }
    }

    private func scrollTalk(_ proxy: ScrollViewProxy) {
        guard page == .chat else { return }
        if model.messages.isEmpty {
            proxy.scrollTo("maki-page-top", anchor: .top)
        } else {
            proxy.scrollTo("maki-chat-bottom", anchor: .bottom)
        }
    }

    /// New messages only follow the viewport when the operator was already at
    /// the bottom. Reading old history never gets yanked forward by a reply.
    /// A send always follows: the operator just chose to send, and layout may
    /// not have reported the new bottom offset yet.
    private func pinChatIfNeeded(_ proxy: ScrollViewProxy) {
        guard page == .chat else { return }
        let sentByOperator = model.messages.last?.fromUser == true
        if sentByOperator { chatAtBottom = true }
        guard sentByOperator || chatAtBottom else { return }
        let scroll = {
            if sentByOperator {
                // A send should land at the bottom immediately, not animate
                // through the old transcript while the composer is focused.
                scrollTalk(proxy)
            } else {
                withAnimation(reduced ? nil : IslandMotion.fast) {
                    scrollTalk(proxy)
                }
            }
        }
        DispatchQueue.main.async { scroll() }
        if sentByOperator {
            // The bubble and busy row may lay out a frame after the change.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { scroll() }
        }
    }

    // MARK: - Composer and navigation

    private var composer: some View {
        VStack(spacing: 9) {
            if voice.isStarting {
                voiceLine("Opening microphone…")
            } else if voice.isFinalizing {
                voiceLine("Finishing that thought…")
            } else if voice.isRecording || !voice.transcript.isEmpty {
                voiceLine(voice.transcript.isEmpty ? "Listening…" : voice.transcript)
            }
            if !voice.error.isEmpty {
                HStack(spacing: 8) {
                    Text(voice.error)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.amberSoft)
                        .lineLimit(2)
                    if voice.hasDeniedPermission {
                        Button("Settings") { voice.openPermissionSettings() }
                            .buttonStyle(MakiButtonStyle())
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            HStack(spacing: 7) {
                TextField("Hey, Maki…", text: $model.draft)
                    .textFieldStyle(.plain)
                    .font(.system(size: 14))
                    .foregroundStyle(Color(hex: 0xEEEEEE))
                    .focused($composerFocused)
                    .onSubmit(sendFromComposer)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 7)

                MakiIcon(
                    name: voice.isStarting ? "hourglass" : (voice.isRecording ? "waveform" : "mic"),
                    size: 15
                )
                .foregroundStyle(voice.isRecording ? MakiPalette.amber : Color(hex: 0xBBBBBB))
                .frame(width: 30, height: 30)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(voice.isRecording ? MakiPalette.amber.opacity(0.12) : .clear)
                )
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 0)
                        .onChanged { _ in
                            guard !micHeld else { return }
                            micHeld = true
                            voice.start()
                        }
                        .onEnded { _ in
                            guard micHeld else { return }
                            micHeld = false
                            if voice.isStarting || voice.isRecording { voice.stop() }
                        }
                )
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Hold to dictate")
                .accessibilityAction(named: "Start dictation") { voice.start() }
                .accessibilityAction(named: "Stop dictation") { voice.stop() }
                .help("Hold to dictate; release to send")
                .onChange(of: voice.isRecording) { _, recording in
                    model.listening = recording
                }

                if model.activeReplyTurnID != nil {
                    Button {
                        model.cancelTurn()
                    } label: {
                        MakiIcon(name: "stop.circle", size: 15)
                            .foregroundStyle(MakiPalette.text)
                    }
                    .buttonStyle(MakiIconButtonStyle())
                    .disabled(!model.canCancelReply)
                    .keyboardShortcut(.escape, modifiers: .command)
                    .help("Stop this reply")
                    .accessibilityLabel("Stop this reply")
                }

                Button(action: sendFromComposer) {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(canSend ? Color(hex: 0x111111) : Color(hex: 0x666666))
                        .frame(width: 33, height: 33)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(canSend ? Color(hex: 0xE5E5E3) : Color(hex: 0x2B2B2B))
                        )
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.94))
                .disabled(!canSend)
                .help("Send message")
                .accessibilityLabel("Send message")
            }
            .padding(7)
            .background(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(Color(hex: 0x161616))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .stroke(
                        composerFocused ? Color(hex: 0x9A9A9A) : Color(hex: 0x3B3B3B),
                        lineWidth: 1
                    )
            )
            .animation(reduced ? nil : IslandMotion.fast, value: composerFocused)

            nav
        }
        .padding(.horizontal, 23)
        .padding(.top, 10)
        .padding(.bottom, 15)
        .background(Color.black)
        .overlay(alignment: .top) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
        .animation(reduced ? nil : IslandMotion.medium, value: voice.isRecording)
        .animation(reduced ? nil : IslandMotion.medium, value: voice.error)
        .onChange(of: composerFocused) { _, focused in
            model.composerFocused = focused
        }
    }

    private func voiceLine(_ text: String) -> some View {
        HStack(spacing: 6) {
            MakiDot(live: voice.isRecording, size: 4, breathing: false)
            Text(text)
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
                .lineLimit(2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var canSend: Bool {
        !model.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private func sendFromComposer() {
        guard canSend else { return }
        model.send()
        go(.chat)
    }

    private var nav: some View {
        HStack(spacing: 4) {
            navButton(.home, title: "Now", icon: "house")
            navButton(.chat, title: "Talk", icon: "bubble.left")
            navButton(.world, title: "World", icon: "globe")
            navButton(.work, title: workTitle, icon: "briefcase")
        }
        .animation(reduced ? nil : IslandMotion.nav, value: page)
    }

    private var workTitle: String {
        model.activeWorkCount > 0 ? "Tasks \(model.activeWorkCount)" : "Tasks"
    }

    private func navButton(_ target: MakiPage, title: String, icon: String) -> some View {
        let active = navActive(target)
        return MakiHover { hovering in
            Button {
                go(target)
                if target == .chat { focusComposer(after: 0.12) }
            } label: {
                HStack(spacing: 6) {
                    MakiIcon(name: icon, size: 15)
                    Text(title)
                        .font(.system(size: 12, weight: active ? .semibold : .regular))
                        .lineLimit(1)
                }
                .foregroundStyle(active || hovering ? .white : Color(hex: 0xBDBDBD))
                .frame(maxWidth: .infinity, minHeight: 36)
                .padding(.horizontal, 3)
                .background {
                    if active {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color(hex: 0x202020))
                            .overlay(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .stroke(Color(hex: 0x303030), lineWidth: 1)
                            )
                            .matchedGeometryEffect(id: "maki-nav-marker", in: navNamespace)
                    } else if hovering {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.white.opacity(0.045))
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.96))
            .animation(reduced ? nil : IslandMotion.spring, value: hovering)
            .accessibilityLabel(title)
            .accessibilityValue(active ? "Selected" : "")
            .accessibilityAddTraits(active ? .isSelected : [])
        }
    }

    private func navActive(_ target: MakiPage) -> Bool {
        if target == page { return true }
        if target == .work {
            return [.task, .live, .approval, .artifact].contains(page)
        }
        if target == .world {
            return [.world, .project, .projects, .interests, .interestDetail, .journal,
                    .journalDetail, .collections, .collectionDetail, .workspace,
                    .memories, .memoryDetail, .artifact, .selfDetail].contains(page)
        }
        return false
    }

    // MARK: - Actions

    private var actions: MakiActions {
        MakiActions(
            controller: controller,
            go: go,
            back: back,
            openGoal: { id in
                controller.expand(activate: true)
                selectedGoalID = id
                go(.task)
            },
            openProject: { id in
                controller.expand(activate: true)
                selectedProjectID = id
                go(.project)
            },
            openInterest: { topic in
                controller.expand(activate: true)
                selectedInterest = topic
                go(.interestDetail)
            },
            openMemory: { key in
                controller.expand(activate: true)
                selectedMemory = key
                go(.memoryDetail)
            },
            openJournal: { index in
                controller.expand(activate: true)
                selectedJournal = index
                go(.journalDetail)
            },
            openArtifact: { ref in
                controller.expand(activate: true)
                selectedArtifact = ref
                go(.artifact)
            },
            openCollection: { id in
                controller.expand(activate: true)
                selectedCollection = id
                go(.collectionDetail)
            },
            reviewApproval: { id in
                controller.expand(activate: true)
                selectedApprovalID = id
                go(.approval)
            },
            notify: { message in model.showToast(message) },
            stopListening: {
                voice.cancel()
                model.listening = false
            }
        )
    }

    private func go(_ target: MakiPage) {
        if target != page { model.dismissConfirmation() }
        MakiHoverCoordinator.shared.reset()
        guard target != page else {
            // Only an explicit Talk action takes focus. Home, glance, page
            // changes and hover never steal the keyboard from the operator.
            if target == .chat { focusComposer(after: 0.1) }
            return
        }
        trail.append(page)
        updateShellWidth(for: target, animated: false)
        transition(to: target)
        if target == .memories { model.loadMemories() }
    }

    private func back() {
        model.dismissConfirmation()
        MakiHoverCoordinator.shared.reset()
        let previous = trail.popLast() ?? .home
        updateShellWidth(for: previous, animated: false)
        transition(to: previous)
    }

    private func transition(to target: MakiPage) {
        guard !reduced else {
            pageOffset = 0
            pageOpacity = 1
            page = target
            return
        }
        var instant = Transaction()
        instant.disablesAnimations = true
        withTransaction(instant) {
            // Snap the width before the new page lays out. Animating the
            // shell width reflows every line of text on the way; a clean
            // fade is faster and reads like a normal page change.
            pageOffset = 0
            pageOpacity = 0
            page = target
        }
        withAnimation(IslandMotion.fast) {
            pageOpacity = 1
        }
    }

    private func updateShellWidth(for target: MakiPage? = nil, animated: Bool = true) {
        let resolved = target ?? page
        let width = resolved.deep ? metrics.deepWidth : metrics.expandedWidth
        guard model.shellWidth != width else { return }
        if reduced || !animated {
            var instant = Transaction()
            instant.disablesAnimations = true
            withTransaction(instant) { model.shellWidth = width }
        } else {
            withAnimation(IslandMotion.fast) { model.shellWidth = width }
        }
    }

    private func focusComposer(after delay: TimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
            guard model.expanded else { return }
            composerFocused = true
        }
    }

    private func handleEscape() {
        model.voiceReplyPinned = false
        if model.confirmation != nil {
            model.dismissConfirmation()
            return
        }
        if model.glanceVisible {
            model.hideGlance()
            return
        }
        if voice.isStarting || voice.isRecording || voice.isFinalizing {
            voice.cancel()
            model.listening = false
            return
        }
        guard model.expanded else { return }
        if page == .home {
            controller.collapse()
        } else {
            back()
        }
    }
}

// MARK: - Glance

private struct MakiGlanceView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let level: Double
    let suspended: Bool
    let close: () -> Void

    private enum Target {
        case approval(String)
        case collection(String)
        case goal(String)
        case project(String)
        case page(MakiPage)
    }

    private var mood: MakiMood { model.makiMood }

    var body: some View {
        let copy = glanceCopy
        ZStack(alignment: .topLeading) {
            // The glance is one large open target. Controls above consume
            // their own taps; the empty body expands the shell.
            Color.clear
                .contentShape(Rectangle())
                .onTapGesture { openExpanded() }
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 7) {
                MakiDot(
                    live: model.connection == "live" && !suspended,
                    size: 5,
                    breathing: model.connection == "live" && !suspended
                )
                Text(copy.kicker)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(MakiPalette.muted)
                Spacer(minLength: 6)
                Button(action: close) {
                    MakiIcon(name: "xmark", size: 12)
                        .foregroundStyle(MakiPalette.muted)
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.9))
                .accessibilityLabel("Close glance")
            }

            Text(copy.title)
                .font(.system(size: 16, weight: .semibold))
                .tracking(-0.3)
                .foregroundStyle(MakiPalette.text)
                .padding(.top, 4)
                .fixedSize(horizontal: false, vertical: true)

            Text(copy.desc)
                .font(MakiType.bodySecondary)
                .foregroundStyle(MakiPalette.muted)
                .padding(.top, 5)
                .fixedSize(horizontal: false, vertical: true)

            if let progress = copy.progress {
                MakiProgress(value: progress, height: 2)
                    .padding(.top, 9)
            }

            MakiWaveform(
                mood: mood,
                height: 24,
                level: level,
                suspended: suspended
            )
            .padding(.vertical, 3)

            HStack(spacing: 6) {
                if copy.later != "Close" {
                    Button(copy.later) {
                        close()
                    }
                    .buttonStyle(MakiButtonStyle(kind: .flat, compact: true))
                }
                if case .project(let id) = copy.target,
                   let project = model.glanceProject, project.id == id {
                    Button("Clear") {
                        model.clearGlanceProject(project)
                    }
                    .buttonStyle(MakiButtonStyle(kind: .secondary, compact: true))
                    Button("Delete project") {
                        model.hideGlance()
                        actions.controller.expand(activate: true)
                        model.askConfirmation(
                            title: "Delete \(project.title)?",
                            message: "This removes the personal project from Maki. It cannot be undone.",
                            confirmLabel: "Delete project"
                        ) {
                            model.deletePersonalProject(project)
                        }
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger, compact: true))
                    .disabled(!model.canUpdatePersonalProject)
                }
                Spacer(minLength: 6)
                Button(copy.primary) {
                    perform(copy.target)
                }
                .buttonStyle(MakiButtonStyle(kind: .primary, compact: true))
            }
        }
        .padding(.horizontal, 17)
        .padding(.top, 7)
        .padding(.bottom, 14)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func openExpanded() {
        model.hideGlance()
        actions.controller.expand(activate: true)
    }

    private var glanceCopy: (
        kicker: String, title: String, desc: String, primary: String, later: String,
        target: Target, progress: Double?
    ) {
        if suspended {
            return (
                "Autonomy suspended",
                "Activity paused.",
                "I won’t run autonomous work until you resume me.",
                "Open controls",
                "Close",
                .page(.settings),
                nil
            )
        }
        if let approval = model.approvals.first {
            return (
                MakiApprovalText.title(approval),
                "Can I take this action?",
                MakiApprovalText.summary(approval),
                "Review exact request",
                "Later",
                .approval(approval.id),
                nil
            )
        }
        if let initiative = model.readyInitiative {
            return (
                "Something to share",
                "I found something.",
                initiative.summary ?? "A discovery I think you’d like.",
                "Tell me more",
                "Later",
                .collection(initiative.id),
                nil
            )
        }
        switch mood {
        case .working:
            if let goal = model.currentGoal {
                let progress = model.activeBatch.flatMap { batch in
                    batch.total > 0 ? Double(batch.done) / Double(batch.total) : nil
                }
                return (
                    "Working for you",
                    goal.title,
                    goal.detail ?? goal.attemptLabel ?? "Making progress.",
                    "View work",
                    "Close",
                    .goal(goal.id),
                    progress
                )
            }
            return (
                "Working for you",
                "Making progress.",
                model.currentWorkTitle ?? "A task is running.",
                "View work",
                "Close",
                .page(.work),
                nil
            )
        case .resting:
            return (
                "Ready",
                "Nothing needs you.",
                "I’ll keep watch and surface what matters.",
                "Talk",
                "Close",
                .page(.chat),
                nil
            )
        case .listening:
            return (
                "Listening",
                "I’m listening.",
                "Open the composer to send a message.",
                "Talk",
                "Close",
                .page(.chat),
                nil
            )
        case .offline:
            return (
                "Connection",
                "Reconnecting.",
                "I can’t reach the resident right now.",
                "Talk",
                "Close",
                .page(.chat),
                nil
            )
        default:
            if let project = model.glanceProject {
                return (
                    "On my own time",
                    project.title,
                    project.interest,
                    "See what I made",
                    "Close",
                    .project(project.id),
                    nil
                )
            }
            // A cleared project stays quiet until Maki actually updates it.
            // With nothing left to show, rest instead of surfacing another
            // personal card the operator already dismissed.
            if !(model.status?.life?.projects ?? []).isEmpty {
                return (
                    "Ready",
                    "Nothing needs you.",
                    "I’ll keep watch and surface what matters.",
                    "Talk",
                    "Close",
                    .page(.chat),
                    nil
                )
            }
            return (
                "On my own time",
                "Making little landscapes.",
                "I’m exploring with simple rules and a very small alphabet.",
                "Open world",
                "Close",
                .page(.world),
                nil
            )
        }
    }

    private func perform(_ target: Target) {
        model.hideGlance()
        switch target {
        case .approval(let id):
            actions.reviewApproval(id)
        case .collection(let id):
            actions.openCollection(id)
        case .goal(let id):
            actions.openGoal(id)
        case .project(let id):
            actions.openProject(id)
        case .page(let page):
            actions.controller.expand(activate: true)
            actions.go(page)
        }
    }
}
