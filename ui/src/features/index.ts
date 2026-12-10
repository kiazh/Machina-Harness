// Re-exports all feature commands and maintains the same public API.

import type { SlashCommand } from "@earendil-works/pi-tui";
import { helpText, type ParsedCommand } from "../commands.ts";
import type { SessionResult } from "../protocol.ts";
import { codexCommands } from "./codex.ts";
import { sessionCommands } from "./sessions.ts";
import { memoryCommand } from "./memory.ts";
import { growthCommand } from "./growth.ts";
import { skillsCommand } from "./skills.ts";
import { agentsCommand, delegateCommand } from "./agents.ts";
import { authCommand } from "./auth.ts";
import { jobsCommand } from "./jobs.ts";
import { planCommand } from "./plan.ts";
import { keysCommand } from "./keys.ts";
import { approvalsCommand, grantsCommand, permissionCommand } from "./mode.ts";
import { modelsCommand } from "./models.ts";
import { modeCommand, routeCommand } from "./routing.ts";
import { hostCommand } from "./host.ts";
import { mcpCommand } from "./mcp.ts";
import { pluginsCommand } from "./plugins.ts";
import { interopCommand } from "./interop.ts";
import { harnessesCommand } from "./harnesses.ts";
import { outputCommand } from "./output.ts";
import { settingsCommands } from "./settings.ts";
import { themeCommand } from "./theme.ts";
import { musicCommand } from "./music.ts";
import { contextCommands } from "./context.ts";
import { workspaceCommands } from "./workspace.ts";
import type { AskTextOptions, AskTextResult, Command, FamilySession, FeatureHost, NoticeKind } from "./types.ts";

export type { AskTextOptions, AskTextResult, Command, FamilySession, FeatureHost, NoticeKind };
export type { WorkspaceHost } from "./types.ts";

const appCommands: Command[] = [
	{
		name: "activity",
		argumentHint: "[list]",
		description: "Open the live status tab; use /activity list for actions",
		async run(args, host) {
			if (!args.trim() && host.openStatus) host.openStatus();
			else await host.inspectActivity?.();
		},
	},
	{
		name: "rsi",
		argumentHint: "[versions]",
		description: "Review self-improvement proposals; /rsi versions to roll back",
		async run(args, host) {
			const section = args.trim().toLowerCase() === "versions" ? "versions" : "rsi";
			if (host.openRsi) host.openRsi(section);
			else host.openStatus?.();
		},
	},
	{
		name: "changes",
		description: "Review what each prompt in this chat changed, with review runs",
		async run(_args, host) {
			host.openChanges?.();
		},
	},
	{
		name: "clear",
		description: "Clear the terminal and start a new chat",
		async run(_args, host) {
			host.clear();
			if (host.newSession) {
				host.newSession();
				return;
			}
			const agent = host.sessionAgent();
			const { session } = await host.request<SessionResult>(
				"session.create",
				agent ? { agent } : {},
			);
			host.switchTo(session, []);
		},
	},
	{
		name: "exit",
		aliases: ["quit"],
		description: "Quit Machina",
		async run(_args, host) {
			await host.exit();
		},
	},
];

const helpCommand: Command = {
	name: "help",
	argumentHint: "[command]",
	description: "List commands by category, or show one command's usage and description",
	async run(args, host) {
		host.print(helpText(COMMANDS, args), "plain");
	},
};

const COMMANDS: Command[] = [
	helpCommand,
	...sessionCommands,
	...codexCommands,
	...contextCommands,
	memoryCommand,
	growthCommand,
	skillsCommand,
	agentsCommand,
	delegateCommand,
	authCommand,
	jobsCommand,
	planCommand,
	keysCommand,
	permissionCommand,
	approvalsCommand,
	grantsCommand,
	modeCommand,
	routeCommand,
	modelsCommand,
	themeCommand,
	musicCommand,
	outputCommand,
	hostCommand,
	mcpCommand,
	pluginsCommand,
	interopCommand,
	harnessesCommand,
	...settingsCommands,
	...workspaceCommands,
	...appCommands,
];

/** All commands offered by editor autocomplete and the grouped help catalog. */
export const SLASH_COMMANDS: SlashCommand[] = COMMANDS;

/** Run a parsed slash command. Errors are reported through the host. */
export async function runCommand({ name, args }: ParsedCommand, host: FeatureHost): Promise<void> {
	const command = COMMANDS.find((c) => c.name === name || c.aliases?.includes(name));
	if (!command) {
		host.print(`Unknown command /${name}. Type /help for the list.`, "warning");
		return;
	}
	try {
		await command.run(args, host);
	} catch (error) {
		host.print(error instanceof Error ? error.message : String(error), "error");
	}
}
