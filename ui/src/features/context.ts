// Context commands: context (show what the agent remembers) and compact.

import { keyValues, markdownTable, when } from "../format.ts";
import type { CompressResult, ContextResult } from "../protocol.ts";
import { requireSession, type Command } from "./types.ts";

export const contextCommands: Command[] = [
	{
		name: "context",
		description: "Show what the agent remembers in this session",
		argumentHint: "[count]",
		async run(args, host) {
			const current = requireSession(host);
			const raw = args.trim();
			const limit = raw ? Number.parseInt(raw, 10) : 15;
			if (raw && (!Number.isFinite(limit) || limit < 1 || limit > 100)) {
				host.print("Usage: /context [count] — count is 1-100 (default 15).", "warning");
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
		aliases: ["compress"],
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
