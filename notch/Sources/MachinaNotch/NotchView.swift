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
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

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
            Color.clear.frame(height: metrics.shellTop)
            HStack(spacing: 10) {
                MakiFace(mood: mood, size: 27)
                Text(miniText)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xDDDDDD))
                    .lineLimit(1)
                    .truncationMode(.tail)
                MakiWaveform(mood: mood, height: 26, level: voice.isRecording ? voice.level : 0)
                    .frame(width: 85)
                Image(systemName: "chevron.down")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color(hex: 0xDDDDDD))
            }
            .padding(.horizontal, 14)
            .frame(width: metrics.compactWidth, height: metrics.compactHeight)
            .background(MakiCompactShape().fill(MakiPalette.black))
            .overlay(
                MakiCompactShape().stroke(Color(hex: 0x424248), lineWidth: 1)
            )
            .shadow(color: .black.opacity(0.5), radius: 18, y: 10)
            .contentShape(MakiCompactShape())
            .onTapGesture { controller.expand(activate: true) }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Maki, \(miniText)")
            .accessibilityAddTraits(.isButton)
            .help("Open Maki")
        }
        .frame(maxWidth: .infinity, alignment: .top)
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
            Color.clear.frame(height: metrics.shellTop)
            ZStack(alignment: .bottom) {
                VStack(spacing: 0) {
                    chrome
                    viewport
                    composer
                }
                .frame(width: shellWidth, height: metrics.expandedHeight, alignment: .top)
                .background(shape.fill(MakiPalette.black))
                .clipShape(shape)
                .overlay(shape.stroke(Color(hex: 0x424248), lineWidth: 1))
                .shadow(color: .black.opacity(0.55), radius: 45, y: 26)
                .simultaneousGesture(TapGesture().onEnded { controller.activate() })
                .animation(reduceMotion ? nil : .easeOut(duration: 0.24), value: page.deep)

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
                        .transition(.opacity)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .top)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: model.toast)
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
            .buttonStyle(.plain)
            .accessibilityLabel("Maki home")

            Text("resident")
                .font(.system(size: 11, design: .monospaced))
                .tracking(0.5)
                .foregroundStyle(MakiPalette.muted)

            Spacer(minLength: 8)

            HStack(spacing: 6) {
                MakiDot(live: statusLive)
                Text(statusText)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xBCBCBC))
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
        ScrollView {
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
            .transition(.opacity)
        }
        .scrollIndicators(.hidden)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: page)
    }

    // MARK: - Composer

    private var composer: some View {
        VStack(spacing: 9) {
            if voice.isStarting {
                voiceLine("Starting microphone…")
            } else if voice.isFinalizing {
                voiceLine("Finishing that thought…")
            } else if voice.isRecording || !voice.transcript.isEmpty {
                voiceLine(voice.transcript.isEmpty ? "Listening…" : voice.transcript)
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
                }

                Button(action: sendFromComposer) {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(canSend ? Color(hex: 0x111111) : Color(hex: 0x666666))
                        .frame(width: 33, height: 33)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(canSend ? MakiPalette.accent : Color(hex: 0x2B2B2B))
                        )
                }
                .buttonStyle(.plain)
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
                        composerFocused ? Color(hex: 0xAAAAAA) : Color(hex: 0x3B3B3B),
                        lineWidth: 1
                    )
            )

            nav
        }
        .padding(.horizontal, 23)
        .padding(.top, 10)
        .padding(.bottom, 15)
        .background(MakiPalette.black)
        .overlay(alignment: .top) {
            Rectangle().fill(Color(hex: 0x292929)).frame(height: 1)
        }
    }

    private func voiceLine(_ text: String) -> some View {
        HStack(spacing: 6) {
            MakiDot(live: voice.isRecording, size: 4)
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
        HStack(spacing: 18) {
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
        return Button {
            if target == .chat { go(.chat) } else { go(target) }
        } label: {
            HStack(spacing: 6) {
                MakiIcon(name: icon, size: 16)
                Text(title)
                    .font(.system(size: 12, weight: active ? .semibold : .regular))
            }
            .foregroundStyle(active ? .white : Color(hex: 0xBDBDBD))
            .padding(.vertical, 5)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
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
        if !reduceMotion {
            withAnimation(.easeOut(duration: 0.14)) { page = target }
        } else {
            page = target
        }
        updateShellWidth()
        if target == .memories { model.loadMemories() }
    }

    private func back() {
        let previous = trail.popLast() ?? .home
        if !reduceMotion {
            withAnimation(.easeOut(duration: 0.14)) { page = previous }
        } else {
            page = previous
        }
        updateShellWidth()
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
