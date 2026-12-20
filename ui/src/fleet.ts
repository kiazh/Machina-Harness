// Control-fleet wire types and pure view-model helpers for the Activity
// Fleet section. Shapes mirror the `fleet.overview` RPC/HTTP contract in
// `machina/gateway/features/control_plane.py` and the typed platform
// contract; nothing here reads secrets or invents state.

export interface FleetSourceStatus {
	name: string;
	ok: boolean;
	error: string;
}

export interface FleetAgentRow {
	name: string;
	vendor: string;
	configured: boolean;
	found: boolean;
	installedPath: string | null;
	description: string;
	connected?: boolean;
}

export interface FleetHarnessRow {
	key: string;
	label: string;
	installed: boolean;
	version: string | null;
	running: boolean;
	registered: boolean;
	scope: string | null;
	runSupported: boolean;
	runHint: string | null;
	cached?: boolean;
	connected?: boolean;
}

export interface FleetApproval {
	requestId: string;
	sessionId: string;
	turnId: string;
	operation: string;
	tool?: string;
	target?: string;
	argv?: string[];
	shell?: string;
	cwd?: string;
	backend?: string;
	timeout?: number;
	network?: string[];
	capabilities?: string[];
	contentDigest?: string;
	contentPreview?: string;
	digest?: string;
	status?: string;
	principal?: string;
	agentId?: string;
	proposalComplete?: boolean;
	external?: boolean;
}

export interface FleetPromptState {
	running: boolean;
	sessionId: string | null;
	startedAt: number | null;
	finishedAt: number | null;
	stopReason: string | null;
	timedOut: boolean;
	error: string;
	backpressureDropped: number;
	text: string;
	pendingSteer?: boolean;
}

export interface FleetAcpUpdate {
	type: string;
	sessionUpdate?: string;
	content?: string;
	title?: string;
	toolCallId?: string;
	kind?: string;
	toolStatus?: string;
	stopReason?: string;
	timedOut?: boolean;
	backpressureDropped?: number;
	error?: string;
	[key: string]: unknown;
}

export interface FleetAcpSession {
	id: string;
	agent: string;
	vendor: string;
	cwd: string;
	state: string;
	processAlive: boolean;
	processId: number | null;
	agentInfo: { name?: string | null; version?: string | null } | null;
	sessions: string[];
	machinaSessionId: string | null;
	turnId: string | null;
	permissionMode: string | null;
	stats: Record<string, number>;
	promptState: FleetPromptState;
	pendingApprovals: FleetApproval[];
	pendingApprovalCount: number;
	historyTail: FleetAcpUpdate[];
	preview: string;
	branch: string;
	worktreeId?: string;
	worktreeBranch?: string;
	externalAuthority: boolean;
}

export interface FleetWorktree {
	id: string;
	sessionId: string | null;
	parentSessionId: string | null;
	parentTitle?: string;
	label: string;
	repoRoot: string;
	worktreeRoot: string;
	path: string;
	branch: string;
	baseCommit: string;
	headCommit: string;
	status: string;
	dirty?: boolean;
	changedFiles: string[];
	aheadCommits: number;
	behindCommits: number;
	diffStat: string;
	sizeBytes: number;
	error: string;
	submoduleCount: number;
	live?: boolean;
	liveError?: string;
	unmerged?: boolean;
	createdAt: string | null;
}

export interface FleetShipPlan {
	baseBranch?: string;
	changedFiles?: string[];
	diffStat?: string;
	review?: { total?: number; counts?: Record<string, number>; findings?: Array<{ severity?: string; title?: string; path?: string; line?: number }> };
	checks?: Array<{ name: string; argv: string[] }>;
	actions?: { commit?: boolean; push?: boolean; pr?: boolean; draft?: boolean };
	title?: string;
	body?: string;
	blockers?: string[];
	digest?: string;
	commitsAhead?: number;
	dirty?: boolean;
	unmerged?: boolean;
}

export interface FleetShip {
	id: string;
	sessionId: string | null;
	worktreeId: string | null;
	status: string;
	digest: string;
	branch: string;
	baseBranch: string;
	title: string;
	workspaceRoot: string;
	plan: FleetShipPlan;
	result: {
		steps?: Array<{ name: string; status: string; detail?: string; commit?: string | null; url?: string }>;
		checks?: Array<{ name: string; status: string; returncode?: number }>;
		commit?: string | null;
		prUrl?: string | null;
		error?: string;
		failedStep?: string;
	};
	error: string;
	createdAt: string | null;
	completedAt: string | null;
}

export interface FleetTrigger {
	id: string;
	name: string;
	kind: string;
	sessionId: string | null;
	promptTemplate: string;
	secretEnv: string;
	allowedEvents: string[];
	enabled: boolean;
	requireApproval: boolean;
	maxPayloadBytes: number;
	rateLimitPerMinute: number;
	createdBy: string;
	createdAt: string | null;
	updatedAt: string | null;
	pendingDeliveries?: number;
	lastDelivery?: FleetDelivery | null;
}

export interface FleetDeliveryHistoryEntry {
	status: string;
	detail: string;
	createdAt: string | null;
}

export interface FleetDelivery {
	id: string;
	triggerId: string;
	triggerName?: string;
	deliveryKey: string;
	eventType: string;
	bodySha256: string;
	status: string;
	summary: Record<string, unknown>;
	turnId: string;
	approvedBy: string;
	approvedAt?: string | null;
	decidedAt?: string | null;
	completedAt?: string | null;
	error: string;
	createdAt: string | null;
	updatedAt: string | null;
	history?: FleetDeliveryHistoryEntry[];
}

export interface FleetTeamMember {
	userId: string;
	principal: string;
	email: string;
	displayName: string;
	role: string;
	joinedAt: string | null;
}

export interface FleetTeam {
	id: string;
	slug: string;
	name: string;
	role?: string;
	createdAt?: string | null;
	members?: FleetTeamMember[];
}

export interface FleetTeamState {
	principal: string;
	method: string;
	teamMode: boolean;
	user: { id: string; principal: string; email: string; displayName: string; status: string } | null;
	teams: FleetTeam[];
	available: boolean;
}

export interface FleetCounts {
	connectedAgents: number;
	foundAgents: number;
	liveAcpSessions: number;
	runningAcpPrompts: number;
	pendingApprovals: number;
	errorSessions: number;
	activeWorktrees: number;
	retainedWorktrees: number;
	pendingTriggers: number;
	pendingDeliveries: number;
	activeTriggers: number;
	teams: number;
}

export interface FleetOverview {
	generatedAt: string;
	sources: FleetSourceStatus[];
	counts: FleetCounts;
	agents: FleetAgentRow[];
	harnesses: FleetHarnessRow[];
	acpSessions: FleetAcpSession[];
	worktrees: FleetWorktree[];
	ships: FleetShip[];
	triggers: FleetTrigger[];
	triggerDeliveries: FleetDelivery[];
	team: FleetTeamState;
	settings: {
		triggersEnabled: boolean;
		teamMode: boolean;
		worktreeIsolation: string;
		pushNotificationsEnabled: boolean;
	};
}

export interface FleetActivityState {
	loading: boolean;
	data?: FleetOverview;
	error?: string;
	stale: boolean;
	updatedAt?: string;
}

export type FleetRowKind = "harness" | "acp" | "worktree" | "ship" | "trigger" | "delivery" | "team" | "team-summary";

export interface FleetRow {
	key: string;
	kind: FleetRowKind;
	group: string;
	label: string;
	state: string;
	detail: string;
	badge?: string;
	agent?: FleetAgentRow;
	harness?: FleetHarnessRow;
	acp?: FleetAcpSession;
	worktree?: FleetWorktree;
	ship?: FleetShip;
	trigger?: FleetTrigger;
	delivery?: FleetDelivery;
	team?: FleetTeam;
}

export interface FleetGroup {
	id: string;
	label: string;
	rows: FleetRow[];
}

export function formatElapsed(startSeconds: number | null | undefined, endSeconds?: number | null): string {
	if (!startSeconds || !Number.isFinite(startSeconds)) return "";
	const end = endSeconds && Number.isFinite(endSeconds) ? endSeconds * 1000 : Date.now();
	const secs = Math.max(0, Math.round((end - startSeconds * 1000) / 1000));
	if (secs < 60) return `${secs}s`;
	if (secs < 3600) return `${Math.floor(secs / 60)}m ${secs % 60}s`;
	return `${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m`;
}

export function acpUpdateLine(event: FleetAcpUpdate): string {
	if (event.type === "text") return `message · ${String(event.content ?? "")}`;
	if (event.type === "thought") return `thought · ${String(event.content ?? "")}`;
	if (event.type === "tool_call") {
		return `tool start · ${String(event.title ?? event.name ?? event.toolCallId ?? "tool")}${event.kind ? ` (${String(event.kind)})` : ""}`;
	}
	if (event.type === "tool_update") return `tool update · ${String(event.title ?? event.toolCallId ?? "tool")} · ${String(event.toolStatus ?? "")}`;
	if (event.type === "plan") return `plan · ${Array.isArray(event.entries) ? event.entries.length : 0} step(s)`;
	if (event.type === "usage") return `usage · ${String(event.used ?? "?")}/${String(event.size ?? "?")}`;
	if (event.type === "notice") return `notice · ${String(event.severity ?? "")} ${String(event.description ?? "")}`;
	if (event.type === "error") return `error · ${String(event.error ?? "failed")}`;
	if (event.type === "done") {
		return `done · ${String(event.stopReason ?? "end_turn")}${event.timedOut ? " (timed out)" : ""}${event.backpressureDropped ? ` · ${String(event.backpressureDropped)} update(s) dropped` : ""}`;
	}
	if (event.type === "update") return `update · ${String(event.sessionUpdate ?? "event")}`;
	return String(event.type);
}

export function approvalSummary(a: FleetApproval): string {
	const op = a.operation || "action";
	const target = a.target || (a.argv && a.argv.length ? a.argv.join(" ") : "");
	return `${op}${target ? ` · ${target}` : ""}`;
}

export function latestShipForWorktree(overview: FleetOverview, worktreeId: string): FleetShip | undefined {
	return overview.ships.find(ship => ship.worktreeId === worktreeId);
}

function harnessState(agent: FleetAgentRow, interop: FleetHarnessRow | undefined): string {
	if (agent.connected || interop?.connected) return "connected";
	if (!agent.found && !interop?.installed) return "auth required or not installed";
	if (interop?.running) return "running";
	if (interop?.registered) return "registered";
	return "installed";
}

/** Build grouped selectable rows for the Activity Fleet section. */
export function isFleetOverview(value: unknown): value is FleetOverview {
	if (!value || typeof value !== "object") return false;
	const candidate = value as Partial<FleetOverview>;
	return Boolean(
		candidate.counts && typeof candidate.counts === "object"
		&& Array.isArray(candidate.agents)
		&& Array.isArray(candidate.harnesses)
		&& Array.isArray(candidate.acpSessions)
		&& Array.isArray(candidate.worktrees)
		&& Array.isArray(candidate.ships)
		&& Array.isArray(candidate.triggers)
		&& Array.isArray(candidate.triggerDeliveries)
		&& Array.isArray(candidate.sources)
		&& candidate.team && typeof candidate.team === "object"
		&& Array.isArray(candidate.team.teams)
		&& candidate.settings && typeof candidate.settings === "object"
	);
}

export function buildFleetRows(overview: FleetOverview): FleetGroup[] {
	const groups: FleetGroup[] = [];
	const harnesses = Array.isArray(overview.harnesses) ? overview.harnesses : [];
	const agents = Array.isArray(overview.agents) ? overview.agents : [];
	const interopByKey = new Map(harnesses.map(row => [row.key, row]));
	const harnessRows: FleetRow[] = [];
	const seenAgents = new Set<string>();
	for (const agent of agents) {
		seenAgents.add(agent.name);
		const interop = interopByKey.get(agent.name);
		const state = harnessState(agent, interop);
		const detailBits = [
			agent.vendor,
			interop?.version ? `v${interop.version}` : "",
			interop?.registered ? `registered${interop.scope ? ` (${interop.scope})` : ""}` : "",
			agent.installedPath ?? "",
		].filter(Boolean);
		harnessRows.push({
			key: `fleet:harness:${agent.name}`,
			kind: "harness",
			group: "Harnesses",
			label: agent.name,
			state,
			detail: detailBits.join(" · ") || "configured ACP agent",
			agent,
			harness: interop,
		});
	}
	// Interop harnesses with no matching ACP discovery entry still appear.
	for (const interop of harnesses) {
		if (seenAgents.has(interop.key)) continue;
		harnessRows.push({
			key: `fleet:harness:${interop.key}`,
			kind: "harness",
			group: "Harnesses",
			label: interop.label || interop.key,
			state: interop.connected ? "connected" : interop.running ? "running" : interop.registered ? "registered" : interop.installed ? "installed" : "not installed",
			detail: [interop.key, interop.version ? `v${interop.version}` : "", interop.scope ?? ""].filter(Boolean).join(" · "),
			harness: interop,
		});
	}
	groups.push({ id: "harnesses", label: "External harnesses", rows: harnessRows });

	const acpRows: FleetRow[] = (overview.acpSessions ?? []).map(session => {
		const prompt = session.promptState;
		const running = Boolean(prompt?.running);
		const state = running ? "running" : session.state === "ready" ? (prompt?.stopReason === "failed" ? "error" : "ready") : session.state;
		const elapsed = running ? formatElapsed(prompt.startedAt) : "";
		const preview = running && session.preview ? session.preview : prompt?.stopReason && !running ? `last: ${prompt.stopReason}` : "idle";
		const badge = session.pendingApprovalCount > 0 ? `approval: ${session.pendingApprovalCount}` : undefined;
		const tags = [session.branch || session.worktreeBranch, elapsed].filter(Boolean).join(" · ");
		return {
			key: `fleet:acp:${session.id}`,
			kind: "acp",
			group: "Live ACP sessions",
			label: `${session.agent} · ${session.id.slice(0, 12)}`,
			state,
			detail: [tags, preview].filter(Boolean).join(" · "),
			badge,
			acp: session,
		};
	});
	if (acpRows.length) groups.push({ id: "acp", label: "Live ACP sessions", rows: acpRows });

	const worktreeRows: FleetRow[] = (overview.worktrees ?? []).map(wt => {
		const stateBits = [wt.status, wt.dirty ? "dirty" : "clean", wt.aheadCommits > 0 ? `ahead ${wt.aheadCommits}` : "", wt.behindCommits > 0 ? `behind ${wt.behindCommits}` : ""].filter(Boolean);
		const parent = wt.parentTitle || wt.parentSessionId || "";
		return {
			key: `fleet:worktree:${wt.id}`,
			kind: "worktree",
			group: "Worktrees",
			label: wt.branch || wt.id,
			state: stateBits.join(" · "),
			detail: [parent, `${wt.changedFiles.length} file(s)`, latestShipForWorktree(overview, wt.id)?.status ? `ship ${latestShipForWorktree(overview, wt.id)?.status}` : ""].filter(Boolean).join(" · "),
			worktree: wt,
		};
	});
	groups.push({ id: "worktrees", label: "Worktree workers", rows: worktreeRows });

	const shipRows: FleetRow[] = (overview.ships ?? []).map(ship => ({
		key: `fleet:ship:${ship.id}`,
		kind: "ship",
		group: "Ship runs",
		label: `${ship.title || ship.branch || ship.id} · ${ship.branch || "branch"}`,
		state: ship.status,
		detail: [ship.baseBranch ? `base ${ship.baseBranch}` : "", ship.result?.prUrl ?? "", ship.error].filter(Boolean).join(" · "),
		ship,
	}));
	if (shipRows.length) groups.push({ id: "ships", label: "Ship runs", rows: shipRows });

	const triggerRows: FleetRow[] = (overview.triggers ?? []).map(trigger => ({
		key: `fleet:trigger:${trigger.id}`,
		kind: "trigger",
		group: "Event triggers",
		label: trigger.name,
		state: trigger.enabled ? (trigger.pendingDeliveries ? "awaiting approval" : "active") : "paused",
		detail: [trigger.kind, trigger.requireApproval ? "approval required" : "auto-queue", trigger.sessionId ?? ""].filter(Boolean).join(" · "),
		trigger,
	}));
	if (triggerRows.length) groups.push({ id: "triggers", label: "Event triggers", rows: triggerRows });

	const deliveryRows: FleetRow[] = (overview.triggerDeliveries ?? []).map(delivery => ({
		key: `fleet:delivery:${delivery.id}`,
		kind: "delivery",
		group: "Trigger deliveries",
		label: `${delivery.triggerName || delivery.triggerId} · ${delivery.eventType || "event"}`,
		state: delivery.status,
		detail: [delivery.deliveryKey, delivery.error].filter(Boolean).join(" · "),
		delivery,
	}));
	if (deliveryRows.length) groups.push({ id: "deliveries", label: "Trigger deliveries", rows: deliveryRows });

	const teamRows: FleetRow[] = [];
	const teamState = overview.team ?? { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: false };
	if ((teamState.teams ?? []).length) {
		for (const team of teamState.teams ?? []) {
			const members = team.members ?? [];
			teamRows.push({
				key: `fleet:team:${team.id}`,
				kind: "team",
				group: "Team",
				label: team.name,
				state: team.role ?? "member",
				detail: `${members.length} member(s)` + (team.slug ? ` · ${team.slug}` : ""),
				team,
			});
		}
	} else {
		teamRows.push({
			key: "fleet:team:summary",
			kind: "team-summary",
			group: "Team",
			label: teamState.principal || "operator",
			state: teamState.available ? (teamState.teamMode ? "no teams" : "single-operator") : "unavailable",
			detail: `${teamState.method} · ${teamState.teamMode ? "team mode" : "single-operator mode"}`,
		});
	}
	groups.push({ id: "team", label: "Team", rows: teamRows });
	return groups;
}

export function fleetAllRows(overview: FleetOverview): FleetRow[] {
	return buildFleetRows(overview).flatMap(group => group.rows);
}

/** Context-sensitive keyboard action hints for the selected row. */
export function fleetActionHints(row: FleetRow | undefined, overview: FleetOverview): string[] {
	if (!row) return [];
	if (row.kind === "harness") {
		const found = Boolean(row.agent?.found || row.harness?.installed);
		const connected = row.state === "connected";
		return found && !connected ? ["c", "Connect ACP"] : [];
	}
	if (row.kind === "acp") {
		const pending = (row.acp?.pendingApprovals.length ?? 0) > 0;
		const running = Boolean(row.acp?.promptState?.running);
		return [
			"p", running ? "Steer prompt" : "Prompt",
			...(running ? ["c", "Cancel turn"] : []),
			...(pending ? ["a", "Approve", "d", "Deny"] : []),
			"x", "Disconnect",
		];
	}
	if (row.kind === "worktree") {
		const ship = row.worktree ? latestShipForWorktree(overview, row.worktree.id) : undefined;
		const planned = ship?.status === "planned";
		return [
			...(planned ? ["x", `Execute ship (${ship?.digest.slice(0, 8)})`, "b", "Abort ship"] : ["s", "Plan ship", "P", "Plan PR"]),
			"d", "Discard & clean",
		];
	}
	if (row.kind === "ship") {
		return row.ship?.status === "planned" ? ["x", "Execute ship", "b", "Abort ship"] : [];
	}
	if (row.kind === "trigger") {
		return ["t", row.trigger?.enabled ? "Pause trigger" : "Resume trigger"];
	}
	if (row.kind === "delivery") {
		return row.delivery?.status === "pending_approval" ? ["a", "Approve delivery", "x", "Reject delivery"] : [];
	}
	return [];
}

export function fleetSummaryLines(overview: FleetOverview | undefined): string[] {
	if (!overview) return [];
	const c = overview.counts;
	return [
		`Connected ${c.connectedAgents}/${c.foundAgents} found · Running ${c.runningAcpPrompts} · Awaiting approval ${c.pendingApprovals} · Errors ${c.errorSessions}`,
		`Sessions ${c.liveAcpSessions} · Worktrees ${c.activeWorktrees} active/${c.retainedWorktrees} retained · Triggers ${c.activeTriggers} active/${c.pendingDeliveries} pending · Teams ${c.teams}`,
	];
}

export function fleetSourceErrors(overview: FleetOverview | undefined): string[] {
	if (!overview) return [];
	return (overview.sources ?? [])
		.filter(source => !source.ok)
		.map(source => `${source.name}: ${source.error || "unavailable"}`);
}

/** Action callbacks implemented by FleetController and consumed by StatusPage. */
export interface FleetActionHandlers {
	refresh(): void;
	connectAgent(agent: string): Promise<string>;
	prompt(sessionId: string, text: string): Promise<string>;
	cancel(sessionId: string): Promise<string>;
	resolveApproval(machinaSessionId: string, requestId: string, verdict: "approved" | "denied"): Promise<string>;
	closeSession(sessionId: string): Promise<string>;
	planShip(worktreeId: string, mode: "commit" | "pr", branchHint?: string): Promise<string>;
	executeShip(shipId: string, digest: string): Promise<string>;
	abortShip(shipId: string): Promise<string>;
	cleanupWorktree(worktreeId: string): Promise<string>;
	setTrigger(triggerId: string, enabled: boolean): Promise<string>;
	approveDelivery(deliveryId: string): Promise<string>;
	rejectDelivery(deliveryId: string): Promise<string>;
}
