// /plan — one guided planning conversation per chat.
//
// The agent authors the OpenSpec change through plan_write; this command starts
// the interview, shows the chat's own plan, and keeps approval/execution in the
// terminal. Plain-language replies revise the plan without another subcommand.

import { closestName, splitSub } from "../commands.ts";
import type { Command, FeatureHost } from "./types.ts";
import { confirm } from "./types.ts";

interface PlanTask {
	id: string;
	task_key?: string;
	title: string;
	status: string;
	agent?: string;
	verify_command?: string;
	acceptance?: string[];
	blocked_by?: string[];
	dependencies_done?: boolean;
	worker_status?: string;
	worker_response?: string;
	issue_url?: string;
}

interface PlanChange {
	change_id: string;
	title: string;
	summary: string;
	status: string;
	workspace_root: string;
	task_count: number;
	done_count: number;
	running_count: number;
	tasks?: PlanTask[];
	proposal?: string;
	design?: string;
	specs?: Array<{ capability: string; text: string }>;
	pr_url?: string;
}

const HELP = [
	"list — plans in this chat",
	"show [changeId] — proposal, specs, and tasks",
	"approve [changeId] — approve the draft before work starts",
	"start [task] — queue a task through the resident worker",
	"done <task> <evidence...> — close a reviewed task",
	"cancel <task> — stop a running/queued task and keep it for retry",
	"retry <task> — reset a stopped/blocked task to pending",
	"archive [changeId] — apply delta specs and archive",
	"publish <changeId> [issues|pr] — confirmed GitHub publication",
	"clear [finished|all] — remove plan rows from Work (files stay)",
	"sync — re-index active OpenSpec changes from disk",
].join("\n");

const GUIDED = [
	"Plan this with me in OpenSpec. Do not edit code or implement anything in this turn.",
	"Interview me one question at a time about the goal, the behavior I expect,",
	"constraints, and how we will verify it. Ask only what you still need.",
	"Then write ONE draft change with plan_write: proposal, delta specs, and",
	"ordered vertical tasks. Don't start the tasks.",
	"Summarize it in a few lines and tell me to reply with changes or /plan approve.",
	"When I ask for changes, update the same change with plan_write and keep its change_id.",
].join("\n");

function chatSessionId(host: FeatureHost): string | undefined {
	return host.session()?.id;
}

async function listPlans(host: FeatureHost): Promise<PlanChange[]> {
	const sessionId = chatSessionId(host);
	if (!sessionId) return [];
	const result = await host.request<{ changes: PlanChange[] }>("plan.list", { sessionId });
	return result.changes;
}

async function detail(
	host: FeatureHost,
	changeId: string,
	scoped = true,
): Promise<PlanChange> {
	const sessionId = scoped ? chatSessionId(host) : undefined;
	const result = await host.request<{ change: PlanChange }>("plan.detail", {
		changeId,
		...(sessionId ? { sessionId } : {}),
	});
	return result.change;
}

function taskLine(task: PlanTask, index: number): string {
	const key = task.task_key || String(index + 1);
	const bits = [`${index + 1}.`, task.status.padEnd(9), task.title];
	if (task.blocked_by?.length) bits.push(`blocked by ${task.blocked_by.join(", ")}`);
	if (task.agent && task.agent !== "harness") bits.push(`agent ${task.agent}`);
	if (task.verify_command) bits.push(`verify ${task.verify_command}`);
	if (task.issue_url) bits.push(task.issue_url);
	bits.push(`[${key}]`);
	return bits.join("  ");
}

function printList(changes: PlanChange[], host: FeatureHost): void {
	host.print(
		changes
			.map(
				(change) =>
					`${change.change_id}  ${change.status.padEnd(8)}  ${change.done_count}/${change.task_count}  ${change.title}`,
			)
			.join("\n"),
		"plain",
	);
}

function printSummary(change: PlanChange, host: FeatureHost): void {
	host.print(
		[
			`${change.title}  [${change.status}]`,
			`  change: openspec/changes/${change.change_id}`,
			`  progress: ${change.done_count}/${change.task_count}`,
			change.pr_url ? `  pull request: ${change.pr_url}` : "",
			"",
			"Tasks:",
			...(change.tasks ?? []).map((task, index) => `  ${taskLine(task, index)}`),
		]
			.filter(Boolean)
			.join("\n"),
		"plain",
	);
}

function printDetail(change: PlanChange, host: FeatureHost): void {
	host.print(
		[
			`${change.title}  [${change.status}]`,
			`  workspace: ${change.workspace_root}`,
			`  change: openspec/changes/${change.change_id}`,
			`  progress: ${change.done_count}/${change.task_count}`,
			change.pr_url ? `  pull request: ${change.pr_url}` : "",
			"",
			(change.proposal ?? "").trim(),
			"",
			(change.design ?? "").trim(),
			"",
			...(change.specs ?? []).map(
				(spec) => `--- spec: ${spec.capability} ---\n${spec.text.trim()}\n`,
			),
			"Tasks:",
			...(change.tasks ?? []).map((task, index) => `  ${taskLine(task, index)}`),
		]
			.filter(Boolean)
			.join("\n"),
		"plain",
	);
}

async function choosePlan(host: FeatureHost, changeId?: string): Promise<PlanChange | undefined> {
	// An explicit id can inspect a legacy or another workspace's plan; the
	// implicit path is always the current chat.
	if (changeId) return detail(host, changeId, false);
	const changes = await listPlans(host);
	if (!changes.length) {
		host.print("No plan in this chat. Run /plan to start one.", "plain");
		return undefined;
	}
	if (changes.length > 1) {
		printList(changes, host);
		host.print("Use /plan show <changeId> to pick one.", "plain");
		return undefined;
	}
	return detail(host, changes[0].change_id);
}

function resolveTask(change: PlanChange, token: string): PlanTask | undefined {
	const tasks = change.tasks ?? [];
	const index = Number(token);
	if (Number.isInteger(index) && index >= 1 && index <= tasks.length) {
		return tasks[index - 1];
	}
	return tasks.find((task) => task.id === token || task.task_key === token);
}

function pendingTask(change: PlanChange): PlanTask | undefined {
	return (change.tasks ?? []).find(
		(task) => task.status === "pending" && task.dependencies_done !== false,
	);
}

function printTaskChoices(change: PlanChange, host: FeatureHost): void {
	host.print(
		[
			`${change.title}  [${change.status}]`,
			"",
			...(change.tasks ?? []).map((task, index) => `  ${taskLine(task, index)}`),
		].join("\n"),
		"plain",
	);
}

async function startPlanning(host: FeatureHost, seed = ""): Promise<void> {
	const text = seed ? `${GUIDED}\n\nWhat I want to plan: ${seed}` : GUIDED;
	await host.submitTurn(text);
	host.print(
		seed ? "Planning started from your request." : "Planning started. Answer the questions in the chat.",
		"guidance",
	);
}

async function revisePlan(host: FeatureHost, change: PlanChange, request: string): Promise<void> {
	await host.submitTurn(
		[
			`Revise the current OpenSpec plan in this chat. Keep the same change_id (${change.change_id}) and update it with plan_write.`,
			`My changes: ${request}`,
		].join("\n\n"),
	);
	host.print("Revision sent.", "guidance");
}

const PLAN_OPTIONS = [
	"list",
	"show",
	"approve",
	"start",
	"done",
	"cancel",
	"retry",
	"archive",
	"publish",
	"clear",
	"sync",
];

export const planCommand: Command = {
	name: "plan",
	argumentHint: `[${PLAN_OPTIONS.join("|")}]`,
	description: "Plan this chat with OpenSpec",
	getArgumentCompletions: () => [
		...PLAN_OPTIONS.map((value) => ({
			value,
			label: value,
			description:
				HELP.split("\n").find((line) => line.startsWith(value)) ?? value,
		})),
	],
	async run(args, host) {
		const raw = args.trim();
		const [sub, rest] = splitSub(args);
		switch (sub) {
			case "": {
				const changes = await listPlans(host);
				if (!changes.length) {
					await startPlanning(host);
					return;
				}
				if (changes.length > 1) {
					printList(changes, host);
					host.print("Use /plan show <changeId> to pick one.", "plain");
					return;
				}
				const change = await detail(host, changes[0].change_id);
				printSummary(change, host);
				host.print(
					change.status === "draft"
						? "Reply with any changes, or /plan approve when it looks right."
						: change.status === "done"
							? "All tasks are done. /plan archive when the result is verified."
							: "Reply with changes, or /plan start to run the next task.",
					"plain",
				);
				return;
			}
			case "list": {
				const changes = await listPlans(host);
				if (!changes.length) {
					host.print("No plan in this chat. Run /plan to start one.", "plain");
					return;
				}
				printList(changes, host);
				return;
			}
			case "show": {
				const change = await choosePlan(host, rest.trim() || undefined);
				if (change) printDetail(change, host);
				return;
			}
			case "approve": {
				const explicit = rest.trim();
				const change = await choosePlan(host, explicit || undefined);
				if (!change) return;
				const sessionId = explicit ? undefined : chatSessionId(host);
				const result = await host.request<{ change: PlanChange }>("plan.approve", {
					changeId: change.change_id,
					...(sessionId ? { sessionId } : {}),
				});
				host.print(`Approved ${result.change.change_id}. /plan start runs the next task.`, "success");
				return;
			}
			case "start": {
				const change = await choosePlan(host);
				if (!change) return;
				const token = rest.trim();
				const task = token ? resolveTask(change, token) : pendingTask(change);
				if (!task) {
					if (token) host.print(`No task matches "${token}".`, "warning");
					else host.print("No ready task. Approve the plan first, or close its blockers.", "plain");
					printTaskChoices(change, host);
					return;
				}
				if (task.status === "done" || task.status === "cancelled") {
					host.print(`Task ${task.title} is already ${task.status}.`, "warning");
					return;
				}
				if (task.dependencies_done === false) {
					host.print(`Blocked by ${task.blocked_by?.join(", ") || "an earlier task"}.`, "warning");
					return;
				}
				const result = await host.request<{ change: PlanChange; prompt?: string }>(
					"plan.task.start",
					{ taskId: task.id },
				);
				if (result.prompt) {
					if (host.prefillInput) {
						host.prefillInput(result.prompt);
						host.print("Task prompt ready in the composer. Send it to start the turn.", "success");
					} else {
						host.print(result.prompt, "plain");
					}
				} else {
					host.print(`Queued task in ${result.change.change_id}.`, "success");
				}
				printSummary(result.change, host);
				return;
			}
			case "done": {
				const match = rest.match(/^(\S+)\s+([\s\S]+)$/);
				if (!match) {
					host.print("Usage: /plan done <task> <evidence...>", "plain");
					return;
				}
				const [, token, proof] = match;
				const change = await choosePlan(host);
				if (!change) return;
				const task = resolveTask(change, token);
				if (!task) {
					host.print(`No task matches "${token}".`, "warning");
					printTaskChoices(change, host);
					return;
				}
				const result = await host.request<{ change: PlanChange }>("plan.task.done", {
					taskId: task.id,
					evidence: proof.trim(),
				});
				host.print(`Closed task in ${result.change.change_id}.`, "success");
				return;
			}
			case "cancel": {
				const taskId = rest.trim();
				if (!taskId) {
					host.print("Usage: /plan cancel <taskId>", "plain");
					return;
				}
				await host.request("plan.task.cancel", { taskId });
				host.print("Task stopped. Use /plan retry to try again.", "success");
				return;
			}
			case "retry": {
				const taskId = rest.trim();
				if (!taskId) {
					host.print("Usage: /plan retry <taskId>", "plain");
					return;
				}
				await host.request("plan.task.retry", { taskId });
				host.print("Task reset to pending.", "success");
				return;
			}
			case "archive": {
				const explicit = rest.trim();
				const change = await choosePlan(host, explicit || undefined);
				if (!change) return;
				if (!await confirm(host, `Archive ${change.change_id} and apply its delta specs?`, "Archive")) return;
				const sessionId = explicit ? undefined : chatSessionId(host);
				const result = await host.request<{ path: string; applied: string[] }>("plan.archive", {
					changeId: change.change_id,
					confirm: true,
					...(sessionId ? { sessionId } : {}),
				});
				host.print(`Archived to ${result.path} (${result.applied.join(", ") || "no specs"}).`, "success");
				return;
			}
			case "publish": {
				const [changeId, target = "issues", workspaceRoot] = rest.split(/\s+/).filter(Boolean);
				if (!changeId) {
					host.print("Usage: /plan publish <changeId> [issues|pr] [workspaceRoot]", "plain");
					return;
				}
				if (!await confirm(host, `Publish ${target} for ${changeId}?`, "Publish")) return;
				const result = await host.request<{
					target: string;
					url?: string;
					published?: Array<{ url: string }>;
				}>("plan.publish", {
					changeId,
					target,
					confirm: true,
					...(workspaceRoot ? { workspaceRoot } : {}),
				});
				const published = (result.published ?? []).map((item) => item.url).join("\n");
				host.print(result.url ?? (published || "Published."), "success");
				return;
			}
			case "clear": {
				const scope = rest.trim() || "finished";
				if (!["finished", "all"].includes(scope)) {
					host.print("Usage: /plan clear [finished|all]", "plain");
					return;
				}
				if (!await confirm(host, `Clear ${scope} plans from Work? Files stay on disk.`, "Clear")) return;
				const result = await host.request<{ cleared: number }>("plan.clear", {
					scope,
					confirm: true,
				});
				host.print(`Cleared ${result.cleared} plan(s) from Work.`, "success");
				return;
			}
			case "sync": {
				const result = await host.request<{ changes: PlanChange[] }>("plan.sync");
				host.print(`Indexed ${result.changes.length} plan(s).`, "success");
				return;
			}
			default: {
				const planOptions = PLAN_OPTIONS;
				const suggestion = raw.includes(" ") ? undefined : closestName(raw, planOptions);
				if (suggestion && suggestion !== raw.toLowerCase()) {
					host.print(
						`Unknown /plan option "${raw}". Did you mean /plan ${suggestion}? Type /plan help for usage.`,
						"warning",
					);
					return;
				}
				const changes = await listPlans(host);
				if (!changes.length) {
					await startPlanning(host, raw);
					return;
				}
				if (changes.length > 1) {
					printList(changes, host);
					host.print("Use /plan show <changeId> to pick one before revising.", "plain");
					return;
				}
				await revisePlan(host, changes[0], raw);
				return;
			}
		}
	},
};
