import AppKit
import SwiftUI

struct NotchView: View {
    @ObservedObject var model: NotchModel
    let controller: NotchPanelController

    @FocusState private var composerFocused: Bool
    @StateObject private var voice = VoiceInput()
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
    @State private var placeholderWiggle = false
    @State private var sendBounce = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { reduceMotion || reducePreference }
    private var metrics: IslandMetrics { model.metrics }
    private var mood: MakiMood { model.makiMood }
    private var shellWidth: CGFloat {
        page.deep ? metrics.deepWidth : metrics.expandedWidth
    }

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
        // Hover stays in AppKit's stable tracking area. There is deliberately
        // no SwiftUI .onHover here; that teardown crashed during the swap.
        .onExitCommand(perform: handleEscape)
        .onAppear {
            configureVoice()
            updateShellWidth()
        }
        .onChange(of: model.expanded) { _, expanded in
            guard expanded else { return }
            updateShellWidth()
            focusComposer(after: 0.28)
        }
        .onChange(of: page) { _, _ in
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
            focusComposer(after: 0.16)
        }
    }

    // MARK: - Collapsed mini shell

    private var collapsed: some View {
        VStack(spacing: 0) {
            Color.clear.frame(height: metrics.compactTop)
            HStack(spacing: 0) {
                compactLeftWing
                    .frame(maxWidth: .infinity, alignment: .leading)
                Color.clear.frame(width: metrics.notchWidth)
                compactRightWing
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }
            .padding(.horizontal, Self.compactWingPadding)
            .frame(width: metrics.compactWidth, height: metrics.compactHeight)
            .background(
                MakiCompactShape()
                    .fill(MakiPalette.black)
                    .shadow(color: .black.opacity(0.5), radius: 18, y: 10)
            )
            .overlay(
                MakiCompactShape().stroke(Color(hex: 0x424248), lineWidth: 1)
            )
            .contentShape(MakiCompactShape())
            .onTapGesture { controller.expand(activate: true) }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Maki, \(miniText)")
            .accessibilityAddTraits(.isButton)
            .help("Open Maki")
        }
        .frame(maxWidth: .infinity, alignment: .top)
    }

    private static let compactWingPadding: CGFloat = 10

    /// Space beside the physical camera housing. Content shrinks or drops the
    /// label rather than sliding under the cutout.
    private var compactWing: CGFloat {
        max(0, (metrics.compactWidth - metrics.notchWidth - Self.compactWingPadding * 2) / 2)
    }

    private var compactLeftWing: some View {
        HStack(spacing: 4) {
            MakiFace(
                mood: mood,
                size: min(27, max(18, compactWing - 14)),
                gazeAnchor: notchGazeAnchor,
                lowPower: true
            )
            MakiDot(live: statusLive, size: 6)
            if compactWing >= 92 {
                Text(miniText)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xDDDDDD))
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
        }
    }

    private var compactRightWing: some View {
        HStack(spacing: 3) {
            MakiWaveform(
                mood: mood,
                height: 22,
                level: voice.isRecording ? voice.level : 0,
                lowPower: true
            )
            .frame(width: max(18, min(70, compactWing - 16)))
            Image(systemName: "chevron.down")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Color(hex: 0xDDDDDD))
                .scaleEffect(mood == .waiting ? 1.16 : 1)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: mood)
        }
    }

    private var notchGazeAnchor: CGPoint? {
        guard let screen = NSScreen.main else { return nil }
        return CGPoint(x: screen.frame.midX, y: screen.frame.maxY - metrics.compactHeight / 2)
    }

    private var miniText: String {
        if model.status?.profile.paused == true { return "Suspended" }
        if mood == .waiting { return "Approval needed" }
        if mood == .listening { return "Listening" }
        if model.readyInitiative != nil { return "Something to share" }
        if mood == .working { return "Working" }
        if mood == .resting { return "Maki" }
        if mood == .offline { return "Offline" }
        return "Maki"
    }

    // MARK: - Expanded shell

    private var expanded: some View {
        let shape = MakiShellShape(topRadius: 0, bottomRadius: 26)
        return VStack(spacing: 0) {
            Color.clear.frame(height: metrics.expandedTop)
            ZStack(alignment: .bottom) {
                VStack(spacing: 0) {
                    chrome
                    viewport
                    composer
                }
                .frame(width: shellWidth, height: metrics.expandedHeight, alignment: .top)
                .background(
                    shape.fill(MakiPalette.black)
                        .shadow(color: .black.opacity(0.55), radius: 45, y: 26)
                )
                .clipShape(shape)
                .overlay(shape.stroke(Color(hex: 0x424248), lineWidth: 1))
                .simultaneousGesture(TapGesture().onEnded { controller.activate() })
                .animation(reduced ? nil : MakiMotion.spring, value: page.deep)

                if let banner = model.banner {
                    bannerCard(banner)
                        .frame(maxHeight: .infinity, alignment: .top)
                        .padding(.top, 54)
                        .transition(.move(edge: .top).combined(with: .opacity))
                        .allowsHitTesting(false)
                }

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
                        .padding(.bottom, 102)
                        .transition(
                            .scale(scale: 0.92)
                                .combined(with: .move(edge: .bottom))
                                .combined(with: .opacity)
                        )
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .top)
        .animation(reduced ? nil : MakiMotion.spring, value: model.toast)
        .animation(reduced ? nil : MakiMotion.spring, value: model.banner)
    }

    private func bannerCard(_ banner: NotchBanner) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(banner.title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MakiPalette.text)
            if !banner.message.isEmpty {
                Text(banner.message)
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .frame(maxWidth: 380, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .fill(Color(hex: 0x191919))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .stroke(
                    banner.style == .attention ? Color(hex: 0x775C46) : Color(hex: 0x4A4A4A),
                    lineWidth: 1
                )
        )
        .shadow(color: .black.opacity(0.35), radius: 12, y: 6)
    }

    private var chrome: some View {
        HStack(spacing: 7) {
            MakiHover { hovering in
                Button {
                    go(.home)
                } label: {
                    Text("maki.")
                        .font(.system(size: 20, weight: .bold))
                        .tracking(-1)
                        .foregroundStyle(hovering ? .white : MakiPalette.text)
                        .scaleEffect(hovering ? 1.03 : 1, anchor: .leading)
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.96))
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
                .accessibilityLabel("Maki home")
            }

            Text("resident")
                .font(.system(size: 11, design: .monospaced))
                .tracking(0.5)
                .foregroundStyle(MakiPalette.muted)

            Spacer(minLength: 8)

            HStack(spacing: 6) {
                MakiDot(
                    live: statusLive,
                    pulse: [.working, .listening, .waiting, .sharing, .happy].contains(mood)
                )
                Text(statusText)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xBCBCBC))
                    .contentTransition(.opacity)
                    .animation(MakiMotion.reduced ? nil : MakiMotion.soft, value: statusText)
            }

            Button {
                go(.settings)
            } label: {
                MakiIcon(name: "slider.horizontal.3", size: 16)
            }
            .buttonStyle(MakiIconButtonStyle(active: settingsPages.contains(page)))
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
        .padding(.top, 13)
        .padding(.bottom, 8)
    }

    private var settingsPages: [MakiPage] { [.settings, .permissions, .inspector] }

    private var statusLive: Bool {
        model.connection == "live" && model.status?.profile.paused != true
    }

    private var statusText: String {
        if model.status?.profile.paused == true { return "Suspended" }
        if model.connection != "live" { return "Offline" }
        return model.status?.profile.autonomyMode == "full" ? "Online" : "Manual"
    }

    // MARK: - Viewport and pages

    private var viewport: some View {
        ScrollViewReader { proxy in
            ScrollView {
                Color.clear.frame(height: 0).id("maki-page-top")
                Group {
                    switch page {
                    case .home:
                        MakiHomeView(model: model, actions: actions)
                    case .chat:
                        MakiChatView(model: model, actions: actions)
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
                .offset(x: pageOffset)
                .opacity(pageOpacity)
            }
            .scrollIndicators(.hidden)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onChange(of: page) { _, _ in
                proxy.scrollTo("maki-page-top", anchor: .top)
            }
        }
    }

    // MARK: - Composer

    private var composer: some View {
        VStack(spacing: 9) {
            if voice.isStarting {
                voiceLine("Starting microphone…")
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            } else if voice.isFinalizing {
                voiceLine("Finishing that thought…")
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            } else if voice.isRecording || !voice.transcript.isEmpty {
                voiceLine(voice.transcript.isEmpty ? "Listening…" : voice.transcript)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
            if !voice.error.isEmpty {
                HStack(spacing: 8) {
                    Text(voice.error)
                        .font(.system(size: 11))
                        .foregroundStyle(Color(hex: 0xD39A84))
                        .lineLimit(2)
                    if voice.hasDeniedPermission {
                        Button("Settings") { voice.openPermissionSettings() }
                            .buttonStyle(MakiButtonStyle(kind: .secondary))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            HStack(spacing: 7) {
                ZStack(alignment: .leading) {
                    if model.draft.isEmpty {
                        Text("Hey, Maki…")
                            .font(.system(size: 14))
                            .foregroundStyle(Color(hex: 0x777777))
                            .offset(x: placeholderWiggle ? 2 : 0, y: composerFocused ? -1 : 0)
                            .rotationEffect(.degrees(placeholderWiggle ? -1.4 : 0))
                            .animation(
                                reduced ? nil : .interpolatingSpring(stiffness: 220, damping: 7),
                                value: placeholderWiggle
                            )
                            .allowsHitTesting(false)
                    }
                    TextField("", text: $model.draft)
                        .textFieldStyle(.plain)
                        .font(.system(size: 14))
                        .foregroundStyle(Color(hex: 0xEEEEEE))
                        .focused($composerFocused)
                        .onSubmit(sendFromComposer)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 7)
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                Button {
                    model.sendScreenshot()
                    go(.chat)
                } label: {
                    MakiIcon(name: "camera.viewfinder", size: 15)
                }
                .buttonStyle(MakiIconButtonStyle())
                .disabled(model.busy)
                .help("Look at my screen")
                .accessibilityLabel("Look at my screen")

                Button {
                    if voice.isStarting || voice.isRecording || voice.isFinalizing {
                        voice.cancel()
                        model.listening = false
                    } else {
                        voice.start()
                    }
                } label: {
                    MakiIcon(
                        name: voice.isStarting ? "hourglass" : (voice.isRecording ? "stop.fill" : "mic"),
                        size: 15
                    )
                    .foregroundStyle(
                        voice.isRecording || voice.isStarting
                            ? MakiPalette.sageBright
                            : Color(hex: 0xBBBBBB)
                    )
                    .symbolEffect(
                        .pulse,
                        options: .repeating,
                        isActive: voice.isRecording && !reduced
                    )
                }
                .buttonStyle(MakiIconButtonStyle())
                .help(voice.isStarting ? "Cancel microphone" : (voice.isRecording ? "Stop dictation" : "Dictate"))
                .accessibilityLabel(
                    voice.isStarting ? "Cancel microphone" : (voice.isRecording ? "Stop dictation" : "Start dictation")
                )
                .onChange(of: voice.isRecording) { _, recording in
                    model.listening = recording
                    if recording {
                        model.mascot = .listening
                    } else if model.approvals.isEmpty && !model.busy && model.connection == "live" {
                        model.mascot = .idle
                    }
                }

                if model.activeReplyTurnID != nil {
                    Button {
                        model.cancelTurn()
                    } label: {
                        MakiIcon(name: "stop.circle", size: 15)
                            .foregroundStyle(MakiPalette.sageBright)
                    }
                    .buttonStyle(MakiIconButtonStyle())
                    .disabled(!model.canCancelReply)
                    .keyboardShortcut(.escape, modifiers: .command)
                    .help("Stop this reply")
                    .accessibilityLabel("Stop this reply")
                    .transition(.scale(scale: 0.8).combined(with: .opacity))
                }

                MakiHover { hovering in
                    Button(action: sendFromComposer) {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(canSend ? Color(hex: 0x111111) : Color(hex: 0x666666))
                            .frame(width: 33, height: 33)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(canSend ? MakiPalette.accent : Color(hex: 0x2B2B2B))
                            )
                            .scaleEffect(sendBounce ? 1.18 : hovering ? 1.06 : 1)
                    }
                    .buttonStyle(MakiPressButtonStyle(scale: 0.88))
                    .disabled(!canSend)
                    .shadow(
                        color: canSend ? MakiPalette.accent.opacity(hovering ? 0.28 : 0.10) : .clear,
                        radius: hovering ? 9 : 5
                    )
                    .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
                    .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: sendBounce)
                    .help("Send message")
                    .accessibilityLabel("Send message")
                }
            }
            .padding(7)
            .background(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(Color(hex: 0x161616))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .stroke(
                        composerFocused ? Color(hex: 0xBDBDBD) : Color(hex: 0x3B3B3B),
                        lineWidth: 1
                    )
            )
            .shadow(
                color: composerFocused ? MakiPalette.accent.opacity(0.10) : .clear,
                radius: 12
            )
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: composerFocused)

            nav
        }
        .padding(.horizontal, 23)
        .padding(.top, 10)
        .padding(.bottom, 15)
        .background(MakiPalette.black)
        .overlay(alignment: .top) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
        .animation(reduced ? nil : MakiMotion.quick, value: voice.isRecording)
        .animation(reduced ? nil : MakiMotion.quick, value: voice.error)
        .onChange(of: composerFocused) { _, focused in
            model.composerFocused = focused
            guard focused, !reduced else {
                placeholderWiggle = false
                return
            }
            placeholderWiggle = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.26) {
                placeholderWiggle = false
            }
        }
    }

    private func voiceLine(_ text: String) -> some View {
        HStack(spacing: 6) {
            MakiDot(live: voice.isRecording, size: 4, pulse: true)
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
        guard !reduced else { return }
        sendBounce = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.22) {
            sendBounce = false
        }
    }

    private var nav: some View {
        HStack(spacing: 13) {
            navButton(.home, title: "Now", icon: "house")
            navButton(.chat, title: "Talk", icon: "bubble.left")
            navButton(.world, title: "His world", icon: "globe")
            navButton(.work, title: workTitle, icon: "briefcase")
            Spacer(minLength: 0)
        }
        .padding(.top, 1)
    }

    private var workTitle: String {
        model.activeWorkCount > 0 ? "Work (\(model.activeWorkCount))" : "Work"
    }

    private func navButton(_ target: MakiPage, title: String, icon: String) -> some View {
        let active = navActive(target)
        return MakiHover { hovering in
            Button {
                go(target)
            } label: {
                HStack(spacing: 6) {
                    MakiIcon(name: icon, size: 16)
                        .rotationEffect(.degrees(active ? -4 : hovering ? 3 : 0))
                    Text(title)
                        .font(.system(size: 12, weight: active ? .semibold : .regular))
                        .scaleEffect(active ? 1.02 : 1, anchor: .leading)
                }
                .foregroundStyle(
                    active ? .white : hovering ? Color(hex: 0xE4E4E4) : Color(hex: 0xBDBDBD)
                )
                .padding(.horizontal, 6)
                .padding(.vertical, 5)
                .background(
                    Capsule().fill(
                        active
                            ? Color.white.opacity(0.085)
                            : hovering ? Color.white.opacity(0.045) : .clear
                    )
                )
                .contentShape(Capsule())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.92))
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: active)
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
            .accessibilityLabel(title)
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

    // MARK: - Navigation and actions

    private var actions: MakiActions {
        MakiActions(
            controller: controller,
            go: go,
            back: back,
            openGoal: { id in
                selectedGoalID = id
                go(.task)
            },
            openProject: { id in
                selectedProjectID = id
                go(.project)
            },
            openInterest: { topic in
                selectedInterest = topic
                go(.interestDetail)
            },
            openMemory: { key in
                selectedMemory = key
                go(.memoryDetail)
            },
            openJournal: { index in
                selectedJournal = index
                go(.journalDetail)
            },
            openArtifact: { ref in
                selectedArtifact = ref
                go(.artifact)
            },
            openCollection: { id in
                selectedCollection = id
                go(.collectionDetail)
            },
            reviewApproval: { id in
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
        guard target != page else {
            if target == .home { focusComposer(after: 0.1) }
            return
        }
        trail.append(page)
        transition(to: target, direction: 1)
        updateShellWidth()
        if target == .memories { model.loadMemories() }
    }

    private func back() {
        let previous = trail.popLast() ?? .home
        transition(to: previous, direction: -1)
        updateShellWidth()
    }

    /// The new page starts a little to the travel direction, then springs home.
    /// Back reverses it. Reduce Motion switches instantly.
    private func transition(to target: MakiPage, direction: CGFloat) {
        guard !reduced else {
            pageOffset = 0
            pageOpacity = 1
            page = target
            return
        }
        var instant = Transaction()
        instant.disablesAnimations = true
        withTransaction(instant) {
            pageOffset = 18 * direction
            pageOpacity = 0
            page = target
        }
        withAnimation(MakiMotion.page) {
            pageOffset = 0
            pageOpacity = 1
        }
    }

    private func updateShellWidth() {
        model.shellWidth = page.deep ? metrics.deepWidth : metrics.expandedWidth
    }

    private func focusComposer(after delay: TimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
            guard model.expanded else { return }
            composerFocused = true
        }
    }

    private func handleEscape() {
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

    private func configureVoice() {
        voice.onFinal = { text in
            model.draft = text
            model.send(spoken: true)
            go(.chat)
        }
        voice.onPartial = { text in
            model.draft = text
        }
    }
}
