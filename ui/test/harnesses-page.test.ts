// Live Fleet panel: split/stacked rendering, live job/ACP updates,
// selection preservation, cached/stale/offline states, and confirmed actions.
import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, visibleWidth, type TUI, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { FleetPanel } from "../src/components/FleetPanel.ts";
import { StatusPage, type StatusSnapshot } from "../src/components/StatusPage.ts";
import type { FleetAcpSession, FleetOverview } from "../src/fleet.ts";
import type {
	HarnessActionHandlers,
	HarnessActionOutcome,
	HarnessJobView,
	HarnessSnapshot,
} from "../src/harnesses.ts";
import type { HarnessListResult, HarnessRow } from "../src/protocol.ts";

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
		id: "job-codex1",
		owner_session_id: "owner-1",
		session_id: "child-codex",
		platform: "codex",
		task: "Fix the parser",
		status: "running",
		needs_input: false,
		started_at: null,
		ended_at: null,
		exit_code: null,
		command: [],
		stdout: "",
		stderr: "",
		error: "",
		progress: ["reading src/parser.py", "running tests"],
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
		machinaSessionId: "chat-claude",
		turnId: "acp:acp_0123456789abcdef",
		permissionMode: "ask",
		stats: { prompts: 1, updatesReceived: 10, updatesDropped: 0, cancels: 0 },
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
		historyTail: [],
		preview: "",
		branch: "main",
		externalAuthority: true,
		...overrides,
	};
}

function overview(overrides: Partial<FleetOverview> = {}): FleetOverview {
	return {
		generatedAt: "2026-12-20T12:00:05Z",
		sources: [
			{ name: "agents", ok: true, error: "" },
			{ name: "acp", ok: true, error: "" },
			{ name: "harnesses", ok: true, error: "" },
		],
		counts: {
			connectedAgents: 2,
			foundAgents: 3,
			liveAcpSessions: 2,
			runningAcpPrompts: 1,
			pendingApprovals: 1,
			errorSessions: 0,
			activeWorktrees: 0,
			retainedWorktrees: 0,
			pendingTriggers: 0,
			pendingDeliveries: 0,
			activeTriggers: 0,
			teams: 0,
		},
		agents: [
			{ name: "opencode", vendor: "opencode", configured: false, found: true, installedPath: "/bin/opencode", description: "", connected: false },
			{ name: "codex", vendor: "openai", configured: false, found: true, installedPath: "/bin/codex-acp", description: "", connected: false },
			{ name: "claude-code", vendor: "anthropic", configured: false, found: true, installedPath: "/bin/claude-code-acp", description: "", connected: true },
			{ name: "fixture", vendor: "configured", configured: true, found: true, installedPath: "/bin/fixture", description: "Fixture ACP", connected: true },
		],
		harnesses: [],
		acpSessions: [
			acpSession({
				promptState: {
					running: true,
					sessionId: "ext-1",
					startedAt: Math.floor(Date.now() / 1000) - 5,
					finishedAt: null,
					stopReason: null,
					timedOut: false,
					error: "",
					backpressureDropped: 0,
					text: "working on the parser",
					pendingSteer: false,
				},
				pendingApprovals: [{
					requestId: "req-12345678",
					sessionId: "chat-claude",
					turnId: "acp:acp_0123456789abcdef",
					operation: "acp.external.request",
					target: "pytest -q",
					cwd: "/tmp/repo",
					argv: ["pytest", "-q"],
					digest: "sha256:exact-digest",
					status: "pending",
				}],
				pendingApprovalCount: 1,
				historyTail: Array.from({ length: 10 }, (_, index) => ({
					type: "text",
					content: `update line ${index + 1}`,
				})),
				preview: "update line 10",
			}),
			acpSession({
				id: "acp_fixture",
				agent: "fixture",
				vendor: "configured",
				state: "ready",
				processId: 5252,
				agentInfo: { name: "Fixture", version: "0.1.0" },
				machinaSessionId: "fixture-chat",
				historyTail: [{ type: "text", content: "fixture ready" }],
				preview: "fixture ready",
			}),
		],
		worktrees: [],
		ships: [],
		triggers: [],
		triggerDeliveries: [],
		team: { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: false },
		settings: { triggersEnabled: false, teamMode: false, worktreeIsolation: "auto", pushNotificationsEnabled: false },
		...overrides,
	};
}

function interopList(overrides: Partial<HarnessListResult> = {}): HarnessListResult {
	return {
		harnesses: [
			harnessRow(),
			harnessRow({ key: "codex", label: "Codex", version: "codex-cli 0.162.1", registered: false, scope: null, runSupported: true, runHint: "codex exec <prompt>" }),
			harnessRow({ key: "claude", label: "Claude Code", version: "1.0.5", registered: true, scope: "global", runSupported: true, runHint: "claude -p <prompt>" }),
		],
		stateFile: "/tmp/interop-state.json",
		runTimeoutSeconds: 300,
		cached: false,
		checkedAt: "2026-12-20T11:59:00Z",
		refreshing: false,
		...overrides,
	};
}

function fixtureSnapshot(): HarnessSnapshot {
	return {
		loading: false,
		stale: false,
		updatedAt: "12:00:05",
		interop: interopList(),
		fleet: overview(),
		jobs: [job()],
	};
}

function makeActions() {
	const calls: string[] = [];
	const overrides: Partial<HarnessActionHandlers> = {};
	const outcome = (text: string): Promise<HarnessActionOutcome> => Promise.resolve({ ok: true, message: text });
	const actions: HarnessActionHandlers = {
		refresh: () => { calls.push("refresh"); },
		register: (key) => {
			calls.push(`register:${key}`);
			return overrides.register ? overrides.register(key) : outcome("registered");
		},
		unregister: (key) => {
			calls.push(`unregister:${key}`);
			return overrides.unregister ? overrides.unregister(key) : outcome("unregistered");
		},
		runTask: (key, prompt) => {
			calls.push(`runTask:${key}:${prompt}`);
			return overrides.runTask ? overrides.runTask(key, prompt) : outcome("started in background");
		},
		stopJob: (sessionId, jobId) => {
			calls.push(`stopJob:${sessionId}:${jobId}`);
			return overrides.stopJob ? overrides.stopJob(sessionId, jobId) : outcome("Harness run stopped.");
		},
		connectAgent: (agent) => {
			calls.push(`connectAgent:${agent}`);
			return overrides.connectAgent ? overrides.connectAgent(agent) : outcome("connected");
		},
		promptAcp: (sessionId, text) => {
			calls.push(`promptAcp:${sessionId}:${text}`);
			return overrides.promptAcp ? overrides.promptAcp(sessionId, text) : outcome("prompt started");
		},
		cancelAcp: (sessionId) => {
			calls.push(`cancelAcp:${sessionId}`);
			return overrides.cancelAcp ? overrides.cancelAcp(sessionId) : outcome("cancelled");
		},
		resolveApproval: (sessionId, requestId, verdict) => {
			calls.push(`resolveApproval:${sessionId}:${requestId}:${verdict}`);
			return overrides.resolveApproval ? overrides.resolveApproval(sessionId, requestId, verdict) : outcome("resolved");
		},
		closeAcp: (sessionId) => {
			calls.push(`closeAcp:${sessionId}`);
			return overrides.closeAcp ? overrides.closeAcp(sessionId) : outcome("disconnected");
		},
		openSession: (sessionId) => {
			calls.push(`openSession:${sessionId}`);
			return overrides.openSession ? overrides.openSession(sessionId) : Promise.resolve();
		},
	};
	return { actions, calls, overrides };
}

function pageHarness(initial: HarnessSnapshot, actions = makeActions()) {
	let snapshot = initial;
	let renders = 0;
	const tui = {
		terminal: { columns: 120, rows: 44 },
		requestRender: () => { renders += 1; },
	} as unknown as TUI;
	const page = new FleetPanel(tui, () => snapshot, actions.actions);
	const set = (next: HarnessSnapshot) => { snapshot = next; };
	const render = (width = 120, rows = 44): string[] => page.renderEmbedded(width, rows);
	const plain = (width = 120, rows = 44): string[] => render(width, rows).map((line) => stripTerminalSequences(line));
	const text = (width = 120, rows = 44): string => plain(width, rows).join("\n");
	return { page, set, render, plain, text, actions: actions.actions, calls: actions.calls, overrides: actions.overrides, renders: () => renders };
}

const clickEvent = (x: number, y: number, width = 120, height = 44) => ({
	type: "click",
	button: "left",
	x,
	y,
	screenX: x,
	screenY: y,
	width,
	height,
	shift: false,
	alt: false,
	ctrl: false,
}) as unknown as TuiMouseEvent;

const wheelEvent = (x: number, y: number, wheelDelta: number, width = 120, height = 44) => ({
	type: "wheel",
	button: "none",
	x,
	y,
	screenX: x,
	screenY: y,
	width,
	height,
	wheelDelta,
	shift: false,
	alt: false,
	ctrl: false,
}) as unknown as TuiMouseEvent;

// ─── Rendering and live states ──────────────────────────────────────────────

test("Harnesses page renders live cards, opens details, and keeps job/ACP evidence", () => {
	const fixture = pageHarness(fixtureSnapshot());
	const lines = fixture.plain();
	assert.equal(lines.length, 44);
	assert.ok(lines.every((line) => visibleWidth(line) <= 120));
	const text = fixture.text();

	// Fleet is a calm two-column card grid: name, doing, perms, steer, enter.
	assert.match(text, /● 4 harnesses · 2 connected · 1 job running · 1 ACP turn · 1 approval/);
	assert.match(text, /╭─+╮/);
	const claudeRow = lines.findIndex((line) => /❯.*Claude Code/.test(line));
	const codexRow = lines.findIndex((line) => /● Codex\s+.*job running/.test(line));
	const opencodeRow = lines.findIndex((line) => /OpenCode\s+.*registered/.test(line));
	const fixtureRow = lines.findIndex((line) => /fixture\s+.*connected/.test(line));
	assert.ok(claudeRow >= 0 && codexRow === claudeRow && opencodeRow > claudeRow && fixtureRow === opencodeRow);
	assert.match(text, /❯.*Claude Code\s+.*approval 1/);
	assert.match(text, /Doing {2}ACP Claude turn/);
	assert.match(text, /Perms {2}Needs approval \(1\) · acp\.external\.request/);
	assert.match(text, /Steer {2}p steer \(queued after turn\) · o open chat/);
	assert.match(text, /Doing {2}Job job-code · Fix the parser/);
	assert.match(text, /running tests/);
	for (const hint of ["Doing", "Perms", "Steer", "Enter open"]) assert.ok(text.includes(hint), `missing card field ${hint}`);

	// Enter opens the selected card's full details and actions.
	assert.equal(fixture.page.handleInput("\r"), true);
	const detail = fixture.text();
	assert.match(detail, /Actions: g Re-register/);
	for (const hint of ["u Unregister", "n Run task", "p Steer ACP", "t Cancel ACP", "a Approve", "d Deny", "o Open session"]) {
		assert.ok(detail.includes(hint), `missing action hint ${hint}`);
	}
	assert.match(detail, /x Disconnect\s+ACP/);
	assert.match(detail, /Interop: installed \(1\.0\.5\) · CLI process idle · registered \(global\) · run/);
	assert.match(detail, /supported — claude -p <prompt>/);
	assert.match(detail, /ACP agent claude-code: found at \/bin\/claude-code-acp · not configured/);
	assert.match(detail, /vendor anthropic/);
	assert.match(detail, /State file: \/tmp\/interop-state\.json/);
	assert.match(detail, /Activity · live/);
	assert.match(detail, /ACP sessions \(1\)/);
	assert.match(detail, /• ACP Claude · acp_01234567 · ready · turn running/);
	assert.match(detail, /Prompt: running/);
	assert.match(detail, /Answer stream: working on the parser/);
	assert.match(detail, /Pending approvals: 1/);
	assert.match(detail, /Exact action: acp\.external\.request · pytest -q/);
	assert.match(detail, /Operation: acp\.external\.request · Target: pytest -q · CWD: \/tmp\/repo ·/);
	assert.match(detail, /Argv:/);
	assert.match(detail, /\["pytest","-q"\]/);
	assert.match(detail, /sha256:exact-digest/);
	assert.match(detail, /One-shot decision bound to the exact reviewed action; never/);
	assert.match(detail, /auto-approved\./);
	assert.match(detail, /Streamed updates \(external · untrusted\) · showing last 6 of 10:/);
	assert.match(detail, /update line 10/);
	assert.doesNotMatch(detail, /update line 1\b/, "collapsed history shows only recent updates");
	assert.match(detail, /Space expands the bounded history preview/);
	assert.match(detail, /↑↓ Select\s+Enter Back\s+Space More\s+r Refresh\s+Esc Chat\s+\? Keys/);

	// Enter again returns to cards; preferHarness selects Codex for its detail.
	fixture.page.handleInput("\r");
	fixture.page.preferHarness("codex");
	const codexCard = fixture.text();
	assert.match(codexCard, /❯.*Codex/);
	assert.match(codexCard, /Doing {2}Job job-code · Fix the parser/);
	assert.match(codexCard, /running tests/);
	fixture.page.handleInput("\r");
	const codexText = fixture.text();
	assert.match(codexText, /Jobs · 1 running/);
	assert.match(codexText, /• Job job-codex1 · running/);
	assert.match(codexText, /Task: Fix the parser/);
	assert.match(codexText, /Progress \(live\):/);
	assert.match(codexText, /reading src\/parser\.py/);
	assert.match(codexText, /running tests/);
	for (const hint of ["Actions: g Register", "u Unregister", "n Run task", "c Connect ACP", "s Stop job", "o", "Open session"]) {
		assert.ok(codexText.includes(hint), `missing codex action hint ${hint}`);
	}
});

test("Harnesses page shows live updates in place and keeps the selected harness key", () => {
	const fixture = pageHarness(fixtureSnapshot());
	fixture.page.preferHarness("codex");
	assert.match(fixture.text(), /running tests/);
	assert.match(fixture.text(), /job running/);

	// Poll refresh: job progress advances on the card, then finishes with final output in detail.
	const next = fixtureSnapshot();
	next.jobs = [job({ progress: ["reading src/parser.py", "running tests", "editing parser"] })];
	fixture.set(next);
	const advanced = fixture.text();
	assert.match(advanced, /❯.*Codex/, "selection survives a refresh");
	assert.match(advanced, /editing parser/);

	const finished = fixtureSnapshot();
	finished.updatedAt = "12:00:08";
	finished.jobs = [job({
		status: "complete",
		progress: ["reading src/parser.py", "running tests", "editing parser"],
		stdout: "applied fix\nall tests pass",
		command: ["codex", "exec"],
		exit_code: 0,
		started_at: "2026-12-20T12:00:00Z",
		ended_at: "2026-12-20T12:00:07Z",
	})];
	fixture.set(finished);
	const doneCard = fixture.text();
	assert.match(doneCard, /❯.*Codex/);
	assert.doesNotMatch(doneCard, /job running/);
	assert.match(doneCard, /Doing {2}Last job complete · exit 0/);
	fixture.page.handleInput("\r");
	const done = fixture.text();
	assert.match(done, /Recent jobs/);
	assert.match(done, /• Job job-codex1 · complete · 7s · exit 0/);
	assert.match(done, /Output:/);
	assert.match(done, /all tests pass/);
	assert.match(done, /Command: codex exec/);
	fixture.page.handleInput("\r");

	// ACP streamed update arrives: card preview updates; detail shows bounded history.
	fixture.page.preferHarness("claude");
	const streaming = fixtureSnapshot();
	const session = streaming.fleet!.acpSessions[0]!;
	session.historyTail = [
		...session.historyTail,
		{ type: "tool_call", title: "pytest", kind: "execute" },
		{ type: "text", content: "update line 12" },
	];
	session.preview = "update line 12";
	session.promptState.text = "working on the parser — nearly done";
	fixture.set(streaming);
	const liveCard = fixture.text();
	assert.match(liveCard, /❯.*Claude Code/);
	assert.match(liveCard, /working on the parser — nearly done/);
	fixture.page.handleInput("\r");
	const detail = fixture.text();
	assert.match(detail, /update line 12/);
	assert.match(detail, /tool · pytest \(execute\)/);
	assert.doesNotMatch(detail, /update line 5\b/, "the window slides with the newest updates");
	assert.match(detail, /Answer stream: working on the parser — nearly done/);
	fixture.page.handleInput("\r");

	// Selection falls back when its row disappears and re-selects on preference.
	const withoutCodex = fixtureSnapshot();
	withoutCodex.interop!.harnesses = withoutCodex.interop!.harnesses.filter((row) => row.key !== "codex");
	withoutCodex.fleet!.agents = withoutCodex.fleet!.agents.filter((agent) => agent.name !== "codex");
	withoutCodex.jobs = [];
	fixture.page.preferHarness("claude");
	fixture.set(withoutCodex);
	assert.match(fixture.text(), /❯.*Claude Code/);

	// Preference requested before data arrives is applied once rows load.
	const loading: HarnessSnapshot = { loading: true, stale: false, jobs: [] };
	const early = pageHarness(loading);
	early.page.preferHarness("codex");
	assert.match(early.text(), /Loading fleet status…/);
	early.set(fixtureSnapshot());
	const loaded = early.text();
	assert.match(loaded, /❯.*Codex/);
});

test("Harnesses page handles cached, loading, empty, stale, offline and narrow states width-safely", () => {
	// Loading (no snapshot yet).
	const loading = pageHarness({ loading: true, stale: false, jobs: [] });
	const loadingLines = loading.plain(120, 20);
	assert.equal(loadingLines.length, 20);
	assert.match(loading.text(120, 20), /Loading fleet status…/);
	assert.match(loading.text(120, 20), /r Refresh\s+Esc Chat\s+\? Keys/);

	// Empty but loaded interop list.
	const empty = pageHarness({
		loading: false,
		stale: false,
		updatedAt: "12:00:05",
		interop: interopList({ harnesses: [] }),
		fleet: overview({ agents: [], acpSessions: [] }),
		jobs: [],
	});
	assert.match(empty.text(), /No harnesses or fleet work yet\. Press r to refresh\./);

	// Offline (no data + error).
	const offline = pageHarness({ loading: false, stale: true, error: "gateway offline", jobs: [] });
	const offlineText = offline.text();
	assert.match(offlineText, /Fleet offline: gateway offline/);
	assert.match(offlineText, /Fleet is offline; check the gateway connection and press r to retry\./);

	// Stale snapshot with retained data keeps rows and names the failing source.
	const stale = fixtureSnapshot();
	stale.stale = true;
	stale.error = "fleet.overview: timeout";
	const stalePage = pageHarness(stale);
	assert.match(stalePage.text(), /Fleet stale: fleet\.overview: timeout/);
	assert.match(stalePage.text(), /❯.*Claude Code/);
	assert.doesNotMatch(stalePage.text(), /Showing the last fleet snapshot \(stale\)/);
	stale.error = undefined;
	stalePage.set({ ...stale });
	assert.match(stalePage.text(), /Showing the last fleet snapshot \(stale\)/);

	// Quiet stale flag without error.
	const quiet = pageHarness({ ...fixtureSnapshot(), stale: true });
	assert.match(quiet.text(), /Showing the last fleet snapshot \(stale\)/);

	// Cached interop snapshot + background refresh.
	const cachedSnapshot = fixtureSnapshot();
	cachedSnapshot.updatedAt = "12:00:05";
	cachedSnapshot.interop = interopList({ cached: true, refreshing: true });
	const cached = pageHarness(cachedSnapshot);
	const cachedText = cached.text();
	assert.match(cachedText, /Cached harness snapshot · live probes refreshing · checked 2026-12-20T11:59:00Z/);
	cached.page.handleInput("\r");
	assert.match(cached.text(), /Detection: cached snapshot · last complete check 2026-12-20T11:59:00Z/);
	assert.match(cached.text(), /live probes refreshing/);

	// Narrow layout keeps every row inside the width; cards stack to one column.
	const narrow = pageHarness(fixtureSnapshot());
	for (const [width, rows] of [[56, 20], [40, 10], [24, 10], [80, 8]] as const) {
		const lines = narrow.plain(width, rows);
		assert.equal(lines.length, rows);
		for (const line of lines) {
			assert.ok(visibleWidth(line) <= width, `${width}x${rows} overflow: ${JSON.stringify(line)}`);
		}
	}
	assert.match(narrow.text(56, 20), /4 harnesses/);
	assert.match(narrow.text(40, 10), /4 harnesses/);

	// Deterministic replay and hostile text sanitization (no wall-clock elapsed).
	const source = fixtureSnapshot();
	source.fleet!.acpSessions[0]!.promptState.startedAt = null;
	source.jobs[0]!.task = "Fix \x1b[2Jowned\nnext line";
	source.fleet!.acpSessions[0]!.historyTail[9] = { type: "text", content: "\x1b]0;title\x07update line 10\x00tail" };
	const hostile = pageHarness(source);
	const first = hostile.plain();
	assert.deepEqual(hostile.plain(), first, "replay renders the same frame");
	for (const line of first) {
		// eslint-disable-next-line no-control-regex -- leaked control bytes are what this asserts.
		assert.doesNotMatch(stripTerminalSequences(line), /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/);
	}
	hostile.page.handleInput("\r");
	assert.match(hostile.text(), /update line 10tail/);
});

// ─── Selection, scrolling, mouse and WHEEL ──────────────────────────────────

test("Harnesses page keyboard, mouse and wheel navigate without losing live selection", () => {
	const fixture = pageHarness(fixtureSnapshot());
	fixture.render(120, 44);
	const selected = () => fixture.text(120, 44).split("\n").find((line) => line.includes("❯")) ?? "";
	assert.match(selected(), /❯.*Claude Code/);

	// Two-column grid: up/down move between rows, left/right between columns.
	assert.equal(fixture.page.handleInput("j"), true);
	assert.match(selected(), /❯.*OpenCode/, "j/down moves to the card below");
	assert.equal(fixture.page.handleInput("k"), true);
	assert.match(selected(), /❯.*Claude Code/, "k/up moves back to the card above");
	fixture.page.handleInput("\x1b[C");
	assert.match(selected(), /❯.*Codex/, "right moves to the next column");
	fixture.page.handleInput("\x1b[D");
	assert.match(selected(), /❯.*Claude Code/, "left moves to the previous column");
	fixture.page.handleInput("\x1b[B");
	assert.match(selected(), /❯.*OpenCode/, "down keeps the column and moves one row");
	fixture.page.handleInput("\x1b[A");
	assert.match(selected(), /❯.*Claude Code/, "up keeps the column and moves one row");
	fixture.page.handleInput("\x1b[F");
	assert.match(selected(), /❯.*fixture/);
	fixture.page.handleInput("\x1b[H");
	assert.match(selected(), /❯.*Claude Code/);

	// Refresh key requests a live cycle and reports feedback.
	fixture.calls.length = 0;
	assert.equal(fixture.page.handleInput("r"), true);
	assert.deepEqual(fixture.calls, ["refresh"]);
	assert.match(fixture.text(), /Refreshing fleet…/);

	// Enter opens detail; Space expands live-stream history and background output.
	fixture.page.handleInput("\r");
	const collapsed = fixture.text();
	assert.match(collapsed, /Space More/);
	assert.doesNotMatch(collapsed, /update line 1\b/);
	fixture.page.handleInput(" ");
	const expanded = fixture.text();
	assert.match(expanded, /Space Less/);
	assert.match(expanded, /update line 1\b/);
	assert.match(expanded, /update line 5\b/);
	fixture.page.handleInput(" ");
	assert.doesNotMatch(fixture.text(), /update line 1\b/);

	// PgDn/PgUp page long detail content and show a bounded pager line.
	const short = pageHarness(fixtureSnapshot());
	short.render(120, 18);
	short.page.handleInput("\r");
	const before = short.text(120, 18);
	assert.match(before, /Lines 1–\d+ of \d+ · PgUp\/PgDn/);
	short.page.handleInput("\x1b[6~");
	const after = short.text(120, 18);
	assert.notEqual(after, before);
	assert.doesNotMatch(after, /Lines 1–/);
	assert.match(after, /PgUp\/PgDn/);
	short.page.handleInput("\x1b[5~");

	// Mouse click selects a list row without firing an action.
	const fresh = pageHarness(fixtureSnapshot());
	const lines = fresh.plain(120, 44);
	const codexY = lines.findIndex((line) => /Codex\s+/.test(line) && line.includes("job running"));
	assert.ok(codexY > 0);
	const click = fresh.page.handleMouse(clickEvent(65, codexY));
	assert.equal(click?.handled, true);
	assert.match(fresh.text(), /❯.*Codex/);
	assert.deepEqual(fresh.calls, []);

	// Wheel over the list moves selection; wheel over detail scrolls it.
	const wheel = fresh.page.handleMouse(wheelEvent(65, codexY, 1));
	assert.equal(wheel?.handled, true);
	assert.match(fresh.text(), /❯.*(?:OpenCode|fixture)/);
	fresh.page.handleInput("\r");
	const detailWheel = fresh.page.handleMouse(wheelEvent(100, 12, 3));
	assert.equal(detailWheel?.handled, true);
});

// ─── Actions ────────────────────────────────────────────────────────────────

test("Harnesses page register/unregister/run actions require explicit confirmation and inputs", async () => {
	const h = pageHarness(fixtureSnapshot());
	h.page.preferHarness("codex");
	h.render();

	// Register: confirm n/Esc cancel, y confirms.
	h.page.handleInput("g");
	assert.match(h.text(), /Confirm: Register Machina's MCP server with Codex\?/);
	assert.match(h.text(), /This writes Codex config outside this repository\./);
	h.page.handleInput("n");
	assert.deepEqual(h.calls, []);
	assert.match(h.text(), /Cancelled; nothing was changed/);
	h.overrides.register = async () => ({ ok: false, message: "config write refused; verify manually" });
	h.page.handleInput("g");
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["register:codex"]);
	assert.match(h.text(), /config write refused; verify manually/);

	// Rejected action surfaces an error instead of hanging.
	h.overrides.register = async () => { throw new Error("gateway offline"); };
	h.page.handleInput("g");
	h.page.handleInput("y");
	await tick();
	assert.match(h.text(), /Register failed: gateway offline/);
	delete h.overrides.register;

	// Unregister confirm/cancel and success.
	h.page.handleInput("u");
	assert.match(h.text(), /Confirm: Remove Machina's MCP server registration from Codex\?/);
	h.page.handleInput("n");
	assert.deepEqual(h.calls, ["register:codex", "register:codex"]);
	h.page.handleInput("u");
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["register:codex", "register:codex", "unregister:codex"]);
	assert.match(h.text(), /unregistered/);

	// Unsupported run is an honest no-op (no prompt).
	h.page.preferHarness("opencode");
	h.render();
	h.page.handleInput("n");
	assert.match(h.text(), /OpenCode: running a task is not supported/);
	assert.deepEqual(h.calls, ["register:codex", "register:codex", "unregister:codex"]);

	// Missing deadline refuses before asking for a prompt.
	h.page.preferHarness("codex");
	const noDeadline = fixtureSnapshot();
	noDeadline.interop!.runTimeoutSeconds = undefined as unknown as number;
	h.set(noDeadline);
	h.render();
	h.page.handleInput("n");
	assert.match(h.text(), /does not report its harness run deadline; refusing to start a task the UI could not wait for/);
	assert.deepEqual(h.calls, ["register:codex", "register:codex", "unregister:codex"]);

	// Run flow: input -> empty submit refused -> arrows ignored -> confirm -> execute.
	h.set(fixtureSnapshot());
	h.render();
	h.page.handleInput("n");
	assert.match(h.text(), /Input: Run a task in Codex/);
	assert.match(h.text(), /codex exec <prompt> The harness runs with access to this host\./);
	h.page.handleInput("\r");
	assert.match(h.text(), /Enter prompt text before sending \(Esc cancels\)\./);
	h.page.handleInput("\x1b[B");
	h.page.handleInput("fix tests");
	h.page.handleInput("\x7f");
	h.page.handleInput("s");
	assert.match(h.text(), /Prompt: fix tests/);
	h.page.handleInput("\r");
	assert.match(h.text(), /Confirm: Run this prompt inside Codex\?/);
	assert.match(h.text(), /It executes in the external harness with host access/);
	assert.match(h.text(), /\(files, network,/);
	assert.match(h.text(), /tools\)\./);
	h.page.handleInput("n");
	assert.deepEqual(h.calls, ["register:codex", "register:codex", "unregister:codex"], "cancel sends no run");
	h.page.handleInput("n");
	h.page.handleInput("fix tests");
	h.page.handleInput("\r");
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["register:codex", "register:codex", "unregister:codex", "runTask:codex:fix tests"]);
	assert.match(h.text(), /started in background/);

	// Input Esc cancels without sending.
	h.page.handleInput("n");
	h.page.handleInput("do not send");
	h.page.handleInput("\x1b");
	assert.match(h.text(), /Cancelled; nothing was sent/);
	assert.equal(h.calls.at(-1), "runTask:codex:fix tests");
});

test("Harnesses page ACP and job actions target the live session/job and stay confirmed", async () => {
	const h = pageHarness(fixtureSnapshot());
	h.page.preferHarness("claude");
	h.render();

	// Connect: not-installed refusal and already-connected refusal.
	const unavailable = fixtureSnapshot();
	const codexAgent = unavailable.fleet!.agents.find((agent) => agent.name === "codex")!;
	codexAgent.found = false;
	codexAgent.installedPath = null;
	h.set(unavailable);
	h.page.preferHarness("codex");
	h.render();
	h.page.handleInput("c");
	assert.deepEqual(h.calls, []);
	assert.match(h.text(), /codex is not installed or on PATH; install its ACP adapter first/);

	h.set(fixtureSnapshot());
	h.render();
	h.page.preferHarness("codex");
	h.render();
	h.page.handleInput("c");
	assert.match(h.text(), /Confirm: Connect codex over ACP\?/);
	assert.match(h.text(), /scrubbed environment/);
	h.page.handleInput("n");
	assert.deepEqual(h.calls, []);
	h.page.handleInput("c");
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["connectAgent:codex"]);

	h.page.preferHarness("claude");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("c");
	assert.match(h.text(), /Claude Code already has a live ACP session/);
	assert.deepEqual(h.calls, []);

	// Prompt/steer input: empty refused, Esc cancels, Enter sends the exact text.
	h.page.handleInput("p");
	assert.match(h.text(), /Input: Steer claude-code \(queued after current turn\)/);
	h.page.handleInput("\r");
	assert.match(h.text(), /Enter prompt text before sending/);
	h.page.handleInput("run tests");
	assert.match(h.text(), /Prompt: run tests/);
	h.page.handleInput("\r");
	await tick();
	assert.deepEqual(h.calls, ["promptAcp:acp_0123456789abcdef:run tests"]);
	assert.match(h.text(), /prompt started/);

	// Stop job targets the running job with a confirmation.
	h.page.preferHarness("codex");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("s");
	assert.match(h.text(), /Confirm: Stop Codex job job-codex1\?/);
	assert.match(h.text(), /Stops the background task: Fix the parser/);
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["stopJob:owner-1:job-codex1"]);
	h.page.preferHarness("claude");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("s");
	assert.match(h.text(), /No running background job for Claude Code\./);

	// Cancel ACP turn targets the running session; idle/no turn is honest.
	h.page.handleInput("t");
	assert.match(h.text(), /Confirm: Cancel claude-code turn\?/);
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["cancelAcp:acp_0123456789abcdef"]);
	h.page.preferHarness("fixture");
	h.render();
	h.page.handleInput("t");
	assert.match(h.text(), /No live ACP turn to cancel for fixture\./);

	// Approvals: exact action evidence + one-shot confirm; missing/unbound refusals.
	h.page.preferHarness("claude");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("a");
	assert.match(h.text(), /Confirm: Approve exact external action\?/);
	assert.match(h.text(), /Operation: acp\.external\.request/);
	assert.match(h.text(), /Target: pytest -q/);
	assert.match(h.text(), /CWD: \/tmp\/repo/);
	assert.match(h.text(), /Argv:/);
	assert.match(h.text(), /\["pytest","-q"\]/);
	assert.match(h.text(), /sha256:exact-digest/);
	assert.match(h.text(), /never auto-approved/);
	h.page.handleInput("n");
	assert.deepEqual(h.calls, []);
	h.page.handleInput("a");
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["resolveApproval:chat-claude:req-12345678:approved"]);
	h.page.handleInput("d");
	assert.match(h.text(), /Confirm: Deny exact external action\?/);
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, [
		"resolveApproval:chat-claude:req-12345678:approved",
		"resolveApproval:chat-claude:req-12345678:denied",
	]);

	const unbound = fixtureSnapshot();
	unbound.fleet!.acpSessions[0]!.machinaSessionId = null;
	unbound.fleet!.acpSessions[0]!.pendingApprovals[0]!.sessionId = "";
	h.set(unbound);
	h.page.preferHarness("claude");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("a");
	assert.deepEqual(h.calls, []);
	assert.match(h.text(), /Approval has no bound Machina session; refusing to send a decision/);

	const quiet = fixtureSnapshot();
	quiet.fleet!.acpSessions[0]!.pendingApprovals = [];
	quiet.fleet!.acpSessions[0]!.pendingApprovalCount = 0;
	h.set(quiet);
	h.render();
	h.page.handleInput("a");
	assert.match(h.text(), /No pending permission request for Claude Code/);

	// Disconnect ACP asks for confirmation.
	h.set(fixtureSnapshot());
	h.render();
	h.page.preferHarness("claude");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("x");
	assert.match(h.text(), /Confirm: Disconnect claude-code\?/);
	h.page.handleInput("y");
	await tick();
	assert.deepEqual(h.calls, ["closeAcp:acp_0123456789abcdef"]);

	// Open conversation targets the selected harness's job/ACP chat.
	h.page.preferHarness("codex");
	h.render();
	h.calls.length = 0;
	h.page.handleInput("o");
	await tick();
	assert.deepEqual(h.calls, ["openSession:child-codex"]);
	h.overrides.openSession = async () => { throw new Error("chat unavailable"); };
	h.page.handleInput("o");
	await tick();
	assert.match(h.text(), /Could not open conversation: chat unavailable/);

	// Prompt input ignores escape sequences so arrows cannot corrupt the value.
	delete h.overrides.openSession;
	const promptPage = pageHarness(fixtureSnapshot());
	promptPage.page.preferHarness("claude");
	promptPage.render();
	promptPage.page.handleInput("p");
	promptPage.page.handleInput("\x1b[B");
	promptPage.page.handleInput("hello");
	assert.match(promptPage.text(), /Prompt: hello/);
	assert.doesNotMatch(promptPage.text(), /\[Bhello/);
	promptPage.page.handleInput("\x1b");
	assert.match(promptPage.text(), /Cancelled; nothing was sent/);
});

// ─── Activity › Fleet tab ───────────────────────────────────────────────────

test("Activity Fleet tab embeds the live panel, keeps filter shortcuts, and delegates keys/mouse", () => {
	let live = fixtureSnapshot();
	const actions = makeActions();
	let refreshCount = 0;
	const statusSnapshot: StatusSnapshot = {
		agents: [],
		sessions: [],
		shells: [],
		tools: [],
		mcp: [],
		harnesses: [],
		queued: 0,
		approvals: 0,
		updatedAt: "12:00:05",
	};
	const wrapped: HarnessActionHandlers = {
		...actions.actions,
		refresh: () => {
			refreshCount += 1;
			actions.actions.refresh();
		},
	};
	const tui = {
		terminal: { columns: 120, rows: 44 },
		requestRender: () => {},
	} as unknown as TUI;
	const page = new StatusPage(
		tui,
		() => statusSnapshot,
		undefined,
		undefined,
		() => live,
		wrapped,
	);
	page.setViewportRows(44);
	const render = (width = 120, rows = 44): string[] => {
		page.setViewportRows(rows);
		return page.render(width).map((line) => stripTerminalSequences(line));
	};
	const text = (width = 120, rows = 44): string => render(width, rows).join("\n");

	// Pressing 0 selects Activity's combined Fleet tab and starts the live refresh.
	assert.equal(page.handleInput("0"), true);
	assert.equal(page.filterId(), "fleet");
	assert.equal(refreshCount, 1);
	const lines = render();
	assert.equal(lines.length, 44);
	assert.ok(lines.every((line) => visibleWidth(line) <= 120));
	const screen = text();
	assert.match(screen, /Recent work/);
	assert.match(screen, /\[0 Fleet 4\]/, "the tab count comes from the unified live rows");
	assert.match(screen, /● 4 harnesses · 2 connected · 1 job running · 1 ACP turn · 1 approval/);
	assert.match(screen, /❯.*Claude Code/);
	assert.match(screen, /Codex\s+.*job running/);
	assert.doesNotMatch(screen, /Harnesses\s+·\s+live external agents/, "the embedded panel does not duplicate Activity's header");
	assert.match(screen, /←→↑↓ Move\s+Enter Open\s+n Run\s+p Steer\s+a Approve\s+r Refresh\s+Esc Chat/);

	// Content keys are delegated to the panel; filter shortcuts still work.
	assert.equal(page.handleInput("j"), true);
	assert.match(text(), /❯.*OpenCode/, "down walks the embedded card grid rows");
	assert.equal(page.handleInput("k"), true);
	assert.match(text(), /❯.*Claude Code/);
	assert.equal(page.handleInput("\r"), true);
	assert.equal(page.handleInput(" "), true);
	assert.match(text(), /update line 1\b/);
	assert.equal(page.handleInput("\r"), true);
	assert.equal(page.handleInput("r"), true);
	assert.equal(refreshCount, 2);
	assert.equal(page.handleInput("3"), true);
	assert.equal(page.filterId(), "agents");
	assert.doesNotMatch(text(), /● 4 harnesses/);
	assert.equal(page.handleInput("0"), true);
	assert.equal(page.filterId(), "fleet");
	assert.match(text(), /❯.*Claude Code/, "panel selection survives switching Activity tabs");

	// A prompt active in the panel owns digits instead of switching filters.
	assert.equal(page.handleInput("n"), true);
	assert.match(text(), /Input: Run a task in Claude Code/);
	assert.equal(page.handleInput("3"), true);
	assert.equal(page.filterId(), "fleet", "typing 3 inside a prompt must not jump to Agents");
	assert.match(text(), /Prompt: 3/);
	assert.equal(page.handleInput("\x1b"), true);
	assert.match(text(), /Cancelled; nothing was sent/);
	assert.equal(page.handleInput("0"), true);
	assert.equal(page.filterId(), "fleet");

	// Mouse clicks on panel rows are offset into the embedded panel; filtering still works.
	const before = render();
	const codexY = before.findIndex((line) => /Codex\s+.*job running/.test(line));
	assert.ok(codexY > 2);
	assert.equal(page.handleMouse(clickEvent(65, codexY))?.handled, true);
	assert.match(text(), /❯.*Codex/);
	const pageWithFilters = render();
	const filterY = pageWithFilters.findIndex((line) => line.includes("3 Agents"));
	const clickX = pageWithFilters[filterY]!.indexOf("3 Agents") + 2;
	assert.equal(page.handleMouse(clickEvent(clickX, filterY))?.handled, true);
	assert.equal(page.filterId(), "agents");

	// Live snapshot refreshes flow into both the tab count and the embedded panel.
	live = fixtureSnapshot();
	live.fleet!.acpSessions[0]!.pendingApprovals = [];
	live.fleet!.acpSessions[0]!.pendingApprovalCount = 0;
	live.fleet!.acpSessions[0]!.promptState = { ...live.fleet!.acpSessions[0]!.promptState, running: false, stopReason: "end_turn" };
	page.setFilter("fleet");
	assert.match(text(), /● 4 harnesses · 2 connected · 1 job running/);
	assert.match(text(), /\[0 Fleet 4\]/);

	// Narrow widths stay inside bounds with the Activity chrome present.
	for (const [width, rows] of [[80, 20], [56, 14], [40, 10]] as const) {
		const narrow = render(width, rows);
		assert.equal(narrow.length, rows);
		for (const line of narrow) assert.ok(visibleWidth(line) <= width, `${width}x${rows}: ${JSON.stringify(line)}`);
	}
});



test("Fleet prompt and detail Esc consume one step before Activity closes", () => {
	const tui = { terminal: { columns: 120, rows: 44 }, requestRender() {} } as unknown as TUI;
	const snapshot = () => fixtureSnapshot();
	const status: StatusSnapshot = { agents: [], shells: [], tools: [], mcp: [], harnesses: [], queued: 0, approvals: 0, updatedAt: "12:00:05" };
	const page = new StatusPage(tui, () => status, undefined, undefined, snapshot, makeActions().actions);
	page.setViewportRows(44);
	page.setFilter("fleet");
	const screen = () => page.render(120).map((line) => stripTerminalSequences(line)).join("\n");
	page.render(120);
	assert.equal(page.handleInput("n"), true);
	assert.match(screen(), /Input: Run a task in Claude Code/);
	assert.equal(page.handleEscape(), true, "first Esc cancels the prompt");
	assert.doesNotMatch(screen(), /Input: Run a task in Claude Code/);
	assert.match(screen(), /● 4 harnesses/);
	assert.equal(page.handleEscape(), false, "second Esc leaves Fleet/Activity to the router");

	assert.equal(page.handleInput("\r"), true);
	assert.match(screen(), /Actions:/, "Enter opens detail");
	assert.equal(page.handleEscape(), true, "first Esc returns to cards");
	assert.doesNotMatch(screen(), /Actions:/);
	assert.equal(page.handleEscape(), false, "next Esc closes the page");
});
