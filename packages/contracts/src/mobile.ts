// Narrow remote/mobile HTTP + SSE contract (machina/api/routes/mobile.py).
// Hand-maintained: regenerate the RPC allowlist with
// tools/contracts/export_contracts.py; this file describes the mobile facade.

/** Scopes a paired device may hold. Anything else is refused at pairing. */
export type MobileScope =
	| "chat"
	| "approve"
	| "resident:read"
	| "resident:write"
	| "events"
	/** Opt-in: drive sessions whose execution mode is isolated `sandbox`. */
	| "sandbox";

export interface MobileSession {
	id: string;
	title: string;
	kind: "resident" | "harness";
	agent: string;
	status: string;
	model: string;
	provider: string;
	lastActivity: string | null;
	parentSessionId: string | null;
	isFork: boolean;
	executionMode: string;
	workspaceRoot?: string;
	harnessPlatform?: string;
	/** Per-session activity for multi-session clients (additive). */
	running: boolean;
	activeTurnId: string | null;
	pendingApprovals: number;
	lastEventSeq: number;
	queuedSteering: number;
}

export interface MobileSessionList {
	sessions: MobileSession[];
	residentSessionId: string | null;
}

export interface MobileHistoryEntry {
	role: string;
	content: string;
	tool?: string;
}

export interface MobileSessionHistory {
	session: MobileSession;
	history: MobileHistoryEntry[];
	/** Pass as `?after=` to resume the event stream after this snapshot. */
	cursor: number;
}

export interface MobileTurnRequest {
	text: string;
}

export interface MobileTurnAccepted {
	sessionId: string;
	turnId: string;
	/** Newest persisted event sequence at accept time. */
	cursor: number;
}

/**
 * One replayable turn event. `payload` is the exact protocol event object
 * (type `text`, `tool_call`, `needs_approval`, `done`, `error`, ...), already
 * redacted at the turn boundary.
 */
export interface MobileTurnEvent {
	sessionId: string;
	seq: number;
	turnId: string;
	type: string;
	payload: Record<string, unknown>;
	createdAt: string | null;
}

/** Stored approval record, redacted at the store's public-view boundary. */
export interface MobileApproval {
	request_id: string;
	session_id: string;
	turn_id: string | null;
	agent_id: string;
	principal: string;
	operation: string;
	target: string;
	digest: string;
	status: "pending" | "approved" | "denied" | "expired" | "cancelled" | string;
	consumed: boolean;
	created_at: number | string;
	proposal_complete?: boolean;
	proposal?: Record<string, unknown> | null;
	display?: string | null;
	content_preview?: string;
	durable?: boolean;
}

export interface MobileApprovalList {
	approvals: MobileApproval[];
}

export interface MobileApprovalResolveRequest {
	requestId: string;
	sessionId: string;
	verdict: "approved" | "denied" | "cancelled" | "expired";
	grant?: "once" | "session";
}

export interface MobileApprovalResolveResult {
	approval: { requestId: string; status: string };
	event: {
		type: "approval.resolved";
		requestId: string;
		sessionId: string | null;
		turnId: string;
		status: string;
	};
	continuation: string | null;
	mobileContinuation?: string;
}

export interface MobileApprovalResumeRequest {
	sessionId: string;
	turnId: string;
	toolArgs: Record<string, unknown>;
}

export interface MobileResidentStatus {
	sessionId: string;
	name: string | null;
	paused: boolean;
	autonomyMode: string | null;
	sharedMemory: boolean;
	executionMode: string;
	model: string | null;
	provider: string | null;
	pendingApprovals: number;
	turnRunning: boolean;
}

export interface MobileResidentPromptRequest {
	text: string;
}

export interface MobileDevice {
	id: string;
	principal: string;
	label: string;
	scopes: MobileScope[] | string[];
	createdAt: string | null;
	lastUsedAt: string | null;
	revokedAt: string | null;
}

export interface MobileDeviceList {
	devices: MobileDevice[];
}

/** Operator-only: mint a one-use code for a phone to exchange. */
export interface MobilePairingCodeRequest {
	label?: string;
	scopes?: MobileScope[];
}

export interface MobilePairingCode {
	code: string;
	label: string;
	scopes: MobileScope[];
	expiresIn: number;
	/** Unix timestamp (seconds). */
	expiresAt: number;
}

export interface MobilePairRequest {
	code: string;
	label?: string;
}

export interface MobilePairResult {
	device: MobileDevice;
	/** Shown once; the server stores only a hash. */
	token: string;
}

/** Server-side sandbox readiness; `ready` is authoritative for enabling sandbox mode. */
export interface MobileSandboxStatus {
	ready: boolean;
	backend: string;
	state: "ready" | "unavailable" | "degraded" | string;
	reason: string;
	isolation: "container" | "wasm" | "none" | string;
}

export interface MobileMcpServer {
	id: string;
	displayName: string;
	kind: string;
	enabled: boolean;
	transport: string;
	state: string;
	serverName: string;
	error: string;
}

/** Read-only capabilities/settings for the hosted web client (`GET /api/v1/mobile/meta`). */
export interface MobileMeta {
	version: string;
	principal: string | null;
	authMethod: string;
	operator: boolean;
	scopes: MobileScope[] | string[];
	device: MobileDevice | null;
	modes: { allowed: string[]; default: string };
	sandbox: MobileSandboxStatus;
	workspace: { root: string };
	model: { provider: string; model: string };
	mcp: MobileMcpServer[];
}

export interface MobileCreateSessionRequest {
	title?: string;
	/** Devices may create `ask` or `sandbox` (with the `sandbox` scope). */
	executionMode?: "ask" | "workspace" | "sandbox" | "full" | string;
	/** Relative folder inside the host workspace (confined server-side). */
	workspace?: string;
}

export interface MobileCreateSessionResult {
	session: MobileSession;
	sandbox: MobileSandboxStatus | null;
}

export interface MobileModeRequest {
	mode: "ask" | "workspace" | "sandbox" | "full" | string;
}

export interface MobileModeResult {
	session: MobileSession;
	mode: string;
	sandbox: MobileSandboxStatus | null;
}

export interface MobileCancelResult {
	sessionId: string;
	cancelled: boolean;
	turnId: string | null;
}

export interface MobileSteerRequest {
	text: string;
}

export interface MobileSteerItem {
	id: string;
	text: string;
	retained?: boolean;
}

export interface MobileSteerResult {
	queued: boolean;
	id: string;
	items: MobileSteerItem[];
}

export interface MobileSteerList {
	items: MobileSteerItem[];
}

export interface MobileSteerRemoveResult {
	removed: boolean;
	items: MobileSteerItem[];
}

export interface MobileContextChunk {
	id: string;
	type: string;
	agent: string;
	tokens: number;
	createdAt: string | null;
	preview: string;
}

export interface MobileContextView {
	session: MobileSession;
	chunks: MobileContextChunk[];
	totalTokens: number;
	budget: number;
	goal: string;
}

export interface MobileArtifactMeta {
	artifact_id: string;
	kind: string;
	status: string;
	session_id: string;
	agent_id: string;
	summary: string;
	content_bytes: number;
	token_estimate: number;
	complete: boolean;
	created_at: string | null;
}

export interface MobileArtifactList {
	artifacts: MobileArtifactMeta[];
}
