// Activity/status row projections: the pure data shaping used by the status
// snapshot, the harness-job overlay and the periodic refresh.
//
// Interface invariants:
// - Rows are derived only from the values passed in; this module owns no
//   state and issues no RPCs.
// - Bounds stay with the projection (24 jobs/tools, 40 sessions, 12 output
//   lines) so the page never receives an unbounded list.
// - Agent rows stay main-first and include in-flight sessions outside the
//   visible family (for example a background child).
import type { ShellJob, ToolActivity } from "../activity.ts";
import type { StatusRow } from "../components/StatusPage.ts";
import type { FamilySession } from "../features/index.ts";
import { toolCallDisplayName } from "../mcpNames.ts";
import type { SessionInfo } from "../protocol.ts";
import { isWorkerSession } from "../sessionVisibility.ts";

/** One self-improvement proposal as reported by growth.proposals. */
export interface RsiProposalView {
	id: string;
	kind: string;
	title: string;
	rationale: string;
	diff?: string;
	origin: string;
	status: string;
	applied_revision: number | null;
	error?: string;
	created_at?: string;
	payload?: { target?: string; instruction?: string };
}

/** One retained RSI revision as reported by growth.proposals (rsi.revisions). */
export interface RsiRevisionView {
	revision: number;
	reason: string;
	status: string;
	created_at?: string;
}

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
}

/** Turn-state reads the agent projection performs. */
export interface AgentRowSource {
	activeToolLabel(sessionId: string): string | undefined;
	queuedSteering(sessionId: string): readonly unknown[];
	inFlightSessions(): Iterable<string>;
}

/** Family rows plus any live turn outside the visible family. */
export function statusAgentRows(
	family: FamilySession[],
	turnSession: AgentRowSource,
	queuedLocally: (sessionId: string) => number,
): StatusRow[] {
	const agentIds = new Set(family.map((row) => row.session.id));
	const agents: StatusRow[] = family.map((row) => {
		const activeTool = turnSession.activeToolLabel(row.session.id);
		const queued = queuedLocally(row.session.id) + turnSession.queuedSteering(row.session.id).length;
		const detail = [
			row.session.model || "",
			activeTool ? `tool ${activeTool}` : "",
			queued ? `${queued} queued` : "",
		].filter(Boolean).join(" · ");
		return {
			id: `agent:${row.session.id}`,
			label: row.main ? `Main · ${row.session.title || "untitled"}` : (row.session.title || "Subagent"),
			detail,
			state: row.running ? "running" : "idle",
			logs: [
				`Session: ${row.session.id}`,
				`Title: ${row.session.title || "untitled"}`,
				`Route: ${row.session.provider || "?"} / ${row.session.model || "?"}`,
				`State: ${row.running ? "running" : "idle"}`,
				`Active tool: ${activeTool || "none"}`,
				`Queued: ${queued}`,
			],
		};
	});
	// Turns in other sessions still count as live agents even when they are
	// outside the visible family (for example a background child session).
	for (const sessionId of turnSession.inFlightSessions()) {
		if (agentIds.has(sessionId)) continue;
		agentIds.add(sessionId);
		agents.push({
			id: `agent:${sessionId}`,
			label: `Session ${sessionId.slice(0, 8)}`,
			detail: turnSession.activeToolLabel(sessionId) ? `tool ${turnSession.activeToolLabel(sessionId)}` : "turn in flight",
			state: "running",
			logs: [
				`Session: ${sessionId}`,
				"State: running (outside the visible family)",
				`Active tool: ${turnSession.activeToolLabel(sessionId) || "none"}`,
			],
		});
	}
	return agents;
}

/** Shell-job rows, newest first, bounded to the page's evidence window. */
export function statusShellRows(
	jobs: Array<{ sessionId: string; job: ShellJob }>,
	titles: Map<string, string>,
): StatusRow[] {
	return jobs.slice(0, 24).map(({ sessionId, job }) => {
		const title = titles.get(sessionId) ?? sessionId.slice(0, 8);
		const output = job.output ? job.output.trimEnd().split(/\r?\n/).slice(-12) : [];
		return {
			id: `shell:${sessionId}:${job.id}`,
			label: job.command || "Shell command",
			detail: `${job.foreground ? "Foreground shell" : "Background shell"} · ${title}`,
			state: job.status,
			preview: output.slice(-3),
			logs: [
				`Session: ${title}`,
				`Command: ${job.command}`,
				`Status: ${job.status}`,
				`Return code: ${job.returncode ?? "pending"}`,
				...(output.length ? ["", "Output:", ...output] : []),
			],
		};
	});
}

/** Tool-call rows, newest first, bounded to the page's evidence window. */
export function statusToolRows(tools: ToolActivity[], titles: Map<string, string>): StatusRow[] {
	return tools.map((tool) => {
		const kind = tool.name.startsWith("mcp_")
			? "MCP"
			: tool.name.startsWith("harness_")
				? "HARNESS"
				: "TOOL";
		const display = toolCallDisplayName(tool.name, tool.args) || tool.name;
		const duration = tool.completedAt ? `${Math.max(0, tool.completedAt - tool.startedAt)}ms` : "running";
		const result = tool.result ? tool.result.split(/\r?\n/).slice(0, 12) : [];
		return {
			id: `tool:${tool.sessionId}:${tool.id}`,
			label: `${kind} · ${display}`,
			detail: titles.get(tool.sessionId) ?? tool.sessionId.slice(0, 8),
			state: tool.status,
			preview: result,
			logs: [
				`Tool: ${tool.name}`,
				`Session: ${titles.get(tool.sessionId) ?? tool.sessionId}`,
				`Started: ${new Date(tool.startedAt).toLocaleTimeString()} · ${duration}`,
				`Status: ${tool.status}`,
				...(tool.outcome ? [`Outcome: ${tool.outcome}`] : []),
				...(tool.args && Object.keys(tool.args).length ? [`Arguments: ${JSON.stringify(tool.args)}`] : []),
				...(result.length ? ["", "Result:", ...result] : []),
			],
		};
	});
}

/** Background harness runs, rendered beside detected harnesses. */
export function statusHarnessJobRows(
	jobs: Iterable<HarnessJobView>,
	family: FamilySession[],
	currentId: string | undefined,
): StatusRow[] {
	const visible = new Set(family.map((row) => row.session.id));
	if (currentId) visible.add(currentId);
	return [...jobs]
		.filter(
			job =>
				visible.size === 0
				|| visible.has(job.owner_session_id)
				|| job.session_id === currentId,
		)
		.sort((left, right) => (right.started_at ?? "").localeCompare(left.started_at ?? ""))
		.slice(0, 24)
		.map(job => ({
			id: `harness-job:${job.id}`,
			label: `${job.platform} · ${job.task.slice(0, 48)}`,
			detail:
				job.status === "running"
					? (job.progress?.at(-1)?.slice(0, 80) || "background subagent")
					: job.needs_input
						? "needs direction"
						: (job.command[0] ?? `${job.platform} run`),
			state: job.needs_input && job.status !== "running" ? "needs input" : job.status,
			updatedAt: job.ended_at ?? job.started_at ?? undefined,
			logs: [
				`Job: ${job.id}`,
				`Harness: ${job.platform}`,
				`Session: ${job.session_id}`,
				`Owner: ${job.owner_session_id}`,
				`Task: ${job.task}`,
				`Status: ${job.status}`,
				...(job.needs_input ? ["Needs input: the harness asked a question."] : []),
				`Exit: ${job.exit_code ?? "pending"}`,
				...(job.error ? [`Error: ${job.error}`] : []),
				...(job.progress?.length
					? ["", "Live output:", ...job.progress.slice(-20)]
					: []),
				...(job.stdout ? ["", "Output:", ...job.stdout.split(/\r?\n/).slice(0, 12)] : []),
				...(job.stderr ? ["", "Stderr:", ...job.stderr.split(/\r?\n/).slice(0, 8)] : []),
			],
		}));
}

/** Persisted session-list rows for the Activity page. */
export function statusSessionRows(
	sessions: SessionInfo[],
	options: { currentId: string | undefined; live: Set<string>; defaultProject: string },
): StatusRow[] {
	const rows = sessions
		.map((session) => {
			const project = session.workspaceRoot
				? (session.workspaceRoot.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || options.defaultProject)
				: options.defaultProject;
			// Resident Maki, delegated children and archived sessions are
			// debug-only rows; the page hides them unless the workers toggle
			// is on.
			const worker = isWorkerSession(session);
			// A persisted session's "active" status means "not archived";
			// it is not proof that a turn is running right now. Only the
			// in-flight turn registry can make the live dot green.
			const running = options.live.has(session.id);
			const state = running
				? "active"
				: session.status === "active"
					? "inactive"
					: session.status || "inactive";
			return {
				id: `session:${session.id}`,
				label: session.title || "untitled",
				detail: `${session.provider || "?"} / ${session.model || "?"}`,
				state,
				running,
				worker,
				updatedAt: session.lastActivity ?? undefined,
				logs: [
					`Session: ${session.id}`,
					`Title: ${session.title || "untitled"}`,
					`Project: ${project}`,
					`Route: ${session.provider || "?"} / ${session.model || "?"}`,
					`Status: ${state}`,
					`Last activity: ${session.lastActivity || "unknown"}`,
					...(session.isResident
						? ["Kind: resident (Maki)"]
						: session.parentSessionId
							? ["Kind: delegated worker"]
							: session.status === "archived"
								? ["Kind: archived"]
								: []),
					...(session.parentSessionId ? [`Parent: ${session.parentSessionId}`] : []),
				],
			};
		})
		.sort((left, right) => {
			if (left.id === `session:${options.currentId}`) return -1;
			if (right.id === `session:${options.currentId}`) return 1;
			return (right.updatedAt ?? "").localeCompare(left.updatedAt ?? "");
		});
	// Keep the 40-row bound but never let debug-only rows crowd user chats
	// out of the default view. The workers toggle still reveals them after
	// the user rows.
	return [...rows.filter(row => !row.worker), ...rows.filter(row => row.worker)].slice(0, 40);
}

/**
 * Self-improvement proposals. Row id encodes the action so the Activity
 * onOpen handler can accept/decline without a second lookup. Pending rows come
 * first; applied/declined/failed stay visible as recent history.
 */
export function statusRsiProposalRows(proposals: RsiProposalView[]): StatusRow[] {
	const order: Record<string, number> = { pending: 0, scheduled: 1, applying: 2 };
	return [...proposals]
		.sort((a, b) => (order[a.status] ?? 3) - (order[b.status] ?? 3)
			|| (b.created_at ?? "").localeCompare(a.created_at ?? ""))
		.slice(0, 64)
		.map(proposal => ({
			id: `rsi:${proposal.id}`,
			label: `${proposal.kind.toUpperCase()} · ${proposal.title}`,
			detail: proposal.status === "pending"
				? `${proposal.origin} · accept or decline`
				: proposal.status === "scheduled"
					? "accepted · applies on next launch"
					: proposal.status,
			state: proposal.status === "pending"
				? "pending"
				: proposal.status === "applied"
					? "approved"
					: proposal.status === "failed"
						? "failed"
						: proposal.status,
			updatedAt: proposal.created_at,
			logs: [
				`Proposal: ${proposal.id}`,
				`Kind: ${proposal.kind}`,
				`Status: ${proposal.status}`,
				`Origin: ${proposal.origin}`,
				...(proposal.payload?.target ? [`Target: ${proposal.payload.target}`] : []),
				...(proposal.applied_revision != null ? [`Applied as revision: ${proposal.applied_revision}`] : []),
				"",
				"Why:",
				proposal.rationale || "(no rationale)",
				...(proposal.payload?.instruction ? ["", "Instruction:", proposal.payload.instruction] : []),
				...(proposal.error ? ["", `Error: ${proposal.error}`] : []),
			],
			preview: proposal.diff ? proposal.diff.split(/\r?\n/).slice(0, 12) : undefined,
		}));
}

/** Retained RSI revisions to roll back to. Row id carries the revision number. */
export function statusRsiVersionRows(
	revisions: RsiRevisionView[],
	current: number | undefined,
): StatusRow[] {
	return [...revisions]
		.sort((a, b) => b.revision - a.revision)
		.slice(0, 50)
		.map(revision => ({
			id: `rsi-version:${revision.revision}`,
			label: `Revision ${revision.revision} · ${revision.reason}`,
			detail: revision.revision === current
				? "current"
				: `${revision.status} · press enter to roll back`,
			state: revision.revision === current ? "active" : revision.status,
			updatedAt: revision.created_at,
			logs: [
				`Revision: ${revision.revision}`,
				`Reason: ${revision.reason}`,
				`Status: ${revision.status}`,
				...(revision.revision === current ? ["This is the current revision."] : []),
			],
		}));
}
