// Installed plugin discovery: /plugins.

import { splitSub } from "../commands.ts";
import { markdownTable } from "../format.ts";
import { options, rejectChoice, type Command } from "./types.ts";
import type { PluginsResult } from "../protocol.ts";

export const pluginsCommand: Command = {
	name: "plugins",
	description: "List installed plugins and their declared capabilities",
	argumentHint: "[list]",
	getArgumentCompletions: options([["list", "Installed plugins"]]),
	async run(args, host) {
		const [sub] = splitSub(args);
		if (sub && sub !== "list") {
			rejectChoice(host, "plugins", sub, ["list"], "/plugins [list]");
			return;
		}
		const { directory, plugins } = await host.request<PluginsResult>("platform.plugins", {});
		if (!plugins.length) {
			host.print(
				`No plugins installed.\nAdd a directory with plugin.json under ${directory}, then restart.`,
				"plain",
			);
			return;
		}
		host.print(
			markdownTable(
				["ID", "Version", "Capabilities", "Description"],
				plugins.map((plugin) => [
					plugin.id,
					plugin.version,
					plugin.capabilities.join(", ") || "none",
					plugin.description || "—",
				]),
				36,
			),
			"plain",
		);
		host.print(
			"Plugins run out of process and receive only their declared capabilities. Ask the agent to call plugin_call with a plugin id and tool; every call is approval-gated.",
			"plain",
		);
	},
};
