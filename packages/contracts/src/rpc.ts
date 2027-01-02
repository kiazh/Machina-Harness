// Wire types for the UI <-> gateway JSON-RPC protocol.
// Spec: communications/ui-gateway-protocol.md (gateway side: machina/gateway/server.py).

export interface SessionInfo {
    workspaceRoot?:string;
	id: string;
	title: string;
	model: string;
	provider: string;
	status: string;
	lastActivity: string | null;
	/** Delegating session id for child sessions; null/absent for roots. */
	parentSessionId?: string | null;
	/** A user-created fork starts its own family. */
	isFork?: boolean;
	/** External harness backing this child chat (two-way harness session). */
	harnessPlatform?: string;
	/** Maki's resident profile session; hidden from the Harness list by default. */
	isResident?: boolean;
}

export interface InitializeResult {
	protocolVersion?: 1 | 2;
	version: string;
	model: string;
	provider: string;
	/** Redacted display value (basename) for the footer. */
	cwd: string;
	/** Absolute launch directory; only present when the caller authenticated. */
	cwdFull?: string;
	branch: string;
}

export interface HistoryEntry {
	role: "user" | "assistant" | "tool" | "system";
	content: string;
	tool?: string;
}
export interface ConversationHistoryEntry extends HistoryEntry {
    id:string;
    createdAt:string|null;
    truncated?:boolean;
}
export interface ConversationHistoryResult {
    entries:ConversationHistoryEntry[];
    nextCursor:string|null;
    unsearchedCount?:number;
}

export interface SessionResult {
	session: SessionInfo;
}

export interface SessionListResult {
	nextCursor?: string;
	sessions: SessionInfo[];
}

export interface ResumeResult {
	session: SessionInfo;
	history: HistoryEntry[];
}

export interface RecallHit {
	sessionId: string;
	chunkId: string | null;
	title: string | null;
	source: "live" | "archive" | "title";
	preview: string;
	score: number;
	occurredAt: string | null;
}

export interface RecallMessage {
	sessionId: string;
	chunkId: string;
	type: string;
	source: "live" | "archive";
	payload: Record<string, unknown>;
	occurredAt: string | null;
}

export interface RecallResult { hits: RecallHit[] }
export interface RecallWindowResult { messages: RecallMessage[] }

export interface ConfigResult {
	model: string;
	provider: string;
}

export interface ConfigSetResult extends ConfigResult {
	key: string;
	value: unknown;
}

export interface ConfigGetResult {
	config: Record<string, unknown>;
	secrets: string[];
}

export interface ModeResult {
	mode: string;
	backend: string;
	scope?: string;
	default?: string;
	session_mode?: string | null;
}

export interface ApprovalInfo {
	request_id: string;
	operation: string;
	target: string;
	agent_id: string;
	status: string;
}

export interface ApprovalsListResult {
	approvals: ApprovalInfo[];
}

export interface PolicyRuleInfo {
	action: string;
	resource: string;
	effect: "allow" | "ask" | "deny";
	source: string;
}

export interface PolicyListResult {
	rules: PolicyRuleInfo[];
	count: number;
}

export interface PluginInfo {
	apiVersion: string;
	id: string;
	version: string;
	entrypoint: string;
	description: string;
	capabilities: string[];
}

export interface PluginsResult {
	directory: string;
	plugins: PluginInfo[];
}

export interface EffectiveCredentialState {
	effectiveSet?: boolean | null;
	effectiveSource?: string;
	effectiveUpdated?: boolean;
	message?: string;
}

export interface SecretInfo extends EffectiveCredentialState {
	key: string;
	description: string;
	set: boolean;
	liveSet: boolean;
}

export interface SecretsListResult {
	secrets: SecretInfo[];
	envFile: string;
}

export interface SecretsSetResult extends EffectiveCredentialState {
	key: string;
	set: boolean;
	persisted: boolean;
	envFile: string | null;
}

// ─── Provider model catalogs (models.list / models.setEffort) ──────────────

/** One model row from the provider catalog (chatgpt: efforts + windows). */
export interface ModelCatalogInfo {
	id: string;
	displayName?: string;
	description?: string;
	/** Per-model reasoning efforts (wire-valid; from THAT model's entry). */
	efforts?: string[];
	advertisedEfforts?: string[];
	defaultEffort?: string | null;
	contextWindow?: number | null;
	maxContextWindow?: number | null;
	source?: string;
}

export interface ModelsListResult {
	provider: string;
	/** "live" | "codex-cache" | "fallback" | "cache" | "none". */
	source: string;
	models: ModelCatalogInfo[];
	/** Why live discovery did not answer (honest fallback reporting). */
	fetchError: string | null;
	fetchedAt?: string | null;
}

export interface EffortSetResult {
	provider: string;
	model: string;
	effort: string | null;
	supported: string[];
}

// ─── User-added providers (providers.list / providers.add / providers.remove)

export interface ProviderInfo {
	name: string;
	kind: "builtin" | "named";
	selected: boolean;
	baseUrl?: string | null;
	keySet?: boolean;
	keylessLocal?: boolean;
	apiKeyEnv?: string | null;
	modelsCount?: number;
	modelsFetchedAt?: string | null;
}

export interface RoutingInfo {
	mode: "multi_auto" | "multi_pinned" | "single";
	modelSelection: "auto" | "pinned";
	autoParallel: boolean;
	singleModelAutoParallel: boolean;
}

export interface ProvidersListResult {
	selected: string;
	providers: ProviderInfo[];
	routing?: RoutingInfo;
}

export interface ProviderAddResult {
	provider: string;
	baseUrl: string;
	apiKeyEnv: string;
	keySet: boolean;
	keySaved: boolean;
	models: ModelCatalogInfo[];
	fetchError: string | null;
}

/** Exactly what `providers.remove` cleaned (absent on older gateways). */
export interface ProviderCleanup {
	storeEntry: boolean;
	/** Derived env name when the provider had one (never a value). */
	apiKeyEnv: string | null;
	/** True when the `.env` line existed and was deleted. */
	envLineRemoved: boolean;
	/** True when the live process env var was set and removed. */
	envVarRemoved: boolean;
	cachedModels: number;
	/** Dynamic-registry membership dropped with the store entry. */
	registryEntry: boolean;
}

export interface ProviderRemoveResult {
	provider: string;
	removed: boolean;
	selected: string;
	switchedTo: string | null;
	/** Model after an active-provider fallback (null when unchanged/absent). */
	modelResetTo?: string | null;
	cleanup?: ProviderCleanup;
}

export interface MemoryInfo {
	id: string;
	content: string;
	category: string;
	importance: number;
	accessCount: number;
	createdAt: string | null;
	sessionId: string | null;
	score?: number;
}

export interface PendingMemoryInfo {
	id: string;
	content: string;
	category: string;
	importance: number;
	redactions: string[];
	status: string;
	createdAt: string | null;
}

export interface SkillInfo {
	name: string;
	description: string;
	triggers: string[];
	version: string;
	sourceType: string;
	usageCount: number;
	enabled: boolean;
	content?: string;
}

export interface LearningReviewInfo {
	id: string;
	sessionId: string;
	agentId: string;
	status: string;
	name: string | null;
	description: string | null;
	triggers: string[];
	content: string | null;
	reason: string;
	/** Published by the reviewer itself (auto-apply); absent on old servers. */
	autoApplied?: boolean;
}

export interface ProfileInfo {
	userId: string;
	displayName: string;
	preferences: Record<string, unknown>;
	interactionCount: number;
	topTopics: Array<{ topic: string; count: number }>;
	updatedAt: string | null;
}

export interface ContextResult {
	chunks: Array<{ type: string; agent: string; tokens: number; createdAt: string | null; preview: string }>;
	totalTokens: number;
	budget: number;
	goal: string | null;
}

export type CompressResult =
	| { compressed: false }
	| {
			compressed: true;
			originalCount: number;
			newCount: number;
			originalTokens: number;
			compressedTokens: number;
			ratio: number;
			method: string;
		};

export interface StatusResult {
	postgres: string;
	sessions: number;
	contextChunks: number;
	memories: number;
	pendingMemories: number;
	tools: string[];
	openrouterKeySet: boolean;
	model: string;
	provider: string;
}

export interface AgentInfo {
	name: string;
	description: string;
	systemPrompt: string;
	tools: string[];
	model: string | null;
	provider: string | null;
	source: string;
}

export interface DelegationResult {
	agent: string;
	task: string;
	response: string;
	sessionId: string;
	tokens: number;
	iterations: number;
	status: string;
    needsApproval?: Record<string, string>[];
}

export interface AgentMessage {
	id: string;
	fromAgent: string;
	toAgent: string;
	task: string;
	response: string;
	status: string;
	tokens: number;
	createdAt: string | null;
}

export interface AgentHistoryResult {
	messages: AgentMessage[];
}

export interface AgentSaveResult {
	agent: AgentInfo;
}

export interface ProfileListResult {
	profiles: ProfileInfo[];
}

export interface CacheCapability {
	provider: string;
	model: string;
	mode: "explicit" | "implicit" | "none";
	supported: boolean;
	label: string;
	usageFields: string[];
	verifiedAt: string;
	note: string;
}

export interface UsageView {
	requests: number;
	accountedTokens: number;
	chargedRequests: number;
	chargedTokens: number;
	knownPromptTokens: number;
	knownCompletionTokens: number;
	cacheReadTokens: number;
	cacheWriteTokens: number;
	cacheCapability: CacheCapability | null;
	exactCacheHits: number;
	unknownCalls: number;
	estimatedCalls: number;
	acceptedCompletions: number;
	knownCostUsd: number;
	unknownCostCalls: number;
	costPerAcceptedCompletionUsd: number | null;
	requestLimit: number | null;
	tokenLimit: number | null;
	requestsRemaining: number | null;
	tokensRemaining: number | null;
}

export interface UsageResult {
	sessionId: string;
	agentId: string;
	cache: CacheCapability | null;
	session: UsageView;
	agent: UsageView;
}

/** One calendar day in the /usage heatmap (local timezone). */
export interface UsageDailyPoint {
	date: string;
	tokens: number;
}

export interface UsageModelRow {
	provider: string;
	model: string;
	requests: number;
	tokens: number;
}

export interface UsageSkillRow {
	name: string;
	uses: number;
	views: number;
	sourceType: string;
	enabled: boolean;
}

export interface UsageSkillsReport {
	total: number;
	enabled: number;
	neverUsed: number;
	explored: number;
	uses: number;
	views: number;
	top: UsageSkillRow[];
	/** Every skill, most used first (the Skills tab). */
	items: UsageSkillRow[];
}

export interface ResidentProfileView {
	key: string;
	name: string;
	persona: string;
	autonomyMode: "ask" | "auto-safe" | "full";
	sharedMemory: boolean;
	paused: boolean;
	createdAt?: string;
}

export interface ResidentGrantView {
	id: string;
	scope: { operations?: string[]; sessions?: string[]; targets?: string[]; workers?: boolean };
	maxActions: number | null;
	actionsUsed: number;
	expiresAt: string | null;
	revokedAt: string | null;
	createdBy: string;
	reason: string;
	createdAt: string | null;
}

export interface ResidentApprovalView {
	request_id: string;
	session_id: string;
	turn_id: string | null;
	agent_id: string;
	operation: string;
	target: string;
	digest: string;
	status: string;
	created_at: string | null;
}

export interface ResidentDaemonView {
	running: boolean;
	intervalSeconds: number;
	lastTick: string | null;
	lastError: string;
}

export interface ResidentStatusResult {
	profile: ResidentProfileView;
	sessionId: string;
	pendingApprovals: number;
	grants: ResidentGrantView[];
	coreMemoryCount: number;
	daemon: ResidentDaemonView;
	life?: ResidentLifeView;
	replyByTurn?: boolean;
	turnRunning?: boolean;
	handoffs?: ResidentHandoffView[];
}

export interface ResidentHandoffView {
	sessionId: string;
	title: string | null;
	goal: string;
	summary: string;
	status: "active" | "waiting" | "completed" | "expired" | "returned" | "check_limit";
}

export interface ResidentLifeView {
	enabled: boolean;
	authorized?: boolean;
	state: "disabled" | "resting" | "working";
	nextAt?: string;
	reason?: string;
	workspace?: string;
	projects: { id: string; title: string; interest: string; status: string; artifact?: string | null; revision?: string | null }[];
	recent: { status: string; artifact: string | null; observation: string }[];
}

export interface ResidentMemoryEntry {
	key: string;
	value: string;
	category: string;
	confidence: number;
	source: string;
	pinned: boolean;
	updated_at: string | null;
}

export interface ResidentSetupResult {
	operatorName: string | null;
	hasContactEmail: boolean;
}

export interface ResidentMemoryResult {
	memory: ResidentMemoryEntry[];
}

export interface ResidentApprovalListResult {
	approvals: ResidentApprovalView[];
}

export interface ResidentRuleView {
	id: string;
	rule: string;
	category: string;
	confidence: number;
	status: "proposed" | "active" | "retired";
	version: number;
	approvedBy: string;
}

export interface ResidentRuleListResult {
	rules: ResidentRuleView[];
}

export interface ResidentBatchView {
	id: string;
	goal: string;
	status: string;
	total: number;
	done: number;
	failed: number;
	createdAt: string | null;
}

export interface ResidentBatchListResult {
	batches: ResidentBatchView[];
}

export interface ResidentGrantListResult {
	grants: ResidentGrantView[];
}

/** Aggregated dashboard for `/usage` (usage.report). */
export interface UsageReportResult {
	generatedAt: string;
	timezone: string;
	days: number;
	account: { name: string; email: string | null; plan: string } | null;
	lifetimeTokens: number;
	peakTokens: number;
	longestChatSeconds: number;
	currentStreakDays: number;
	longestStreakDays: number;
	totalChats: number;
	totalRequests: number;
	activeSessions: number;
	daily: UsageDailyPoint[];
	models: UsageModelRow[];
	skills: UsageSkillsReport;
}

export interface JobInfo {
	id: string;
	name: string;
	kind: string;
	sessionId: string | null;
	agent: string;
	prompt: string;
	intervalSeconds: number;
	cronExpression?: string | null;
	model?: string | null;
	provider?: string | null;
	noAgent?: boolean;
	scriptPath?: string | null;
	enabled: boolean;
	status: string;
	lastRunAt: string | null;
	nextRunAt: string | null;
	lastError: string | null;
	runCount: number;
}

export type { GatewayEvent } from "./events.js";

/** Error returned by the gateway for a failed request. */
export class RpcError extends Error {
	readonly code: number;

	constructor(code: number, message: string) {
		super(message);
		this.name = "RpcError";
		this.code = code;
	}
}

// Application error codes (see protocol spec).
export const DATABASE_UNAVAILABLE = 1001;
export const SESSION_NOT_FOUND = 1002;
export const TURN_IN_PROGRESS = 1003;
export const OPERATION_FAILED = 1004;
export const UNAUTHORIZED = 1005;
export interface RsiStatus {
	enabled: boolean;
	revision: number;
	trial: { revision: number; ratings: number; required: number } | null;
	observations: number;
	automatic_observations: number;
	human_ratings: number;
	skill_weights: Record<string, number>;
	tool_weights: Record<string, number>;
	history: Array<{ revision: number; reason: string; status: string; created_at: string }>;
}

/** Sanitized public connector inventory from the shared harness runtime. */
export interface MCPServerView {
 id: string;
 display_name: string;
 enabled: boolean;
 transport: string;
 state: "disconnected" | "connecting" | "connected" | "error" | "disabled" | "degraded" | "auth_required";
 server_name?: string | null;
 server_version?: string | null;
 protocol_version?: string | null;
 error?: string | null;
}

/** One hosted-shell inspection result from `host.status`. */
export interface HostStatusView {
	platform: string;
	runtime: "wsl" | "native";
	distro: string;
	configured: boolean;
	running: boolean;
	session: string;
	workspace: string;
	execution_mode: string;
	bind: string;
	port: number;
	browser_url: string;
	tailnet_url: string | null;
	tailnet_name: string | null;
	tailscale_connected: boolean;
	sshd_running: boolean;
	ssh_command: string | null;
	runtime_ready: boolean;
	browser_ready: boolean;
	ssh_ready: boolean;
	missing: string[];
	/** True when a setup is waiting for a Windows restart. */
	pending_setup?: boolean;
	/** Machina conversation resumed by the hosted shell, when configured. */
	machina_session?: string;
}

/** One missing setup step from `host.plan`. */
export interface HostPlanStep {
	id: string;
	label: string;
	detail: string;
}

/** A setup saved after asking for a Windows restart. */
export interface HostPendingSetup {
	reason: string;
	options: Record<string, unknown>;
	updated_at?: string;
}

export interface HostPlanResult {
	status: HostStatusView;
	steps: HostPlanStep[];
	pending?: HostPendingSetup | null;
}

/** Polled state for one background `/host setup` operation. */
export interface HostSetupStatus {
	id: string;
	state: "running" | "done" | "error" | "cancelled" | "restart_required";
	step: string;
	message: string;
	url: string;
	error: string;
	restart_required: boolean;
	done: boolean;
	result: { status: HostStatusView; instructions: string } | null;
	log: string[];
}

/** One built-in, non-secret MCP setup starter from `mcp.catalog`. */
export interface MCPCatalogEntry {
	id: string;
	displayName: string;
	kind: string;
	category: string;
	provider: string;
	description: string;
	docsUrl: string;
	setup: {
		type: string;
		instructions: string[];
		/** Prompt shown when the starter needs a value before it can be saved. */
		prompt?: string;
		description?: string;
		example?: string;
		/** Secret key to write before configuring a secret-backed starter. */
		secretKey?: string;
		/** Env key for a pre-registered OAuth client ID (non-secret). */
		clientIdKey?: string;
		clientIdPrompt?: string;
		/** Env key and prompt for a pre-registered OAuth client secret. */
		clientSecretKey?: string;
		clientSecretPrompt?: string;
	};
	/** Editable starter fields; not persisted until `mcp.configure` is called. */
	config?: Record<string, unknown> | null;
	runtime?: { command?: string; argv?: string[] };
}

/** Human-managed connector configuration; secret references contain names only. */
export interface MCPConnectorConfig {
 id: string;
 display_name: string;
 transport: "stdio" | "streamable_http";
 command?: string;
 argv?: string[];
 cwd?: string;
 endpoint?: string;
 local_access?: boolean;
 secret_refs?: string[];
 /** Header name -> secret reference name; values never enter config. */
 header_refs?: Record<string, string>;
 tool_allowlist?: string[];
 trust: "untrusted" | "trusted_read";
 oauth?: MCPOAuthSettings | null;
}

/** Validated non-secret OAuth settings (never tokens or secrets). */
export interface MCPOAuthSettings {
 client_mode: string;
 client_id: string;
 client_metadata_url: string;
 client_secret_ref: string;
 token_endpoint_auth_method: string;
 issuer: string;
 scope_allowlist: string[];
 callback_port: number;
}

export type MCPOAuthState =
 | "not_configured" | "signed_out" | "authorizing" | "authorized"
 | "reauthorization_required" | "storage_unavailable";

/** Sanitized public OAuth identity (no tokens, URLs, or secrets). */
export interface MCPOAuthView {
 state: MCPOAuthState;
 issuer?: string;
 resource?: string;
 grantedScopes?: string[];
 expiresAt?: string;
 grantId?: string;
 generation: number;
 reasonCode?: string;
}

export type MCPOAuthOperationState =
 | "preparing" | "awaiting_browser" | "exchanging" | "complete"
 | "cancelled" | "expired" | "failed";

export interface MCPOAuthOperationView {
 operationId: string;
 connectorId: string;
 state: MCPOAuthOperationState;
 expiresAt: string;
 reasonCode?: string;
}

export interface MCPOAuthReview {
 connectorId: string;
 revision: number;
 endpoint: string;
 resource: string;
 issuer: string;
 requestedScopes: string[];
 registrationMode: string;
 endpoints: Record<string, string>;
 redirectUri: string;
}
/** MCP server view plus sanitized OAuth identity (never tokens). */
export interface MCPServerViewAuth extends MCPServerView {
 oauth?: MCPOAuthView | null;
}
export interface MCPToolView {
 name: string;
 remote_name?: string;
 verdict?: string;
 description?: string | null;
}

/** One harness row from interop.status (explicit fields; never secrets). */
export interface InteropPlatformRow {
 platform: string;
 label: string;
 installed: boolean;
 version: string | null;
 running: boolean;
 registered: boolean;
 /** null = no Machina state entry; the UI shows "manual" when registered anyway. */
 enabled: boolean | null;
 scope: string | null;
 notes: string[];
}

export interface InteropStatusResult {
 platforms: InteropPlatformRow[];
 /** True when this is the spawn-free snapshot while live probes refresh. */
 cached?: boolean;
 /** ISO timestamp of the last complete live detection, when one exists. */
 checkedAt?: string | null;
 /** True when a background live detection is in flight. */
 refreshing?: boolean;
}

/** Full machina.interop.ActionResult passthrough from interop.enable/disable. */
export interface InteropActionResult {
 platform: string;
 action: string;
 ok: boolean;
 changed: boolean;
 message: string;
 steps: string[];
 verify: { ok?: boolean; detail?: string };
 argv: string[][];
}

// ─── Harness menu (/harnesses → interop.list / interop.run) ──────────────────

/** One harness row from interop.list (explicit fields; never secrets). */
export interface HarnessRow {
 /** Platform key (stable id used by interop.enable/disable/run). */
 key: string;
 label: string;
 installed: boolean;
 version: string | null;
 running: boolean;
 registered: boolean;
 scope: string | null;
 /** True when interop.run can delegate a prompt into this harness. */
 runSupported: boolean;
 /** Human description of the run (or why it is unsupported). */
 runHint: string | null;
}

export interface HarnessListResult {
 harnesses: HarnessRow[];
 /** Path of the shared interop state file, for the status view. */
 stateFile: string | null;
 /** Default interop.run deadline in seconds; the UI passes it back as `timeout`. */
 runTimeoutSeconds: number;
 /** True when this is the spawn-free snapshot while live probes refresh. */
 cached?: boolean;
 /** ISO timestamp of the last complete live detection, when one exists. */
 checkedAt?: string | null;
 /** True when a background live detection is in flight. */
 refreshing?: boolean;
}

/** Bounded, redacted outcome of interop.run. */
export interface HarnessRunResult {
 ok: boolean;
 exitCode: number | null;
 command: string;
 stdout: string;
 stderr: string;
 unsupportedReason: string | null;
}

// ─── Meta-harness routing (meta.route / meta.harnesses) ─────────────────────

export interface MetaHarnessCandidate {
 name: string;
 label: string;
 score: number;
 vector: number;
 keyword: number;
 family: number;
 capability: number;
 available: boolean;
 runSupported: boolean;
 reason: string;
}

export interface MetaHarnessStep {
 intent: string;
 taskClass: string;
 family: string;
 primary: string;
 mode: "external" | "internal";
 confidence: number;
}

export interface MetaHarnessRoute {
 query: string;
 taskClass: string;
 taskFamilies: string[];
 capabilities: string[];
 complexity: string;
 primary: string;
 mode: "external" | "internal";
 confidence: number;
 localOnly: boolean;
 reason: string;
 candidates: MetaHarnessCandidate[];
 steps: MetaHarnessStep[];
 /** Compact advisory line; empty for internal routes. */
 promptHint: string;
}

export interface MetaHarnessRouteResult {
 route: MetaHarnessRoute;
}

export interface MetaHarnessCard {
 name: string;
 label: string;
 kind: "internal" | "external";
 description: string;
 taskFamilies: string[];
 taskClasses: string[];
 capabilities: string[];
 strengths: string[];
 installed: boolean;
 runSupported: boolean;
 registered: boolean | null;
 available: boolean;
}

export interface MetaHarnessListResult {
 harnesses: MetaHarnessCard[];
}

// ─── ChatGPT-account sign-in (auth.chatgpt.* control plane) ─────────────────

/** Sign-in status from auth.chatgpt.status; explicit fields, never tokens. */
export interface ChatGPTAuthStatus {
 signedIn: boolean;
 source: "machina" | "codex" | null;
 expired: boolean | null;
 /** Unix seconds; null when unknown. */
 expiresAt: number | null;
 accountId: string | null;
 lastRefresh: string | null;
}

export interface ChatGPTStatusResult {
 status: ChatGPTAuthStatus;
}

export interface ChatGPTLoginResult {
 url: string;
 state: string;
}

export interface ChatGPTLogoutResult {
 removed: boolean;
 status: ChatGPTAuthStatus;
}

export interface ChatGPTImportResult {
 imported: boolean;
 status: ChatGPTAuthStatus;
}

// ─── Grok and Copilot subscription sign-in (auth.<provider>.*) ───────────────

export interface SubscriptionStatus {
 signedIn: boolean;
 source?: string | null;
 expired?: boolean | null;
 expiresAt?: number | null;
 accountId?: string | null;
 lastRefresh?: string | null;
 tokenFamily?: string | null;
 email?: string | null;
 orgId?: string | null;
 orgName?: string | null;
 storagePath?: string | null;
 /** Claude Code CLI status fields (provider claude-code). */
 installed?: boolean | null;
 version?: string | null;
 authMethod?: string | null;
 apiProvider?: string | null;
 loginHint?: string | null;
}

export interface SubscriptionStatusResult {
 status: SubscriptionStatus;
}

export interface SubscriptionLoginResult {
 pending?: boolean;
 url?: string;
 userCode?: string;
 verificationUri?: string;
 expiresIn?: number;
}

export interface SubscriptionLogoutResult {
 removed: boolean;
 status: SubscriptionStatus;
}

export interface CopilotImportResult {
 imported: boolean;
 status: SubscriptionStatus;
}

// ─── Kiro local-gateway lifecycle (/auth kiro) ──────────────────────────────

export interface KiroGatewayStatus {
 cliInstalled: boolean;
 /** Cheap file-presence signal; Machina never runs kiro-cli whoami here. */
 loginDetected: boolean;
 reachable: boolean;
 /** True only when this Machina process started the child. */
 managed: boolean;
 state: "running" | "starting" | "stopped" | "error";
 baseUrl: string;
 autostart: boolean;
 launchConfigured: boolean;
 detail: string | null;
 logPath: string | null;
}

export interface KiroStatusResult {
 status: KiroGatewayStatus;
}

export interface KiroStartResult {
 /** A start was requested/spawned (false when it was already running). */
 started: boolean;
 /** The loopback listener answered before the bounded wait expired. */
 ready: boolean;
 status: KiroGatewayStatus;
}

export interface KiroStopResult {
 /** True only when Machina stopped a child it owns. */
 stopped: boolean;
 status: KiroGatewayStatus;
}

export interface KiroUsage {
 /** Subscription display name, e.g. "KIRO STUDENT". */
 subscription: string;
 /** Subscription type id, e.g. "Q_DEVELOPER_STANDALONE_STUDENT". */
 plan: string;
 used: number;
 limit: number;
 remaining: number;
 percentUsed: number;
 unit: string;
 nextResetAt: string | null;
 /** True when the gateway served the last cached value after an upstream error. */
 stale: boolean;
}

export interface KiroUsageResult {
 usage: KiroUsage;
}

export interface KiroFallback {
 /** Null when no signed-in/configured fallback is available. */
 provider: string | null;
 model: string | null;
 /** Actionable explanation when provider/model are null. */
 reason: string | null;
}

/** A gateway-owned long operation; short status calls keep the transport responsive. */
export interface OperationApproval {
 requestId:string;sessionId:string;agentId?:string;
 operation:string;target:string;argv?:string[];cwd?:string;expiresAt?:string;
 proposal?:Record<string,unknown>;
}
export interface OperationSnapshot {
 id:string;
 method:'agents.run'|'interop.run';
 sessionId?:string;
 status:'running'|'cancelling'|'completed'|'failed'|'cancelled';
 cancellable:boolean;
 startedAt:string;
 result?:unknown;
 error?:string;
 truncated?:boolean;
 approvals?:OperationApproval[];
}
export interface MarketplaceMetric {market:string;label:string;value:number}
export interface MarketplaceSkill {
 id:string;name:string;source:string;skillSlug?:string;description?:string;
 repository:string;url:string;markets?:string[];metrics?:MarketplaceMetric[];installs?:number;
}
export interface MarketplaceSource {id:string;name:string;url:string;status:'ready'|'unavailable';error?:string}
export interface MarketplaceDiscovery {
 featured:MarketplaceSkill[];
 sections:{market:string;title:string;description:string;skills:MarketplaceSkill[]}[];
 markets:MarketplaceSource[];
}
export interface MarketplaceSearch {skills:MarketplaceSkill[];markets:MarketplaceSource[];query:string}

// ── Changes and review runs (per prompt, not per commit) ──────────────────
export type ChangeKind = "added" | "modified" | "deleted" | "ignored" | "unchanged";

export interface ChangeFileInfo {
	path: string;
	change: ChangeKind;
	additions: number;
	deletions: number;
	binary: boolean;
}

export interface ReviewFindingInfo {
	rule: string;
	severity: "critical" | "high" | "medium" | "low" | "info";
	title: string;
	body: string;
	file: string;
	line: number;
	fingerprint: string;
}

export interface ReviewCoverageInfo {
	files: number;
	reviewed: number;
	chars: number;
	truncated: boolean;
	invalid: number;
}

export interface ReviewRunInfo {
	id: string;
	snapshotId: string;
	sessionId: string;
	engine: "rules" | string;
	status: "queued" | "running" | "complete" | "failed" | "cancelled" | string;
	provider: string;
	model: string;
	createdAt: string;
	startedAt: string | null;
	finishedAt: string | null;
	summary: string;
	findings: ReviewFindingInfo[];
	/** Total findings when a list response carries only a bounded preview. */
	findingsCount?: number;
	coverage?: ReviewCoverageInfo | null;
	error: string | null;
}

export interface ChangeTurnInfo {
	id: string;
	sessionId: string;
	prompt: string;
	createdAt: string;
	provider: string;
	model: string;
	status: string;
	stats: { files: number; additions: number; deletions: number };
	files: ChangeFileInfo[];
	review?: ReviewRunInfo | null;
}

export interface ChangesListResult {
	turns: ChangeTurnInfo[];
	scope: "session" | "workspace";
	workspace: string;
	updatedAt: string;
}

export interface ChangeDiffFileInfo {
	path: string;
	change: ChangeKind;
	text: string;
	binary: boolean;
	truncated: boolean;
}

export interface ChangeDiffResult {
	snapshotId: string;
	files: ChangeDiffFileInfo[];
	truncated: boolean;
	totalChars: number;
	updatedAt: string;
}

export interface ReviewRunResult {
	review: ReviewRunInfo;
}

/** Work Receipt v0.1 gateway shapes (receipt.get / receipt.export / receipt.verify). */
export interface ReceiptCheckCounts {
	total: number;
	passed: number;
	finalDiff: number;
}

export interface ReceiptSummaryInfo {
	turnId: string;
	sessionId: string;
	status: string;
	outcome: string;
	provenanceLevel: string;
	receiptVersion: string;
	receiptId: string;
	receiptHash: string;
	finalizedAt: string | null;
	startedAt: string | null;
	filesCount: number;
	coverageGaps: number;
	checks: ReceiptCheckCounts;
	approvals: number;
	usage: {
		requests: number;
		usageBasis: string;
		costKnown: boolean;
		costUsd: number | null;
	};
	disclosures: { complete: boolean; flags: string[] };
	hasReceipt: boolean;
	limitsDisclosed: number;
}

export interface ReceiptGetResult {
	sessionId: string;
	turnId: string;
	status: string;
	receipt: Record<string, unknown>;
	summary: ReceiptSummaryInfo | null;
	receiptHash: string;
	limitsDisclosed: string[];
	available: boolean;
}

export interface ReceiptVerifyRow {
	id: string;
	category: string;
	status: "pass" | "fail" | "warn" | "skip" | string;
	detail: string;
	title?: string;
}

export interface ReceiptVerifyResult {
	status: "pass" | "review" | "fail" | string;
	passed: boolean;
	receipt_id?: string;
	receipt_hash?: string;
	provenance_level?: string;
	effective_provenance?: string;
	summary: { rows: number; pass: number; fail: number; warn: number; skip: number; status: string; passed: boolean };
	rows: ReceiptVerifyRow[];
	policy?: { name?: string; policy_hash?: string; source?: Record<string, unknown> };
	limits_disclosed?: string[];
	bundlePath?: string;
}

export interface ReceiptExportResult {
	outDir: string;
	receiptId: string;
	receiptHash: string;
	files: string[];
	bytes: number;
	signatureLabels: Array<{ label?: string; identity?: string }>;
	sessionId: string;
	turnId: string;
}
