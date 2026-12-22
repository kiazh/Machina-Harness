// Context commands: context (show what the agent remembers) and compact.

import { keyValues, markdownTable, when } from "../format.ts";
import type { CompressResult, ContextResult } from "../protocol.ts";
import { requireSession, type Command } from "./types.ts";

function cleanupCounts(value: unknown): Record<string, number> {
	if (!value || typeof value !== "object") return {};
	return Object.fromEntries(
		Object.entries(value as Record<string, unknown>)
			.filter((entry): entry is [string, number] => typeof entry[1] === "number"),
	);
}

export const contextCommands: Command[] = [
	{
		name: "context",
		description: "Show what the agent remembers; clean up cold context",
		argumentHint: "[count|cleanup]",
		getArgumentCompletions(prefix) {
			const typed = prefix.trim().toLowerCase();
			if (/\s/.test(typed)) return null;
			return "cleanup".startsWith(typed)
				? [{ value: "cleanup", label: "cleanup", description: "Prune cold non-summary context and archive rows now" }]
				: null;
		},
		async run(args, host) {
			const current = requireSession(host);
			const raw = args.trim();
			if (["cleanup", "clean", "prune"].includes(raw.toLowerCase())) {
				const result = await host.request<{ removed?: Record<string, unknown>; expired?: Record<string, unknown> }>("context.cleanup");
				const counts = cleanupCounts(result.removed ?? result.expired);
				const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
				if (!total) {
					host.print("Nothing to clean: no cold context or archive rows past retention.", "plain");
					return;
				}
				const detail = Object.entries(counts).filter(([, count]) => count > 0).map(([table, count]) => `${table} ${count}`).join(", ");
				host.print(`Cleaned up ${total} cold context row(s): ${detail}. Summaries, documents and Maki's session were preserved.`, "success");
				return;
			}
			const limit = raw ? Number.parseInt(raw, 10) : 15;
			if (raw && (!Number.isFinite(limit) || limit < 1 || limit > 100)) {
				host.print("Usage: /context [count|cleanup] — count is 1-100; cleanup prunes cold rows.", "warning");
				return;
			}
			const ctx = await host.request<ContextResult>("context.get", { sessionId: current.id, limit });
			const header = keyValues([
				["Tokens", `${ctx.totalTokens.toLocaleString("en-US")} / ${ctx.budget.toLocaleString("en-US")} budget`],
				["Goal", ctx.goal],
			]);
			const rows = ctx.chunks.map((c) => [c.type, String(c.tokens), when(c.createdAt), c.preview]);
			host.print(
				rows.length
					? `${header}\n\n${markdownTable(["Type", "Tokens", "When", "Preview"], rows, 60)}`
					: `${header}\n\nNo context yet. Send a message; /context will then show what the agent remembers.`,
				"guidance",
			);
		},
	},
	{
		name: "compact",
		description: "Summarize older context to free up tokens",
		async run(_args, host) {
			const current = requireSession(host);
			host.print("Compacting context…", "plain");
			const r = await host.request<CompressResult>("context.compress", { sessionId: current.id });
			if (!r.compressed) host.print("Nothing to compress yet.", "plain");
			else
				host.print(
					`Compressed ${r.originalCount} chunks into ${r.newCount}: ${r.originalTokens} → ${r.compressedTokens} tokens (${r.method}).`,
					"success",
				);
		},
	},
];
