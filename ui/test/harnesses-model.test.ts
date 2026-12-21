// Live Harnesses view-model + controller: merge interop detection, ACP
// discovery/sessions and background jobs into live-first rows, refresh with
// stale retention/coalescing, and map actions onto the governed RPC contracts.
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ScreenView } from "../src/app/contracts.ts";
import {
	MAX_RETAINED_HARNESS_JOBS,
	HarnessesController,
	type HarnessesControllerHost,
} from "../src/app/harnesses.ts";
import type { FleetAcpSession, FleetOverview } from "../src/fleet.ts";
import {
	buildHarnessRows,
	canonicalHarnessKey,
	firstPendingApproval,
	firstRunningAcp,
	firstRunningJob,
	formatIsoElapsed,
	harnessActionHints,
	harnessSummaryLines,
	preferredAcpSession,
	type HarnessJobView,
	type HarnessSnapshot,
} from "../src/harnesses.ts";
import type { HarnessListResult, HarnessRow, InteropActionResult } from "../src/protocol.ts";

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function harnessRow(overrides: Partial<HarnessRow> = {}): HarnessRow {
	return {
		key: "opencode",
		label: "OpenCode",
		installed: true,
		version: "opencode v2.0.26",
		running: false,
		registered: true,
		scope: "project",
		runSupported: false,
		runHint: null,
		...overrides,
	};
}

function job(overrides: Partial<HarnessJobView> = {}): HarnessJobView {
	return {
		id: "abcdef012345",
		owner_session_id: "owner-session",
		session_id: "child-session",
		platform: "codex",
		task: "Summarize the repository",
		status: "running",
		needs_input: false,
		started_at: null,
		ended_at: null,
		exit_code: null,
		command: [],
		stdout: "",
		stderr: "",
		error: "",
		progress: [],
		...overrides,
	};
}

function acpSession(overrides: Partial<FleetAcpSession> = {}): FleetAcpSession {
	return {
		id: "acp_0123456789abcdef",
		agent: "claude-code",
		vendor: "anthropic",
		cwd: "/tmp/repo",
		state: "ready",
		processAlive: true,
		processId: 4242,
		agentInfo: { name: "Claude", version: "1.0" },
		sessions: ["ext-1"],
		machinaSessionId: "chat-session-1",
		turnId: "acp:acp_0123456789abcdef",
		permissionMode: "ask",
		stats: { prompts: 1 },
		promptState: {
			running: false,
			sessionId: "ext-1",
			startedAt: null,
			finishedAt: null,
			stopReason: "end_turn",
			timedOut: false,
			error: "",
			backpressureDropped: 0,
			text: "",
			pendingSteer: false,
		},
		pendingApprovals: [],
		pendingApprovalCount: 0,
		historyTail: [
			{ type: "text", content: "checking files" },
			{ type: "tool_call", title: "pytest", kind: "execute" },
		],
		preview: "checking files",
		branch: "main",
		externalAuthority: true,
		...overrides,
	};
}

function overview(overrides: Partial<FleetOverview> = {}): FleetOverview {
	return {
		generatedAt: "2026-12-20T12:00:00Z",
		sources: [
			{ name: "agents", ok: true, error: "" },
			{ name: "acp", ok: true, error: "" },
			{ name: "harnesses", ok: true, error: "" },
		],
		counts: {
			connectedAgents: 0,
			foundAgents: 0,
			liveAcpSessions: 0,
			runningAcpPrompts: 0,
			pendingApprovals: 0,
			errorSessions: 0,
			activeWorktrees: 0,
			retainedWorktrees: 0,
			pendingTriggers: 0,
			pendingDeliveries: 0,
			activeTriggers: 0,
			teams: 0,
		},
		agents: [],
		harnesses: [],
		acpSessions: [],
		worktrees: [],
		ships: [],
		triggers: [],
		triggerDeliveries: [],
		team: { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: false },
		settings: { triggersEnabled: false, teamMode: false, worktreeIsolation: "auto", pushNotificationsEnabled: false },
		...overrides,
	};
}

function list(rows: HarnessRow[], overrides: Partial<HarnessListResult> = {}): HarnessListResult {
	return {
		harnesses: rows,
		stateFile: "/tmp/interop-state.json",
		runTimeoutSeconds: 300,
		cached: false,
		checkedAt: "2026-12-20T11:59:00Z",
		refreshing: false,
		...overrides,
	};
}

// ─── Pure view-model ────────────────────────────────────────────────────────

test("buildHarnessRows merges interop, ACP aliases, sessions and jobs into live-first rows", () => {
	const startedAt = Math.floor(Date.now() / 1000) - 5;
	const snapshot: HarnessSnapshot = {
		loading: false,
		stale: false,
		interop: list([
			harnessRow(),
			harnessRow({ key: "claude", label: "Claude Code", registered: false, scope: null, version: "1.0.5", runSupported: true, runHint: "claude -p <prompt>" }),
			harnessRow({ key: "codex", label: "Codex", registered: false, scope: null, runSupported: true, runHint: "codex exec <prompt>" }),
		]),
		fleet: overview({
			agents: [
				{ name: "machina", vendor: "machina", configured: false, found: true, installedPath: "/bin/machina", description: "", connected: false },
				{ name: "claude-code", vendor: "anthropic", configured: false, found: true, installedPath: "/bin/claude-code-acp", description: "", connected: true },
				{ name: "fixture", vendor: "configured", configured: true, found: true, installedPath: "/bin/fixture", description: "Fixture ACP", connected: true },
				{ name: "codex", vendor: "openai", configured: false, found: false, installedPath: null, description: "", connected: false },
				{ name: "ghost", vendor: "none", configured: false, found: false, installedPath: null, description: "", connected: false },
			],
			acpSessions: [
				acpSession({
					agent: "claude-code",
					state: "ready",
					promptState: {
						running: true,
						sessionId: "ext-1",
						startedAt,
						finishedAt: null,
						stopReason: null,
						timedOut: false,
						error: "",
						backpressureDropped: 0,
						text: "inspecting the parser",
						pendingSteer: false,
					},
					pendingApprovals: [{
						requestId: "req-12345678",
						sessionId: "chat-session-1",
						turnId: "acp:acp_1",
						operation: "acp.external.request",
						target: "pytest -q",
						argv: ["pytest", "-q"],
						digest: "sha256:abc",
					}],
					pendingApprovalCount: 1,
				}),
				acpSession({
					id: "acp_fixture",
					agent: "fixture",
					state: "ready",
					machinaSessionId: "fixture-chat",
					promptState: {
						running: false,
						sessionId: "ext-2",
						startedAt: null,
						finishedAt: null,
						stopReason: "end_turn",
						timedOut: false,
						error: "",
						backpressureDropped: 0,
						text: "",
						pendingSteer: false,
					},
				}),
			],
		}),
		jobs: [
			job({ id: "job-codex", platform: "codex", status: "running", task: "Fix the tests", progress: ["reading files"] }),
			job({ id: "job-opencode", platform: "opencode", status: "error", error: "boom", started_at: "2026-12-20T11:00:00Z", ended_at: "2026-12-20T11:01:00Z" }),
		],
	};

	const rows = buildHarnessRows(snapshot);
	assert.deepEqual(rows.map((row) => row.key), ["claude", "codex", "opencode", "fixture"]);
	assert.ok(!rows.some((row) => row.key === "machina" || row.key === "ghost"), "self/unavailable agents stay out");

	const claude = rows[0]!;
	assert.equal(claude.label, "Claude Code");
	assert.equal(claude.interop?.key, "claude");
	assert.equal(claude.agent?.name, "claude-code");
	assert.equal(claude.acpAgentName, "claude-code");
	assert.equal(claude.connected, true);
	assert.equal(claude.pendingApprovals, 1);
	assert.equal(claude.runningPrompts, 1);
	assert.equal(claude.state, "awaiting approval");
	assert.equal(claude.stateTone, "warning");
	assert.equal(claude.live, true);
	assert.match(claude.stateLine, /approval 1/);
	assert.match(claude.stateLine, /ACP turn running/);
	const claudeHints = harnessActionHints(claude);
	for (const expected of ["g", "u", "n", "p", "t", "a", "d", "x", "o"]) assert.ok(claudeHints.includes(expected), `missing ${expected}`);
	assert.ok(!claudeHints.includes("c"), "connected agent does not offer connect");
	assert.ok(!claudeHints.includes("s"), "no running job to stop");

	const codex = rows[1]!;
	assert.equal(codex.state, "running");
	assert.equal(codex.stateTone, "success");
	assert.equal(codex.activeJobs.length, 1);
	assert.match(codex.stateLine, /job running/);
	assert.deepEqual(codex.openTarget, { sessionId: "child-session", label: "job job-codex" });
	assert.equal(firstRunningJob(codex)?.id, "job-codex");
	const codexHints = harnessActionHints(codex);
	for (const expected of ["g", "u", "n", "s", "o"]) assert.ok(codexHints.includes(expected));
	assert.ok(!codexHints.includes("c"), "missing ACP adapter -> connect is not offered");

	const opencode = rows[2]!;
	assert.equal(opencode.state, "error");
	assert.equal(opencode.stateLine, "last run failed");
	assert.equal(opencode.stateTone, "error");
	assert.equal(opencode.registered, true);
	assert.equal(opencode.interop?.version, "opencode v2.0.26");
	assert.equal(opencode.jobs[0]?.id, "job-opencode");

	const fixture = rows[3]!;
	assert.equal(fixture.label, "fixture");
	assert.equal(fixture.interop, undefined);
	assert.equal(fixture.connected, true);
	assert.equal(fixture.installed, true);
	assert.deepEqual(fixture.openTarget, { sessionId: "fixture-chat", label: "ACP fixture" });
	assert.deepEqual(harnessActionHints(fixture).slice(0, 4), ["p", "Prompt ACP", "x", "Disconnect ACP"]);
	assert.equal(firstRunningAcp(fixture), undefined);
	assert.equal(preferredAcpSession(fixture)?.id, "acp_fixture");
});

test("row states cover idle/attention/edge cases and summary counts stay honest", () => {
	const base: HarnessSnapshot = { loading: false, stale: false, jobs: [] };
	assert.equal(canonicalHarnessKey("Claude-Code"), "claude");
	assert.equal(canonicalHarnessKey(" claude "), "claude");
	assert.equal(formatIsoElapsed("2026-01-01T00:00:00Z", "2026-01-01T00:01:05Z"), "1m 5s");
	assert.equal(formatIsoElapsed(null), "");
	assert.equal(formatIsoElapsed("not-a-date"), "");

	// Interop-only idle progression: CLI running -> registered -> installed -> not installed.
	const running = buildHarnessRows({ ...base, interop: list([harnessRow({ running: true, registered: true })]) })[0]!;
	assert.equal(running.state, "CLI running");
	assert.equal(running.stateTone, "success");
	const registered = buildHarnessRows({ ...base, interop: list([harnessRow({ registered: true })]) })[0]!;
	assert.equal(registered.state, "registered");
	assert.equal(registered.stateTone, "muted");
	const installed = buildHarnessRows({ ...base, interop: list([harnessRow({ registered: false })]) })[0]!;
	assert.equal(installed.state, "installed");
	const missing = buildHarnessRows({ ...base, interop: list([harnessRow({ installed: false, registered: false })]) })[0]!;
	assert.equal(missing.state, "not installed");

	// Finished jobs: needs input, stopped, and first-run failure.
	const needsInput = buildHarnessRows({
		...base,
		interop: list([harnessRow({ key: "codex", label: "Codex" })]),
		jobs: [job({ status: "complete", needs_input: true, stdout: "Which branch should I use?" })],
	})[0]!;
	assert.equal(needsInput.state, "needs input");
	assert.equal(needsInput.stateTone, "warning");
	assert.equal(needsInput.needsInput, 1);
	assert.equal(harnessActionHints(needsInput).includes("s"), false);
	const stopped = buildHarnessRows({
		...base,
		interop: list([harnessRow({ key: "codex", label: "Codex" })]),
		jobs: [job({ status: "stopped" })],
	})[0]!;
	assert.equal(stopped.state, "stopped");
	assert.equal(stopped.stateLine, "last run stopped");
	assert.equal(stopped.stateTone, "warning");

	// ACP-only history without a discovery row, failed session, and job-only platform.
	const acpIssue = buildHarnessRows({
		...base,
		fleet: overview({
			acpSessions: [acpSession({ agent: "custom", state: "failed", promptState: { ...acpSession().promptState, stopReason: "failed", error: "crashed" } })],
		}),
	})[0]!;
	assert.equal(acpIssue.label, "custom");
	assert.equal(acpIssue.state, "ACP error");
	assert.equal(acpIssue.stateTone, "error");
	assert.equal(acpIssue.acpAvailable, false);
	assert.match(acpIssue.stateLine, /ACP error/);

	const jobOnly = buildHarnessRows({
		...base,
		jobs: [job({ id: "job-only", platform: "hermes", status: "complete", task: "done" })],
	})[0]!;
	assert.equal(jobOnly.label, "hermes");
	assert.equal(jobOnly.installed, false);
	assert.equal(jobOnly.openTarget?.label, "job job-only");
	assert.ok(harnessActionHints(jobOnly).includes("o"));
	assert.ok(!harnessActionHints(jobOnly).includes("g"));

	// ACP availability uses the discovered executable, not interop alone.
	const interopOnly = buildHarnessRows({
		...base,
		interop: list([harnessRow({ key: "claude", label: "Claude Code", installed: true })]),
		fleet: overview({
			agents: [{ name: "claude-code", vendor: "anthropic", configured: false, found: false, installedPath: null, description: "", connected: false }],
		}),
	})[0]!;
	assert.equal(interopOnly.acpAvailable, false);
	assert.ok(!harnessActionHints(interopOnly).includes("c"));

	// Pending approval discovery and summary counts.
	const rows = buildHarnessRows({
		...base,
		interop: list([harnessRow({ key: "claude", label: "Claude Code" }), harnessRow({ key: "codex", label: "Codex", registered: false })]),
		jobs: [job({ id: "job-1", platform: "codex", status: "running" }), job({ id: "job-2", platform: "codex", status: "complete", needs_input: true, started_at: "2026-12-20T10:00:00Z" })],
		fleet: overview({
			acpSessions: [acpSession({
				promptState: {
					...acpSession().promptState,
					running: true,
					startedAt: Math.floor(Date.now() / 1000) - 4,
				},
				pendingApprovals: [{ requestId: "r1", sessionId: "s1", turnId: "t1", operation: "op" }],
				pendingApprovalCount: 1,
			})],
		}),
	});
	const summary = harnessSummaryLines(rows).join(" | ");
	assert.match(summary, /Installed 2\/2/);
	assert.match(summary, /Registered 1/);
	assert.match(summary, /Connected 1/);
	assert.match(summary, /Working 2 \(1 job · 1 ACP turn\)/);
	assert.match(summary, /Approvals 1/);
	assert.match(summary, /Needs input 1/);
	assert.deepEqual(harnessSummaryLines([]), []);
	const claude = rows.find((row) => row.key === "claude")!;
	const pending = firstPendingApproval(claude);
	assert.equal(pending?.approval.requestId, "r1");
	assert.equal(firstPendingApproval(rows.find((row) => row.key === "codex")!), undefined);
});

// ─── Controller refresh/staleness/events ────────────────────────────────────

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (reason: unknown) => void;
	const promise = new Promise<T>((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

function controllerHarness(initialVisible = true) {
	let screen: ScreenView = "status";
	let visible = initialVisible;
	let currentSessionId: string | undefined = "sess-current";
	let exiting = false;
	let renders = 0;
	const opened: string[] = [];
	let closed = 0;
	const requests: Array<{ method: string; params: Record<string, unknown> | undefined }> = [];
	const pending: Array<{ method: string; params: Record<string, unknown> | undefined; d: ReturnType<typeof deferred<unknown>> }> = [];
	let autoRespond: ((method: string, params: Record<string, unknown> | undefined) => unknown) | undefined;
	const host: HarnessesControllerHost = {
		request: async <T>(method: string, params?: Record<string, unknown>): Promise<T> => {
			requests.push({ method, params });
			if (autoRespond) return autoRespond(method, params) as T;
			const d = deferred<unknown>();
			pending.push({ method, params, d });
			return await d.promise as T;
		},
		currentSessionId: () => currentSessionId,
		screen: () => screen,
		visible: () => visible,
		isExiting: () => exiting,
		openFamily: async (sessionId: string) => { opened.push(sessionId); },
		closeScreen: () => { closed += 1; screen = "chat"; visible = false; },
		requestRender: () => { renders += 1; },
	};
	const controller = new HarnessesController(host);
	return {
		host,
		controller,
		requests,
		pending,
		opened,
		closed: () => closed,
		renders: () => renders,
		setScreen: (value: ScreenView) => { screen = value; },
		setVisible: (value: boolean) => { visible = value; },
		setCurrentSessionId: (value: string | undefined) => { currentSessionId = value; },
		setExiting: (value: boolean) => { exiting = value; },
		setAutoRespond: (handler: typeof autoRespond) => { autoRespond = handler; },
	};
}

const GOOD_INTEROP = list([harnessRow({ key: "codex", label: "Codex", registered: false, scope: null, runSupported: true, runHint: "codex exec <prompt>" })]);
const GOOD_FLEET = overview({
	agents: [{ name: "codex", vendor: "openai", configured: false, found: true, installedPath: "/bin/codex-acp", description: "", connected: false }],
});

test("HarnessesController refreshes all three live sources, coalesces, and fences off-screen work", async () => {
	const h = controllerHarness(false);
	const { controller } = h;
	try {
		assert.equal(controller.snapshot().loading, true);
		await controller.refresh();
		assert.equal(h.requests.length, 0, "off-screen refresh is inert");
		controller.requestRefresh();
		assert.equal(h.requests.length, 0);

		h.setScreen("status");
		h.setVisible(true);
		const live = controller.refresh();
		assert.deepEqual(h.requests.map((r) => r.method), ["interop.list", "fleet.overview", "interop.jobs"]);
		assert.deepEqual(h.requests[2]!.params, {}, "jobs are listed across all sessions");
		controller.requestRefresh();
		controller.requestRefresh();
		assert.equal(h.pending.length, 3, "in-flight refreshes coalesce into one pending cycle");
		h.pending[0]!.d.resolve(GOOD_INTEROP);
		h.pending[1]!.d.resolve(GOOD_FLEET);
		h.pending[2]!.d.resolve({ jobs: [job()] });
		await live;
		await tick();
		assert.equal(h.pending.length, 6, "exactly one follow-up refresh ran for coalesced requests");
		h.pending[3]!.d.resolve(GOOD_INTEROP);
		h.pending[4]!.d.resolve(GOOD_FLEET);
		h.pending[5]!.d.resolve({ jobs: [job()] });
		await tick();
		const snapshot = controller.snapshot();
		assert.equal(snapshot.loading, false);
		assert.equal(snapshot.stale, false);
		assert.equal(snapshot.error, undefined);
		assert.match(snapshot.updatedAt ?? "", /^\d{2}:\d{2}:\d{2}$/);
		assert.equal(snapshot.interop?.harnesses[0]?.key, "codex");
		assert.equal(snapshot.fleet?.agents[0]?.name, "codex");
		assert.equal(snapshot.jobs[0]?.id, "abcdef012345");
		assert.ok(h.renders() > 0);

		// Switching away while a refresh is in flight publishes nothing.
		h.requests.length = 0;
		const fenced = controller.refresh();
		h.setVisible(false);
		h.setScreen("chat");
		h.pending[6]!.d.resolve(list([harnessRow({ key: "other", label: "Other" })]));
		h.pending[7]!.d.resolve(GOOD_FLEET);
		h.pending[8]!.d.resolve({ jobs: [] });
		await fenced;
		assert.equal(controller.snapshot().interop?.harnesses[0]?.key, "codex", "late off-screen result is discarded");

		// Exit also fences a late response.
		h.setScreen("status");
		h.setVisible(true);
		const exitingRefresh = controller.refresh();
		h.setExiting(true);
		h.pending[9]!.d.resolve(list([]));
		h.pending[10]!.d.resolve(GOOD_FLEET);
		h.pending[11]!.d.resolve({ jobs: [] });
		await exitingRefresh;
		assert.equal(controller.snapshot().interop?.harnesses[0]?.key, "codex");
	} finally {
		controller.dispose();
	}
});

test("HarnessesController keeps last known data marked stale, rejects invalid payloads, and clears on recovery", async () => {
	const h = controllerHarness(true);
	const { controller } = h;
	try {
		const load = controller.refresh();
		h.pending[0]!.d.resolve(GOOD_INTEROP);
		h.pending[1]!.d.resolve(GOOD_FLEET);
		h.pending[2]!.d.resolve({ jobs: [job({ id: "job-a" })] });
		await load;
		const firstUpdated = controller.snapshot().updatedAt;
		assert.ok(firstUpdated);

		// Partial failure: interop succeeds with new data; fleet/jobs fail but old data stays.
		const partial = controller.refresh();
		h.pending[3]!.d.resolve(list([harnessRow({ key: "codex", label: "Codex", version: "9.9.9", registered: false, scope: null, runSupported: true, runHint: "codex exec <prompt>" })]));
		h.pending[4]!.d.reject(new Error("gateway offline"));
		h.pending[5]!.d.reject(new Error("jobs unavailable"));
		await partial;
		const stale = controller.snapshot();
		assert.equal(stale.stale, true);
		assert.equal(stale.error, "fleet.overview: gateway offline; interop.jobs: jobs unavailable");
		assert.equal(stale.interop?.harnesses[0]?.version, "9.9.9");
		assert.equal(stale.fleet?.agents[0]?.name, "codex", "previous fleet snapshot retained");
		assert.equal(stale.jobs[0]?.id, "job-a", "previous jobs retained");
		assert.notEqual(stale.updatedAt, undefined);

		// Invalid payload is refused instead of replacing the good snapshot.
		const invalid = controller.refresh();
		h.pending[6]!.d.resolve(GOOD_INTEROP);
		h.pending[7]!.d.resolve({ nope: true });
		h.pending[8]!.d.resolve({ jobs: "not-an-array" });
		await invalid;
		const refused = controller.snapshot();
		assert.equal(refused.stale, true);
		assert.equal(refused.error, "fleet.overview returned an invalid payload; interop.jobs returned an invalid payload");
		assert.equal(refused.fleet?.agents[0]?.name, "codex");
		assert.equal(refused.jobs[0]?.id, "job-a");

		// All sources failing still retains data and reports offline/stale.
		const failed = controller.refresh();
		h.pending[9]!.d.reject(new Error("down"));
		h.pending[10]!.d.reject(new Error("down"));
		h.pending[11]!.d.reject(new Error("down"));
		await failed;
		assert.equal(controller.snapshot().stale, true);
		assert.equal(controller.snapshot().interop?.harnesses[0]?.key, "codex");

		// Recovery clears stale/error.
		const recovered = controller.refresh();
		h.pending[12]!.d.resolve(GOOD_INTEROP);
		h.pending[13]!.d.resolve(GOOD_FLEET);
		h.pending[14]!.d.resolve({ jobs: [] });
		await recovered;
		const fresh = controller.snapshot();
		assert.equal(fresh.stale, false);
		assert.equal(fresh.error, undefined);
		assert.equal(fresh.loading, false);
		assert.deepEqual(fresh.jobs, []);

		// Empty initial failure (no data) shows offline error and loading=false.
		const freshController = new HarnessesController({
			request: async () => { throw new Error("gateway down"); },
			currentSessionId: () => undefined,
			screen: () => "status",
			visible: () => true,
			isExiting: () => false,
			openFamily: async () => {},
			closeScreen: () => {},
			requestRender: () => {},
		});
		await freshController.refresh();
		assert.equal(freshController.snapshot().loading, false);
		assert.equal(freshController.snapshot().stale, true);
		assert.match(freshController.snapshot().error ?? "", /interop\.list: gateway down/);
		freshController.dispose();
	} finally {
		controller.dispose();
	}
});

test("harness.job events apply immediately, survive an older in-flight poll, and stay capped", async () => {
	const h = controllerHarness(true);
	const { controller } = h;
	try {
		const load = controller.refresh();
		h.pending[0]!.d.resolve(GOOD_INTEROP);
		h.pending[1]!.d.resolve(GOOD_FLEET);
		h.pending[2]!.d.resolve({ jobs: [] });
		await load;

		// Event arrives after the poll started: its newer snapshot must win.
		const poll = controller.refresh();
		const newer = job({ id: "job-event", progress: ["step 2"], status: "running" });
		controller.setJob(newer);
		const extra = job({ id: "job-extra", platform: "hermes", status: "running" });
		controller.setJob(extra);
		assert.equal(controller.snapshot().jobs.length, 2, "event is visible before the poll settles");
		h.pending[3]!.d.resolve(GOOD_INTEROP);
		h.pending[4]!.d.resolve(GOOD_FLEET);
		h.pending[5]!.d.resolve({ jobs: [job({ id: "job-event", progress: ["step 1"], status: "running" })] });
		await poll;
		const byId = new Map(controller.snapshot().jobs.map((entry) => [entry.id, entry]));
		assert.deepEqual(byId.get("job-event")?.progress, ["step 2"], "newer event update is preserved");
		assert.equal(byId.get("job-extra")?.platform, "hermes", "event-only job is not dropped by the stale list");
		assert.ok(h.renders() > 0);

		// Invalid events are ignored; cap evicts oldest finished jobs before running work.
		controller.setJob({ ...job(), id: "" });
		controller.setJob(job({ id: "job-running", status: "running" }));
		for (let index = 0; index < MAX_RETAINED_HARNESS_JOBS + 10; index++) {
			controller.setJob(job({ id: `job-done-${index}`, status: "complete", started_at: null }));
		}
		const jobs = controller.snapshot().jobs;
		assert.ok(jobs.length <= MAX_RETAINED_HARNESS_JOBS);
		assert.ok(jobs.some((entry) => entry.id === "job-running"), "running work outlives finished overflow");
		assert.ok(!jobs.some((entry) => entry.id === "job-done-0"), "oldest finished work is evicted");

		// dispose is terminal: no rendering or event application afterwards.
		const rendersBefore = h.renders();
		controller.dispose();
		controller.setJob(job({ id: "job-after-dispose" }));
		assert.equal(h.renders(), rendersBefore);
		assert.ok(!controller.snapshot().jobs.some((entry) => entry.id === "job-after-dispose"));
	} finally {
		controller.dispose();
	}
});

// ─── Controller actions ─────────────────────────────────────────────────────

test("HarnessesController actions map onto governed gateway RPCs and report honest outcomes", async () => {
	const h = controllerHarness(true);
	const { controller } = h;
	const calls: Array<{ method: string; params: Record<string, unknown> | undefined }> = [];
	let responses: Record<string, unknown> = {};
	h.setAutoRespond((method, params) => {
		calls.push({ method, params });
		if (Object.prototype.hasOwnProperty.call(responses, method)) {
			const value = responses[method];
			if (value instanceof Error) throw value;
			return value;
		}
		if (method === "interop.list") return GOOD_INTEROP;
		if (method === "fleet.overview") return GOOD_FLEET;
		if (method === "interop.jobs") return { jobs: [] };
		return {};
	});
	try {
		// Seed interop data (run deadline + label) with one live refresh.
		await controller.refresh();
		h.setVisible(false); // action RPCs are tested without trailing refresh traffic

		responses = {
			"interop.enable": {
				platform: "codex", action: "enable", ok: true, changed: true,
				message: "registered `machina` for Codex (global scope).",
				steps: ["run: codex mcp add"],
				verify: { ok: true, detail: "present in `codex mcp list --json`" },
				argv: [],
			} satisfies InteropActionResult,
		};
		const registered = await controller.register("codex");
		assert.equal(registered.ok, true);
		assert.match(registered.message, /registered `machina` for Codex/);
		assert.match(registered.message, /verified: present in `codex mcp list --json`/);
		assert.deepEqual(calls.at(-1), { method: "interop.enable", params: { platform: "codex" } });

		responses = {
			"interop.disable": {
				platform: "codex", action: "disable", ok: false, changed: false,
				message: "no remove subcommand; edit config manually",
				steps: [], verify: {}, argv: [],
			} satisfies InteropActionResult,
		};
		const unregistered = await controller.unregister("codex");
		assert.equal(unregistered.ok, false);
		assert.match(unregistered.message, /no remove subcommand/);
		assert.deepEqual(calls.at(-1), { method: "interop.disable", params: { platform: "codex" } });

		responses = {};
		calls.length = 0;
		responses["interop.run"] = { background: true, status: "started", jobId: "job-9", platform: "codex", timeout: 300 };
		const started = await controller.runTask("codex", "  summarize the repo  ");
		assert.equal(started.ok, true);
		assert.match(started.message, /Codex started in the background \(job job-9\)/);
		assert.deepEqual(calls.at(-1), {
			method: "interop.run",
			params: { platform: "codex", prompt: "summarize the repo", timeout: 300, background: true, sessionId: "sess-current" },
		});

		// Missing session / empty prompt / missing deadline refuse before running.
		calls.length = 0;
		responses["interop.run"] = new Error("should not run");
		h.setCurrentSessionId(undefined);
		const noSession = await controller.runTask("codex", "hi");
		assert.equal(noSession.ok, false);
		assert.match(noSession.message, /Open a chat session first/);
		h.setCurrentSessionId("sess-current");
		const empty = await controller.runTask("codex", "   ");
		assert.equal(empty.ok, false);
		assert.match(empty.message, /Empty prompt/);
		assert.equal(calls.length, 0);
		const noDeadline = new HarnessesController({
			request: async <T,>() => ({ harnesses: [] } as T),
			currentSessionId: () => "sess-current",
			screen: () => "status",
			visible: () => true,
			isExiting: () => false,
			openFamily: async () => {},
			closeScreen: () => {},
			requestRender: () => {},
		});
		await noDeadline.refresh();
		const refused = await noDeadline.runTask("codex", "hi");
		assert.equal(refused.ok, false);
		assert.match(refused.message, /does not report its harness run deadline/);
		noDeadline.dispose();

		// Stop job calls interop.jobs with the owner session and applies the returned job.
		responses = { "interop.jobs": { job: job({ id: "job-stop", status: "stopped", ended_at: "2026-12-20T12:01:00Z" }) } };
		const stopped = await controller.stopJob("owner-session", "job-stop");
		assert.equal(stopped.ok, true);
		assert.match(stopped.message, /stopped/);
		assert.deepEqual(calls.at(-1), { method: "interop.jobs", params: { sessionId: "owner-session", stopJobId: "job-stop" } });
		assert.ok(controller.snapshot().jobs.some((entry) => entry.id === "job-stop" && entry.status === "stopped"));
		responses = { "interop.jobs": { job: job({ id: "job-stop", status: "complete" }) } };
		assert.match((await controller.stopJob("owner-session", "job-stop")).message, /already ended/);

		// ACP connect/prompt/cancel/approval/close.
		responses = { "acp.connect": { session: { id: "acp_new", agent: "codex" }, machinaSessionId: "sess-current" } };
		assert.match((await controller.connectAgent("codex")).message, /Connected codex over ACP/);
		assert.deepEqual(calls.at(-1), { method: "acp.connect", params: { agent: "codex", permissionMode: "ask", machinaSessionId: "sess-current" } });
		h.setCurrentSessionId(undefined);
		await controller.connectAgent("codex");
		assert.deepEqual(calls.at(-1), { method: "acp.connect", params: { agent: "codex", permissionMode: "ask" } });
		h.setCurrentSessionId("sess-current");

		responses = { "acp.prompt.steer": { queued: true } };
		assert.match((await controller.promptAcp("acp_1", " run tests ")).message, /Steer queued/);
		assert.deepEqual(calls.at(-1), { method: "acp.prompt.steer", params: { sessionId: "acp_1", text: "run tests" } });
		responses = { "acp.prompt.steer": { queued: false } };
		assert.match((await controller.promptAcp("acp_1", "run tests")).message, /Prompt started/);
		const emptyPrompt = await controller.promptAcp("acp_1", "  ");
		assert.equal(emptyPrompt.ok, false);
		responses = {};
		assert.match((await controller.cancelAcp("acp_1")).message, /Cancellation sent/);
		assert.deepEqual(calls.at(-1), { method: "acp.cancel", params: { sessionId: "acp_1" } });
		assert.match((await controller.resolveApproval("sess-current", "req-12345678", "approved")).message, /Approved req-1234/);
		assert.deepEqual(calls.at(-1), {
			method: "acp.resolvePermission",
			params: { machinaSessionId: "sess-current", requestId: "req-12345678", verdict: "approved", grant: "once" },
		});
		assert.match((await controller.resolveApproval("sess-current", "req-12345678", "denied")).message, /Denied req-1234/);
		assert.match((await controller.closeAcp("acp_1")).message, /disconnected/);
		assert.deepEqual(calls.at(-1), { method: "acp.close", params: { sessionId: "acp_1" } });

		// Rejections become honest outcome errors instead of throwing into the page.
		responses = { "acp.cancel": new Error("gateway offline") };
		const failed = await controller.cancelAcp("acp_1");
		assert.deepEqual(failed, { ok: false, message: "Cancel ACP turn failed: gateway offline" });

		// openSession navigates to the conversation and closes the page if needed.
		h.setScreen("status");
		await controller.openSession("child-session");
		assert.deepEqual(h.opened, ["child-session"]);
		assert.equal(h.closed(), 1);
		assert.equal(h.host.screen(), "chat");
		await controller.openSession("second-session");
		assert.deepEqual(h.opened, ["child-session", "second-session"]);
		assert.equal(h.closed(), 1, "screen already chat -> no extra closeScreen");
	} finally {
		controller.dispose();
	}
});
