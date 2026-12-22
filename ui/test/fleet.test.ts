import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, type TUI } from "@earendil-works/pi-tui";
import { FleetController } from "../src/app/fleet.ts";
import { StatusController } from "../src/app/status.ts";
import type { StatusHost } from "../src/app/contracts.ts";
import { StatusPage, type StatusSnapshot } from "../src/components/StatusPage.ts";
import { fleetCommand } from "../src/features/fleet.ts";
import type { FeatureHost } from "../src/features/types.ts";
import type { HarnessActionHandlers, HarnessSnapshot } from "../src/harnesses.ts";
import {
	acpUpdateLine,
	approvalSummary,
	buildFleetRows,
	fleetActionHints,
	fleetAllRows,
	fleetSourceErrors,
	fleetSummaryLines,
	formatElapsed,
	isFleetOverview,
	latestShipForWorktree,
	type FleetActionHandlers,
	type FleetOverview,
} from "../src/fleet.ts";

function overviewFixture(): FleetOverview {
	return {
		generatedAt: "2026-12-20T12:00:00Z",
		sources: [
			{ name: "agents", ok: true, error: "" },
			{ name: "acp", ok: true, error: "" },
			{ name: "worktrees", ok: true, error: "" },
			{ name: "triggers", ok: true, error: "" },
			{ name: "team", ok: true, error: "" },
		],
		counts: {
			connectedAgents: 1,
			foundAgents: 2,
			liveAcpSessions: 1,
			runningAcpPrompts: 1,
			pendingApprovals: 1,
			errorSessions: 0,
			activeWorktrees: 0,
			retainedWorktrees: 1,
			pendingTriggers: 1,
			pendingDeliveries: 1,
			activeTriggers: 1,
			teams: 1,
		},
		agents: [
			{
				name: "fixture",
				vendor: "Fixture Co",
				configured: true,
				found: true,
				installedPath: "/usr/local/bin/fixture-acp",
				description: "Fixture ACP agent",
				connected: true,
			},
			{
				name: "missing",
				vendor: "Missing Co",
				configured: true,
				found: false,
				installedPath: null,
				description: "Not installed",
				connected: false,
			},
		],
		harnesses: [
			{
				key: "opencode",
				label: "OpenCode",
				installed: true,
				version: "1.2.3",
				running: false,
				registered: true,
				scope: "global",
				runSupported: true,
				runHint: "interop.runFile",
				connected: false,
			},
			{
				key: "hermes",
				label: "Hermes",
				installed: true,
				version: "2.0.0",
				running: true,
				registered: true,
				scope: "project",
				runSupported: false,
				runHint: null,
				connected: false,
			},
		],
		acpSessions: [
			{
				id: "acp_0123456789abcdef",
				agent: "fixture",
				vendor: "Fixture Co",
				cwd: "/tmp/fleet-repo",
				state: "ready",
				processAlive: true,
				processId: 4242,
				agentInfo: { name: "Fixture", version: "1.0" },
				sessions: ["ext-session-1"],
				machinaSessionId: "sess-1",
				turnId: "acp:acp_0123456789abcdef",
				permissionMode: "ask",
				stats: { prompts: 1, permissions: 1, updatesReceived: 4, updatesDropped: 0, cancels: 0 },
				promptState: {
					running: true,
					sessionId: "sess-1",
					startedAt: null,
					finishedAt: null,
					stopReason: null,
					timedOut: false,
					error: "",
					backpressureDropped: 0,
					text: "working on the task",
					pendingSteer: false,
				},
				pendingApprovals: [
					{
						requestId: "req-12345678",
						sessionId: "sess-1",
						turnId: "acp:acp_0123456789abcdef",
						operation: "acp.external.request",
						target: "pytest -q",
						cwd: "/tmp/fleet-repo",
						argv: ["pytest", "-q"],
						digest: "sha256:exact-digest",
						status: "pending",
					},
				],
				pendingApprovalCount: 1,
				historyTail: Array.from({ length: 10 }, (_, index) => ({
					type: "text",
					content: `update line ${index + 1}`,
				})),
				preview: "working on the task",
				branch: "machina/wt/w1",
				worktreeId: "wt-1",
				worktreeBranch: "machina/wt/w1",
				externalAuthority: true,
			},
		],
		worktrees: [
			{
				id: "wt-1",
				sessionId: "worker-1",
				parentSessionId: "parent-1",
				parentTitle: "Parent chat",
				label: "worker one",
				repoRoot: "/tmp/fleet-repo",
				worktreeRoot: "/tmp/fleet-wt",
				path: "/tmp/fleet-wt/wt-1",
				branch: "machina/wt/w1",
				baseCommit: "1111111111111111",
				headCommit: "2222222222222222",
				status: "retained",
				dirty: true,
				changedFiles: ["src/a.ts", "src/b.ts"],
				aheadCommits: 1,
				behindCommits: 0,
				diffStat: "2 files changed",
				sizeBytes: 1024,
				error: "",
				submoduleCount: 0,
				live: true,
				unmerged: false,
				createdAt: "2026-12-20T11:55:00Z",
			},
		],
		ships: [
			{
				id: "ship-abcdef12",
				sessionId: "worker-1",
				worktreeId: "wt-1",
				status: "planned",
				digest: "abcdef12deadbeef00112233445566778899aabbccddeeff0011223344556677",
				branch: "machina/wt/w1",
				baseBranch: "main",
				title: "Ship worker one",
				workspaceRoot: "/tmp/fleet-wt/wt-1",
				plan: {
					baseBranch: "main",
					changedFiles: ["src/a.ts", "src/b.ts"],
					diffStat: "2 files changed",
					review: { total: 0, counts: {}, findings: [] },
					checks: [{ name: "unit", argv: ["pytest", "-q"] }],
					actions: { commit: true, push: false, pr: false, draft: true },
					title: "Ship worker one",
					body: "",
					blockers: [],
					digest: "abcdef12deadbeef00112233445566778899aabbccddeeff0011223344556677",
					commitsAhead: 0,
					dirty: true,
					unmerged: false,
				},
				result: {},
				error: "",
				createdAt: "2026-12-20T11:58:00Z",
				completedAt: null,
			},
		],
		triggers: [
			{
				id: "trigger-1",
				name: "Deploy hook",
				kind: "webhook",
				sessionId: "sess-1",
				promptTemplate: "Handle deploy {{event}}",
				secretEnv: "DEPLOY_SECRET",
				allowedEvents: ["deploy"],
				enabled: true,
				requireApproval: true,
				maxPayloadBytes: 1024,
				rateLimitPerMinute: 30,
				createdBy: "http",
				createdAt: "2026-12-20T11:00:00Z",
				updatedAt: "2026-12-20T11:00:00Z",
				pendingDeliveries: 1,
				lastDelivery: null,
			},
		],
		triggerDeliveries: [
			{
				id: "delivery-1",
				triggerId: "trigger-1",
				triggerName: "Deploy hook",
				deliveryKey: "d-1",
				eventType: "deploy",
				bodySha256: "bodyhash123",
				status: "pending_approval",
				summary: { action: "deploy" },
				turnId: "",
				approvedBy: "",
				approvedAt: null,
				decidedAt: null,
				completedAt: null,
				error: "",
				createdAt: "2026-12-20T11:59:00Z",
				updatedAt: "2026-12-20T11:59:00Z",
				history: [{ status: "received", detail: "signature verified", createdAt: "2026-12-20T11:59:00Z" }],
			},
		],
		team: {
			principal: "oidc:alice",
			method: "oidc",
			teamMode: true,
			user: { id: "u1", principal: "oidc:alice", email: "alice@example.com", displayName: "Alice", status: "active" },
			teams: [
				{
					id: "team-1",
					slug: "core-team",
					name: "Core Team",
					role: "owner",
					createdAt: "2026-12-20T10:00:00Z",
					members: [
						{
							userId: "u1",
							principal: "oidc:alice",
							email: "alice@example.com",
							displayName: "Alice",
							role: "owner",
							joinedAt: null,
						},
					],
				},
			],
			available: true,
		},
		settings: {
			triggersEnabled: true,
			teamMode: true,
			worktreeIsolation: "auto",
			pushNotificationsEnabled: true,
		},
	};
}

function makeHarnessActions() {
	const calls: string[] = [];
	const overrides: Partial<HarnessActionHandlers> = {};
	const outcome = (text: string): Promise<{ ok: boolean; message: string }> => Promise.resolve({ ok: true, message: text });
	const base: HarnessActionHandlers = {
		refresh: () => { calls.push("harnessRefresh"); },
		register: async (key) => {
			calls.push(`register:${key}`);
			return overrides.register ? overrides.register(key) : outcome("registered");
		},
		unregister: async (key) => {
			calls.push(`unregister:${key}`);
			return overrides.unregister ? overrides.unregister(key) : outcome("unregistered");
		},
		runTask: async (key, prompt) => {
			calls.push(`runTask:${key}:${prompt}`);
			return overrides.runTask ? overrides.runTask(key, prompt) : outcome("started");
		},
		stopJob: async (sessionId, jobId) => {
			calls.push(`stopJob:${sessionId}:${jobId}`);
			return overrides.stopJob ? overrides.stopJob(sessionId, jobId) : outcome("stopped");
		},
		connectAgent: async (agent) => {
			calls.push(`connectAgent:${agent}`);
			return overrides.connectAgent ? overrides.connectAgent(agent) : outcome(`connected ${agent}`);
		},
		promptAcp: async (sessionId, text) => {
			calls.push(`promptAcp:${sessionId}:${text}`);
			return overrides.promptAcp ? overrides.promptAcp(sessionId, text) : outcome("prompt started");
		},
		cancelAcp: async (sessionId) => {
			calls.push(`cancelAcp:${sessionId}`);
			return overrides.cancelAcp ? overrides.cancelAcp(sessionId) : outcome("cancel sent");
		},
		resolveApproval: async (machinaSessionId, requestId, verdict) => {
			calls.push(`resolveApproval:${machinaSessionId}:${requestId}:${verdict}`);
			return overrides.resolveApproval ? overrides.resolveApproval(machinaSessionId, requestId, verdict) : outcome("approval resolved");
		},
		closeAcp: async (sessionId) => {
			calls.push(`closeAcp:${sessionId}`);
			return overrides.closeAcp ? overrides.closeAcp(sessionId) : outcome("session closed");
		},
		openSession: async (sessionId) => {
			calls.push(`openSession:${sessionId}`);
			if (overrides.openSession) await overrides.openSession(sessionId);
		},
	};
	const wrapped = new Proxy(base, {
		get(target, property, receiver) {
			const override = overrides[property as keyof HarnessActionHandlers];
			if (override) return override;
			return Reflect.get(target, property, receiver);
		},
	});
	return { actions: wrapped, calls, overrides };
}

function panelSnapshot(fleet: FleetOverview | undefined, overrides: Partial<HarnessSnapshot> = {}): HarnessSnapshot {
	return {
		loading: false,
		stale: false,
		updatedAt: "12:00:00",
		fleet,
		jobs: [],
		...overrides,
	};
}

function combinedPage(
	width: number,
	rows: number,
	snapshot: () => HarnessSnapshot,
	actions?: FleetActionHandlers,
	harnessActions?: HarnessActionHandlers,
): StatusPage {
	const tui = {
		terminal: { columns: width, rows },
		requestRender() {},
	} as unknown as TUI;
	const status: StatusSnapshot = {
		agents: [],
		shells: [],
		tools: [],
		mcp: [],
		harnesses: [],
		queued: 0,
		approvals: 0,
		updatedAt: "12:00:05",
	};
	const page = new StatusPage(tui, () => status, undefined, actions, snapshot, harnessActions ?? makeHarnessActions().actions);
	page.setViewportRows(rows);
	return page;
}

function plain(page: StatusPage, width: number): string[] {
	return page.render(width).map(stripTerminalSequences);
}

function screenText(page: StatusPage, width: number): string {
	return plain(page, width).join("\n");
}

function detailFlat(page: StatusPage, width: number): string {
	let text = screenText(page, width);
	const promptOpen = /Input:|Confirm:/.test(text);
	if (!promptOpen && text.includes("Doing  ")) {
		page.handleInput("\r");
		text = screenText(page, width);
		page.handleInput("\r");
	}
	return text.replace(/[│]/g, " ").replace(/\s+/g, " ");
}

function listLine(lines: string[], needle: string): number {
	return lines.findIndex(line => line.includes(needle) && line.includes("│"));
}

function clickEvent(x: number, y: number, width: number, height: number): never {
	return {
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
	} as never;
}

function selectRow(page: StatusPage, needle: string, width = 120, height = 40): void {
	// Cards paginate; jump to the first entry then walk until the card is visible.
	page.handleInput("\x1b[H");
	for (let step = 0; step < 24; step++) {
		const lines = plain(page, width);
		const y = listLine(lines, needle);
		if (y > 0) {
			const line = lines[y]!;
			const at = line.indexOf(needle);
			const x = at > Math.floor(width / 2) ? Math.floor(width / 2) + 5 : 5;
			const handled = page.handleMouse(clickEvent(x, y, width, height));
			assert.equal(handled?.handled, true, `click y=${y} needle=${needle}: ${line}`);
			return;
		}
		page.handleInput("j");
	}
	assert.fail(`card containing ${needle} should be reachable`);
}

function makeActions() {
	const calls: string[] = [];
	const overrides: Partial<FleetActionHandlers> = {};
	const actions: FleetActionHandlers = {
		refresh: () => calls.push("refresh"),
		connectAgent: async (agent) => {
			calls.push(`connectAgent:${agent}`);
			return `connected ${agent}`;
		},
		prompt: async (sessionId, text) => {
			calls.push(`prompt:${sessionId}:${text}`);
			return "prompt started";
		},
		cancel: async (sessionId) => {
			calls.push(`cancel:${sessionId}`);
			return "cancel sent";
		},
		resolveApproval: async (machinaSessionId, requestId, verdict) => {
			calls.push(`resolveApproval:${machinaSessionId}:${requestId}:${verdict}`);
			return "approval resolved";
		},
		closeSession: async (sessionId) => {
			calls.push(`closeSession:${sessionId}`);
			return "session closed";
		},
		planShip: async (worktreeId, mode, branchHint) => {
			calls.push(`planShip:${worktreeId}:${mode}:${branchHint ?? ""}`);
			return "ship planned";
		},
		executeShip: async (shipId, digest) => {
			calls.push(`executeShip:${shipId}:${digest}`);
			return "ship executed";
		},
		abortShip: async (shipId) => {
			calls.push(`abortShip:${shipId}`);
			return "ship aborted";
		},
		cleanupWorktree: async (worktreeId) => {
			calls.push(`cleanupWorktree:${worktreeId}`);
			return "worktree removed";
		},
		setTrigger: async (triggerId, enabled) => {
			calls.push(`setTrigger:${triggerId}:${String(enabled)}`);
			return enabled ? "trigger resumed" : "trigger paused";
		},
		approveDelivery: async (deliveryId) => {
			calls.push(`approveDelivery:${deliveryId}`);
			return "delivery approved";
		},
		rejectDelivery: async (deliveryId) => {
			calls.push(`rejectDelivery:${deliveryId}`);
			return "delivery rejected";
		},
	};
	const wrapped = new Proxy(actions, {
		get(target, property, receiver) {
			const override = overrides[property as keyof FleetActionHandlers];
			if (override) return override;
			return Reflect.get(target, property, receiver);
		},
	});
	return { actions: wrapped, calls, overrides };
}

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

// ─── Pure view-model helpers ───────────────────────────────────────────────

test("fleet pure helpers group rows, summarize honestly, and expose context actions", () => {
	const overview = overviewFixture();
	assert.equal(isFleetOverview(overview), true);
	assert.equal(isFleetOverview(null), false);
	assert.equal(isFleetOverview({ ...overview, team: null }), false);
	assert.equal(isFleetOverview({ ...overview, triggers: "bad" }), false);
	assert.equal(isFleetOverview({ ...overview, team: { ...overview.team, teams: {} } }), false);

	const groups = buildFleetRows(overview);
	assert.deepEqual(groups.map(group => group.id), ["harnesses", "acp", "worktrees", "ships", "triggers", "deliveries", "team"]);
	assert.deepEqual(groups.map(group => group.label), [
		"External harnesses",
		"Live ACP sessions",
		"Worktree workers",
		"Ship runs",
		"Event triggers",
		"Trigger deliveries",
		"Team",
	]);
	const rows = fleetAllRows(overview);
	assert.equal(new Set(rows.map(row => row.key)).size, rows.length);
	const fixtureHarness = rows.find(row => row.key === "fleet:harness:fixture")!;
	assert.equal(fixtureHarness.state, "connected");
	const missingHarness = rows.find(row => row.key === "fleet:harness:missing")!;
	assert.equal(missingHarness.state, "auth required or not installed");
	const interopHarness = rows.find(row => row.key === "fleet:harness:hermes")!;
	assert.equal(interopHarness.state, "running");
	assert.deepEqual(fleetActionHints(missingHarness, overview), []);
	const disconnected = structuredClone(overview);
	disconnected.acpSessions = [];
	disconnected.agents[0]!.connected = false;
	const connectableRow = fleetAllRows(disconnected).find(row => row.key === "fleet:harness:fixture")!;
	assert.deepEqual(fleetActionHints(connectableRow, disconnected), ["c", "Connect ACP"]);
	assert.equal(interopHarness.harness?.scope, "project");

	const acpRow = rows.find(row => row.kind === "acp")!;
	assert.equal(acpRow.state, "running");
	assert.equal(acpRow.badge, "approval: 1");
	assert.equal(acpRow.acp?.worktreeId, "wt-1");
	assert.equal(acpRow.acp?.worktreeBranch, "machina/wt/w1");
	assert.deepEqual(fleetActionHints(acpRow, overview).slice(0, 2), ["p", "Steer prompt"]);
	assert.deepEqual(fleetActionHints(acpRow, overview), ["p", "Steer prompt", "c", "Cancel turn", "a", "Approve", "d", "Deny", "x", "Disconnect"]);

	const worktreeRow = rows.find(row => row.kind === "worktree")!;
	assert.match(worktreeRow.state, /retained · dirty · ahead 1/);
	assert.equal(latestShipForWorktree(overview, "wt-1")?.id, "ship-abcdef12");
	assert.deepEqual(fleetActionHints(worktreeRow, overview), ["x", "Execute ship (abcdef12)", "b", "Abort ship", "d", "Discard & clean"]);
	const withoutShip = structuredClone(overview);
	withoutShip.ships = [];
	const unplannedRow = buildFleetRows(withoutShip).flatMap(group => group.rows).find(row => row.kind === "worktree")!;
	assert.deepEqual(fleetActionHints(unplannedRow, withoutShip), ["s", "Plan ship", "P", "Plan PR", "d", "Discard & clean"]);
	const shipRow = rows.find(row => row.kind === "ship")!;
	assert.deepEqual(fleetActionHints(shipRow, overview), ["x", "Execute ship", "b", "Abort ship"]);
	const completedShip = structuredClone(overview);
	completedShip.ships[0]!.status = "committed";
	const completedShipRow = fleetAllRows(completedShip).find(row => row.kind === "ship")!;
	assert.deepEqual(fleetActionHints(completedShipRow, completedShip), []);

	const triggerRow = rows.find(row => row.kind === "trigger")!;
	assert.equal(triggerRow.state, "awaiting approval");
	assert.deepEqual(fleetActionHints(triggerRow, overview), ["t", "Pause trigger"]);
	const paused = structuredClone(overview);
	paused.triggers[0]!.enabled = false;
	const pausedRow = fleetAllRows(paused).find(row => row.kind === "trigger")!;
	assert.equal(pausedRow.state, "paused");
	assert.deepEqual(fleetActionHints(pausedRow, paused), ["t", "Resume trigger"]);
	const deliveryRow = rows.find(row => row.kind === "delivery")!;
	assert.deepEqual(fleetActionHints(deliveryRow, overview), ["a", "Approve delivery", "x", "Reject delivery"]);
	const delivered = structuredClone(overview);
	delivered.triggerDeliveries[0]!.status = "approved";
	assert.deepEqual(fleetActionHints(fleetAllRows(delivered).find(row => row.kind === "delivery")!, delivered), []);
	const teamRow = rows.find(row => row.kind === "team")!;
	assert.equal(teamRow.label, "Core Team");
	assert.equal(teamRow.state, "owner");
	assert.equal(fleetActionHints(teamRow, overview).length, 0);

	assert.deepEqual(fleetSummaryLines(overview), [
		"Connected 1/2 found · Running 1 · Awaiting approval 1 · Errors 0",
		"Sessions 1 · Worktrees 0 active/1 retained · Triggers 1 active/1 pending · Teams 1",
	]);
	assert.deepEqual(fleetSummaryLines(undefined), []);
	assert.deepEqual(fleetSourceErrors(overview), []);
	const degraded = structuredClone(overview);
	degraded.sources = [
		{ name: "agents", ok: true, error: "" },
		{ name: "triggers", ok: false, error: "database is not connected" },
	];
	assert.deepEqual(fleetSourceErrors(degraded), ["triggers: database is not connected"]);

	// Single-operator fallback summary row.
	const single = structuredClone(overview);
	single.team = { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: true };
	const singleRows = buildFleetRows(single);
	assert.equal(singleRows.at(-1)!.rows[0]!.kind, "team-summary");
	assert.equal(singleRows.at(-1)!.rows[0]!.state, "single-operator");
	assert.match(singleRows.at(-1)!.rows[0]!.detail, /api_key/);

	assert.equal(acpUpdateLine({ type: "text", content: "hi" }), "message · hi");
	assert.equal(acpUpdateLine({ type: "tool_call", title: "bash", kind: "execute" }), "tool start · bash (execute)");
	assert.equal(acpUpdateLine({ type: "plan", entries: [1, 2] }), "plan · 2 step(s)");
	assert.equal(acpUpdateLine({ type: "done", stopReason: "end_turn", timedOut: true, backpressureDropped: 2 }), "done · end_turn (timed out) · 2 update(s) dropped");
	assert.equal(approvalSummary(overview.acpSessions[0]!.pendingApprovals[0]!), "acp.external.request · pytest -q");
	assert.equal(formatElapsed(100, 105), "5s");
	assert.equal(formatElapsed(100, 165), "1m 5s");
	assert.equal(formatElapsed(null), "");
});

// ─── FleetController action mapping ────────────────────────────────────────

test("FleetController maps panel actions onto governed gateway RPC contracts", async () => {
	const requests: Array<{ method: string; params: Record<string, unknown> | undefined }> = [];
	let changes = 0;
	const logs: Array<string> = [];
	const controller = new FleetController({
		request: async <T>(method: string, params?: Record<string, unknown>): Promise<T> => {
			requests.push({ method, params });
			if (method === "acp.connect") {
				return { session: { id: "acp_new", agent: "fixture" }, machinaSessionId: "sess-current" } as T;
			}
			if (method === "acp.prompt.steer") {
				return { queued: Boolean(params?.text === "steer me") } as T;
			}
			if (method === "ship.plan") {
				return {
					ship: {
						id: "ship-1",
						status: "planned",
						digest: "abcdef1234567890",
						plan: { review: { total: 2 }, blockers: [] },
					},
				} as T;
			}
			if (method === "ship.execute") {
				return {
					ship: {
						status: "committed",
						result: { commit: "1234567890abcdef", prUrl: "https://example.test/pr/1" },
					},
				} as T;
			}
			if (method === "worktrees.cleanup") return { worktree: { status: "removed" } } as T;
			if (method === "triggers.approve") return { delivery: { status: "queued", turnId: "turn123456789" } } as T;
			return {} as T;
		},
		currentSessionId: () => "sess-current",
		onChanged: () => {
			changes += 1;
		},
	}, (message) => logs.push(message));

	assert.match(await controller.connectAgent("fixture"), /Connected fixture/);
	assert.deepEqual(requests.at(-1), {
		method: "acp.connect",
		params: { agent: "fixture", permissionMode: "ask", machinaSessionId: "sess-current" },
	});
	assert.match(await controller.prompt("acp_new", "hello"), /Prompt started/);
	assert.deepEqual(requests.at(-1), { method: "acp.prompt.steer", params: { sessionId: "acp_new", text: "hello" } });
	assert.equal(await controller.prompt("acp_new", "steer me"), "Steer queued for the next turn boundary.");
	assert.match(await controller.cancel("acp_new"), /Cancellation sent/);
	assert.deepEqual(requests.at(-1), { method: "acp.cancel", params: { sessionId: "acp_new" } });
	assert.match(await controller.resolveApproval("sess-current", "req-12345678", "approved"), /Approved req-1234/);
	assert.deepEqual(requests.at(-1), {
		method: "acp.resolvePermission",
		params: { machinaSessionId: "sess-current", requestId: "req-12345678", verdict: "approved", grant: "once" },
	});
	await controller.resolveApproval("sess-current", "req-12345678", "denied");
	assert.deepEqual(requests.at(-1), {
		method: "acp.resolvePermission",
		params: { machinaSessionId: "sess-current", requestId: "req-12345678", verdict: "denied", grant: "once" },
	});
	assert.match(await controller.closeSession("acp_new"), /disconnected/);
	assert.deepEqual(requests.at(-1), { method: "acp.close", params: { sessionId: "acp_new" } });

	const planned = await controller.planShip("wt-1", "commit", "machina/wt/w1");
	assert.match(planned, /digest abcdef123456/);
	assert.match(planned, /2 finding/);
	assert.deepEqual(requests.at(-1), {
		method: "ship.plan",
		params: { worktreeId: "wt-1", title: "Ship machina/wt/w1", commit: true, push: false, pr: false, draft: true },
	});
	await controller.planShip("wt-1", "pr", "machina/wt/w1");
	assert.deepEqual(requests.at(-1), {
		method: "ship.plan",
		params: {
			worktreeId: "wt-1",
			title: "Ship machina/wt/w1",
			commit: true,
			push: true,
			pr: true,
			draft: true,
			body: "Draft PR prepared from the Machina Activity fleet panel.",
		},
	});
	assert.match(await controller.executeShip("ship-1", "abcdef1234567890"), /commit 12345678/);
	assert.deepEqual(requests.at(-1), {
		method: "ship.execute",
		params: { shipId: "ship-1", digest: "abcdef1234567890", confirm: true },
	});
	assert.match(await controller.abortShip("ship-1"), /aborted/);
	assert.deepEqual(requests.at(-1), { method: "ship.abort", params: { shipId: "ship-1" } });
	assert.match(await controller.cleanupWorktree("wt-1"), /removed/);
	assert.deepEqual(requests.at(-1), {
		method: "worktrees.cleanup",
		params: { worktreeId: "wt-1", confirm: true, discard: true },
	});
	assert.match(await controller.setTrigger("trigger-1", false), /paused/);
	assert.deepEqual(requests.at(-1), { method: "triggers.update", params: { triggerId: "trigger-1", enabled: false } });
	assert.match(await controller.setTrigger("trigger-1", true), /resumed/);
	assert.match(await controller.approveDelivery("delivery-1"), /durable turn turn12345678/);
	assert.deepEqual(requests.at(-1), { method: "triggers.approve", params: { deliveryId: "delivery-1" } });
	assert.match(await controller.rejectDelivery("delivery-1"), /rejected/);
	assert.deepEqual(requests.at(-1), { method: "triggers.reject", params: { deliveryId: "delivery-1" } });
	assert.equal(changes, requests.length);
	assert.ok(logs.includes("fleet.acp.connect"));
	controller.refresh();
	assert.equal(changes, requests.length + 1);

	// Failures surface to the caller (the panel displays them as errors).
	const failing = new FleetController({
		request: async () => {
			throw new Error("gateway offline");
		},
		currentSessionId: () => undefined,
		onChanged: () => {},
	});
	await assert.rejects(() => failing.cancel("acp_x"), /gateway offline/);
});

// ─── /fleet command ─────────────────────────────────────────────────────────

test("/fleet opens the Activity Fleet panel or prints a live bounded summary", async () => {
	const printed: Array<{ text: string; kind: string | undefined }> = [];
	let opened = 0;
	const baseHost = {
		openFleet: () => {
			opened += 1;
		},
		print: (text: string, kind?: string) => printed.push({ text, kind }),
		request: async () => overviewFixture(),
	};
	await fleetCommand.run("", baseHost as unknown as FeatureHost);
	assert.equal(opened, 1);
	await fleetCommand.run("status", baseHost as unknown as FeatureHost);
	assert.equal(opened, 2);
	await fleetCommand.run("help", baseHost as unknown as FeatureHost);
	assert.equal(opened, 2);
	assert.match(printed.at(-1)!.text, /Activity › Fleet/);
	assert.match(printed.at(-1)!.text, /ACP session: p prompt\/steer/);
	await fleetCommand.run("bogus", baseHost as unknown as FeatureHost);
	assert.equal(opened, 2);
	assert.equal(printed.at(-1)!.kind, "error");
	assert.match(printed.at(-1)!.text, /Unknown \/fleet option/);

	const fallbackHost = {
		print: (text: string, kind?: string) => printed.push({ text, kind }),
		request: async () => overviewFixture(),
	};
	await fleetCommand.run("", fallbackHost as unknown as FeatureHost);
	const summary = printed.at(-1)!.text;
	assert.match(summary, /Connected 1\/2 found/);
	assert.match(summary, /fixture · acp_012345/);
	assert.match(summary, /machina\/wt\/w1/);
	assert.match(summary, /Deploy hook/);
	assert.match(summary, /Core Team/);

	const failingHost = {
		request: async () => {
			throw new Error("gateway offline");
		},
		print: (text: string, kind?: string) => printed.push({ text, kind }),
	};
	await fleetCommand.run("", failingHost as unknown as FeatureHost);
	assert.equal(printed.at(-1)!.kind, "error");
	assert.match(printed.at(-1)!.text, /Fleet unavailable: gateway offline/);

	const degraded = overviewFixture();
	degraded.sources.push({ name: "triggers", ok: false, error: "database is not connected" });
	const degradedHost = {
		request: async () => degraded,
		print: (text: string, kind?: string) => printed.push({ text, kind }),
	};
	await fleetCommand.run("", degradedHost as unknown as FeatureHost);
	assert.match(printed.at(-1)!.text, /! triggers unavailable: database is not connected/);
});

// ─── StatusController fleet refresh/stale/coalescing ───────────────────────

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (reason: unknown) => void;
	const promise = new Promise<T>((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

function controllerHarness(initialScreen: "chat" | "status" = "status") {
	let screen: "chat" | "status" | "changes" = initialScreen;
	let exiting = false;
	let renders = 0;
	const filters: string[] = [];
	const fleetRequests: Array<ReturnType<typeof deferred<unknown>>> = [];
	let fleetMode: "deferred" | "fixture" = "deferred";
	const page = {
		setFilter: (filter: string) => filters.push(filter),
		dispose: () => {},
		selectDefault: () => {},
	};
	const host = {
		tui: { requestRender: () => { renders += 1; }, setFocus: () => {} },
		log: { debug: () => {}, info: () => {} },
		footer: { cwd: "/tmp/repo", branch: "main", model: "fixture", status: "" },
		activity: {
			setJob: () => {},
			setQueue: () => {},
			allJobs: () => [],
			allTools: () => [],
			runningJobCount: () => 0,
			queuedCount: () => 0,
		},
		turnSession: {
			approvalDialogCount: () => 0,
			queuedSteering: () => [],
			inFlightSessions: () => new Set<string>(),
		},
		request: async <T>(method: string, _params?: Record<string, unknown>): Promise<T> => {
			if (method === "fleet.overview") {
				if (fleetMode === "fixture") return overviewFixture() as T;
				const pending = deferred<unknown>();
				fleetRequests.push(pending);
				return await pending.promise as T;
			}
			switch (method) {
				case "interop.status": return { platforms: [] } as T;
				case "mcp.list": return { servers: [] } as T;
				case "shell.jobs": return { jobs: [] } as T;
				case "interop.jobs": return { jobs: [] } as T;
				case "prompt.steering": return { items: [] } as T;
				case "session.list": return { sessions: [] } as T;
				case "growth.proposals": return { proposals: [], rsi: { revision: 0, history: [] } } as T;
				default: return {} as T;
			}
		},
		current: () => ({ id: "sess-1", title: "Fleet chat" }),
		familyRows: () => [],
		screen: () => screen,
		setScreen: (next: "chat" | "status" | "changes") => { screen = next; },
		setShellPage: () => {},
		statusPage: () => page,
		changesPage: () => ({ dispose: () => {} }),
		changesCount: () => 0,
		changesError: () => "",
		setChangesError: () => {},
		syncChangesSelection: () => {},
		ensureChangesDiff: () => {},
		refreshChanges: () => {},
		refreshFamily: () => {},
		showApprovalDock: () => {},
		focusChat: () => {},
		hasVisibleDialog: () => false,
		quickOpenActive: () => false,
		isExiting: () => exiting,
		print: () => {},
		pickCentered: async () => undefined,
		askText: async () => undefined,
		commandAction: async () => {},
		flushSteering: async () => {},
		openFamily: async () => {},
		openDialog: async () => undefined,
	} as unknown as StatusHost;
	return {
		host,
		controller: new StatusController(host),
		filters,
		fleetRequests,
		setFleetMode: (mode: "deferred" | "fixture") => { fleetMode = mode; },
		setExiting: (value: boolean) => { exiting = value; },
		setScreen: (value: "chat" | "status") => { screen = value; },
		renders: () => renders,
	};
}

test("StatusController keeps the last fleet snapshot marked stale on errors and coalesces post-action refreshes", async () => {
	const harness = controllerHarness("chat");
	const { controller, filters, fleetRequests } = harness;
	try {
		controller.openFleet();
		assert.equal(filters.at(-1), "fleet");
		assert.equal(harness.host.screen(), "status");
		assert.equal(fleetRequests.length, 1, "opening Fleet starts one overview refresh");
		assert.equal(controller.snapshot().fleet?.loading, true);
		fleetRequests[0]!.resolve(overviewFixture());
		await tick();
		const loaded = controller.snapshot().fleet!;
		assert.equal(loaded.loading, false);
		assert.equal(loaded.stale, false);
		assert.equal(loaded.error, "");
		assert.equal(loaded.updatedAt, "2026-12-20T12:00:00Z");
		assert.equal(loaded.data?.counts.connectedAgents, 1);

		// A rejected refresh keeps the snapshot and marks it stale with the error.
		const second = controller.refresh();
		assert.equal(fleetRequests.length, 2);
		// Multiple post-action refreshes during one in-flight request coalesce into one follow-up.
		controller.requestFleetRefresh();
		controller.requestFleetRefresh();
		fleetRequests[1]!.reject(new Error("gateway offline"));
		await second;
		const stale = controller.snapshot().fleet!;
		assert.equal(stale.loading, false);
		assert.equal(stale.stale, true);
		assert.equal(stale.error, "gateway offline");
		assert.equal(stale.data?.counts.connectedAgents, 1, "previous snapshot is retained");
		assert.equal(fleetRequests.length, 3, "exactly one follow-up refresh ran for the coalesced requests");

		// An invalid payload is refused rather than overwriting the last good snapshot.
		fleetRequests[2]!.resolve({ nope: true });
		await tick();
		const invalid = controller.snapshot().fleet!;
		assert.equal(invalid.stale, true);
		assert.equal(invalid.error, "fleet.overview returned an invalid payload");
		assert.equal(invalid.data?.counts.connectedAgents, 1);

		// A later good refresh clears stale/error.
		const fourth = controller.refresh();
		assert.equal(fleetRequests.length, 4);
		fleetRequests[3]!.resolve(overviewFixture());
		await fourth;
		const fresh = controller.snapshot().fleet!;
		assert.equal(fresh.stale, false);
		assert.equal(fresh.error, "");
		assert.equal(fresh.loading, false);

		// Post-action refreshes are ignored outside Activity or during teardown.
		harness.setScreen("chat");
		controller.requestFleetRefresh();
		assert.equal(fleetRequests.length, 4);
		harness.setScreen("status");
		harness.setExiting(true);
		controller.requestFleetRefresh();
		assert.equal(fleetRequests.length, 4);
		harness.setExiting(false);

		// Chat-sidebar refresh never requests fleet.overview.
		harness.setFleetMode("fixture");
		await controller.refreshSidebar();
		assert.equal(fleetRequests.length, 4);
	} finally {
		controller.dispose();
	}
});

// ─── Activity › Fleet panel rendering and interactions ──────────────────────

test("Activity Fleet tab unifies live harnesses with fleet work and reports states width-safely", () => {
	const overview = overviewFixture();
	let snap = panelSnapshot(overview);
	const page = combinedPage(120, 40, () => snap);
	assert.equal(page.handleInput("0"), true);
	const lines = plain(page, 120);
	assert.equal(lines.length, 40);
	assert.ok(lines.every((line) => line.length <= 120));
	const text = lines.join("\n");
	assert.match(text, /\[0 Fleet 9\]/);
	assert.match(text, /● 4 harnesses · 1 connected · 1 ACP turn · 2 approvals · 1 worktree · 1 ship · 1 trigger · 1 delivery · 1 team/);
	for (const group of ["Harnesses", "Worktrees", "Ships"]) {
		assert.ok(text.includes(group), `missing merged group ${group}`);
	}
	assert.match(text, /❯ fixture\s+approval 1 · ACP/);
	assert.match(text, /○ missing\s+not installed/);
	const detailText = detailFlat(page, 120);
	assert.match(detailText, /Actions: p Steer ACP/);
	for (const hint of ["t Cancel ACP turn", "a Approve", "d Deny", "x Disconnect ACP", "o Open session"]) {
		assert.ok(detailText.includes(hint), `missing harness action hint ${hint}`);
	}
	assert.match(detailText, /Activity · live/);
	assert.match(detailText, /ACP sessions \(1\)/);
	assert.match(detailText, /Streamed updates \(external · untrusted\) · showing last 6 of 10:/);
	assert.match(detailText, /update line 10/);
	assert.doesNotMatch(detailText, /update line 1\b/);
	assert.match(text, /←→↑↓ Move\s+Enter Open\s+n Run\s+p Steer\s+a Approve\s+r Refresh\s+Esc Chat/);

	// Control-plane rows keep their detailed evidence and action hints.
	selectRow(page, "machina/w");
	const worktreeText = detailFlat(page, 120);
	assert.match(worktreeText, /Parent session: parent-1 · Parent chat · worker worker-1/);
	assert.match(worktreeText, /Status: retained · dirty · ahead 1 · behind 0/);
	assert.match(worktreeText, /Changed files \(2\): src\/a\.ts, src\/b\.ts/);
	assert.match(worktreeText, /Latest ship ship-abc \[planned\]/);
	assert.match(worktreeText, /Planned: press x then y to execute/);
	assert.match(worktreeText, /not a filesystem sandbox/);
	assert.match(worktreeText, /Actions: x Execute ship \(abcdef12\)/);

	// Stale/error/degraded/offline/loading states keep prior rows or teach retry.
	snap = panelSnapshot(overview, { stale: true, error: "timeout" });
	assert.match(screenText(page, 120), /Fleet stale: timeout/);
	assert.match(screenText(page, 120), /❯.*machina\/wt/);
	snap = panelSnapshot(overview, { stale: true });
	assert.match(screenText(page, 120), /Showing the last fleet snapshot \(stale\)/);
	const degradedOverview = structuredClone(overview);
	degradedOverview.sources = [...degradedOverview.sources, { name: "triggers", ok: false, error: "database is not connected" }];
	snap = panelSnapshot(degradedOverview);
	assert.match(screenText(page, 120), /Sources degraded — triggers: database is not connected/);
	snap = panelSnapshot(undefined, { loading: false, stale: true, error: "gateway offline" });
	const offline = screenText(page, 120);
	assert.match(offline, /Fleet offline: gateway offline/);
	assert.match(offline, /Fleet is offline; check the gateway connection and press r to retry/);
	snap = panelSnapshot(undefined, { loading: true, stale: false });
	assert.match(screenText(page, 120), /Loading fleet status…/);

	// Narrow terminals stack cards to one column with no overflow.
	snap = panelSnapshot(overview);
	const narrow = combinedPage(56, 20, () => snap);
	narrow.setFilter("fleet");
	const narrowLines = plain(narrow, 56);
	assert.ok(narrowLines.every((line) => line.length <= 56));
	assert.match(narrowLines.join("\n"), /4 harnesses/);

	// Single-operator default is quiet: no empty Team group or summary row.
	const single = structuredClone(overview);
	single.team = { principal: "operator", method: "api_key", teamMode: false, user: null, teams: [], available: true };
	snap = panelSnapshot(single);
	const singlePage = combinedPage(120, 40, () => snap);
	singlePage.setFilter("fleet");
	assert.match(screenText(singlePage, 120), /\[0 Fleet 8\]/);
	assert.doesNotMatch(screenText(singlePage, 120), /single-operator/);

	// Deterministic replay.
	snap = panelSnapshot(overview);
	const replay = combinedPage(120, 40, () => snap);
	replay.setFilter("fleet");
	assert.deepEqual(plain(replay, 120), plain(replay, 120));
});

test("Activity Fleet keyboard, filter cycling, clicks, selection preservation and history expand", () => {
	const overview = overviewFixture();
	let snap = panelSnapshot(overview);
	const fleetSpy = makeActions();
	const harnessSpy = makeHarnessActions();
	const page = combinedPage(120, 40, () => snap, fleetSpy.actions, harnessSpy.actions);
	const selected = () => screenText(page, 120).split("\n").find((line) => line.includes("❯")) ?? "";
	assert.equal(page.filterId(), "all");
	page.render(120);
	assert.equal(page.handleInput("0"), true);
	assert.equal(page.filterId(), "fleet");
	assert.ok(fleetSpy.calls.includes("refresh"));
	assert.ok(harnessSpy.calls.includes("harnessRefresh"));
	fleetSpy.calls.length = 0;
	assert.match(selected(), /❯ fixture/);

	// j/k and arrows move selection; Home/End jump bounds.
	// Two columns: up/down move by row, left/right move by column.
	assert.equal(page.handleInput("j"), true);
	assert.match(selected(), /❯ Hermes/, "down moves to the card in the next row");
	assert.equal(page.handleInput("k"), true);
	assert.match(selected(), /❯ fixture/);
	page.handleInput("\x1b[B");
	assert.match(selected(), /❯ Hermes/);
	page.handleInput("\x1b[A");
	assert.match(selected(), /❯ fixture/);
	page.handleInput("\x1b[C");
	assert.match(selected(), /❯ OpenCode/, "right moves to the next column");
	page.handleInput("\x1b[D");
	assert.match(selected(), /❯ fixture/, "left moves back one column");
	assert.equal(page.handleInput("\x1b[F"), true);
	assert.match(selected(), /❯ Core Team/);
	assert.equal(page.handleInput("\x1b[H"), true);
	assert.match(selected(), /❯ fixture/);

	// Tab cycles filters; Shift-Tab returns to Fleet.
	assert.equal(page.handleInput("\t"), true);
	assert.equal(page.filterId(), "all");
	assert.equal(page.handleInput("\x1b[Z"), true);
	assert.equal(page.filterId(), "fleet");

	// Click the 0 Fleet chip from All.
	page.handleInput("\t");
	page.render(120);
	const tabs = plain(page, 120);
	const tabY = tabs.findIndex((line) => line.includes("0 Fleet"));
	const tabX = tabs[tabY]!.indexOf("0 Fleet") + 2;
	assert.equal(page.handleMouse(clickEvent(tabX, tabY, 120, 40))?.handled, true);
	assert.equal(page.filterId(), "fleet");
	fleetSpy.calls.length = 0;
	harnessSpy.calls.length = 0;

	// Mouse click selects a row without firing an action.
	page.render(120);
	selectRow(page, "machina/w", 120, 40);
	assert.match(selected(), /❯ machina\/wt/);
	assert.equal(fleetSpy.calls.length, 0);
	assert.equal(harnessSpy.calls.length, 0);

	// Selection survives a refresh that keeps the row and falls back when it disappears.
	fleetSpy.calls.length = 0;
	snap = panelSnapshot({ ...structuredClone(overview), generatedAt: "2026-12-20T12:05:00Z" });
	assert.equal(page.handleInput("r"), true);
	assert.ok(fleetSpy.calls.includes("refresh"));
	assert.equal(harnessSpy.calls.filter((call) => call === "harnessRefresh").length, 1);
	page.render(120);
	assert.match(selected(), /❯ machina\/wt/);
	const withoutWorktree = structuredClone(overview);
	withoutWorktree.worktrees = [];
	snap = panelSnapshot(withoutWorktree);
	page.render(120);
	assert.match(selected(), /❯ fixture/);

	// Enter opens detail; Space expands the bounded streamed history.
	snap = panelSnapshot(overview);
	page.render(120);
	page.handleInput("\r");
	assert.match(screenText(page, 120), /update line 10/);
	assert.doesNotMatch(screenText(page, 120), /update line 1\b/);
	assert.match(screenText(page, 120), /Space expands the bounded history preview/);
	page.handleInput(" ");
	assert.match(screenText(page, 120), /update line 1\b/);
	assert.match(screenText(page, 120), /Streamed updates \(external · untrusted\)/);
	assert.match(screenText(page, 120), /pending approvals: 1/i);
	page.handleInput("\r");
	assert.doesNotMatch(screenText(page, 120), /update line 1\b/);
});

test("Activity Fleet actions keep harness, ACP and control-plane mutations confirmed and explicit", async () => {
	const overview = overviewFixture();
	let snap = panelSnapshot(overview);
	const { actions, calls } = makeActions();
	const harnessSpy = makeHarnessActions();
	const page = combinedPage(120, 40, () => snap, actions, harnessSpy.actions);
	page.setFilter("fleet");
	page.render(120);

	// Harness row: ACP prompt/steer input, cancel, approve/deny, disconnect.
	harnessSpy.calls.length = 0;
	page.handleInput("p");
	assert.match(screenText(page, 120), /Input: Steer fixture \(queued after current turn\)/);
	page.handleInput("\r");
	assert.match(screenText(page, 120), /Enter prompt text before sending/);
	page.handleInput("run tests");
	page.handleInput("\r");
	await tick();
	assert.deepEqual(harnessSpy.calls, ["promptAcp:acp_0123456789abcdef:run tests"]);
	assert.match(screenText(page, 120), /prompt started/);

	harnessSpy.calls.length = 0;
	page.handleInput("t");
	assert.match(screenText(page, 120), /Confirm: Cancel fixture turn\?/);
	page.handleInput("n");
	page.handleInput("t");
	page.handleInput("y");
	await tick();
	assert.deepEqual(harnessSpy.calls, ["cancelAcp:acp_0123456789abcdef"]);

	harnessSpy.calls.length = 0;
	page.handleInput("a");
	assert.match(screenText(page, 120), /Confirm: Approve exact external action\?/);
	const approvalPrompt = detailFlat(page, 120);
	assert.match(approvalPrompt, /Operation: acp\.external\.request/);
	assert.match(approvalPrompt, /Target: pytest -q/);
	assert.match(approvalPrompt, /CWD: \/tmp\/fleet-repo/);
	assert.match(approvalPrompt, /Argv: \["pytest","-q"\]/);
	assert.match(approvalPrompt, /Digest: sha256:exact-digest/);
	assert.match(approvalPrompt, /never auto-approved/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(harnessSpy.calls, ["resolveApproval:sess-1:req-12345678:approved"]);
	page.handleInput("d");
	assert.match(screenText(page, 120), /Confirm: Deny exact external action\?/);
	page.handleInput("y");
	await tick();
	assert.match(harnessSpy.calls.at(-1)!, /denied$/);

	harnessSpy.calls.length = 0;
	page.handleInput("x");
	assert.match(screenText(page, 120), /Confirm: Disconnect fixture\?/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(harnessSpy.calls, ["closeAcp:acp_0123456789abcdef"]);

	// Missing or connected harnesses give honest connect feedback.
	selectRow(page, "missing", 120, 40);
	harnessSpy.calls.length = 0;
	page.handleInput("c");
	assert.match(screenText(page, 120), /missing is not installed or on PATH/);
	selectRow(page, "fixture", 120, 40);
	page.handleInput("c");
	assert.match(screenText(page, 120), /fixture already has a live ACP session/);

	// Connective ACP action runs through connectAgent when no session is live.
	const connectable = structuredClone(overview);
	connectable.acpSessions = [];
	connectable.agents[0]!.connected = false;
	snap = panelSnapshot(connectable);
	page.render(120);
	selectRow(page, "fixture", 120, 40);
	harnessSpy.calls.length = 0;
	page.handleInput("c");
	assert.match(screenText(page, 120), /Confirm: Connect fixture over ACP\?/);
	assert.match(screenText(page, 120), /scrubbed environment/);
	page.handleInput("n");
	assert.deepEqual(harnessSpy.calls, []);
	page.handleInput("c");
	page.handleInput("y");
	await tick();
	assert.deepEqual(harnessSpy.calls, ["connectAgent:fixture"]);
	assert.match(screenText(page, 120), /connected fixture/);

	// Control-plane worktree/ship actions stay confirmed and explicit.
	snap = panelSnapshot(overview);
	page.render(120);
	selectRow(page, "machina/w", 120, 40);
	calls.length = 0;
	page.handleInput("s");
	await tick();
	assert.deepEqual(calls, ["planShip:wt-1:commit:machina/wt/w1"]);
	calls.length = 0;
	page.handleInput("P");
	await tick();
	assert.deepEqual(calls, ["planShip:wt-1:pr:machina/wt/w1"]);

	calls.length = 0;
	page.handleInput("x");
	assert.match(screenText(page, 120), /Confirm: Execute ship ship-abc\?/);
	const executeText = detailFlat(page, 120);
	assert.match(executeText, /digest abcdef12deadbeef00112233445566778899aabbccddeeff0011223344556677/);
	assert.match(executeText, /actions commit=true push=false pr=false/);
	assert.match(executeText, /review 0 finding\(s\)/);
	assert.match(executeText, /checks: unit/);
	assert.match(executeText, /Fixed argv git\/gh run only after this explicit confirmation/);
	page.handleInput("n");
	assert.deepEqual(calls, []);
	page.handleInput("x");
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, [
		"executeShip:ship-abcdef12:abcdef12deadbeef00112233445566778899aabbccddeeff0011223344556677",
	]);

	calls.length = 0;
	page.handleInput("b");
	assert.match(screenText(page, 120), /Confirm: Abort planned ship ship-abc\?/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["abortShip:ship-abcdef12"]);
	calls.length = 0;
	page.handleInput("d");
	assert.match(screenText(page, 120), /Confirm: Discard worktree machina\/wt\/w1\?/);
	assert.match(screenText(page, 120), /Uncommitted changes are lost/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["cleanupWorktree:wt-1"]);

	// Ship row detail renders steps/PR/blockers and shares execution confirmation.
	selectRow(page, "Ship worker", 120, 40);
	assert.match(detailFlat(page, 120), /Source: ship_runs · digest/);
	assert.match(detailFlat(page, 120), /Actions: commit=true push=false pr=false draft=true/);
	assert.match(detailFlat(page, 120), /Review: 0 finding\(s\) · checks: unit \["pytest","-q"\]/);
	assert.match(detailFlat(page, 120), /Press x then y to execute/);

	// Trigger pause/resume + delivery approve/reject, all confirmed.
	selectRow(page, "awaiting approval", 120, 40);
	assert.match(detailFlat(page, 120), /Verification secret env: DEPLOY_SECRET \(name only; value never shown or stored\)/);
	assert.match(detailFlat(page, 120), /require approval: yes \(default pause\)/);
	calls.length = 0;
	page.handleInput("t");
	assert.match(screenText(page, 120), /Confirm: Pause trigger Deploy hook\?/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["setTrigger:trigger-1:false"]);

	const paused = structuredClone(overview);
	paused.triggers[0]!.enabled = false;
	snap = panelSnapshot(paused);
	page.render(120);
	selectRow(page, "Deploy hook", 120, 40);
	calls.length = 0;
	page.handleInput("t");
	assert.match(screenText(page, 120), /Confirm: Resume trigger Deploy hook\?/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["setTrigger:trigger-1:true"]);

	snap = panelSnapshot(overview);
	page.render(120);
	selectRow(page, "pending_approval", 120, 40);
	assert.match(detailFlat(page, 120), /Source: trigger_deliveries · pending_approval/);
	assert.match(detailFlat(page, 120), /Body SHA-256: bodyhash123/);
	assert.match(detailFlat(page, 120), /Pending approval: press a then y to approve/);
	calls.length = 0;
	page.handleInput("a");
	assert.match(screenText(page, 120), /Confirm: Approve trigger delivery\?/);
	page.handleInput("n");
	page.handleInput("a");
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["approveDelivery:delivery-1"]);
	calls.length = 0;
	page.handleInput("x");
	assert.match(screenText(page, 120), /Confirm: Reject trigger delivery\?/);
	page.handleInput("y");
	await tick();
	assert.deepEqual(calls, ["rejectDelivery:delivery-1"]);

	// Team row renders membership, roles, and guardrails without secrets.
	selectRow(page, "Core Team", 120, 40);
	const teamText = detailFlat(page, 120);
	assert.match(teamText, /Team: Core Team · slug core-team · your role owner/);
	assert.match(teamText, /oidc:alice · owner · Alice · alice@example\.com/);
	assert.match(teamText, /only owners assign admin\/owner; last owner cannot be removed/);
	assert.match(teamText, /principal oidc:alice \(oidc\)/);
	assert.doesNotMatch(teamText, /Bearer|mti_|DEPLOY_SECRET=/);

	// Hosts without fleet actions explain the limitation instead of throwing.
	const noActions = combinedPage(120, 40, () => snap, undefined, harnessSpy.actions);
	noActions.setFilter("fleet");
	noActions.render(120);
	selectRow(noActions, "machina/w", 120, 40);
	noActions.handleInput("s");
	assert.match(screenText(noActions, 120), /Fleet actions are unavailable in this host/);
});
