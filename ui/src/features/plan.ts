// /plan — the terminal surface for the durable plan graph.
//
// Plans are authored by the agent through plan_write and shown in Work. This
// command keeps the same review/execute/archive loop available from the TUI.

import { splitSub } from "../commands.ts";
import type { Command, FeatureHost } from "./types.ts";
import { confirm } from "./types.ts";

interface PlanTask {
	id: string;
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
	specs?: Array<{ capability: string; text: string }>;
	pr_url?: string;
}

const HELP = [
	"list — active plans and task progress",
	"show <changeId> [workspaceRoot] — proposal, specs, and tasks",
	"approve <changeId> — approve a draft before any task starts",
	"start <taskId> — prepare a task prompt for the current chat",
	"done <taskId> <evidence...> — close a reviewed task",
	"cancel <taskId> — mark a task cancelled and keep it for retry",
	"retry <taskId> — reset a stopped/blocked task to pending",
	"archive <changeId> — apply deltas and move the change to archive",
	"publish <changeId> [issues|pr] — confirmed GitHub publication",
	"clear [finished|all] — remove plan rows from Work (files stay)",
	"sync — re-index active OpenSpec changes from disk",
].join("\n");

function taskLine(task: PlanTask, index: number): string {
	const bits = [`${index + 1}.`, task.status.padEnd(9), task.title];
	if (task.blocked_by?.length) bits.push(`blocked by ${task.blocked_by.join(", ")}`);
	if (task.agent && task.agent !== "harness") bits.push(`agent ${task.agent}`);
	if (task.verify_command) bits.push(`verify ${task.verify_command}`);
	if (task.issue_url) bits.push(task.issue_url);
	bits.push(`[${task.id}]`);
	return bits.join("  ");
}

async function detail(
	host: FeatureHost,
	changeId: string,
	workspaceRoot?: string,
): Promise<PlanChange> {
	const result = await host.request<{ change: PlanChange }>("plan.detail", {
		changeId,
		...(workspaceRoot ? { workspaceRoot } : {}),
	});
	return result.change;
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
			...(change.specs ?? []).map(
				(spec) =>
					`--- spec: ${spec.capability} ---\n${spec.text.trim()}\n`,
			),
			"Tasks:",
			...(change.tasks ?? []).map((task, index) => `  ${taskLine(task, index)}`),
		]
			.filter(Boolean)
			.join("\n"),
		"plain",
	);
}

export const planCommand: Command = {
	name: "plan",
	description: "OpenSpec plans: list, inspect, approve, run, archive, publish",
	getArgumentCompletions: () => [
		...["list", "show", "approve", "start", "done", "cancel", "retry", "archive", "publish", "clear", "sync"].map(
			(value) => ({ value, label: value, description: HELP.split("\n").find((line) => line.startsWith(value)) ?? value }),
		),
	],
	async run(args, host) {
		const [sub, rest] = splitSub(args);
		switch (sub) {
			case "":
			case "list": {
				const result = await host.request<{ changes: PlanChange[] }>("plan.list");
				if (!result.changes.length) {
					host.print("No active plans. Ask the harness to plan a change.", "plain");
					return;
				}
				host.print(
					result.changes
						.map(
							(change) =>
								`${change.change_id}  ${change.status.padEnd(8)}  ${change.done_count}/${change.task_count}  ${change.title}\n  ${change.workspace_root}`,
						)
						.join("\n"),
					"plain",
				);
				return;
			}
			case "show": {
				const [changeId, workspaceRoot] = rest.split(/\s+/).filter(Boolean);
				if (!changeId) {
					host.print("Usage: /plan show <changeId> [workspaceRoot]", "plain");
					return;
				}
				printDetail(await detail(host, changeId, workspaceRoot), host);
				return;
			}
			case "approve": {
				const [changeId, workspaceRoot] = rest.split(/\s+/).filter(Boolean);
				if (!changeId) {
					host.print("Usage: /plan approve <changeId>", "plain");
					return;
				}
				const result = await host.request<{ change: PlanChange }>("plan.approve", {
					changeId,
					...(workspaceRoot ? { workspaceRoot } : {}),
				});
				host.print(`Approved ${result.change.change_id}.`, "success");
				return;
			}
			case "start": {
				const taskId = rest.trim();
				if (!taskId) {
					host.print("Usage: /plan start <taskId>", "plain");
					return;
				}
				const result = await host.request<{ change: PlanChange; prompt: string }>("plan.task.start", {
					taskId,
				});
				if (host.prefillInput) {
					host.prefillInput(result.prompt);
					host.print("Task prompt ready in the composer. Send it to start the turn.", "success");
				} else {
					host.print(result.prompt, "plain");
				}
				printDetail(result.change, host);
				return;
			}
			case "done": {
				const [taskId] = rest.split(/\s+/).filter(Boolean);
				const proof = rest.slice(rest.indexOf(taskId) + taskId.length).trim();
				if (!taskId || !proof) {
					host.print("Usage: /plan done <taskId> <evidence...>", "plain");
					return;
				}
				const result = await host.request<{ change: PlanChange }>("plan.task.done", {
					taskId,
					evidence: proof,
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
				host.print("Task marked cancelled. Cancel any active turn separately.", "success");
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
				const [changeId, workspaceRoot] = rest.split(/\s+/).filter(Boolean);
				if (!changeId) {
					host.print("Usage: /plan archive <changeId>", "plain");
					return;
				}
				if (!await confirm(host, `Archive ${changeId} and apply its delta specs?`, "Archive")) return;
				const result = await host.request<{ path: string; applied: string[] }>("plan.archive", {
					changeId,
					confirm: true,
					...(workspaceRoot ? { workspaceRoot } : {}),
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
			default:
				host.print("Plan commands:\n" + HELP, "plain");
		}
	},
};
