// Re-exports all feature commands and maintains the same public API.

import type { SlashCommand } from "@earendil-works/pi-tui";
import { aliasesFor, closestName, commandDetail, findCommand, helpText, type ParsedCommand } from "../commands.ts";
import type { SessionResult } from "../protocol.ts";
import { codexCommands } from "./codex.ts";
import { sessionCommands } from "./sessions.ts";
import { memoryCommand } from "./memory.ts";
import { growthCommand } from "./growth.ts";
import { skillsCommand } from "./skills.ts";
import { agentCommand } from "./agent.ts";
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
import { fleetCommand } from "./fleet.ts";
import { outputCommand } from "./output.ts";
import { settingsCommands } from "./settings.ts";
import { themeCommand } from "./theme.ts";
import { musicCommand } from "./music.ts";
import { contextCommands } from "./context.ts";
import { runtimeCommands } from "./runtime.ts";
import { workspaceCommands } from "./workspace.ts";
import { options, type AskTextOptions, type AskTextResult, type Command, type FamilySession, type FeatureHost, type NoticeKind } from "./types.ts";

export type { AskTextOptions, AskTextResult, Command, FamilySession, FeatureHost, NoticeKind };
export type { WorkspaceHost } from "./types.ts";

const appCommands: Command[] = [
	{
		name: "activity",
		argumentHint: "[list]",
		description: "Open the live status tab; /activity list shows actions",
		getArgumentCompletions: options([["list", "Recent actions in the Activity tab"]]),
		async run(args, host) {
			const sub = args.trim().toLowerCase();
			if (!sub && host.openStatus) {
				host.openStatus();
				return;
			}
			if (sub && sub !== "list") {
				host.print(`Unknown /activity option "${sub}". Usage: /activity [list]`, "error");
				return;
			}
			await host.inspectActivity?.();
		},
	},
	{
		name: "rsi",
		argumentHint: "[versions]",
		description: "Review self-improvement proposals and roll back versions",
		getArgumentCompletions: options([["versions", "Retained versions available to roll back"]]),
		async run(args, host) {
			const sub = args.trim().toLowerCase();
			if (sub && sub !== "versions") {
				host.print(`Unknown /rsi option "${sub}". Usage: /rsi [versions]`, "error");
				return;
			}
			if (host.openRsi) host.openRsi(sub === "versions" ? "versions" : "rsi");
			else host.openStatus?.();
		},
	},
	{
		name: "changes",
		description: "Review what each prompt in this chat changed",
		async run(_args, host) {
			if (host.openChanges) host.openChanges();
			else host.print("The Changes view is unavailable in this host.", "warning");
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
		description: "Quit Machina",
		async run(_args, host) {
			await host.exit();
		},
	},
];

const helpCommand: Command = {
	name: "help",
	argumentHint: "[command]",
	description: "List commands, or show one command's usage",
	getArgumentCompletions(prefix) {
		const typed = prefix.trim().replace(/^\//, "").toLowerCase();
		if (/\s/.test(typed)) return null;
		const matches = COMMANDS.filter((command) => command.name.startsWith(typed)).map((command) => ({
			value: command.name,
			label: command.name,
			description: command.description ?? "",
		}));
		return matches.length ? matches.slice(0, 30) : null;
	},
	async run(args, host) {
		host.print(helpText(COMMANDS, args), "plain");
	},
};

function withAliases(command: Command): Command {
	const aliases = aliasesFor(command.name);
	return aliases.length ? { ...command, aliases } : command;
}

const COMMANDS: Command[] = [
	helpCommand,
	...sessionCommands,
	...codexCommands,
	...contextCommands,
	memoryCommand,
	growthCommand,
	skillsCommand,
	agentCommand,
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
	fleetCommand,
	...settingsCommands,
	...runtimeCommands,
	...workspaceCommands,
	...appCommands,
].map(withAliases);

/** All commands offered by editor autocomplete and the grouped help catalog. */
export const SLASH_COMMANDS: SlashCommand[] = COMMANDS;

/** Run a parsed slash command. Errors are reported through the host. */
export async function runCommand({ name, args }: ParsedCommand, host: FeatureHost): Promise<void> {
	const command = findCommand(COMMANDS, name);
	if (!command) {
		const suggestion = closestName(name, COMMANDS.map((c) => c.name));
		host.print(
			suggestion
				? `Unknown command /${name}. Did you mean /${suggestion}? Type /help for the list.`
				: `Unknown command /${name}. Type /help for the list.`,
			"warning",
		);
		return;
	}
	// Every command with an argument vocabulary gets `/command help` for free.
	// Free-text commands (rename, search, route, …) keep "help" as data.
	const wantsHelp = ["help", "?", "--help"].includes(args.trim().toLowerCase());
	if (wantsHelp && command.name !== "help" && command.getArgumentCompletions) {
		host.print(commandDetail(command), "plain");
		return;
	}
	try {
		await command.run(args, host);
	} catch (error) {
		host.print(error instanceof Error ? error.message : String(error), "error");
	}
}
