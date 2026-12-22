import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, type SelectItem } from "@earendil-works/pi-tui";
import { COMMAND_ALIASES, parseCommand } from "../src/commands.ts";
import { type AskTextOptions, type FeatureHost, type NoticeKind, runCommand, SLASH_COMMANDS } from "../src/features/index.ts";
import { formatGrowthReport } from "../src/features/growth.ts";
import { CURATED_MODELS, buildModelPickerRows, canonicalProvider, fetchModelGroups, filterCuratedModels, filterModelGroups } from "../src/features/models.ts";
import { Menu } from "../src/components/Menu.ts";
import { markdownTable, resolvePrefix } from "../src/format.ts";
import { listAllSessions, type SessionListHost } from "../src/features/sessions.ts";
import { RpcError, type ConfigResult, type HistoryEntry, type SessionInfo } from "../src/protocol.ts";
import type { OAuthProgressHandle, OAuthProgressOptions } from "../src/features/types.ts";

const SESSION: SessionInfo = {
	id: "11111111-2222-3333-4444-555555555555",
	title: "current",
	model: "m",
	provider: "openrouter",
	status: "active",
	lastActivity: null,
};

class FakeHost implements FeatureHost {
	calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	printed: Array<{ text: string; kind: NoticeKind }> = [];
	markdown: string[] = [];
	files = new Map<string, string>();
	picks: Array<string | undefined> = [];
	pickTitles: string[] = [];
	pickItems: SelectItem[][] = [];
	manyQueue: Array<string[] | undefined> = [];
	manyItems: SelectItem[][] = [];
	textQueue: Array<string | undefined> = [];
	asked: AskTextOptions[] = [];
	current: SessionInfo | undefined = SESSION;
	switched: Array<{ session: SessionInfo; history: HistoryEntry[] }> = [];
	prefilled: string[] = [];
	prefillInput(text: string) {
		this.prefilled.push(text);
	}
	responses: Record<string, unknown | ((params: Record<string, unknown>) => unknown)> = {};
	configured: ConfigResult[] = [];
	/** Optional interactive-directory surface for the A5 `/skills` tests. */
	skillsSurface: { openSkillsPicker: (query?: string) => void } | undefined;

	skillsDirectory() {
		return this.skillsSurface;
	}

	async request<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
		this.calls.push({ method, params });
		const response = this.responses[method];
		if (response === undefined) throw new Error(`unexpected request ${method}`);
		return (typeof response === "function" ? (response as (p: Record<string, unknown>) => unknown)(params) : response) as T;
	}
	print(text: string, kind: NoticeKind = "info") {
		this.printed.push({ text, kind });
	}
	printMarkdown(text: string) {
		this.markdown.push(text);
	}
	session() {
		return this.current;
	}
	submitted: string[] = [];
	async submitTurn(text: string) {
		this.submitted.push(text);
	}
	switchTo(session: SessionInfo, history: HistoryEntry[]) {
		this.current = session;
		this.switched.push({ session, history });
	}
	updateSession(session: SessionInfo) {
		this.current = session;
	}
	async pick(title: string, items: SelectItem[]) {
		this.pickTitles.push(title);
		this.pickItems.push(items);
		const value = this.picks.shift();
		return items.find((i) => i.value === value);
	}
	async askText(options: AskTextOptions): Promise<string | undefined> {
		this.asked.push(options);
		return this.textQueue.shift();
	}
	progressOptions: OAuthProgressOptions[] = [];
	progressUpdates: Array<{ status: string; loginUrl?: string }> = [];
	progressDisposals = 0;
	progressCallbacks: OAuthProgressOptions[] = [];
	showOAuthProgress(options: OAuthProgressOptions): OAuthProgressHandle {
		this.progressOptions.push(options);
		this.progressCallbacks.push(options);
		return {
			update: (status: string, loginUrl?: string) => {
				this.progressUpdates.push({ status, loginUrl });
			},
			dispose: () => {
				this.progressDisposals++;
			},
		};
	}
	async pickMany(_title: string, items: SelectItem[]) {
		this.manyItems.push(items);
		const values = this.manyQueue.shift();
		return values ? items.filter(item => values.includes(item.value)) : undefined;
	}
	themeQueue: Array<string | undefined> = [];
	async pickTheme(): Promise<string | undefined> {
		const value = this.themeQueue.shift();
		if (value !== undefined) {
			const { setSkin } = await import("../src/theme.ts");
			setSkin(value);
		}
		return value;
	}
	inspected: Array<string | undefined> = [];
	async inspectOutput(toolId?: string): Promise<void> {
		this.inspected.push(toolId);
	}
	currentProfile = "default";
	profileId() {
		return this.currentProfile;
	}
	setProfile(userId: string) {
		this.currentProfile = userId;
	}
	sessionAgent(): string | undefined {
		return this.currentProfile === "default" ? undefined : `harness-${this.currentProfile}`;
	}
	async writeFile(path: string, text: string) {
		this.files.set(path, text);
		return `/abs/${path}`;
	}
	onConfig(result: ConfigResult) {
		this.configured.push(result);
	}
	cleared = 0;
	restyled = 0;
	clear() {
		this.cleared++;
	}
	restyle() {
		this.restyled++;
	}
	exited = false;
	async exit() {
		this.exited = true;
	}

	last(): { text: string; kind: NoticeKind } {
		return this.printed.at(-1)!;
	}
}

const run = (text: string, host: FakeHost) => runCommand(parseCommand(text)!, host);

test("/persona saves and clears via explicit args without opening the menu", async () => {
	const host = new FakeHost();
	host.responses["config.set"] = { key: "persona_description", value: "Warm, witty and concise" };
	await run("/persona Warm, witty and concise", host);
	assert.deepEqual(host.calls.at(-1), { method: "config.set", params: { key: "persona_description", value: "Warm, witty and concise", persist: true } });
	await run("/persona --clear", host);
	assert.deepEqual(host.calls.at(-1), { method: "config.set", params: { key: "persona_description", value: "", persist: true } });
	assert.equal(host.pickTitles.length, 0);
	assert.equal(host.asked.length, 0);
});

test("bare /persona Add collects text and saves once with persist:true", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { persona_description: "A patient mentor" }, secrets: [] };
	host.responses["config.set"] = { key: "persona_description", value: "Warm, witty and concise" };
	host.picks.push("add");
	host.textQueue.push("Warm, witty and concise");
	await run("/persona", host);
	assert.deepEqual(host.pickTitles, ["Persona"]);
	assert.equal(host.asked.length, 1);
	assert.equal(host.asked[0]!.title, "Add persona");
	assert.equal(host.asked[0]!.initial, "A patient mentor");
	assert.equal(host.asked[0]!.maxLength, 2000);
	const sets = host.calls.filter((c) => c.method === "config.set");
	assert.equal(sets.length, 1);
	assert.deepEqual(sets[0], { method: "config.set", params: { key: "persona_description", value: "Warm, witty and concise", persist: true } });
	assert.equal(host.configured.length, 1);
	assert.match(host.last().text, /Default persona saved/);
	assert.equal(host.submitted.length, 0);
});

test("bare /persona Add replaces the existing value instead of appending", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { persona_description: "Old value" }, secrets: [] };
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ key: p.key, value: p.value });
	host.picks.push("add");
	host.textQueue.push("New value");
	await run("/persona", host);
	assert.deepEqual(host.calls.at(-1), { method: "config.set", params: { key: "persona_description", value: "New value", persist: true } });
});

test("bare /persona Add rejects blank and over-limit input without saving", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { persona_description: "" }, secrets: [] };
	host.picks.push("add");
	host.textQueue.push("   ", undefined);
	await run("/persona", host);
	assert.match(host.printed.map((p) => p.text).join("\n"), /cannot be blank/);
	assert.equal(host.calls.filter((c) => c.method === "config.set").length, 0);

	const long = new FakeHost();
	long.responses["config.get"] = { config: { persona_description: "" }, secrets: [] };
	long.picks.push("add");
	long.textQueue.push(`${"x".repeat(2001)}`, undefined);
	await run("/persona", long);
	assert.match(long.printed.map((p) => p.text).join("\n"), /at most 2000/);
	assert.equal(long.calls.filter((c) => c.method === "config.set").length, 0);
});

test("bare /persona cancel at the picker or editor never persists or submits", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { persona_description: "Kept" }, secrets: [] };
	await run("/persona", host);
	assert.equal(host.calls.map((c) => c.method).join(","), "config.get");
	assert.equal(host.submitted.length, 0);

	const editorCancel = new FakeHost();
	editorCancel.responses["config.get"] = { config: { persona_description: "Kept" }, secrets: [] };
	editorCancel.picks.push("add");
	editorCancel.textQueue.push(undefined);
	await run("/persona", editorCancel);
	assert.equal(editorCancel.calls.filter((c) => c.method === "config.set").length, 0);
	assert.equal(editorCancel.submitted.length, 0);
});

test("bare /persona Reset defaults to No and Yes clears only the persona", async () => {
	const noHost = new FakeHost();
	noHost.responses["config.get"] = { config: { persona_description: "Custom" }, secrets: [] };
	noHost.picks.push("reset", "no");
	await run("/persona", noHost);
	assert.deepEqual(noHost.pickTitles, ["Persona", "Reset your default persona?"]);
	assert.equal(noHost.calls.filter((c) => c.method === "config.set").length, 0);

	const yesHost = new FakeHost();
	yesHost.responses["config.get"] = { config: { persona_description: "Custom" }, secrets: [] };
	yesHost.responses["config.set"] = { key: "persona_description", value: "" };
	yesHost.picks.push("reset", "yes");
	await run("/persona", yesHost);
	assert.deepEqual(yesHost.calls.at(-1), { method: "config.set", params: { key: "persona_description", value: "", persist: true } });
	assert.match(yesHost.last().text, /Default persona reset/);
	assert.equal(yesHost.submitted.length, 0);
});

test("bare /persona Reset with no custom value explains instead of confirming", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { persona_description: "" }, secrets: [] };
	host.picks.push("reset");
	await run("/persona", host);
	assert.deepEqual(host.pickTitles, ["Persona"]);
	assert.match(host.last().text, /Already using the agent default/);
	assert.equal(host.calls.filter((c) => c.method === "config.set").length, 0);
});

test("/growth teaches and rates the current session without an approval prompt", async () => {
	const host = new FakeHost();
	host.responses["growth.teach"] = { notes: { "style:verbosity": "Keep it short" } };
	await run("/growth teach style verbosity Keep it short", host);
	assert.deepEqual(host.calls[0], { method: "growth.teach", params: { sessionId: SESSION.id, kind: "style", key: "verbosity", content: "Keep it short" } });
	host.responses["growth.get"] = { growth: { notes: {}, interactions: 1, feedback_count: 0 }, episodes: [{ id: "episode-1", completed: true, reward: null, action: "retrieve" }] };
	host.responses["growth.feedback"] = { accepted: true };
	await run("/growth feedback good", host);
	assert.deepEqual(host.calls.at(-1), { method: "growth.feedback", params: { sessionId: SESSION.id, episodeId: "episode-1", reward: 1 } });
	assert.match(host.last().text, /learned from your rating/);
	assert.equal(host.picks.length, 0);
});

test("/growth does not rate interrupted turns and supports explicit correction", async () => {
	const host = new FakeHost();
	host.responses["growth.get"] = { growth: { notes: {}, interactions: 0, feedback_count: 0 }, episodes: [{ id: "unfinished", completed: false, reward: null, action: "retrieve" }] };
	await run("/growth feedback bad", host);
	assert.match(host.last().text, /No completed, unrated/);
	assert.equal(host.calls.length, 1);
	host.responses["growth.forget"] = { removed: true };
	await run("/growth forget style:verbosity", host);
	assert.deepEqual(host.calls.at(-1), { method: "growth.forget", params: { sessionId: SESSION.id, key: "style:verbosity" } });
});

test("bare /growth immediately offers actions and cancelled menus do no work", async () => {
	const host = new FakeHost();
	await run("/growth", host);
	assert.deepEqual(host.pickTitles, ["Personality growth"]);
	assert.equal(host.calls.length, 0);
	assert.equal(host.printed.length, 0);
});

test("/growth Teach collects a note interactively without submitting a chat turn", async () => {
	const host = new FakeHost();
	host.picks.push("teach", "style");
	host.textQueue.push("tone", "Be concise and warm");
	host.responses["growth.teach"] = { notes: { "style:tone": "Be concise and warm" } };
	await run("/growth", host);
	assert.deepEqual(host.calls.at(-1), { method: "growth.teach", params: { sessionId: SESSION.id, kind: "style", key: "tone", content: "Be concise and warm" } });
	assert.equal(host.submitted.length, 0);
});

test("/growth rollback selects a revision and requires an explicit restore decision", async () => {
	const host = new FakeHost();
	host.responses["growth.get"] = { growth: { notes: {}, interactions: 3, feedback_count: 1 }, episodes: [], rsi: { enabled: true, revision: 3, trial: null, observations: 2, automatic_observations: 2, human_ratings: 1, history: [{ revision: 2, reason: "teach", status: "stable", created_at: "2026-10-11T00:00:00Z" }] } };
	host.responses["growth.rollback"] = { restored: true };
	host.picks.push("2", "yes");
	await run("/growth rollback", host);
	assert.deepEqual(host.calls.at(-1), { method: "growth.rollback", params: { sessionId: SESSION.id, revision: 2 } });
	assert.match(host.last().text, /Restored/);
	assert.equal(host.submitted.length, 0);
});

test("/growth rollback cancellation never changes the saved revision", async () => {
	const host = new FakeHost();
	host.picks.push("no");
	await run("/growth rollback 2", host);
	assert.equal(host.calls.length, 0);
});

test("/growth can restore the original revision zero from its menu or arguments", async () => {
    for (const command of ["/growth rollback", "/growth rollback 0"]) {
        const host = new FakeHost();
        host.responses["growth.get"] = { rsi: { revision: 1, history: [{ revision: 0, reason: "baseline", status: "stable" }] } };
        host.responses["growth.rollback"] = { restored: true };
        host.picks.push(...(command.endsWith(" 0") ? ["yes"] : ["0", "yes"]));
        await run(command, host);
        assert.deepEqual(host.calls.at(-1), { method: "growth.rollback", params: { sessionId: SESSION.id, revision: 0 } });
    }
});

test("/growth show distinguishes operational observations, human feedback, and a persona trial", async () => {
	const host = new FakeHost();
	host.responses["growth.get"] = { growth: { notes: {}, interactions: 3, feedback_count: 1 }, episodes: [], rsi: { enabled: true, revision: 2, observations: 2, automatic_observations: 2, human_ratings: 1, trial: { revision: 2, ratings: 1, required: 3 }, history: [] } };
	await run("/growth show", host);
	assert.match(host.last().text, /^## Personality growth/m);
	assert.match(host.last().text, /### Runtime adaptation/);
	assert.match(host.last().text, /operational observations/);
	assert.match(host.last().text, /human ratings/);
	assert.match(host.last().text, /1\/3/);
});

test("growth reports use structured Markdown for notes and decisions", () => {
	const report = formatGrowthReport({
		growth: { notes: { "style:verbosity": "Prefer concise answers" }, interactions: 4, feedback_count: 0 },
		episodes: [
			{ id: "abcdef12-3456-7890-abcd-ef1234567890", action: "retrieve", completed: true, reward: null },
		],
		rsi: { enabled: true, revision: 12, trial: null, observations: 65, automatic_observations: 65, human_ratings: 0, skill_weights: {}, tool_weights: {}, history: [] },
	});
	assert.match(report, /### Learned notes/);
	assert.match(report, /\*\*style:verbosity:\*\* Prefer concise answers/);
	assert.match(report, /\| Decision \| Memory search \| Rating \|/);
	assert.match(report, /`abcdef12` \| used memory search \| unrated/);
});

test("/recall searches transcript evidence and opens an anchored window", async () => {
	const host = new FakeHost();
	const sourceId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
	const chunkId = "99999999-8888-7777-6666-555555555555";
	host.responses["session.recall"] = {
		hits: [{ sessionId: sourceId, chunkId, title: "Older conversation", source: "archive", preview: "The migration decision", score: 0.5, occurredAt: "2026-10-01T00:00:00Z" }],
	};
	host.responses["session.recall.window"] = {
		messages: [{ sessionId: sourceId, chunkId, type: "user_message", source: "archive", payload: { content: "The migration decision" }, occurredAt: "2026-10-01T00:00:00Z" }],
	};
	host.picks.push(chunkId);
	await run("/recall migration", host);
	assert.deepEqual(host.calls[0], { method: "session.recall", params: { sessionId: SESSION.id, query: "migration", limit: 30 } });
	assert.deepEqual(host.calls[1], { method: "session.recall.window", params: { sessionId: SESSION.id, targetSessionId: sourceId, chunkId } });
	assert.match(host.printed.map((p) => p.text).join("\n"), /migration decision/);
	assert.equal(host.current?.id, SESSION.id);
});

test("/recall reports empty results without opening a window", async () => {
	const host = new FakeHost();
	host.responses["session.recall"] = { hits: [] };
	await run("/recall obscure", host);
	assert.match(host.last().text, /No transcript matches/);
	assert.equal(host.calls.length, 1);
});

test("/memory share sends an owned memory to a named agent", async () => {
	const host = new FakeHost();
	host.responses["memory.list"] = {
		memories: [{ id: "bbbb2222-3333-4444-5555-666666666666", content: "Fact", category: "fact", importance: 0.7 }],
	};
	host.responses["memory.share"] = { status: "accepted", targetMemoryId: "aaaaaaaa-3333-4444-5555-666666666666" };
	await run("/memory share bbbb2222 researcher", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "memory.share",
		params: { sessionId: SESSION.id, id: "bbbb2222-3333-4444-5555-666666666666", recipientAgent: "researcher" },
	});
	assert.match(host.last().text, /accepted/);
});

test("/skills proposals lists staged learning and reviews one by id", async () => {
	const host = new FakeHost();
	const id = "11111111-aaaa-bbbb-cccc-eeeeeeeeeeee";
	host.responses["learning.list"] = { reviews: [{ id, name: "deployment-checks", description: "Check a deployment", status: "pending", content: "Check health and ready.", triggers: ["deploy"] }] };
	host.responses["learning.approve"] = { review: { id, status: "approved" } };
	await run("/skills proposals", host);
	assert.deepEqual(host.calls[0], { method: "learning.list", params: { sessionId: SESSION.id, limit: 50 } });
	assert.match(host.last().text, /deployment-checks/);
	await run("/skills approve 11111111", host);
	assert.deepEqual(host.calls.at(-1), { method: "learning.approve", params: { sessionId: SESSION.id, id } });
	assert.match(host.last().text, /approved/);
});

test("/jobs add schedules an interval job and reports it", async () => {
	const host = new FakeHost();
	host.responses["jobs.create"] = (p: Record<string, unknown>) => ({
		job: {
			id: "job-abcdef01",
			name: "interval job",
			kind: p.kind,
			sessionId: SESSION.id,
			agent: "harness",
			prompt: p.prompt,
			intervalSeconds: p.intervalSeconds,
			enabled: true,
			status: "idle",
			lastRunAt: null,
			nextRunAt: null,
			lastError: null,
			runCount: 0,
		},
	});
	await run("/jobs add 60 check the news", host);
	const call = host.calls.at(-1)!;
	assert.equal(call.method, "jobs.create");
	assert.equal(call.params.kind, "interval");
	assert.equal(call.params.intervalSeconds, 60);
	assert.equal(call.params.prompt, "check the news");
	assert.equal(host.last().kind, "success");
});

test("/jobs add can pin a model and provider", async () => {
	const host = new FakeHost();
	host.responses["jobs.create"] = { job: { id: "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", prompt: "Check deployment", intervalSeconds: 60 } };
	await run("/jobs add 60 Check deployment --model=openrouter/free --provider=openrouter", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "jobs.create",
		params: { sessionId: SESSION.id, kind: "interval", prompt: "Check deployment", intervalSeconds: 60, model: "openrouter/free", provider: "openrouter" },
	});
});

test("/jobs script schedules a script-only job without a prompt", async () => {
	const host = new FakeHost();
	host.responses["jobs.create"] = { job: { id: "job-script01", scriptPath: "check.py", intervalSeconds: 60 } };
	await run("/jobs script 60 check.py", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "jobs.create",
		params: { sessionId: SESSION.id, kind: "interval", intervalSeconds: 60, noAgent: true, scriptPath: "check.py" },
	});
	assert.match(host.last().text, /check.py/);
});

test("/jobs add rejects a non-numeric interval", async () => {
	const host = new FakeHost();
	await run("/jobs add soon do stuff", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /number of seconds/);
});

test("/jobs add rejects trailing text in an interval", async () => {
	const host = new FakeHost();
	await run("/jobs add 30abc do stuff", host);
	assert.equal(host.last().kind, "error");
	assert.equal(host.calls.length, 0);
});

test("/jobs heartbeat defaults to 300s and omits a prompt", async () => {
	const host = new FakeHost();
	host.responses["jobs.create"] = (p: Record<string, unknown>) => ({
		job: {
			id: "job-11112222",
			name: "heartbeat job",
			kind: "heartbeat",
			sessionId: SESSION.id,
			agent: "harness",
			prompt: "...",
			intervalSeconds: p.intervalSeconds,
			enabled: true,
			status: "idle",
			lastRunAt: null,
			nextRunAt: null,
			lastError: null,
			runCount: 0,
		},
	});
	await run("/jobs heartbeat", host);
	const call = host.calls.at(-1)!;
	assert.equal(call.params.kind, "heartbeat");
	assert.equal(call.params.intervalSeconds, 300);
	assert.equal(call.params.prompt, undefined);
});

test("/jobs cron sends a UTC expression and prompt", async () => {
	const host = new FakeHost();
	host.responses["jobs.create"] = (p: Record<string, unknown>) => ({
		job: {
			id: "job-cron1234",
			prompt: p.prompt,
			cronExpression: p.cronExpression,
		},
	});
	await run("/jobs cron */15 9-17 * * 1-5 :: check the queue", host);
	const call = host.calls.at(-1)!;
	assert.equal(call.params.kind, "cron");
	assert.equal(call.params.cronExpression, "*/15 9-17 * * 1-5");
	assert.equal(call.params.prompt, "check the queue");
	assert.match(host.last().text, /UTC/);
});

test("/jobs off resolves an id prefix and disables the job", async () => {
	const host = new FakeHost();
	host.responses["jobs.list"] = {
		jobs: [{ id: "job-abcdef01", intervalSeconds: 60, enabled: true, kind: "interval", runCount: 0, nextRunAt: null }],
	};
	host.responses["jobs.setEnabled"] = {};
	await run("/jobs off job-abc", host);
	const call = host.calls.at(-1)!;
	assert.equal(call.method, "jobs.setEnabled");
	assert.equal(call.params.id, "job-abcdef01");
	assert.equal(call.params.enabled, false);
	assert.equal(call.params.sessionId, SESSION.id);
});

test("/jobs off picks a job when no id is given", async () => {
	const host = new FakeHost();
	host.responses["jobs.list"] = {
		jobs: [{ id: "job-abcdef01", prompt: "check the queue", intervalSeconds: 60, enabled: true, kind: "interval", runCount: 0, nextRunAt: null }],
	};
	host.responses["jobs.setEnabled"] = {};
	host.picks.push("job-abcdef01");
	await run("/jobs off", host);
	assert.equal(host.calls.at(-1)?.params.id, "job-abcdef01");
	assert.equal(host.calls.at(-1)?.params.enabled, false);
});

test("every command has a description and unique name", () => {
	const names = SLASH_COMMANDS.map((c) => c.name);
	assert.equal(new Set(names).size, names.length);
	const aliases = SLASH_COMMANDS.flatMap((c) => (c as { aliases?: string[] }).aliases ?? []);
	assert.equal(new Set(aliases).size, aliases.length);
	assert.deepEqual(new Set(aliases), new Set(Object.keys(COMMAND_ALIASES)), "the dispatch map is the alias source");
	for (const alias of aliases) {
		assert.ok(!names.includes(alias), `alias ${alias} duplicates a command`);
		assert.ok(names.includes(COMMAND_ALIASES[alias]!), `alias ${alias} has no canonical command`);
	}
	for (const c of SLASH_COMMANDS) assert.ok(c.description, c.name);
	for (const required of ["memory", "skills", "context", "compact", "export", "fork", "delete", "settings", "status", "permission", "mode", "approvals", "grants", "route"]) {
		assert.ok(names.includes(required), required);
	}
});

test("/quit is an alias for /exit and /help shows it", async () => {
	const host = new FakeHost();
	await run("/quit", host);
	assert.equal(host.exited, true);
	const { helpText } = await import("../src/commands.ts");
	assert.match(helpText(SLASH_COMMANDS, "exit"), /aliases:.*\/quit/);
});

test("/help <command> lists its options; aliases resolve", async () => {
	const { helpText } = await import("../src/commands.ts");
	const models = helpText(SLASH_COMMANDS, "model");
	assert.match(models, /^\/models /m);
	assert.match(models, /aliases: \/model/);
	assert.match(models, /Options:/);
	assert.match(models, /catalog/);
});

test("/<command> help prints the same detail without running the command", async () => {
	const host = new FakeHost();
	await run("/models help", host);
	assert.match(host.last().text, /^\/models /);
	assert.match(host.last().text, /Options:/);
	assert.equal(host.calls.length, 0, "help must not open a model picker");
	assert.equal(host.pickTitles.length, 0);
});

test("/<command> --help and /<command> ? are aliases for the detail view", async () => {
	for (const args of ["--help", "?"]) {
		const host = new FakeHost();
		await run(`/plan ${args}`, host);
		assert.match(host.last().text, /^\/plan /);
		assert.match(host.last().text, /Options:/);
		assert.equal(host.submitted.length, 0);
	}
});

test("unknown command names suggest the closest command", async () => {
	const host = new FakeHost();
	await run("/modles", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /Did you mean \/models\?/);
});

test("bare /rename opens a title prompt instead of failing", async () => {
	const host = new FakeHost();
	host.textQueue.push("Release 2.0");
	host.responses["session.rename"] = { session: { ...SESSION, title: "Release 2.0" } };
	await run("/rename", host);
	assert.equal(host.asked.at(-1)?.title, "Rename this session");
	assert.deepEqual(host.calls.at(-1), {
		method: "session.rename",
		params: { sessionId: SESSION.id, title: "Release 2.0" },
	});
	assert.match(host.last().text, /Renamed to "Release 2.0"/);
});

test("bare /search and /recall prompt for words", async () => {
	const search = new FakeHost();
	search.textQueue.push("auth refactor");
	search.responses["session.search"] = { sessions: [] };
	await run("/search", search);
	assert.equal(search.calls.at(-1)?.params.query, "auth refactor");

	const recall = new FakeHost();
	recall.textQueue.push("migration plan");
	recall.responses["session.recall"] = { hits: [] };
	await run("/recall", recall);
	assert.equal(recall.calls.at(-1)?.params.query, "migration plan");
});

test("/context accepts a bounded count", async () => {
	const host = new FakeHost();
	host.responses["context.get"] = { totalTokens: 0, budget: 1000, goal: "", chunks: [] };
	await run("/context 5", host);
	assert.equal(host.calls.at(-1)?.params.limit, 5);
	await run("/context nope", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /Usage: \/context/);
});

test("/context cleanup prunes cold rows and reports counts honestly", async () => {
	const host = new FakeHost();
	host.responses["context.cleanup"] = { removed: { context_chunks: 4, context_archive: 2 } };
	await run("/context cleanup", host);
	assert.equal(host.calls.at(-1)?.method, "context.cleanup");
	assert.equal(host.last().kind, "success");
	assert.match(host.last().text, /Cleaned up 6 cold context row\(s\): context_chunks 4, context_archive 2/);
	assert.match(host.last().text, /preserved/);
	host.responses["context.cleanup"] = { removed: {} };
	await run("/context prune", host);
	assert.equal(host.last().kind, "plain");
	assert.match(host.last().text, /Nothing to clean/);
});

test("/memory cleanup cleans this agent or all agents and reports categories", async () => {
	const host = new FakeHost();
	host.responses["memory.cleanup"] = { removed: { duplicates: 3, stale: 2, over_cap: 1, orphan_entities: 0 }, duplicates: 3, stale: 2, over_cap: 1 };
	await run("/memory cleanup", host);
	assert.deepEqual(host.calls.at(-1), { method: "memory.cleanup", params: { sessionId: SESSION.id } });
	assert.equal(host.last().kind, "success");
	assert.match(host.last().text, /removed 6 row\(s\): 3 duplicate, 2 stale, 1 over cap/);
	await run("/memory cleanup all", host);
	assert.deepEqual(host.calls.at(-1), { method: "memory.cleanup", params: {} });
	host.responses["memory.cleanup"] = { removed: {} };
	await run("/memory clean", host);
	assert.match(host.last().text, /already tidy/);
});

test("unknown commands and subcommands are reported, not thrown", async () => {
	const host = new FakeHost();
	await run("/nope", host);
	assert.equal(host.last().kind, "warning");
	await run("/memory dance", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /Unknown \/memory option/);
});

test("/memory add parses an optional category prefix", async () => {
	const host = new FakeHost();
	host.responses["memory.add"] = (p: Record<string, unknown>) => ({
		memory: { id: "abcdef12-0000", category: p.category, content: p.content },
	});
	await run("/memory add preference: tabs over spaces", host);
	assert.deepEqual(host.calls[0]!.params, { content: "tabs over spaces", category: "preference", sessionId: SESSION.id });
	await run("/memory add note: not a category", host);
	assert.deepEqual(host.calls[1]!.params.category, "fact");
	assert.equal(host.calls[1]!.params.content, "note: not a category");
});

test("/memory add reports an approval-queued write as pending, not remembered", async () => {
	const host = new FakeHost();
	host.responses["memory.add"] = {
		status: "pending",
		pending: {
			id: "abcdef12-3456-7890-abcd-ef1234567890",
			content: "staged fact",
			category: "fact",
			importance: 0.5,
			redactions: [],
			status: "pending",
			createdAt: null,
		},
	};
	await run("/memory add staged fact", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /Pending approval/);
	assert.match(host.last().text, /abcdef12/);
	assert.doesNotMatch(host.last().text, /Remembered/);
});

test("/memory forget resolves an id prefix", async () => {
	const host = new FakeHost();
	host.responses["memory.list"] = { memories: [{ id: "aaaa1111-x" }, { id: "bbbb2222-y" }], total: 2 };
	host.responses["memory.forget"] = { deleted: true };
	await run("/memory forget bbbb", host);
	assert.deepEqual(host.calls.at(-1), { method: "memory.forget", params: { sessionId: SESSION.id, id: "bbbb2222-y" } });
	assert.equal(host.last().kind, "success");
});

test("/memory approve all uses the bulk method", async () => {
	const host = new FakeHost();
	host.responses["memory.approveAll"] = { count: 3 };
	await run("/memory approve all", host);
	assert.equal(host.calls[0]!.method, "memory.approveAll");
	assert.match(host.last().text, /Approved 3/);
});

test("/delete asks for confirmation and starts a new session after deleting the current one", async () => {
	const host = new FakeHost();
	host.responses["session.delete"] = { deleted: true };
	host.responses["session.create"] = { session: { ...SESSION, id: "99999999-0000-0000-0000-000000000000", title: "" } };

	host.picks = ["no"];
	await run(`/delete ${SESSION.id}`, host);
	assert.equal(host.calls.length, 0, "cancel sends nothing");

	host.picks = ["yes"];
	await run(`/delete ${SESSION.id}`, host);
	assert.deepEqual(host.calls.map((c) => c.method), ["session.delete", "session.create"]);
	assert.equal(host.current?.id, "99999999-0000-0000-0000-000000000000");
});

test("/delete lists every page, then deletes only checked sessions after confirmation", async () => {
	const host = new FakeHost();
	const older = { ...SESSION, id: "older-session", title: "Older session" };
	host.responses["session.list"] = (params: Record<string, unknown>) => params.cursor ? { sessions: [older] } : { sessions: [SESSION], nextCursor: "200" };
	host.manyQueue.push([older.id]);
	host.picks.push("yes");
	host.responses["session.delete"] = { deleted: true };
	await run("/delete", host);
	assert.deepEqual(host.manyItems[0]!.map(item => item.value), [SESSION.id, older.id]);
	assert.deepEqual(host.calls.map(call => call.method), ["session.list", "session.list", "session.delete"]);
	assert.deepEqual(host.calls[2]!.params, { sessionId: older.id });
	assert.equal(host.current?.id, SESSION.id);
	assert.match(host.last().text, /Deleted 1 session/);
});

test("/delete checkbox and confirmation cancellation never delete", async () => {
	for (const selection of [undefined, [], [SESSION.id]]) {
		const host = new FakeHost();
		host.responses["session.list"] = { sessions: [SESSION] };
		host.manyQueue.push(selection);
		host.picks.push("no");
		await run("/delete", host);
		assert.deepEqual(host.calls.map(call => call.method), ["session.list"]);
	}
});

test("/delete reports partial failures and keeps a failed current session", async () => {
	const host = new FakeHost();
	host.responses["session.list"] = { sessions: [SESSION, { ...SESSION, id: "other" }, { ...SESSION, id: "gone" }] };
	host.manyQueue.push([SESSION.id, "other", "gone"]);
	host.picks.push("yes");
	host.responses["session.delete"] = (params: Record<string, unknown>) => {
		if (params.sessionId === SESSION.id) throw new Error("Stop the running reply first");
		return { deleted: params.sessionId !== "gone" };
	};
	await run("/delete", host);
	assert.equal(host.current?.id, SESSION.id);
	assert.ok(!host.calls.some(call => call.method === "session.create"));
	assert.match(host.printed.map(item => item.text).join("\n"), /Deleted 1 session/);
	assert.match(host.printed.map(item => item.text).join("\n"), /Stop the running reply first/);
	assert.equal(host.calls.filter(call => call.method === "session.delete").length, 3);
});

test("/delete selected current session creates only one replacement", async () => {
	const host = new FakeHost();
	host.responses["session.list"] = { sessions: [SESSION, { ...SESSION, id: "other" }] };
	host.manyQueue.push([SESSION.id, "other"]);
	host.picks.push("yes");
	host.responses["session.delete"] = { deleted: true };
	host.responses["session.create"] = { session: { ...SESSION, id: "new" } };
	await run("/delete", host);
	assert.equal(host.current?.id, "new");
	assert.equal(host.calls.filter(call => call.method === "session.create").length, 1);
	assert.match(host.last().text, /Deleted 2 sessions/);
});

test("/delete runs at most three requests concurrently", async () => {
	const host = new FakeHost();
	const ids = ["a", "b", "c", "d"];
	host.responses["session.list"] = { sessions: ids.map(id => ({ ...SESSION, id })) };
	host.manyQueue.push(ids);
	host.picks.push("yes");
	const pending: Array<(value: { deleted: boolean }) => void> = [];
	host.responses["session.delete"] = () => new Promise(resolve => pending.push(resolve));
	const deleting = run("/delete", host);
	await new Promise(resolve => setImmediate(resolve));
	assert.equal(pending.length, 3);
	for (const resolve of pending.splice(0)) resolve({ deleted: true });
	await new Promise(resolve => setImmediate(resolve));
	assert.equal(pending.length, 1);
	pending[0]!({ deleted: true });
	await deleting;
	assert.match(host.last().text, /Deleted 4 sessions/);
});

test("/export writes Markdown to a default file name", async () => {
	const host = new FakeHost();
	host.responses["session.export"] = { markdown: "# Session: current" };
	await run("/export", host);
	assert.equal(host.files.get("session-11111111.md"), "# Session: current");
	assert.match(host.last().text, /Exported to \/abs\/session-11111111\.md/);
});

test("/settings sets a value and --save persists it", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = { config: { turn_timeout: 60, model: "m", openrouter_api_key: true }, secrets: ["openrouter_api_key"] };
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ model: "m", provider: "openrouter", key: p.key, value: 7 });
	await run("/settings turn_timeout 7 --save", host);
	assert.deepEqual(host.calls.at(-1)!.params, { key: "turn_timeout", value: "7", persist: true });
	assert.match(host.last().text, /turn_timeout = 7 \(saved\)/);

	await run("/settings", host);
	assert.match(host.last().text, /openrouter_api_key:\*\* set \(in \.env\)/);
	// `/settings list` is the explicit text dump (bare /settings opens the menu on
	// hosts that implement uiSettings; this FakeHost does not, so it falls
	// back to the same dump — both paths are covered here).
	await run("/settings list", host);
	assert.match(host.last().text, /openrouter_api_key:\*\* set \(in \.env\)/);
	await run("/settings bogus 1", host);
	assert.match(host.last().text, /Unknown setting/);
});

test("/provider name no longer changes the model route", async () => {
	const host = new FakeHost();
	host.responses["config.set"] = { model: "m", provider: "deepseek", key: "provider", value: "deepseek" };
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "m", provider: "deepseek" };
	await run("/provider deepseek", host);
	assert.ok(!host.calls.some((call) => call.method === "config.set" || call.method === "session.setModel"));
	assert.match(host.last().text, /chosen with the model/);
});

test("/provider completions cover the sign-in and gateway providers without duplicate management commands", async () => {
	const provider = SLASH_COMMANDS.find((c) => c.name === "provider")!;
	const values = (await provider.getArgumentCompletions!(""))?.map((item) => item.value) ?? [];
	for (const name of ["chatgpt", "opencode", "kiro", "custom"]) {
		assert.ok(values.includes(name), `missing completion ${name}`);
	}
	assert.equal(provider.argumentHint, "[provider name]");
	assert.ok(!values.includes("add") && !values.includes("remove"));
	const filtered = (await provider.getArgumentCompletions!("chat"))?.map((item) => item.value) ?? [];
	assert.deepEqual(filtered, ["chatgpt"]);
});

test("commands that need a session say so", async () => {
	const host = new FakeHost();
	host.current = undefined;
	await run("/context", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /No active session/);
});

test("argument completions offer subcommands", async () => {
	const memory = SLASH_COMMANDS.find((c) => c.name === "memory")!;
	const items = await memory.getArgumentCompletions!("pe");
	assert.deepEqual(items?.map((i) => i.value), ["pending"]);
	assert.equal(await memory.getArgumentCompletions!("search foo"), null);
	const mode = SLASH_COMMANDS.find((c) => c.name === "mode")!;
	assert.deepEqual(
		(await mode.getArgumentCompletions!("m"))?.map((i) => i.value),
		["multi"],
	);
});

test("/agents list and show render agent definitions", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = {
		agents: [
			{ name: "harness", description: "general", systemPrompt: "", tools: [], model: null, provider: null, source: "builtin" },
			{ name: "coder", description: "edits code", systemPrompt: "be careful", tools: ["read_file", "write_file"], model: null, provider: null, source: "builtin" },
		],
	};
	await run("/agents", host);
	assert.match(host.last().text, /harness/);
	assert.match(host.last().text, /coder/);
	await run("/agents show coder", host);
	assert.match(host.last().text, /edits code/);
	assert.match(host.last().text, /read_file, write_file/);
});

test("/agents show and delete pick an agent when no name is given", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = {
		agents: [
			{ name: "coder", description: "Writes code", systemPrompt: "", tools: [], model: null, provider: null, source: "builtin" },
			{ name: "helper", description: "Helps", systemPrompt: "", tools: [], model: null, provider: null, source: "custom" },
		],
	};
	host.responses["agents.delete"] = {};
	host.picks.push("coder");
	await run("/agents show", host);
	assert.match(host.last().text, /coder/);
	host.picks.push("helper", "yes");
	await run("/agents delete", host);
	assert.deepEqual(host.calls.at(-1), { method: "agents.delete", params: { name: "helper" } });
});

test("/agents save uses the first token as name and the remainder as description", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = { agents: [] };
	host.responses["agents.save"] = (p: Record<string, unknown>) => ({ agent: { name: p.name } });
	await run("/agents save helper My helper description", host);
	assert.deepEqual(host.calls.at(-1)!.params, {
		name: "helper",
		description: "My helper description",
		systemPrompt: "",
		tools: [],
	});
	assert.match(host.last().text, /Saved agent "helper"/);

	// Name only: the description falls back to the custom-agent default.
	const solo = new FakeHost();
	solo.responses["agents.list"] = { agents: [] };
	solo.responses["agents.save"] = (p: Record<string, unknown>) => ({ agent: { name: p.name } });
	await run("/agents save reviewer", solo);
	assert.equal(solo.calls.at(-1)!.params.name, "reviewer");
	assert.equal(solo.calls.at(-1)!.params.description, "Custom agent: reviewer");
});

test("/delegate runs one step through agents.run", async () => {
	const host = new FakeHost();
	host.responses["agents.run"] = {
		results: [{ agent: "researcher", task: "find X", response: "found X", sessionId: "s", tokens: 20, iterations: 1, status: "complete" }],
	};
	await run("/delegate researcher find X", host);
	assert.deepEqual(host.calls[0]!.params.steps, [{ agent: "researcher", task: "find X" }]);
	assert.match(host.markdown.at(-1)!, /found X/);
});

test("/delegate selects a live agent before asking for the task", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = { agents: [{ name: "coder", description: "Edits code" }, { name: "researcher", description: "Researches questions" }] };
	host.picks.push("researcher");
	host.textQueue.push("  Find the source\nwith evidence  ");
	host.responses["agents.run"] = { results: [{ status: "complete", response: "Found it", tokens: 10 }] };
	await run("/delegate", host);
	assert.deepEqual(host.pickTitles, ["Delegate to which agent?"]);
	assert.match(host.asked[0]!.title, /researcher/);
	assert.deepEqual(host.calls.map(c => c.method), ["agents.list", "agents.run"]);
	assert.deepEqual(host.calls[1]!.params, { sessionId: SESSION.id, steps: [{ agent: "researcher", task: "Find the source\nwith evidence" }] });
});

test("/delegate agent asks for a task without opening the picker", async () => {
	const host = new FakeHost();
	host.textQueue.push("Fix the bug");
	host.responses["agents.run"] = { results: [{ status: "complete", response: "Fixed", tokens: 10 }] };
	await run("/delegate coder", host);
	assert.equal(host.pickTitles.length, 0);
	assert.match(host.asked[0]!.title, /coder/);
	assert.deepEqual(host.calls[0]!.params.steps, [{ agent: "coder", task: "Fix the bug" }]);
});

test("/delegate picker cancellation does not ask for a task or launch", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = { agents: [{ name: "coder", description: "Edits code" }] };
	await run("/delegate", host);
	assert.equal(host.asked.length, 0);
	assert.deepEqual(host.calls.map(c => c.method), ["agents.list"]);
});

test("/delegate cancelled or blank task never launches", async () => {
	for (const task of [undefined, "   "]) {
		const host = new FakeHost();
		host.textQueue.push(task);
		await run("/delegate coder", host);
		assert.equal(host.calls.length, 0);
	}
});

test("/delegate with no available agents explains how to add one", async () => {
	const host = new FakeHost();
	host.responses["agents.list"] = { agents: [] };
	await run("/delegate", host);
	assert.equal(host.pickTitles.length, 0);
	assert.equal(host.asked.length, 0);
	assert.match(host.last().text, /No agents.*\/agents save/);
});

test("/resume with no args delegates to the sessions command (named reference)", async () => {
	const host = new FakeHost();
	host.responses["session.list"] = { sessions: [] };
	await run("/resume", host);
	// Should call session.list through the sessions picker, not page through
	// resolveSessionId's scan.
	const call = host.calls.at(-1)!;
	assert.equal(call.method, "session.list");
	assert.equal(call.params.limit, 200);
});

test("/resume with a prefix resolves via paginated session.list", async () => {
	const host = new FakeHost();
	const oldSessionId = "cccccccc-cccc-cccc-cccc-cccccccccccc";
	// First page: no match, has nextCursor
	host.responses["session.list"] = (p: Record<string, unknown>) => {
		if (p.cursor) {
			// Second page: contains the match
			return { sessions: [{ id: oldSessionId }] };
		}
		return { sessions: [{ id: "dddddddd-dddd-dddd-dddd-dddddddddddd" }], nextCursor: "page2" };
	};
	host.responses["session.resume"] = { session: { ...SESSION, id: oldSessionId }, history: [] };
	await run("/resume cccc", host);
	// Should have made two session.list calls (pagination)
	const listCalls = host.calls.filter((c) => c.method === "session.list");
	assert.equal(listCalls.length, 2, "paginates through all sessions");
	assert.equal(listCalls[0]!.params.cursor, undefined);
	assert.equal(listCalls[1]!.params.cursor, "page2");
	// Should have resolved the prefix and resumed
	const resumeCall = host.calls.find((c) => c.method === "session.resume")!;
	assert.equal(resumeCall.params.sessionId, oldSessionId);
});

// ─── M2: one bounded cursor scanner for every session scan ─────────────────

test("listAllSessions walks every page to the end of the list", async () => {
	const request = (async (method: string, params: Record<string, unknown> = {}) => {
		assert.equal(method, "session.list");
		assert.equal(params.limit, 200);
		return params.cursor === undefined
			? { sessions: [{ id: "aaaa" }, { id: "bbbb" }], nextCursor: "page-2" }
			: { sessions: [{ id: "cccc" }] };
	}) as SessionListHost["request"];
	const seen: number[] = [];
	const sessions = await listAllSessions({ request }, { maxPages: 5, onPage: (page) => seen.push(page.length) });
	assert.deepEqual(sessions.map((session) => session.id), ["aaaa", "bbbb", "cccc"]);
	assert.deepEqual(seen, [2, 1], "onPage sees each fetched page exactly once");
});

test("listAllSessions honors maxPages and throws one bounded error", async () => {
	let requests = 0;
	await assert.rejects(
		listAllSessions(
			{
				request: (async () => {
					requests++;
					return { sessions: [], nextCursor: `cursor-${requests}` };
				}) as SessionListHost["request"],
			},
			{ maxPages: 3 },
		),
		/Too many sessions to scan \(3 pages\)/,
	);
	assert.equal(requests, 3, "fetches exactly maxPages pages, never more");
});

test("/agents sessions shares the bounded scanner", async () => {
	const host = new FakeHost();
	host.responses["session.family"] = () => { throw new RpcError(-32601, "method not found"); };
	let requests = 0;
	host.responses["session.list"] = () => {
		requests++;
		return { sessions: [], nextCursor: `cursor-${requests}` };
	};
	await run("/agents sessions", host);
	assert.equal(requests, 10, "the family picker stops at its page budget");
	assert.match(host.last().text, /Too many sessions to scan/);
	assert.equal(host.pickTitles.length, 0, "no picker opens after a failed scan");
});

test("format helpers", () => {
	assert.equal(resolvePrefix("ab", ["abc", "xyz"], "thing"), "abc");
	assert.throws(() => resolvePrefix("a", ["abc", "abd"], "thing"), /matches 2 things/);
	assert.throws(() => resolvePrefix("q", ["abc"], "thing"), /No thing starts with/);
	const t = markdownTable(["A", "B"], [["1", "two"], ["three", "4"]]);
	assert.equal(t.split("\n").length, 4);
	assert.equal(t.split("\n")[0], "| A | B |");
	assert.equal(t.split("\n")[1], "| --- | --- |");
});

test("/keys list shows status without ever echoing values", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [
			{ key: "OPENROUTER_API_KEY", description: "OpenRouter", set: true, liveSet: true },
			{ key: "ANTHROPIC_API_KEY", description: "Anthropic", set: false, liveSet: false },
		],
		envFile: "/tmp/.env",
	};
	await run("/keys list", host);
	assert.match(host.last().text, /OPENROUTER_API_KEY/);
	assert.match(host.last().text, /not set/);
	assert.doesNotMatch(host.last().text, /sk-or/);
});

test("/keys set saves by default and --no-save stays session-only", async () => {
	const host = new FakeHost();
	host.responses["secrets.set"] = (p: Record<string, unknown>) => ({
		key: p.key,
		set: true,
		persisted: p.persist,
		envFile: p.persist ? "/tmp/.env" : null,
	});
	await run("/keys set openrouter_api_key sk-or-secret", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "secrets.set",
		params: { key: "OPENROUTER_API_KEY", value: "sk-or-secret", persist: true },
	});
	assert.match(host.last().text, /OPENROUTER_API_KEY set/);
	assert.doesNotMatch(host.last().text, /sk-or-secret/, "value is never echoed");
	await run("/keys set groq_api_key gsk-x --no-save", host);
	assert.deepEqual(host.calls.at(-1)!.params, { key: "GROQ_API_KEY", value: "gsk-x", persist: false });
	assert.match(host.last().text, /session only/);
});

test("/keys set prompts for the value with a masked editor", async () => {
	const host = new FakeHost();
	host.textQueue.push("sk-secret-value");
	host.responses["secrets.set"] = {
		message: "OPENAI_API_KEY set (saved to .env)",
		key: "OPENAI_API_KEY",
		persisted: true,
		envFile: ".env",
		effectiveUpdated: true,
	};
	await run("/keys set OPENAI_API_KEY", host);
	assert.equal(host.asked.at(-1)?.secret, true);
	assert.deepEqual(host.calls.at(-1), {
		method: "secrets.set",
		params: { key: "OPENAI_API_KEY", value: "sk-secret-value", persist: true },
	});
	assert.ok(host.printed.every((entry) => !entry.text.includes("sk-secret-value")));
});

test("/settings suggests the closest key on a typo", async () => {
	const host = new FakeHost();
	host.responses["config.get"] = {
		config: { model: "deepseek", prompt_cache_enabled: true },
		secrets: [],
	};
	await run("/settings prompt_cache_enabeld", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /Did you mean "prompt_cache_enabled"/);
});

test("/keys clear resolves a prefix after confirmation", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "COHERE_API_KEY", description: "Cohere", set: true, liveSet: true }],
		envFile: "/tmp/.env",
	};
	host.responses["secrets.clear"] = { key: "COHERE_API_KEY", set: false };
	host.picks.push("yes");
	await run("/keys clear cohere", host);
	assert.deepEqual(host.calls.at(-1), { method: "secrets.clear", params: { key: "COHERE_API_KEY" } });
	assert.match(host.last().text, /cleared/);
});

test("/keys clear cancel keeps the persisted key", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "COHERE_API_KEY", description: "Cohere", set: true, liveSet: true }],
		envFile: "/tmp/.env",
	};
	host.picks.push("no");
	await run("/keys clear cohere", host);
	assert.ok(!host.calls.some((call) => call.method === "secrets.clear"), "cancel never deletes");
	const confirmation = host.pickItems.at(-1);
	assert.ok(confirmation, "a confirmation dialog was shown");
	assert.equal(confirmation[0]?.label, "Cancel", "Cancel is the default choice");
	assert.equal(confirmation[0]?.value, "no");
	assert.equal(confirmation[1]?.label, "Clear");
});

test("/keys menu Set flow saves once with persist:true and never echoes the value", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "OPENAI_API_KEY", description: "OpenAI", set: false, liveSet: false }],
		envFile: "/tmp/.env",
	};
	host.responses["secrets.set"] = { key: "OPENAI_API_KEY", set: true, persisted: true, envFile: "/tmp/.env" };
	host.picks.push("OPENAI_API_KEY", "set");
	host.textQueue.push("SENTINEL-s3cr3t-value");
	await run("/keys", host);
	const sets = host.calls.filter((c) => c.method === "secrets.set");
	assert.deepEqual(sets, [{ method: "secrets.set", params: { key: "OPENAI_API_KEY", value: "SENTINEL-s3cr3t-value", persist: true } }]);
	assert.match(host.last().text, /OPENAI_API_KEY set/);
	assert.ok(!host.printed.some((p) => p.text.includes("SENTINEL")), "secret never echoed in notices");
	assert.ok(!host.pickTitles.join("\n").includes("SENTINEL"), "secret never in menus");
	assert.ok(host.asked.some((a) => a.secret === true), "value collected through a masked editor");
});

test("/keys menu Clear confirms before a single clear", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "OPENAI_API_KEY", description: "OpenAI", set: true, liveSet: true }],
		envFile: "/tmp/.env",
	};
	host.responses["secrets.clear"] = { key: "OPENAI_API_KEY" };
	host.picks.push("OPENAI_API_KEY", "clear", "yes");
	await run("/keys", host);
	assert.equal(host.calls.filter((c) => c.method === "secrets.clear").length, 1);
	assert.match(host.last().text, /OPENAI_API_KEY cleared/);
});

test("/keys menu Back and Esc persist nothing", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "OPENAI_API_KEY", description: "OpenAI", set: false, liveSet: false }],
		envFile: "/tmp/.env",
	};
	host.picks.push("OPENAI_API_KEY", "back", undefined);
	await run("/keys", host);
	assert.ok(!host.calls.some((c) => c.method === "secrets.set" || c.method === "secrets.clear"));
});

test("/keys menu merges user-added provider keys and keyless rows", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "OPENAI_API_KEY", description: "OpenAI", set: false, liveSet: false }],
		envFile: "/tmp/.env",
	};
	host.responses["providers.list"] = {
		selected: "acme",
		providers: [
			{
				name: "acme",
				kind: "named",
				selected: true,
				baseUrl: "https://api.example.com/v1",
				keySet: true,
				keylessLocal: false,
				apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
				modelsCount: 2,
			},
			{
				name: "local-vllm",
				kind: "named",
				selected: false,
				baseUrl: "http://127.0.0.1:8000/v1",
				keySet: false,
				keylessLocal: true,
				apiKeyEnv: "MACHINA_PROVIDER_LOCAL_VLLM_API_KEY",
				modelsCount: 0,
			},
		],
	};
	host.responses["secrets.set"] = (p: Record<string, unknown>) => ({ key: p.key, set: true, persisted: true, envFile: "/tmp/.env" });
	host.picks.push("MACHINA_PROVIDER_ACME_API_KEY", "set");
	host.textQueue.push("sk-acme-secret");
	await run("/keys", host);
	const rows = host.pickItems[0]!;
	// Stable order: the static catalog first, then named providers in list order.
	assert.deepEqual(rows.map((row) => row.value), [
		"OPENAI_API_KEY",
		"MACHINA_PROVIDER_ACME_API_KEY",
		"MACHINA_PROVIDER_LOCAL_VLLM_API_KEY",
	]);
	assert.equal(rows[1]!.label, "MACHINA_PROVIDER_ACME_API_KEY — set");
	assert.match(rows[1]!.description ?? "", /acme \(user-added provider\)/);
	assert.equal(rows[2]!.label, "MACHINA_PROVIDER_LOCAL_VLLM_API_KEY — no key (local endpoint)");
	// Setting the provider key flows through the same masked secrets.set path.
	assert.deepEqual(host.calls.filter((c) => c.method === "secrets.set"), [
		{ method: "secrets.set", params: { key: "MACHINA_PROVIDER_ACME_API_KEY", value: "sk-acme-secret", persist: true } },
	]);
	assert.ok(!host.printed.some((p) => p.text.includes("sk-acme-secret")), "value never echoed");
});

test("/keys keyless-local provider rows are non-editable", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = { secrets: [], envFile: "/tmp/.env" };
	host.responses["providers.list"] = {
		selected: "local-vllm",
		providers: [
			{
				name: "local-vllm",
				kind: "named",
				selected: true,
				baseUrl: "http://127.0.0.1:8000/v1",
				keySet: false,
				keylessLocal: true,
				apiKeyEnv: "MACHINA_PROVIDER_LOCAL_VLLM_API_KEY",
				modelsCount: 3,
			},
		],
	};
	host.picks.push("MACHINA_PROVIDER_LOCAL_VLLM_API_KEY", undefined);
	await run("/keys", host);
	assert.ok(!host.calls.some((c) => c.method === "secrets.set" || c.method === "secrets.clear"));
	assert.match(host.last().text, /no key is needed/);
	assert.match(host.last().text, /\/provider remove local-vllm/);
});

test("/keys list shows merged provider rows with honest statuses", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = {
		secrets: [{ key: "OPENAI_API_KEY", description: "OpenAI", set: true, liveSet: true }],
		envFile: "/tmp/.env",
	};
	host.responses["providers.list"] = {
		selected: "acme",
		providers: [
			{
				name: "acme",
				kind: "named",
				selected: true,
				baseUrl: "https://api.example.com/v1",
				keySet: false,
				keylessLocal: false,
				apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
				modelsCount: 0,
			},
		],
	};
	await run("/keys list", host);
	const text = host.last().text;
	assert.match(text, /MACHINA_PROVIDER_ACME_API_KEY/);
	assert.match(text, /not set/);
	assert.match(text, /acme \(user-added provider\)/);
	assert.match(text, /OPENAI_API_KEY/);
});

test("/keys clear resolves a provider key by prefix", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = { secrets: [], envFile: "/tmp/.env" };
	host.responses["providers.list"] = {
		selected: "openrouter",
		providers: [
			{ name: "acme", kind: "named", selected: false, keySet: true, apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY", modelsCount: 1 },
		],
	};
	host.responses["secrets.clear"] = { key: "MACHINA_PROVIDER_ACME_API_KEY", set: false };
	host.picks.push("yes");
	await run("/keys clear machina_provider_acme", host);
	assert.deepEqual(host.calls.at(-1), { method: "secrets.clear", params: { key: "MACHINA_PROVIDER_ACME_API_KEY" } });
	assert.match(host.last().text, /MACHINA_PROVIDER_ACME_API_KEY cleared/);
});

test("/keys rows follow the provider store after a removal", async () => {
	const host = new FakeHost();
	host.responses["secrets.list"] = { secrets: [], envFile: "/tmp/.env" };
	host.responses["providers.list"] = {
		selected: "openrouter",
		providers: [
			{ name: "acme", kind: "named", selected: false, keySet: true, apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY", modelsCount: 1 },
		],
	};
	const { loadKeyRows } = await import("../src/features/keys.ts");
	const before = await loadKeyRows(host);
	assert.deepEqual(before.rows.map((row) => row.key), ["MACHINA_PROVIDER_ACME_API_KEY"]);
	// After `providers.remove` the store entry is gone: the /keys row with it.
	host.responses["providers.list"] = { selected: "openrouter", providers: [] };
	const after = await loadKeyRows(host);
	assert.deepEqual(after.rows, []);
});

test("/keys expert set failure redacts the value", async () => {
	const host = new FakeHost();
	host.responses["secrets.set"] = () => {
		throw new Error("store exploded on SENTINEL-s3cr3t-value boom");
	};
	await run("/keys set OPENAI_API_KEY SENTINEL-s3cr3t-value", host);
	assert.match(host.last().text, /Could not save OPENAI_API_KEY/);
	assert.ok(!host.last().text.includes("SENTINEL"), "failure text redacts the submitted value");
	assert.match(host.last().text, /\[redacted\]/);
});

test("/models picker applies the provider carried by the chosen model row", async () => {
	const host = new FakeHost();
	host.responses["models.list"] = { provider: "openrouter", source: "none", models: [], fetchError: null };
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ model: "m", provider: "p", key: p.key, value: p.value });
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "llama3.1", provider: "ollama" };
	host.picks.push("ollama::llama3.1");
	await run("/models", host);
	assert.deepEqual(
		host.calls.filter((c) => c.method !== "providers.list").map((c) => [c.method, c.params]),
		[
			["models.list", { sessionId: SESSION.id }],
			["config.set", { key: "provider", value: "ollama", persist: true }],
			["config.set", { key: "model", value: "llama3.1", persist: true }],
			["session.setModel", { sessionId: SESSION.id, model: "llama3.1", provider: "ollama" }],
		],
	);
	// providers.list is unavailable (older gateway): the curated groups still
	// render, and the picker applies the chosen cross-provider row.
	assert.equal(host.calls[0]!.method, "providers.list");
	assert.ok(!host.pickTitles.some((title) => title.includes("Switch provider")));
	assert.match(host.last().text, /\/keys/);
});

test("/mode exposes Multi Auto and applies it without changing the session model", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
		routing: {
			mode: "single",
			modelSelection: "auto",
			autoParallel: true,
			singleModelAutoParallel: false,
		},
	};
	host.responses["config.set"] = (p: Record<string, unknown>) => ({
		model: "deepseek-v4-flash",
		provider: "deepseek",
		key: p.key,
		value: p.value,
	});
	host.picks = ["multi_auto"];

	await run("/mode", host);

	assert.equal(host.pickTitles[0], "Routing mode: Single Model");
	const rows = host.pickItems[0]!;
	assert.deepEqual(rows.map((row) => row.value), ["multi_auto", "single"]);
	assert.equal(rows[0]!.label, "Multi Auto");
	assert.equal(rows[1]!.label, "Single Model - current");
	assert.deepEqual(
		host.calls
			.filter((call) => call.method === "config.set")
			.map((call) => [call.params.key, call.params.value, call.params.persist]),
		[
			["orchestration_mode", "multi_model", true],
			["model_selection", "auto", true],
			["auto_parallel_delegation", true, true],
		],
	);
	assert.ok(!host.calls.some((call) => call.method === "session.setModel"));
	assert.match(host.last().text, /Routing: Multi Auto/);
});

test("/mode can switch to Single Model", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
		routing: {
			mode: "multi_auto",
			modelSelection: "auto",
			autoParallel: true,
			singleModelAutoParallel: false,
		},
	};
	host.responses["config.set"] = (p: Record<string, unknown>) => ({
		model: "deepseek-v4-flash",
		provider: "deepseek",
		key: p.key,
		value: p.value,
	});
	host.picks = ["single"];

	await run("/mode", host);

	assert.deepEqual(
		host.calls
			.filter((call) => call.method === "config.set")
			.map((call) => [call.params.key, call.params.value, call.params.persist]),
		[
			["orchestration_mode", "single_model", true],
			["model_selection", "auto", true],
		],
	);
	assert.ok(!host.calls.some((call) => call.method === "session.setModel"));
	assert.match(host.last().text, /Routing: Single Model/);
});

test("/models keeps one routing-mode shortcut instead of mode rows", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
		routing: {
			mode: "multi_auto",
			modelSelection: "auto",
			autoParallel: true,
			singleModelAutoParallel: false,
		},
	};
	host.responses["models.list"] = {
		provider: "deepseek",
		source: "none",
		models: [{ id: "deepseek-v4-flash" }],
		fetchError: null,
	};
	host.picks = [undefined];

	await run("/models", host);

	const rows = host.pickItems[0]!;
	assert.ok(rows.some((row) => row.value === "deepseek::deepseek-v4-flash"));
	assert.ok(rows.every((row) => !row.value.startsWith("__mode__")));
	assert.ok(rows.every((row) => row.value !== "__section__::routing"));
	assert.equal(rows.at(-1)!.value, "__routing__");
	assert.equal(rows.at(-1)!.label, "Routing mode: Multi Auto / Single Model");
});

test("/models routing shortcut opens /mode", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
		routing: {
			mode: "multi_auto",
			modelSelection: "auto",
			autoParallel: true,
			singleModelAutoParallel: false,
		},
	};
	host.responses["models.list"] = {
		provider: "deepseek",
		source: "none",
		models: [{ id: "deepseek-v4-flash" }],
		fetchError: null,
	};
	host.responses["config.set"] = (p: Record<string, unknown>) => ({
		model: "deepseek-v4-flash",
		provider: "deepseek",
		key: p.key,
		value: p.value,
	});
	host.picks = ["__routing__", "single"];

	await run("/models", host);

	assert.deepEqual(host.pickTitles, ["Models (Enter to apply)", "Routing mode: Multi Auto"]);
	assert.deepEqual(
		host.calls
			.filter((call) => call.method === "config.set")
			.map((call) => [call.params.key, call.params.value, call.params.persist]),
		[
			["orchestration_mode", "single_model", true],
			["model_selection", "auto", true],
		],
	);
	assert.match(host.last().text, /Routing: Single Model/);
});

test("bare /routing opens the routing-mode picker", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
		routing: {
			mode: "multi_auto",
			modelSelection: "auto",
			autoParallel: true,
			singleModelAutoParallel: false,
		},
	};
	host.picks = [undefined];
	await run("/mode", host);
	assert.equal(host.pickTitles[0], "Routing mode: Multi Auto");
	assert.deepEqual(host.pickItems[0]!.map((row) => row.value), ["multi_auto", "single"]);
});

test("/routing <prompt> still explains a route without switching modes", async () => {
	const host = new FakeHost();
	host.responses["model.route"] = { explanation: "planner=deepseek-v4-flash" };
	await run("/route Fix the parser", host);
	assert.deepEqual(host.calls, [
		{ method: "model.route", params: { prompt: "Fix the parser", sessionId: SESSION.id } },
	]);
	assert.equal(host.last().text, "planner=deepseek-v4-flash");
	assert.equal(host.pickTitles.length, 0);
});

test("bare /route prompts for the prompt", async () => {
	const host = new FakeHost();
	host.textQueue.push("refactor auth");
	host.responses["model.route"] = { explanation: "worker=deepseek" };
	await run("/route", host);
	assert.deepEqual(host.calls.at(-1)?.params, { prompt: "refactor auth", sessionId: SESSION.id });
});

test("/models reuses the warm provider groups without another RPC", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "deepseek",
		providers: [{ name: "deepseek", kind: "builtin", selected: true }],
	};
	host.responses["models.list"] = {
		provider: "deepseek",
		source: "models.dev",
		fetchError: null,
		models: [{ id: "deepseek-v4-flash" }],
	};
	const first = await fetchModelGroups(host, true);
	const calls = host.calls.length;
	const second = await fetchModelGroups(host, true);
	assert.equal(second, first);
	assert.equal(host.calls.length, calls, "warm picker opens without another RPC");
});

test("/models does not ask to switch when a model row names its provider", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "chatgpt" };
	host.responses["providers.list"] = {
		selected: "chatgpt",
		providers: [
			{ name: "chatgpt", kind: "builtin", selected: true },
			{ name: "deepseek", kind: "builtin", selected: false },
		],
	};
	host.responses["models.list"] = (p: Record<string, unknown>) =>
		p.provider === "deepseek"
			? { provider: "deepseek", source: "none", models: [], fetchError: null }
			: { provider: "chatgpt", source: "live", fetchError: null, models: [{ id: "gpt-6-luna" }] };
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ model: "m", provider: "p", key: p.key, value: p.value });
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "deepseek-v4-flash", provider: "deepseek" };
	host.picks.push("deepseek::deepseek-v4-flash");
	await run("/models", host);
	assert.ok(host.calls.some((c) => c.method === "session.setModel" && c.params.provider === "deepseek"));
	assert.ok(!host.pickTitles.some((title) => title.includes("Switch provider")));
});

test("/models honors the selected provider when two providers share a model id", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "openai" };
	host.responses["providers.list"] = {
		selected: "openai",
		providers: [
			{ name: "openai", kind: "builtin", selected: true },
			{ name: "chatgpt", kind: "builtin", selected: false },
		],
	};
	host.responses["models.list"] = (p: Record<string, unknown>) =>
		p.provider === "chatgpt"
			? { provider: "chatgpt", source: "live", fetchError: null, models: [{ id: "gpt-6.1-sol" }] }
			: { provider: "openai", source: "none", models: [], fetchError: null };
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ model: "m", provider: p.provider, key: p.key, value: p.value });
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "gpt-6.1-sol", provider: "openai" };
	host.picks.push("chatgpt::gpt-6.1-sol");
	await run("/models", host);
	assert.ok(!host.pickTitles.some((title) => title.includes("Switch provider")), "same-id shadow needs no confirm");
	assert.deepEqual(
		host.calls.filter((c) => c.method === "config.set").map((c) => c.params),
		[
			{ key: "provider", value: "chatgpt", persist: true },
			{ key: "model", value: "gpt-6.1-sol", persist: true },
		],
	);
	assert.ok(!host.printed.some((p) => /also exists under openai/.test(p.text)));
});

test("/models filters by query and warns when nothing matches", async () => {
	const host = new FakeHost();
	host.responses["models.list"] = { provider: "openrouter", source: "none", models: [], fetchError: null };
	await run("/models zekefake", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /No model matches "zekefake" across providers/);
	assert.ok(!host.calls.some((c) => c.method === "config.set" || c.method === "session.setModel"));
});

test("/models curated list includes subscription defaults and both OpenCode providers", () => {
	assert.ok(CURATED_MODELS.some((e) => e.provider === "openai" && e.model === "gpt-6-luna"));
	const chatgpt = CURATED_MODELS.find((e) => e.provider === "chatgpt");
	assert.equal(chatgpt?.model, "gpt-6-luna");
	assert.match(chatgpt?.description ?? "", /\/login/);
	const copilot = CURATED_MODELS.find((e) => e.provider === "copilot");
	assert.equal(copilot?.model, "gpt-6.1-sol");
	assert.match(copilot?.description ?? "", /\/login copilot/);
	const claude = CURATED_MODELS.find((e) => e.provider === "claude-code");
	assert.equal(claude?.model, "sonnet");
	assert.match(claude?.description ?? "", /\/login claude/);
	const opencode = CURATED_MODELS.find((e) => e.provider === "opencode");
	assert.equal(opencode?.model, "big-pickle");
	assert.match(opencode?.description ?? "", /OPENCODE_API_KEY/);
	const opencodeGo = CURATED_MODELS.find((e) => e.provider === "opencode-go");
	assert.equal(opencodeGo?.model, "deepseek-v4.1-flash");
	assert.match(opencodeGo?.description ?? "", /\/login opencode sign-in/);
	const kiro = CURATED_MODELS.filter((e) => e.provider === "kiro");
	assert.deepEqual(
		kiro.map((e) => e.model),
		[
			"auto",
			"claude-opus-5.5",
			"claude-sonnet-5.5",
			"claude-haiku-5.5",
			"gpt-5.6-sol",
			"gpt-5.6-terra",
			"gpt-5.6-luna",
			"kimi-k3",
			"claude-opus-5",
			"claude-sonnet-5",
			"claude-opus-4.8",
			"claude-opus-4.7",
			"claude-opus-4.6",
			"claude-sonnet-4.6",
			"claude-opus-4.5",
			"claude-sonnet-4.5",
			"claude-haiku-4.5",
			"deepseek-3.2",
			"minimax-m2.5",
			"minimax-m2.1",
			"glm-5",
			"qwen3-coder-next",
		],
	);
	assert.match(kiro.find((e) => e.model === "auto")?.description ?? "", /auto model selection/);
	assert.equal(kiro.find((e) => e.model === "gpt-5.6-sol")?.contextWindow, 986_000);
	assert.equal(kiro.find((e) => e.model === "deepseek-3.2")?.contextWindow, 164_000);
	assert.equal(kiro.find((e) => e.model === "qwen3-coder-next")?.contextWindow, 256_000);
	assert.deepEqual(filterCuratedModels("chatgpt").map((e) => e.provider), ["chatgpt"]);
	assert.deepEqual(
		[...new Set(filterCuratedModels("opencode").map((e) => e.provider))],
		["opencode-go", "opencode"],
	);
	assert.ok(filterCuratedModels("ember").some((e) => e.model === "muse-ember-1.1-free"));
	assert.ok(filterCuratedModels("kiro").every((e) => e.provider === "kiro"));
});

test("/models catalog prints the provider catalog with per-model efforts", async () => {
	const host = new FakeHost();
	host.responses["models.list"] = {
		provider: "chatgpt",
		source: "live",
		fetchError: null,
		models: [
			{ id: "gpt-6.1-sol", efforts: ["low", "medium", "high", "xhigh", "max"], contextWindow: 500000, source: "live" },
			{ id: "gpt-6-luna", efforts: ["low", "medium", "high", "xhigh", "max"], contextWindow: 272000, source: "live" },
		],
	};
	await run("/models catalog", host);
	assert.deepEqual(host.calls, [{ method: "models.list", params: { refresh: true, sessionId: SESSION.id } }]);
	const text = host.last().text;
	assert.match(text, /gpt-6\.1-sol/);
	assert.match(text, /low\/medium\/high\/xhigh\/max/);
	assert.match(text, /500K/);
	assert.match(text, /source: live/);
});

test("/models catalog reports fetch errors honestly", async () => {
	const host = new FakeHost();
	host.responses["models.list"] = {
		provider: "chatgpt",
		source: "fallback",
		fetchError: "catalog fetch returned HTTP 503",
		models: [{ id: "gpt-6.1-sol", efforts: ["low", "high"], contextWindow: 500000, source: "fallback" }],
	};
	await run("/models catalog", host);
	assert.match(host.last().text, /live fetch failed: catalog fetch returned HTTP 503/);
	assert.match(host.last().text, /source: fallback/);
});

test("/models catalog keeps the unsupported-gateway message only for METHOD_NOT_FOUND", async () => {
	const unsupported = new FakeHost();
	unsupported.responses["models.list"] = () => {
		throw new RpcError(-32601, "method not found");
	};
	await run("/models catalog", unsupported);
	assert.match(unsupported.last().text, /This gateway cannot list provider catalogs/);

	const failed = new FakeHost();
	failed.responses["models.list"] = () => {
		throw new RpcError(-32000, "catalog backend unavailable");
	};
	await run("/models catalog", failed);
	assert.match(failed.last().text, /Model catalog request failed: catalog backend unavailable/);
	assert.doesNotMatch(failed.last().text, /This gateway cannot list provider catalogs/);
});

test("/models groups catalogs per provider with the selected provider first", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "chatgpt", model: "gpt-6.1-sol" };
	host.responses["providers.list"] = {
		selected: "chatgpt",
		providers: [
			{ name: "openrouter", kind: "builtin", selected: false },
			{ name: "openai", kind: "builtin", selected: false },
			{ name: "deepseek", kind: "builtin", selected: false },
			{ name: "chatgpt", kind: "builtin", selected: true },
			{
				name: "acme",
				kind: "named",
				selected: false,
				baseUrl: "http://127.0.0.1:9000/v1",
				keySet: true,
				apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
				modelsCount: 1,
			},
		],
	};
	host.responses["models.list"] = (p: Record<string, unknown>) => {
		const provider = (p.provider as string | undefined) ?? "chatgpt";
		if (provider === "chatgpt") {
			return {
				provider: "chatgpt",
				source: "live",
				fetchError: null,
				models: [{ id: "gpt-6-luna", efforts: ["low", "high"], contextWindow: 272000, source: "live", description: "Balanced" }],
			};
		}
		if (provider === "acme") {
			return { provider: "acme", source: "cache", fetchError: null, models: [{ id: "acme-1" }] };
		}
		return { provider, source: "none", models: [], fetchError: null };
	};
	host.responses["config.set"] = (p: Record<string, unknown>) => ({ model: "m", provider: p.provider, key: p.key, value: p.value });
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "gpt-6-luna", provider: "chatgpt" };
	host.picks.push("chatgpt::gpt-6-luna");
	await run("/models", host);

	// The selected provider's section renders first, with its live rows.
	const rows = host.pickItems[0]!;
	assert.equal(rows[0]!.value, "__section__::chatgpt");
	assert.match(rows[0]!.label!, /ChatGPT subscription · current/);
	assert.equal(rows[1]!.value, "chatgpt::gpt-6-luna");
	assert.match(rows[1]!.description ?? "", /effort: low\/high/);
	assert.match(rows[1]!.description ?? "", /ctx 272K/);
	// Every other provider follows in its own section: pulled catalogs and
	// curated fallback rows both stay reachable and searchable.
	const values = rows.map((row) => row.value);
	assert.ok(values.includes("__section__::deepseek"));
	assert.ok(values.includes("deepseek::deepseek-v4-flash"));
	assert.ok(values.includes("__section__::acme"));
	assert.ok(values.includes("acme::acme-1"));
	assert.ok(values.indexOf("__section__::chatgpt") < values.indexOf("__section__::openrouter"));
	// Same-provider pick: no confirm, no switch.
	assert.ok(!host.pickTitles.some((title) => title.includes("Switch provider")));
	assert.deepEqual(
		host.calls.filter((c) => c.method === "config.set").map((c) => c.params),
		[
			{ key: "provider", value: "chatgpt", persist: true },
			{ key: "model", value: "gpt-6-luna", persist: true },
		],
	);
	// Every catalog pull carries the session identity (round-3 finding 10),
	// so the gateway resolves the pinned route rather than gw defaults.
	const pulls = host.calls.filter((call) => call.method === "models.list");
	assert.equal(pulls.length, 5);
	assert.ok(pulls.every((call) => call.params.sessionId === SESSION.id && call.params.fast === true));
	assert.deepEqual(
		pulls.map((call) => call.params.provider).sort(),
		["acme", "chatgpt", "deepseek", "openai", "openrouter"],
	);
	assert.ok(host.printed.some((p) => /Catalog: 1 model\(s\) from chatgpt \(live\)/.test(p.text)));
});

test("/models search matches provider names and model ids across groups", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "openrouter", model: "openrouter/free" };
	host.responses["providers.list"] = {
		selected: "openrouter",
		providers: [
			{ name: "openrouter", kind: "builtin", selected: true },
			{ name: "openai", kind: "builtin", selected: false },
			{ name: "deepseek", kind: "builtin", selected: false },
			{ name: "chatgpt", kind: "builtin", selected: false },
		],
	};
	host.responses["models.list"] = (p: Record<string, unknown>) => {
		const provider = (p.provider as string | undefined) ?? "openrouter";
		if (provider === "chatgpt") {
			return {
				provider: "chatgpt",
				source: "live",
				fetchError: null,
				models: [{ id: "gpt-6-luna", efforts: ["low"], contextWindow: 272000, source: "live" }],
			};
		}
		return { provider, source: "none", models: [], fetchError: null };
	};
	const grouped = await fetchModelGroups(host);
	const rows = buildModelPickerRows(grouped.groups);
	const menu = new Menu("Models", rows, {});
	// Typing a provider name narrows to that provider's models, keeping its heading.
	menu.handleInput("deepseek");
	assert.deepEqual(menu.filtered().map((row) => row.value), [
		"__section__::deepseek",
		"deepseek::deepseek-v4-flash",
	]);
	// Typing a family matches every provider's gpt rows (catalog + curated),
	// with the heading for each matching provider retained.
	for (let i = 0; i < "deepseek".length; i++) menu.handleInput("\x7f");
	menu.handleInput("gpt");
	const gpt = menu.filtered().map((row) => row.value);
	assert.ok(gpt.includes("__section__::chatgpt"));
	assert.ok(gpt.includes("chatgpt::gpt-6-luna"));
	assert.ok(gpt.includes("__section__::openai"));
	assert.ok(gpt.includes("openai::gpt-6.1-sol"));
	// The /models <query> path uses the same match across groups.
	const deepseek = filterModelGroups(grouped.groups, "deepseek");
	assert.deepEqual(deepseek.map((group) => group.provider), ["deepseek"]);
	assert.deepEqual(deepseek[0]!.entries.map((entry) => entry.model), ["deepseek-v4-flash"]);
	assert.ok(filterModelGroups(grouped.groups, "gpt").some((group) => group.provider === "chatgpt"));
});

test("legacy Hermes provider aliases collapse into the canonical hermes group", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "hermes-proxy", model: "old/model" };
	host.responses["providers.list"] = {
		selected: "hermes-proxy",
		providers: [
			{ name: "hermes", kind: "builtin", selected: false },
			{ name: "hermes-proxy", kind: "named", selected: true },
		],
	};
	host.responses["models.list"] = (p: Record<string, unknown>) => ({
		provider: p.provider,
		source: "live",
		fetchError: null,
		models: [{ id: p.provider === "hermes" ? "new/model" : "old/model" }],
	});
	const grouped = await fetchModelGroups(host);
	assert.equal(canonicalProvider("hermes-proxy"), "hermes");
	assert.equal(grouped.current, "hermes");
	assert.deepEqual(grouped.groups.map((group) => group.provider), ["hermes"]);
	assert.deepEqual(grouped.groups[0]!.entries.map((entry) => entry.model), ["new/model"]);
	assert.equal(grouped.groups[0]!.current, true);
});

test("/models tolerates CLI-shaped or malformed catalog rows without crashing", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "hermes", model: "claude-x" };
	host.responses["providers.list"] = {
		selected: "hermes",
		providers: [{ name: "hermes", kind: "builtin", selected: true }],
	};
	host.responses["models.list"] = {
		provider: "hermes",
		source: "live",
		fetchError: null,
		// The pre-fix proxy catalog used `model` instead of `id`; one row is
		// empty. Neither may produce an undefined label for the renderer.
		models: [{ model: "claude-x", description: "Hermes proxy" }, { id: "" }],
	};
	const grouped = await fetchModelGroups(host);
	const rows = buildModelPickerRows(grouped.groups);
	const modelRows = rows.filter((row) => !row.section);
	assert.deepEqual(modelRows.map((row) => row.value), ["hermes::claude-x"]);
	assert.ok(modelRows.every((row) => typeof row.label === "string" && typeof row.description === "string"));
	assert.deepEqual(
		filterModelGroups(grouped.groups, "claude").flatMap((group) => group.entries.map((entry) => entry.model)),
		["claude-x"],
	);
});

test("/provider list shows built-in and user-added providers", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "acme",
		providers: [
			{ name: "openrouter", kind: "builtin", selected: false },
			{
				name: "acme",
				kind: "named",
				selected: true,
				baseUrl: "http://127.0.0.1:9000/v1",
				keySet: true,
				keylessLocal: true,
				apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
				modelsCount: 2,
			},
		],
	};
	await run("/provider list", host);
	const text = host.last().text;
	assert.match(text, /acme \(current\)/);
	assert.match(text, /127\.0\.0\.1:9000\/v1/);
	assert.match(text, /Current model route: acme/);
});

test("/provider add collects name/URL/key and reports the pulled models", async () => {
	const host = new FakeHost();
	host.responses["providers.add"] = (p: Record<string, unknown>) => ({
		provider: p.name,
		baseUrl: p.baseUrl,
		apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
		keySet: true,
		keySaved: true,
		models: [{ id: "m1" }, { id: "m2" }],
		fetchError: null,
	});
	host.textQueue.push("acme", "http://127.0.0.1:9000/v1", "sk-secret-value");
	host.picks.push("yes");
	await run("/provider add", host);
	assert.deepEqual(host.calls, [
		{ method: "providers.add", params: { name: "acme", baseUrl: "http://127.0.0.1:9000/v1", apiKey: "sk-secret-value" } },
	]);
	assert.equal(host.asked.length, 3);
	assert.ok(host.asked.some((a) => a.secret === true), "key collected through a masked editor");
	const texts = host.printed.map((p) => p.text).join("\n");
	assert.match(texts, /2 model\(s\) pulled: m1, m2/);
	assert.match(texts, /Choose one of its models with \/models/);
	assert.ok(!texts.includes("sk-secret-value"), "key never echoed");
});

test("/provider add reports fetch failures without losing the entry", async () => {
	const host = new FakeHost();
	host.responses["providers.add"] = {
		provider: "acme",
		baseUrl: "http://127.0.0.1:9000/v1",
		apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
		keySet: false,
		keySaved: false,
		models: [],
		fetchError: "could not reach http://127.0.0.1:9000/v1 (ConnectError)",
	};
	host.textQueue.push("acme", "http://127.0.0.1:9000/v1", "");
	host.picks.push("yes");
	await run("/provider add", host);
	assert.match(host.last().text, /saved, but model fetch failed: could not reach/);
});

test("/provider add keeps the error message intact for a keyless endpoint", async () => {
	const host = new FakeHost();
	host.responses["providers.add"] = () => {
		throw new Error("could not reach http://127.0.0.1:9000/v1 (ConnectError)");
	};
	host.textQueue.push("acme", "http://127.0.0.1:9000/v1", "");
	host.picks.push("yes");
	await run("/provider add", host);
	assert.match(
		host.last().text,
		/Could not add acme: could not reach http:\/\/127\.0\.0\.1:9000\/v1 \(ConnectError\)/,
	);
	assert.ok(!host.last().text.includes("[redacted]"), "empty key must not mangle the message");
});

test("/provider add redacts a submitted key from the error message", async () => {
	const host = new FakeHost();
	host.responses["providers.add"] = () => {
		throw new Error("store rejected key sk-secret-value (bad)");
	};
	host.textQueue.push("acme", "http://127.0.0.1:9000/v1", "sk-secret-value");
	host.picks.push("yes");
	await run("/provider add", host);
	assert.match(host.last().text, /\[redacted\]/);
	assert.ok(!host.last().text.includes("sk-secret-value"), "key never echoed");
});

test("/provider remove confirms what will be deleted and reports the cleanup", async () => {
	const host = new FakeHost();
	host.current = { ...SESSION, provider: "acme", model: "acme-1" };
	host.responses["providers.list"] = {
		selected: "acme",
		providers: [
			{
				name: "acme",
				kind: "named",
				selected: true,
				baseUrl: "https://api.example.com/v1",
				keySet: true,
				apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
				modelsCount: 3,
			},
		],
	};
	host.responses["providers.remove"] = {
		provider: "acme",
		removed: true,
		selected: "openrouter",
		switchedTo: "openrouter",
		modelResetTo: "openrouter/free",
		cleanup: {
			storeEntry: true,
			apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY",
			envLineRemoved: true,
			envVarRemoved: true,
			cachedModels: 3,
			registryEntry: true,
		},
	};
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "openrouter/free", provider: "openrouter" };
	host.picks.push("yes");
	await run("/provider remove acme", host);
	// The confirm says exactly what will be deleted and that the active
	// provider falls back.
	assert.deepEqual(host.pickTitles, [
		'Remove provider "acme"? Deletes the store entry, the MACHINA_PROVIDER_ACME_API_KEY .env line, 3 cached model(s), and the registry entry. It is the active provider — falls back to openrouter.',
	]);
	assert.deepEqual(host.calls.map((c) => [c.method, c.params]), [
		["providers.list", {}],
		["providers.remove", { name: "acme" }],
		// The current session was pinned to the removed provider: re-pin it.
		["session.setModel", { sessionId: SESSION.id, provider: "openrouter", model: "openrouter/free" }],
	]);
	assert.ok(host.printed.some((p) => /Provider "acme" removed — store entry, MACHINA_PROVIDER_ACME_API_KEY line in \.env, 3 cached model\(s\), registry entry\./.test(p.text)));
	assert.match(host.last().text, /Active route fell back to openrouter \(model openrouter\/free\)/);
});

test("/provider remove reports traces that were already gone without pretending", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "openrouter",
		providers: [
			{ name: "acme", kind: "named", selected: false, keySet: false, keylessLocal: true, apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY", modelsCount: 0 },
		],
	};
	host.responses["providers.remove"] = {
		provider: "acme",
		removed: true,
		selected: "openrouter",
		switchedTo: null,
		cleanup: { storeEntry: true, apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY", envLineRemoved: false, envVarRemoved: false, cachedModels: 0, registryEntry: true },
	};
	host.picks.push("yes");
	await run("/provider remove acme", host);
	assert.ok(host.printed.some((p) => /MACHINA_PROVIDER_ACME_API_KEY \(no \.env line found\)/.test(p.text)));
	assert.ok(!host.printed.some((p) => /fell back/.test(p.text)));
});

test("/provider remove cancels cleanly when declined", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = {
		selected: "openrouter",
		providers: [
			{ name: "acme", kind: "named", selected: false, keySet: false, keylessLocal: true, apiKeyEnv: "MACHINA_PROVIDER_ACME_API_KEY", modelsCount: 0 },
		],
	};
	host.picks.push("no");
	await run("/provider remove acme", host);
	assert.ok(!host.calls.some((c) => c.method === "providers.remove"));
});

test("/provider remove works when providers.list is unavailable", async () => {
	const host = new FakeHost();
	host.responses["providers.remove"] = { provider: "acme", removed: true, selected: "openrouter", switchedTo: "openrouter" };
	host.picks.push("yes");
	await run("/provider remove acme", host);
	assert.deepEqual(host.calls.filter((c) => c.method === "providers.remove"), [
		{ method: "providers.remove", params: { name: "acme" } },
	]);
	assert.ok(host.printed.some((p) => /Provider "acme" removed; switched to openrouter\./.test(p.text)));
});

test("/provider list reads providers", async () => {
	const host = new FakeHost();
	host.responses["providers.list"] = { selected: "openrouter", providers: [{ name: "openrouter", kind: "builtin", selected: true }] };
	await run("/provider list", host);
	assert.deepEqual(host.calls, [{ method: "providers.list", params: {} }]);
	assert.match(host.last().text, /Current model route: openrouter/);
});

test("/effort routes through per-model validation with session identity", async () => {
	const host = new FakeHost();
	host.responses["models.setEffort"] = { provider: "chatgpt", model: "gpt-6-luna", effort: "max", supported: ["low", "medium", "high", "xhigh", "max"] };
	await run("/effort max", host);
	// Session identity lets the gateway validate against the session's
	// pinned route instead of the gateway defaults (round-3 finding 10).
	assert.deepEqual(host.calls, [{ method: "models.setEffort", params: { effort: "max", sessionId: SESSION.id } }]);
	assert.match(host.last().text, /supported for gpt-6-luna: low\/medium\/high\/xhigh\/max/);
});

test("legacy command names are not aliases", () => {
	assert.deepEqual(parseCommand("/compact"), { name: "compact", args: "" });
	const names = new Set(SLASH_COMMANDS.map((command) => command.name));
	for (const legacy of ["compress", "config", "routing", "quickopen", "output", "profiles", "model"]) {
		assert.ok(!names.has(legacy), legacy);
	}
});

test("/help prints a compact category index; /help <command> carries detail", async () => {
	const { helpText } = await import("../src/commands.ts");
	const { SLASH_COMMANDS } = await import("../src/features/index.ts");
	const help = stripTerminalSequences(helpText(SLASH_COMMANDS));
	assert.match(help, /^Chat$/m, "category sections are present");
	for (const command of SLASH_COMMANDS) assert.ok(help.includes(`/${command.name}`), command.name);
	for (const command of SLASH_COMMANDS) {
		assert.ok(!help.includes(command.description ?? ""), `index repeats ${command.name}'s description`);
	}
	const host = new FakeHost();
	await run("/help", host);
	assert.equal(host.last().kind, "plain");
	assert.equal(host.last().text, helpText(SLASH_COMMANDS));
	await run("/help models", host);
	assert.match(stripTerminalSequences(host.last().text), /^\/models /m);
	assert.match(host.last().text, /Pick a concrete model/);
});

test("/init scaffolds AGENTS.md", async () => {
	const host = new FakeHost();
	await run("/init", host);
	const content = host.files.get("AGENTS.md");
	assert.ok(content?.includes("# AGENTS.md"));
	assert.match(host.last().text, /AGENTS\.md/);
});

test("/review submits a review turn", async () => {
	const host = new FakeHost();
	await run("/review", host);
	assert.match(host.submitted.at(-1)!, /Review my current changes/);
	await run("/review focus on auth", host);
	assert.match(host.submitted.at(-1)!, /auth/);
});

test("/clear clears and starts a new chat", async () => {
	const host = new FakeHost();
	host.responses["session.create"] = { session: { ...SESSION, id: "99999999-0000-0000-0000-000000000000" } };
	await run("/clear", host);
	assert.equal(host.calls.at(-1)!.method, "session.create");
	assert.equal(host.current?.id, "99999999-0000-0000-0000-000000000000");
});

test("/theme switches skin and persists it", async () => {
	const { getSkin, setSkin } = await import("../src/theme.ts");
	const host = new FakeHost();
	host.responses["config.set"] = { model: "m", provider: "p", key: "theme", value: "tokyonight" };
	const before = getSkin();
	try {
		await run("/theme tokyonight", host);
		assert.equal(getSkin(), "tokyonight");
		assert.deepEqual(host.calls.at(-1)!.params, { key: "theme", value: "tokyonight", persist: true });
		assert.match(host.last().text, /Skin: tokyonight/);
		assert.equal(host.cleared, 0, "switching skin keeps the transcript");
		assert.equal(host.restyled, 1);
		await run("/theme nope", host);
		assert.match(host.last().text, /Unknown skin/);
	} finally {
		setSkin(before);
	}
});

test("/sessions <words> searches instead of ignoring the words", async () => {
	const host = new FakeHost();
	host.responses["session.search"] = {
		sessions: [{ ...SESSION, id: "session-auth", title: "Auth refactor" }],
	};
	await run("/sessions auth", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "session.search",
		params: { query: "auth", limit: 30 },
	});
	assert.equal(host.pickTitles.at(-1), 'Sessions matching "auth"');
});

test("read-only reports use non-error kinds", async () => {
	const host = new FakeHost();
	host.responses["session.list"] = { sessions: [] };
	await run("/sessions", host);
	assert.match(host.last().text, /No sessions yet/);
	assert.equal(host.last().kind, "guidance");
	host.responses["session.search"] = { sessions: [] };
	await run("/search nothing-here", host);
	assert.equal(host.last().kind, "plain");
});

test("unknown modes and keys fail as errors, not warnings", async () => {
	const modeHost = new FakeHost();
	await run("/mode bogus", modeHost);
	assert.equal(modeHost.last().kind, "error");
	assert.match(modeHost.last().text, /Unknown \/mode option/);
	assert.equal(modeHost.calls.length, 0);

	const keysHost = new FakeHost();
	await run("/keys frobnicate", keysHost);
	assert.equal(keysHost.last().kind, "error");
	assert.match(keysHost.last().text, /Unknown \/keys option/);
	assert.equal(keysHost.calls.length, 0);
});

test("/approvals renders one table and rejects bad ids as errors", async () => {
	const host = new FakeHost();
	host.responses["approvals.list"] = {
		approvals: [
			{ request_id: "abcdef12-0000", operation: "exec", target: "ls", agent_id: "harness", status: "pending" },
			{ request_id: "12345678-0000", operation: "write", target: "a.txt", agent_id: "harness", status: "pending" },
		],
	};
	await run("/approvals", host);
	assert.equal(host.printed.length, 1);
	assert.match(host.last().text, /abcdef12/);
	assert.match(host.last().text, /12345678/);
	assert.equal(host.last().kind, "plain");

	await run("/approvals allow zzzz", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /No pending approval/);

	await run("/approvals dance", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /Unknown \/approvals option/);
});

test("/approvals allow refuses empty and ambiguous ids, and binds the resolved session", async () => {
	const host = new FakeHost();
	host.responses["approvals.list"] = {
		approvals: [
			{ request_id: "aaaaaaaa-1111-4000-a000-000000000001", operation: "terminal", target: "cmd-1", agent_id: "harness", status: "pending" },
			{ request_id: "aaabbbbb-2222-4000-a000-000000000002", operation: "file.write", target: "file-2", agent_id: "harness", status: "pending" },
		],
	};
	const resolves = () => host.calls.filter((c) => c.method === "approvals.resolve");
	host.responses["approvals.resolve"] = {};

	// Empty id: open the picker, never approve the first request silently.
	await run("/approvals allow", host);
	assert.match(host.pickTitles.at(-1) ?? "", /Approve which request/);
	assert.equal(resolves().length, 0, "an unanswered picker must not approve");

	// Ambiguous prefix: list the candidates and refuse.
	await run("/approvals allow aa", host);
	assert.equal(host.last().kind, "error");
	assert.match(host.last().text, /matches 2/);
	assert.match(host.last().text, /aaaaaaaa/);
	assert.match(host.last().text, /aaabbbbb/);
	assert.equal(resolves().length, 0, "ambiguous prefix must not approve the first match");

	// Unique prefix: resolve exactly that request, bound to this session.
	await run("/approvals allow aaaaaaaa", host);
	assert.deepEqual(resolves().at(-1)!.params, {
		requestId: "aaaaaaaa-1111-4000-a000-000000000001",
		verdict: "approved",
		sessionId: SESSION.id,
	});
	assert.match(host.last().text, /Approval allowed: terminal cmd-1/);
});

test("/approvals allow picks a request when no id is given", async () => {
	const host = new FakeHost();
	host.responses["approvals.list"] = {
		approvals: [
			{ request_id: "aaaaaaaa-1111-4000-a000-000000000001", operation: "terminal", target: "cmd-1", agent_id: "harness", status: "pending" },
		],
	};
	host.responses["approvals.resolve"] = {};
	host.picks.push("aaaaaaaa-1111-4000-a000-000000000001");
	await run("/approvals allow", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "approvals.resolve",
		params: {
			requestId: "aaaaaaaa-1111-4000-a000-000000000001",
			verdict: "approved",
			sessionId: SESSION.id,
		},
	});
});

test("/growth forget reports a miss as a warning", async () => {
	const host = new FakeHost();
	host.responses["growth.forget"] = { removed: false };
	await run("/growth forget style:missing", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /No matching note/);
});

test("notices mark success, warning, and error with text cues", async () => {
	const { Notice } = await import("../src/components.ts");
	const line = (kind: "info" | "plain" | "success" | "warning" | "error") =>
		stripTerminalSequences(new Notice("hello", kind).render(40).join("\n"));
	assert.match(line("success"), /✓ hello/);
	assert.match(line("warning"), /! hello/);
	assert.match(line("error"), /✗ hello/);
	assert.doesNotMatch(line("plain"), /[✓!✗] hello/);
	assert.doesNotMatch(line("info"), /[✓!✗] hello/);
});

test("plain generated output is clean prose", async () => {
	const { Notice } = await import("../src/components.ts");
	const text = stripTerminalSequences(new Notice("generated output", "plain").render(60).join("\n"));
	assert.match(text, /generated output/);
	assert.doesNotMatch(text, /[┌┐└┘│]/);
});

const PROFILE = {
	userId: "default",
	displayName: "",
	preferences: {},
	interactionCount: 3,
	topTopics: [],
	updatedAt: null,
};

test("bare /profile view shows the current profile without switching", async () => {
	const host = new FakeHost();
	host.responses["profile.get"] = { profile: PROFILE };
	host.picks.push("view");
	await run("/profile", host);
	assert.deepEqual(host.pickTitles, ["Profile"]);
	assert.match(host.last().text, /default/);
	assert.equal(host.profileId(), "default");
	assert.equal(host.submitted.length, 0);
});

test("bare /profile new creates a slug id and switches to it", async () => {
	const host = new FakeHost();
	host.responses["profile.get"] = { profile: { ...PROFILE, userId: "work" } };
	host.picks.push("new");
	host.textQueue.push("work");
	await run("/profile", host);
	assert.deepEqual(host.calls.at(-1), { method: "profile.get", params: { userId: "work" } });
	assert.equal(host.profileId(), "work");
	assert.match(host.last().text, /Switched to profile work/);
});

test("bare /profile new rejects non-slug ids without creating", async () => {
	const host = new FakeHost();
	host.picks.push("new");
	host.textQueue.push("My Work!", undefined);
	await run("/profile", host);
	assert.match(host.printed.map((p) => p.text).join("\n"), /lowercase letters, numbers, and dashes/);
	assert.equal(host.calls.length, 0);
	assert.equal(host.profileId(), "default");
});

test("bare /profile switch changes the active profile only", async () => {
	const host = new FakeHost();
	host.responses["profile.list"] = {
		profiles: [PROFILE, { ...PROFILE, userId: "work", interactionCount: 9 }],
	};
	host.picks.push("switch", "work");
	await run("/profile", host);
	assert.equal(host.profileId(), "work");
	assert.match(host.last().text, /existing chats keep theirs/);

	const same = new FakeHost();
	same.responses["profile.list"] = { profiles: [PROFILE] };
	same.picks.push("switch", "default");
	await run("/profile", same);
	assert.equal(same.profileId(), "default");
	assert.equal(same.printed.length, 0);
});

test("/profile set writes to the current profile", async () => {
	const host = new FakeHost();
	host.currentProfile = "work";
	host.responses["profile.set"] = { profile: { ...PROFILE, userId: "work" } };
	await run("/profile theme dark", host);
	assert.deepEqual(host.calls.at(-1), {
		method: "profile.set",
		params: { userId: "work", key: "theme", value: "dark" },
	});
});

test("/profile list marks the current profile", async () => {
	const host = new FakeHost();
	host.currentProfile = "work";
	host.responses["profile.list"] = {
		profiles: [PROFILE, { ...PROFILE, userId: "work", interactionCount: 9 }],
	};
	await run("/profile list", host);
	assert.match(host.last().text, /work\s+.*yes/);
});

test("new chats carry the profile agent scope only off-default", async () => {
	const fresh = new FakeHost();
	fresh.responses["session.create"] = { session: { ...SESSION } };
	await run("/new", fresh);
	assert.deepEqual(fresh.calls.at(-1), { method: "session.create", params: { title: "" } });

	const scoped = new FakeHost();
	scoped.currentProfile = "work";
	scoped.responses["session.create"] = { session: { ...SESSION } };
	await run("/new", scoped);
	assert.deepEqual(scoped.calls.at(-1), {
		method: "session.create",
		params: { title: "", agent: "harness-work" },
	});
});

test("H02 /theme menu commit persists exactly once with success", async () => {
	const { getSkin, setSkin } = await import("../src/theme.ts");
	const host = new FakeHost();
	host.responses["config.set"] = { key: "theme", value: "dracula" };
	host.themeQueue.push("dracula");
	const before = getSkin();
	try {
		await run("/theme", host);
		assert.equal(getSkin(), "dracula");
		const sets = host.calls.filter((c) => c.method === "config.set");
		assert.deepEqual(sets, [{ method: "config.set", params: { key: "theme", value: "dracula", persist: true } }]);
		assert.match(host.last().text, /Skin: dracula/);
	} finally {
		setSkin(before);
	}
});

test("H02 /theme menu cancel restores and persists nothing", async () => {
	const { getSkin, setSkin } = await import("../src/theme.ts");
	const host = new FakeHost();
	host.themeQueue.push(undefined);
	const before = getSkin();
	setSkin("mono");
	try {
		await run("/theme", host);
		assert.equal(getSkin(), "mono", "cancel restores the original theme");
		assert.ok(!host.calls.some((c) => c.method === "config.set"), "no persistence on cancel");
	} finally {
		setSkin(before);
	}
});

test("H02 /theme save failure keeps the temporary theme with a warning", async () => {
	const { getSkin, setSkin } = await import("../src/theme.ts");
	const host = new FakeHost();
	host.responses["config.set"] = () => {
		throw new Error("database is down");
	};
	host.themeQueue.push("light");
	const before = getSkin();
	try {
		await run("/theme", host);
		assert.equal(getSkin(), "light", "chosen theme stays applied temporarily");
		assert.equal(host.calls.filter((c) => c.method === "config.set").length, 1, "persist attempted exactly once");
		assert.match(host.last().text, /applied for now/);
		assert.equal(host.last().kind, "warning", "failed save never claims saved");
	} finally {
		setSkin(before);
	}
});

test("/mcp lists real harness inventory and reports an honest empty state", async () => {
 const host = new FakeHost();
 host.responses["mcp.list"] = {servers:[]};
 host.responses["mcp.catalog"] = {entries:[]};
 await run("/mcp", host);
 assert.deepEqual(host.calls.map(call => call.method), ["mcp.list", "mcp.catalog"]);
 assert.match(host.last().text, /No MCP servers registered yet/);
 assert.equal(host.pickTitles.length, 1);
 assert.ok(SLASH_COMMANDS.some(command => command.name === "mcp"));
});

test("/mcp opens a connection picker then fetches fresh status without connecting", async () => {
 const host = new FakeHost();
 const server = {id:"docs", display_name:"Docs", state:"connected", enabled:true, transport:"stdio", server_name:"fixture", server_version:"", protocol_version:"2025-11-25", error:null};
 host.responses["mcp.list"] = {servers:[server]};
 host.responses["mcp.catalog"] = {entries:[]};
 host.responses["mcp.status"] = {server};
 host.picks.push("external:docs", "back");
 await run("/mcp", host);
 assert.ok(host.calls.some(call => call.method === "mcp.tools"));
 assert.match(host.last().text, /Docs.*connected/s);
 assert.match(host.last().text, /2025-11-25/);
 assert.doesNotMatch(host.last().text, /connected.*tools available/i);
});

test("/mcp status and list inspect without launching; cancel and malformed commands are inert", async () => {
 const host = new FakeHost();
 host.responses["mcp.status"] = {server:{id:"docs", display_name:"Docs", state:"disconnected", enabled:false, transport:"stdio", error:null}};
 await run("/mcp status docs", host);
 assert.deepEqual(host.calls, [{method:"mcp.status", params:{id:"docs"}}]);
 assert.match(host.last().text, /disabled/);
 host.responses["mcp.list"] = {servers:[{id:"docs", display_name:"Docs", state:"disconnected", enabled:false, transport:"stdio"}]};
 host.responses["mcp.catalog"] = {entries:[]};
 await run("/mcp list", host);
 assert.match(host.last().text, /Docs.*disabled/);
 await run("/mcp", host);
 assert.equal(host.calls.at(-1)!.method, "mcp.catalog");
 const count = host.calls.length;
 await run("/mcp connect docs", host);
 assert.equal(host.calls.length, count);
 assert.match(host.last().text, /Usage:/);
});

const MCP_DOCS = { id: "docs", display_name: "Docs", enabled: true, transport: "stdio", state: "disconnected", error: null };
function mcpHost(): FakeHost {
 const host = new FakeHost();
 host.responses["mcp.list"] = { servers: [MCP_DOCS] };
 host.responses["mcp.catalog"] = { entries: [] };
 host.responses["mcp.status"] = { server: MCP_DOCS };
 host.responses["mcp.preview"] = { digest: "reviewed-digest", proposal: { argv: ["node", "server.js"], cwd: "/workspace", network: [], backend: "subprocess" } };
 return host;
}
const FIRECRAWL_CATALOG = {
 id: "firecrawl",
 displayName: "Firecrawl",
 kind: "connector",
 category: "Web research",
 provider: "Firecrawl",
 description: "Search, scrape, crawl and parse the web through the hosted Firecrawl MCP server.",
 docsUrl: "https://docs.firecrawl.dev/mcp-server",
 setup: { type: "oauth", instructions: ["Authorize Firecrawl in the browser."] },
 config: {
  id: "firecrawl",
  display_name: "Firecrawl",
  transport: "streamable_http",
  endpoint: "https://mcp.firecrawl.dev/v2/mcp-oauth",
  oauth: { client_mode: "auto" },
 },
};
const COMPOSIO_CATALOG = {
 ...FIRECRAWL_CATALOG,
 id: "composio",
 displayName: "Composio",
 provider: "Composio",
 setup: { type: "oauth", instructions: ["Authorize Composio."] },
 config: {
  id: "composio", display_name: "Composio", transport: "streamable_http",
  endpoint: "https://connect.composio.dev/mcp", oauth: { client_mode: "auto" },
 },
};
const VERCEL_CATALOG = {
 ...COMPOSIO_CATALOG,
 id: "vercel",
 displayName: "Vercel",
 provider: "Vercel",
 config: {
  id: "vercel", display_name: "Vercel", transport: "streamable_http",
  endpoint: "https://mcp.vercel.com", oauth: { client_mode: "auto" },
 },
};

test("/mcp keeps configured providers and manual servers separate from the cloud catalog", async () => {
 const host = mcpHost();
 host.responses["mcp.catalog"] = { entries: [COMPOSIO_CATALOG, VERCEL_CATALOG] };
 host.picks.push("__catalog__");
 await run("/mcp", host);
 const items = host.pickItems[0]!;
 assert.ok(items.some(item => item.value === "__catalog__" && item.label === "Add cloud MCP server"), "catalog action is present");
 assert.ok(items.some(item => item.value === "__section_external__"), "External header is present");
 assert.ok(items.some(item => item.value === "external:docs"), "manual server is External");
 assert.ok(items.some(item => item.value === "__add__"));
 const catalog = host.pickItems[1]!;
 assert.ok(catalog.some(item => item.value === "setup:composio" && item.label === "Composio"), "Composio is in the catalog");
 assert.ok(catalog.some(item => item.value === "setup:vercel" && item.label === "Vercel"), "Vercel is in the catalog");
});

test("/mcp setup configures a provider without a connect button", async () => {
 const host = new FakeHost();
 host.responses["mcp.list"] = { servers: [] };
 host.responses["mcp.catalog"] = { entries: [FIRECRAWL_CATALOG] };
 host.responses["mcp.configure"] = { server: { id: "firecrawl", display_name: "Firecrawl", enabled: true, transport: "streamable_http", state: "disconnected" } };
 host.responses["mcp.preview"] = { digest: "firecrawl-digest" };
 host.responses["mcp.connect"] = { server: { id: "firecrawl", display_name: "Firecrawl", enabled: true, transport: "streamable_http", state: "connected" } };
 host.picks.push("__catalog__", "setup:firecrawl");
 await run("/mcp", host);
 assert.deepEqual(host.calls.find(call => call.method === "mcp.configure"), { method: "mcp.configure", params: { config: FIRECRAWL_CATALOG.config } });
 assert.deepEqual(host.calls.find(call => call.method === "mcp.connect"), { method: "mcp.connect", params: { id: "firecrawl", sessionId: SESSION.id, digest: "firecrawl-digest" } });
});

test("/mcp lists cached provider tools under the provider header", async () => {
 const host = mcpHost();
 const composio = { ...MCP_DOCS, id: "composio", display_name: "Composio", transport: "streamable_http", state: "connected" };
 host.responses["mcp.list"] = { servers: [composio] };
 host.responses["mcp.catalog"] = { entries: [COMPOSIO_CATALOG] };
 host.responses["mcp.tools"] = { tools: [{ name: "COMPOSIO_SEARCH_TOOLS", description: "Find tools" }], truncated: false };
 await run("/mcp", host);
 const items = host.pickItems[0]!;
 assert.ok(items.some(item => item.value === "__provider__:composio"));
 assert.ok(items.some(item => item.value === "tool:composio:COMPOSIO_SEARCH_TOOLS"));
 assert.ok(items.some(item => item.label?.startsWith("Search tools")), "tool names are provider-relative and clean");
 assert.ok(items.every(item => !item.label?.includes("needs_approval")), "policy enums stay out of labels");
 assert.ok(items.some(item => item.value === "remove:composio"));
 assert.ok(!items.some(item => /^Connect$/.test(item.label ?? "")), "no Connect action");
});

test("/mcp renders the complete cached catalog instead of stopping at 20 rows", async () => {
 const host = mcpHost();
 const vercel = { ...MCP_DOCS, id: "vercel", display_name: "Vercel", transport: "streamable_http", state: "connected" };
 host.responses["mcp.list"] = { servers: [vercel] };
 host.responses["mcp.catalog"] = { entries: [VERCEL_CATALOG] };
 host.responses["mcp.tools"] = {
  tools: Array.from({ length: 31 }, (_, index) => ({
   name: `vercel__tool_${index}`,
   description: `Tool ${index}`,
  })),
  truncated: false,
 };
 await run("/mcp", host);
 const tools = host.pickItems[0]!.filter(item => item.value?.startsWith("tool:vercel:"));
 assert.equal(tools.length, 31);
});

test("/mcp tool selection gives immediate feedback and prepares an @provider request", async () => {
 const host = mcpHost();
 const composio = { ...MCP_DOCS, id: "composio", display_name: "Composio", transport: "streamable_http", state: "connected" };
 host.responses["mcp.list"] = { servers: [composio] };
 host.responses["mcp.catalog"] = { entries: [COMPOSIO_CATALOG] };
 host.responses["mcp.tools"] = { tools: [{ name: "COMPOSIO_SEARCH_TOOLS", description: "Find tools" }], truncated: false };
 host.picks.push("tool:composio:COMPOSIO_SEARCH_TOOLS");
 await run("/mcp", host);
 assert.deepEqual(host.prefilled, ["@composio Search tools: "]);
 assert.match(host.last().text, /MCP tool selected: @composio · Search tools/);
});

test("/mcp opens immediately without launching or re-listing providers", async () => {
 const host = mcpHost();
 const composio = { ...MCP_DOCS, id: "composio", display_name: "Composio", transport: "streamable_http" };
 host.responses["mcp.list"] = { servers: [composio] };
 host.responses["mcp.catalog"] = { entries: [COMPOSIO_CATALOG] };
 host.responses["mcp.connect"] = { server: { ...composio, state: "connected" } };
 await run("/mcp", host);
 assert.equal(host.calls.some(call => call.method === "mcp.preview"), false);
 assert.equal(host.calls.some(call => call.method === "mcp.connect"), false);
 assert.equal(host.calls.some(call => call.method === "mcp.tools"), false, "a disconnected provider is not re-listed");
});

test("/mcp shows Authorize instead of Connect for an unauthenticated provider", async () => {
 const host = mcpHost();
 host.responses["mcp.list"] = { servers: [{ ...MCP_DOCS, id: "composio", display_name: "Composio", transport: "streamable_http" }] };
 host.responses["mcp.catalog"] = { entries: [COMPOSIO_CATALOG] };
 await run("/mcp", host);
 const items = host.pickItems[0]!;
 assert.ok(items.some(item => item.value === "auth:composio" && item.label === "Authorize"));
 assert.ok(!items.some(item => item.label === "Connect"));
});

test("/mcp external actions never expose Connect, Disconnect or Forget", async () => {
 const host = mcpHost();
 host.picks.push("external:docs", "back");
 await run("/mcp", host);
 const actions = host.pickItems.find(items => items.some(item => item.value === "remove" && item.label === "Remove server"))!;
 assert.deepEqual(actions.map(item => item.value), ["remove", "back"]);
 assert.ok(!actions.some(item => /connect|disconnect|forget/i.test(item.label ?? "")));
});

test("/mcp external add and cancel flows remain explicit", async () => {
 const host = mcpHost();
 host.picks.push("__add__", "stdio");
 host.textQueue.push("local-docs", "Local docs", "node", '["server.js", "with spaces"]', "", "{}");
 host.responses["mcp.configure"] = { server: { ...MCP_DOCS, id: "local-docs" } };
 host.responses["mcp.connect"] = { server: { ...MCP_DOCS, id: "local-docs", state: "connected" } };
 await run("/mcp", host);
 assert.equal(host.calls.some(call => call.method === "mcp.configure"), true);
 assert.equal(host.last().kind, "success");
});

test("/mcp cancelling an add form never saves configuration", async () => {
 const host = mcpHost();
 host.picks.push("__add__", "stdio");
 host.textQueue.push("docs", undefined);
 await run("/mcp", host);
 assert.equal(host.calls.some(call => call.method === "mcp.configure"), false);
});

test("/mcp rejected argv and credential endpoints are never configured", async () => {
 for (const transport of ["stdio", "streamable_http"]) {
  const host = mcpHost();
  host.picks.push("__add__", transport);
  host.textQueue.push("docs", "Docs", ...(transport === "stdio" ? ["node", '["ok", 42]'] : ["https://user:password@example.com/mcp"]));
  await run("/mcp", host);
  assert.equal(host.last().kind, "error");
  assert.equal(host.calls.some(call => call.method === "mcp.configure"), false);
 }
});

test("/mcp advanced configuration rejects secret values", async () => {
 const host = mcpHost();
 host.picks.push("__add__", "streamable_http", "none");
 host.textQueue.push("docs", "Docs", "https://example.com/mcp", '{"headers":{"Authorization":"secret"}}');
 await run("/mcp", host);
 assert.equal(host.last().kind, "error");
 assert.equal(host.calls.some(call => call.method === "mcp.configure"), false);
});

test("/mcp rejects invalid server IDs before saving or collecting further fields", async () => {
 for (const id of ["Docs", "docs.local", "a".repeat(65), "_docs"]) {
  const host = mcpHost();
  host.picks.push("__add__", "stdio");
  host.textQueue.push(id);
  await run("/mcp", host);
  assert.equal(host.last().kind, "error", id);
  assert.equal(host.asked.length, 1, id);
  assert.equal(host.calls.some(call => call.method === "mcp.configure"), false, id);
 }
});

// ─── A5: interactive /skills directory + legacy compatibility (spec §12.3) ──

test("without a host surface /skills list keeps the byte-identical legacy table (U07 fallback)", async () => {
	const host = new FakeHost();
	host.responses["skills.list"] = {
		skills: [
			{ name: "alpha", description: "First skill", triggers: ["one", "two", "three", "four"], version: "1.0.0", sourceType: "local", usageCount: 7, enabled: true },
			{ name: "beta", description: "Second", triggers: [], version: "2.0.0", sourceType: "builtin-ecc", usageCount: 0, enabled: false },
		],
	};
	await run("/skills list", host);
	assert.deepEqual(host.calls, [{ method: "skills.list", params: {} }]);
	assert.equal(host.last().kind, "plain");
	assert.equal(
		host.last().text,
		"Name   Uses  Triggers         Description\n─────  ────  ───────────────  ───────────\nalpha  7     one, two, three  First skill\nbeta   0     —                Second",
		"the printed table bytes are pinned",
	);
});

test("/skills learn refuses a repo link and points at the staged repo flow", async () => {
	const host = new FakeHost();
	await run("/skills learn https://github.com/acme/skills", host);
	assert.equal(host.last().kind, "warning");
	assert.match(host.last().text, /repository link/);
	assert.match(host.last().text, /stages the repo/);
	assert.equal(host.calls.length, 0, "no HTML fetch or junk skill");
});

test("/skills show keeps the legacy markdown document (U07)", async () => {
	const host = new FakeHost();
	host.responses["skills.show"] = {
		skill: { name: "alpha", description: "First skill", triggers: ["one", "two"], version: "1.0.0", sourceType: "local", usageCount: 7, enabled: true, content: "Body text." },
	};
	await run("/skills show alpha", host);
	assert.deepEqual(host.calls, [{ method: "skills.show", params: { name: "alpha" } }]);
	assert.equal(host.markdown.at(-1), "## alpha\n\nFirst skill\n\n*Triggers:* one, two\n\n---\n\nBody text.");
});

test("/skills delete keeps its confirmation and stays on skills.delete (U07)", async () => {
	const host = new FakeHost();
	host.responses["skills.delete"] = { deleted: true };
	host.picks.push(undefined); // cancel
	await run("/skills delete alpha", host);
	assert.equal(host.calls.length, 0, "cancelling deletes nothing");
	assert.match(host.last().text, /Kept the skill\./);
	host.picks.push("yes");
	await run("/skills delete alpha", host);
	assert.deepEqual(host.calls, [{ method: "skills.delete", params: { name: "alpha" } }]);
	assert.equal(host.last().kind, "success");
});

test("bare /skills opens the interactive directory when the host provides it (U01)", async () => {
	const host = new FakeHost();
	const opened: Array<string | undefined> = [];
	host.skillsSurface = { openSkillsPicker: (query) => opened.push(query) };
	await run("/skills", host);
	assert.deepEqual(opened, [undefined], "bare /skills opens the picker");
	assert.equal(host.calls.length, 0, "the interactive path issues no list RPC itself");
	await run("/skills search make me a website", host);
	assert.deepEqual(opened, [undefined, "make me a website"], "/skills search prefills the picker query");
	await run("/skills search", host);
	assert.deepEqual(opened, [undefined, "make me a website", undefined]);
});

test("/skills list opens the same interactive directory on overlay hosts (no wall of text)", async () => {
	const host = new FakeHost();
	const opened: Array<string | undefined> = [];
	host.skillsSurface = { openSkillsPicker: (query) => opened.push(query) };
	await run("/skills list", host);
	assert.deepEqual(opened, [undefined], "/skills list opens the picker");
	assert.equal(host.calls.length, 0, "no skills.list RPC is issued on the interactive path");
});

test("without a host surface the legacy table is the fallback (U07)", async () => {
	const host = new FakeHost();
	host.responses["skills.list"] = { skills: [{ name: "alpha", description: "First skill", triggers: ["one"], version: "1.0.0", sourceType: "local", usageCount: 1, enabled: true }] };
	await run("/skills", host);
	assert.deepEqual(host.calls, [{ method: "skills.list", params: {} }], "no surface: bare /skills prints the legacy table");
	assert.match(host.last().text, /alpha/);
});

test("/skills search without a surface prints the bounded deterministic table (U01 fallback)", async () => {
	const host = new FakeHost();
	host.responses["skills.search"] = {
		query: "web",
		filters: { task_family: "", capability: "", source: [], enabled: null, include_excluded: true },
		limit: 20,
		browse: true,
		candidates: [
			{
				skillId: "web-build",
				name: "web-build",
				contentRevision: "rev0000000000",
				score: 12,
				scoreComponents: { lexical: 12 },
				matchedPhrases: ["build a website"],
				matchedCapabilities: [],
				applicability: "applicable",
				reasons: [],
				workflowStages: ["implement"],
				explanation: "applicable",
				sourceType: "builtin-ecc",
				trust: "bundled",
				enabled: true,
			},
		],
		catalogRevision: "rev",
		queryDescriptorRevision: "q",
		policyRevision: "p",
		nextCursor: null,
		diagnostics: { classification: "ok", catalog_size: 1, retrieved: 1, applicable: 1, conditional: 0, excluded: 0, corrections: [], weights_applied: false },
	};
	await run("/skills search web", host);
	assert.deepEqual(host.calls, [{ method: "skills.search", params: { query: "web", filters: { include_excluded: true }, limit: 20 } }]);
	const text = host.last().text;
	assert.match(text, /web-build/);
	assert.match(text, /applicable/);

	host.responses["skills.search"] = {
		...host.responses["skills.search"] as Record<string, unknown>,
		candidates: [],
		nextCursor: null,
		diagnostics: { classification: "no_lexical_evidence", catalog_size: 1, retrieved: 0, applicable: 0, conditional: 0, excluded: 0, corrections: [], weights_applied: false },
	};
	await run("/skills search zzz", host);
	assert.match(host.last().text, /No skills match "zzz" \(no lexical evidence for "zzz"\)\./);
});
