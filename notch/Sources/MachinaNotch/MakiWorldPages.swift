import AppKit
import SwiftUI

// MARK: - His world

struct MakiWorldView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var projects: [ResidentLife.Project] { model.status?.life?.projects ?? [] }
    private var interests: [ResidentSelf.Interest] { model.residentSelf?.interests ?? [] }
    private var recent: [ResidentLife.Activity] { model.status?.life?.recent ?? [] }
    private var initiativeCount: Int { model.initiative?.pending?.count ?? 0 }
    private var artifacts: [ResidentLife.Project] {
        projects.filter { !($0.artifact ?? "").isEmpty && !($0.revision ?? "").isEmpty }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiPageTitle(
                title: "His world",
                detail: "A growing collection of things Maki has made, learned and kept."
            )

            if let project = projects.first(where: { $0.status == "active" }) ?? projects.first {
                Button {
                    actions.openProject(project.id)
                } label: {
                    VStack(spacing: 0) {
                        MakiLandscapeArt(
                            height: 123, animated: true,
                            seed: MakiLandscapeArt.seed(for: project.id + project.title)
                        )
                            .background(MakiPalette.black)
                        VStack(alignment: .leading, spacing: 5) {
                            HStack {
                                Spacer()
                                Text(MakiDate.relative(project.updated_at).map { "Updated \($0)" } ?? "")
                                    .font(.system(size: 12))
                                    .foregroundStyle(MakiPalette.muted)
                            }
                            Text(project.title)
                                .font(.system(size: 18, weight: .semibold))
                                .tracking(-0.3)
                                .foregroundStyle(MakiPalette.text)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                            Text("Explore project ↗")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(Color(hex: 0xE0E0E0))
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 15)
                        .padding(.vertical, 13)
                    }
                    .background(MakiPalette.raised)
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .stroke(Color(hex: 0x333333), lineWidth: 1)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            } else {
                MakiEmpty.line("No project yet. I’m still looking for something worth making.")
            }

            MakiDivider()
            selfCard

            MakiDivider()
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 9), GridItem(.flexible(), spacing: 9)], spacing: 9) {
                MakiTile(
                    title: "Projects",
                    detail: "\(projects.count) personal experiment\(projects.count == 1 ? "" : "s")",
                    icon: "folder",
                    index: 0
                ) { actions.go(.projects) }
                MakiTile(
                    title: "Interests",
                    detail: interests.isEmpty ? "Nothing recorded yet" : "What draws my attention",
                    icon: "circle.dotted",
                    index: 1
                ) { actions.go(.interests) }
                MakiTile(
                    title: "Journal",
                    detail: "\(recent.count) recorded experience\(recent.count == 1 ? "" : "s")",
                    icon: "book.closed",
                    index: 2
                ) { actions.go(.journal) }
                MakiTile(
                    title: "Collections",
                    detail: initiativeCount == 0 ? "Nothing kept yet" : "\(initiativeCount) saved discovery\(initiativeCount == 1 ? "" : "ies")",
                    icon: "archivebox",
                    index: 3
                ) { actions.go(.collections) }
                MakiTile(
                    title: "Memories",
                    detail: "\(model.status?.coreMemoryCount ?? 0) core memories",
                    icon: "clock.arrow.circlepath",
                    index: 4
                ) {
                    model.loadMemories()
                    actions.go(.memories)
                }
                MakiTile(
                    title: "Workspace",
                    detail: artifacts.isEmpty ? "No saved creations" : "\(artifacts.count) saved creation\(artifacts.count == 1 ? "" : "s")",
                    icon: "doc.text",
                    index: 5
                ) { actions.go(.workspace) }
            }

            MakiDivider()
            HStack {
                MakiSectionLabel(text: "Recent experience")
                Button("Read journal") { actions.go(.journal) }
                    .buttonStyle(.plain)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xE0E0E0))
            }
            if let activity = recent.first {
                MakiEntry(
                    title: projectTitle(activity.project_id) ?? activity.status.capitalized,
                    description: activity.observation.isEmpty
                        ? "No written note."
                        : activity.observation,
                    action: { actions.openJournal(0) }
                )
            } else {
                MakiEmpty.line("Nothing recorded yet.")
            }
        }
    }

    private func projectTitle(_ id: String?) -> String? {
        guard let id else { return nil }
        return projects.first { $0.id == id }?.title
    }

    @ViewBuilder
    private var selfCard: some View {
        if let selfModel = model.residentSelf {
            let topTraits = topTraits(selfModel)
            MakiCard {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Maki’s self".uppercased())
                                .font(.system(size: 11, design: .monospaced))
                                .tracking(1.1)
                                .foregroundStyle(MakiPalette.muted)
                            if let role = selfModel.identity?.role, !role.isEmpty {
                                Text(role)
                                    .font(.system(size: 12))
                                    .foregroundStyle(Color(hex: 0xD7D7D7))
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 6)
                        Button("Correct") { actions.go(.selfDetail) }
                            .buttonStyle(MakiButtonStyle())
                    }
                    if !topTraits.isEmpty {
                        HStack(spacing: 6) {
                            ForEach(Array(topTraits.enumerated()), id: \.offset) { _, trait in
                                Text(trait.0.capitalized)
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(MakiPalette.muted)
                                    .padding(.horizontal, 6)
                                    .frame(height: 19)
                                    .background(Capsule().fill(MakiPalette.muted.opacity(0.08)))
                                    .overlay(Capsule().stroke(MakiPalette.line.opacity(0.4), lineWidth: 0.6))
                            }
                            if model.reflectionDue {
                                Text("reflection due")
                                    .font(.system(size: 9, design: .monospaced))
                                    .foregroundStyle(MakiPalette.muted)
                            }
                            Spacer(minLength: 0)
                        }
                    }
                    if let opinion = selfModel.opinions?.first {
                        selfLine("opinion", "\(opinion.topic ?? ""): \(opinion.stance ?? "")")
                    }
                    if let question = selfModel.questions?.first(where: { $0.status == "open" }) {
                        selfLine("open question", question.text ?? "")
                    }
                    if let pattern = selfModel.patterns?.first {
                        selfLine("pattern", pattern.note ?? "")
                    }
                    if selfModel.opinions?.isEmpty != false,
                       selfModel.questions?.isEmpty != false,
                       selfModel.patterns?.isEmpty != false {
                        Text("No opinions, questions or patterns recorded yet.")
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                    }
                }
            }
        } else {
            MakiCard {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Maki’s self")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MakiPalette.text)
                    Text("The resident has not returned a self-model yet.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                }
            }
        }
    }

    private func selfLine(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label.uppercased())
                .font(.system(size: 9, design: .monospaced))
                .tracking(0.8)
                .foregroundStyle(MakiPalette.muted)
            Text(value)
                .font(.system(size: 12))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .lineLimit(2)
        }
    }

    private func topTraits(_ model: ResidentSelf) -> [(String, Double)] {
        (model.traits ?? [:]).sorted { $0.value > $1.value }.prefix(3).map { ($0.key, $0.value) }
    }
}

// MARK: - Projects

struct MakiProjectsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var projects: [ResidentLife.Project] { model.status?.life?.projects ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Projects",
                detail: "Independent work, continued over time."
            )
            if projects.isEmpty {
                MakiEmpty.line("No projects yet. The good ones take a minute.")
            } else {
                ForEach(Array(projects.enumerated()), id: \.element.id) { index, project in
                    MakiEntry(
                        title: project.title,
                        description: project.interest,
                        badge: project.status.capitalized,
                        badgeWarn: project.status == "abandoned",
                        index: index,
                        action: { actions.openProject(project.id) }
                    )
                }
            }
        }
    }
}

// MARK: - Project detail

struct MakiProjectView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let projectID: String?

    private var project: ResidentLife.Project? {
        guard let projectID else { return nil }
        return (model.status?.life?.projects ?? []).first { $0.id == projectID }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let project {
                MakiPageTitle(title: project.title, detail: project.interest)
                MakiLandscapeArt(
                    height: 190, animated: true,
                    seed: MakiLandscapeArt.seed(for: project.id + project.title)
                )
                    .background(MakiPalette.black)
                    .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .stroke(MakiPalette.line, lineWidth: 1)
                    )
                HStack {
                    MakiBadge(
                        text: project.status == "active" ? "Ongoing" : project.status.capitalized,
                        warn: project.status == "abandoned"
                    )
                    Spacer()
                    if let updated = MakiDate.relative(project.updated_at) {
                        Text("Updated \(updated)")
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                    }
                }
                .padding(.vertical, 12)

                if let observation = project.observation, !observation.isEmpty {
                    Text(observation)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .lineSpacing(3)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    MakiEmpty.line("No written observation yet.")
                }

                HStack(spacing: 8) {
                    if let workspace = model.status?.life?.workspace,
                       let artifact = project.artifact,
                       let revision = project.revision {
                        Button("Open creation") {
                            actions.openArtifact(MakiArtifactRef(
                                workspace: workspace, artifact: artifact,
                                revision: revision, title: project.title,
                                detail: "Procedural artwork · Generated locally"
                            ))
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                    }
                    if project.status == "active" {
                        Button("Pause project") {
                            model.updatePersonalProject(project, status: "abandoned")
                        }
                        .buttonStyle(MakiButtonStyle())
                    } else {
                        Button("Reopen project") {
                            model.updatePersonalProject(project, status: "active")
                        }
                        .buttonStyle(MakiButtonStyle())
                    }
                    Button("Delete project") {
                        model.askConfirmation(
                            title: "Delete \(project.title)?",
                            message: "This removes the personal project from Maki. It cannot be undone.",
                            confirmLabel: "Delete project"
                        ) {
                            model.deletePersonalProject(project)
                            actions.back()
                        }
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    Spacer()
                }
                .padding(.vertical, 14)
                .disabled(!model.canUpdatePersonalProject)
                if let error = model.personalProjectError(project.id) {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                }

                if let reflection = project.reflection, !reflection.isEmpty {
                    MakiDivider()
                    Text("Notes")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(reflection)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .padding(.top, 7)
                        .lineSpacing(3)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if let question = project.next_question, !question.isEmpty {
                    MakiDivider()
                    Text("Next question")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(question)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xD7D7D7))
                        .italic()
                        .padding(.top, 7)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                MakiPageTitle(title: "Project", detail: "No project is selected.")
                MakiEmpty.line("That project is no longer in Maki’s world.")
            }
        }
    }
}

// MARK: - Interests

struct MakiInterestsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var interests: [ResidentSelf.Interest] {
        (model.residentSelf?.interests ?? []).sorted {
            ($0.strength ?? 0) > ($1.strength ?? 0)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Interests",
                detail: "Patterns emerging from recorded exploration."
            )
            if interests.isEmpty {
                MakiEmpty.line("No interests recorded yet.")
            } else {
                ForEach(Array(interests.enumerated()), id: \.element.topic) { index, interest in
                    MakiEntry(
                        title: interest.topic ?? "Untitled interest",
                        description: "\(interest.evidenceCount ?? 0) recorded experience\(interest.evidenceCount == 1 ? "" : "s")",
                        badge: String(format: "%.2f", interest.strength ?? 0),
                        index: index,
                        action: { actions.openInterest(interest.topic ?? "") }
                    )
                }
            }
            MakiDivider()
            Text("Interests are derived from recorded personal work, not claims of subjective feelings.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
        }
    }
}

struct MakiInterestView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let topic: String?
    @State private var strength: Double = 0
    @State private var loaded = false
    @State private var error: String?

    private var interest: ResidentSelf.Interest? {
        guard let topic else { return nil }
        return (model.residentSelf?.interests ?? []).first { $0.topic == topic }
    }

    private var relatedProjects: [ResidentLife.Project] {
        guard let topic, !topic.isEmpty else { return [] }
        return (model.status?.life?.projects ?? []).filter {
            $0.interest.localizedCaseInsensitiveContains(topic)
                || topic.localizedCaseInsensitiveContains($0.interest)
        }
    }

    private func confirmForget() {
        guard let topic else { return }
        model.askConfirmation(
            title: "Forget this interest?",
            message: "This removes the interest from Maki’s durable self-model. It does not delete any project or artifact.",
            confirmLabel: "Forget"
        ) {
            error = nil
            Task { @MainActor in
                do {
                    try await model.correctInterest(topic: topic, remove: true)
                    actions.back()
                } catch {
                    self.error = "That interest wasn’t removed."
                }
            }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: interest?.topic ?? "Interest",
                detail: "A pattern recorded from completed personal work."
            )
            if let interest {
                MakiCard {
                    VStack(alignment: .leading, spacing: 9) {
                        HStack {
                            Text("Strength")
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xD7D7D7))
                            Spacer()
                            Text(String(format: "%.2f", interest.strength ?? 0))
                                .font(MakiType.label)
                                .monospacedDigit()
                                .foregroundStyle(MakiPalette.muted)
                        }
                        MakiProgress(value: interest.strength ?? 0)
                        HStack {
                            Text("Evidence")
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xD7D7D7))
                            Spacer()
                            Text("\(interest.evidenceCount ?? 0) experiences")
                                .font(MakiType.label)
                                .monospacedDigit()
                                .foregroundStyle(MakiPalette.muted)
                        }
                        if let last = MakiDate.relative(interest.lastExperiencedAt) {
                            HStack {
                                Text("Last experienced")
                                    .font(.system(size: 13))
                                    .foregroundStyle(Color(hex: 0xD7D7D7))
                                Spacer()
                                Text(last)
                                    .font(.system(size: 12))
                                    .foregroundStyle(MakiPalette.muted)
                            }
                        }
                    }
                }
                .padding(.bottom, 10)

                MakiCard {
                    VStack(alignment: .leading, spacing: 7) {
                        Text("Operator correction")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        HStack {
                            Text("Strength")
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xD7D7D7))
                            Slider(value: $strength, in: 0...1)
                                .tint(MakiPalette.accent)
                            Text(String(format: "%.2f", strength))
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.muted)
                        }
                        HStack(spacing: 8) {
                            Button("Save strength") {
                                guard let topic else { return }
                                error = nil
                                Task { @MainActor in
                                    do { try await model.correctInterest(topic: topic, strength: strength) }
                                    catch { self.error = "That correction wasn’t saved." }
                                }
                            }
                            .buttonStyle(MakiButtonStyle())
                            .disabled(model.savingSelf)
                            Button("Forget interest") { confirmForget() }
                                .buttonStyle(MakiButtonStyle(kind: .danger))
                                .disabled(model.savingSelf)
                            Spacer()
                        }
                        if let error {
                            Text(error)
                                .font(.system(size: 12))
                                .foregroundStyle(Color(hex: 0xD39A84))
                        }
                        Text("Corrections go through resident.self.set and are recorded with operator evidence.")
                            .font(.system(size: 11))
                            .foregroundStyle(MakiPalette.muted)
                    }
                }
                .padding(.bottom, 10)

                if !relatedProjects.isEmpty {
                    MakiDivider()
                    MakiSectionLabel(text: "Related projects")
                    ForEach(Array(relatedProjects.enumerated()), id: \.element.id) { index, project in
                        MakiEntry(
                            title: project.title,
                            description: project.interest,
                            badge: project.status.capitalized,
                            index: index,
                            action: { actions.openProject(project.id) }
                        )
                    }
                }
            } else {
                MakiEmpty.line("No interest is selected.")
            }
        }
        .onAppear {
            guard !loaded, let interest else { return }
            strength = interest.strength ?? 0
            loaded = true
        }
    }
}

// MARK: - Journal

struct MakiJournalView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var recent: [ResidentLife.Activity] { model.status?.life?.recent ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Journal",
                detail: "A record of experiences, not an execution log."
            )
            if recent.isEmpty {
                MakiEmpty.line("No entries yet. I’ll write when something happens.")
            } else {
                VStack(alignment: .leading, spacing: 15) {
                    ForEach(Array(recent.enumerated()), id: \.offset) { index, activity in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(journalLabel(activity))
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.muted)
                            Text(projectTitle(activity.project_id) ?? activity.status.capitalized)
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(MakiPalette.text)
                            Text(activity.observation.isEmpty ? "No written note." : activity.observation)
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xBDBDBD))
                                .lineLimit(3)
                            Button("Read entry ↗") { actions.openJournal(index) }
                                .buttonStyle(.plain)
                                .font(.system(size: 12))
                                .foregroundStyle(Color(hex: 0xE0E0E0))
                                .padding(.top, 3)
                        }
                        .padding(.leading, 13)
                        .overlay(alignment: .leading) {
                            HStack(spacing: 0) {
                                Circle()
                                    .fill(Color(hex: 0xCCCCCC))
                                    .frame(width: 5, height: 5)
                                    .offset(y: 5)
                                Rectangle()
                                    .fill(Color(hex: 0x474747))
                                    .frame(width: 1)
                                    .offset(x: -3)
                            }
                        }
                        .transition(.move(edge: .top).combined(with: .opacity))
                    }
                }
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: recent.count)
            }
            let reflections = (model.status?.life?.projects ?? []).filter {
                !($0.reflection ?? "").isEmpty
            }
            if !reflections.isEmpty {
                MakiDivider()
                MakiSectionLabel(text: "Reflections")
                ForEach(Array(reflections.enumerated()), id: \.element.id) { index, project in
                    MakiEntry(
                        title: project.title,
                        description: project.reflection ?? "",
                        index: index,
                        action: { actions.openProject(project.id) }
                    )
                }
            }
        }
    }

    private func journalLabel(_ activity: ResidentLife.Activity) -> String {
        let when = MakiDate.relative(activity.finished_at ?? activity.started_at) ?? "Recorded"
        return "\(when) · \(activity.status.capitalized)"
    }

    private func projectTitle(_ id: String?) -> String? {
        guard let id else { return nil }
        return (model.status?.life?.projects ?? []).first { $0.id == id }?.title
    }
}

struct MakiJournalEntryView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let index: Int?

    private var activity: ResidentLife.Activity? {
        guard let index, let recent = model.status?.life?.recent, recent.indices.contains(index) else {
            return nil
        }
        return recent[index]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let activity {
                MakiPageTitle(
                    title: projectTitle(activity.project_id) ?? activity.status.capitalized,
                    detail: MakiDate.relative(activity.finished_at ?? activity.started_at) ?? "Recorded experience"
                )
                Text(activity.observation.isEmpty ? "No observation was saved for this experience." : activity.observation)
                    .font(.system(size: 14))
                    .foregroundStyle(Color(hex: 0xD7D7D7))
                    .lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true)
                if let failure = activity.error, !failure.isEmpty {
                    MakiDivider()
                    Text("Why this cycle stopped")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(MakiPalette.amberSoft)
                    Text(failure)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBEBEBE))
                        .lineSpacing(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let reflection = activity.reflection, !reflection.isEmpty {
                    MakiDivider()
                    Text("Reflection")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Text(reflection)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xBDBDBD))
                        .lineSpacing(3)
                        .padding(.top, 7)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let projectID = activity.project_id,
                   let project = (model.status?.life?.projects ?? []).first(where: { $0.id == projectID }) {
                    MakiDivider()
                    MakiEntry(
                        title: project.title,
                        description: "Related personal project",
                        action: { actions.openProject(project.id) }
                    )
                }
            } else {
                MakiEmpty.line("That journal entry is no longer available.")
            }
        }
    }

    private func projectTitle(_ id: String?) -> String? {
        guard let id else { return nil }
        return (model.status?.life?.projects ?? []).first { $0.id == id }?.title
    }
}

// MARK: - Collections

struct MakiCollectionsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var items: [ResidentInitiative.Item] { model.initiative?.pending ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Collections",
                detail: "Discoveries and finished work kept for later."
            )
            if items.isEmpty {
                MakiEmpty.line("Nothing kept yet. I’ll bring things back when they’re worth it.")
            } else {
                ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                    MakiEntry(
                        title: item.summary ?? "Untitled discovery",
                        description: "\(item.kind?.capitalized ?? "Discovery") · \(item.state?.capitalized ?? "Queued")",
                        badge: item.state == "ready" ? "Ready" : item.state?.capitalized,
                        badgeWarn: item.state == "ready",
                        index: index,
                        action: { actions.openCollection(item.id) }
                    )
                }
            }
        }
    }
}

struct MakiCollectionView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let itemID: String?

    private var item: ResidentInitiative.Item? {
        guard let itemID else { return nil }
        return (model.initiative?.pending ?? []).first { $0.id == itemID }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let item {
                MakiPageTitle(
                    title: item.summary ?? "Discovery",
                    detail: "\(item.kind?.capitalized ?? "Discovery") · \(item.state?.capitalized ?? "Saved")"
                )
                MakiCard {
                    VStack(alignment: .leading, spacing: 7) {
                        if let reason = item.reason, !reason.isEmpty {
                            Text(reason)
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xBDBDBD))
                        }
                        if let reference = item.reference, !reference.isEmpty {
                            Text(reference)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.muted)
                                .lineLimit(3)
                        }
                        if let evidence = item.evidence, !evidence.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(
                                    Array(evidence.sorted(by: { $0.key < $1.key }).enumerated()),
                                    id: \.offset
                                ) { _, pair in
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(pair.key.uppercased())
                                            .font(.system(size: 9, design: .monospaced))
                                            .tracking(0.7)
                                            .foregroundStyle(MakiPalette.muted)
                                        Text(pair.value)
                                            .font(.system(size: 12))
                                            .foregroundStyle(Color(hex: 0xD7D7D7))
                                            .lineLimit(3)
                                    }
                                }
                            }
                            .padding(.top, 3)
                        }
                        if let created = MakiDate.relative(item.createdAt) {
                            Text("Saved \(created)")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.tertiary)
                        }
                    }
                }
                if item.state == "ready" || item.state == "shared" {
                    HStack(spacing: 8) {
                        Button("Share") {
                            model.shareInitiative(item)
                            actions.go(.chat)
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        Button("Not later") { model.notNowInitiative(item) }
                            .buttonStyle(MakiButtonStyle())
                        Button("Dismiss") { model.dismissInitiative(item) }
                            .buttonStyle(MakiButtonStyle(kind: .danger))
                    }
                    .padding(.top, 14)
                    .disabled(model.resolvingInitiativeID != nil)
                }
                if let error = model.initiativeError {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xD39A84))
                        .padding(.top, 8)
                }
            } else {
                MakiEmpty.line("That discovery is no longer available.")
            }
        }
    }
}

// MARK: - Workspace and artifacts

struct MakiWorkspaceView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var projects: [ResidentLife.Project] {
        (model.status?.life?.projects ?? []).filter {
            !($0.artifact ?? "").isEmpty && !($0.revision ?? "").isEmpty
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Workspace",
                detail: "Local files Maki saved in its personal workspace."
            )
            if projects.isEmpty {
                MakiEmpty.line("No saved creations yet. Give me a minute.")
            } else {
                ForEach(Array(projects.enumerated()), id: \.element.id) { index, project in
                    if let workspace = model.status?.life?.workspace,
                       let artifact = project.artifact,
                       let revision = project.revision {
                        MakiEntry(
                            title: artifact,
                            description: "\(project.title) · Personal",
                            index: index,
                            action: {
                                actions.openArtifact(MakiArtifactRef(
                                    workspace: workspace, artifact: artifact,
                                    revision: revision, title: artifact,
                                    detail: project.title
                                ))
                            }
                        )
                    }
                }
            }
            MakiDivider()
            Text("Only Maki’s personal workspace is browsable here. Contents are verified against the saved revision before they are shown.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct MakiArtifactView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let ref: MakiArtifactRef?

    @State private var contents: String?
    @State private var loading = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: ref?.title ?? "Artifact",
                detail: ref?.detail ?? "Saved personal work"
            )
            if loading {
                ProgressView().controlSize(.small)
            } else if let error {
                MakiEmpty.line(error)
            } else if let contents {
                MakiCodeText(code: contents)
                    .padding(12)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(MakiPalette.raised)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(MakiPalette.line, lineWidth: 1)
                    )
                Button("Save a copy") { saveCopy(contents) }
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                    .padding(.top, 12)
            } else {
                MakiEmpty.line("The saved artifact is unavailable.")
            }
        }
        .onAppear(perform: load)
    }

    private func load() {
        guard let ref, contents == nil, !loading else { return }
        loading = true
        error = nil
        Task { @MainActor in
            let result = await Task.detached {
                Result { try PersonalArtifact.read(
                    workspace: ref.workspace, artifact: ref.artifact, revision: ref.revision
                ) }
            }.value
            switch result {
            case .success(let text): contents = text
            case .failure(let failure): error = failure.localizedDescription
            }
            loading = false
        }
    }

    private func saveCopy(_ text: String) {
        actions.controller.saveTextCopy(
            defaultName: ref?.artifact ?? "maki-artifact.txt", text: text
        ) { saved in
            actions.notify(saved ? "Saved a copy" : "Copy was not saved")
        }
    }
}

// MARK: - Memories

struct MakiMemoriesView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    @State private var query = ""
    @State private var adding = false
    @State private var content = ""
    @State private var newKey = ""
    @State private var category = "fact"
    @State private var pinned = false
    @State private var saving = false
    @State private var addError: String?

    private let categories = ["fact", "preference", "event", "decision", "transient"]

    private var filtered: [ResidentMemory] {
        guard !query.trimmingCharacters(in: .whitespaces).isEmpty else { return model.memories }
        return model.memories.filter {
            "\($0.key) \($0.value) \($0.category ?? "")"
                .localizedCaseInsensitiveContains(query)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            HStack(alignment: .top, spacing: 12) {
                MakiPageTitle(
                    title: "Memories",
                    detail: "Inspect, correct or add stored resident memories."
                )
                Spacer(minLength: 8)
                Button(adding ? "Close form" : "Add memory") {
                    adding.toggle()
                    addError = nil
                }
                .buttonStyle(MakiButtonStyle(kind: .flat))
                .font(MakiType.label)
                .padding(.top, 2)
                .accessibilityLabel("Add a memory")
            }
            if adding {
                addCard
            }
            TextField("Search memories", text: $query)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .foregroundStyle(MakiPalette.text)
                .padding(10)
                .background(
                    RoundedRectangle(cornerRadius: 8)
                        .fill(MakiPalette.field)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(Color(hex: 0x444444), lineWidth: 1)
                )
                .padding(.bottom, 10)

            if model.memoriesLoading {
                ProgressView().controlSize(.small).padding(.vertical, 12)
            } else if let error = model.memoriesError {
                MakiEmpty.line(error)
            } else if filtered.isEmpty {
                MakiEmpty.line(model.memories.isEmpty ? "No core memories stored yet." : "No matching memories.")
            } else {
                ForEach(Array(filtered.enumerated()), id: \.element.key) { index, memory in
                    MakiEntry(
                        title: memory.key,
                        description: memory.category?.capitalized ?? "Memory",
                        badge: memory.pinned == true ? "Pinned" : nil,
                        index: index,
                        action: { actions.openMemory(memory.key) }
                    )
                }
            }
            Text("These are the resident’s core memories. Corrections apply to the durable store.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .padding(.top, 12)
        }
        .onAppear { model.loadMemories() }
        .onChange(of: model.connection) { _, connection in
            if connection == "live" { model.loadMemories() }
        }
    }

    private var addCard: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("Add a memory")
                .font(MakiType.heading)
                .foregroundStyle(MakiPalette.text)
            TextEditor(text: $content)
                .font(.system(size: 13))
                .foregroundStyle(MakiPalette.text)
                .scrollContentBackground(.hidden)
                .padding(7)
                .frame(minHeight: 64)
                .background(
                    RoundedRectangle(cornerRadius: 8)
                        .fill(MakiPalette.field)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(MakiPalette.line, lineWidth: 1)
                )
            TextField("Key (optional)", text: $newKey)
                .textFieldStyle(.plain)
                .font(MakiType.bodySecondary)
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 8).fill(MakiPalette.field)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8).stroke(MakiPalette.line, lineWidth: 1)
                )
            HStack(spacing: 10) {
                Picker("Category", selection: $category) {
                    ForEach(categories, id: \.self) { value in
                        Text(value.capitalized).tag(value)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(width: 128)
                Toggle("Pinned", isOn: $pinned)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .tint(MakiPalette.accent)
                Spacer(minLength: 0)
            }
            if let addError {
                Text(addError)
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.amberSoft)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                Spacer(minLength: 0)
                Button("Cancel") {
                    adding = false
                    addError = nil
                }
                .buttonStyle(MakiButtonStyle())
                Button(saving ? "Adding…" : "Add memory") {
                    save()
                }
                .buttonStyle(MakiButtonStyle(kind: .primary))
                .disabled(saving || content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(MakiPalette.raised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(MakiPalette.line, lineWidth: 1)
        )
        .padding(.bottom, 10)
    }

    private func save() {
        let text = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else {
            addError = "Memory content is required."
            return
        }
        let key = newKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if !key.isEmpty, model.memories.contains(where: { $0.key == key }) {
            addError = "That key already exists. Open it and edit the existing memory."
            return
        }
        saving = true
        addError = nil
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await model.addMemory(
                    value: text,
                    key: key.isEmpty ? nil : key,
                    category: category,
                    pinned: pinned
                )
                content = ""
                newKey = ""
                pinned = false
                adding = false
            } catch {
                if let failure = error as? GatewayError, case .rpc(let detail) = failure {
                    addError = detail
                } else {
                    addError = "Couldn’t add that memory. Check the connection and try again."
                }
            }
        }
    }
}

struct MakiMemoryView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let key: String?

    @State private var draft = ""
    @State private var loaded = false
    @State private var saving = false
    @State private var forgetting = false
    @State private var error: String?

    private var memory: ResidentMemory? {
        guard let key else { return nil }
        return model.memories.first { $0.key == key }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let memory {
                MakiPageTitle(
                    title: memory.key,
                    detail: "\(memory.category?.capitalized ?? "Memory") · \(memory.source ?? "resident")"
                )
                Text("Memory content")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                TextEditor(text: $draft)
                    .font(.system(size: 13))
                    .foregroundStyle(MakiPalette.text)
                    .scrollContentBackground(.hidden)
                    .padding(8)
                    .frame(minHeight: 120)
                    .background(
                        RoundedRectangle(cornerRadius: 8)
                            .fill(MakiPalette.field)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .stroke(Color(hex: 0x444444), lineWidth: 1)
                    )
                    .padding(.top, 5)
                HStack(spacing: 8) {
                    Button(saving ? "Saving…" : "Save correction") { save(memory) }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .disabled(saving || forgetting || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    Button(forgetting ? "Forgetting…" : "Forget memory") { forget(memory) }
                        .buttonStyle(MakiButtonStyle(kind: .danger))
                        .disabled(saving || forgetting)
                }
                .padding(.top, 12)
                if let error {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(Color(hex: 0xD39A84))
                        .padding(.top, 8)
                }
                Text("Changes apply to the resident’s durable core memory.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .padding(.top, 12)
            } else {
                MakiEmpty.line("That memory is no longer available.")
            }
        }
        .onAppear {
            guard !loaded, let memory else { return }
            draft = memory.value
            loaded = true
        }
    }

    private func save(_ memory: ResidentMemory) {
        guard !saving else { return }
        saving = true
        error = nil
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await model.saveMemory(
                    key: memory.key,
                    value: draft,
                    category: memory.category,
                    confidence: memory.confidence,
                    pinned: memory.pinned
                )
            } catch {
                self.error = "That correction wasn’t saved."
            }
        }
    }

    private func forget(_ memory: ResidentMemory) {
        guard !forgetting else { return }
        forgetting = true
        error = nil
        Task { @MainActor in
            defer { forgetting = false }
            do {
                if try await model.forgetMemory(key: memory.key) {
                    actions.back()
                } else {
                    error = "That memory was already gone."
                }
            } catch {
                self.error = "That memory wasn’t forgotten."
            }
        }
    }
}
