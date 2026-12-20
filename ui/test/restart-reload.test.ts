// In-terminal /reload and /restart behavior: config/skills refresh, session
// preservation across a gateway restart, transcript replay, retained queue,
// draft preservation, single-flight restart, and agent-requested restarts.
process.env.MACHINA_WORKSPACE = "0";

import assert from "node:assert/strict";
import { test } from "node:test";
import {
	TuiAltScreen,
	stripTerminalSequences,
	type Terminal,
} from "@earendil-works/pi-tui";
import { App } from "../src/app.ts";
import { parseCommand } from "../src/commands.ts";
import {
	runCommand,
	SLASH_COMMANDS,
	type FeatureHost,
} from "../src/features/index.ts";
import type { GatewayClient } from "../src/gateway.ts";
import type {
	GatewayEvent,
	HistoryEntry,
	ResumeResult,
	SessionInfo,
} from "../src/protocol.ts";

const MAIN: SessionInfo = {
	id: "11111111-1111-4111-8111-111111111111",
	title: "Main work",
	model: "m",
	provider: "openrouter",
	status: "active",
	lastActivity: null,
};

function terminal(columns = 100, rows = 40) {
	let input: (data: string) => void = () => {};
	const term: Terminal & { columns: number; rows: number } = {
		columns,
		rows,
		kittyProtocolActive: false,
		start(onInput) { input = onInput; },
		stop() {},
		async drainInput() {},
		write() {}, moveBy() {}, hideCursor() {}, showCursor() {}, clearLine() {},
		clearFromCursor() {}, clearScreen() {}, setTitle() {}, setProgress() {},
	};
	return { term, type: (data: string) => input(data) };
}

class FakeClient {
	onEvent: ((event: GatewayEvent) => void) | undefined;
	onExit: ((code: number | null, stderr: string[]) => void) | undefined;
	onUnexpectedExit: ((code: number | null, stderr: string[]) => void) | undefined;
	requests: Array<{ method: string; params: Record<string, unknown>; timeoutMs?: number }> = [];
	restartCalls = 0;
	restartFails = false;
	initVersion = "v1";
	history: HistoryEntry[] = [];
	resumeTitle = MAIN.title;
	steering: Array<{ id: string; text: string; retained?: boolean }> = [];
	reloadReport: Record<string, unknown> = {
		generation: 1,
		model: "m2",
		provider: "openrouter",
		environment: { reloaded: true },
		config: { changed: ["theme"] },
		skills: { count: 3, added: ["new-skill"], removed: [] },
		connectors: { reconnect: { demo: "connected" } },
		plugins: { loaded: ["plugin-a"], hooks: [] },
	};
	private turnSeq = 0;
	private nextTurn = "t1";

	start(): void {}
	stderr(): string[] { return []; }
	async stop(): Promise<void> {}

	async restart(): Promise<void> {
		this.restartCalls += 1;
		if (this.restartFails) throw new Error("spawn failed");
		this.initVersion = `v${this.restartCalls + 1}`;
		this.resumeTitle = "Restored chat";
		this.history = [
			{ role: "user", content: "do the work" },
			{
				role: "assistant",
				content: "[interrupted] Turn interrupted by a gateway restart before completion; partial effects above are retained. Review before continuing.",
			},
		];
	}

	async request<T>(method: string, params: Record<string, unknown> = {}, timeoutMs?: number): Promise<T> {
		this.requests.push({ method, params, timeoutMs });
		switch (method) {
			case "initialize":
				return {
					version: this.initVersion,
					model: "m",
					provider: "openrouter",
					cwd: "/tmp",
					branch: "main",
					recovery: { counts: { interrupted: 1, approvalsCancelled: 1 } },
				} as T;
			case "config.get":
				return {
					config: {
						nowplaying_enabled: false,
						theme: "codex",
						keybindings: "",
						transparent_background: false,
					},
					secrets: [],
				} as T;
			case "mode.get":
				return { mode: "ask" } as T;
			case "profile.get":
				return { profile: { userId: "tester", preferences: {}, interactionCount: 0, topTopics: [] } } as T;
			case "session.create":
				return { session: MAIN } as T;
			case "session.resume":
				return {
					session: { ...MAIN, title: this.resumeTitle },
					history: this.history,
				} satisfies ResumeResult as T;
			case "prompt.submit":
				this.nextTurn = `t${++this.turnSeq}`;
				return { turnId: this.nextTurn } as T;
			case "prompt.cancel":
			case "approvals.resolve":
				return {} as T;
			case "prompt.steering":
				return { items: this.steering } as T;
			case "runtime.reload":
				return this.reloadReport as T;
			case "runtime.restart":
				return { requestId: "rpc-1", reason: "rpc", status: "pending" } as T;
			case "interop.status":
				return { platforms: [] } as T;
			case "mcp.list":
				return { servers: [] } as T;
			case "shell.jobs":
				return { jobs: [] } as T;
			case "interop.jobs":
				return { jobs: [] } as T;
			case "session.list":
				return { sessions: [MAIN] } as T;
			case "growth.proposals":
				return { proposals: [], rsi: { revision: 0, history: [] } } as T;
			case "context.get":
				return { chunks: [], totalTokens: 0, budget: 8000, goal: null } as T;
			case "session.family":
				return { sessions: [MAIN] } as T;
			case "workspace.open":
				return { status: "unavailable" } as T;
			default:
				return {} as T;
		}
	}

	emit(sessionId: string, turnId: string, event: Record<string, unknown>): void {
		this.onEvent?.({ sessionId, turnId, ...event } as GatewayEvent);
	}
}

async function settle(times = 8): Promise<void> {
	for (let index = 0; index < times; index++) await new Promise((resolve) => setImmediate(resolve));
}

async function waitFor(check: () => boolean, timeoutMs = 1_000): Promise<void> {
	const deadline = Date.now() + timeoutMs;
	while (!check() && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 10));
	assert.equal(check(), true, "condition did not become true in time");
}

function transcriptText(app: App): string {
	const view = (app as unknown as {
		transcriptView: { children: Array<{ render(width: number): string[] }> };
	}).transcriptView;
	return view.children
		.flatMap((child) => child.render(120))
		.map(stripTerminalSequences)
		.join("\n");
}

async function boot(options: { session?: boolean } = {}) {
	const { term } = terminal();
	const tui = new TuiAltScreen(term);
	const client = new FakeClient();
	if (options.session === false) {
		// Keep the default blank-chat flow; no session.resume in start().
	}
	const app = new App(
		tui,
		client as unknown as GatewayClient,
		options.session === false ? {} : { sessionId: MAIN.id },
	);
	// Avoid a live session.resume on blank-chat boot by making initialize the
	// only startup RPC; options.sessionId is the normal resume path.
	if (options.session === false) client.history = [];
	await app.start();
	await settle();
	return { app, client };
}

test("/restart and /reload are registered slash commands with help metadata", () => {
	const names = SLASH_COMMANDS.map((command) => command.name);
	assert.ok(names.includes("restart"));
	assert.ok(names.includes("reload"));
	for (const name of ["restart", "reload"]) {
		const command = SLASH_COMMANDS.find((item) => item.name === name)!;
		assert.ok(command.description, name);
	}
});

test("/restart keeps the session open, replays durable history, and preserves draft and queue",
	{ timeout: 15_000 }, async (t) => {
		const { app, client } = await boot();
		t.after(() => app.exit());
		await settle();
		// Submit a turn, then stream live output that must be replaced by durable
		// history (the old gateway dies mid-turn).
		await app.submitTurn("do the work");
		client.emit(MAIN.id, "t1", { type: "message.start" });
		client.emit(MAIN.id, "t1", { type: "message.delta", text: "LIVE_ONLY_OUTPUT" });
		app.prefillInput("draft survives restart");
		client.steering = [{ id: "s-retained", text: "queued after restart", retained: true }];

		await runCommand(parseCommand("/restart reason text")!, app as unknown as FeatureHost);

		assert.equal(client.restartCalls, 1);
		assert.equal(app.session()?.id, MAIN.id, "current session is preserved");
		assert.equal(app.session()?.title, "Restored chat");
		const transcript = transcriptText(app);
		assert.match(transcript, /Turn interrupted by a gateway restart/);
		assert.match(transcript, /Machina runtime restarted \(reason text\)/);
		assert.doesNotMatch(transcript, /LIVE_ONLY_OUTPUT/, "stale live output is replaced by durable history");
		assert.match(transcript, /1 stale approval cancelled/);
		// Draft and queued input survived.
		const editor = (app as unknown as { editor: { getExpandedText(): string } }).editor;
		assert.equal(editor.getExpandedText(), "draft survives restart");
		assert.match(transcript, /queued input item retained/);
		const requests = client.requests.map((request) => request.method);
		assert.ok(requests.includes("session.resume"));
		assert.ok(requests.includes("prompt.steering"));
	});

test("concurrent /restart calls share one restart and duplicate agent requests are ignored",
	{ timeout: 15_000 }, async (t) => {
		const { app, client } = await boot();
		t.after(() => app.exit());
		await settle();
		const first = app.restartRuntime("first");
		const second = app.restartRuntime("second");
		assert.equal(first, second, "single-flight restart promise");
		await Promise.all([first, second]);
		assert.equal(client.restartCalls, 1);

		// Agent request waits for the current turn, shows its reason immediately,
		// ignores a duplicate request, then restarts once the turn completes.
		await app.submitTurn("still running");
		client.emit(MAIN.id, "t1", { type: "message.start" });
		client.emit("", "", { type: "runtime.restart.requested", requestId: "req-1", reason: "new native component" });
		client.emit("", "", { type: "runtime.restart.requested", requestId: "req-2", reason: "duplicate" });
		await settle();
		let transcript = transcriptText(app);
		assert.match(transcript, /Agent requested a runtime restart: new native component/);
		assert.match(transcript, /What will happen|It will restart after the current turn|current turn finishes/);
		assert.match(transcript, /ignoring duplicate/);
		assert.equal(client.restartCalls, 1, "restart waits while the turn is still running");
		client.emit(MAIN.id, "t1", {
			type: "message.complete", text: "done", tokens: 1, iterations: 1, toolCalls: 0, cancelled: false,
		});
		await waitFor(() => client.restartCalls === 2);
		transcript = transcriptText(app);
		assert.match(transcript, /Machina runtime restarted \(agent: new native component\)/);
	});

test("a failed restart reports the failure and keeps the app alive for retry",
	{ timeout: 15_000 }, async (t) => {
		const { app, client } = await boot();
		t.after(() => app.exit());
		await settle();
		client.restartFails = true;
		await app.restartRuntime("failure path");
		const transcript = transcriptText(app);
		assert.match(transcript, /Runtime restart failed: spawn failed/);
		assert.match(transcript, /Type \/restart to retry/);
		client.restartFails = false;
		await app.restartRuntime("retry");
		assert.equal(client.restartCalls, 2);
		assert.match(transcriptText(app), /Machina runtime restarted \(retry\)/);
	});

test("/reload refreshes config/skills/MCP without restarting the gateway",
	{ timeout: 15_000 }, async (t) => {
		const { app, client } = await boot();
		t.after(() => app.exit());
		await settle();
		await runCommand(parseCommand("/reload")!, app as unknown as FeatureHost);
		assert.equal(client.restartCalls, 0, "reload never restarts the gateway");
		const methods = client.requests.map((request) => request.method);
		assert.ok(methods.includes("runtime.reload"));
		const transcript = transcriptText(app);
		assert.match(transcript, /Runtime reloaded/);
		assert.match(transcript, /updated theme/);
		assert.match(transcript, /new-skill/);
		assert.match(transcript, /demo connected/);
		assert.match(transcript, /loaded plugin-a/);
	});
