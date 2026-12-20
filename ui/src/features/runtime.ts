// Runtime lifecycle commands: in-terminal reload and restart.

import type { Command } from "./types.ts";

export const runtimeCommands: Command[] = [
	{
		name: "reload",
		description: "Reload config, skills, providers, and MCP connections in place",
		async run(args, host) {
			const extra = args.trim();
			if (extra && extra.toLowerCase() !== "all") {
				host.print(
					"Usage: /reload — refreshes config/.env, provider caches, skills, MCP connections, and plugin hooks in place.",
					"warning",
				);
				return;
			}
			if (!host.reloadRuntime) {
				host.print("Live reload is unavailable in this host.", "warning");
				return;
			}
			await host.reloadRuntime();
		},
	},
	{
		name: "restart",
		description: "Restart the Python gateway in place and reconnect (session kept)",
		argumentHint: "[reason]",
		async run(args, host) {
			if (!host.restartRuntime) {
				host.print("In-terminal restart is unavailable in this host.", "warning");
				return;
			}
			const reason = args.trim() || "user requested";
			await host.restartRuntime(reason);
		},
	},
];
