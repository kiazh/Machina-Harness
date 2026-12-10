// Slash-command parsing and reference text. Command definitions live in
// features/index.ts.

import type { SlashCommand } from "@earendil-works/pi-tui";


export interface ParsedCommand {
	name: string;
	args: string;
}

/** Parse `/name args...`; returns undefined for ordinary prompts. */
export function parseCommand(text: string): ParsedCommand | undefined {
	const trimmed = text.trim();
	if (!trimmed.startsWith("/") || trimmed.startsWith("//")) return undefined;
	const body = trimmed.slice(1);
	const space = body.search(/\s/);
	const head = (space === -1 ? body : body.slice(0, space)).toLowerCase();
	if (!head) return undefined;
	return { name: head, args: space === -1 ? "" : body.slice(space).trim() };
}

/** Split `"sub rest of args"` into `["sub", "rest of args"]` (sub lowercased). */
export function splitSub(args: string): [string, string] {
	const trimmed = args.trim();
	const space = trimmed.search(/\s/);
	if (space === -1) return [trimmed.toLowerCase(), ""];
	return [trimmed.slice(0, space).toLowerCase(), trimmed.slice(space).trim()];
}

/** Command groups for the compact `/help` index. */
const COMMAND_CATEGORIES: Record<string, string> = {
	activity: "Chat",
	changes: "Chat",
	clear: "Chat",
	exit: "Chat",
	help: "Chat",
	sessions: "Sessions",
	new: "Sessions",
	resume: "Sessions",
	search: "Sessions",
	recall: "Sessions",
	rename: "Sessions",
	goal: "Sessions",
	fork: "Sessions",
	delete: "Sessions",
	export: "Sessions",
	context: "Context",
	compact: "Context",
	artifacts: "Context",
	memory: "Learning",
	growth: "Learning",
	rsi: "Learning",
	skills: "Learning",
	agents: "Learning",
	delegate: "Learning",
	models: "Models",
	provider: "Models",
	effort: "Models",
	route: "Models",
	mode: "Models",
	login: "Models",
	keys: "Models",
	permission: "Controls",
	approvals: "Controls",
	grants: "Controls",
	settings: "Controls",
	persona: "Controls",
	profile: "Controls",
	status: "Controls",
	usage: "Controls",
	theme: "Controls",
	music: "Controls",
	workspace: "Workspace",
	editor: "Workspace",
	explorer: "Workspace",
	lsp: "Workspace",
	problems: "Workspace",
	find: "Workspace",
	attach: "Workspace",
	jobs: "Automation",
	plan: "Automation",
	init: "Automation",
	review: "Automation",
	mcp: "Integrations",
	plugins: "Integrations",
	interop: "Integrations",
	harnesses: "Integrations",
	host: "Integrations",
};

function usage(command: SlashCommand): string {
	return command.argumentHint ? `${command.name} ${command.argumentHint}` : command.name;
}

/**
 * `/help` output.
 *
 * With no query: a compact category index of command names. With a query: the
 * full usage, description, and category for one command. The index is
 * deliberately names-only; autocomplete carries the one-line descriptions,
 * and `/help <command>` carries the detail. This keeps the common help call
 * near 200 tokens instead of repeating every description.
 */
export function helpText(commands: SlashCommand[], query = ""): string {
	const needle = query.trim().replace(/^\//, "").toLowerCase();
	if (needle) {
		const command = commands.find((candidate) => candidate.name === needle);
		if (!command) return `Unknown command /${needle}. Type /help for the list.`;
		const category = COMMAND_CATEGORIES[command.name] ?? "Other";
		const aliasList = (command as { aliases?: string[] }).aliases ?? [];
		const aliases = aliasList.length
			? `\nAliases: ${aliasList.map((alias) => `/${alias}`).join(", ")}`
			: "";
		return `/${usage(command)}\n${category}${aliases}\n${command.description?.trim() || "No description."}`;
	}
	const groups = new Map<string, string[]>();
	for (const command of commands) {
		const category = COMMAND_CATEGORIES[command.name] ?? "Other";
		const names = groups.get(category) ?? [];
		names.push(`/${command.name}`);
		groups.set(category, names);
	}
	const order = ["Chat", "Sessions", "Context", "Learning", "Models", "Controls", "Workspace", "Automation", "Integrations", "Other"];
	return [
		...order
			.filter((category) => groups.has(category))
			.map((category) => `${category}\n  ${groups.get(category)!.sort().join(" ")}`),
		"",
		"Type /help <command> for usage and details.",
	].join("\n");
}
