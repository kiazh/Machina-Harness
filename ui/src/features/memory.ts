// Memory commands: interactive menu, list, search, add, edit, forget, share, pending, approve, reject, stats.

import { keyValues, resolvePrefix, shortId, markdownTable } from "../format.ts";
import type { MemoryInfo, PendingMemoryInfo } from "../protocol.ts";
import { splitSub } from "../commands.ts";
import { options, rejectChoice, requireArgs, requireSession, type Command, type FeatureHost } from "./types.ts";

const MEMORY_CATEGORIES = ["preference", "decision", "fact", "event", "transient"];

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * True for a complete UUID (canonical, braced, or URN form — the same shapes
 * the gateway's `_uuid` parser accepts). Complete IDs bypass the bounded
 * newest-N lookup window and go straight to the ownership-checked backend
 * call; anything shorter stays a bounded prefix lookup.
 */
export function isFullUuid(target: string): boolean {
	let value = target.trim().toLowerCase();
	if (value.startsWith("urn:uuid:")) value = value.slice("urn:uuid:".length);
	if (value.startsWith("{") && value.endsWith("}")) value = value.slice(1, -1);
	return UUID_RE.test(value);
}

/** Scope disclosure appended to bounded-lookup misses. */
export function scopedMiss(error: unknown, window: string): Error {
	const reason = error instanceof Error ? error.message : String(error);
	return new Error(`${reason} Abbreviated IDs are matched against the ${window} — paste the full ID to reach older ones.`);
}

function memoryTable(memories: MemoryInfo[], withScore = false): string {
	const headers = withScore ? ["ID", "Category", "Score", "Content"] : ["ID", "Category", "Imp.", "Content"];
	return markdownTable(
		headers,
		memories.map((m) => [
			shortId(m.id),
			m.category,
			withScore ? (m.score ?? 0).toFixed(3) : m.importance.toFixed(2),
			m.content,
		]),
		70,
	);
}

async function resolvePending(host: FeatureHost, idOrPrefix: string): Promise<string> {
	// Complete IDs bypass the bounded pending window: memory.approve/reject
	// resolve ownership/existence themselves and report NOT_FOUND otherwise.
	if (isFullUuid(idOrPrefix)) return idOrPrefix.trim();
	const { pending } = await host.request<{ pending: PendingMemoryInfo[] }>("memory.pending", { limit: 500 });
	try {
		return resolvePrefix(idOrPrefix, pending.map((p) => p.id), "pending memory");
	} catch (error) {
		throw scopedMiss(error, "newest 500 pending memories");
	}
}

export const memoryCommand: Command = {
	name: "memory",
	description: "Memory menu: browse, edit, add, forget, clean up, plus pending and learned notes",
	argumentHint: "[menu|list|search|add|edit|forget|share|pending|approve|reject|stats|cleanup]",
	getArgumentCompletions: options([
		["menu", "Open the interactive memory manager"],
		["list", "Recent memories [category]"],
		["search", "Find relevant memories <query>"],
		["add", "Remember something [category:] <text>"],
		["edit", "Edit a memory <id> [text]"],
		["forget", "Delete a memory <id>"],
		["share", "Send a memory to an agent <id> <agent>"],
		["pending", "Memories waiting for approval"],
		["approve", "Approve <id|all>"],
		["reject", "Reject <id|all>"],
		["stats", "Counts by status"],
		["cleanup", "Clean duplicate, stale-weak and over-cap memories"],
	]),
	async run(args, host) {
		const parsed = splitSub(args);
		let sub = parsed[0];
		const rest = parsed[1];
		if (!sub || sub === "menu" || sub === "open") {
			if (host.openMemory) {
				host.openMemory();
				return;
			}
			if (sub) host.print("The memory menu is unavailable in this host; showing the memory list.", "warning");
			sub = "list";
		}
		switch (sub) {
			case "list": {
				const category = rest && MEMORY_CATEGORIES.includes(rest.toLowerCase()) ? rest.toLowerCase() : undefined;
				const { memories, total } = await host.request<{ memories: MemoryInfo[]; total: number }>("memory.list", {
					sessionId: host.session()?.id,
					category,
					limit: 20,
				});
				host.print(memories.length ? `${memoryTable(memories)}\n\n${total} memories in total.` : "No memories yet.", "plain");
				return;
			}
			case "search": {
				let query = rest.trim();
				if (!query) {
					const answer = await host.askText({
						title: "Search memory",
						description: "Find durable facts, preferences, and decisions.",
						placeholder: "deployment target",
					});
					if (answer === undefined) return;
					query = answer.trim();
				}
				query = requireArgs(query, "/memory search <query>");
				const { results } = await host.request<{ results: MemoryInfo[] }>("memory.search", { sessionId: host.session()?.id, query, limit: 10 });
				host.print(results.length ? memoryTable(results, true) : `Nothing found for "${query}".`, "plain");
				return;
			}
			case "add": {
				let text = rest.trim();
				if (!text) {
					const answer = await host.askText({
						title: "Remember something",
						description: "Stored as long-term memory. Prefix with fact:, preference:, or decision:.",
						placeholder: "decision: deploy from main only",
						maxLength: 4000,
					});
					if (answer === undefined) return;
					text = answer.trim();
				}
				text = requireArgs(text, "/memory add [category:] <text>");
				let category = "fact";
				const match = /^(\w+):\s*(.+)$/s.exec(text);
				if (match && MEMORY_CATEGORIES.includes(match[1]!.toLowerCase())) {
					category = match[1]!.toLowerCase();
					text = match[2]!;
				}
				const response = await host.request<{
					status?: string;
					memory?: MemoryInfo;
					pending?: PendingMemoryInfo;
				}>("memory.add", {
					content: text,
					category,
					sessionId: host.session()?.id,
				});
				if (response.status === "pending" && response.pending) {
					// H07: an approval-queued write is not stored — never claim
					// it was remembered from the pending id.
					const pending = response.pending;
					host.print(
						`Pending approval (${pending.category}, ${shortId(pending.id)}). Review with /memory pending, then /memory approve ${shortId(pending.id)}.`,
						"warning",
					);
					return;
				}
				const memory = response.memory;
				if (!memory) throw new Error("memory.add did not return a stored memory.");
				host.print(`Remembered (${memory.category}, ${shortId(memory.id)}).`, "success");
				return;
			}
			case "edit": {
				const trimmed = rest.trim();
				const cut = trimmed.search(/\s/);
				const target = cut === -1 ? trimmed : trimmed.slice(0, cut);
				const supplied = cut === -1 ? "" : trimmed.slice(cut + 1).trim();
				const lookup = requireArgs(target, "/memory edit <id> [text]");
				let id: string;
				let currentContent = supplied;
				if (isFullUuid(lookup)) {
					id = lookup.trim();
				} else {
					const { memories } = await host.request<{ memories: MemoryInfo[] }>("memory.list", { sessionId: host.session()?.id, limit: 500 });
					try {
						id = resolvePrefix(lookup, memories.map((m) => m.id), "memory");
					} catch (error) {
						throw scopedMiss(error, "newest 500 memories");
					}
					const existing = memories.find((m) => m.id === id);
					if (!currentContent && existing) currentContent = existing.content;
				}
				if (!currentContent && host.askText) {
					const answer = await host.askText({
						title: "Edit memory",
						description: "Secrets are redacted; saving updates recall for the next turn.",
						initial: "",
						maxLength: 5000,
					});
					if (answer === undefined) return;
					currentContent = answer.trim();
				}
				currentContent = requireArgs(currentContent, "/memory edit <id> <text>");
				const { memory } = await host.request<{ memory: MemoryInfo }>("memory.update", {
					sessionId: host.session()?.id,
					id,
					content: currentContent,
				});
				host.print(`Updated memory ${shortId(memory?.id ?? id)}.`, "success");
				return;
			}
			case "forget": {
				const target = requireArgs(rest, "/memory forget <id>");
				// Complete IDs bypass the newest-500 window: memory.forget
				// ownership-checks against the session's agent and reports
				// NOT_FOUND for foreign or missing IDs.
				if (isFullUuid(target)) {
					const id = target.trim();
					await host.request("memory.forget", { sessionId: host.session()?.id, id });
					host.print(`Forgot memory ${shortId(id)}.`, "success");
					return;
				}
				const { memories } = await host.request<{ memories: MemoryInfo[] }>("memory.list", { sessionId: host.session()?.id, limit: 500 });
				let id: string;
				try {
					id = resolvePrefix(target, memories.map((m) => m.id), "memory");
				} catch (error) {
					throw scopedMiss(error, "newest 500 memories");
				}
				await host.request("memory.forget", { sessionId: host.session()?.id, id });
				host.print(`Forgot memory ${shortId(id)}.`, "success");
				return;
			}
			case "share": {
				const parts = rest.trim().split(/\s+/);
				if (parts.length !== 2 || !parts[0] || !parts[1]) {
					throw new Error("Usage: /memory share <id> <agent>");
				}
				const session = requireSession(host);
				// Complete IDs bypass the newest-500 window: memory.share
				// delivers through the recipient's identity gate and reports
				// NOT_FOUND for foreign or missing IDs.
				let id: string;
				if (isFullUuid(parts[0]!)) {
					id = parts[0]!.trim();
				} else {
					const { memories } = await host.request<{ memories: MemoryInfo[] }>("memory.list", {
						sessionId: session.id,
						limit: 500,
					});
					try {
						id = resolvePrefix(parts[0]!, memories.map((memory) => memory.id), "memory");
					} catch (error) {
						throw scopedMiss(error, "newest 500 memories");
					}
				}
				const { status } = await host.request<{ status: string }>("memory.share", {
					sessionId: session.id,
					id,
					recipientAgent: parts[1],
				});
				host.print(`Memory delivery ${status} for ${parts[1]}.`, "success");
				return;
			}
			case "pending": {
				const { pending } = await host.request<{ pending: PendingMemoryInfo[] }>("memory.pending", { limit: 50 });
				host.print(
					pending.length
						? markdownTable(
								["ID", "Category", "Redacted", "Content"],
								pending.map((p) => [shortId(p.id), p.category, p.redactions.join(", ") || "—", p.content]),
								70,
							)
						: "No memories waiting for approval.",
					"plain",
				);
				return;
			}
			case "approve":
			case "reject": {
				const target = requireArgs(rest, `/memory ${sub} <id|all>`);
				if (target.toLowerCase() === "all") {
					const { count } = await host.request<{ count: number }>(sub === "approve" ? "memory.approveAll" : "memory.rejectAll");
					host.print(`${sub === "approve" ? "Approved" : "Rejected"} ${count} pending memories.`, "success");
					return;
				}
				const id = await resolvePending(host, target);
				await host.request(sub === "approve" ? "memory.approve" : "memory.reject", { id });
				host.print(`${sub === "approve" ? "Approved" : "Rejected"} ${shortId(id)}.`, "success");
				return;
			}
			case "cleanup":
			case "clean": {
				const scope = rest.trim().toLowerCase();
				if (scope && scope !== "all") throw new Error("Usage: /memory cleanup [all]");
				// Default scopes to this session's agent; "all" cleans every agent.
				const params: Record<string, unknown> = scope === "all" ? {} : host.session()?.id ? { sessionId: host.session()!.id } : {};
				const result = await host.request<{
					removed?: Record<string, unknown>;
					duplicates?: number;
					stale?: number;
					over_cap?: number;
				}>("memory.cleanup", params);
				const counts = result.removed ?? result;
				const duplicate = Number(counts.duplicates ?? 0);
				const stale = Number(counts.stale ?? 0);
				const overCap = Number(counts.over_cap ?? 0);
				const total = duplicate + stale + overCap;
				host.print(
					total
						? `Memory cleanup removed ${total} row(s): ${duplicate} duplicate, ${stale} stale, ${overCap} over cap. Maki's self-model, projects and learned notes were preserved.`
						: "Memory is already tidy: no duplicate, stale-weak or over-cap rows were found.",
					total ? "success" : "plain",
				);
				return;
			}
			case "stats": {
				const { approval, total } = await host.request<{ approval: Record<string, number>; total: number }>("memory.stats");
				host.print(
					keyValues([
						["Stored", total],
						["Pending", approval.pending ?? 0],
						["Approved", approval.approved ?? 0],
						["Rejected", approval.rejected ?? 0],
					]),
					"plain",
				);
				return;
			}
			default:
				rejectChoice(
					host,
					"memory",
					sub,
					["list", "search", "add", "forget", "share", "pending", "approve", "reject", "stats"],
					"/memory [list|search|add|forget|share|pending|approve|reject|stats]",
				);
				return;
		}
	},
};
