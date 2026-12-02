import Foundation
import OSLog

struct ResidentProfile: Decodable {
    let key: String
    let name: String
    let persona: String
    let autonomyMode: String
    let sharedMemory: Bool
    var paused: Bool
    let createdAt: String?

    func ageInDays(at now: Date = Date(), calendar: Calendar = .current) -> Int? {
        guard let createdAt else { return nil }
        let fractional = Date.ISO8601FormatStyle(includingFractionalSeconds: true)
        let ordinary = Date.ISO8601FormatStyle()
        guard let created = (try? fractional.parse(createdAt)) ?? (try? ordinary.parse(createdAt))
        else { return nil }
        return max(0, calendar.dateComponents([.day], from: created, to: now).day ?? 0)
    }
}

struct ResidentGrant: Decodable, Identifiable {
    struct Scope: Decodable {
        let operations: [String]?
        let targets: [String]?
        let workers: Bool?
    }

    let id: String
    var scope: Scope? = nil
    let maxActions: Int?
    let actionsUsed: Int
    let expiresAt: String?
    let reason: String

    enum CodingKeys: String, CodingKey {
        case id, reason, scope
        case maxActions = "maxActions"
        case actionsUsed = "actionsUsed"
        case expiresAt = "expiresAt"
    }
}

/// Reviewable diff carried by file-write approvals.
struct ApprovalFileDiff: Decodable, Equatable {
    var currentPreview: String = ""
    var diff: String = ""
    var truncated: Bool = false

    enum CodingKeys: String, CodingKey {
        case currentPreview = "current_preview"
        case diff
        case truncated
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        currentPreview = (try? container.decodeIfPresent(String.self, forKey: .currentPreview)) ?? ""
        diff = (try? container.decodeIfPresent(String.self, forKey: .diff)) ?? ""
        truncated = (try? container.decodeIfPresent(Bool.self, forKey: .truncated)) ?? false
    }
}

/// The stored proposal includes the redacted content preview used by the
/// approval card. `approvals.list` returns it alongside the raw record.
struct ApprovalProposal: Decodable, Equatable {
    var contentPreview: String?
    var contentLength: Int?
    var argv: [String]?
    var shell: String?
    var cwd: String?

    enum CodingKeys: String, CodingKey {
        case argv, shell, cwd
        case contentPreview = "content_preview"
        case contentLength = "content_length"
    }
}

struct ResidentApproval: Decodable, Identifiable {
    var id: String { request_id }
    let request_id: String
    let session_id: String
    let turn_id: String?
    let agent_id: String
    let operation: String
    let target: String
    let digest: String
    let status: String
    let created_at: String?
    var can_remember_connector: Bool? = nil

    // Rich review data is present on `approvals.list` and on
    // `needs_approval` event cards. Both camelCase (events) and snake_case
    // (stored records) spellings are accepted so the card works either way.
    var fileDiff: ApprovalFileDiff? = nil
    var file_diff: ApprovalFileDiff? = nil
    var contentPreview: String? = nil
    var content_preview: String? = nil
    var proposal: ApprovalProposal? = nil
    var display: String? = nil

    struct DesktopTarget: Decodable {
        let app: String
        let press: String?
        let steps: [DesktopStep]?
    }

    enum DesktopPermission {
        case accessibility
        case screenRecording

        var label: String {
            switch self {
            case .accessibility: "Accessibility"
            case .screenRecording: "Screen Recording"
            }
        }
    }

    func missingDesktopPermission(accessibility: Bool, screenRecording: Bool) -> DesktopPermission? {
        guard let target = desktopTarget else { return nil }
        let actions = target.steps?.map(\.action) ?? []
        if !accessibility && (target.press != nil || actions.contains(where: { !["open", "navigate", "read"].contains($0) })) {
            return .accessibility
        }
        if !screenRecording && actions.contains("read") {
            return .screenRecording
        }
        return nil
    }

    var desktopTarget: DesktopTarget? {
        guard ["tool.resident_desktop_press", "tool.resident_desktop_run"].contains(operation), let data = previewText?.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(DesktopTarget.self, from: data)
    }

    var command: String? {
        guard operation == "process.exec" else { return nil }
        if let shell = proposal?.shell, !shell.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return shell
        }
        guard let argv = proposal?.argv, let executable = argv.first, !executable.isEmpty else { return nil }
        return argv.map { argument in
            if !argument.isEmpty && argument.utf8.allSatisfy({
                (48...57).contains($0) || (65...90).contains($0) || (97...122).contains($0)
                    || "-_./:=@+".utf8.contains($0)
            }) {
                return argument
            }
            return "'" + argument.replacingOccurrences(of: "'", with: "'\\''") + "'"
        }.joined(separator: " ")
    }

    var canApprove: Bool {
        switch operation {
        case "process.exec": return command != nil
        case "tool.resident_desktop_press", "tool.resident_desktop_run": return desktopTarget != nil
        default: return true
        }
    }

    /// Best available unified diff for the compact review area.
    var diffText: String? {
        let value = (fileDiff ?? file_diff)?.diff ?? ""
        return value.isEmpty ? nil : value
    }

    /// Best available proposed-content preview when no unified diff exists.
    var previewText: String? {
        let candidates = [
            contentPreview,
            content_preview,
            proposal?.contentPreview,
            displayPreview,
        ]
        return candidates.compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .first { !$0.isEmpty }
    }

    var previewTruncated: Bool {
        (fileDiff ?? file_diff)?.truncated == true
    }

    /// Older gateway builds only expose the redacted display JSON. Pull out
    /// its content_preview without depending on the richer record fields.
    private var displayPreview: String? {
        guard let display,
              let data = display.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return object["content_preview"] as? String
    }
}

struct ResidentDaemon: Decodable {
    let running: Bool
    let intervalSeconds: Int?
    let lastTick: String?
    let lastError: String?
}

struct ResidentGoal: Decodable, Identifiable {
    let id: String
    let title: String
    let detail: String?
    let status: String
    let created_at: String?
    let updated_at: String?
    var heartbeat_dispatched_at: String? = nil
    var worker_status: String? = nil
    var worker_response: String? = nil
    var worker_session_id: String? = nil

    var attemptLabel: String? {
        guard status == "active" else { return nil }
        switch worker_status {
        case "running": return "Working"
        case "queued", "pending": return "Queued"
        case "waiting_approval": return "Waiting for approval"
        case "complete": return "Worker finished"
        case "interrupted", "cancelled": return "Interrupted"
        case "error": return "Worker reported an error"
        default: return heartbeat_dispatched_at == nil ? "Queued" : "Attempt recorded"
        }
    }

    /// Whether the attached worker is still running, queued or waiting.
    var workerIsActive: Bool {
        worker_status.map(ResidentWorker.activeStatuses.contains) ?? false
    }

    enum CodingKeys: String, CodingKey {
        case id, title, detail, status
        case created_at
        case updated_at, heartbeat_dispatched_at, worker_status, worker_response, worker_session_id
    }
}

struct ResidentBatch: Decodable, Identifiable {
    let id: String
    let goal: String
    let status: String
    let total: Int
    let done: Int
    let failed: Int?
}

struct ResidentHistoryEntry: Decodable {
    let id: String
    let role: String
    let content: String
    let createdAt: String?
    let failed: Bool?
    let turnId: String?

    /// Talk shows conversation turns only. Tool receipts, worker queue notices
    /// and other operational records belong in Work, not in the main thread.
    var isConversationTurn: Bool {
        guard ["user", "assistant"].contains(role) else { return false }
        let text = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return false }
        guard role == "assistant" else { return true }
        let lower = text.lowercased()
        if lower.hasPrefix("queued —") || lower.hasPrefix("queued -") { return false }
        if lower.hasPrefix("worker queued") || lower.hasPrefix("turn queued") { return false }
        if lower.contains("[harness queued]") || lower.contains("[tool receipt]") { return false }
        if lower.contains("worker `") && lower.hasPrefix("queued") { return false }
        return true
    }
}

private struct ResidentHistoryPayload: Decodable {
    let entries: [ResidentHistoryEntry]
}

struct ResidentTurnReply: Decodable {
    enum State: String, Decodable { case running, finished, missing }
    let state: State
    let entry: ResidentHistoryEntry?
}

struct ResidentPromptResult: Decodable {
    let turnId: String
    let acceptedAt: String?
    let correlatedHistory: Bool?

    func matchesReply(_ entry: ResidentHistoryEntry) -> Bool {
        entry.role == "assistant" &&
            entry.isConversationTurn &&
            (correlatedHistory != true || entry.turnId == turnId)
    }
}

struct DesktopStep: Decodable {
    let action: String
    let url: String?
    let key: String?
    let text: String?
    let x: Int?
    let y: Int?
    let lines: Int?
    let waitMs: Int?

    var summary: String {
        switch action {
        case "open": return "Open app"
        case "navigate": return "Open " + (url ?? "")
        case "read": return "Read text from the front window"
        case "key": return "Press " + (key ?? "")
        case "type": return "Type “" + (text ?? "") + "”"
        case "click", "move": return "\(action.capitalized) at \(x ?? 0), \(y ?? 0)"
        case "scroll": return "Scroll \(lines ?? 0) lines"
        default: return action
        }
    }
}

struct DesktopPressRequest: Decodable {
    let id: String
    let approvalId: String?
    let bundle: String
    let label: String
    let steps: [DesktopStep]?
}

struct ResidentQuestion: Decodable, Identifiable {
    struct Option: Decodable, Identifiable {
        let id: String
        let label: String
        let description: String
    }

    var id: String { requestId }
    let requestId: String
    let sessionId: String
    let question: String
    let options: [Option]
    let allowOther: Bool
}

struct ResidentStatus: Decodable {
    var profile: ResidentProfile
    let sessionId: String
    let pendingApprovals: Int
    var approvalCards: [ResidentApproval]? = nil
    var questions: [ResidentQuestion]? = nil
    var idempotentPrompts: Bool? = nil
    var replyByTurn: Bool? = nil
    let grants: [ResidentGrant]
    let coreMemoryCount: Int
    var daemon: ResidentDaemon? = nil
    var turnRunning: Bool? = nil
    var handoffs: [ResidentHandoff]? = nil
    var desktopActions: [DesktopPressRequest]? = nil
    var workers: [ResidentWorker]? = nil
    var life: ResidentLife? = nil
    var initiative: ResidentInitiative? = nil
    var selfModel: ResidentSelf? = nil

    enum CodingKeys: String, CodingKey {
        case profile, sessionId, pendingApprovals, approvalCards, questions
        case idempotentPrompts, replyByTurn, grants, coreMemoryCount, daemon
        case turnRunning, handoffs, desktopActions, workers, life, initiative
        case selfModel = "self"
    }
}

struct ResidentWorker: Decodable, Identifiable {
    /// A worker is worth surfacing while the gateway still considers it live.
    static let activeStatuses: Set<String> = [
        "running", "queued", "pending", "waiting_approval",
    ]

    let id: String
    let sessionId: String?
    let agent: String
    let task: String
    let status: String
    let response: String?

    var isActive: Bool { Self.activeStatuses.contains(status) }
}

/// A reviewed OpenSpec change, indexed by the harness. The markdown folder
/// remains the source; this is the Work projection and execution state.
struct PlanChange: Decodable, Identifiable {
    let id: String
    let change_id: String
    let title: String
    let summary: String
    let status: String
    let workspace_root: String
    let pr_url: String?
    let task_count: Int
    let done_count: Int
    let running_count: Int
    let updated_at: String?
    let approved_at: String?
    var proposal: String? = nil
    var design: String? = nil
    var specs: [PlanSpec]? = nil
    var tasks: [PlanTask]? = nil

    var progress: String { "\(done_count)/\(task_count)" }
    var isDraft: Bool { status == "draft" }
}

struct PlanSpec: Decodable, Identifiable {
    let capability: String
    let text: String

    var id: String { capability }
}

struct PlanTask: Decodable, Identifiable {
    let id: String
    let title: String
    let detail: String?
    let status: String
    let position: Int?
    let goal_id: String?
    let goal_status: String?
    let worker_status: String?
    let worker_response: String?
    let worker_session_id: String?
    let acceptance: [String]?
    let evidence: String?
    let depends_on: [String]?
    let blocked_by: [String]?
    let dependencies_done: Bool?
    let agent: String?
    let verify_command: String?
    let issue_url: String?

    var isDone: Bool { status == "done" }
    var isRunning: Bool { status == "running" }
    var workerComplete: Bool { worker_status == "complete" }
    var workerFinished: Bool {
        ["complete", "error", "interrupted", "cancelled"].contains(worker_status ?? "")
    }
}

struct McpServer: Decodable, Identifiable {
    let id: String
    let display_name: String
    let transport: String
    let endpoint: String
    let command: String
    let trust: String
    let state: String
    let error: String?
    let oauth: McpOAuthConfig?

    var isConnected: Bool { state == "connected" }
    var label: String {
        let value = display_name.trimmingCharacters(in: .whitespaces)
        if value.isEmpty { return id }
        // Older configs stored all-lowercase ids as display names.
        return value == value.lowercased() ? value.capitalized : value
    }
    var badge: String {
        switch state {
        case "connected": return "Connected"
        case "auth_required": return "Sign-in required"
        case "connecting": return "Connecting"
        default: return state.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }
}

struct McpOAuthConfig: Decodable {
    let client_mode: String?
}

struct McpPreview: Decodable {
    let digest: String
    let display: String?
}

struct McpOAuthPreview: Decodable {
    let previewId: String
    let digest: String
    let issuers: [String]?
    let review: McpOAuthReview?
}

struct McpOAuthReview: Decodable {
    let issuer: String
    let resource: String
    let requestedScopes: [String]
    let registrationMode: String
    let redirectUri: String
}

struct McpOAuthOperation: Decodable {
    let operationId: String
    let state: String
    let reasonCode: String?
}

struct McpOAuthStatus: Decodable {
    let auth: McpOAuthState
    let operation: McpOAuthOperation?
}

struct McpOAuthState: Decodable {
    let state: String
    let reasonCode: String?
}

struct PlanPublishResult: Decodable {
    struct Issue: Decodable {
        let taskId: String
        let url: String
    }

    let target: String
    let url: String?
    let published: [Issue]?
}

struct PlanArchiveResult: Decodable {
    let archived: Bool
    let change_id: String
    let path: String?
    let applied: [String]?
}

/// Durable self-model returned with `resident.status`. Every field is optional
/// so an older resident remains readable; the UI shows an honest empty state
/// instead of inventing a personality.
struct ResidentSelf: Decodable {
    struct Interest: Decodable {
        let topic: String?
        let strength: Double?
        let evidenceCount: Int?
        let lastExperiencedAt: String?
    }

    struct Opinion: Decodable {
        let topic: String?
        let stance: String?
        let confidence: Double?
        let evidenceCount: Int?
    }

    struct Intention: Decodable {
        let text: String?
        let projectId: String?
        let status: String?
        let createdAt: String?
    }

    struct Question: Decodable {
        let text: String?
        let projectId: String?
        let status: String?
        let createdAt: String?
    }

    struct Pattern: Decodable {
        let key: String?
        let note: String?
        let evidenceCount: Int?
        let firstSeenAt: String?
        let lastSeenAt: String?
    }

    struct Identity: Decodable {
        let name: String?
        let role: String?
        let values: [String]?
    }

    struct Reflection: Decodable {
        let completedCycles: Int?
        let restCycles: Int?
        let failedCycles: Int?
        let startedProjects: Int?
        let continuedProjects: Int?
        let finishedProjects: Int?
        let abandonedProjects: Int?
        let cyclesSinceRest: Int?
        let cyclesSinceReflection: Int?
        let reflectionNotes: Int?
        let lastReflectedAt: String?
        let lastActivityAt: String?
        let lastRestAt: String?
        let nextReflectionAt: String?
        let lastSummary: String?
        let lastInsights: [String]?
    }

    let version: Int?
    let updatedAt: String?
    let identity: Identity?
    let traits: [String: Double]?
    let interests: [Interest]?
    let opinions: [Opinion]?
    let intentions: [Intention]?
    let questions: [Question]?
    let patterns: [Pattern]?
    let reflection: Reflection?
    let reflectionDue: Bool?
    let motivation: [String: Double]?
}

/// The resident's bounded "worth sharing" queue. A card is shown only for a
/// real item whose state is `ready`; deferred items wait for their own time.
struct ResidentInitiative: Decodable {
    struct Item: Decodable, Identifiable {
        let id: String
        let kind: String?
        let summary: String?
        let reference: String?
        let evidence: [String: String]?
        let score: Double?
        let reason: String?
        let decision: String?
        let state: String?
        let status: String?
        let createdAt: String?
        let notBefore: String?
        let deliveredAt: String?
        let expiresAt: String?
    }

    struct Policy: Decodable {
        let minScore: Double?
        let cooldownSeconds: Int?
        let pendingTtlSeconds: Int?
        let deferMinutes: [Int]?
        let claimTimeoutSeconds: Int?
    }

    let pending: [Item]?
    let pendingCount: Int?
    let readyCount: Int?
    let deferredCount: Int?
    let sharedCount: Int?
    let nextReadyAt: String?
    let quietHours: Bool?
    let quietUntil: String?
    let lastSharedAt: String?
    let cooldownUntil: String?
    let policy: Policy?
}

struct ResidentEvent: Decodable, Identifiable {
    let id: String
    let source: String
    let kind: String
    let status: String
    let created_at: String?
}

struct NowPlayingState: Decodable {
    let available: Bool
    let state: String?
    let title: String?
    let artist: String?
    let album: String?
    let source: String?
    let elapsed: Double?
    let duration: Double?
    let artworkUrl: String?
    let artwork: String?
    let error: String?

    var isPlaying: Bool { state == "playing" }
    var hasTrack: Bool { !(title ?? "").isEmpty }
}

struct NowPlayingCommandResult: Decodable {
    let ok: Bool
    let source: String?
    let error: String?
}

struct ResidentMemory: Decodable, Identifiable {    var id: String { key }
    let key: String
    let value: String
    let category: String?
    let confidence: Double?
    let source: String?
    let pinned: Bool?
    let updated_at: String?
}

struct ResidentLife: Decodable {
    struct Project: Decodable, Identifiable {
        let id: String
        let title: String
        let interest: String
        let status: String
        let updated_at: String?
        let next_question: String?
        let observation: String?
        let reflection: String?
        let artifact: String?
        let revision: String?
        let engagements: Int?
        let last_activity_at: String?
    }

    struct Activity: Decodable {
        let id: String?
        let project_id: String?
        let status: String
        let artifact: String?
        let revision: String?
        let observation: String
        let reflection: String?
        let started_at: String?
        let finished_at: String?
        let error: String?
    }

    let enabled: Bool
    let authorized: Bool?
    let state: String
    let nextAt: String?
    let intervalSeconds: Int?
    let workspace: String?
    let reason: String?
    let dailyTokens: Int?
    let dailyCostMicros: Int?
    let storageBytes: Int?
    let projects: [Project]
    let recent: [Activity]
    var selfModel: ResidentSelf? = nil
    var initiative: ResidentInitiative? = nil

    enum CodingKeys: String, CodingKey {
        case enabled, authorized, state, nextAt, intervalSeconds, workspace, reason
        case dailyTokens, dailyCostMicros, storageBytes
        case projects, recent, initiative
        case selfModel = "self"
    }
}

struct ResidentHandoff: Decodable, Identifiable {
    let sessionId: String
    let title: String?
    let goal: String
    let summary: String
    let status: String

    var id: String { sessionId }
    var label: String {
        switch status {
        case "active": "In progress"
        case "waiting": "Waiting for you"
        case "completed": "Complete"
        case "expired": "Grant expired"
        case "returned": "Control returned"
        case "check_limit": "Check limit reached"
        default: status
        }
    }
}

private struct EmptyResult: Decodable {}

private struct RPCErrorPayload: Decodable {
    let message: String?
}

private struct HTTPFailure: Decodable {
    let detail: String
}

private struct RPCEnvelope<T: Decodable>: Decodable {
    let result: T?
    let error: RPCErrorPayload?
}

private final class DirectGatewayRequests: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

enum LocalGatewayHTTP {
    static let session = URLSession(
        configuration: .ephemeral, delegate: DirectGatewayRequests(), delegateQueue: nil
    )

    static func accepts(_ url: URL) -> Bool {
        guard let scheme = url.scheme, scheme == "http" || scheme == "https",
              let host = url.host()?.lowercased(), url.user() == nil, url.password() == nil,
              url.query() == nil, url.fragment() == nil else { return false }
        return ["127.0.0.1", "::1", "[::1]", "localhost"].contains(host)
    }
}

enum GatewayError: LocalizedError {
    case noToken
    case nonlocalEndpoint
    case http(Int)
    case rpc(String)
    case invalidResponse
    case replyTimeout
    case replyUnavailable
    case turnBusy
    case waitingForApproval

    static func connectionDetail(for error: Error) -> String {
        switch error {
        case GatewayError.noToken:
            return "Machina is setting up local access."
        case GatewayError.http(401), GatewayError.http(403):
            return "Machina couldn’t verify local access."
        case GatewayError.http(502), GatewayError.http(503), GatewayError.http(504):
            return "Machina’s gateway is still getting ready."
        case GatewayError.nonlocalEndpoint:
            return "Maki connects to the local Machina gateway."
        case GatewayError.invalidResponse, is DecodingError:
            return "Machina’s gateway returned an unexpected response."
        case is URLError:
            return "Waiting for the local Machina service."
        default:
            return "Couldn’t connect to Machina."
        }
    }

    var errorDescription: String? {
        switch self {
        case .noToken: return "No MACHINA_API_KEY or ~/.machina/notch.token"
        case .nonlocalEndpoint: return "This gateway connection must stay on this Mac."
        case .http(let code): return "Gateway HTTP \(code)"
        case .rpc(let message): return message
        case .invalidResponse: return "Invalid gateway response"
        case .replyTimeout: return "No new reply arrived within 90 seconds"
        case .replyUnavailable: return "The turn ended without a saved reply. Check any work it started before retrying."
        case .turnBusy: return "Maki is finishing another turn. Your draft is saved."
        case .waitingForApproval: return "Maki needs you to review an approval. Your draft is saved."
        }
    }
}

/// Small JSON-RPC client for the local Machina API.
///
/// The notch is a client of the same gateway as the TUI; it never owns the
/// engine. Resident methods are local-terminal capabilities, so the default
/// token is the notch token written by the resident setup.
struct GatewayClient {
    static let installedURL = URL(string: "http://127.0.0.1:8000")!
    var baseURL = GatewayClient.installedURL
    private static let logger = Logger(subsystem: "com.machina.notch", category: "gateway")

    static func setupPath(_ key: String) -> String? {
        guard let value = Bundle.main.object(forInfoDictionaryKey: key) as? String,
              value.hasPrefix("/") else { return nil }
        return value
    }

    private func apiKey() -> String? {
        let value = ProcessInfo.processInfo.environment["MACHINA_API_KEY"] ?? ""
        return value.isEmpty ? nil : value
    }

    private func notchToken() -> String? {
        let environment = ProcessInfo.processInfo.environment
        func setting(_ key: String) -> String? {
            let value = environment[key]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            return value.isEmpty ? nil : value
        }
        if let token = setting("MACHINA_NOTCH_TOKEN") { return token }
        let path: URL
        if let override = setting("MACHINA_NOTCH_TOKEN_FILE") ?? Self.setupPath("MachinaTokenFile") {
            path = URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
        } else {
            let home = setting("MACHINA_HOME").map {
                URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath, isDirectory: true)
            } ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".machina")
            path = home.appendingPathComponent("notch.token")
        }
        guard let value = try? String(contentsOf: path, encoding: .utf8) else { return nil }
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    func call<T: Decodable>(_ method: String, params: [String: Any] = [:]) async throws -> T {
        let started = Date()
        var stage = "credentials"
        var status = 0
        defer {
            let elapsed = Int(Date().timeIntervalSince(started) * 1_000)
            if stage == "complete" {
                Self.logger.debug("RPC \(method, privacy: .public) status=\(status) ms=\(elapsed)")
            } else {
                Self.logger.error("RPC \(method, privacy: .public) failed phase=\(stage, privacy: .public) status=\(status) ms=\(elapsed)")
            }
        }
        stage = "endpoint"
        guard LocalGatewayHTTP.accepts(baseURL) else { throw GatewayError.nonlocalEndpoint }
        stage = "credentials"
        let key = apiKey()
        let notch = notchToken()
        guard key != nil || notch != nil else { throw GatewayError.noToken }
        var request = URLRequest(url: baseURL.appendingPathComponent("rpc"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let key {
            request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        }
        if let notch {
            request.setValue(notch, forHTTPHeaderField: "X-Machina-Notch")
        }
        request.httpBody = try JSONSerialization.data(
            withJSONObject: ["method": method, "params": params]
        )
        stage = "transport"
        let (data, response) = try await LocalGatewayHTTP.session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw GatewayError.invalidResponse }
        status = http.statusCode
        stage = "HTTP"
        if method == "resident.prompt", http.statusCode == 409 { throw GatewayError.turnBusy }
        if http.statusCode == 401 || http.statusCode == 403 { throw GatewayError.http(http.statusCode) }
        if (502...504).contains(http.statusCode) { throw GatewayError.http(http.statusCode) }
        guard (200..<300).contains(http.statusCode) else {
            if let reason = try? JSONDecoder().decode(HTTPFailure.self, from: data) {
                throw GatewayError.rpc(reason.detail)
            }
            throw GatewayError.http(http.statusCode)
        }
        stage = "response decoding"
        let envelope = try JSONDecoder().decode(RPCEnvelope<T>.self, from: data)
        if let error = envelope.error {
            throw GatewayError.rpc(error.message ?? "RPC failed")
        }
        guard let result = envelope.result else { throw GatewayError.invalidResponse }
        stage = "complete"
        return result
    }

    func cancelTurn(sessionID: String, turnID: String) async throws -> Bool {
        struct Payload: Decodable { let cancelled: Bool }
        let result: Payload = try await call("resident.prompt.cancel", params: [
            "sessionId": sessionID, "turnId": turnID
        ])
        return result.cancelled
    }

    func claimDesktopPress(_ id: String) async throws -> String? {
        struct Payload: Decodable { let token: String? }
        let result: Payload = try await call("resident.desktop.claim", params: ["id": id])
        return result.token
    }

    func finishDesktopPress(_ id: String, token: String, outcome: String, stepsDone: Int? = nil, observation: String? = nil) async throws {
        struct Payload: Decodable { let accepted: Bool }
        var params: [String: Any] = ["id": id, "token": token, "outcome": outcome]
        if let stepsDone { params["stepsDone"] = stepsDone }
        if let observation { params["observation"] = observation }
        let receipt: Payload = try await call("resident.desktop.finish", params: params)
        guard receipt.accepted else { throw GatewayError.rpc("Desktop receipt was not accepted.") }
    }

    func setHeartbeatPaused(_ paused: Bool, sessionID: String) async throws {
        struct RawProfile: Decodable {
            let paused: Bool
            let session_id: String?
        }
        struct Payload: Decodable { let profile: RawProfile }
        let result: Payload = try await call("resident.profile.set", params: ["paused": paused])
        guard result.profile.session_id == sessionID, result.profile.paused == paused else {
            throw GatewayError.rpc("Maki’s heartbeat update could not be confirmed.")
        }
    }

    func setPersonalActivity(_ enabled: Bool) async throws -> ResidentLife {
        struct Payload: Decodable { let life: ResidentLife }
        let payload: Payload = try await call("resident.profile.set", params: [
            "personalLife": ["enabled": enabled]
        ])
        return payload.life
    }

    func updatePersonalLife(
        enabled: Bool,
        intervalSeconds: Int? = nil,
        dailyTokens: Int? = nil,
        dailyCostMicros: Int? = nil
    ) async throws -> ResidentLife? {
        struct Payload: Decodable { let life: ResidentLife? }
        var personal: [String: Any] = ["enabled": enabled]
        if let intervalSeconds { personal["intervalSeconds"] = intervalSeconds }
        if let dailyTokens { personal["dailyTokens"] = dailyTokens }
        if let dailyCostMicros { personal["dailyCostMicros"] = dailyCostMicros }
        let payload: Payload = try await call(
            "resident.profile.set",
            params: ["personalLife": personal]
        )
        return payload.life
    }

    func killResident() async throws -> (revoked: Int, paused: Bool) {
        struct Payload: Decodable {
            let revokedGrants: Int
            let paused: Bool
        }
        let payload: Payload = try await call("resident.kill")
        return (payload.revokedGrants, payload.paused)
    }

    func updateSelf(
        name: String? = nil,
        role: String? = nil,
        values: [String]? = nil,
        traits: [String: Double]? = nil
    ) async throws -> ResidentSelf? {
        struct Payload: Decodable {
            let model: ResidentSelf?
            enum CodingKeys: String, CodingKey { case model = "self" }
        }
        var params: [String: Any] = [:]
        if let name { params["name"] = name }
        if let role { params["role"] = role }
        if let values { params["values"] = values }
        if let traits { params["traits"] = traits }
        let payload: Payload = try await call("resident.self.set", params: params)
        return payload.model
    }

    func correctInterest(
        topic: String, strength: Double? = nil, remove: Bool = false
    ) async throws -> ResidentSelf? {
        struct Payload: Decodable {
            let model: ResidentSelf?
            enum CodingKeys: String, CodingKey { case model = "self" }
        }
        var interest: [String: Any] = ["topic": topic, "remove": remove]
        if let strength { interest["strength"] = strength }
        let payload: Payload = try await call(
            "resident.self.set",
            params: ["interest": interest]
        )
        return payload.model
    }

    func events(limit: Int = 20) async throws -> [ResidentEvent] {
        struct Payload: Decodable { let events: [ResidentEvent] }
        let payload: Payload = try await call("resident.events", params: ["limit": limit])
        return payload.events
    }

    func nowPlaying() async throws -> NowPlayingState {
        try await call("nowplaying.get")
    }

    func nowPlayingCommand(_ action: String) async throws -> NowPlayingCommandResult {
        try await call("nowplaying.command", params: ["action": action])
    }

    func memories(limit: Int = 24) async throws -> [ResidentMemory] {        struct Payload: Decodable { let memory: [ResidentMemory] }
        let payload: Payload = try await call("resident.memory.get", params: ["limit": limit])
        return payload.memory
    }

    func setMemory(
        key: String,
        value: String,
        category: String? = nil,
        confidence: Double? = nil,
        pinned: Bool? = nil
    ) async throws -> ResidentMemory {
        struct Payload: Decodable { let entry: ResidentMemory }
        var params: [String: Any] = ["key": key, "value": value]
        if let category { params["category"] = category }
        if let confidence { params["confidence"] = confidence }
        if let pinned { params["pinned"] = pinned }
        let payload: Payload = try await call("resident.memory.set", params: params)
        return payload.entry
    }

    func forgetMemory(key: String) async throws -> Bool {
        struct Payload: Decodable { let removed: Bool }
        let payload: Payload = try await call("resident.memory.forget", params: ["key": key])
        return payload.removed
    }

    func addMemory(
        value: String,
        key: String? = nil,
        category: String = "fact",
        pinned: Bool = false
    ) async throws -> ResidentMemory {
        struct Payload: Decodable { let entry: ResidentMemory }
        var params: [String: Any] = [
            "value": value, "category": category, "pinned": pinned,
        ]
        if let key, !key.isEmpty { params["key"] = key }
        let payload: Payload = try await call("resident.memory.add", params: params)
        return payload.entry
    }

    func pendingDesktopActions(approvalID: String? = nil) async throws -> [DesktopPressRequest] {
        struct Payload: Decodable { let actions: [DesktopPressRequest] }
        let params = approvalID.map { ["approvalId": $0] } ?? [:]
        let result: Payload = try await call("resident.desktop.pending", params: params)
        return result.actions
    }

    func desktopActionIsActive(_ id: String, token: String) async throws -> Bool {
        struct Payload: Decodable { let active: Bool }
        let result: Payload = try await call("resident.desktop.active", params: ["id": id, "token": token])
        return result.active
    }

    func revokeResidentGrant(_ id: String) async throws -> Bool {
        struct Result: Decodable { let revoked: Bool }
        let response: Result = try await call("resident.grant.revoke", params: ["grantId": id])
        return response.revoked
    }

    /// Record the operator's answer to a real sharing candidate. `status` is
    /// `shared`, `dismissed` or `deferred`; deferred items stay durable and
    /// become ready again after `deferMinutes`.
    func resolveInitiative(
        id: String, status: String, deferMinutes: Int? = nil
    ) async throws -> ResidentInitiative {
        struct Payload: Decodable { let initiative: ResidentInitiative }
        var params: [String: Any] = ["id": id, "status": status]
        if let deferMinutes { params["deferMinutes"] = deferMinutes }
        let result: Payload = try await call("resident.initiative.resolve", params: params)
        return result.initiative
    }

    func status(includeApprovals: Bool = false, includeQuestions: Bool = false) async throws -> ResidentStatus {
        try await call("resident.status", params: ["includeApprovals": includeApprovals, "includeQuestions": includeQuestions])
    }

    func answerQuestion(_ question: ResidentQuestion, answer: String?) async throws {
        var params: [String: Any] = ["sessionId": question.sessionId, "requestId": question.requestId]
        if let answer {
            params["answer"] = answer
        } else {
            params["cancelled"] = true
        }
        let _: EmptyResult = try await call("question.answer", params: params)
    }

    func setGoal(id: String, status: String) async throws {
        struct Payload: Decodable { let changed: Bool }
        let result: Payload = try await call(
            "resident.goal.set",
            params: ["goalId": id, "status": status]
        )
        guard result.changed else { throw GatewayError.rpc("This task is no longer available.") }
    }

    func clearGoalHistory() async throws -> Int {
        struct Payload: Decodable { let cleared: Int }
        let payload: Payload = try await call(
            "resident.goal.clear",
            params: ["confirm": true]
        )
        return payload.cleared
    }

    /// Local-only transcript clear. The gateway refuses non-notch transports
    /// and keeps memories, projects, Work and Maki's self-model untouched.
    func clearChat(sessionId: String) async throws -> Int {
        struct Payload: Decodable { let cleared: Int }
        let payload: Payload = try await call(
            "resident.chat.clear",
            params: ["sessionId": sessionId, "confirm": true]
        )
        return payload.cleared
    }

    func setPersonalProject(id: String, status: String) async throws -> ResidentLife {
        struct Receipt: Decodable { let id: String; let status: String }
        struct Payload: Decodable { let life: ResidentLife; let project: Receipt }
        let result: Payload = try await call("resident.profile.set", params: [
            "personalProject": ["id": id, "status": status]
        ])
        guard result.project.id == id, result.project.status == status else {
            throw GatewayError.rpc("The update couldn’t be confirmed. Check the project before retrying.")
        }
        return result.life
    }

    func goals(status: String? = nil) async throws -> [ResidentGoal] {
        struct Payload: Decodable { let goals: [ResidentGoal] }
        var params: [String: Any] = [:]
        if let status { params["status"] = status }
        let payload: Payload = try await call("resident.goal.list", params: params)
        return payload.goals
    }

    func createGoal(title: String, detail: String = "") async throws -> ResidentGoal {
        struct Payload: Decodable { let goal: ResidentGoal }
        let payload: Payload = try await call(
            "resident.goal.create",
            params: ["title": title, "detail": detail]
        )
        return payload.goal
    }

    func batches(limit: Int = 20) async throws -> [ResidentBatch] {
        struct Payload: Decodable { let batches: [ResidentBatch] }
        let payload: Payload = try await call("resident.batch.list", params: ["limit": limit])
        return payload.batches
    }

    func mcpServers() async throws -> [McpServer] {
        struct Payload: Decodable { let servers: [McpServer] }
        let payload: Payload = try await call("mcp.list")
        return payload.servers
    }

    func configureMcp(
        id: String,
        displayName: String,
        endpoint: String,
        oauth: Bool = false
    ) async throws {
        struct Payload: Decodable { let server: McpServer }
        var config: [String: Any] = [
            "id": id,
            "display_name": displayName,
            "kind": "mcp",
            "enabled": true,
            "transport": "streamable_http",
            "endpoint": endpoint,
            "trust": "trusted_read",
            "connect_timeout": 15.0,
            "call_timeout": 60.0,
        ]
        if oauth {
            config["oauth"] = ["client_mode": "auto"]
        }
        let _: Payload = try await call("mcp.configure", params: ["config": config])
    }

    func previewMcp(_ id: String, sessionId: String) async throws -> McpPreview {
        try await call("mcp.preview", params: ["id": id, "sessionId": sessionId])
    }

    func connectMcp(_ id: String, sessionId: String, digest: String) async throws {
        struct Payload: Decodable { let server: McpServer }
        let _: Payload = try await call(
            "mcp.connect",
            params: ["id": id, "sessionId": sessionId, "digest": digest]
        )
    }

    func previewMcpOAuth(
        _ id: String,
        sessionId: String,
        issuer: String? = nil
    ) async throws -> McpOAuthPreview {
        var params: [String: Any] = ["id": id, "sessionId": sessionId]
        if let issuer { params["issuer"] = issuer }
        return try await call("mcp.oauth.preview", params: params)
    }

    func startMcpOAuth(
        _ id: String,
        sessionId: String,
        previewId: String,
        digest: String
    ) async throws -> McpOAuthOperation {
        struct Payload: Decodable { let operation: McpOAuthOperation }
        let payload: Payload = try await call("mcp.oauth.start", params: [
            "id": id, "sessionId": sessionId, "previewId": previewId, "digest": digest,
        ])
        return payload.operation
    }

    func mcpOAuthAuth(
        _ id: String,
        sessionId: String
    ) async throws -> McpOAuthState {
        struct Payload: Decodable { let auth: McpOAuthState }
        let payload: Payload = try await call("mcp.oauth.status", params: [
            "id": id, "sessionId": sessionId,
        ])
        return payload.auth
    }

    func mcpOAuthStatus(
        _ id: String,
        sessionId: String,
        operationId: String
    ) async throws -> McpOAuthStatus {
        try await call("mcp.oauth.status", params: [
            "id": id, "sessionId": sessionId, "operationId": operationId,
        ])
    }

    func openMcpOAuth(
        _ id: String,
        sessionId: String,
        operationId: String
    ) async throws -> Bool {
        struct Payload: Decodable { let opened: Bool }
        let payload: Payload = try await call("mcp.oauth.open", params: [
            "id": id, "sessionId": sessionId, "operationId": operationId,
        ])
        return payload.opened
    }

    func mcpOAuthURL(
        _ id: String,
        sessionId: String,
        operationId: String
    ) async throws -> String {
        struct Payload: Decodable { let authorizationUrl: String }
        let payload: Payload = try await call("mcp.oauth.url", params: [
            "id": id, "sessionId": sessionId, "operationId": operationId,
        ])
        return payload.authorizationUrl
    }

    func cancelMcpOAuth(
        _ id: String,
        sessionId: String,
        previewId: String? = nil,
        operationId: String? = nil
    ) async throws {
        var params: [String: Any] = ["id": id, "sessionId": sessionId]
        if let previewId { params["previewId"] = previewId }
        if let operationId { params["operationId"] = operationId }
        struct Payload: Decodable { let cancelled: Bool }
        let _: Payload = try await call("mcp.oauth.cancel", params: params)
    }

    func disconnectMcp(_ id: String) async throws {
        struct Payload: Decodable { let server: McpServer }
        let _: Payload = try await call("mcp.disconnect", params: ["id": id])
    }

    func removeMcp(_ id: String) async throws {
        struct Payload: Decodable { let removed: Bool }
        let _: Payload = try await call("mcp.remove", params: ["id": id])
    }

    func plans(includeArchived: Bool = false) async throws -> [PlanChange] {
        struct Payload: Decodable { let changes: [PlanChange] }
        let payload: Payload = try await call(
            "plan.list",
            params: ["includeArchived": includeArchived]
        )
        return payload.changes
    }

    func planDetail(_ changeID: String, workspaceRoot: String? = nil) async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        var params: [String: Any] = ["changeId": changeID]
        if let workspaceRoot { params["workspaceRoot"] = workspaceRoot }
        let payload: Payload = try await call("plan.detail", params: params)
        return payload.change
    }

    func approvePlan(_ changeID: String, workspaceRoot: String? = nil) async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        var params: [String: Any] = ["changeId": changeID]
        if let workspaceRoot { params["workspaceRoot"] = workspaceRoot }
        let payload: Payload = try await call("plan.approve", params: params)
        return payload.change
    }

    func startPlanTask(_ taskID: String) async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        let payload: Payload = try await call("plan.task.start", params: ["taskId": taskID])
        return payload.change
    }

    func finishPlanTask(_ taskID: String, evidence: String = "") async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        let payload: Payload = try await call(
            "plan.task.done",
            params: ["taskId": taskID, "evidence": evidence]
        )
        return payload.change
    }

    func cancelPlanTask(_ taskID: String) async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        let payload: Payload = try await call("plan.task.cancel", params: ["taskId": taskID])
        return payload.change
    }

    func retryPlanTask(_ taskID: String) async throws -> PlanChange {
        struct Payload: Decodable { let change: PlanChange }
        let payload: Payload = try await call("plan.task.retry", params: ["taskId": taskID])
        return payload.change
    }

    func clearPlans(scope: String = "all") async throws -> Int {
        struct Payload: Decodable { let cleared: Int }
        let payload: Payload = try await call(
            "plan.clear", params: ["scope": scope, "confirm": true]
        )
        return payload.cleared
    }

    func archivePlan(_ changeID: String, workspaceRoot: String? = nil) async throws -> PlanArchiveResult {
        var params: [String: Any] = ["changeId": changeID, "confirm": true]
        if let workspaceRoot { params["workspaceRoot"] = workspaceRoot }
        return try await call("plan.archive", params: params)
    }

    func publishPlan(
        _ changeID: String,
        workspaceRoot: String?,
        target: String
    ) async throws -> PlanPublishResult {
        var params: [String: Any] = ["changeId": changeID, "target": target, "confirm": true]
        if let workspaceRoot { params["workspaceRoot"] = workspaceRoot }
        return try await call("plan.publish", params: params)
    }

    func approvals(sessionId: String? = nil) async throws -> [ResidentApproval] {
        struct Payload: Decodable { let approvals: [ResidentApproval] }
        let params = sessionId.map { ["sessionId": $0] } ?? [:]
        let payload: Payload = try await call("resident.approval.list", params: params)
        return payload.approvals
    }

    /// Per-session approval records include the reviewable proposal and
    /// `content_preview`; the resident listing is intentionally lean.
    func richApprovals(sessionId: String) async throws -> [ResidentApproval] {
        struct Payload: Decodable { let approvals: [ResidentApproval] }
        let payload: Payload = try await call(
            "approvals.list",
            params: ["sessionId": sessionId]
        )
        return payload.approvals
    }

    func resolve(requestId: String, sessionId: String, verdict: String, connectorDigest: String? = nil) async throws {
        var params: [String: Any] = ["requestId": requestId, "sessionId": sessionId, "verdict": verdict]
        if let connectorDigest {
            params["rememberConnector"] = true
            params["expectedDigest"] = connectorDigest
        }
        let _: EmptyResult = try await call("resident.approval.resolve", params: params)
    }

    func prompt(
        sessionId: String, text: String, image: Data? = nil, screenText: String? = nil,
        clientRequestId: UUID? = nil
    ) async throws -> ResidentPromptResult {
        var params: [String: Any] = ["sessionId": sessionId, "text": text]
        if let clientRequestId { params["clientRequestId"] = clientRequestId.uuidString }
        if let image {
            params["images"] = [
                [
                    "mediaType": "image/jpeg",
                    "data": image.base64EncodedString(),
                    "name": "screen.jpg",
                ]
            ]
        }
        if let screenText { params["screenText"] = screenText }
        return try await call("resident.prompt", params: params)
    }

    func context(_ payload: [String: String]) async throws {
        let _: EmptyResult = try await call("resident.context", params: payload)
    }

    func history(sessionId: String, limit: Int = 20) async throws -> [ResidentHistoryEntry] {
        let payload: ResidentHistoryPayload = try await call(
            "session.history",
            params: ["sessionId": sessionId, "limit": limit]
        )
        return payload.entries
    }

    func reply(sessionId: String, turnId: String) async throws -> ResidentTurnReply {
        try await call("resident.reply", params: ["sessionId": sessionId, "turnId": turnId])
    }
}
