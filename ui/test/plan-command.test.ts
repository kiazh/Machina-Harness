import assert from "node:assert/strict";
import { test } from "node:test";
import { planCommand } from "../src/features/plan.ts";
import type { FeatureHost } from "../src/features/types.ts";

function host(
	overrides: Record<string, (params: Record<string, unknown>) => unknown>,
	options: { session?: boolean } = {},
) {
	const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	const printed: string[] = [];
	const submitted: string[] = [];
	const prefilled: string[] = [];
	const value: FeatureHost = {
		request: async <T>(method: string, params: Record<string, unknown> = {}) => {
			calls.push({ method, params });
			const handler = overrides[method];
			if (handler) return handler(params) as T;
			throw new Error(`unexpected request ${method}`);
		},
		print: (text: string) => { printed.push(text); },
		submitTurn: async (text: string) => { submitted.push(text); },
		prefillInput: (text: string) => { prefilled.push(text); },
		session: () => (options.session === false ? undefined : ({ id: "session-1" } as never)),
	} as unknown as FeatureHost;
	return { host: value, calls, printed, submitted, prefilled };
}

const change = {
	change_id: "plan-work-graph",
	title: "Plan work graph",
	summary: "A plan.",
	status: "approved",
	workspace_root: "/tmp/workspace",
	task_count: 2,
	done_count: 0,
	running_count: 0,
	tasks: [
		{
			id: "task-1",
			task_key: "add-the-plan",
			title: "Add the plan",
			status: "pending",
			dependencies_done: true,
		},
		{
			id: "task-2",
			task_key: "verify-the-plan",
			title: "Verify the plan",
			status: "pending",
			dependencies_done: false,
			blocked_by: ["Add the plan"],
		},
	],
};

test("/plan starts a guided planning turn when this chat has no plan", async () => {
	const h = host({ "plan.list": () => ({ changes: [] }) });
	await planCommand.run("", h.host);
	assert.deepEqual(h.calls[0], { method: "plan.list", params: { sessionId: "session-1" } });
	assert.match(h.submitted[0] ?? "", /Interview me one question at a time/);
});

test("/plan list passes the chat scope and shows only this chat's plans", async () => {
	const h = host({ "plan.list": () => ({ changes: [change] }) });
	await planCommand.run("list", h.host);
	assert.deepEqual(h.calls[0], { method: "plan.list", params: { sessionId: "session-1" } });
	const text = h.printed.join("\n");
	assert.match(text, /plan-work-graph/);
	assert.match(text, /0\/2/);
});

test("/plan show defaults to the only plan in this chat", async () => {
	const h = host({
		"plan.list": () => ({ changes: [change] }),
		"plan.detail": () => ({
			change: {
				...change,
				proposal: "# Plan work graph\n\n## Why\nDurable work.",
				specs: [{ capability: "planning", text: "The harness SHALL plan." }],
			},
		}),
	});
	await planCommand.run("show", h.host);
	assert.equal(h.calls[1]?.method, "plan.detail");
	assert.deepEqual(h.calls[1]?.params, {
		changeId: "plan-work-graph",
		sessionId: "session-1",
	});
	const text = h.printed.join("\n");
	assert.match(text, /Durable work/);
	assert.match(text, /spec: planning/);
	assert.match(text, /\[add-the-plan\]/);
});

test("/plan show with an explicit id can inspect a legacy plan", async () => {
	const h = host({
		"plan.detail": () => ({ change }),
	});
	await planCommand.run("show plan-work-graph", h.host);
	assert.deepEqual(h.calls[0], {
		method: "plan.detail",
		params: { changeId: "plan-work-graph" },
	});
});

test("/plan start picks the first ready task and pre-fills its prompt", async () => {
	const h = host({
		"plan.list": () => ({ changes: [change] }),
		"plan.detail": () => ({ change }),
		"plan.task.start": () => ({ change, prompt: "Do the task" }),
	});
	await planCommand.run("start", h.host);
	assert.deepEqual(h.calls.at(-1), {
		method: "plan.task.start",
		params: { taskId: "task-1" },
	});
	assert.deepEqual(h.prefilled, ["Do the task"]);
});

test("/plan done refuses to close a task without evidence", async () => {
	const h = host({});
	await planCommand.run("done task-1", h.host);
	assert.equal(h.calls.length, 0);
	assert.match(h.printed.join("\n"), /evidence/);
});

test("/plan with a request revises the existing plan in the same change", async () => {
	const h = host({ "plan.list": () => ({ changes: [change] }) });
	await planCommand.run("drop the parser rewrite", h.host);
	assert.match(h.submitted[0] ?? "", /Keep the same change_id \(plan-work-graph\)/);
});
