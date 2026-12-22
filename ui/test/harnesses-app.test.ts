// Native App integration for `/harnesses`: it opens Activity › Fleet, the
// embedded live panel polls interop.list + fleet.overview + interop.jobs,
// applies harness.job frames immediately, focuses a requested harness, and
// returns to Chat on Esc.
import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences } from "@earendil-works/pi-tui";
import { referenceFixture } from "./support/reference.ts";

const INTEROP = {
	harnesses: [
		{
			key: "opencode",
			label: "OpenCode",
			installed: true,
			version: "opencode v2.0.26",
			running: false,
			registered: true,
			scope: "project",
			runSupported: false,
			runHint: null,
		},
		{
			key: "codex",
			label: "Codex",
			installed: true,
			version: "codex-cli 0.162.1",
			running: false,
			registered: false,
			scope: null,
			runSupported: true,
			runHint: "codex exec <prompt>",
		},
	],
	stateFile: "/tmp/interop-state.json",
	runTimeoutSeconds: 300,
	cached: false,
	checkedAt: "2026-12-20T11:59:00Z",
	refreshing: false,
};

const FLEET = {
	generatedAt: "2026-12-20T12:00:05Z",
	sources: [],
	counts: {},
	agents: [
		{
			name: "opencode",
			vendor: "opencode",
			configured: false,
			found: true,
			installedPath: "/bin/opencode",
			description: "",
			connected: false,
		},
		{
			name: "codex",
			vendor: "openai",
			configured: false,
			found: true,
			installedPath: "/bin/codex-acp",
			description: "",
			connected: false,
		},
	],
	harnesses: [],
	acpSessions: [],
	worktrees: [],
	ships: [],
	triggers: [],
	triggerDeliveries: [],
	team: { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: false },
	settings: { triggersEnabled: false, teamMode: false, worktreeIsolation: "auto", pushNotificationsEnabled: false },
};

const JOB = {
	id: "job-live123456",
	owner_session_id: "reference-session",
	session_id: "child-live",
	platform: "codex",
	task: "Summarize the parser",
	status: "running",
	needs_input: false,
	started_at: null,
	ended_at: null,
	exit_code: null,
	command: [],
	stdout: "",
	stderr: "",
	error: "",
	progress: ["reading src/parser.py"],
};

const post = (fixture: Awaited<ReturnType<typeof referenceFixture>>): string =>
	stripTerminalSequences(fixture.plain().join("\n"));

test("openHarnesses opens Activity › Fleet, streams harness.job updates, and Esc returns to Chat", async () => {
	const fixture = await referenceFixture(120, 40, {
		approval: false,
		responses: {
			"interop.list": INTEROP,
			"fleet.overview": FLEET,
			"interop.jobs": { jobs: [] },
		},
	});
	try {
		fixture.app.openHarnesses("codex");
		await fixture.settle();
		await fixture.settle();
		fixture.tui.renderNow(true);
		const view = (fixture.app as unknown as { view: string }).view;
		assert.equal(view, "status", "/harnesses opens the Activity screen");
		const lines = fixture.plain();
		assert.equal(lines.length, 40);
		const screen = post(fixture);
		assert.match(screen, /Recent work/);
		assert.match(screen, /\[0 Fleet 2\]/, "Activity's Fleet tab is active with the live row count");
		assert.match(screen, /2 harnesses/);
		assert.match(screen, /❯ Codex/);
		assert.match(screen, /OpenCode/);
		fixture.type("\r");
		fixture.tui.renderNow(true);
		assert.match(post(fixture), /Actions: g Register/);
		fixture.type("\r");
		const requests = fixture.requests.map((request) => request.method);
		assert.ok(requests.includes("interop.list"));
		assert.ok(requests.includes("fleet.overview"));
		assert.ok(requests.includes("interop.jobs"));
		const jobsRequest = fixture.requests.find(
			(request) => request.method === "interop.jobs" && Object.keys(request.params ?? {}).length === 0,
		);
		assert.ok(jobsRequest, "the live tab lists jobs across all sessions");
		assert.deepEqual(jobsRequest?.params, {});

		// A gateway harness.job frame updates the visible harness immediately.
		fixture.emit({ type: "harness.job", job: JOB });
		fixture.tui.renderNow(true);
		const updated = post(fixture);
		assert.match(updated, /❯ Codex/);
		assert.match(updated, /job running/);
		assert.match(updated, /Summarize the parser/);
		assert.match(updated, /reading src\/parser\.py/);

		// Page keys own the tab; Esc closes Activity without touching the draft.
		fixture.type("\x1b");
		await fixture.settle();
		fixture.tui.renderNow(true);
		assert.equal((fixture.app as unknown as { view: string }).view, "chat");
	} finally {
		await fixture.app.exit();
	}
});

test("openHarnesses without a key selects the most urgent harness and prefers live work in Activity", async () => {
	const liveFleet = {
		...structuredClone(FLEET),
		acpSessions: [{
			id: "acp_live123456",
			agent: "opencode",
			vendor: "opencode",
			cwd: "/tmp/repo",
			state: "ready",
			processAlive: true,
			processId: 4242,
			agentInfo: { name: "OpenCode", version: "2.0" },
			sessions: ["ext-1"],
			machinaSessionId: "reference-session",
			turnId: "acp:acp_live",
			permissionMode: "ask",
			stats: {},
			promptState: {
				running: true,
				sessionId: "ext-1",
				startedAt: Math.floor(Date.now() / 1000) - 3,
				finishedAt: null,
				stopReason: null,
				timedOut: false,
				error: "",
				backpressureDropped: 0,
				text: "working live",
				pendingSteer: false,
			},
			pendingApprovals: [],
			pendingApprovalCount: 0,
			historyTail: [{ type: "text", content: "live ACP update" }],
			preview: "live ACP update",
			branch: "main",
			externalAuthority: true,
		}],
	};
	const fixture = await referenceFixture(120, 40, {
		approval: false,
		responses: {
			"interop.list": INTEROP,
			"fleet.overview": liveFleet,
			"interop.jobs": { jobs: [] },
		},
	});
	try {
		fixture.app.openHarnesses();
		await fixture.settle();
		await fixture.settle();
		fixture.tui.renderNow(true);
		const screen = post(fixture);
		assert.match(screen, /Recent work/);
		assert.match(screen, /\[0 Fleet 2\]/);
		assert.match(screen, /❯ OpenCode/, "a working ACP harness outranks idle rows even when listed second");
		assert.match(screen, /Doing {2}ACP OpenCode turn/);
		fixture.type("\r");
		fixture.tui.renderNow(true);
		const detail = post(fixture);
		assert.match(detail, /ACP turn running/);
		assert.match(detail, /live ACP update/);
		assert.match(detail, /Answer stream: working live/);
	} finally {
		await fixture.app.exit();
	}
});
