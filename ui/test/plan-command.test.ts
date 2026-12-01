import assert from "node:assert/strict";
import { test } from "node:test";
import { planCommand } from "../src/features/plan.ts";
import type { FeatureHost } from "../src/features/types.ts";

function host(overrides: Record<string, (params: Record<string, unknown>) => unknown>) {
	const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	const printed: string[] = [];
	const value: FeatureHost = {
		request: async <T>(method: string, params: Record<string, unknown> = {}) => {
			calls.push({ method, params });
			const handler = overrides[method];
			if (handler) return handler(params) as T;
			throw new Error(`unexpected request ${method}`);
		},
		print: (text: string) => { printed.push(text); },
	} as unknown as FeatureHost;
	return { host: value, calls, printed };
}

const change = {
	change_id: "plan-work-graph",
	title: "Plan work graph",
	summary: "A plan.",
	status: "approved",
	workspace_root: "/tmp/workspace",
	task_count: 1,
	done_count: 0,
	running_count: 0,
	tasks: [
		{
			id: "task-1",
			title: "Add the plan",
			status: "pending",
			dependencies_done: true,
		},
	],
};

test("/plan list shows status and the workspace", async () => {
	const h = host({ "plan.list": () => ({ changes: [change] }) });
	await planCommand.run("list", h.host);
	const text = h.printed.join("\n");
	assert.match(text, /plan-work-graph/);
	assert.match(text, /approved/);
	assert.match(text, /\/tmp\/workspace/);
});

test("/plan show prints proposal, spec, and task IDs", async () => {
	const h = host({
		"plan.detail": () => ({
			change: {
				...change,
				proposal: "# Plan work graph\n\n## Why\nDurable work.",
				specs: [{ capability: "planning", text: "The harness SHALL plan." }],
			},
		}),
	});
	await planCommand.run("show plan-work-graph /tmp/workspace", h.host);
	assert.deepEqual(h.calls[0], {
		method: "plan.detail",
		params: { changeId: "plan-work-graph", workspaceRoot: "/tmp/workspace" },
	});
	const text = h.printed.join("\n");
	assert.match(text, /Durable work/);
	assert.match(text, /spec: planning/);
	assert.match(text, /\[task-1\]/);
});

test("/plan done refuses to close a task without evidence", async () => {
	const h = host({});
	await planCommand.run("done task-1", h.host);
	assert.equal(h.calls.length, 0);
	assert.match(h.printed.join("\n"), /evidence/);
});

test("/plan sync reindexes and reports the count", async () => {
	const h = host({ "plan.sync": () => ({ changes: [change, { ...change, change_id: "two" }] }) });
	await planCommand.run("sync", h.host);
	assert.equal(h.calls[0]?.method, "plan.sync");
	assert.match(h.printed.join("\n"), /Indexed 2 plan/);
});
