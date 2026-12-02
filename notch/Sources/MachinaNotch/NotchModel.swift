import AppKit
import Foundation
import SwiftUI

/// A human-readable failure from the Connect/OAuth path (never token material).
struct McpFlowError: LocalizedError {
    let message: String

    init(_ message: String) {
        self.message = message
    }

    var errorDescription: String? { message }
}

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

/// A destructive or irreversible choice stays inside the notch surface. The
/// previous system alert lived in another window at the normal window level,
/// so the always-on-top panel could cover it; closing it also stole focus and
/// collapsed the shell. An in-surface card keeps the decision visible and the
/// operator's place intact.
struct NotchConfirmation: Identifiable {
    let id = UUID()
    let title: String
    let message: String
    let confirmLabel: String
    let destructive: Bool
    let onConfirm: () -> Void
}

@MainActor
final class NotchModel: ObservableObject {
    @Published var expanded = false
    @Published private(set) var glanceVisible = false
    @Published private(set) var glancePinned = false
    @Published var metrics = IslandMetrics()
    @Published var status: ResidentStatus?
    private var questionRevision = 0
    @Published var approvals: [ResidentApproval] = []
    @Published private(set) var resolvingApprovalID: String?
    @Published private(set) var approvalActionError: String?
    @Published var messages: [ChatLine] = []
    @Published var connection = "connecting"
    @Published private(set) var connectionDetail: String?
    @Published var draft = ""
    @Published var busy = false
    @Published var muted = SoundPlayer.shared.muted
    @Published var listening = false    /// Keeps a spoken reply visible without granting key status or stealing
    /// focus from the app the operator was using when they held the key.
    @Published var voiceReplyPinned = false
    @Published var composerFocused = false
    @Published var banner: NotchBanner?
    @Published private(set) var activityNoticesEnabled = false
    @Published private(set) var activityNoticesDenied = false
    @Published var goals: [ResidentGoal] = []
    @Published var plans: [PlanChange] = []
    @Published var mcpServers: [McpServer] = []
    @Published private(set) var mcpBusy = false
    @Published private(set) var mcpStatus: String?
    @Published private(set) var mcpError: String?
    @Published private(set) var mcpCanCancel = false
    private var activeMcpOAuth: (serverID: String, sessionID: String, operationID: String)?
    @Published private(set) var planDetail: PlanChange?
    @Published private(set) var planBusy = false
    @Published private(set) var planError: String?
    @Published private(set) var changingGoal = false
    @Published private(set) var clearingChat = false
    @Published private var failedGoalAction: (id: String, message: String)?
    @Published var batches: [ResidentBatch] = []
    @Published var context: [String: String] = [:]
    @Published var activity: [ActivityItem] = []
    /// The resident's real, bounded sharing queue. The UI only shows an item
    /// whose own state is ready; deferred items stay out of the way.
    @Published private(set) var initiative: ResidentInitiative?
    @Published private(set) var resolvingInitiativeID: String?
    @Published private(set) var initiativeError: String?
    @Published private(set) var memories: [ResidentMemory] = []
    @Published private(set) var memoriesLoading = false
    @Published private(set) var memoriesError: String?
    @Published private(set) var savingLife = false
    @Published private(set) var savingSelf = false
    @Published private(set) var killing = false
    @Published private(set) var lastScreenPreview: Data?
    /// The controller hit-tests the shell, not the fixed transparent canvas.
    @Published var shellWidth: CGFloat = 520
    @Published private(set) var toast: String?
    @Published private(set) var confirmation: NotchConfirmation?
    /// Bumped by the controller when a click (not a hover) opens the island.
    @Published var focusComposerTick = 0
    @Published var showTalkTick = 0
    private var toastWork: DispatchWorkItem?

    struct ChatLine: Identifiable {
        let id = UUID()
        let text: String
        let fromUser: Bool
        var historyID: String? = nil
        var turnID: String? = nil
        /// Local operational notices are not conversation turns. They stay in
        /// activity/toasts and never appear in the Talk thread.
        var isSystemNotice = false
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

    private let gateway: GatewayClient
    private let outbox: ResidentOutbox
    private let activityNotices = ActivityNotices()
    private var timer: Timer?
    private var lastRefreshAt = Date.distantPast
    /// Rapid morphs suppress background polls so a status decode cannot land
    /// in the middle of the animation.
    var suppressRefreshUntil = Date.distantPast
    private var refreshing = false
    private var approvalRevision = 0
    private var contextTimer: Timer?
    private var desktopPollTask: Task<Void, Never>?
    private var lastReportedContext: [String: String] = [:]
    private var reportingContext = false
    private var goalsTimer: Timer?
    private var initiativeTimer: Timer?
    private var watchingInitiativeEvents = false
    private var hasSeededInitiativeEvents = false
    private var seenInitiativeEvents: Set<String> = []
    private var bannerWorkItem: DispatchWorkItem?
    private var knownApprovalIDs: Set<String> = []
    private var hasLoadedApprovals = false
    private var restoredConversationFor: String?
    private static let isoFormatter = ISO8601DateFormatter()

    init(gateway: GatewayClient = GatewayClient(), outboxDirectory: URL? = nil) {
        self.gateway = gateway
        let installed = gateway.baseURL == GatewayClient.installedURL
            ? ResidentOutbox.installedDirectory(setupHome: GatewayClient.setupPath("MachinaHome")) : nil
        self.outbox = ResidentOutbox(directory: outboxDirectory ?? installed)
        queuedMessages = outbox.load().map { QueuedMessage(entry: $0, durable: true, onReply: nil) }
    }

    // MARK: - Polling

    func start() {
        if gateway.baseURL == GatewayClient.installedURL { GatewayLauncher.shared.ensureRunning() }
        guard timer == nil else {
            refresh()
            return
        }
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: IslandCadence.statusPoll, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, Date() > self.suppressRefreshUntil else { return }
                // Compact idle does not need a full status decode every 5 s.
                let due = Date().timeIntervalSince(self.lastRefreshAt)
                if IslandCadence.statusDue(
                    expanded: self.expanded,
                    glance: self.glanceVisible,
                    secondsSinceRefresh: due
                ) {
                    self.refresh()
                }
            }
        }
        contextTimer = Timer.scheduledTimer(withTimeInterval: IslandCadence.contextPoll, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.expanded || self.glanceVisible,
                      Date() > self.suppressRefreshUntil else { return }
                self.sendContext()
            }
        }
        goalsTimer = Timer.scheduledTimer(withTimeInterval: IslandCadence.goalsPoll, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.expanded || self.glanceVisible,
                      Date() > self.suppressRefreshUntil else { return }
                self.refreshGoals()
            }
        }
        // A 2 s poll woke the app (and the network stack) twice as often as
        // the status refresh that already carries approvals. Claims stay fresh
        // within the same 5 s cadence without a separate hot timer.
        initiativeTimer = Timer.scheduledTimer(withTimeInterval: IslandCadence.statusPoll, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.expanded || self.glanceVisible,
                      Date() > self.suppressRefreshUntil else { return }
                self.watchInitiativeEvents()
            }
        }
        sendContext()
        refreshGoals()
        watchInitiativeEvents()
    }

    func reconnect() {
        if gateway.baseURL == GatewayClient.installedURL { GatewayLauncher.shared.ensureRunning() }
        refresh()
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        contextTimer?.invalidate()
        contextTimer = nil
        goalsTimer?.invalidate()
        goalsTimer = nil
        initiativeTimer?.invalidate()
        initiativeTimer = nil
    }

    /// The HTTP gateway writes the stdio `resident.initiative` event to a
    /// channel the notch cannot attach to. The same claim is durable in the
    /// resident event log, so this lightweight bridge notices a new claimed
    /// initiative immediately instead of waiting for the next status poll.
    /// It never decides quiet hours or cooldowns; it only says "look again".
    private func watchInitiativeEvents() {
        guard connection == "live", !watchingInitiativeEvents else { return }
        watchingInitiativeEvents = true
        Task { @MainActor in
            defer { watchingInitiativeEvents = false }
            guard let events = try? await gateway.events(limit: 16) else { return }
            let claims = events.filter {
                $0.source == "initiative" && ($0.status == "claimed" || $0.status == "done")
            }
            if !hasSeededInitiativeEvents {
                seenInitiativeEvents = Set(claims.map(\.id))
                hasSeededInitiativeEvents = true
                return
            }
            let fresh = claims.contains { !seenInitiativeEvents.contains($0.id) }
            for claim in claims { seenInitiativeEvents.insert(claim.id) }
            if seenInitiativeEvents.count > 64 {
                seenInitiativeEvents = Set(claims.map(\.id))
            }
            guard fresh else { return }
            refresh()
        }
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

    // MARK: - MCP connections

    func loadMcpServers() {
        guard connection == "live" else { return }
        Task { @MainActor in
            do {
                self.mcpServers = try await self.gateway.mcpServers()
                self.mcpError = nil
            } catch {
                self.mcpError = error.localizedDescription
            }
        }
    }

    private func runMcpAction(_ operation: @escaping () async throws -> Void, toast: String) {
        guard !mcpBusy else { return }
        mcpBusy = true
        mcpStatus = nil
        mcpCanCancel = false
        mcpError = nil
        Task { @MainActor in
            defer {
                self.mcpBusy = false
                self.mcpStatus = nil
                self.mcpCanCancel = false
                self.activeMcpOAuth = nil
            }
            do {
                try await operation()
                self.mcpServers = (try? await self.gateway.mcpServers()) ?? self.mcpServers
                self.mcpError = nil
                self.showToast(toast)
            } catch {
                self.mcpServers = (try? await self.gateway.mcpServers()) ?? self.mcpServers
                self.mcpError = error is CancellationError
                    ? "Connection cancelled."
                    : error.localizedDescription
            }
        }
    }

    func addMcpPreset(_ preset: McpPreset) {
        if preset.auth == .token {
            mcpError = "\(preset.name) needs a personal access token. Add it from /mcp in the terminal, where the token stays in .env."
            return
        }
        guard let sessionId = status?.sessionId else {
            mcpError = "Maki is not connected yet."
            return
        }
        runMcpAction({
            try await self.gateway.configureMcp(
                id: preset.id,
                displayName: preset.name,
                endpoint: preset.endpoint,
                oauth: preset.auth == .oauth
            )
            let servers = try await self.gateway.mcpServers()
            guard let server = servers.first(where: { $0.id == preset.id }) else {
                throw McpFlowError("\(preset.name) was saved but is missing from the server list.")
            }
            try await self.connectOrAuthorize(server, sessionId: sessionId)
        }, toast: "\(preset.name) connected.")
    }

    func connectMcp(_ server: McpServer) {
        guard let sessionId = status?.sessionId else {
            mcpError = "Maki is not connected yet."
            return
        }
        runMcpAction(
            { try await self.connectOrAuthorize(server, sessionId: sessionId) },
            toast: "\(server.label) connected."
        )
    }

    private func connectOrAuthorize(_ server: McpServer, sessionId: String) async throws {
        // A saved OAuth server with no usable grant should go straight to the
        // browser instead of paying for a doomed connect round-trip first.
        if server.oauth != nil,
           let auth = try? await gateway.mcpOAuthAuth(server.id, sessionId: sessionId),
           auth.state == "signed_out" || auth.state == "reauthorization_required" {
            try await authorizeMcp(server, sessionId: sessionId)
            try await connectSavedMcp(server, sessionId: sessionId)
            return
        }
        do {
            try await connectSavedMcp(server, sessionId: sessionId)
        } catch {
            // A server saved by an earlier build may not carry OAuth settings.
            // Repair the known preset once, then retry with the normal flow.
            if server.oauth == nil,
               let preset = McpPresets.all.first(where: { $0.id == server.id }),
               preset.auth == .oauth,
               server.endpoint == preset.endpoint {
                try await gateway.configureMcp(
                    id: server.id,
                    displayName: preset.name,
                    endpoint: preset.endpoint,
                    oauth: true
                )
                guard let fresh = try await gateway.mcpServers().first(where: { $0.id == server.id })
                else {
                    throw McpFlowError("\(server.label) was saved but is missing from the server list.")
                }
                try await connectOrAuthorize(fresh, sessionId: sessionId)
                return
            }
            guard mcpNeedsAuthorization(error) || server.state == "auth_required" else { throw error }
            try await authorizeMcp(server, sessionId: sessionId)
            try await connectSavedMcp(server, sessionId: sessionId)
        }
    }

    /// Cancel an in-flight browser authorization without waiting for its deadline.
    func cancelMcpOAuth() {
        guard let active = activeMcpOAuth else { return }
        mcpStatus = "Cancelling authorization…"
        mcpCanCancel = false
        Task { @MainActor in
            try? await self.gateway.cancelMcpOAuth(
                active.serverID, sessionId: active.sessionID, operationId: active.operationID
            )
        }
    }

    private func connectSavedMcp(_ server: McpServer, sessionId: String) async throws {
        let preview = try await gateway.previewMcp(server.id, sessionId: sessionId)
        try await gateway.connectMcp(server.id, sessionId: sessionId, digest: preview.digest)
    }

    private func mcpNeedsAuthorization(_ error: Error) -> Bool {
        let text = error.localizedDescription.lowercased()
        return text.contains("oauth") || text.contains("authoriz")
            || text.contains("auth_required") || text.contains("401") || text.contains("403")
    }

    /// Human consent is the Connect button; this opens the provider's own page.
    private func authorizeMcp(_ server: McpServer, sessionId: String) async throws {
        mcpStatus = "Preparing \(server.label) sign-in…"
        let preview = try await gateway.previewMcpOAuth(server.id, sessionId: sessionId)
        func discardPreview() async {
            try? await gateway.cancelMcpOAuth(
                server.id, sessionId: sessionId, previewId: preview.previewId
            )
        }
        if let issuers = preview.issuers, !issuers.isEmpty {
            await discardPreview()
            throw McpFlowError(
                "\(server.label) offers several sign-in options. Add it from /mcp in the terminal to choose one."
            )
        }
        guard let review = preview.review else {
            await discardPreview()
            throw McpFlowError("\(server.label) did not publish sign-in details. Check the endpoint and try again.")
        }
        if review.registrationMode == "preregistered-required" {
            await discardPreview()
            throw McpFlowError(
                "\(server.label) needs a pre-registered OAuth client. Add it from /mcp in the terminal to enter its client ID and callback port."
            )
        }
        let operation: McpOAuthOperation
        do {
            operation = try await gateway.startMcpOAuth(
                server.id, sessionId: sessionId,
                previewId: preview.previewId, digest: preview.digest
            )
        } catch {
            await discardPreview()
            throw error
        }
        activeMcpOAuth = (server.id, sessionId, operation.operationId)
        mcpCanCancel = true
        var opened = false
        let deadline = Date().addingTimeInterval(300)
        do {
            while Date() < deadline {
                try Task.checkCancellation()
                let status = try await gateway.mcpOAuthStatus(
                    server.id, sessionId: sessionId, operationId: operation.operationId
                )
                switch status.operation?.state {
                case "awaiting_browser":
                    if !opened {
                        opened = true
                        mcpStatus = "Waiting for \(server.label) sign-in in your browser…"
                        let didOpen = (try? await gateway.openMcpOAuth(
                            server.id, sessionId: sessionId, operationId: operation.operationId
                        )) ?? false
                        if !didOpen {
                            let url = try await gateway.mcpOAuthURL(
                                server.id, sessionId: sessionId, operationId: operation.operationId
                            )
                            if let target = URL(string: url) {
                                NSWorkspace.shared.open(target)
                            }
                        }
                    }
                case "preparing":
                    mcpStatus = "Preparing \(server.label) sign-in…"
                case "exchanging":
                    mcpStatus = "Finishing \(server.label) sign-in…"
                case "complete":
                    mcpStatus = "Signed in. Connecting…"
                    return
                case "failed", "expired", "cancelled":
                    let reason = status.operation?.reasonCode ?? status.auth.reasonCode
                    throw McpFlowError(mcpOAuthMessage(reason, server: server))
                default:
                    break
                }
                try await Task.sleep(nanoseconds: 200_000_000)
            }
            throw McpFlowError("Authorization timed out. Choose Connect to try again.")
        } catch {
            try? await gateway.cancelMcpOAuth(
                server.id, sessionId: sessionId, operationId: operation.operationId
            )
            throw error
        }
    }

    private func mcpOAuthMessage(_ reason: String?, server: McpServer) -> String {
        switch reason {
        case "oauth_unsafe_destination":
            return "\(server.label) published a sign-in address the harness will not follow."
        case "oauth_discovery_failed", "oauth_redirect_unsupported":
            return "\(server.label) sign-in details could not be read. Check the endpoint and try again."
        case "oauth_issuer_mismatch", "oauth_resource_mismatch", "oauth_config_changed":
            return "\(server.label) changed its sign-in details. Choose Connect to review a fresh sign-in."
        case "oauth_pkce_unsupported":
            return "\(server.label) does not support the required secure sign-in."
        case "oauth_client_configuration_required":
            return "\(server.label) needs a client ID and registered callback before sign-in. Add it from /mcp in the terminal."
        case "oauth_registration_failed":
            return "\(server.label) could not register this app for sign-in. Try again, or add it from /mcp in the terminal."
        case "oauth_exchange_failed":
            return "\(server.label) approved sign-in but the token exchange failed. Choose Connect to try again."
        case "oauth_storage_unavailable":
            return "Secure credential storage is locked, so the sign-in cannot be saved."
        case "oauth_cancelled":
            return "Sign-in to \(server.label) was cancelled."
        case "oauth_expired":
            return "Sign-in to \(server.label) expired. Choose Connect to try again."
        case "oauth_reauthorization_required":
            return "\(server.label) needs you to sign in again."
        case "oauth_operation_not_found":
            return "The sign-in session ended. Choose Connect to try again."
        case let reason? where !reason.isEmpty:
            return "Could not sign in to \(server.label): \(reason.replacingOccurrences(of: "_", with: " "))."
        default:
            return "Could not sign in to \(server.label). Choose Connect to try again."
        }
    }

    func disconnectMcp(_ server: McpServer) {
        runMcpAction(
            { try await self.gateway.disconnectMcp(server.id) },
            toast: "\(server.label) disconnected."
        )
    }

    func removeMcp(_ server: McpServer) {
        runMcpAction(
            { try await self.gateway.removeMcp(server.id) },
            toast: "\(server.label) removed."
        )
    }

    // MARK: - Plans

    func loadPlans() {
        guard connection == "live" else { return }
        Task { @MainActor in
            if let changes = try? await gateway.plans() {
                self.plans = changes
            }
        }
    }

    func loadPlanDetail(_ changeID: String, workspaceRoot: String? = nil) {
        guard connection == "live" else { return }
        Task { @MainActor in
            do {
                self.planDetail = try await gateway.planDetail(changeID, workspaceRoot: workspaceRoot)
                self.planError = nil
            } catch {
                self.planError = error.localizedDescription
            }
        }
    }

    private func runPlanAction(_ operation: @escaping () async throws -> PlanChange, toast: String) {
        guard !planBusy else { return }
        planBusy = true
        planError = nil
        Task { @MainActor in
            defer { self.planBusy = false }
            do {
                let change = try await operation()
                self.planDetail = change
                self.plans = (try? await self.gateway.plans()) ?? self.plans
                self.showToast(toast)
            } catch {
                self.planError = error.localizedDescription
            }
        }
    }

    func approvePlan(_ change: PlanChange) {
        runPlanAction(
            { try await self.gateway.approvePlan(change.change_id, workspaceRoot: change.workspace_root) },
            toast: "Plan approved."
        )
    }

    func startPlanTask(_ task: PlanTask) {
        runPlanAction({ try await self.gateway.startPlanTask(task.id) }, toast: "Task queued in Work.")
    }

    func cancelPlanTask(_ task: PlanTask) {
        runPlanAction({ try await self.gateway.cancelPlanTask(task.id) }, toast: "Task cancelled.")
    }

    func retryPlanTask(_ task: PlanTask) {
        runPlanAction({ try await self.gateway.retryPlanTask(task.id) }, toast: "Task queued to retry.")
    }

    func finishPlanTask(_ task: PlanTask) {
        let evidence = (task.worker_response ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        runPlanAction(
            { try await self.gateway.finishPlanTask(task.id, evidence: evidence) },
            toast: "Task marked done."
        )
    }

    func archivePlan(_ change: PlanChange) {
        guard !planBusy else { return }
        planBusy = true
        planError = nil
        Task { @MainActor in
            defer { self.planBusy = false }
            do {
                _ = try await self.gateway.archivePlan(
                    change.change_id, workspaceRoot: change.workspace_root
                )
                self.plans = (try? await self.gateway.plans()) ?? []
                self.planDetail = nil
                self.showToast("Plan archived.")
            } catch {
                self.planError = error.localizedDescription
            }
        }
    }

    func clearPlans() {
        guard !planBusy else { return }
        planBusy = true
        planError = nil
        Task { @MainActor in
            defer { self.planBusy = false }
            do {
                let cleared = try await self.gateway.clearPlans(scope: "all")
                self.plans = (try? await self.gateway.plans()) ?? []
                self.planDetail = nil
                self.showToast("\(cleared) plan(s) cleared from Work.")
            } catch {
                self.planError = error.localizedDescription
            }
        }
    }

    func publishPlan(_ change: PlanChange, target: String) {
        guard !planBusy else { return }
        planBusy = true
        planError = nil
        Task { @MainActor in
            defer { self.planBusy = false }
            do {
                let result = try await self.gateway.publishPlan(
                    change.change_id, workspaceRoot: change.workspace_root, target: target
                )
                if target == "pr", let url = result.url {
                    self.showToast("Draft PR: \(url)")
                } else {
                    self.showToast("\(result.published?.count ?? 0) issue(s) published.")
                }
                self.planDetail = try? await self.gateway.planDetail(
                    change.change_id, workspaceRoot: change.workspace_root
                )
                self.plans = (try? await self.gateway.plans()) ?? self.plans
            } catch {
                self.planError = error.localizedDescription
            }
        }
    }

    // MARK: - Goals and work state

    var daysOld: Int? { status?.profile.ageInDays() }

    /// The server owns readiness. A claimed item arrives as `shared`; an
    /// undelivered but currently eligible item arrives as `ready`. Both are
    /// real cards; there is no second client-side quiet/cooldown decision.
    var readyInitiative: ResidentInitiative.Item? {
        (initiative?.pending ?? []).first {
            $0.state == "ready" || $0.state == "shared"
        }
    }

    var deferredInitiatives: [ResidentInitiative.Item] {
        (initiative?.pending ?? []).filter { $0.state == "deferred" }
    }

    var hasInitiativeToShare: Bool { readyInitiative != nil }

    /// The same durable self-model is returned at top level and under life.
    /// Prefer the top-level copy, then fall back for older serializers.
    var residentSelf: ResidentSelf? {
        status?.selfModel ?? status?.life?.selfModel
    }

    var reflectionDue: Bool { residentSelf?.reflectionDue == true }

    var currentGoal: ResidentGoal? {
        goals.first { $0.status == "active" || $0.status == "paused" }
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

    func setGoalStatus(_ goal: ResidentGoal, status: String) {
        guard !changingGoal else { return }
        changingGoal = true
        failedGoalAction = nil
        Task { @MainActor in
            defer { changingGoal = false }
            do {
                try await gateway.setGoal(id: goal.id, status: status)
                if let index = goals.firstIndex(where: { $0.id == goal.id }) {
                    goals[index] = ResidentGoal(
                        id: goal.id,
                        title: goal.title,
                        detail: goal.detail,
                        status: status,
                        created_at: goal.created_at,
                        updated_at: goal.updated_at
                    )
                }
                recordActivity(.goal, "Goal \(status) · \(goal.title)")
                refreshGoals()
            } catch {
                let message = (error as? GatewayError).flatMap { failure -> String? in
                    if case .rpc(let detail) = failure { return detail }
                    return nil
                } ?? "Couldn’t update this task. Check the connection and try again."
                failedGoalAction = (goal.id, message)
                recordActivity(.system, "Couldn’t update the task")
            }
        }
    }

    func clearFinishedGoals() {
        guard connection == "live" else {
            showToast("Work is reconnecting. Nothing was cleared.")
            return
        }
        guard !changingGoal else { return }
        changingGoal = true
        Task { @MainActor in
            defer { changingGoal = false }
            do {
                let cleared = try await gateway.clearGoalHistory()
                goals.removeAll { $0.status == "done" || $0.status == "cancelled" }
                refreshGoals()
                let message = cleared == 1 ? "Cleared 1 finished task." : "Cleared \(cleared) finished tasks."
                recordActivity(.goal, "Work history cleared")
                showToast(message)
            } catch {
                let message = (error as? GatewayError).flatMap { failure -> String? in
                    if case .rpc(let detail) = failure { return detail }
                    return nil
                } ?? "Couldn’t clear finished work. Check the connection and try again."
                recordActivity(.system, "Couldn’t clear finished work")
                showToast(message)
            }
        }
    }

    var canClearChat: Bool {
        // The gateway is the authority on a live turn. Keeping the local gate
        // open avoids a stale busy flag disabling the control after an
        // externally-started turn.
        connection == "live" && !messages.isEmpty && !clearingChat
    }

    /// Ask first, in the notch surface, then remove only the transcript. This
    /// deliberately leaves memories, projects, Work and the self-model alone.
    func requestClearChat() {
        guard canClearChat else {
            if connection != "live" { showToast("Talk is reconnecting. Nothing was cleared.") }
            return
        }
        askConfirmation(
            title: "Clear this conversation?",
            message: "The transcript on this Mac is removed. Memories, projects, Tasks and Maki’s self-model stay.",
            confirmLabel: "Clear chat"
        ) { [weak self] in
            self?.clearChat()
        }
    }

    func clearChat() {
        guard canClearChat, let sessionId = status?.sessionId else { return }
        clearingChat = true
        Task { @MainActor in
            defer { clearingChat = false }
            do {
                let cleared = try await gateway.clearChat(sessionId: sessionId)
                guard status?.sessionId == sessionId else {
                    showToast("Maki’s session changed. Nothing was cleared.")
                    return
                }
                messages.removeAll()
                // A later status refresh must not pull the cleared transcript
                // back from the history endpoint.
                restoredConversationFor = sessionId
                let noun = cleared == 1 ? "record" : "records"
                showToast(cleared > 0 ? "Cleared \(cleared) transcript \(noun)." : "Conversation cleared.")
                recordActivity(.message, "Conversation cleared")
            } catch {
                let message = (error as? GatewayError).flatMap { failure -> String? in
                    if case .rpc(let detail) = failure { return detail }
                    return nil
                } ?? "Couldn’t clear the conversation. Check the connection and try again."
                showToast(message)
                recordActivity(.system, "Couldn’t clear the conversation")
            }
        }
    }

    var goalActionError: String? {
        guard let failedGoalAction, failedGoalAction.id == currentGoal?.id else { return nil }
        return failedGoalAction.message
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

    // MARK: - Initiatives worth sharing

    func shareInitiative(_ item: ResidentInitiative.Item) {
        resolveInitiative(item, status: "share")
    }

    func dismissInitiative(_ item: ResidentInitiative.Item) {
        resolveInitiative(item, status: "dismiss")
    }

    /// "Not later" is a real durable deferral. The resident keeps the item and
    /// offers it again after the chosen quiet period.
    func notNowInitiative(_ item: ResidentInitiative.Item) {
        resolveInitiative(item, status: "defer", deferMinutes: 60)
    }

    private func resolveInitiative(
        _ item: ResidentInitiative.Item, status: String, deferMinutes: Int? = nil
    ) {
        guard resolvingInitiativeID == nil else { return }
        resolvingInitiativeID = item.id
        initiativeError = nil
        Task { @MainActor in
            defer { resolvingInitiativeID = nil }
            do {
                let updated = try await gateway.resolveInitiative(
                    id: item.id, status: status, deferMinutes: deferMinutes
                )
                self.initiative = updated
                self.status?.life?.initiative = updated
                let note: String
                switch status {
                case "share": note = "Shared with you"
                case "defer": note = "I’ll bring this back later"
                default: note = "Dismissed"
                }
                recordActivity(.system, note)
                if status == "share" { SoundPlayer.shared.play(.chirp) }
                showToast(note)
            } catch {
                let detail = (error as? GatewayError).flatMap { failure -> String? in
                    if case .rpc(let message) = failure { return message }
                    return nil
                }
                initiativeError = detail ?? "That sharing decision wasn’t saved. Try again."
            }
        }
    }

    // MARK: - Memories and life config

    func fetchNowPlaying() async -> NowPlayingState? {
        try? await gateway.nowPlaying()
    }

    /// Like `fetchNowPlaying`, but keeps the honest transport error so the UI
    /// can show a permission card instead of silently hiding.
    func fetchNowPlayingReport() async -> (state: NowPlayingState?, error: String?) {
        do {
            return (try await gateway.nowPlaying(), nil)
        } catch {
            let detail = (error as? GatewayError).flatMap { failure -> String? in
                if case .rpc(let message) = failure { return message }
                return nil
            } ?? "Couldn’t reach the player."
            return (nil, detail)
        }
    }

    /// Sends one transport command and returns the source's honest error, if
    /// any. The caller re-reads state; this never guesses playback.
    func sendNowPlaying(_ action: String) async -> String? {
        do {
            let result = try await gateway.nowPlayingCommand(action)
            return result.ok ? nil : (result.error ?? "That control was rejected.")
        } catch {
            return (error as? GatewayError).flatMap { failure -> String? in
                if case .rpc(let detail) = failure { return detail }
                return nil
            } ?? "That control could not reach the player."
        }
    }

    func loadMemories() {
        guard connection == "live", !memoriesLoading else { return }
        memoriesLoading = true
        memoriesError = nil
        Task { @MainActor in
            defer { memoriesLoading = false }
            do {
                memories = try await gateway.memories()
            } catch {
                memoriesError = "Core memory is unavailable right now."
            }
        }
    }

    func saveMemory(
        key: String, value: String, category: String? = nil,
        confidence: Double? = nil, pinned: Bool? = nil
    ) async throws -> ResidentMemory {
        let entry = try await gateway.setMemory(
            key: key, value: value, category: category, confidence: confidence, pinned: pinned
        )
        if let index = memories.firstIndex(where: { $0.key == entry.key }) {
            memories[index] = entry
        } else {
            memories.insert(entry, at: 0)
        }
        showToast("Memory corrected")
        return entry
    }

    func addMemory(
        value: String, key: String?, category: String, pinned: Bool
    ) async throws -> ResidentMemory {
        let entry = try await gateway.addMemory(
            value: value, key: key, category: category, pinned: pinned
        )
        memories.removeAll { $0.key == entry.key }
        memories.insert(entry, at: 0)
        showToast("Memory added")
        return entry
    }

    func forgetMemory(key: String) async throws -> Bool {
        let removed = try await gateway.forgetMemory(key: key)
        if removed { memories.removeAll { $0.key == key } }
        showToast(removed ? "Memory forgotten" : "Nothing to forget")
        return removed
    }

    func updateSelf(
        name: String? = nil,
        role: String? = nil,
        values: [String]? = nil,
        traits: [String: Double]? = nil
    ) async throws {
        savingSelf = true
        defer { savingSelf = false }
        let updated = try await gateway.updateSelf(
            name: name, role: role, values: values, traits: traits
        )
        if let updated {
            status?.selfModel = updated
            status?.life?.selfModel = updated
        }
        showToast("Self-model corrected")
    }

    func correctInterest(
        topic: String, strength: Double? = nil, remove: Bool = false
    ) async throws {
        savingSelf = true
        defer { savingSelf = false }
        let updated = try await gateway.correctInterest(
            topic: topic, strength: strength, remove: remove
        )
        if let updated {
            status?.selfModel = updated
            status?.life?.selfModel = updated
        }
        showToast(remove ? "Interest removed" : "Interest corrected")
    }

    func updateLifeConfig(
        intervalSeconds: Int? = nil,
        dailyTokens: Int? = nil,
        dailyCostMicros: Int? = nil
    ) {
        guard !savingLife, let life = status?.life else { return }
        savingLife = true
        Task { @MainActor in
            defer { savingLife = false }
            do {
                if let updated = try await gateway.updatePersonalLife(
                    enabled: life.enabled,
                    intervalSeconds: intervalSeconds,
                    dailyTokens: dailyTokens,
                    dailyCostMicros: dailyCostMicros
                ) {
                    status?.life = updated
                    if let initiative = updated.initiative { self.initiative = initiative }
                    showToast("Settings saved")
                }
            } catch {
                showToast("Settings weren’t saved")
            }
        }
    }

    func killResident() {
        guard !killing else { return }
        killing = true
        Task { @MainActor in
            defer { killing = false }
            do {
                let result = try await gateway.killResident()
                showToast(
                    result.revoked > 0
                        ? "Suspended · \(result.revoked) grant\(result.revoked == 1 ? "" : "s") revoked"
                        : "Suspended"
                )
                refresh()
            } catch {
                showToast("Suspend wasn’t confirmed")
            }
        }
    }

    func showGlance(pinned: Bool = false) {
        guard !expanded else { return }
        glanceVisible = true
        glancePinned = pinned
    }

    func hideGlance() {
        glanceVisible = false
        glancePinned = false
    }

    func showToast(_ message: String) {
        toastWork?.cancel()
        toast = message
        let work = DispatchWorkItem { [weak self] in
            self?.toast = nil
            self?.toastWork = nil
        }
        toastWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.6, execute: work)
    }

    func askConfirmation(
        title: String, message: String, confirmLabel: String, destructive: Bool = true,
        onConfirm: @escaping () -> Void
    ) {
        confirmation = NotchConfirmation(
            title: title, message: message, confirmLabel: confirmLabel,
            destructive: destructive, onConfirm: onConfirm
        )
    }

    func confirmPendingAction() {
        guard let pending = confirmation else { return }
        confirmation = nil
        pending.onConfirm()
    }

    func dismissConfirmation() {
        confirmation = nil
    }

    var independentPaused: Bool {
        connection != "live" || status?.profile.paused == true
            || status?.life?.enabled != true || status?.life?.authorized != true
    }

    @Published private(set) var changingIndependentActivity = false
    @Published private(set) var changingPersonalProjectID: String?
    @Published private var failedProjectUpdate: (id: String, message: String)?
    private var lifeRevision = 0

    var canToggleIndependentActivity: Bool {
        connection == "live" && status?.life != nil && status?.profile.paused != true
            && !changingIndependentActivity && changingPersonalProjectID == nil
    }

    var canUpdatePersonalProject: Bool {
        connection == "live" && status?.life != nil
            && changingPersonalProjectID == nil && !changingIndependentActivity
    }

    func personalProjectError(_ id: String) -> String? {
        guard failedProjectUpdate?.id == id else { return nil }
        return failedProjectUpdate?.message
    }

    func updatePersonalProject(_ project: ResidentLife.Project, status target: String) {
        guard canUpdatePersonalProject, let sessionID = status?.sessionId else { return }
        changingPersonalProjectID = project.id
        failedProjectUpdate = nil
        Task { @MainActor in
            defer { changingPersonalProjectID = nil }
            do {
                let life = try await gateway.setPersonalProject(id: project.id, status: target)
                guard status?.sessionId == sessionID else { return }
                lifeRevision += 1
                status?.life = life
                refresh()
            } catch {
                guard status?.sessionId == sessionID else { return }
                let detail: String
                if let failure = error as? GatewayError, case .rpc(let message) = failure {
                    detail = message
                } else {
                    detail = "Couldn’t update this project. Check the connection and try again."
                }
                failedProjectUpdate = (project.id, detail)
                recordActivity(.system, "Couldn’t update the personal project")
            }
        }
    }

    func toggleIndependentActivity() {
        guard canToggleIndependentActivity, let sessionID = status?.sessionId else { return }
        let enable = independentPaused
        changingIndependentActivity = true
        Task { @MainActor in
            defer { changingIndependentActivity = false }
            do {
                let life = try await gateway.setPersonalActivity(enable)
                guard status?.sessionId == sessionID else { return }
                lifeRevision += 1
                self.status?.life = life
                if life.enabled && life.authorized == false {
                    recordActivity(.system, "Independent activity access still needs review")
                } else {
                    recordActivity(.system, life.enabled ? "Independent activity enabled" : "Independent activity paused")
                }
                self.refresh()
            } catch {
                recordActivity(.system, "Independent activity change failed · \(error.localizedDescription)")
            }
        }
    }

    var commitmentRunning: Bool {
        busy || activeBatch?.status == "running"
            || (status?.turnRunning == true && status?.life?.state != "working")
    }

    func recordActivity(_ kind: ActivityItem.Kind, _ text: String) {
        activity.insert(ActivityItem(kind: kind, text: text, date: Date()), at: 0)
        if activity.count > 8 { activity.removeLast(activity.count - 8) }
    }

    func refresh() {
        guard !refreshing else { return }
        refreshing = true
        lastRefreshAt = Date()
        let revision = approvalRevision
        let lifeRevision = self.lifeRevision
        let heartbeatRevision = self.heartbeatRevision
        let questionRevision = self.questionRevision
        Task { @MainActor in
            defer { refreshing = false }
            do {
                var status = try await gateway.status(includeApprovals: true, includeQuestions: true)
                let previousSession = self.status?.sessionId
                let sameSession = previousSession == status.sessionId
                if previousSession != nil && !sameSession { messages.removeAll() }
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
                await restoreConversation(for: status.sessionId)
                let approvals = approvalRevision == revision ? fetched ?? [] : (sameSession ? self.approvals : [])

                let previousCount = self.approvals.count
                let previousIDs = self.knownApprovalIDs
                let freshIDs = Set(approvals.map(\.request_id)).subtracting(previousIDs)
                let wasFirstLoad = !self.hasLoadedApprovals

                if sameSession && lifeRevision != self.lifeRevision { status.life = self.status?.life }
                if sameSession && heartbeatRevision != self.heartbeatRevision,
                   let paused = self.status?.profile.paused {
                    status.profile.paused = paused
                }
                if sameSession && questionRevision != self.questionRevision { status.questions = self.status?.questions }
                let previousQuestions = Set((self.status?.questions ?? []).map(\.id))
                self.status = status
                if let initiative = status.initiative ?? status.life?.initiative {
                    self.initiative = initiative
                }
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
                self.activityNotices.observe(workerNotices + projectNotices, sessionID: status.sessionId) { [weak self] in
                    guard let self else { return false }
                    return !self.expanded && !self.listening && !self.busy
                }
                self.approvals = approvals
                if self.connectionDetail != nil { self.connectionDetail = nil }
                self.connection = "live"
                if gateway.baseURL == GatewayClient.installedURL { GatewayLauncher.shared.didConnect() }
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
                    if !self.expanded, !self.muted {
                        self.showGlance(pinned: true)
                    }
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
                self.sendNextQueuedMessage()
            } catch {
                let detail = GatewayError.connectionDetail(for: error)
                if self.connectionDetail != detail { self.connectionDetail = detail }
                if self.connection != "offline" { SoundPlayer.shared.play(.boop) }
                self.connection = "offline"
                if gateway.baseURL == GatewayClient.installedURL {
                    GatewayLauncher.shared.ensureRunning(recoveringManagedService: true)
                }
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


    @Published private var activeReply: (sessionID: String, turnID: String)?
    @Published private(set) var cancellingReply = false
    var activeReplyTurnID: String? {
        guard let activeReply, activeReply.sessionID == status?.sessionId else { return nil }
        return activeReply.turnID
    }
    var canCancelReply: Bool { activeReplyTurnID != nil && !cancellingReply && connection == "live" }

    func cancelTurn() {
        guard canCancelReply, let turnID = activeReplyTurnID,
              let sessionID = status?.sessionId else { return }
        cancellingReply = true
        Task { @MainActor in
            defer { cancellingReply = false }
            do {
                if try await gateway.cancelTurn(sessionID: sessionID, turnID: turnID) {
                    recordActivity(.system, "Stop requested")
                    refresh()
                }
            } catch {
                showBanner(NotchBanner(
                    style: .attention,
                    title: "Stop wasn’t confirmed",
                    message: "Check Maki’s connection and try again."
                ))
            }
        }
    }

    @Published private(set) var waitingToSend = false
    private struct QueuedMessage {
        let entry: ResidentOutbox.Entry
        let durable: Bool
        let onReply: ((String) -> Void)?
    }
    private var queuedMessages: [QueuedMessage] = []
    private var nextQueueAttempt = Date.distantPast

    func send(spoken: Bool = false, dictation: String? = nil, onReply: ((String) -> Void)? = nil) {
        let text = (dictation ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let screenRequest = ScreenRequest.classify(text)
        if busy || !queuedMessages.isEmpty {
            if screenRequest != nil {
                // The screen can change while another turn runs. Keep the
                // request as a draft until the operator can send it explicitly.
                if dictation != nil { keepUnsentDictation(text) }
                let message = "I’m still answering. Send the draft again when you’re ready to share the screen."
                messages.append(ChatLine(text: message, fromUser: false, isSystemNotice: true))
                showToast(message)
                onReply?(message)
                return
            }
            guard queuedMessages.count < ResidentOutbox.limit, let sessionId = status?.sessionId else {
                if dictation != nil { keepUnsentDictation(text) }
                return
            }
            let entry = ResidentOutbox.Entry(
                id: UUID(), sessionId: sessionId, text: text, spoken: spoken, queuedAt: Date()
            )
            let durable = status?.idempotentPrompts == true
            if durable {
                do { try outbox.save(entry) }
                catch { recordActivity(.system, "This follow-up is queued for the current run only.") }
            }
            queuedMessages.append(QueuedMessage(entry: entry, durable: durable, onReply: onReply))
            if dictation == nil { draft = "" }
            sendNextQueuedMessage()
            return
        }
        if let request = screenRequest {
            sendScreenshot(textOnly: request == .readText, dictation: dictation, onReply: onReply)
            return
        }
        guard let sessionId = status?.sessionId, connection == "live" else {
            if dictation != nil { keepUnsentDictation(text) }
            let message = "The resident is offline. Your draft is saved here."
            messages.append(
                ChatLine(
                    text: message,
                    fromUser: false,
                    isSystemNotice: true
                )
            )
            showToast(message)
            onReply?(message)
            return
        }

        if dictation == nil { draft = "" }
        sendPlainText(text, sessionId: sessionId, spoken: spoken, fromSeparateDraft: dictation != nil, onReply: onReply)
    }

    private func sendPlainText(
        _ text: String, sessionId: String, spoken: Bool, fromSeparateDraft: Bool,
        queued: QueuedMessage? = nil, onReply: ((String) -> Void)?
    ) {
        let started = Date()
        busy = true
        // Show the operator's line immediately. Waiting for the gateway to
        // accept a long desktop turn made the chat look frozen.
        let optimistic = ChatLine(text: text, fromUser: true)
        messages.append(optimistic)
        recordActivity(.message, "Asked Maki · \(String(text.prefix(80)))")
        SoundPlayer.shared.play(spoken ? .dictationFinished : .send)
        startDesktopPolling()
        Task { @MainActor in
            var completed = false
            var submitted = false
            defer { finishTurn(startedAt: started, completed: completed) }
            do {
                let queuedID = queued?.durable == true ? queued?.entry.id : nil
                let (receipt, checkpoint) = try await submitResident(
                    sessionId: sessionId, text: text, queuedID: queuedID
                )
                submitted = true
                if let queued { removeQueuedMessage(queued) }
                guard status?.sessionId == sessionId else { return }
                if let index = messages.firstIndex(where: { $0.id == optimistic.id }) {
                    messages[index].turnID = receipt.turnId
                }
                let reply = try await receiveReply(sessionId: sessionId, receipt: receipt, after: checkpoint)
                onReply?(reply.content)
                completed = reply.failed != true
            } catch {
                if !submitted {
                    messages.removeAll { $0.id == optimistic.id }
                    if let queued {
                        if queued.durable && isTemporaryGatewayFailure(error) {
                            nextQueueAttempt = Date().addingTimeInterval(5)
                            return
                        }
                        removeQueuedMessage(queued)
                    }
                    if fromSeparateDraft { keepUnsentDictation(text) }
                    else if draft.isEmpty { draft = text }
                }
                let message = requestErrorText(error)
                messages.append(ChatLine(text: message, fromUser: false, isSystemNotice: true))
                showToast(message)
                onReply?(message)
                recordActivity(.system, "Turn failed · \(error.localizedDescription)")
                SoundPlayer.shared.play(.boop)
            }
        }
    }

    private func keepUnsentDictation(_ text: String) {
        draft = [draft, text].filter { !$0.isEmpty }.joined(separator: " ")
    }

    func sendScreenshot(
        textOnly: Bool = false,
        onSubmitted: (() -> Void)? = nil,
        onFinished: (() -> Void)? = nil,
        dictation: String? = nil,
        onReply: ((String) -> Void)? = nil
    ) {
        guard !busy else { return }
        guard let sessionId = status?.sessionId, connection == "live" else {
            if let dictation { keepUnsentDictation(dictation) }
            let message = "Start the gateway before capturing the screen."
            messages.append(ChatLine(text: message, fromUser: false, isSystemNotice: true))
            showToast(message)
            onReply?(message)
            return
        }
        let text = (dictation ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        if dictation == nil { draft = "" }
        let started = Date()
        busy = true
        let snapshot = ContextSensor.snapshot()
        updateContext(snapshot)
        Task { @MainActor in
            defer { onFinished?() }
            var completed = false
            var submitted = false
            do {
                let image = try await ScreenCapture.jpeg()
                lastScreenPreview = image
                let screenText = textOnly ? try await ScreenCapture.recognizedText(in: image) : nil
                recordActivity(.screen, textOnly ? "Read screen text" : "Looked at the screen")
                let prompt = text.isEmpty ? (textOnly ? "Read my screen" : "What do you see on my screen?") : text
                let (receipt, checkpoint) = try await submitResident(
                    sessionId: sessionId, text: prompt, image: textOnly ? nil : image, screenText: screenText
                )
                submitted = true
                onSubmitted?()
                messages.append(
                    ChatLine(text: prompt, fromUser: true)
                )
                let reply = try await receiveReply(sessionId: sessionId, receipt: receipt, after: checkpoint)
                onReply?(reply.content)
                completed = reply.failed != true
            } catch {
                if !submitted {
                    if dictation != nil { keepUnsentDictation(text) }
                    else if draft.isEmpty { draft = text }
                }
                let message = requestErrorText(error, fallback: "Screen request failed")
                messages.append(ChatLine(text: message, fromUser: false, isSystemNotice: true))
                showToast(message)
                onReply?(message)
                recordActivity(.system, "Screen capture failed · \(error.localizedDescription)")
                SoundPlayer.shared.play(.boop)
            }
            finishTurn(startedAt: started, completed: completed)
        }
    }

    private func submitResident(
        sessionId: String, text: String, image: Data? = nil, screenText: String? = nil, queuedID: UUID? = nil
    ) async throws
        -> (ResidentPromptResult, ResidentHistoryEntry?) {
        defer { waitingToSend = false }
        let requestId = queuedID ?? (status?.idempotentPrompts == true ? UUID() : nil)
        for attempt in 0...10 {
            do {
                let checkpoint = requestId == nil
                    ? try await gateway.history(sessionId: sessionId, limit: 1).first
                    : nil
                return (try await gateway.prompt(
                    sessionId: sessionId, text: text, image: image, screenText: screenText,
                    clientRequestId: requestId
                ), checkpoint)
            } catch GatewayError.turnBusy {
                waitingToSend = true
                if let current = try? await gateway.approvals(sessionId: sessionId),
                   current.contains(where: { $0.session_id == sessionId }) {
                    refresh()
                    throw GatewayError.waitingForApproval
                }
                if attempt == 10 { throw GatewayError.turnBusy }
                try await Task.sleep(for: .seconds(1))
            } catch where requestId != nil && attempt < 3 && isTemporaryGatewayFailure(error) {
                try await Task.sleep(for: .milliseconds(350 * (attempt + 1)))
            }
        }
        throw GatewayError.turnBusy
    }

    private func isTemporaryGatewayFailure(_ error: Error) -> Bool {
        switch error {
        case GatewayError.http(502), GatewayError.http(503), GatewayError.http(504):
            return true
        case let network as URLError:
            return [.timedOut, .networkConnectionLost, .cannotConnectToHost, .notConnectedToInternet]
                .contains(network.code)
        default:
            return false
        }
    }

    private func requestErrorText(_ error: Error, fallback: String = "Resident request failed") -> String {
        switch error {
        case GatewayError.turnBusy, GatewayError.waitingForApproval:
            return error.localizedDescription
        case GatewayError.replyUnavailable:
            // This is only thrown when a turn ended without a saved reply.
            return "Something interrupted my reply. Check the worker’s progress before retrying any work."
        case GatewayError.replyTimeout:
            return "This turn is taking longer than expected. Check Talk for its reply before sending it again."
        case GatewayError.noToken, GatewayError.http(401), GatewayError.http(403):
            return "Machina needs valid local access. Reconnect Maki before sending another message."
        case GatewayError.nonlocalEndpoint:
            return error.localizedDescription
        case _ where isTemporaryGatewayFailure(error):
            return "I lost the connection to Machina. I’ll try to reconnect."
        case is ScreenCaptureError:
            return error.localizedDescription
        default:
            return "\(fallback). Check Maki’s activity before retrying."
        }
    }

    private func receiveReply(sessionId: String, receipt: ResidentPromptResult, after checkpoint: ResidentHistoryEntry?) async throws -> ResidentHistoryEntry {
        activeReply = (sessionId, receipt.turnId)
        defer { activeReply = nil }
        let lookupByTurn = status?.replyByTurn == true && receipt.correlatedHistory == true
        for attempt in 0..<90 {
            try await Task.sleep(for: .milliseconds(attempt == 0 ? 150 : 1_000))
            guard status?.sessionId == sessionId else { throw GatewayError.rpc("Maki’s session changed.") }
            let entries: [ResidentHistoryEntry]
            let endedWithoutReply: Bool
            do {
                if lookupByTurn {
                    let result = try await gateway.reply(sessionId: sessionId, turnId: receipt.turnId)
                    switch result.state {
                    case .running:
                        continue
                    case .finished:
                        entries = result.entry.map { [$0] } ?? []
                    case .missing:
                        // Older replies used arbitrary transcript IDs. The
                        // compact history still supports those receipts.
                        entries = try await gateway.history(sessionId: sessionId, limit: 40)
                    }
                    endedWithoutReply = true
                } else {
                    entries = try await gateway.history(sessionId: sessionId)
                    endedWithoutReply = false
                }
            } catch where isTemporaryGatewayFailure(error) {
                // The server already accepted the message. Wait for its reply
                // through a short outage without submitting the message again.
                continue
            }
            guard status?.sessionId == sessionId else { throw GatewayError.rpc("Maki’s session changed.") }
            let newer: ArraySlice<ResidentHistoryEntry>
            if receipt.correlatedHistory == true {
                newer = entries[...]
            } else if let acceptedAt = receipt.acceptedAt {
                newer = entries.prefix { ($0.createdAt ?? "") >= acceptedAt }
            } else if let checkpoint {
                if let index = entries.firstIndex(where: { $0.id == checkpoint.id }) {
                    newer = entries[..<index]
                } else if let timestamp = checkpoint.createdAt {
                    newer = entries.prefix { ($0.createdAt ?? "") > timestamp }
                } else {
                    continue
                }
            } else {
                newer = entries[...]
            }
            guard let reply = newer.first(where: receipt.matchesReply) else {
                if endedWithoutReply { throw GatewayError.replyUnavailable }
                continue
            }
            if !messages.contains(where: { $0.historyID == reply.id }) {
                messages.append(ChatLine(
                    text: reply.content, fromUser: false, historyID: reply.id, turnID: reply.turnId
                ))
            }
            SoundPlayer.shared.play(reply.failed == true ? .boop : .reply)
            return reply
        }
        throw GatewayError.replyTimeout
    }

    /// Desktop actions arrive through the 5 s status cadence, which made an
    /// "open this app" request feel stuck. While a turn is live, look for a
    /// claimed action twice a second for the first 20 s.
    private func startDesktopPolling() {
        desktopPollTask?.cancel()
        desktopPollTask = Task { @MainActor [weak self] in
            guard let self else { return }
            let deadline = Date().addingTimeInterval(20)
            while !Task.isCancelled, self.busy, Date() < deadline {
                if let status = try? await self.gateway.status(
                    includeApprovals: false, includeQuestions: false
                ), let requests = status.desktopActions, !requests.isEmpty {
                    await DesktopPressRequest.deliver(requests, using: self.gateway)
                }
                try? await Task.sleep(nanoseconds: 500_000_000)
            }
        }
    }

    private func finishTurn(startedAt: Date, completed: Bool) {
        desktopPollTask?.cancel()
        desktopPollTask = nil
        defer { sendNextQueuedMessage() }
        busy = false
        guard completed else { return }
        let elapsed = max(0, Date().timeIntervalSince(startedAt))
        recordActivity(.message, "Turn completed · \(Self.durationLabel(elapsed))")
        showBanner(
            NotchBanner(
                style: .done,
                title: "Maki",
                message: "Done in \(Self.durationLabel(elapsed))"
            )
        )
    }

    private func restoreConversation(for sessionId: String) async {
        guard !busy, restoredConversationFor != sessionId,
              let entries = try? await gateway.history(sessionId: sessionId, limit: 40)
        else { return }
        restoredConversationFor = sessionId
        messages = entries.reversed().compactMap { entry in
            guard entry.isConversationTurn else { return nil }
            return ChatLine(
                text: entry.content, fromUser: entry.role == "user", historyID: entry.id, turnID: entry.turnId
            )
        }
        holdQueuedMessages(
            queuedMessages.filter { $0.entry.sessionId != sessionId },
            notice: "Maki’s session changed. Your queued messages are saved as a draft."
        )
    }

    private func removeQueuedMessage(_ message: QueuedMessage) {
        queuedMessages.removeAll { $0.entry.id == message.entry.id }
        guard message.durable else { return }
        do { try outbox.remove(message.entry.id) }
        catch { recordActivity(.system, "Could not clean up a local queued message.") }
    }

    private func holdQueuedMessages(_ items: [QueuedMessage], notice: String) {
        guard !items.isEmpty else { return }
        draft = ([draft] + items.map(\.entry.text)).filter { !$0.isEmpty }.joined(separator: "\n\n")
        messages.append(ChatLine(text: notice, fromUser: false, isSystemNotice: true))
        showToast(notice)
        for item in items {
            removeQueuedMessage(item)
            item.onReply?(notice)
        }
    }

    private func sendNextQueuedMessage() {
        let now = Date()
        guard !busy, connection == "live", now >= nextQueueAttempt else { return }
        holdQueuedMessages(
            queuedMessages.filter { !$0.entry.canReplay(at: now) || ScreenRequest.classify($0.entry.text) != nil },
            notice: "I kept an older or screen-related follow-up as a draft for you to review."
        )
        guard let next = queuedMessages.first, next.entry.sessionId == status?.sessionId,
              !next.durable || status?.idempotentPrompts == true else { return }
        sendPlainText(
            next.entry.text, sessionId: next.entry.sessionId, spoken: next.entry.spoken,
            fromSeparateDraft: true, queued: next, onReply: next.onReply
        )
    }

    // MARK: - Questions and approvals

    func answerQuestion(_ question: ResidentQuestion, answer: String?) async throws {
        try await gateway.answerQuestion(question, answer: answer)
        questionRevision += 1
        status?.questions?.removeAll { $0.id == question.id }
        refresh()
    }


    func clearApprovalActionError() {
        approvalActionError = nil
    }

    func resolve(_ approval: ResidentApproval, verdict: String, rememberConnector: Bool = false) {
        guard verdict != "approved" || approval.canApprove else { return }
        guard !rememberConnector || (verdict == "approved" && approval.can_remember_connector == true) else { return }
        if verdict == "approved", let permission = approval.missingDesktopPermission {
            permission.request()
            return
        }
        guard resolvingApprovalID == nil else { return }
        approvalActionError = nil
        resolvingApprovalID = approval.id
        Task { @MainActor in
            defer { resolvingApprovalID = nil }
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
                recordActivity(
                    .approval,
                    "\(verdict == "approved" ? "Approved" : "Denied") · \(approval.operation.replacingOccurrences(of: "_", with: " "))"
                )
                showToast(verdict == "approved" ? "Approved once" : "Declined")
                SoundPlayer.shared.play(verdict == "approved" ? .happy : .boop)
                if verdict == "approved" && approval.isDesktopAction {
                    await deliverApprovedDesktopAction(approval.id)
                }
            } catch {
                approvalActionError = "That decision wasn’t saved. Machina kept the request open; review it and try again."
                showBanner(NotchBanner(
                    style: .attention,
                    title: "Approval wasn’t saved",
                    message: "Review the request and try again."
                ))
            }
        }
    }

    private func deliverApprovedDesktopAction(_ approvalID: String) async {
        for _ in 0..<10 {
            guard !Task.isCancelled else { return }
            if !DesktopInput.delivering,
               let actions = try? await gateway.pendingDesktopActions(approvalID: approvalID) {
                let matching = actions.filter { $0.approvalId == approvalID }
                if !matching.isEmpty {
                    await DesktopPressRequest.deliver(matching, using: gateway)
                    return
                }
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

    @Published private(set) var changingHeartbeat = false
    private var heartbeatRevision = 0
    var canToggleHeartbeat: Bool { connection == "live" && status != nil && !changingHeartbeat }
    var heartbeatIsPaused: Bool { status?.profile.paused == true }

    func toggleHeartbeat() {
        guard canToggleHeartbeat, let sessionID = status?.sessionId else { return }
        let paused = !heartbeatIsPaused
        changingHeartbeat = true
        Task { @MainActor in
            defer { changingHeartbeat = false }
            do {
                try await gateway.setHeartbeatPaused(paused, sessionID: sessionID)
                guard status?.sessionId == sessionID else { return }
                heartbeatRevision &+= 1
                status?.profile.paused = paused
                if paused { SoundPlayer.shared.play(.sleep) }
                refresh()
            } catch {
                showBanner(NotchBanner(
                    style: .attention,
                    title: "Heartbeat update wasn’t confirmed",
                    message: "Check Maki’s connection and try again."
                ))
                refresh()
            }
        }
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
        return "Idle"
    }

    var daemonLabel: String {
        guard let daemon = status?.daemon else { return "Unknown" }
        if heartbeatIsPaused { return "Paused" }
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

    nonisolated private static func intervalLabel(_ seconds: Int) -> String {
        if seconds >= 3600 { return "\(seconds / 3600)h" }
        if seconds >= 60 { return "\(seconds / 60)m" }
        return "\(seconds)s"
    }

    nonisolated private static func attentionMessage(for approval: ResidentApproval) -> String {
        let operation = approval.operation.replacingOccurrences(of: "_", with: " ")
        return operation.isEmpty ? "Needs you" : "Needs you · \(operation)"
    }
}
