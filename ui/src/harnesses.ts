// Live Fleet harness view-model: one row per external harness merging
// interop detection (interop.list), ACP discovery/overview (fleet.overview),
// streamed background jobs (interop.jobs / harness.job) and live ACP
// sessions. Pure shaping only; HarnessesController owns polling and actions.

import {
	formatElapsed,
	type FleetAcpSession,
	type FleetAgentRow,
	type FleetApproval,
	type FleetHarnessRow,
	type FleetOverview,
} from "./fleet.ts";
import type { HarnessListResult, HarnessRow } from "./protocol.ts";

/** Gateway view of one background harness run (interop.jobs / harness.job). */
export interface HarnessJobView {
	id: string;
	owner_session_id: string;
	session_id: string;
	platform: string;
	task: string;
	status: string;
	needs_input: boolean;
	started_at: string | null;
	ended_at: string | null;
	exit_code: number | null;
	command: string[];
	stdout: string;
	stderr: string;
	error: string;
	progress: string[];
	/** Deadline applied by the gateway; optional for older/event payloads. */
	timeout?: number;
}

/** Everything the combined live Fleet panel shows for one refresh cycle. */
export interface HarnessSnapshot {
	loading: boolean;
	stale: boolean;
	error?: string;
	updatedAt?: string;
	interop?: HarnessListResult;
	fleet?: FleetOverview;
	jobs: HarnessJobView[];
}

export interface HarnessOpenTarget {
	sessionId: string;
	label: string;
}

export type HarnessStateTone = "error" | "warning" | "success" | "muted";

export interface HarnessViewRow {
	/** Canonical harness key (interop key; ACP aliases share one row). */
	key: string;
	label: string;
	interop?: HarnessRow;
	agent?: FleetAgentRow;
	fleetHarness?: FleetHarnessRow;
	/** ACP agent name accepted by acp.connect (e.g. claude-code). */
	acpAgentName: string;
	/** Whether an ACP connection can be started locally. */
	acpAvailable: boolean;
	acpSessions: FleetAcpSession[];
	jobs: HarnessJobView[];
	activeJobs: HarnessJobView[];
	pendingApprovals: number;
	runningPrompts: number;
	needsInput: number;
	installed: boolean;
	registered: boolean;
	connected: boolean;
	runSupported: boolean;
	runHint: string | null;
	version: string | null;
	scope: string | null;
	/** Stable semantic state (e.g. running, awaiting approval, idle). */
	state: string;
	/** What the list/detail shows: live counts + elapsed, or the idle state. */
	stateLine: string;
	stateTone: HarnessStateTone;
	live: boolean;
	openTarget?: HarnessOpenTarget;
}

export interface HarnessActionOutcome {
	ok: boolean;
	message: string;
}

/** Action callbacks implemented by HarnessesController and consumed by the page. */
export interface HarnessActionHandlers {
	refresh(): void;
	register(harnessKey: string): Promise<HarnessActionOutcome>;
	unregister(harnessKey: string): Promise<HarnessActionOutcome>;
	runTask(harnessKey: string, prompt: string): Promise<HarnessActionOutcome>;
	stopJob(sessionId: string, jobId: string): Promise<HarnessActionOutcome>;
	connectAgent(agent: string): Promise<HarnessActionOutcome>;
	promptAcp(sessionId: string, text: string): Promise<HarnessActionOutcome>;
	cancelAcp(sessionId: string): Promise<HarnessActionOutcome>;
	resolveApproval(
		machinaSessionId: string,
		requestId: string,
		verdict: "approved" | "denied",
	): Promise<HarnessActionOutcome>;
	closeAcp(sessionId: string): Promise<HarnessActionOutcome>;
	openSession(sessionId: string): Promise<void>;
}

// ACP discovery uses `claude-code`; interop registration uses `claude`.
const ACP_ALIASES: Record<string, string> = { "claude-code": "claude" };
const ACP_NAMES: Record<string, string> = { claude: "claude-code" };
const ACP_LABELS: Record<string, string> = { "claude-code": "Claude Code" };
const KEY_LABELS: Record<string, string> = { claude: "Claude Code", antigravity: "Antigravity" };

/** Map an ACP agent name or interop key to the shared harness row key. */
export function canonicalHarnessKey(name: string): string {
	const clean = String(name ?? "").trim().toLowerCase();
	return ACP_ALIASES[clean] ?? clean;
}

function acpDisplayLabel(name: string): string {
	return ACP_LABELS[name] ?? KEY_LABELS[canonicalHarnessKey(name)] ?? name;
}

/** Format an ISO timestamp range/elapsed as a compact human duration. */
export function formatIsoElapsed(startIso: string | null | undefined, endIso?: string | null): string {
	if (!startIso) return "";
	const start = Date.parse(startIso);
	if (!Number.isFinite(start)) return "";
	const end = endIso ? Date.parse(endIso) : Date.now();
	const endSeconds = Number.isFinite(end) ? end / 1000 : undefined;
	return formatElapsed(start / 1000, endSeconds);
}

function isoMs(value: string | null | undefined): number | undefined {
	if (!value) return undefined;
	const ms = Date.parse(value);
	return Number.isFinite(ms) ? ms : undefined;
}

function jobStamp(job: HarnessJobView): number {
	const running = job.status === "running";
	return (isoMs(running ? job.started_at : (job.ended_at ?? job.started_at)) ?? isoMs(job.started_at) ?? 0);
}

function sortHarnessJobs(jobs: readonly HarnessJobView[]): HarnessJobView[] {
	return [...jobs].sort((left, right) => {
		const activeLeft = left.status === "running" ? 0 : 1;
		const activeRight = right.status === "running" ? 0 : 1;
		if (activeLeft !== activeRight) return activeLeft - activeRight;
		const delta = jobStamp(right) - jobStamp(left);
		if (delta !== 0) return delta;
		return right.id.localeCompare(left.id);
	});
}

function oldestStartIso(jobs: readonly HarnessJobView[]): string | undefined {
	let best: { iso: string; ms: number } | undefined;
	for (const job of jobs) {
		if (!job.started_at) continue;
		const ms = isoMs(job.started_at);
		if (ms === undefined) continue;
		if (!best || ms < best.ms) best = { iso: job.started_at, ms };
	}
	return best?.iso;
}

function oldestPromptStart(sessions: readonly FleetAcpSession[]): number | undefined {
	let best: number | undefined;
	for (const session of sessions) {
		const started = session.promptState?.startedAt;
		if (typeof started !== "number" || !Number.isFinite(started) || started <= 0) continue;
		if (best === undefined || started < best) best = started;
	}
	return best;
}

function sessionRank(session: FleetAcpSession): number {
	if (session.promptState?.running) return 0;
	if (session.state === "ready") return 1;
	return 2;
}

function acpIssueSession(session: FleetAcpSession): boolean {
	const prompt = session.promptState;
	return session.state === "failed"
		|| session.state === "closed"
		|| prompt?.stopReason === "failed"
		|| prompt?.stopReason === "refusal"
		|| Boolean(prompt?.error);
}

function openTargetFor(
	jobs: readonly HarnessJobView[],
	sessions: readonly FleetAcpSession[],
): HarnessOpenTarget | undefined {
	const job = jobs.find((item) => item.status === "running" && item.session_id)
		?? jobs.find((item) => Boolean(item.session_id));
	if (job?.session_id) return { sessionId: job.session_id, label: `job ${job.id}` };
	const session = sessions.find((item) => item.promptState?.running && item.machinaSessionId)
		?? sessions.find((item) => Boolean(item.machinaSessionId));
	if (session?.machinaSessionId) {
		return { sessionId: session.machinaSessionId, label: `ACP ${session.agent}` };
	}
	return undefined;
}

/** Build the stable, live-first harness rows from one snapshot. */
export function buildHarnessRows(snapshot: HarnessSnapshot): HarnessViewRow[] {
	interface Draft {
		key: string;
		label: string;
		interop?: HarnessRow;
		agent?: FleetAgentRow;
		fleetHarness?: FleetHarnessRow;
		sessions: FleetAcpSession[];
		jobs: HarnessJobView[];
	}

	const drafts = new Map<string, Draft>();
	const order: string[] = [];
	const ensure = (key: string, label: string): Draft => {
		const existing = drafts.get(key);
		if (existing) return existing;
		const draft: Draft = {
			key,
			label: label || KEY_LABELS[key] || key,
			sessions: [],
			jobs: [],
		};
		drafts.set(key, draft);
		order.push(key);
		return draft;
	};

	for (const row of Array.isArray(snapshot.interop?.harnesses) ? snapshot.interop.harnesses : []) {
		if (!row || typeof row !== "object") continue;
		const key = canonicalHarnessKey(String(row.key ?? ""));
		if (!key) continue;
		const draft = ensure(key, row.label || String(row.key ?? ""));
		if (!draft.interop) draft.interop = row;
		if (row.label) draft.label = row.label;
	}
	for (const row of Array.isArray(snapshot.fleet?.harnesses) ? snapshot.fleet.harnesses : []) {
		if (!row || typeof row !== "object") continue;
		const key = canonicalHarnessKey(String(row.key ?? ""));
		if (!key) continue;
		const draft = ensure(key, row.label || String(row.key ?? ""));
		if (!draft.fleetHarness) draft.fleetHarness = row;
		if (!draft.interop && row.label) draft.label = row.label;
	}

	const fleet = snapshot.fleet;
	const allSessions = Array.isArray(fleet?.acpSessions) ? fleet.acpSessions : [];
	const sessionsByAgent = new Map<string, FleetAcpSession[]>();
	for (const session of allSessions) {
		if (!session || typeof session !== "object") continue;
		const agent = String(session.agent ?? "").trim();
		if (!agent) continue;
		const list = sessionsByAgent.get(agent) ?? [];
		list.push(session);
		sessionsByAgent.set(agent, list);
	}
	for (const agent of Array.isArray(fleet?.agents) ? fleet.agents : []) {
		if (!agent || typeof agent !== "object") continue;
		const name = String(agent.name ?? "").trim();
		if (!name) continue;
		const key = canonicalHarnessKey(name);
		const agentSessions = sessionsByAgent.get(name) ?? [];
		const existing = drafts.get(key);
		// Machina's own ACP server is not an external harness; show it only
		// when explicitly configured, actually running, or already listed.
		if (name === "machina" && !agent.configured && agentSessions.length === 0 && !existing) continue;
		// Attach unavailable discovery rows to an existing harness so connect
		// availability reflects the real ACP adapter; never invent a new row.
		if (!existing && !agent.configured && !agent.found && agentSessions.length === 0) continue;
		const draft = ensure(key, acpDisplayLabel(name));
		if (!draft.agent || (agent.found && !draft.agent.found)) draft.agent = agent;
		if (!draft.interop && !draft.fleetHarness && !draft.sessions.length && !draft.jobs.length) {
			draft.label = acpDisplayLabel(name);
		}
	}
	for (const session of allSessions) {
		if (!session || typeof session !== "object") continue;
		const agent = String(session.agent ?? "").trim();
		if (!agent) continue;
		const key = canonicalHarnessKey(agent);
		const draft = ensure(key, acpDisplayLabel(agent));
		if (!draft.agent && !draft.interop && !draft.fleetHarness) draft.label = acpDisplayLabel(agent);
		if (!draft.sessions.some((existing) => existing.id === session.id)) draft.sessions.push(session);
	}
	for (const job of Array.isArray(snapshot.jobs) ? snapshot.jobs : []) {
		if (!job || typeof job !== "object") continue;
		const platform = String(job.platform ?? "").trim();
		if (!platform) continue;
		const key = canonicalHarnessKey(platform);
		const draft = ensure(key, platform);
		if (!draft.jobs.some((existing) => existing.id === job.id)) draft.jobs.push(job);
	}

	const ranked: Array<{ row: HarnessViewRow; rank: number; index: number }> = [];
	for (const key of order) {
		const draft = drafts.get(key)!;
		const { interop, agent, fleetHarness } = draft;
		const jobs = sortHarnessJobs(draft.jobs);
		const activeJobs = jobs.filter((job) => job.status === "running");
		const acpSessions = draft.sessions
			.map((session, index) => ({ session, index }))
			.sort((left, right) => sessionRank(left.session) - sessionRank(right.session) || left.index - right.index)
			.map((entry) => entry.session);
		const runningSessions = acpSessions.filter((session) => Boolean(session.promptState?.running));
		const runningPrompts = runningSessions.length;
		const pendingApprovals = acpSessions.reduce(
			(total, session) => total + Math.max(session.pendingApprovals?.length ?? 0, session.pendingApprovalCount ?? 0),
			0,
		);
		const needsInput = jobs.filter((job) => job.needs_input && job.status !== "running").length;
		const installed = Boolean(interop?.installed || fleetHarness?.installed || agent?.found);
		const registered = interop ? Boolean(interop.registered) : Boolean(fleetHarness?.registered);
		const connected = acpSessions.some((session) => session.state === "ready")
			|| Boolean(agent?.connected || fleetHarness?.connected);
		const version = interop?.version ?? fleetHarness?.version ?? null;
		const scope = interop?.scope ?? fleetHarness?.scope ?? null;
		const runSupported = interop ? Boolean(interop.runSupported) : Boolean(fleetHarness?.runSupported);
		const runHint = interop ? interop.runHint : (fleetHarness?.runHint ?? null);
		const acpAgentName = agent?.name ?? acpSessions[0]?.agent ?? ACP_NAMES[key] ?? key;
		const acpAvailable = agent ? Boolean(agent.found) : installed;
		const acpIssue = !connected && acpSessions.some(acpIssueSession);
		const lastJob = jobs[0];

		const liveParts: string[] = [];
		if (pendingApprovals > 0) liveParts.push(`approval ${pendingApprovals}`);
		if (activeJobs.length > 0) {
			const elapsed = formatIsoElapsed(oldestStartIso(activeJobs));
			liveParts.push(`${activeJobs.length === 1 ? "job" : `${activeJobs.length} jobs`} running${elapsed ? ` ${elapsed}` : ""}`);
		}
		if (runningPrompts > 0) {
			const started = oldestPromptStart(runningSessions);
			const elapsed = started !== undefined ? formatElapsed(started) : "";
			liveParts.push(`ACP ${runningPrompts === 1 ? "turn" : `${runningPrompts} turns`} running${elapsed ? ` ${elapsed}` : ""}`);
		}
		if (needsInput > 0) liveParts.push("needs input");

		let state: string;
		let stateLine: string;
		let stateTone: HarnessStateTone;
		if (liveParts.length > 0) {
			state = pendingApprovals > 0
				? "awaiting approval"
				: activeJobs.length > 0 || runningPrompts > 0
					? "running"
					: "needs input";
			stateLine = liveParts.join(" · ");
			stateTone = pendingApprovals > 0 || needsInput > 0 ? "warning" : "success";
		} else if (acpIssue) {
			state = "ACP error";
			stateLine = "ACP error";
			stateTone = "error";
		} else if (lastJob?.status === "error") {
			state = "error";
			stateLine = "last run failed";
			stateTone = "error";
		} else if (lastJob?.status === "stopped") {
			state = "stopped";
			stateLine = "last run stopped";
			stateTone = "warning";
		} else if (interop?.running) {
			state = "CLI running";
			stateLine = "CLI running";
			stateTone = "success";
		} else if (connected) {
			state = "connected";
			stateLine = "connected";
			stateTone = "success";
		} else if (registered) {
			state = "registered";
			stateLine = "registered";
			stateTone = "muted";
		} else if (installed) {
			state = "installed";
			stateLine = "installed";
			stateTone = "muted";
		} else {
			state = "not installed";
			stateLine = "not installed";
			stateTone = "muted";
		}

		const rank = pendingApprovals > 0 || needsInput > 0
			? 0
			: activeJobs.length > 0 || runningPrompts > 0
				? 1
				: 2;
		const row: HarnessViewRow = {
			key,
			label: draft.label || key,
			interop,
			agent,
			fleetHarness,
			acpAgentName,
			acpAvailable,
			acpSessions,
			jobs,
			activeJobs,
			pendingApprovals,
			runningPrompts,
			needsInput,
			installed,
			registered,
			connected,
			runSupported,
			runHint,
			version,
			scope,
			state,
			stateLine,
			stateTone,
			live: liveParts.length > 0,
			openTarget: openTargetFor(jobs, acpSessions),
		};
		ranked.push({ row, rank, index: ranked.length });
	}
	return ranked
		.sort((left, right) => left.rank - right.rank || left.index - right.index)
		.map((entry) => entry.row);
}

/** Summary lines for the page header. Empty when no harnesses were reported. */
export function harnessSummaryLines(rows: readonly HarnessViewRow[]): string[] {
	if (!rows.length) return [];
	const installed = rows.filter((row) => row.installed).length;
	const registered = rows.filter((row) => row.registered).length;
	const connected = rows.filter((row) => row.connected).length;
	const activeJobs = rows.reduce((total, row) => total + row.activeJobs.length, 0);
	const acpTurns = rows.reduce((total, row) => total + row.runningPrompts, 0);
	const approvals = rows.reduce((total, row) => total + row.pendingApprovals, 0);
	const needsInput = rows.reduce((total, row) => total + row.needsInput, 0);
	return [
		`Installed ${installed}/${rows.length} · Registered ${registered} · Connected ${connected}`,
		`Working ${activeJobs + acpTurns} (${activeJobs} job${activeJobs === 1 ? "" : "s"} · ${acpTurns} ACP turn${acpTurns === 1 ? "" : "s"}) · Approvals ${approvals}${needsInput ? ` · Needs input ${needsInput}` : ""}`,
	];
}

/** Context-sensitive keyboard hint pairs for the selected harness row. */
export function harnessActionHints(row: HarnessViewRow | undefined): string[] {
	if (!row) return [];
	const hints: string[] = [];
	if (row.interop) {
		hints.push("g", row.registered ? "Re-register" : "Register", "u", "Unregister");
	}
	if (row.runSupported) hints.push("n", "Run task");
	if (row.acpAvailable && !row.connected) hints.push("c", "Connect ACP");
	if (row.acpSessions.length > 0) {
		hints.push("p", row.runningPrompts > 0 ? "Steer ACP" : "Prompt ACP");
		if (row.runningPrompts > 0) hints.push("t", "Cancel ACP turn");
		if (row.pendingApprovals > 0) hints.push("a", "Approve", "d", "Deny");
		hints.push("x", "Disconnect ACP");
	}
	if (row.activeJobs.length > 0) hints.push("s", "Stop job");
	if (row.openTarget) hints.push("o", "Open session");
	return hints;
}

export function firstRunningJob(row: HarnessViewRow): HarnessJobView | undefined {
	return row.activeJobs[0];
}

export function firstRunningAcp(row: HarnessViewRow): FleetAcpSession | undefined {
	return row.acpSessions.find((session) => Boolean(session.promptState?.running));
}

/** The ACP session keyboard actions target: running, then ready, then first. */
export function preferredAcpSession(row: HarnessViewRow): FleetAcpSession | undefined {
	return firstRunningAcp(row)
		?? row.acpSessions.find((session) => session.state === "ready")
		?? row.acpSessions[0];
}

export function firstPendingApproval(
	row: HarnessViewRow,
): { session: FleetAcpSession; approval: FleetApproval } | undefined {
	for (const session of row.acpSessions) {
		const approval = session.pendingApprovals?.[0];
		if (approval) return { session, approval };
	}
	return undefined;
}
