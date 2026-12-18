import AppKit
import EventKit
import SwiftUI

private struct MakiHomeSuggestion: Identifiable {
    let label: String
    let prompt: String

    var id: String { label }
}

private struct MakiDiscovery: Identifiable {
    let id: String
    let title: String
    let note: String
    let time: String
    let status: String
    let projectID: String?

    var dot: Color {
        switch status.lowercased() {
        case "done", "completed", "finished", "success":
            return Color(hex: 0xD4D4D2)
        case "failed", "error", "cancelled":
            return Color(hex: 0x777777)
        default:
            return Color(hex: 0x9B9B9B)
        }
    }
}

struct MakiHomeView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    @State private var dismissedApprovalID: String?
    @AppStorage("maki.widget.nowPlaying") private var showNowPlaying = true
    @AppStorage("maki.widget.suggestions") private var showSuggestedTasks = true
    @AppStorage("maki.widget.calendar") private var showCalendar = false

    private var mood: MakiMood { model.makiMood }
    private var hero: (label: String, heading: String, subtitle: String) {
        MakiHero.copy(for: model)
    }
    private var suspended: Bool { model.status?.profile.paused == true }
    private var approval: ResidentApproval? {
        model.approvals.first { $0.id != dismissedApprovalID }
    }

    private var lifeProjects: [ResidentLife.Project] {
        model.status?.life?.projects ?? []
    }

    private var hasCurrentProject: Bool { !lifeProjects.isEmpty }

    private var recentActivity: [ResidentLife.Activity] {
        model.status?.life?.recent ?? []
    }

    private func noteText(_ activity: ResidentLife.Activity) -> String {
        let observation = activity.observation.trimmingCharacters(in: .whitespacesAndNewlines)
        if !observation.isEmpty { return observation }
        return (activity.reflection ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var hasMeaningfulDiscovery: Bool {
        recentActivity.contains { !noteText($0).isEmpty }
    }

    /// One meaningful note per project, newest first. Repeat attempts and
    /// status-only records never become separate cards.
    private var curatedDiscoveries: [MakiDiscovery] {
        struct Candidate {
            let activity: ResidentLife.Activity
            let date: Date
            let key: String
            let title: String
        }

        var best: [String: Candidate] = [:]
        for activity in recentActivity {
            guard !noteText(activity).isEmpty else { continue }
            let title = projectTitle(activity.project_id)
                ?? artifactTitle(activity)
                ?? "A note from my world"
            let key = "\(activity.project_id ?? "note")|\(title)"
            let date = MakiDate.parse(activity.finished_at ?? activity.started_at) ?? .distantPast
            if let existing = best[key], existing.date >= date { continue }
            best[key] = Candidate(activity: activity, date: date, key: key, title: title)
        }
        return best.values
            .sorted { $0.date > $1.date }
            .prefix(3)
            .map { candidate in
                MakiDiscovery(
                    id: "\(candidate.key)-\(candidate.date.timeIntervalSinceReferenceDate)",
                    title: candidate.title,
                    note: noteText(candidate.activity),
                    time: MakiDate.relative(candidate.date),
                    status: candidate.activity.status,
                    projectID: candidate.activity.project_id
                )
            }
    }

    private var hasUnfinishedAttempt: Bool {
        !recentActivity.isEmpty && curatedDiscoveries.isEmpty
    }

    private var hasActiveWork: Bool {
        if model.currentGoal != nil || !model.approvals.isEmpty { return true }
        return (model.status?.workers ?? []).contains(where: \.isActive)
    }

    /// Discoveries belong in the quiet Now states only. A live project,
    /// approval, worker or focused state already owns the surface.
    private var showsDiscoverySurface: Bool {
        guard !suspended, approval == nil else { return false }
        switch mood {
        case .resting, .offline:
            return true
        case .idle:
            return !hasCurrentProject
        case .working, .waiting, .sharing, .listening:
            return false
        }
    }

    private var showsSuggestions: Bool {
        showsDiscoverySurface
            && !hasCurrentProject
            && !hasActiveWork
            && !hasMeaningfulDiscovery
    }

    private var suggestions: [MakiHomeSuggestion] {
        [
            MakiHomeSuggestion(
                label: "Find jobs that fit my skills",
                prompt: "Find jobs that fit my skills. Use what you know about my experience and preferences, and ask before contacting anyone or sending an application."
            ),
            MakiHomeSuggestion(
                label: "Organize my inbox",
                prompt: "Help me organize my inbox. Show me what needs a reply and draft responses for my review; don’t send anything without asking."
            ),
            MakiHomeSuggestion(
                label: "Plan a trip and book a hotel",
                prompt: "Help me plan a trip and find a hotel. Ask about my dates and budget, and get my approval before booking or paying for anything."
            ),
            MakiHomeSuggestion(
                label: "Review my open projects",
                prompt: "Review my open projects and tell me what deserves attention next."
            ),
            MakiHomeSuggestion(
                label: "Catch me up on what you’ve been doing",
                prompt: "Catch me up on what you’ve been doing and why it mattered."
            ),
        ]
    }

    var body: some View {
        let attentionFirst = suspended || mood == .listening || mood == .working
            || mood == .waiting || model.status?.questions?.isEmpty == false || approval != nil
        VStack(alignment: .leading, spacing: 0) {
            heroBlock
            if attentionFirst { content }
            if showNowPlaying {
                MakiNowPlayingWidget(model: model)
            }
            if !attentionFirst { content }
            if showCalendar {
                MakiCalendarWidget()
            }
            if showSuggestedTasks {
                MakiSuggestedTasksWidget(model: model, actions: actions)
            }
        }
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: mood)
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: model.approvals.map(\.request_id))
    }

    private var heroBlock: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .center, spacing: 17) {
                MakiMascotButton(
                    mood: mood,
                    size: 92,
                    suspended: suspended,
                    processing: model.busy || model.commitmentRunning
                )
                VStack(alignment: .leading, spacing: 0) {
                    Text(hero.heading)
                        .font(MakiType.display)
                        .tracking(-0.8)
                        .foregroundStyle(MakiPalette.text)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(hero.subtitle)
                        .font(MakiType.bodySecondary)
                        .foregroundStyle(MakiPalette.muted)
                        .lineSpacing(2)
                        .padding(.top, 6)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: 430, alignment: .leading)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .layoutPriority(1)

                VStack(alignment: .trailing, spacing: 2) {
                    if let days = model.daysOld {
                        MakiDotAge(days: days)
                    } else {
                        Text("—")
                            .font(.system(size: 22, weight: .medium))
                            .foregroundStyle(MakiPalette.dim)
                            .frame(width: 55, height: 32)
                    }
                    Text("days old")
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                }
                .frame(width: 61, alignment: .trailing)
            }
            .padding(.top, 8)
            .padding(.bottom, 10)

            MakiAsciiWave(
                mood: mood,
                height: 38,
                level: 0,
                suspended: suspended
            )
            .padding(.top, 4)
            .padding(.bottom, 8)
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
                  let worker = (model.status?.workers ?? []).first(where: \.isActive) {
            workerRow(worker)
        } else {
            personalProjectRow
        }

        if showsDiscoverySurface {
            discoveriesBlock
        }
        if showsSuggestions && !showSuggestedTasks {
            suggestionsBlock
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
                    Text("See all work")
                        .font(MakiType.label)
                        .foregroundStyle(MakiPalette.muted)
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

    private var discoveriesBlock: some View {
        let entries = curatedDiscoveries
        return VStack(alignment: .leading, spacing: 9) {
            MakiDivider()
            MakiSectionLabel(text: "Newest discoveries")
            if entries.isEmpty {
                discoveryEmptyState
            } else {
                ForEach(entries) { discovery in
                    discoveryRow(discovery)
                }
            }
        }
        .padding(.top, 7)
    }

    private var discoveryEmptyState: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 7) {
                Circle()
                    .fill(Color(hex: 0x6F6F6F))
                    .frame(width: 5, height: 5)
                Text(hasUnfinishedAttempt
                     ? "A recent attempt didn’t finish."
                     : "Nothing new to show.")
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xC4C4C4))
            }
            Text(hasUnfinishedAttempt
                 ? "I’ll keep the note when there’s something worth keeping."
                 : "I’ll add a note when something is worth keeping.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 11)
        .padding(.vertical, 11)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color(hex: 0x111111))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(Color(hex: 0x2B2B2B), lineWidth: 1)
        )
    }

    private func discoveryRow(_ discovery: MakiDiscovery) -> some View {
        MakiHover { hovering in
            Button {
                openDiscovery(discovery)
            } label: {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Circle()
                            .fill(discovery.dot)
                            .frame(width: 5, height: 5)
                        Text(discovery.title)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                            .lineLimit(1)
                        Spacer(minLength: 6)
                        Text(discovery.time)
                            .font(.system(size: 11))
                            .foregroundStyle(MakiPalette.muted)
                    }
                    Text(discovery.note)
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xC8C8C8))
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 11)
                .padding(.vertical, 10)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(hovering ? Color(hex: 0x191919) : Color(hex: 0x121212))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(hovering ? Color(hex: 0x434343) : Color(hex: 0x2D2D2D), lineWidth: 1)
                )
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.99))
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: hovering)
            .accessibilityLabel("\(discovery.title), \(discovery.time). Maki’s world")
            .makiReveal(delay: 0.02)
        }
    }

    private func openDiscovery(_ discovery: MakiDiscovery) {
        if let id = discovery.projectID,
           let project = lifeProjects.first(where: { $0.id == id }) {
            actions.openProject(project.id)
        } else {
            actions.go(.world)
        }
    }

    private func artifactTitle(_ activity: ResidentLife.Activity) -> String? {
        guard let artifact = activity.artifact, !artifact.isEmpty else { return nil }
        return artifact.split(separator: "/").last.map(String.init)
    }

    private func projectTitle(_ id: String?) -> String? {
        guard let id else { return nil }
        return lifeProjects.first { $0.id == id }?.title
    }

    private var suggestionsBlock: some View {
        VStack(alignment: .leading, spacing: 8) {
            MakiSectionLabel(text: "What should I do?")
            Text("I’ll ask before anything external.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
            ForEach(suggestions) { suggestion in
                Button {
                    model.draft = suggestion.prompt
                    model.showTalkTick += 1
                } label: {
                    HStack(spacing: 8) {
                        Text(suggestion.label)
                            .font(.system(size: 12))
                            .foregroundStyle(Color(hex: 0xE0E0E0))
                            .multilineTextAlignment(.leading)
                        Spacer(minLength: 4)
                        Text("↗")
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                    }
                    .padding(.horizontal, 11)
                    .frame(height: 32, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .stroke(Color(hex: 0x333333), lineWidth: 1)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(MakiPressButtonStyle(scale: 0.97))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 12)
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
    var measureBottom = true

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 12) {
                MakiPageTitle(title: "Talk")
                Spacer(minLength: 8)
                if !model.messages.isEmpty {
                    Button {
                        model.requestClearChat()
                    } label: {
                        Text(model.clearingChat ? "Clearing…" : "Clear chat")
                            .font(MakiType.label)
                            .frame(minWidth: 68, minHeight: 30, alignment: .trailing)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .disabled(!model.canClearChat)
                    .padding(.top, 2)
                    .help("Clear the Talk transcript only")
                    .accessibilityLabel("Clear chat transcript")
                }
            }
            VStack(alignment: .leading, spacing: 15) {
                if let question = model.status?.questions?.first {
                    MakiQuestionCard(model: model, question: question)
                        .padding(.bottom, 4)
                }
                if model.messages.isEmpty {
                    MakiEmpty.line("Send a message to start a conversation.")
                        .padding(.top, 8)
                }
                ForEach(model.messages.filter { !$0.isSystemNotice }) { line in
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
                            chatText(line.text)
                                .font(.system(size: 14))
                                .foregroundStyle(Color(hex: 0xE0E0E0))
                                .lineSpacing(3)
                                .fixedSize(horizontal: false, vertical: true)
                                .textSelection(.enabled)
                        }
                        .transition(.move(edge: .leading).combined(with: .opacity))
                    }
                }
                if model.busy {
                    HStack(alignment: .top, spacing: 9) {
                        MakiAvatar(mood: model.makiMood, size: 24, calm: true)
                        HStack(spacing: 7) {
                            ProgressView()
                                .controlSize(.small)
                                .tint(MakiPalette.muted)
                            Text(model.waitingToSend ? "Sending…" : "Working on it…")
                                .font(.system(size: 14))
                                .foregroundStyle(MakiPalette.muted)
                        }
                        .padding(.top, 2)
                    }
                    .transition(.opacity)
                    .accessibilityLabel("Maki is working")
                }
                Color.clear
                    .frame(height: 1)
                    .id("maki-chat-bottom")
                    .accessibilityHidden(true)
                // Keep the newest line above the composer instead of tucked
                // against the bottom edge.
                Color.clear
                    .frame(height: 30)
                    .accessibilityHidden(true)
                if measureBottom {
                    GeometryReader { geometry in
                        Color.clear
                            .preference(
                                key: MakiChatBottomOffsetKey.self,
                                value: geometry.frame(in: .named("maki-viewport")).maxY
                            )
                    }
                    .frame(height: 1)
                    .accessibilityHidden(true)
                }
            }
            .padding(.bottom, 18)
            .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: model.messages.count)
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: model.busy)
        }
    }
}

// MARK: - Now page widgets

struct MakiNowPlayingWidget: View {
    @ObservedObject var model: NotchModel
    @State private var state: NowPlayingState?
    @State private var lastError: String?
    @State private var commandError: String?
    @State private var busy = false

    init(model: NotchModel) {
        self.model = model
        _state = State(initialValue: model.recentNowPlaying)
    }

    var body: some View {
        VStack(spacing: 0) {
            Group {
                if let state, state.available, state.hasTrack {
                    card(state)
                } else if let lastError, !lastError.isEmpty {
                    errorCard(lastError)
                }
            }
            // Always-present zero-height sibling: the task must start even when
            // the conditional body is EmptyView.
            Color.clear.frame(height: 0)
        }
        .task { await poll() }
    }

    private func errorCard(_ message: String) -> some View {
        MakiCard {
            HStack(alignment: .top, spacing: 9) {
                MakiIcon(name: "speaker.slash", size: 16)
                    .foregroundStyle(MakiPalette.muted)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Now Playing needs access")
                        .font(MakiType.label)
                        .foregroundStyle(MakiPalette.text)
                    Text(message)
                        .font(MakiType.caption)
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 6)
                Button("Settings") {
                    NSWorkspace.shared.open(URL(
                        string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"
                    )!)
                }
                .buttonStyle(MakiButtonStyle())
            }
        }
        .padding(.top, 12)
    }

    private func card(_ state: NowPlayingState) -> some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 9) {
                HStack(spacing: 10) {
                    MakiNowPlayingArtwork(state: state)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.title ?? "Now playing")
                            .font(MakiType.label)
                            .foregroundStyle(MakiPalette.text)
                            .lineLimit(1)
                        Text(state.artist ?? state.source ?? "System audio")
                            .font(MakiType.caption)
                            .foregroundStyle(MakiPalette.muted)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    Text(state.source ?? "")
                        .font(MakiType.caption)
                        .foregroundStyle(MakiPalette.tertiary)
                        .lineLimit(1)
                }
                if let elapsed = state.elapsed, let duration = state.duration, duration > 0 {
                    VStack(alignment: .leading, spacing: 4) {
                        MakiProgress(value: min(1, max(0, elapsed / duration)), height: 3)
                        HStack {
                            Text(time(elapsed)).monospacedDigit()
                            Spacer()
                            Text(time(duration)).monospacedDigit()
                        }
                        .font(MakiType.caption)
                        .foregroundStyle(MakiPalette.tertiary)
                    }
                }
                HStack(spacing: 8) {
                    transport("backward.fill", "Previous") { send("previous") }
                    transport(state.isPlaying ? "pause.fill" : "play.fill", state.isPlaying ? "Pause" : "Play") { send("toggle") }
                    transport("forward.fill", "Next") { send("next") }
                    Spacer(minLength: 8)
                    if let commandError {
                        Text(commandError)
                            .font(MakiType.caption)
                            .foregroundStyle(MakiPalette.muted)
                            .lineLimit(1)
                    }
                }
                .disabled(busy)
                .opacity(busy ? 0.55 : 1)
            }
        }
        .padding(.top, 12)
    }

    private func transport(_ icon: String, _ label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            MakiIcon(name: icon, size: 12)
                .foregroundStyle(MakiPalette.text)
                .frame(width: 30, height: 30)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(MakiPalette.field)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .stroke(MakiPalette.line, lineWidth: 1)
                )
        }
        .buttonStyle(MakiPressButtonStyle(scale: 0.92))
        .accessibilityLabel(label)
    }

    private func send(_ action: String) {
        guard !busy else { return }
        busy = true
        commandError = nil
        Task { @MainActor in
            defer { busy = false }
            if let failure = await model.sendNowPlaying(action) {
                commandError = failure
                return
            }
            if let next = await model.fetchNowPlayingReport().state {
                state = next.available && next.hasTrack ? next : nil
                if state != nil { lastError = nil }
            }
        }
    }

    private func poll() async {
        while !Task.isCancelled, model.expanded {
            let report = await model.fetchNowPlayingReport()
            guard !Task.isCancelled else { return }
            if let next = report.state {
                if next.available && next.hasTrack {
                    state = next
                    lastError = nil
                } else if let message = next.error, !message.isEmpty {
                    state = nil
                    lastError = message
                } else {
                    state = nil
                    lastError = nil
                }
            } else {
                state = nil
                lastError = report.error
            }
            try? await Task.sleep(for: .milliseconds(1_700))
        }
    }

    private func time(_ seconds: Double) -> String {
        let value = max(0, Int(seconds.rounded()))
        return String(format: "%d:%02d", value / 60, value % 60)
    }
}

struct MakiNowPlayingArtwork: View {
    let state: NowPlayingState
    @State private var image: NSImage?

    private var identity: String {
        "\(state.artworkUrl ?? "")|\(state.artwork ?? "")|\(state.title ?? "")"
    }

    var body: some View {
        ZStack {
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
            } else {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(MakiPalette.field)
                MakiIcon(name: "music.note", size: 18)
                    .foregroundStyle(MakiPalette.muted)
            }
        }
        .frame(width: 44, height: 44)
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(MakiPalette.line, lineWidth: 1)
        )
        .task(id: identity) { await load() }
    }

    private func load() async {
        image = nil
        if let artwork = state.artwork, let data = decodeDataURL(artwork), let decoded = NSImage(data: data) {
            image = decoded
            return
        }
        guard let raw = state.artworkUrl,
              let url = URL(string: raw), url.scheme == "https" else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 4
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              data.count <= 1_500_000,
              let decoded = NSImage(data: data) else { return }
        image = decoded
    }

    private func decodeDataURL(_ raw: String) -> Data? {
        guard raw.hasPrefix("data:"),
              let comma = raw.firstIndex(of: ","),
              raw[..<comma].contains(";base64") else { return nil }
        let encoded = String(raw[raw.index(after: comma)...])
        guard encoded.count <= 400_000 else { return nil }
        return Data(base64Encoded: encoded)
    }
}

struct MakiSuggestedTasksWidget: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private struct Suggestion: Identifiable {
        let id: String
        let label: String
        let prompt: String
    }

    private var suggestions: [Suggestion] {
        var items: [Suggestion] = []
        if let goal = model.currentGoal {
            items.append(Suggestion(
                id: "goal-\(goal.id)",
                label: "Continue \(goal.title)",
                prompt: "Continue working on \(goal.title). Tell me what changed and what needs me."
            ))
        }
        if let project = model.status?.life?.projects.first(where: { $0.status == "active" })
            ?? model.status?.life?.projects.first {
            items.append(Suggestion(
                id: "project-\(project.id)",
                label: "Review \(project.title)",
                prompt: "Review my project \(project.title) and tell me what deserves attention next."
            ))
        }
        if let initiative = model.readyInitiative {
            items.append(Suggestion(
                id: "initiative-\(initiative.id)",
                label: "Hear the latest",
                prompt: "Tell me about \(initiative.summary ?? "what you found") and why it matters."
            ))
        }
        if let worker = (model.status?.workers ?? []).first(where: \.isActive) {
            items.append(Suggestion(
                id: "worker-\(worker.id)",
                label: "Check the running work",
                prompt: "Check on the running work and tell me what is happening."
            ))
        }
        if items.isEmpty {
            items = [
                Suggestion(
                    id: "fallback-review",
                    label: "Review my open projects",
                    prompt: "Review my open projects and tell me what deserves attention next."
                ),
                Suggestion(
                    id: "fallback-catchup",
                    label: "Catch me up",
                    prompt: "Catch me up on what you’ve been doing and why it mattered."
                ),
            ]
        }
        return Array(items.prefix(3))
    }

    var body: some View {
        Group {
            if !suggestions.isEmpty {
                MakiCard {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("For you")
                            .font(MakiType.label)
                            .foregroundStyle(MakiPalette.muted)
                        ForEach(suggestions) { suggestion in
                            Button {
                                model.draft = suggestion.prompt
                                model.showTalkTick += 1
                            } label: {
                                HStack(spacing: 8) {
                                    Text(suggestion.label)
                                        .font(MakiType.bodySecondary)
                                        .foregroundStyle(MakiPalette.text)
                                        .lineLimit(1)
                                    Spacer(minLength: 6)
                                    MakiIcon(name: "arrow.up.right", size: 11)
                                        .foregroundStyle(MakiPalette.tertiary)
                                }
                                .frame(minHeight: 30)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(MakiPressButtonStyle(scale: 0.99))
                        }
                    }
                }
                .padding(.top, 12)
            }
        }
    }
}

struct MakiCalendarWidget: View {
    @State private var events: [EKEvent] = []
    @State private var status = EKEventStore.authorizationStatus(for: .event)
    @State private var loading = false
    // `EKEventStore` is expensive to build. A `@StateObject` keeps exactly one
    // store for the lifetime of the widget; a plain `let` rebuilt it on every
    // SwiftUI update (the home page updates on each status poll).
    @StateObject private var calendarStore = MakiCalendarStore()

    var body: some View {
        VStack(spacing: 0) {
            Group {
                if status == .notDetermined {
                    connectCard
                } else if status == .denied || status == .restricted {
                    deniedCard
                } else if status == .fullAccess {
                    if loading && events.isEmpty {
                        statusCard("Checking Calendar…")
                    } else if events.isEmpty {
                        statusCard("No events this week", showGoogle: true)
                    } else {
                        eventsCard
                    }
                } else {
                    connectCard
                }
            }
            // Always-present zero-height sibling so the refresh/permission task
            // starts even when the conditional body is a single empty card.
            Color.clear.frame(height: 0)
        }
        .task { await refreshLoop() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await load() }
        }
    }

    private var connectCard: some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 8) {
                Text("Connect Calendar")
                    .font(MakiType.label)
                    .foregroundStyle(MakiPalette.text)
                Text("See the next events from your macOS calendars.")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                Button(loading ? "Connecting…" : "Connect Calendar") { connect() }
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                    .disabled(loading)
                Text("Add Google → enable Calendars. Your Google events appear here with your Mac calendars.")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Connect Google Calendar") { MakiLinks.openInternetAccounts() }
                    .buttonStyle(MakiButtonStyle())
            }
        }
        .padding(.top, 12)
    }

    private var deniedCard: some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 8) {
                Text("Calendar access is off")
                    .font(MakiType.label)
                    .foregroundStyle(MakiPalette.text)
                Text("Allow Calendar access in System Settings to see your next events.")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Open Settings") { openSettings() }
                    .buttonStyle(MakiButtonStyle())
                Text("Add Google → enable Calendars. Your Google events appear here with your Mac calendars.")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Connect Google Calendar") { MakiLinks.openInternetAccounts() }
                    .buttonStyle(MakiButtonStyle())
            }
        }
        .padding(.top, 12)
    }

    private func statusCard(_ text: String, showGoogle: Bool = false) -> some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 7) {
                    MakiDot(live: false, size: 4, breathing: false)
                    Text(text)
                        .font(MakiType.label)
                        .foregroundStyle(MakiPalette.muted)
                    Spacer(minLength: 0)
                }
                if showGoogle {
                    Button("Connect Google Calendar") { MakiLinks.openInternetAccounts() }
                        .buttonStyle(MakiButtonStyle())
                }
            }
        }
        .padding(.top, 12)
    }

    private var eventsCard: some View {
        MakiCard {
            VStack(alignment: .leading, spacing: 8) {
                Text("Next")
                    .font(MakiType.label)
                    .foregroundStyle(MakiPalette.muted)
                ForEach(events.prefix(2), id: \.eventIdentifier) { event in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(timeLabel(event))
                            .font(MakiType.caption)
                            .monospacedDigit()
                            .foregroundStyle(MakiPalette.tertiary)
                            .frame(width: 58, alignment: .leading)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(event.title ?? "Untitled event")
                                .font(MakiType.bodySecondary)
                                .foregroundStyle(MakiPalette.text)
                                .lineLimit(1)
                            if let source = calendarLabel(event) {
                                Text(source)
                                    .font(MakiType.caption)
                                    .foregroundStyle(MakiPalette.tertiary)
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 0)
                    }
                }
            }
        }
        .padding(.top, 12)
    }

    private func connect() {
        guard !loading else { return }
        loading = true
        Task { @MainActor in
            _ = try? await calendarStore.store.requestFullAccessToEvents()
            status = EKEventStore.authorizationStatus(for: .event)
            loading = false
            await load()
        }
    }

    private func refreshLoop() async {
        while !Task.isCancelled {
            await load()
            try? await Task.sleep(for: .seconds(60))
        }
    }

    private func load() async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        status = EKEventStore.authorizationStatus(for: .event)
        guard status == .fullAccess else {
            events = []
            return
        }
        let start = Date()
        let end = start.addingTimeInterval(7 * 24 * 60 * 60)
        let predicate = calendarStore.store.predicateForEvents(withStart: start, end: end, calendars: nil)
        events = calendarStore.store.events(matching: predicate)
            .sorted { $0.startDate < $1.startDate }
            .prefix(2)
            .map { $0 }
    }

    private func calendarLabel(_ event: EKEvent) -> String? {
        let title = event.calendar?.title.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !title.isEmpty, !title.contains("@") else { return nil }
        return title
    }

    private func timeLabel(_ event: EKEvent) -> String {
        if event.isAllDay { return "All day" }
        return event.startDate.formatted(date: .omitted, time: .shortened)
    }

    private func openSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars") {
            NSWorkspace.shared.open(url)
        }
    }
}

/// Owns the one `EKEventStore` used by the Calendar widget.
@MainActor
private final class MakiCalendarStore: ObservableObject {
    let store = EKEventStore()
}


/// Render Maki's Markdown in the chat without treating operator text as markup.
private func chatText(_ text: String) -> Text {
    if let attributed = try? AttributedString(
        markdown: text,
        options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)
    ) {
        return Text(attributed)
    }
    return Text(verbatim: text)
}
