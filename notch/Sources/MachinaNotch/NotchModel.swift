import AppKit
import Foundation
import SwiftUI

/// A transient notification that drops below the notch. Completion and
/// attention banners are silent data; the view decides whether to show them.
struct NotchBanner: Identifiable, Equatable {
    enum Style: Equatable {
        case done
        case attention
    }

    let id = UUID()
    let style: Style
    let title: String
    let message: String
}

@MainActor
final class NotchModel: ObservableObject {
    @Published var expanded = false
    @Published var metrics = IslandMetrics()
    @Published var status: ResidentStatus?
    private var questionRevision = 0
    @Published var approvals: [ResidentApproval] = []
    @Published var messages: [ChatLine] = []
    @Published var mascot: MascotState = .idle
    @Published var connection = "demo"
    @Published var draft = ""
    @Published var busy = false
    @Published var muted = SoundPlayer.shared.muted
    @Published var listening = false
    @Published var composerFocused = false
    @Published var turnStartedAt: Date?
    @Published var lastTurnDuration: TimeInterval?
    @Published var banner: NotchBanner?
    @Published private(set) var activityNoticesEnabled = false
    @Published private(set) var activityNoticesDenied = false
    @Published var goals: [ResidentGoal] = []
    @Published var batches: [ResidentBatch] = []
    @Published var context: [String: String] = [:]
    @Published var contextAt: Date?
    @Published var lastLookAt: Date?
    @Published var activity: [ActivityItem] = []
    /// Bumped by the controller when a click (not a hover) opens the island.
    @Published var focusComposerTick = 0

    struct ChatLine: Identifiable {
        let id = UUID()
        let text: String
        let fromUser: Bool
    }

    struct ActivityItem: Identifiable {
        enum Kind: Equatable {
            case message
            case approval
            case goal
            case screen
            case system
        }

        let id = UUID()
        let kind: Kind
        let text: String
        let date: Date
    }

    private let gateway = GatewayClient()
    private let activityNotices = ActivityNotices()
    private var timer: Timer?
    private var refreshing = false
    private var approvalRevision = 0
    private var contextTimer: Timer?
    private var lastReportedContext: [String: String] = [:]
    private var reportingContext = false
    private var goalsTimer: Timer?
    private var bannerWorkItem: DispatchWorkItem?
    private var knownApprovalIDs: Set<String> = []
    private var hasLoadedApprovals = false
    private static let isoFormatter = ISO8601DateFormatter()

    // MARK: - Polling

    func start() {
        GatewayLauncher.shared.ensureRunning()
        guard timer == nil else {
            refresh()
            return
        }
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
        contextTimer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.sendContext() }
        }
        goalsTimer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refreshGoals() }
        }
        sendContext()
        refreshGoals()
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        contextTimer?.invalidate()
        contextTimer = nil
        goalsTimer?.invalidate()
        goalsTimer = nil
    }

    private func sendContext() {
        guard connection == "live", !reportingContext else { return }
        let snapshot = ContextSensor.snapshot()
        guard !snapshot.isEmpty, snapshot["bundle"] != Bundle.main.bundleIdentifier,
              snapshot != lastReportedContext else { return }
        if context != snapshot { updateContext(snapshot) }
        reportingContext = true
        Task { @MainActor in
            defer { reportingContext = false }
            if (try? await gateway.context(snapshot)) != nil {
                lastReportedContext = snapshot
            }
        }
    }

    private func updateContext(_ snapshot: [String: String]) {
        // When the island is key, the frontmost app is Maki itself. Keep the
        // last real work context instead of showing our own window.
        let bundle = Bundle.main.bundleIdentifier ?? ""
        if let appBundle = snapshot["bundle"], !bundle.isEmpty, appBundle == bundle {
            return
        }
        if let app = snapshot["app"], app == "Machina Notch" {
            return
        }
        context = snapshot
        contextAt = Date()
    }

    func refreshGoals() {
        guard connection == "live" else { return }
        Task { @MainActor in
            async let goalList = try? gateway.goals()
            async let batchList = try? gateway.batches()
            if let newGoals = await goalList { self.goals = newGoals }
            if let newBatches = await batchList { self.batches = newBatches }
        }
    }

    // MARK: - Goals and dashboard state

    var currentGoal: ResidentGoal? {
        goals.first { $0.status == "active" }
    }

    var activeBatch: ResidentBatch? {
        let terminal = ["done", "cancelled", "failed"]
        return batches.first { !terminal.contains($0.status) }
    }

    var nextHeartbeat: Date? {
        guard let daemon = status?.daemon,
              let tick = daemon.lastTick,
              let last = Self.isoFormatter.date(from: tick)
        else { return nil }
        return last.addingTimeInterval(TimeInterval(daemon.intervalSeconds ?? 300))
    }

    func createGoal(title: String, detail: String = "") {
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        if goals.contains(where: {
            $0.status == "active" && $0.title.caseInsensitiveCompare(name) == .orderedSame
        }) {
            recordActivity(.goal, "Goal already active · \(name)")
            return
        }
        guard connection == "live" else {
            recordActivity(.system, "Goal not created · resident offline")
            return
        }
        Task { @MainActor in
            do {
                let goal = try await gateway.createGoal(title: name, detail: detail)
                goals.insert(goal, at: 0)
                recordActivity(.goal, "Goal created · \(goal.title)")
                SoundPlayer.shared.play(.chirp)
            } catch {
                recordActivity(.system, "Goal creation failed · \(error.localizedDescription)")
            }
        }
    }

    func revokeGrant(_ id: String) async throws -> Bool {
        let revoked = try await gateway.revokeResidentGrant(id)
        refresh()
        return revoked
    }

    func recordActivity(_ kind: ActivityItem.Kind, _ text: String) {
        activity.insert(ActivityItem(kind: kind, text: text, date: Date()), at: 0)
        if activity.count > 8 { activity.removeLast(activity.count - 8) }
    }

    func refresh() {
        guard !refreshing else { return }
        refreshing = true
        let revision = approvalRevision
        let questionRevision = self.questionRevision
        Task { @MainActor in
            defer { refreshing = false }
            do {
                var status = try await gateway.status(includeApprovals: true, includeQuestions: true)
                var fetched = status.approvalCards
                if fetched == nil {
                    let residentApprovals = try await gateway.approvals()
                    if let rich = try? await gateway.richApprovals(sessionId: status.sessionId) {
                        let byRequest = Dictionary(uniqueKeysWithValues: rich.map { ($0.request_id, $0) })
                        let known = Set(residentApprovals.map(\.request_id))
                        fetched = residentApprovals.map { byRequest[$0.request_id] ?? $0 }
                            + rich.filter { !known.contains($0.request_id) }
                    } else {
                        fetched = residentApprovals
                    }
                }
                let approvals = approvalRevision == revision ? fetched ?? [] : self.approvals

                let previousCount = self.approvals.count
                let previousIDs = self.knownApprovalIDs
                let freshIDs = Set(approvals.map(\.request_id)).subtracting(previousIDs)
                let wasFirstLoad = !self.hasLoadedApprovals

                if questionRevision != self.questionRevision { status.questions = self.status?.questions }
                let previousQuestions = Set((self.status?.questions ?? []).map(\.id))
                self.status = status
                if let requests = status.desktopActions, !requests.isEmpty {
                    Task { [gateway] in
                        await DesktopPressRequest.deliver(requests, using: gateway)
                    }
                }
                if self.activityNoticesEnabled != self.activityNotices.enabled {
                    self.activityNoticesEnabled = self.activityNotices.enabled
                }
                let workerNotices = (status.workers ?? []).filter { $0.status == "complete" }
                    .map { "worker:\($0.id)" }
                let projectNotices = (status.life?.recent ?? []).compactMap { activity -> String? in
                    guard activity.status == "completed", activity.artifact != nil,
                          let id = activity.id else { return nil }
                    return "personal:\(id)"
                }
                self.activityNotices.observe(workerNotices + projectNotices) { [weak self] in
                    guard let self else { return false }
                    return !self.expanded && !self.listening && !self.busy
                }
                self.approvals = approvals
                self.connection = "live"
                GatewayLauncher.shared.didConnect()
                if listening {
                    self.mascot = .listening
                } else if !approvals.isEmpty || status.questions?.isEmpty == false {
                    self.mascot = .waiting
                } else if busy {
                    if mascot != .processing { self.mascot = .thinking }
                } else if status.life?.state == "working" || status.workers?.contains(where: { $0.status == "running" }) == true {
                    self.mascot = .thinking
                } else {
                    self.mascot = status.profile.paused ? .sleeping : .idle
                }
                self.knownApprovalIDs = Set(approvals.map(\.request_id))
                self.hasLoadedApprovals = true
                if wasFirstLoad {
                    self.refreshGoals()
                    self.sendContext()
                }

                let mayInterrupt = self.activityNotices.interruptionsAllowed()
                if approvals.count > previousCount && mayInterrupt {
                    SoundPlayer.shared.play(.alert)
                }
                if let fresh = approvals.first(where: { freshIDs.contains($0.request_id) }) {
                    self.recordActivity(.approval, "Approval requested · \(fresh.operation.replacingOccurrences(of: "_", with: " "))")
                }
                if !freshIDs.isEmpty && !wasFirstLoad && (mayInterrupt || self.expanded) {
                    self.showBanner(
                        NotchBanner(
                            style: .attention,
                            title: "Maki",
                            message: approvals.first.map(Self.attentionMessage(for:)) ?? "Needs you"
                        )
                    )
                }
                if status.questions?.contains(where: { !previousQuestions.contains($0.id) }) == true,
                   approvals.isEmpty, !expanded, !listening, mayInterrupt {
                    showBanner(NotchBanner(style: .attention, title: "Maki", message: "I have a question."))
                }
            } catch {
                if self.status == nil { self.loadDemo() }
                if self.connection != "offline" { SoundPlayer.shared.play(.boop) }
                self.connection = "offline"
                self.mascot = .sleeping
                GatewayLauncher.shared.ensureRunning(recoveringManagedService: true)
            }
        }
    }

    // MARK: - Turns

    func toggleActivityNotices() {
        if activityNoticesDenied && !activityNoticesEnabled {
            if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") {
                NSWorkspace.shared.open(url)
            }
            activityNoticesDenied = false
            return
        }
        Task { @MainActor in
            let turnOn = !activityNoticesEnabled
            activityNoticesEnabled = await activityNotices.setEnabled(turnOn)
            activityNoticesDenied = turnOn && !activityNoticesEnabled
        }
    }


    func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        if let request = ScreenRequest.classify(text) {
            sendScreenshot(textOnly: request == .readText)
            return
        }
        draft = ""
        messages.append(ChatLine(text: text, fromUser: true))
        recordActivity(.message, "Asked Maki · \(String(text.prefix(80)))")
        SoundPlayer.shared.play(.chirp)

        guard let sessionId = status?.sessionId, connection == "live" else {
            messages.append(
                ChatLine(
                    text: "The resident is offline. Start the gateway with `machina serve`, then try again.",
                    fromUser: false
                )
            )
            mascot = .sleeping
            return
        }

        let started = Date()
        turnStartedAt = started
        busy = true
        mascot = .thinking
        Task { @MainActor in
            var completed = false
            do {
                let baseline = try await gateway.history(sessionId: sessionId).first { $0.role == "assistant" }?.id
                let receipt = try await gateway.prompt(sessionId: sessionId, text: text)
                for _ in 0..<90 {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    let entries = try await gateway.history(sessionId: sessionId)
                    guard let reply = entries.first(where: receipt.matchesReply),
                          receipt.correlatedHistory == true || reply.id != baseline else { continue }
                    messages.append(ChatLine(text: reply.content, fromUser: false))
                    completed = reply.failed != true
                    SoundPlayer.shared.play(completed ? .happy : .boop)
                    break
                }
            } catch {
                messages.append(
                    ChatLine(text: "I couldn't reach the resident: \(error.localizedDescription)", fromUser: false)
                )
                mascot = .surprised
                recordActivity(.system, "Turn failed · \(error.localizedDescription)")
                SoundPlayer.shared.play(.boop)
            }
            finishTurn(startedAt: started, completed: completed)
        }
    }

    func sendScreenshot(textOnly: Bool = false) {
        guard let sessionId = status?.sessionId, connection == "live" else {
            messages.append(
                ChatLine(text: "Start the gateway before capturing the screen.", fromUser: false)
            )
            mascot = .sleeping
            return
        }
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        draft = ""
        let started = Date()
        turnStartedAt = started
        busy = true
        mascot = .processing
        let snapshot = ContextSensor.snapshot()
        updateContext(snapshot)
        Task { @MainActor in
            var completed = false
            do {
                let image = try await ScreenCapture.jpeg()
                let screenText = textOnly ? try await ScreenCapture.recognizedText(in: image) : nil
                let prompt = text.isEmpty ? (textOnly ? "Read my screen" : "What do you see on my screen?") : text
                lastLookAt = Date()
                recordActivity(.screen, "Looked at \(context["app"] ?? "the screen")")
                messages.append(
                    ChatLine(
                        text: prompt,
                        fromUser: true
                    )
                )
                let baseline = try await gateway.history(sessionId: sessionId).first { $0.role == "assistant" }?.id
                let receipt = try await gateway.prompt(
                    sessionId: sessionId,
                    text: prompt,
                    image: textOnly ? nil : image,
                    screenText: screenText
                )
                for _ in 0..<90 {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    let entries = try await gateway.history(sessionId: sessionId)
                    guard let reply = entries.first(where: receipt.matchesReply),
                          receipt.correlatedHistory == true || reply.id != baseline else { continue }
                    messages.append(ChatLine(text: reply.content, fromUser: false))
                    completed = reply.failed != true
                    SoundPlayer.shared.play(completed ? .happy : .boop)
                    break
                }
            } catch {
                messages.append(
                    ChatLine(text: "Screen capture failed: \(error.localizedDescription)", fromUser: false)
                )
                mascot = .surprised
                recordActivity(.system, "Screen capture failed · \(error.localizedDescription)")
                SoundPlayer.shared.play(.boop)
            }
            finishTurn(startedAt: started, completed: completed)
        }
    }

    private func finishTurn(startedAt: Date, completed: Bool) {
        turnStartedAt = nil
        busy = false
        if approvals.isEmpty {
            mascot = completed ? .happy : .idle
        } else {
            mascot = .waiting
        }
        guard completed else { return }
        let elapsed = max(0, Date().timeIntervalSince(startedAt))
        lastTurnDuration = elapsed
        recordActivity(.message, "Turn completed · \(Self.durationLabel(elapsed))")
        showBanner(
            NotchBanner(
                style: .done,
                title: "Maki",
                message: "Done in \(Self.durationLabel(elapsed))"
            )
        )
    }

    func pet() {
        mascot = .happy
        SoundPlayer.shared.play(.happy)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
            guard let self, !self.busy else { return }
            self.mascot = self.listening ? .listening : (self.approvals.isEmpty ? .idle : .waiting)
        }
    }

    // MARK: - Questions and approvals

    func answerQuestion(_ question: ResidentQuestion, answer: String?) async throws {
        try await gateway.answerQuestion(question, answer: answer)
        questionRevision += 1
        status?.questions?.removeAll { $0.id == question.id }
        refresh()
    }


    func resolve(_ approval: ResidentApproval, verdict: String, rememberConnector: Bool = false) {
        guard verdict != "approved" || approval.canApprove else { return }
        guard !rememberConnector || (verdict == "approved" && approval.can_remember_connector == true) else { return }
        if verdict == "approved", let permission = approval.missingDesktopPermission {
            permission.request()
            return
        }
        Task { @MainActor in
            do {
                try await gateway.resolve(
                    requestId: approval.request_id,
                    sessionId: approval.session_id,
                    verdict: verdict,
                    connectorDigest: rememberConnector ? approval.digest : nil
                )
                approvalRevision += 1
                approvals.removeAll { $0.id == approval.id }
                knownApprovalIDs.remove(approval.request_id)
                mascot = approvals.isEmpty
                    ? (verdict == "approved" ? .happy : .idle)
                    : .waiting
                recordActivity(
                    .approval,
                    "\(verdict == "approved" ? "Approved" : "Denied") · \(approval.operation.replacingOccurrences(of: "_", with: " "))"
                )
                SoundPlayer.shared.play(verdict == "approved" ? .happy : .boop)
                if verdict == "approved" && approval.operation == "tool.resident_desktop_run" {
                    await deliverApprovedDesktopSequence(approval.id)
                }
            } catch {
                showBanner(NotchBanner(
                    style: .attention,
                    title: "Approval wasn’t saved",
                    message: "Review the request and try again."
                ))
            }
        }
    }

    private func deliverApprovedDesktopSequence(_ approvalID: String) async {
        for _ in 0..<10 {
            guard let actions = try? await gateway.pendingDesktopActions() else { return }
            let sequences = actions.filter { $0.approvalId == approvalID && $0.steps != nil }
            if !sequences.isEmpty {
                await DesktopPressRequest.deliver(sequences, using: gateway)
                return
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
    }

    // MARK: - Banners and sound

    func showBanner(_ banner: NotchBanner) {
        guard !muted else { return }
        bannerWorkItem?.cancel()
        setBanner(banner)
        let id = banner.id
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.banner?.id == id else { return }
            self.setBanner(nil)
            self.bannerWorkItem = nil
        }
        bannerWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.5, execute: work)
    }

    func dismissBanner() {
        bannerWorkItem?.cancel()
        bannerWorkItem = nil
        setBanner(nil)
    }

    private func setBanner(_ value: NotchBanner?) {
        let animation = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? nil : IslandMotion.morph
        withAnimation(animation) {
            banner = value
        }
    }

    func pause() {
        status = nil
        approvals = []
        dismissBanner()
        messages.append(ChatLine(text: "Resident paused. Grants are unchanged.", fromUser: false))
        mascot = .sleeping
        SoundPlayer.shared.play(.sleep)
    }

    func toggleMute() {
        muted.toggle()
        SoundPlayer.shared.muted = muted
        if muted {
            dismissBanner()
        } else {
            SoundPlayer.shared.play(.chirp)
        }
    }

    // MARK: - Menu summary

    var agentStateLabel: String {
        if connection != "live" { return "Offline" }
        if status?.profile.paused == true { return "Paused" }
        if !approvals.isEmpty { return approvals.count == 1 ? "Waiting for you" : "\(approvals.count) approvals waiting" }
        if busy { return "Working" }
        if listening { return "Listening" }
        if mascot == .sleeping { return "Sleeping" }
        return "Idle"
    }

    var daemonLabel: String {
        guard let daemon = status?.daemon else { return "Unknown" }
        guard daemon.running else { return "Stopped" }
        guard let seconds = daemon.intervalSeconds, seconds > 0 else { return "Running" }
        return "Running · every \(Self.intervalLabel(seconds))"
    }

    nonisolated static func durationLabel(_ interval: TimeInterval) -> String {
        let seconds = max(0, Int(interval.rounded()))
        if seconds >= 3600 {
            return "\(seconds / 3600)h \(seconds % 3600 / 60)m"
        }
        if seconds >= 60 {
            return "\(seconds / 60)m \(seconds % 60)s"
        }
        return "\(seconds)s"
    }

    nonisolated static func elapsedLabel(_ interval: TimeInterval) -> String {
        let seconds = max(0, Int(interval))
        if seconds >= 3600 {
            return String(format: "%d:%02d:%02d", seconds / 3600, seconds % 3600 / 60, seconds % 60)
        }
        return String(format: "%d:%02d", seconds / 60, seconds % 60)
    }

    nonisolated private static func intervalLabel(_ seconds: Int) -> String {
        if seconds >= 3600 { return "\(seconds / 3600)h" }
        if seconds >= 60 { return "\(seconds / 60)m" }
        return "\(seconds)s"
    }

    nonisolated private static func attentionMessage(for approval: ResidentApproval) -> String {
        let operation = approval.operation.replacingOccurrences(of: "_", with: " ")
        return operation.isEmpty ? "Needs you" : "Needs you · \(operation)"
    }

    private func loadDemo() {
        status = ResidentStatus(
            profile: ResidentProfile(
                key: "default",
                name: "Maki",
                persona: "",
                autonomyMode: "auto-safe",
                sharedMemory: true,
                paused: false
            ),
            sessionId: "demo",
            pendingApprovals: 1,
            grants: [],
            coreMemoryCount: 4
        )
        approvals = [
            ResidentApproval(
                request_id: "demo-approval",
                session_id: "demo",
                turn_id: nil,
                agent_id: "harness",
                operation: "send_email",
                target: "gmail:draft:quarterly-update",
                digest: "demo",
                status: "pending",
                created_at: nil
            )
        ]
        if messages.isEmpty {
            messages = [
                ChatLine(text: "Morning. I drafted the quarterly update and queued it for you.", fromUser: false)
            ]
        }
    }
}
