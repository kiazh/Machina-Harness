import SwiftUI

struct MakiHomeView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    @State private var dismissedApprovalID: String?

    private var mood: MakiMood { model.makiMood }
    private var hero: (label: String, heading: String, subtitle: String) {
        MakiHero.copy(for: model)
    }
    private var suspended: Bool { model.status?.profile.paused == true }
    private var approval: ResidentApproval? {
        model.approvals.first { $0.id != dismissedApprovalID }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            heroBlock
            content
                .id(mood)
                .transition(.opacity.combined(with: .move(edge: .bottom)))
        }
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: mood)
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: model.approvals.map(\.request_id))
    }

    private var heroBlock: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .center, spacing: 17) {
                MakiAvatar(mood: mood, size: 86, suspended: suspended)
                VStack(alignment: .leading, spacing: 0) {
                    Text(hero.label.uppercased())
                        .font(.system(size: 11, design: .monospaced))
                        .tracking(1.1)
                        .foregroundStyle(Color(hex: 0xB1B1B1))
                        .padding(.bottom, 4)
                    Text(hero.heading)
                        .font(.system(size: 29, weight: .semibold))
                        .tracking(-1.2)
                        .foregroundStyle(MakiPalette.text)
                        .lineLimit(2)
                    Text(hero.subtitle)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .padding(.top, 5)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .layoutPriority(1)

                VStack(alignment: .trailing, spacing: 2) {
                    if let days = model.daysOld {
                        MakiDotAge(days: days)
                    } else {
                        Text("—")
                            .font(.system(size: 22, weight: .medium, design: .monospaced))
                            .foregroundStyle(MakiPalette.dim)
                            .frame(width: 55, height: 32)
                    }
                    Text("days old")
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                }
                .frame(width: 61, alignment: .trailing)
            }
            .padding(.top, 7)
            .padding(.bottom, 5)

            MakiWaveform(
                mood: mood,
                height: 48,
                level: 0,
                suspended: suspended
            )
            .padding(.top, 6)
            .padding(.bottom, 7)
        }
    }

    @ViewBuilder
    private var content: some View {
        // Only the state Maki is actually in is shown. No dashboard while
        // resting, listening, working or waiting on a decision.
        if suspended {
            quietBlock(
                title: "Activity suspended",
                body: "Personal exploration and autonomous execution are off. You can still talk or inspect past activity.",
                button: "Resume Maki",
                action: { model.toggleHeartbeat() }
            )
        } else if mood == .listening {
            quietBlock(
                title: "Ready to hear you.",
                body: "The microphone is input only. Release it to send the transcript.",
                button: "Stop listening",
                action: actions.stopListening
            )
        } else if mood == .resting {
            quietBlock(
                title: "Nothing urgent right now.",
                body: model.status?.life?.reason.map(NotchModel.sentence)
                    ?? "Taking a little time to myself. You can still talk to me.",
                button: nil,
                action: {}
            )
            if let approval { approvalNotice(approval) }
        } else if mood == .waiting, let approval {
            approvalNotice(approval)
        } else if mood == .waiting, let question = model.status?.questions?.first {
            MakiQuestionCard(model: model, question: question)
                .padding(.top, 12)
        } else if mood == .working, let goal = model.currentGoal {
            focusedRow(goal)
        } else if mood == .sharing, let initiative = model.readyInitiative {
            initiativeRow(initiative)
        } else if mood == .working,
                  let worker = (model.status?.workers ?? []).first(where: {
                      ["running", "queued", "pending", "waiting_approval"].contains($0.status)
                  }) {
            workerRow(worker)
        } else {
            personalProjectRow
        }

        // Idle is the one state with room for context. Approval and discovery
        // always stay reachable, but they do not turn other states into a feed.
        if mood == .idle {
            MakiDivider()
            HStack {
                MakiSectionLabel(text: "For you")
                Button {
                    actions.go(.work)
                } label: {
                    Text("\(model.activeWorkCount) active · See all")
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xE0E0E0))
                }
                .buttonStyle(.plain)
            }
            if let goal = model.goals.first(where: {
                $0.status == "active" || $0.status == "paused"
            }) {
                MakiEntry(
                    title: goal.title,
                    description: goal.detail ?? goal.attemptLabel ?? "Commitment",
                    badge: goalStatus(goal),
                    badgeWarn: goal.status == "paused",
                    action: { actions.openGoal(goal.id) }
                )
            } else {
                MakiEmpty.line("Nothing on my plate right now.")
            }
        }

        if let deferred = model.deferredInitiatives.first(where: {
            !($0.summary ?? "").isEmpty
        }), mood == .idle || mood == .sharing {
            MakiDivider()
            HStack(alignment: .top, spacing: 9) {
                MakiAvatar(mood: .idle, size: 24, calm: true)
                Button {
                    actions.openCollection(deferred.id)
                } label: {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("By the way…")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        Text(deferred.summary ?? "")
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Button {
                    model.dismissInitiative(deferred)
                } label: {
                    MakiIcon(name: "xmark", size: 16)
                }
                .buttonStyle(MakiIconButtonStyle())
                .help("Dismiss discovery")
                .accessibilityLabel("Dismiss discovery")
            }
        }

        if mood != .waiting, let approval {
            HStack {
                Button {
                    actions.reviewApproval(approval.id)
                } label: {
                    Text(model.approvals.count > 1
                         ? "\(model.approvals.count) approvals await you ↗"
                         : "One approval awaits you ↗")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.amberSoft)
                }
                .buttonStyle(.plain)
                Spacer()
            }
            .padding(.top, 12)
        }
    }

    private func quietBlock(
        title: String, body: String, button: String?, action: @escaping () -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(title)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(MakiPalette.text)
            Text(body)
                .font(.system(size: 13))
                .foregroundStyle(Color(hex: 0xBDBDBD))
                .padding(.top, 6)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 420, alignment: .leading)
            if let button {
                Button(button, action: action)
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                    .padding(.top, 12)
            }
        }
        .padding(.top, 8)
        .padding(.bottom, 12)
    }

    private func approvalNotice(_ approval: ResidentApproval) -> some View {
        let state = MakiApprovalState(approval)
        return VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 10) {
                MakiIcon(name: "shield", size: 21)
                    .foregroundStyle(state.isPending ? MakiPalette.amber : MakiPalette.muted)
                VStack(alignment: .leading, spacing: 0) {
                    Text(MakiApprovalText.title(approval))
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(state.isPending
                         ? "An external action needs your approval."
                         : state.label)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .padding(.top, 3)
                    Text(MakiApprovalText.summary(approval))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(Color(hex: 0xCFCFCF))
                        .lineLimit(2)
                        .truncationMode(.middle)
                        .padding(.top, 6)
                    HStack(spacing: 8) {
                        Button("Review approval") { actions.reviewApproval(approval.id) }
                            .buttonStyle(MakiButtonStyle(kind: .primary))
                        if state.isPending {
                            Button("Later") {
                                dismissedApprovalID = approval.id
                                actions.notify("Request kept in Work.")
                            }
                            .buttonStyle(MakiButtonStyle())
                        }
                    }
                    .padding(.top, 9)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.top, 12)
        .transition(.opacity.combined(with: .move(edge: .top)))
    }

    private func focusedRow(_ goal: ResidentGoal) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(goal.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                Spacer(minLength: 8)
                MakiBadge(text: goalStatus(goal))
            }
            Text(goal.detail ?? goal.attemptLabel ?? "In progress.")
                .font(.system(size: 13))
                .foregroundStyle(Color(hex: 0xBDBDBD))
                .padding(.top, 7)
                .fixedSize(horizontal: false, vertical: true)
            MakiProgress(value: model.activeBatch.flatMap { batch in
                batch.goal == goal.title
                    ? (batch.total > 0 ? Double(batch.done) / Double(batch.total) : nil)
                    : nil
            })
            .padding(.vertical, 10)
            HStack(spacing: 8) {
                Button("View work") { actions.openGoal(goal.id) }
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                Button(goal.status == "paused" ? "Resume task" : "Pause task") {
                    model.setGoalStatus(goal, status: goal.status == "paused" ? "active" : "paused")
                }
                .buttonStyle(MakiButtonStyle())
                .disabled(model.changingGoal)
            }
        }
        .padding(.top, 12)
    }

    private func workerRow(_ worker: ResidentWorker) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(worker.task.split(separator: "\n").first.map(String.init) ?? "Working")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                    .lineLimit(2)
                Spacer(minLength: 8)
                MakiBadge(text: worker.status.replacingOccurrences(of: "_", with: " "))
            }
            Text(worker.response ?? "The worker is still running.")
                .font(.system(size: 13))
                .foregroundStyle(Color(hex: 0xBDBDBD))
                .padding(.top, 7)
                .lineLimit(3)
            HStack(spacing: 8) {
                Button("View work") { actions.go(.work) }
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                if let session = worker.sessionId {
                    WorkerTranscriptButton(sessionID: session)
                        .buttonStyle(MakiButtonStyle())
                }
            }
            .padding(.top, 10)
        }
        .padding(.top, 12)
    }

    private func initiativeRow(_ initiative: ResidentInitiative.Item) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 10) {
                MakiAvatar(mood: .sharing, size: 38, calm: true)
                VStack(alignment: .leading, spacing: 0) {
                    Text("Something worth sharing.")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(initiative.summary ?? "Maki has something to share.")
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .padding(.top, 4)
                        .fixedSize(horizontal: false, vertical: true)
                    if let evidence = evidenceLine(initiative) {
                        Text(evidence)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(MakiPalette.muted)
                            .lineLimit(2)
                            .padding(.top, 4)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            HStack(spacing: 8) {
                Button("Share") {
                    model.shareInitiative(initiative)
                    actions.go(.chat)
                }
                .buttonStyle(MakiButtonStyle(kind: .primary))
                Button("Not later") { model.notNowInitiative(initiative) }
                    .buttonStyle(MakiButtonStyle())
                Button("Dismiss") { model.dismissInitiative(initiative) }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
            }
            .padding(.top, 9)
            .disabled(model.resolvingInitiativeID != nil)
            if let error = model.initiativeError {
                Text(error)
                    .font(.system(size: 11))
                    .foregroundStyle(Color(hex: 0xD39A84))
                    .padding(.top, 6)
            }
        }
        .padding(.top, 12)
        .transition(.scale(scale: 0.96).combined(with: .move(edge: .top)).combined(with: .opacity))
    }

    @ViewBuilder
    private var personalProjectRow: some View {
        if let project = (model.status?.life?.projects ?? []).first(where: { $0.status == "active" })
            ?? model.status?.life?.projects.first {
            Button {
                actions.openProject(project.id)
            } label: {
                VStack(spacing: 0) {
                    MakiLandscapeArt(height: 96)
                    VStack(alignment: .leading, spacing: 5) {
                        Text("From my world".uppercased())
                            .font(.system(size: 11, design: .monospaced))
                            .tracking(1.1)
                            .foregroundStyle(Color(hex: 0xB1B1B1))
                        Text(project.title)
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                            .foregroundStyle(MakiPalette.text)
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                        Text(project.interest)
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                        Text("See what I made ↗")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(Color(hex: 0xE0E0E0))
                            .padding(.top, 2)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 2)
                    .padding(.top, 10)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .padding(.top, 12)

            // Open the real saved artifact when one exists; never invent one.
            if let workspace = model.status?.life?.workspace,
               let artifact = project.artifact,
               let revision = project.revision {
                Button("Open creation") {
                    actions.openArtifact(MakiArtifactRef(
                        workspace: workspace, artifact: artifact, revision: revision,
                        title: project.title, detail: "Saved personal artwork"
                    ))
                }
                .buttonStyle(MakiButtonStyle(kind: .primary))
                .padding(.top, 8)
            }
        } else {
            Text("No project yet. I’m still looking for something worth making.")
                .font(.system(size: 13))
                .foregroundStyle(MakiPalette.muted)
                .padding(.vertical, 16)
        }
    }

    private func goalStatus(_ goal: ResidentGoal) -> String {
        if goal.status == "paused" { return "Paused" }
        return goal.attemptLabel ?? goal.status.capitalized
    }

    private func evidenceLine(_ item: ResidentInitiative.Item) -> String? {
        guard let evidence = item.evidence, !evidence.isEmpty else { return nil }
        return evidence
            .sorted { $0.key < $1.key }
            .first
            .map { "\($0.key): \($0.value)" }
    }
}

// MARK: - Conversation

struct MakiChatView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiPageTitle(
                title: "Conversation",
                detail: "A conversation that continues over time."
            )
            VStack(alignment: .leading, spacing: 15) {
                if let question = model.status?.questions?.first {
                    MakiQuestionCard(model: model, question: question)
                        .padding(.bottom, 4)
                }
                if model.messages.isEmpty {
                    MakiEmpty.line("Nothing here yet. Say something and I’ll pick it up.")
                        .padding(.vertical, 24)
                }
                ForEach(model.messages) { line in
                    if line.fromUser {
                        HStack {
                            Spacer(minLength: 48)
                            Text(line.text)
                                .font(.system(size: 14))
                                .foregroundStyle(MakiPalette.text)
                                .padding(.horizontal, 13)
                                .padding(.vertical, 10)
                                .background(
                                    RoundedRectangle(cornerRadius: 13, style: .continuous)
                                        .fill(Color(hex: 0x1C1C1C))
                                )
                                .fixedSize(horizontal: false, vertical: true)
                                .textSelection(.enabled)
                        }
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                    } else {
                        HStack(alignment: .top, spacing: 9) {
                            MakiAvatar(mood: .idle, size: 24, calm: true)
                            Text(line.text)
                                .font(.system(size: 14))
                                .foregroundStyle(Color(hex: 0xE0E0E0))
                                .lineSpacing(3)
                                .fixedSize(horizontal: false, vertical: true)
                                .textSelection(.enabled)
                        }
                        .transition(.move(edge: .leading).combined(with: .opacity))
                    }
                }
                if model.busy || model.waitingToSend {
                    HStack(spacing: 9) {
                        MakiAvatar(mood: .working, size: 24)
                        Text(model.waitingToSend ? "Waiting for Maki…" : "Maki is working…")
                            .font(.system(size: 13))
                            .foregroundStyle(MakiPalette.muted)
                    }
                    .transition(.move(edge: .bottom).combined(with: .opacity))
                }
                GeometryReader { geometry in
                    Color.clear
                        .preference(
                            key: MakiChatBottomOffsetKey.self,
                            value: geometry.frame(in: .named("maki-viewport")).maxY
                        )
                }
                .frame(height: 1)
                .id("maki-chat-bottom")
                .accessibilityHidden(true)
            }
            .padding(.bottom, 18)
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: model.messages.count)
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: model.busy)
        }
    }
}
