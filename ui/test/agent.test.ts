import assert from "node:assert/strict";
import { test } from "node:test";
import { agentCommand } from "../src/features/agent.ts";
import type { FeatureHost } from "../src/features/types.ts";

function host(overrides: Record<string, (params: Record<string, unknown>) => unknown> = {}) {
	const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	const printed: string[] = [];
	const switched: string[] = [];
	const value: FeatureHost = {
		request: async <T>(method: string, params: Record<string, unknown> = {}) => {
			calls.push({ method, params });
			const handler = overrides[method];
			if (handler) return handler(params) as T;
			throw new Error(`unexpected request ${method}`);
		},
		print: (text: string) => { printed.push(text); },
		switchTo: (session: { id: string }) => { switched.push(session.id); },
	} as unknown as FeatureHost;
	return { host: value, calls, printed, switched };
}

const status = {
	profile: {
		key: "default",
		name: "Maki",
		persona: "",
		autonomyMode: "auto-safe",
		sharedMemory: true,
		paused: false,
	},
	sessionId: "session-1",
	pendingApprovals: 2,
	grants: [],
	coreMemoryCount: 3,
	daemon: { running: false, intervalSeconds: 300, lastTick: null, lastError: "" },
};

test("/agent handoff grants only the current Harness session and starts Maki", async () => {
	const id = "c450f984-11fe-4bc4-bbaa-b64b2159356a";
	const h = host({
		"resident.project.handoff": () => ({ grantId: "handoff-grant", turnId: "maki-turn" }),
	});
	h.host.session = () => ({ id, title: "Existing project" } as ReturnType<FeatureHost["session"]>);
	await agentCommand.run("handoff 45 finish the tests", h.host);
	assert.deepEqual(h.calls, [{
		method: "resident.project.handoff",
		params: { sessionId: id, minutes: 45, goal: "finish the tests" },
	}]);
	assert.match(h.printed[0] ?? "", /Maki accepted/);
});

test("/agent goal resume reports the actual result and lists usable IDs", async () => {
	const id = "c450f984-11fe-4bc4-bbaa-b64b2159356a";
	const h = host({
		"resident.goal.list": () => ({ goals: [{ id, title: "Draft notes", status: "paused" }] }),
		"resident.goal.set": () => ({ changed: false }),
	});
	await agentCommand.run("goal list", h.host);
	assert.ok(h.printed[0]?.includes(id));
	await agentCommand.run(`goal resume ${id}`, h.host);
	assert.deepEqual(h.calls[1]?.params, { goalId: id, status: "active" });
	assert.match(h.printed[1] ?? "", /Goal not found/);
});

test("/agent status prints the resident profile", async () => {
	const h = host({ "resident.status": () => status });

	await agentCommand.run("status", h.host);

	assert.match(h.printed.join("\n"), /Resident: Maki/);
	assert.match(h.printed.join("\n"), /Autonomy: auto-safe/);
	assert.match(h.printed.join("\n"), /Session: session-1/);
	assert.match(h.printed.join("\n"), /Pending approvals: 2/);
});

test("/agent first run saves confirmed profile details without echoing the email", async () => {
	const h = host({
		"resident.profile.setup": params => ({
			operatorName: params.operatorName ?? null,
			hasContactEmail: Boolean(params.contactEmail),
		}),
	});
	const answers = ["Example User", "incomplete", "fixture@example.com"];
	h.host.askText = async () => answers.shift();
	h.host.pick = async (_title, items) => items.find(item => item.value === "yes");
	await agentCommand.run("", h.host);
	assert.deepEqual(h.calls, [
		{ method: "resident.profile.setup", params: {} },
		{
			method: "resident.profile.setup",
			params: { operatorName: "Example User", contactEmail: "fixture@example.com" },
		},
	]);
	assert.doesNotMatch(h.printed.join("\n"), /fixture@example.com/);
});

test("/agent setup leaves the saved profile alone when confirmation is cancelled", async () => {
	const h = host({
		"resident.profile.setup": () => ({ operatorName: "First Name", hasContactEmail: true }),
	});
	h.host.askText = async options => options.secret ? "" : "New Name";
	h.host.pick = async () => undefined;
	await agentCommand.run("setup", h.host);
	assert.deepEqual(h.calls, [{ method: "resident.profile.setup", params: {} }]);
});

test("/agent remember writes a pinned core fact", async () => {
	const h = host({
		"resident.memory.set": (params) => ({ entry: { key: params.key, value: params.value } }),
	});

	await agentCommand.run("remember name=Kiarad", h.host);

	assert.deepEqual(h.calls[0]?.params, {
		key: "name",
		value: "Kiarad",
		category: "fact",
		source: "user",
		pinned: true,
	});
	assert.match(h.printed.join("\n"), /Remembered: name/);
});

test("/agent autonomy updates the mode", async () => {
	const h = host({
		"resident.profile.set": (params) => ({ profile: { autonomyMode: params.autonomyMode } }),
	});

	await agentCommand.run("autonomy full", h.host);

	assert.deepEqual(h.calls[0]?.params, { autonomyMode: "full" });
	assert.match(h.printed.join("\n"), /Resident autonomy: full/);
});

test("/agent grant parses duration, operations, and budget", async () => {
	const h = host({
		"resident.grant.create": () => ({
			grant: { id: "grant-uuid", scope: { operations: ["send_email"] } },
		}),
	});

	await agentCommand.run("grant 60 send_email --max 5", h.host);

	assert.deepEqual(h.calls[0]?.params, {
		operations: ["send_email"],
		sessions: undefined,
		targets: undefined,
		maxActions: 5,
		hours: 1,
		reason: "created from /agent",
	});
	assert.match(h.printed.join("\n"), /Grant grant-u/);
});

test("/agent grant forwards explicit worker coverage and its exact connector target", async () => {
	const h = host({
		"resident.grant.create": () => ({ grant: { id: "grant-uuid", scope: {} } }),
	});
	const session = "de086f2b-ad4b-476e-b4ff-ce90745b7cd1";
	const target = "mcp:mail__archive@614b2b023223c5e49f33045b";
	await agentCommand.run(`grant 60 tool.mcp_call --sessions ${session} --targets ${target} --workers`, h.host);
	assert.deepEqual(h.calls[0]?.params, {
		operations: ["tool.mcp_call"],
		sessions: [session],
		targets: [target],
		includeWorkers: true,
		maxActions: undefined,
		hours: 1,
		reason: "created from /agent",
	});
});

test("/agent open resumes the resident session", async () => {
	const h = host({
		"resident.status": () => status,
		"session.resume": () => ({ session: { id: "session-1" }, history: [] }),
	});

	await agentCommand.run("open", h.host);

	assert.equal(h.switched[0], "session-1");
	assert.match(h.printed.join("\n"), /Opened the resident chat/);
});

test("/agent approve resolves with the session binding", async () => {
	const h = host({ "resident.approval.resolve": () => ({ approval: {} }) });

	await agentCommand.run("approve req-1 session-1", h.host);

	assert.deepEqual(h.calls[0]?.params, {
		requestId: "req-1",
		sessionId: "session-1",
		verdict: "approved",
	});
	assert.match(h.printed.join("\n"), /req-1 approved/);
});

test("/agent start and stop control the autonomous daemon", async () => {
	const h = host({
		"resident.start": () => ({ daemon: { running: true, intervalSeconds: 300 } }),
		"resident.stop": () => ({ stopped: true }),
	});

	await agentCommand.run("start", h.host);
	await agentCommand.run("stop", h.host);

	assert.deepEqual(h.calls.map((call) => call.method), ["resident.start", "resident.stop"]);
	assert.match(h.printed.join("\n"), /Maki is running every 300s/);
	assert.match(h.printed.join("\n"), /Maki is paused/);
});

test("/agent goal add creates a durable goal", async () => {
	const h = host({
		"resident.goal.create": (params) => ({ goal: { id: "goal-1", title: params.title } }),
	});

	await agentCommand.run("goal add ship the thing", h.host);

	assert.deepEqual(h.calls[0]?.params, { title: "ship the thing" });
	assert.match(h.printed.join("\n"), /Goal goal-1: ship the thing/);
});

test("/agent rejects an unknown option", async () => {
	const h = host();
	await assert.rejects(() => agentCommand.run("nonsense", h.host), /Unknown \/agent option/);
});


test("/agent rsi lists learned rules and batches", async () => {
	const h = host({
		"resident.rsi.list": () => ({
			rules: [{ id: "11111111-1111", rule: "short emails", category: "style", confidence: 0.8, status: "active", version: 2, approvedBy: "user" }],
		}),
		"resident.rsi.review": () => ({ created: [] }),
		"resident.batch.list": () => ({
			batches: [{ id: "22222222-2222", goal: "inbox triage", status: "running", total: 10, done: 4, failed: 0, createdAt: null }],
		}),
	});

	await agentCommand.run("rsi", h.host);
	await agentCommand.run("rsi review", h.host);
	await agentCommand.run("batches", h.host);

	const text = h.printed.join("\n");
	assert.match(text, /short emails/);
	assert.match(text, /inbox triage/);
	assert.match(text, /No new rules proposed/);
	assert.match(text, /4\/10/);
});
