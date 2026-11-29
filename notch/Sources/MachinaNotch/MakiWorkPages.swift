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
                            Button("Review approval") { actions.reviewApproval(approval.id) }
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
            }
            .padding(.bottom, 12)

            if filtered.isEmpty {
                MakiEmpty.line(
                    filter == .active ? "No active commitments. Give me something to carry." : "Nothing in this part of the workbench yet."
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
    @State private var index = 0

    private var approval: ResidentApproval? {
        if model.approvals.indices.contains(index) { return model.approvals[index] }
        return model.approvals.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MakiBackButton(action: actions.back)
            MakiPageTitle(
                title: "Approval request",
                detail: "Maki pauses only for an external send it cannot take back."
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
                        .font(.system(size: 11, design: .monospaced))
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
                approvalCard(approval)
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
                Text("Approving covers this exact preview once. Machina revalidates it and consumes the approval. Ordinary task work runs under full authority and does not ask.")
                    .font(.system(size: 12))
                    .foregroundStyle(MakiPalette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                MakiEmpty.line("No approval is waiting.")
                Text("Ordinary task work runs without asking. Only an email, message or form submission pauses here.")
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

    private func approvalCard(_ approval: ResidentApproval) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top) {
                Text(MakiApprovalText.line(approval))
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MakiPalette.text)
                Spacer(minLength: 8)
                MakiBadge(text: "Awaiting approval", warn: true)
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
            Rectangle().fill(MakiPalette.line).frame(height: 1).padding(.vertical, 4)
            MakiApprovalReview(approval: approval)
            if let permission = approval.missingDesktopPermission {
                Text("This action also needs macOS \(permission.label) access. Grant it in Permissions & approvals, then approve again.")
                    .font(.system(size: 11))
                    .foregroundStyle(Color(hex: 0xD39A84))
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 2)
            }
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
        .makiReveal(delay: 0.02)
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
        MakiCard {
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
        case .granted: return MakiPalette.sageBright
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
        MakiCard {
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
                    MakiBadge(text: "Awaiting approval", warn: true)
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
                    .disabled(!approval.canApprove || model.resolvingApprovalID != nil)
                    Button("Decline") {
                        actions.controller.resolveApproval(approval, verdict: "denied")
                    }
                    .buttonStyle(MakiButtonStyle(kind: .danger))
                    .disabled(model.resolvingApprovalID != nil)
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
        MakiCard {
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
                            .font(.system(size: 11, design: .monospaced))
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
                        .foregroundStyle(feedback.hasPrefix("Revoked") ? MakiPalette.sage : Color(hex: 0xD39A84))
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
