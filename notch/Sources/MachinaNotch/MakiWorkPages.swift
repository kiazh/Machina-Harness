import AppKit
import SwiftUI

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

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiPageTitle(title: "Work", detail: "Things you’ve asked me to take care of.")

            if let approval = model.approvals.first {
                MakiCard {
                    HStack(alignment: .top, spacing: 10) {
                        MakiIcon(name: "shield", size: 20)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(MakiApprovalText.title(approval))
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(MakiPalette.text)
                            Text(MakiApprovalText.summary(approval))
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.muted)
                                .lineLimit(2)
                            Button("Review request") { actions.reviewApproval(approval.id) }
                                .buttonStyle(MakiButtonStyle(kind: .primary))
                                .padding(.top, 6)
                        }
                        Spacer(minLength: 4)
                    }
                }
                .padding(.bottom, 12)
            }

            HStack(spacing: 8) {
                ForEach(Filter.allCases, id: \.self) { item in
                    Button(item.label) { filter = item }
                        .buttonStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(filter == item ? Color(hex: 0x111111) : Color(hex: 0xBBBBBB))
                        .padding(.horizontal, 11)
                        .frame(height: 28)
                        .background(
                            Capsule()
                                .fill(filter == item ? MakiPalette.accent : .clear)
                        )
                        .overlay(
                            Capsule()
                                .stroke(filter == item ? .clear : Color(hex: 0x393939), lineWidth: 1)
                        )
                }
                Spacer(minLength: 0)
            }
            .padding(.bottom, 12)

            if filtered.isEmpty {
                MakiEmpty.line(
                    filter == .active ? "No active commitments." : "Nothing in this part of the workbench."
                )
            } else {
                ForEach(filtered) { goal in
                    MakiEntry(
                        title: goal.title,
                        description: goal.detail ?? (goal.attemptLabel ?? goal.status.capitalized),
                        badge: statusLabel(goal),
                        badgeWarn: goal.status == "paused",
                        action: { actions.openGoal(goal.id) }
                    )
                }
            }

            MakiDivider()
            Text("Maki’s personal projects are separate. Pausing a commitment does not suspend his personal activity.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func statusLabel(_ goal: ResidentGoal) -> String {
        if goal.status == "paused" { return "Paused" }
        if goal.status == "done" { return "Completed" }
        if goal.status == "cancelled" { return "Stopped" }
        return goal.attemptLabel ?? "In progress"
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
                HStack {
                    MakiBadge(text: statusLabel(goal), warn: goal.status == "paused")
                    Spacer()
                    if let created = MakiDate.relative(goal.created_at) {
                        Text("Started \(created)")
                            .font(.system(size: 12))
                            .foregroundStyle(MakiPalette.muted)
                    }
                }
                MakiProgress(value: batch.flatMap { item in
                    item.total > 0 ? Double(item.done) / Double(item.total) : nil
                })
                .padding(.vertical, 10)
                Text(statusSentence(goal))
                    .font(.system(size: 13))
                    .foregroundStyle(Color(hex: 0xBDBDBD))
                    .fixedSize(horizontal: false, vertical: true)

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

                DisclosureGroup("See progress details") {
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
                    .padding(.top, 8)
                }
                .font(.system(size: 13))
                .foregroundStyle(Color(hex: 0xDDDDDD))
                .tint(MakiPalette.muted)

                if let response = goal.worker_response, !response.isEmpty {
                    MakiDivider()
                    MakiCard {
                        VStack(alignment: .leading, spacing: 5) {
                            Text("Saved worker result")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(MakiPalette.text)
                            Text(response)
                                .font(.system(size: 12))
                                .foregroundStyle(Color(hex: 0xBDBDBD))
                                .lineLimit(6)
                                .textSelection(.enabled)
                        }
                    }
                }
            } else {
                MakiPageTitle(title: "Work", detail: "No task is selected.")
                MakiEmpty.line("No active commitment.")
            }
        }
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
        return (model.status?.workers ?? []).first(where: {
            ["running", "queued", "pending", "waiting_approval"].contains($0.status)
        }) ?? model.status?.workers?.first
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
                MakiCard {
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
                    }
                }
                .padding(.top, 12)
            }
        }
        .onAppear {
            if model.connection == "live" { model.refreshGoals() }
        }
    }

    private var recentActivity: [(time: String, text: String)] {
        var rows: [(String, String)] = []
        for activity in model.status?.life?.recent ?? [] {
            let text = activity.observation.isEmpty
                ? activity.status.capitalized
                : activity.observation
            rows.append((MakiDate.relative(activity.finished_at ?? activity.started_at) ?? "", text))
        }
        for item in model.activity.prefix(4) {
            rows.append((MakiDate.relative(item.date), item.text))
        }
        if let response = worker?.response, !response.isEmpty {
            rows.insert(("worker", response), at: 0)
        }
        return rows
    }
}

// MARK: - Approval

struct MakiApprovalView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions
    let requestID: String?
    @State private var verdict: String?
    @State private var index = 0

    private var approval: ResidentApproval? {
        model.approvals.indices.contains(index) ? model.approvals[index] : model.approvals.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Permission request",
                detail: "Maki is waiting before taking an external action."
            )
            if model.approvals.count > 1 {
                HStack(spacing: 8) {
                    Button {
                        verdict = nil
                        index = (index - 1 + model.approvals.count) % model.approvals.count
                    } label: {
                        MakiIcon(name: "chevron.left", size: 13)
                    }
                    .buttonStyle(MakiIconButtonStyle())
                    Text("\(min(index + 1, model.approvals.count)) of \(model.approvals.count)")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MakiPalette.muted)
                    Button {
                        verdict = nil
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
                approvalCard(approval)
                if let verdict {
                    Text("Decision saved: \(verdict).")
                        .font(.system(size: 13))
                        .foregroundStyle(MakiPalette.sageBright)
                        .padding(.top, 12)
                    Button("Back to work") { actions.go(.work) }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .padding(.top, 8)
                } else {
                    HStack(spacing: 8) {
                        Button(allowLabel(approval)) {
                            actions.controller.resolveApproval(approval, verdict: "approved")
                            verdict = "approved once"
                        }
                        .buttonStyle(MakiButtonStyle(kind: .primary))
                        .disabled(!approval.canApprove)
                        Button("Decline") {
                            actions.controller.resolveApproval(approval, verdict: "denied")
                            verdict = "declined"
                        }
                        .buttonStyle(MakiButtonStyle(kind: .danger))
                    }
                    .padding(.vertical, 14)
                }
                Text("Approving this preview does not send anything by itself. Machina revalidates the reviewed action and consumes the approval once.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                MakiEmpty.line("No approval is waiting.")
            }
        }
        .onAppear {
            if let requestID,
               let match = model.approvals.firstIndex(where: { $0.request_id == requestID }) {
                index = match
            }
        }
        .onChange(of: model.approvals.map(\.request_id)) { _, _ in
            index = min(index, max(0, model.approvals.count - 1))
        }
    }

    private func approvalCard(_ approval: ResidentApproval) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top) {
                Text(MakiApprovalText.line(approval))
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                Spacer(minLength: 8)
                MakiBadge(text: approval.status == "pending" ? "Awaiting approval" : approval.status, warn: true)
            }
            Text("Operation · \(approval.operation.replacingOccurrences(of: "_", with: " "))")
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(MakiPalette.muted)
            if !approval.target.isEmpty {
                Text("Target · \(approval.target)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(MakiPalette.muted)
                    .textSelection(.enabled)
            }
            Rectangle().fill(MakiPalette.line).frame(height: 1).padding(.vertical, 4)
            reviewedContent(approval)
            Text("Digest \(approval.digest.prefix(20))…")
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(MakiPalette.tertiary)
                .padding(.top, 2)
        }
        .padding(13)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(MakiPalette.raised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(Color(hex: 0x303030), lineWidth: 1)
        )
    }

    @ViewBuilder
    private func reviewedContent(_ approval: ResidentApproval) -> some View {
        if let target = approval.desktopTarget {
            VStack(alignment: .leading, spacing: 4) {
                Text("App · \(target.app)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(MakiPalette.muted)
                if let press = target.press {
                    Text(press)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MakiPalette.text)
                }
                ForEach(Array((target.steps ?? []).enumerated()), id: \.offset) { _, step in
                    Text(step.summary)
                        .font(.system(size: 13))
                        .foregroundStyle(Color(hex: 0xD7D7D7))
                }
            }
        } else if let command = approval.command, !command.isEmpty {
            Text(command)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .textSelection(.enabled)
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x181818)))
        } else if let fields = reviewedFields(approval), !fields.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(fields, id: \.0) { key, value in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(key.uppercased())
                            .font(.system(size: 10, design: .monospaced))
                            .tracking(0.8)
                            .foregroundStyle(MakiPalette.muted)
                        Text(value)
                            .font(.system(size: 13))
                            .foregroundStyle(Color(hex: 0xE0E0E0))
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        } else if let preview = approval.previewText, !preview.isEmpty {
            Text(preview)
                .font(.system(size: 12))
                .foregroundStyle(Color(hex: 0xD7D7D7))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            Text("No additional reviewed content was attached to this request.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
        }

        if let diff = approval.diffText, !diff.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(Array(diff.split(separator: "\n", omittingEmptySubsequences: false).prefix(10).enumerated()), id: \.offset) { _, line in
                    Text(String(line))
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(line.hasPrefix("+")
                            ? MakiPalette.sageBright
                            : line.hasPrefix("-") ? Color(hex: 0xD39A84) : MakiPalette.muted)
                        .lineLimit(1)
                }
            }
            .padding(9)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0x181818)))
        }
    }

    private func reviewedFields(_ approval: ResidentApproval) -> [(String, String)]? {
        guard let preview = approval.previewText,
              let data = preview.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        let wanted = [
            ("recipient", ["recipient", "to", "email", "to_email"]),
            ("subject", ["subject"]),
            ("body", ["body", "message", "content", "text"]),
        ]
        var rows: [(String, String)] = []
        for (label, keys) in wanted {
            for key in keys {
                if let value = object[key] as? String, !value.isEmpty {
                    rows.append((label, value))
                    break
                }
            }
        }
        return rows
    }

    private func allowLabel(_ approval: ResidentApproval) -> String {
        if let permission = approval.missingDesktopPermission {
            return "Enable \(permission.label)"
        }
        return "Approve once"
    }
}

// MARK: - Permissions

struct MakiPermissionsView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Permissions",
                detail: "Review the boundaries of Maki’s access."
            )

            MakiCard {
                VStack(spacing: 0) {
                    permissionRow("Personal workspace", value: model.status?.life?.workspace ?? "Unavailable")
                    permissionRow("Autonomy", value: model.status?.profile.autonomyMode ?? "Unknown")
                    permissionRow("Screen Recording", value: ScreenCapture.isAuthorized ? "Allowed" : "Not granted")
                    permissionRow("Accessibility", value: FocusedControl.isAuthorized ? "Allowed" : "Not granted")
                    permissionRow("Autonomy grants", value: "\(model.status?.grants.count ?? 0) active")
                }
            }

            HStack(spacing: 8) {
                if !ScreenCapture.isAuthorized {
                    Button("Allow Screen Recording") { ScreenCapture.requestPermission() }
                        .buttonStyle(MakiButtonStyle())
                }
                if !FocusedControl.isAuthorized {
                    Button("Allow Accessibility") { FocusedControl.requestPermission() }
                        .buttonStyle(MakiButtonStyle())
                }
            }
            .padding(.top, 12)

            MakiDivider()
            MakiSectionLabel(text: "Granted access", trailing: "\(model.status?.grants.count ?? 0)")
            let grants = model.status?.grants ?? []
            if grants.isEmpty {
                MakiEmpty.line("No standing access.")
            } else {
                ForEach(grants) { grant in
                    MakiCard {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(alignment: .top) {
                                Text(grant.reason.isEmpty ? "Resident grant" : grant.reason)
                                    .font(.system(size: 13, weight: .medium))
                                    .foregroundStyle(MakiPalette.text)
                                Spacer(minLength: 6)
                                Button("Revoke") {
                                    Task { _ = try? await model.revokeGrant(grant.id) }
                                }
                                .buttonStyle(MakiButtonStyle())
                            }
                            if let operations = grant.scope?.operations, !operations.isEmpty {
                                Text(operations.joined(separator: ", "))
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundStyle(MakiPalette.muted)
                                    .lineLimit(2)
                            }
                            if let limit = grant.maxActions {
                                Text("\(max(0, limit - grant.actionsUsed)) actions remaining")
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundStyle(MakiPalette.tertiary)
                            }
                        }
                    }
                    .padding(.top, 8)
                }
            }

            if let approval = model.approvals.first {
                MakiDivider()
                MakiEntry(
                    title: "External action request",
                    description: MakiApprovalText.summary(approval),
                    badge: "Awaiting approval",
                    badgeWarn: true,
                    action: { actions.reviewApproval(approval.id) }
                )
            }
        }
    }

    private func permissionRow(_ title: String, value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(title)
                .font(.system(size: 13))
                .foregroundStyle(Color(hex: 0xD7D7D7))
            Spacer(minLength: 8)
            Text(value)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(MakiPalette.muted)
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .padding(.vertical, 11)
        .overlay(alignment: .bottom) {
            Rectangle().fill(Color(hex: 0x2D2D2D)).frame(height: 1)
        }
    }
}

// MARK: - Inspector

struct MakiInspectorView: View {
    @ObservedObject var model: NotchModel
    let actions: MakiActions

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Research inspector",
                detail: "A technical view of Maki’s recorded self-model and activity."
            )
            MakiCard {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("Resident state")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MakiPalette.text)
                        Spacer()
                        MakiBadge(text: model.status?.profile.paused == true ? "Suspended" : model.makiMood.rawValue)
                    }
                    if let selfModel = model.residentSelf {
                        let motivation = selfModel.motivation ?? [:]
                        if motivation.isEmpty {
                            MakiEmpty.line("No motivation values recorded.")
                        } else {
                            ForEach(["curiosity", "creativity", "continuity", "reflection"], id: \.self) { key in
                                if let value = motivation[key] {
                                    metric(key, value)
                                }
                            }
                        }
                        if selfModel.reflectionDue == true {
                            Text("Reflection is due under the recorded cadence.")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(MakiPalette.sage)
                                .padding(.top, 6)
                        }
                    } else {
                        MakiEmpty.line("The resident has not returned a self-model yet.")
                    }
                }
            }
            MakiDivider()
            Text("Recent transitions")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(MakiPalette.text)
            let recent = model.activity.prefix(4)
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
            Text("These values are recorded signals, not measurements of consciousness or sentience.")
                .font(.system(size: 12))
                .foregroundStyle(MakiPalette.muted)
                .padding(.top, 14)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func metric(_ title: String, _ value: Double) -> some View {
        VStack(spacing: 5) {
            HStack {
                Text(title.capitalized)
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
}
