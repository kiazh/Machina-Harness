import AppKit
import SwiftUI

/// A quiet content group: spacing and a reveal, no raised card decoration.
/// Used by every Work surface so the notch stays a single continuous black
/// surface instead of a stack of panels.
private struct MakiPlainSection<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        content
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .makiReveal(delay: 0.02)
    }
}

private struct MakiWorkRow: View {
    let title: String
    let description: String
    var badge: String? = nil
    var badgeWarn = false
    var count: Int = 1
    var index: Int = 0
    let action: () -> Void

    var body: some View {
        MakiHover { hovering in
            Button(action: action) {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(title)
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(hovering ? .white : Color(hex: 0xE8E8E6))
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                        if !description.isEmpty {
                            Text(description)
                                .font(.system(size: 12))
                                .foregroundStyle(MakiPalette.muted)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if count > 1 {
                        Text("\(count) records")
                            .font(MakiType.caption)
                            .monospacedDigit()
                            .foregroundStyle(MakiPalette.dim)
                            .fixedSize()
                    }
                    if let badge { MakiBadge(text: badge, warn: badgeWarn) }
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(hovering ? MakiPalette.text : MakiPalette.tertiary)
                        .frame(width: 13, alignment: .center)
                }
                .padding(.horizontal, 9)
                .padding(.vertical, 12)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(hovering ? Color(hex: 0x1B1B1B) : Color(hex: 0x0F0F0F))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .stroke(hovering ? Color(hex: 0x3C3C3C) : Color(hex: 0x262626), lineWidth: 1)
                )
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.99))
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: hovering)
            .makiReveal(delay: 0.01 + Double(index) * 0.02)
        }
    }
}

private struct MakiFinishedGroup: Identifiable {
    let goal: ResidentGoal
    let count: Int

    var id: String { goal.id }
}

// MARK: - Work

struct MakiWorkView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    @State private var filter: Filter = .all

    enum Filter: String, CaseIterable {
        case all, active, finished
        var label: String {
            switch self {
            case .all: return "All work"
            case .active: return "Active"
            case .finished: return "Finished"
            }
        }
    }

    private var approval: ResidentApproval? { model.approvals.first }

    private var finishedGoals: [ResidentGoal] {
        model.goals.filter { $0.status == "done" || $0.status == "cancelled" }
    }

    private var filtered: [ResidentGoal] {
        switch filter {
        case .all:
            return model.goals
        case .active:
            return model.goals.filter { $0.status == "active" || $0.status == "paused" }
        case .finished:
            return model.goals.filter { $0.status == "done" || $0.status == "cancelled" }
        }
    }

    /// Repeated finished records are one row with a count. The representative
    /// is the newest record, so opening it still opens a real saved goal.
    private var displayedGoals: [MakiFinishedGroup] {
        guard filter == .finished else {
            return filtered.map { MakiFinishedGroup(goal: $0, count: 1) }
        }
        var order: [String] = []
        var groups: [String: (goal: ResidentGoal, count: Int, date: Date)] = [:]
        for goal in filtered {
            let key = "\(goal.status)|\(goal.title)|\(goal.detail ?? "")"
            let date = MakiDate.parse(goal.updated_at ?? goal.created_at) ?? .distantPast
            if let existing = groups[key] {
                groups[key] = (
                    goal: date >= existing.date ? goal : existing.goal,
                    count: existing.count + 1,
                    date: max(date, existing.date)
                )
            } else {
                order.append(key)
                groups[key] = (goal: goal, count: 1, date: date)
            }
        }
        return order.compactMap { groups[$0] }.map {
            MakiFinishedGroup(goal: $0.goal, count: $0.count)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiPageTitle(title: "Work", detail: "Things you’ve asked me to take care of.")
            if model.connection != "live" && model.goals.isEmpty {
                MakiEmpty.line("Work is unavailable while Maki is reconnecting.")
            }

            if let approval {
                let state = MakiApprovalState(approval)
                MakiPlainSection {
                    HStack(alignment: .top, spacing: 10) {
                        MakiIcon(name: "shield", size: 20)
                            .foregroundStyle(state.isPending ? MakiPalette.amber : MakiPalette.muted)
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 8) {
                                Text(MakiApprovalText.title(approval))
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(MakiPalette.text)
                                Spacer(minLength: 6)
                                MakiBadge(text: state.label, warn: state.isPending)
                            }
                            Text(MakiApprovalText.summary(approval))
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.muted)
                                .lineLimit(2)
                                .truncationMode(.middle)
                            if state.isPending {
                                Button("Review approval") { actions.reviewApproval(approval.id) }
                                    .buttonStyle(MakiButtonStyle(kind: .primary))
                                    .padding(.top, 6)
                            } else if let explanation = state.explanation {
                                Text(explanation)
                                    .font(.system(size: 11))
                                    .foregroundStyle(MakiPalette.muted)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .padding(.top, 4)
                            }
                        }
                    }
                }
                .padding(.bottom, 12)
            }

            MakiDivider()
            HStack {
                MakiSectionLabel(text: "Plans", trailing: "\(model.plans.count)")
                if model.plans.count > 4 {
                    Button("See all") { actions.go(.plans) }
                        .buttonStyle(MakiButtonStyle(kind: .flat))
                        .font(.system(size: 11))
                }
                if !model.plans.isEmpty {
                    Button("Clear") {
                        model.askConfirmation(
                            title: "Clear all plans from Work?",
                            message: "This removes the Work index only. OpenSpec files and archived changes stay on disk.",
                            confirmLabel: "Clear all"
                        ) {
                            model.clearPlans()
                        }
                    }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .font(.system(size: 11))
                    .disabled(model.planBusy)
                }
            }
            if model.plans.isEmpty {
                MakiEmpty.line("No active plan. Ask Maki to plan a change.")
            } else {
                ForEach(Array(model.plans.prefix(4).enumerated()), id: \.element.id) { index, plan in
                    MakiWorkRow(
                        title: plan.title,
                        description: "\(plan.progress) tasks · \(plan.summary)",
                        badge: plan.status.capitalized,
                        badgeWarn: false,
                        index: index,
                        action: { actions.openPlan(plan.change_id, plan.workspace_root) }
                    )
                }
            }

            MakiDivider()
            HStack(spacing: 8) {
                ForEach(Filter.allCases, id: \.self) { item in
                    MakiHover { hovering in
                        Button {
                            withAnimation(MakiMotion.reduced ? nil : MakiMotion.spring) {
                                filter = item
                            }
                        } label: {
                            Text(item.label)
                                .font(.system(size: 12))
                                .foregroundStyle(
                                    filter == item ? Color(hex: 0x111111) : Color(hex: 0xBBBBBB)
                                )
                                .padding(.horizontal, 11)
                                .frame(height: 28)
                                .background(
                                    Capsule().fill(
                                        filter == item
                                            ? MakiPalette.accent
                                            : hovering ? Color.white.opacity(0.06) : .clear
                                    )
                                )
                                .overlay(
                                    Capsule().stroke(
                                        filter == item ? .clear : Color(hex: 0x393939),
                                        lineWidth: 1
                                    )
                                )
                                .scaleEffect(hovering && !MakiMotion.reduced ? 1.04 : 1)
                        }
                        .buttonStyle(MakiPressButtonStyle(scale: 0.92))
                        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: filter)
                        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: hovering)
                    }
                }
                Spacer(minLength: 0)
                if filter == .finished && !finishedGoals.isEmpty {
                    clearHistoryButton
                }
            }
            .padding(.bottom, 12)

            if displayedGoals.isEmpty {
                MakiEmpty.line(
                    filter == .active ? "No active commitments. Give me something to carry." : "Nothing in this part of the workbench yet."
                )
            } else {
                ForEach(Array(displayedGoals.enumerated()), id: \.element.id) { index, row in
                    MakiWorkRow(
                        title: row.goal.title,
                        description: row.goal.detail
                            ?? (row.goal.attemptLabel ?? row.goal.status.capitalized),
                        badge: statusLabel(row.goal),
                        badgeWarn: row.goal.status == "paused",
                        count: row.count,
                        index: index,
                        action: { actions.openGoal(row.goal.id) }
                    )
                }
            }

            MakiDivider()
            HStack {
                MakiSectionLabel(
                    text: "Personal projects",
                    trailing: "\(personalProjects.count)"
                )
                Button("His world") { actions.go(.world) }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .font(.system(size: 11))
            }
            if personalProjects.isEmpty {
                MakiEmpty.line("No personal project has been recorded.")
            } else {
                ForEach(Array(personalProjects.prefix(4).enumerated()), id: \.element.id) { index, project in
                    MakiWorkRow(
                        title: project.title,
                        description: project.interest,
                        badge: project.status.capitalized,
                        index: index,
                        action: { actions.openProject(project.id) }
                    )
                }
            }
            Text("Personal projects stay separate from delegated work.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.dim)
                .padding(.top, 8)
        }
        .onAppear { model.loadPlans() }
    }

    private func confirmClearHistory() {
        guard !finishedGoals.isEmpty else { return }
        let count = finishedGoals.count
        model.askConfirmation(
            title: "Clear finished work?",
            message: "This removes \(count) finished task record\(count == 1 ? "" : "s") from Work. Active tasks are kept.",
            confirmLabel: "Clear \(count) finished"
        ) {
            model.clearFinishedGoals()
        }
    }

    private var clearHistoryButton: some View {
        MakiHover { hovering in
            Button { confirmClearHistory() } label: {
                HStack(spacing: 6) {
                    Image(systemName: "trash")
                        .font(.system(size: 11, weight: .medium))
                    Text("Clear")
                }
                .font(.system(size: 11))
                .foregroundStyle(hovering ? MakiPalette.text : Color(hex: 0xBDBDBD))
                .padding(.horizontal, 9)
                .frame(height: 28)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(hovering ? Color(hex: 0x202020) : Color(hex: 0x141414))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .stroke(hovering ? Color(hex: 0x474747) : Color(hex: 0x353535), lineWidth: 1)
                )
                .contentShape(Rectangle())
            }
            .buttonStyle(MakiPressButtonStyle(scale: 0.96))
            .disabled(model.changingGoal || finishedGoals.isEmpty)
            .opacity(model.changingGoal || finishedGoals.isEmpty ? 0.5 : 1)
            .animation(MakiMotion.reduced ? nil : MakiMotion.quick, value: hovering)
            .help("Clear finished task history")
            .accessibilityLabel("Clear finished task history")
        }
    }

    private var personalProjects: [ResidentLife.Project] {
        model.status?.life?.projects ?? []
    }

    private func statusLabel(_ goal: ResidentGoal) -> String {
        if goal.status == "paused" { return "Paused" }
        if goal.status == "done" { return "Completed" }
        if goal.status == "cancelled" { return "Stopped" }
        return goal.attemptLabel ?? "In progress"
    }
}

// MARK: - Plans

struct MakiPlansView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(title: "Plans", detail: "Reviewed specs and the tasks they break into.")
            if !model.plans.isEmpty {
                Button("Clear all") {
                    model.askConfirmation(
                        title: "Clear all plans from Work?",
                        message: "This removes the Work index only. OpenSpec files and archived changes stay on disk; plan.sync can rebuild the index.",
                        confirmLabel: "Clear all"
                    ) {
                        model.clearPlans()
                    }
                }
                .buttonStyle(MakiButtonStyle(kind: .danger))
                .disabled(model.planBusy)
                .padding(.bottom, 8)
            }
            if model.plans.isEmpty {
                MakiEmpty.line("No active plan. Ask Maki to plan a change.")
            } else {
                ForEach(Array(model.plans.enumerated()), id: \.element.id) { index, plan in
                    MakiWorkRow(
                        title: plan.title,
                        description: "\(plan.progress) tasks · \(plan.summary)",
                        badge: plan.status.capitalized,
                        badgeWarn: false,
                        index: index,
                        action: { actions.openPlan(plan.change_id, plan.workspace_root) }
                    )
                }
            }
        }
        .onAppear { model.loadPlans() }
    }
}

// MARK: - Plan detail

struct MakiPlanView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let changeID: String?
    let workspaceRoot: String?

    private var plan: PlanChange? {
        guard let changeID else { return model.plans.first }
        if model.planDetail?.change_id == changeID
            && (workspaceRoot == nil || model.planDetail?.workspace_root == workspaceRoot) {
            return model.planDetail
        }
        return model.plans.first {
            $0.change_id == changeID && (workspaceRoot == nil || $0.workspace_root == workspaceRoot)
        }
    }

    private var tasks: [PlanTask] { plan?.tasks ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let plan {
                MakiPageTitle(title: plan.title, detail: plan.summary)
                HStack(spacing: 8) {
                    MakiBadge(text: statusLabel(plan))
                    Spacer(minLength: 6)
                    Text("\(plan.progress) tasks")
                        .font(MakiType.caption)
                        .monospacedDigit()
                        .foregroundStyle(MakiPalette.muted)
                }
                Text("openspec/changes/\(plan.change_id)")
                    .font(MakiType.caption)
                    .foregroundStyle(MakiPalette.tertiary)
                    .textSelection(.enabled)
                    .padding(.top, 5)

                if let proposal = plan.proposal, !proposal.isEmpty {
                    MakiDisclosure(title: "Read the proposal and spec") {
                        VStack(alignment: .leading, spacing: 12) {
                            planText("PROPOSAL", proposal)
                            if let design = plan.design, !design.isEmpty {
                                planText("DESIGN", design)
                            }
                            ForEach(plan.specs ?? []) { spec in
                                planText("SPEC · \(spec.capability.uppercased())", spec.text)
                            }
                        }
                    }
                    .padding(.top, 4)
                }

                if plan.isDraft {
                    Text("Review the proposal and spec, then approve the plan before any task starts.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 10)
                    Button("Approve plan") { model.approvePlan(plan) }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .padding(.top, 10)
                        .disabled(model.planBusy)
                }

                MakiDivider()
                MakiSectionLabel(text: "Tasks", trailing: "\(plan.done_count)/\(plan.task_count)")
                if tasks.isEmpty {
                    MakiEmpty.line("No task has been written for this change.")
                } else {
                    ForEach(Array(tasks.enumerated()), id: \.element.id) { index, task in
                        taskRow(task, plan: plan, index: index)
                    }
                }

                if ["approved", "active", "done"].contains(plan.status) {
                    MakiDivider()
                    MakiSectionLabel(text: "Publish")
                    HStack(spacing: 8) {
                        Button("Issues") {
                            model.askConfirmation(
                                title: "Publish task issues?",
                                message: "This creates GitHub issues for open tasks in the current repository and attaches their links to the plan.",
                                confirmLabel: "Publish issues"
                            ) {
                                model.publishPlan(plan, target: "issues")
                            }
                        }
                        .buttonStyle(MakiButtonStyle(kind: .flat))
                        .disabled(model.planBusy)
                        if plan.done_count == plan.task_count {
                            Button("Draft PR") {
                                model.askConfirmation(
                                    title: "Open a draft PR?",
                                    message: "This runs gh pr create from the current feature branch. The working tree must be clean.",
                                    confirmLabel: "Open draft PR"
                                ) {
                                    model.publishPlan(plan, target: "pr")
                                }
                            }
                            .buttonStyle(MakiButtonStyle(kind: .flat))
                            .disabled(model.planBusy)
                        }
                        Spacer(minLength: 0)
                    }
                    if let pr = plan.pr_url, let url = URL(string: pr) {
                        Link("Open pull request", destination: url)
                            .font(.system(size: 11))
                            .foregroundStyle(MakiPalette.muted)
                    }
                }

                if ["approved", "active", "done"].contains(plan.status)
                    && (plan.task_count == 0 || plan.done_count == plan.task_count) {
                    MakiDivider()
                    Text("Every task is complete. Archiving applies the delta specs to the baseline and moves the change into the archive.")
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    Button("Archive plan") {
                        model.askConfirmation(
                            title: "Archive this plan?",
                            message: "The delta specs will be applied to openspec/specs and the change moved into openspec/changes/archive.",
                            confirmLabel: "Archive plan"
                        ) {
                            model.archivePlan(plan)
                            actions.back()
                        }
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    .padding(.top, 10)
                    .disabled(model.planBusy)
                }
                if let error = model.planError {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .padding(.top, 10)
                }
            } else {
                MakiPageTitle(title: "Plan", detail: "No plan is selected.")
                MakiEmpty.line(model.planError ?? "Loading the plan…")
            }
        }
        .onAppear {
            if let changeID { model.loadPlanDetail(changeID, workspaceRoot: workspaceRoot) }
        }
    }

    private func taskRow(_ task: PlanTask, plan: PlanChange, index: Int) -> some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 4) {
                Text(task.title)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(MakiPalette.text)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail = task.detail, !detail.isEmpty {
                    Text(detail)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(3)
                }
                if let acceptance = task.acceptance, !acceptance.isEmpty {
                    Text("Acceptance: " + acceptance.joined(separator: " · "))
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.dim)
                        .lineLimit(2)
                }
                if let blocked = task.blocked_by, !blocked.isEmpty {
                    Text("Waiting on: " + blocked.joined(separator: " · "))
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(2)
                }
                if let agent = task.agent, agent != "harness" {
                    Text("Agent: \(agent)")
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.dim)
                }
                if let verify = task.verify_command, !verify.isEmpty {
                    Text("Verify: \(verify)")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.dim)
                        .lineLimit(2)
                }
                if let issue = task.issue_url, let url = URL(string: issue) {
                    Link("Open issue", destination: url)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                }
                if let response = task.worker_response, !response.isEmpty {
                    Text(response)
                        .font(.system(size: 11))
                        .foregroundStyle(MakiPalette.muted)
                        .lineLimit(3)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            MakiBadge(text: taskStatus(task))
            if canStart(task, plan: plan) {
                Button("Start") { model.startPlanTask(task) }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .disabled(model.planBusy)
            } else if task.workerFinished && !task.isDone {
                Button("Done") { model.finishPlanTask(task) }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .disabled(model.planBusy)
            }
            if task.isRunning || task.status == "review" {
                Button("Stop") {
                    model.askConfirmation(
                        title: "Stop this task?",
                        message: "The worker is cancelled and the task stays saved for retry.",
                        confirmLabel: "Stop task"
                    ) {
                        model.cancelPlanTask(task)
                    }
                }
                .buttonStyle(MakiButtonStyle(kind: .danger))
                .disabled(model.planBusy)
            }
            if task.status == "cancelled" || task.status == "blocked" {
                Button("Retry") { model.retryPlanTask(task) }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .disabled(model.planBusy)
            }
        }
        .padding(.vertical, 10)
        .makiReveal(delay: 0.01 + Double(index) * 0.02)
    }

    private func canStart(_ task: PlanTask, plan: PlanChange) -> Bool {
        guard task.goal_id == nil, task.dependencies_done != false else { return false }
        guard plan.status == "approved" || plan.status == "active" else { return false }
        return task.status == "pending" || task.status == "blocked"
    }

    private func planText(_ label: String, _ text: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(MakiType.caption)
                .foregroundStyle(MakiPalette.dim)
            Text(verbatim: text)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(MakiPalette.muted)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func taskStatus(_ task: PlanTask) -> String {
        if task.isDone { return "Done" }
        if let blocked = task.blocked_by, !blocked.isEmpty { return "Blocked" }
        if task.workerComplete { return "Review" }
        switch task.worker_status {
        case "error": return "Failed"
        case "interrupted": return "Interrupted"
        case "cancelled": return "Stopped"
        default: break
        }
        if task.isRunning {
            return task.worker_session_id == nil ? "Queued" : "Running"
        }
        return task.status.capitalized
    }

    private func statusLabel(_ plan: PlanChange) -> String {
        switch plan.status {
        case "draft": return "Draft"
        case "approved": return "Approved"
        case "active": return "Active"
        case "done": return "Done"
        case "archived": return "Archived"
        default: return plan.status.capitalized
        }
    }
}

// MARK: - Task detail

struct MakiTaskView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let goalID: String?

    private var goal: ResidentGoal? {
        guard let goalID else { return model.currentGoal }
        return model.goals.first { $0.id == goalID } ?? model.currentGoal
    }

    private var batch: ResidentBatch? {
        guard let goal else { return nil }
        return model.batches.first { $0.goal == goal.title }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            if let goal {
                MakiPageTitle(
                    title: goal.title,
                    detail: goal.detail ?? "A commitment Maki is carrying for you."
                )
                MakiTaskStateStrip(
                    label: taskStateLabel(goal),
                    running: taskRunning(goal),
                    started: MakiDate.relative(goal.created_at),
                    lastActivity: MakiDate.relative(goal.updated_at),
                    progress: taskProgress(goal),
                    steps: taskSteps(goal)
                )
                .padding(.vertical, 10)
                if goal.status != "active" {
                    Text(statusSentence(goal))
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xC8C8C8))
                        .fixedSize(horizontal: false, vertical: true)
                }

                HStack(spacing: 8) {
                    if goal.status == "active" || goal.status == "paused" {
                        Button(goal.status == "paused" ? "Resume" : "Pause") {
                            model.setGoalStatus(goal, status: goal.status == "paused" ? "active" : "paused")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        Button("Stop") {
                            model.setGoalStatus(goal, status: "cancelled")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .danger))
                    } else {
                        Button("Restart") {
                            model.setGoalStatus(goal, status: "active")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                    }
                    Button("View activity") { actions.go(.live) }
                        .buttonStyle(MakiButtonStyle())
                    Spacer(minLength: 0)
                }
                .padding(.vertical, 14)
                .disabled(model.changingGoal)

                if let error = model.goalActionError {
                    Text(error)
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .padding(.bottom, 8)
                }

                MakiDisclosure(title: "See progress details") {
                    VStack(spacing: 0) {
                        detailRow("Created", MakiDate.relative(goal.created_at) ?? "Unknown")
                        detailRow("Updated", MakiDate.relative(goal.updated_at) ?? "Unknown")
                        detailRow("Worker", goal.worker_status?.replacingOccurrences(of: "_", with: " ") ?? "Not started")
                        detailRow("Attempt", goal.attemptLabel ?? "None recorded")
                        detailRow(
                            "Batch",
                            batch.map { "\($0.done)/\($0.total) · \($0.status)" } ?? "No batch linked"
                        )
                    }
                }

                if goal.worker_response != nil || goal.worker_session_id != nil {
                    MakiDivider()
                    MakiPlainSection {
                        VStack(alignment: .leading, spacing: 7) {
                            HStack(spacing: 8) {
                                Text(resultLabel(goal))
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(MakiPalette.text)
                                Spacer(minLength: 6)
                                if let session = goal.worker_session_id {
                                    WorkerTranscriptButton(sessionID: session)
                                }
                            }
                            if hasWorkerText(goal), let response = goal.worker_response {
                                Text(verbatim: response)
                                    .font(.system(size: 12))
                                    .foregroundStyle(Color(hex: 0xBDBDBD))
                                    .lineLimit(8)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            } else if goal.workerIsActive {
                                MakiEmpty.line("The worker is still running. No result has been reported yet.")
                            } else {
                                MakiEmpty.line("This attempt ended without a written result.")
                            }
                            Text("Machina records this work as a text result and a worker session. No separate file artifact is attached to this task.")
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.tertiary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            } else {
                MakiPageTitle(title: "Work", detail: "No task is selected.")
                MakiEmpty.line("No active commitment.")
            }
        }
    }

    private func taskRunning(_ goal: ResidentGoal) -> Bool {
        guard goal.status == "active" else { return false }
        if goal.workerIsActive { return true }
        return batch?.status == "running"
    }

    /// Only a real, known batch fraction may draw a determinate bar. An
    /// interrupted or unknown attempt never gets an invented percentage.
    private func taskProgress(_ goal: ResidentGoal) -> Double? {
        guard taskRunning(goal), let batch, batch.total > 0 else { return nil }
        return min(1, max(0, Double(batch.done) / Double(batch.total)))
    }

    private func taskSteps(_ goal: ResidentGoal) -> (done: Int, total: Int)? {
        guard taskProgress(goal) != nil, let batch, batch.total > 0 else { return nil }
        return (batch.done, batch.total)
    }

    private func taskStateLabel(_ goal: ResidentGoal) -> String {
        if taskRunning(goal) { return "Running" }
        switch goal.worker_status {
        case "interrupted": return "Interrupted"
        case "error", "failed": return "Failed"
        case "cancelled": return "Stopped"
        case "complete": return "Complete"
        default: break
        }
        if goal.status == "active" {
            return goal.attemptLabel ?? "Not started"
        }
        return statusLabel(goal)
    }

    private func statusLabel(_ goal: ResidentGoal) -> String {
        if goal.status == "active" { return goal.attemptLabel ?? "In progress" }
        if goal.status == "paused" { return "Paused" }
        if goal.status == "done" { return "Completed" }
        if goal.status == "cancelled" { return "Stopped" }
        return goal.status.capitalized
    }

    private func statusSentence(_ goal: ResidentGoal) -> String {
        if goal.status == "paused" { return "Paused. The commitment can resume without touching Maki’s personal projects." }
        if goal.status == "done" { return "This commitment is complete." }
        if goal.status == "cancelled" { return "Work stopped. Any saved result stays available." }
        return goal.attemptLabel ?? "In progress."
    }

    private func hasWorkerText(_ goal: ResidentGoal) -> Bool {
        let text = (goal.worker_response ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return false }
        return !["cancelled", "interrupted", "error", "failed"].contains(text.lowercased())
    }

    private func resultLabel(_ goal: ResidentGoal) -> String {
        switch goal.worker_status {
        case "complete": return "Final worker result"
        case let status? where ResidentWorker.activeStatuses.contains(status):
            return "Worker in progress"
        case "interrupted", "cancelled", "error": return "Last saved worker result"
        default: return "Saved worker result"
        }
    }

    private func detailRow(_ title: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title)
                .foregroundStyle(MakiPalette.muted)
            Spacer(minLength: 12)
            Text(value)
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .multilineTextAlignment(.trailing)
        }
        .font(.system(size: 13))
        .padding(.vertical, 5)
    }
}

// MARK: - Task state strip

/// Honest task timing. A determinate bar appears only for a running batch with
/// a known total; interrupted or unknown attempts get the state strip and no
/// invented percentage. The pulsing dot is reserved for genuinely running work.
struct MakiTaskStateStrip: View {
    let label: String
    let running: Bool
    let started: String?
    let lastActivity: String?
    let progress: Double?
    let steps: (done: Int, total: Int)?

    @Environment(\.accessibilityReduceMotion) private var systemReduce
    @AppStorage("maki.reduceMotion") private var reducePreference = false

    private var reduced: Bool { systemReduce || reducePreference }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 7) {
                MakiDot(live: running, size: 5, breathing: running)
                Text(label)
                    .font(MakiType.label)
                    .foregroundStyle(running ? MakiPalette.text : MakiPalette.muted)
                    .lineLimit(1)
                Spacer(minLength: 8)
                if let steps {
                    Text("\(steps.done) of \(steps.total)")
                        .font(MakiType.caption)
                        .monospacedDigit()
                        .foregroundStyle(MakiPalette.muted)
                }
            }
            HStack(spacing: 6) {
                if let started {
                    Text("Started \(started)")
                }
                Text("→")
                if let lastActivity {
                    Text("Last activity \(lastActivity)")
                }
                Text("→")
                Text(label)
            }
            .font(MakiType.caption)
            .foregroundStyle(MakiPalette.tertiary)
            .lineLimit(1)
            .truncationMode(.tail)
            ZStack(alignment: .leading) {
                if let progress {
                    MakiProgress(value: progress, height: 4)
                } else {
                    Color.clear.frame(height: 4)
                }
            }
            .frame(height: 4)
        }
        .animation(reduced ? nil : MakiMotion.quick, value: label)
        .animation(reduced ? nil : MakiMotion.quick, value: progress)
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Live activity

struct MakiLiveView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let goalID: String?
    @AppStorage("maki.screenPreview") private var screenPreview = false

    private var goal: ResidentGoal? {
        guard let goalID else { return model.currentGoal }
        return model.goals.first { $0.id == goalID } ?? model.currentGoal
    }

    private var worker: ResidentWorker? {
        guard let goal else { return nil }
        if let session = goal.worker_session_id {
            return (model.status?.workers ?? []).first { $0.sessionId == session }
                ?? (model.status?.workers ?? []).first
        }
        return (model.status?.workers ?? []).first(where: \.isActive) ?? model.status?.workers?.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Live activity",
                detail: "The resident’s recorded execution, not a simulated browser."
            )
            HStack {
                MakiBadge(text: goal?.attemptLabel ?? goal?.status.capitalized ?? "Standing by")
                Spacer()
                Text(worker.map { "\($0.agent) · \($0.status.replacingOccurrences(of: "_", with: " "))" } ?? "Resident")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
            }

            if screenPreview, let data = model.lastScreenPreview, let image = NSImage(data: data) {
                Image(nsImage: image)
                    .resizable()
                    .scaledToFill()
                    .frame(height: 155)
                    .frame(maxWidth: .infinity)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .stroke(Color(hex: 0x414141), lineWidth: 1)
                    )
                    .padding(.vertical, 12)
            } else {
                MakiPlainSection {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(worker?.task.split(separator: "\n").first.map(String.init) ?? "No live worker is attached.")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        Text(worker?.response ?? "Maki has not recorded a live screen preview. Use the camera button to look at the screen.")
                            .font(.system(size: 12))
                            .foregroundStyle(Color(hex: 0xBDBDBD))
                            .lineLimit(5)
                        if let app = model.context["app"], !app.isEmpty {
                            Text("Current context · \(app)")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.muted)
                        }
                    }
                }
                .padding(.vertical, 12)
            }

            HStack(spacing: 8) {
                if let goal {
                    if goal.status == "active" || goal.status == "paused" {
                        Button(goal.status == "paused" ? "Resume task" : "Pause task") {
                            model.setGoalStatus(goal, status: goal.status == "paused" ? "active" : "paused")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        Button("Stop task") {
                            model.setGoalStatus(goal, status: "cancelled")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .danger))
                    } else {
                        Button("Restart task") {
                            model.setGoalStatus(goal, status: "active")
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                    }
                }
                Button("Look at screen") {
                    model.sendScreenshot()
                    actions.go(.chat)
                }
                .buttonStyle(MakiButtonStyle())
                .disabled(model.busy)
                Spacer()
            }
            .disabled(model.changingGoal)

            MakiDivider()
            Text("Recent activity")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(MakiPalette.text)
            let recent = recentActivity
            if recent.isEmpty {
                MakiEmpty.line("No recorded activity yet.")
            } else {
                VStack(alignment: .leading, spacing: 15) {
                    ForEach(Array(recent.prefix(6).enumerated()), id: \.offset) { _, item in
                        HStack(alignment: .top, spacing: 13) {
                            Text(item.time)
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.muted)
                                .frame(width: 58, alignment: .leading)
                            Text(item.text)
                                .font(.system(size: 13))
                                .foregroundStyle(Color(hex: 0xBDBDBD))
                                .fixedSize(horizontal: false, vertical: true)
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
                .padding(.top, 12)
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: recent.count)
            }
        }
        .onAppear {
            if model.connection == "live" { model.refreshGoals() }
        }
    }

    private var recentActivity: [(time: String, text: String)] {
        var rows: [(String, String)] = []
        if let response = worker?.response, !response.isEmpty {
            rows.append(("worker", response))
        }
        for handoff in (model.status?.handoffs ?? []).prefix(3) {
            let name = handoff.title ?? handoff.goal
            rows.append(("handoff", "\(handoff.label) · \(name) — \(handoff.summary)"))
        }
        for item in (model.status?.workers ?? []).prefix(3) {
            let task = item.task.split(separator: "\n").first.map(String.init) ?? "Worker"
            rows.append(("worker", "\(task) · \(item.status.replacingOccurrences(of: "_", with: " "))"))
        }
        for activity in model.status?.life?.recent ?? [] {
            let text = activity.observation.isEmpty
                ? activity.status.capitalized
                : activity.observation
            rows.append((MakiDate.relative(activity.finished_at ?? activity.started_at) ?? "", text))
        }
        for item in model.activity.prefix(4) {
            rows.append((MakiDate.relative(item.date), item.text))
        }
        return rows
    }
}

// MARK: - Approval

struct MakiApprovalView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let requestID: String?
    @State private var index = 0

    private var approval: ResidentApproval? {
        if model.approvals.indices.contains(index) { return model.approvals[index] }
        return model.approvals.first
    }

    private var state: MakiApprovalState {
        approval.map(MakiApprovalState.init) ?? .unknown
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Approval request",
                detail: "The exact action Machina is holding for your decision."
            )
            if model.approvals.count > 1 {
                HStack(spacing: 8) {
                    Button {
                        index = (index - 1 + model.approvals.count) % model.approvals.count
                    } label: {
                        MakiIcon(name: "chevron.left", size: 13)
                    }
                    .buttonStyle(MakiIconButtonStyle())
                    Text("\(min(index + 1, model.approvals.count)) of \(model.approvals.count)")
                        .font(MakiType.caption)
                        .monospacedDigit()
                        .foregroundStyle(MakiPalette.muted)
                    Button {
                        index = (index + 1) % model.approvals.count
                    } label: {
                        MakiIcon(name: "chevron.right", size: 13)
                    }
                    .buttonStyle(MakiIconButtonStyle())
                    Spacer()
                }
                .padding(.bottom, 8)
            }
            if let approval {
                approvalDetail(approval)
                if state.isPending {
                    if let error = model.approvalActionError {
                        Text(error)
                            .font(.system(size: 12))
                            .foregroundStyle(Color(hex: 0xD39A84))
                            .padding(.top, 10)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if model.resolvingApprovalID == approval.id {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text("Sending your decision to Machina…")
                                .font(.system(size: 12))
                                .foregroundStyle(MakiPalette.muted)
                        }
                        .padding(.vertical, 14)
                    } else {
                        HStack(spacing: 8) {
                            Button(allowLabel(approval)) {
                                actions.controller.resolveApproval(approval, verdict: "approved")
                            }
                            .buttonStyle(MakiButtonStyle(kind: .primary))
                            .disabled(!approval.canApprove || model.resolvingApprovalID != nil)
                            Button("Decline") {
                                actions.controller.resolveApproval(approval, verdict: "denied")
                            }
                            .buttonStyle(MakiButtonStyle(kind: .danger))
                            .disabled(model.resolvingApprovalID != nil)
                        }
                        .padding(.vertical, 14)
                    }
                    Text("Approving covers this exact digest once. Machina revalidates the request before acting and consumes it. This notch cannot approve a new or widened request.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    if let explanation = state.explanation {
                        Text(explanation)
                            .font(.system(size: 13))
                            .foregroundStyle(Color(hex: 0xD0D0D0))
                            .padding(.top, 12)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Button("Back to work") { actions.go(.work) }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .padding(.top, 12)
                    Text("No decision is sent from this state. If the work still needs an action, ask Machina for a new review.")
                        .font(.system(size: 12))
                        .foregroundStyle(MakiPalette.muted)
                        .padding(.top, 6)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                MakiEmpty.line("No request is waiting for a decision.")
                Text("Ordinary task work does not ask. An external send, command or app action stops here so you can review the exact request first.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 4)
            }
        }
        .onAppear {
            model.clearApprovalActionError()
            if let requestID,
               let match = model.approvals.firstIndex(where: { $0.request_id == requestID }) {
                index = match
            }
        }
        .onChange(of: model.approvals.map(\.request_id)) { _, _ in
            index = min(index, max(0, model.approvals.count - 1))
        }
    }

    private func approvalDetail(_ approval: ResidentApproval) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                Text(MakiApprovalText.line(approval))
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                Spacer(minLength: 8)
                MakiBadge(text: state.label, warn: state.isPending)
            }
            Text("Operation · \(approval.operation.replacingOccurrences(of: "_", with: " "))")
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(MakiPalette.muted)
            if !approval.target.isEmpty {
                Text("Target · \(approval.target)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(MakiPalette.muted)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let explanation = state.explanation {
                Text(explanation)
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.amberSoft)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Rectangle().fill(MakiPalette.line).frame(height: 1).padding(.vertical, 4)
            MakiApprovalReview(approval: approval)
            if let permission = approval.missingDesktopPermission {
                Text("This action also needs macOS \(permission.label) access. Grant it in Permissions & approvals, then approve again.")
                    .font(.system(size: 11))
                    .foregroundStyle(Color(hex: 0xD39A84))
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 2)
            }
            HStack(spacing: 10) {
                Text("Digest \(approval.digest.prefix(24))…")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(MakiPalette.tertiary)
                Spacer(minLength: 6)
                if let created = MakiDate.relative(approval.created_at) {
                    Text(created)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(MakiPalette.tertiary)
                }
            }
            .padding(.top, 2)
        }
        .padding(.vertical, 10)
    }

    private func allowLabel(_ approval: ResidentApproval) -> String {
        if let permission = approval.missingDesktopPermission {
            return "Enable \(permission.label)"
        }
        return "Approve once"
    }
}

// MARK: - Permissions and approvals

struct MakiPermissionsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    @StateObject private var access = MakiSystemAccess()
    @State private var revoking: Set<String> = []
    @State private var revokeFeedback: [String: String] = [:]

    private var approvals: [ResidentApproval] { model.approvals }
    private var grants: [ResidentGrant] { model.status?.grants ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Permissions & approvals",
                detail: "What this Mac allows, and the few actions that still need your decision."
            )

            authorityCard

            MakiDivider()
            HStack(spacing: 8) {
                MakiSectionLabel(
                    text: "macOS access",
                    trailing: "\(access.grantedCount) of \(MakiSystemAccess.Kind.allCases.count) granted"
                )
                Button("Refresh") { access.refresh() }
                    .buttonStyle(MakiButtonStyle(kind: .flat))
                    .font(.system(size: 11))
            }
            .padding(.bottom, 4)

            ForEach(Array(MakiSystemAccess.Kind.allCases.enumerated()), id: \.element) { index, kind in
                accessRow(kind)
                    .makiReveal(delay: Double(index) * 0.025)
            }

            HStack(spacing: 8) {
                Button("Open Privacy & Security") { access.openPrivacySettings() }
                    .buttonStyle(MakiButtonStyle())
                Button("Show app in Finder") { access.showAppInFinder() }
                    .buttonStyle(MakiButtonStyle())
                Spacer(minLength: 0)
            }
            .padding(.top, 12)

            Text("If Machina Notch is missing from a Privacy & Security list, use Show app in Finder and add the running bundle with +. macOS ties each permission to this exact app copy, so a rebuilt bundle can require granting it again.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 8)

            if access.status(.screenRecording) == .granted {
                Text("Screen Recording changes take effect after Machina Notch is relaunched.")
                    .font(.system(size: 11))
                    .foregroundStyle(MakiPalette.tertiary)
                    .padding(.top, 4)
            }

            MakiDivider()
            MakiSectionLabel(text: "Pending approvals", trailing: "\(approvals.count)")
            if let error = model.approvalActionError {
                Text(error)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xD39A84))
                    .padding(.vertical, 8)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if approvals.isEmpty {
                MakiEmpty.line("Nothing waiting. I only knock for an external send.")
            } else {
                ForEach(approvals) { approval in
                    approvalRow(approval)
                        .transition(
                            .scale(scale: 0.97)
                                .combined(with: .move(edge: .top))
                                .combined(with: .opacity)
                        )
                }
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: approvals.map(\.request_id))
            }

            MakiDivider()
            MakiSectionLabel(text: "Standing grants", trailing: "\(grants.count)")
            if grants.isEmpty {
                MakiEmpty.line("No standing grants. No long-lived keys — I’ll ask when I need one.")
            } else {
                ForEach(grants) { grant in
                    grantRow(grant)
                        .transition(
                            .scale(scale: 0.96)
                                .combined(with: .move(edge: .top))
                                .combined(with: .opacity)
                        )
                }
                .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: grants.map(\.id))
            }

            Text("Grants are durable scopes Machina issued to the resident. Revoking one affects future work; it does not undo completed actions.")
                .font(.system(size: 11))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 10)
        }
        .onAppear {
            access.refresh()
            model.clearApprovalActionError()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            access.refresh()
        }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(3))
                access.refresh()
            }
        }
    }

    private var authorityCard: some View {
        MakiPlainSection {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 8) {
                    MakiIcon(name: "checkmark.shield", size: 18)
                        .foregroundStyle(MakiPalette.text)
                    Text("How authority works")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(MakiPalette.text)
                    Spacer(minLength: 6)
                    if let mode = model.status?.profile.autonomyMode {
                        MakiBadge(text: mode == "full" ? "Full authority" : mode.capitalized)
                    }
                }
                Text(authorityExplanation)
                    .font(.system(size: 12))
                    .foregroundStyle(Color(hex: 0xC8C8C8))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.top, 2)
        .makiReveal()
    }

    private var authorityExplanation: String {
        let full = model.status?.profile.autonomyMode == "full"
        if full {
            return "Ordinary task work runs under full authority: reading, research, file edits, commands and app use do not ask. Maki pauses only for an irreversible external send — email, a message, or a form submission — so you can see the exact recipient and content first."
        }
        return "Machina reports \(model.status?.profile.autonomyMode ?? "unknown") autonomy for this resident, so Maki may ask before more kinds of work. Irreversible external sends — email, a message, or a form submission — always need your final confirmation."
    }

    private func accessRow(_ kind: MakiSystemAccess.Kind) -> some View {
        let status = access.status(kind)
        return VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(kind.title)
                    .font(.system(size: 14))
                    .foregroundStyle(MakiPalette.text)
                statusBadge(status)
                Spacer(minLength: 8)
                Button(primaryLabel(status)) {
                    if status == .notRequested {
                        access.request(kind)
                    } else {
                        access.openSettings(kind)
                    }
                }
                .buttonStyle(MakiButtonStyle(kind: status.isGranted ? .secondary : .primary))
            }
            Text(kind.detail)
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Text(statusDetail(kind, status))
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(MakiPalette.tertiary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                if status != .notRequested {
                    Button("Open Settings") { access.openSettings(kind) }
                        .buttonStyle(MakiButtonStyle(kind: .flat))
                        .font(.system(size: 11))
                }
            }
        }
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            Rectangle().fill(Color(hex: 0x2D2D2D)).frame(height: 1)
        }
        .animation(MakiMotion.reduced ? nil : MakiMotion.spring, value: status)
    }

    private func statusBadge(_ status: MakiSystemAccess.Status) -> some View {
        Text(status.label)
            .font(.system(size: 10, weight: .medium, design: .monospaced))
            .foregroundStyle(statusColor(status))
            .padding(.horizontal, 7)
            .frame(height: 19)
            .overlay(
                Capsule().stroke(statusColor(status).opacity(0.55), lineWidth: 1)
            )
            .fixedSize()
            .id(status)
            .transition(.scale(scale: 0.86).combined(with: .opacity))
    }

    private func statusColor(_ status: MakiSystemAccess.Status) -> Color {
        switch status {
        case .granted: return MakiPalette.text
        case .denied, .restricted: return Color(hex: 0xD39A84)
        case .notRequested: return MakiPalette.muted
        case .unknown: return MakiPalette.tertiary
        }
    }

    private func statusDetail(_ kind: MakiSystemAccess.Kind, _ status: MakiSystemAccess.Status) -> String {
        switch status {
        case .granted:
            return "macOS reports full access."
        case .denied:
            return "macOS reports this permission is off."
        case .restricted:
            return "macOS or a device policy restricts this permission."
        case .notRequested:
            return "macOS has not prompted for this yet."
        case .unknown:
            return "Status unavailable."
        }
    }

    private func primaryLabel(_ status: MakiSystemAccess.Status) -> String {
        switch status {
        case .granted: return "Settings"
        case .notRequested: return "Request access"
        default: return "Open Settings"
        }
    }

    private func approvalRow(_ approval: ResidentApproval) -> some View {
        let state = MakiApprovalState(approval)
        return MakiPlainSection {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(MakiApprovalText.title(approval))
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        Text("Operation · \(approval.operation.replacingOccurrences(of: "_", with: " "))")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(MakiPalette.muted)
                    }
                    Spacer(minLength: 6)
                    MakiBadge(text: state.label, warn: state.isPending)
                }
                if let explanation = state.explanation {
                    Text(explanation)
                        .font(.system(size: 11))
                        .foregroundStyle(state.isPending ? MakiPalette.muted : MakiPalette.amberSoft)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !approval.target.isEmpty {
                    Text("Target · \(approval.target)")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.muted)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Rectangle().fill(MakiPalette.line).frame(height: 1).padding(.vertical, 3)
                MakiApprovalReview(approval: approval)
                if let permission = approval.missingDesktopPermission {
                    Text("Also needs macOS \(permission.label) access. Use the access section above first.")
                        .font(.system(size: 11))
                        .foregroundStyle(Color(hex: 0xD39A84))
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Button(model.resolvingApprovalID == approval.id ? "Sending…" : allowLabel(approval)) {
                        actions.controller.resolveApproval(approval, verdict: "approved")
                    }
                    .buttonStyle(MakiButtonStyle(kind: .primary))
                    .disabled(!state.isPending || !approval.canApprove || model.resolvingApprovalID != nil)
                    Button("Decline") {
                        actions.controller.resolveApproval(approval, verdict: "denied")
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    .disabled(!state.isPending || model.resolvingApprovalID != nil)
                    Spacer(minLength: 4)
                    Text(MakiDate.relative(approval.created_at) ?? "Waiting")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(MakiPalette.tertiary)
                }
                .padding(.top, 2)
            }
        }
        .padding(.top, 8)
    }

    private func allowLabel(_ approval: ResidentApproval) -> String {
        if let permission = approval.missingDesktopPermission {
            return "Enable \(permission.label)"
        }
        return "Approve once"
    }

    private func grantRow(_ grant: ResidentGrant) -> some View {
        MakiPlainSection {
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .top, spacing: 8) {
                    Text(grant.reason.isEmpty ? "Resident grant" : grant.reason)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MakiPalette.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 6)
                    Button(revoking.contains(grant.id) ? "Revoking…" : "Revoke") {
                        revoke(grant)
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    .disabled(revoking.contains(grant.id))
                }
                if let operations = grant.scope?.operations, !operations.isEmpty {
                    Text("Operations · \(operations.joined(separator: ", "))")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let targets = grant.scope?.targets, !targets.isEmpty {
                    Text("Targets · \(targets.joined(separator: ", "))")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.muted)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if grant.scope?.workers == true {
                    Text("Includes delegated workers")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.tertiary)
                }
                HStack(spacing: 10) {
                    if let limit = grant.maxActions {
                        Text("\(max(0, limit - grant.actionsUsed)) of \(limit) actions left")
                            .font(MakiType.caption)
                            .monospacedDigit()
                            .foregroundStyle(MakiPalette.tertiary)
                    }
                    if let expiry = expiryLabel(grant.expiresAt) {
                        Text(expiry)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(MakiPalette.tertiary)
                    }
                    Spacer(minLength: 0)
                }
                if let feedback = revokeFeedback[grant.id] {
                    Text(feedback)
                        .font(.system(size: 11))
                        .foregroundStyle(feedback.hasPrefix("Revoked") ? MakiPalette.text : Color(hex: 0xD39A84))
                }
            }
        }
        .padding(.top, 8)
    }

    private func revoke(_ grant: ResidentGrant) {
        guard revoking.insert(grant.id).inserted else { return }
        revokeFeedback[grant.id] = nil
        Task { @MainActor in
            defer { revoking.remove(grant.id) }
            do {
                let revoked = try await model.revokeGrant(grant.id)
                revokeFeedback[grant.id] = revoked ? "Revoked." : "This grant was already inactive."
            } catch {
                revokeFeedback[grant.id] = "Could not revoke this grant. Try again."
            }
        }
    }

    private func expiryLabel(_ value: String?) -> String? {
        guard let date = MakiDate.parse(value) else { return nil }
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        let when = formatter.string(from: date)
        return date <= Date() ? "Expired \(when)" : "Expires \(when)"
    }
}

// MARK: - Inspector

struct MakiInspectorView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    private var life: ResidentLife? { model.status?.life }
    private var daemon: ResidentDaemon? { model.status?.daemon }
    private var selfModel: ResidentSelf? { model.residentSelf }
    private var reflection: ResidentSelf.Reflection? { selfModel?.reflection }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Research inspector",
                detail: "Recorded scheduler, budget and self-model signals from the resident gateway."
            )

            MakiPlainSection {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("Resident state")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        Spacer()
                        MakiBadge(text: model.status?.profile.paused == true ? "Suspended" : model.makiMood.rawValue)
                    }
                    if let selfModel {
                        inspectorLine("Authority", (model.status?.profile.autonomyMode ?? "unknown").capitalized)
                        inspectorLine("Model version", selfModel.version.map(String.init) ?? "Unavailable")
                        if let role = selfModel.identity?.role, !role.isEmpty {
                            inspectorLine("Recorded role", role)
                        }
                        if let values = selfModel.identity?.values, !values.isEmpty {
                            inspectorLine("Recorded values", values.joined(separator: ", "))
                        }
                        inspectorLine("Self-model updated", MakiDate.relative(selfModel.updatedAt) ?? "Unavailable")
                        let motivations = (selfModel.motivation ?? [:]).keys.sorted()
                        if motivations.isEmpty {
                            MakiEmpty.line("No motivation values recorded.")
                        } else {
                            ForEach(motivations, id: \.self) { key in
                                metric(key, selfModel.motivation?[key] ?? 0)
                            }
                        }
                    } else {
                        MakiEmpty.line("The resident has not returned a self-model yet.")
                    }
                }
            }

            MakiDivider()
            sectionTitle("Scheduler")
            MakiPlainSection {
                VStack(alignment: .leading, spacing: 8) {
                    if let daemon {
                        inspectorLine("Heartbeat", daemon.running ? "Running" : "Not running")
                        inspectorLine("Cadence", daemon.intervalSeconds.map { "Every \($0)s" } ?? "Unavailable")
                        inspectorLine("Last tick", MakiDate.relative(daemon.lastTick) ?? "Unavailable")
                        inspectorLine(
                            "Next heartbeat",
                            model.nextHeartbeat.map(MakiDate.relative) ?? "Unavailable"
                        )
                        if let error = daemon.lastError, !error.isEmpty {
                            inspectorLine("Last error", error)
                        }
                    } else {
                        MakiEmpty.line("The heartbeat is not reported by this gateway.")
                    }
                    if let life {
                        inspectorLine("Personal activity", life.state.capitalized)
                        inspectorLine(
                            "Personal cadence",
                            life.intervalSeconds.map { "Every \($0)s" } ?? "Unavailable"
                        )
                        inspectorLine("Next personal cycle", MakiDate.relative(life.nextAt) ?? "Unavailable")
                        if let reason = life.reason, !reason.isEmpty {
                            inspectorLine("Reason", reason)
                        }
                    } else {
                        MakiEmpty.line("Personal activity is unavailable.")
                    }
                    if let reflection {
                        inspectorLine("Reflection due", selfModel?.reflectionDue == true ? "Yes" : "No")
                        inspectorLine("Next reflection", MakiDate.relative(reflection.nextReflectionAt) ?? "Unavailable")
                        if let summary = reflection.lastSummary, !summary.isEmpty {
                            inspectorLine("Last reflection", summary)
                        }
                    } else {
                        MakiEmpty.line("No reflection cadence has been recorded.")
                    }
                }
            }

            MakiDivider()
            sectionTitle("Budget")
            MakiPlainSection {
                VStack(alignment: .leading, spacing: 8) {
                    if let life {
                        inspectorLine("Daily tokens", formattedTokens(life.dailyTokens))
                        inspectorLine("Daily spend limit", dollars(life.dailyCostMicros))
                        inspectorLine("Personal storage", formattedBytes(life.storageBytes))
                    } else {
                        MakiEmpty.line("Budget data is unavailable while personal status is missing.")
                    }
                    inspectorLine("Standing grants", "\(model.status?.grants.count ?? 0)")
                    inspectorLine("Core memories", "\(model.status?.coreMemoryCount ?? 0)")
                }
            }

            MakiDivider()
            sectionTitle("Recent transitions")
            let recent = Array(model.activity.prefix(4))
            if recent.isEmpty {
                MakiEmpty.line("No recent local transitions.")
            } else {
                VStack(alignment: .leading, spacing: 11) {
                    ForEach(Array(recent.enumerated()), id: \.offset) { _, item in
                        HStack(alignment: .top, spacing: 12) {
                            Text(MakiDate.relative(item.date))
                                .font(.system(size: 11))
                                .foregroundStyle(MakiPalette.muted)
                                .frame(width: 62, alignment: .leading)
                            Text(item.text)
                                .font(.system(size: 12))
                                .foregroundStyle(Color(hex: 0xBDBDBD))
                        }
                    }
                }
                .padding(.top, 10)
            }
            Text("These are recorded gateway values, not measurements of consciousness or sentience.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .padding(.top, 14)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func sectionTitle(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 15, weight: .semibold))
            .foregroundStyle(MakiPalette.text)
    }

    private func inspectorLine(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .frame(width: 116, alignment: .leading)
            Text(value)
                .font(.system(size: 12))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func metric(_ title: String, _ value: Double) -> some View {
        VStack(spacing: 5) {
            HStack {
                Text(title.replacingOccurrences(of: "_", with: " ").capitalized)
                    .font(.system(size: 13))
                    .foregroundStyle(Color(hex: 0xD7D7D7))
                Spacer()
                Text(String(format: "%.2f", value))
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(MakiPalette.muted)
            }
            MakiProgress(value: value)
        }
    }

    private func formattedTokens(_ value: Int?) -> String {
        guard let value else { return "Unavailable" }
        return NumberFormatter.localizedString(from: NSNumber(value: value), number: .decimal)
    }

    private func dollars(_ micros: Int?) -> String {
        guard let micros else { return "Unavailable" }
        return String(format: "$%.2f", Double(micros) / 1_000_000)
    }

    private func formattedBytes(_ value: Int?) -> String {
        guard let value else { return "Unavailable" }
        return ByteCountFormatter.string(fromByteCount: Int64(value), countStyle: .file)
    }
}
