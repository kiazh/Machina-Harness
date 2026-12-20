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

/** Canonical alias -> command. Single source for dispatch, help, and guards. */
export const COMMAND_ALIASES: Readonly<Record<string, string>> = {
	h: "help",
	"?": "help",
	cls: "clear",
	compress: "compact",
	config: "settings",
	model: "models",
	quit: "exit",
	q: "exit",
};

/** Resolve an alias to its canonical command name. */
export function canonicalCommandName(name: string): string {
	const needle = name.trim().replace(/^\//, "").toLowerCase();
	return COMMAND_ALIASES[needle] ?? needle;
}

/** Every alias that resolves to *name*, in declaration order. */
export function aliasesFor(name: string): string[] {
	return Object.entries(COMMAND_ALIASES)
		.filter(([, canonical]) => canonical === name)
		.map(([alias]) => alias);
}

/** Find a canonical command by name or alias. */
export function findCommand<T extends SlashCommand>(commands: T[], name: string): T | undefined {
	const needle = canonicalCommandName(name);
	return commands.find(
		(command) =>
			command.name === needle ||
			((command as { aliases?: string[] }).aliases ?? []).includes(needle),
	);
}

/** Optimal string alignment distance: edits plus adjacent transpositions. */
function editDistance(left: string, right: string): number {
	const rows = left.length + 1;
	const cols = right.length + 1;
	const distance: number[][] = Array.from({ length: rows }, (_, row) => [
		row,
		...Array<number>(cols - 1).fill(0),
	]);
	for (let col = 1; col < cols; col++) distance[0]![col] = col;
	for (let row = 1; row < rows; row++) {
		for (let col = 1; col < cols; col++) {
			const cost = left[row - 1] === right[col - 1] ? 0 : 1;
			distance[row]![col] = Math.min(
				distance[row - 1]![col]! + 1,
				distance[row]![col - 1]! + 1,
				distance[row - 1]![col - 1]! + cost,
			);
			if (
				row > 1 &&
				col > 1 &&
				left[row - 1] === right[col - 2] &&
				left[row - 2] === right[col - 1]
			) {
				distance[row]![col] = Math.min(distance[row]![col]!, distance[row - 2]![col - 2]! + 1);
			}
		}
	}
	return distance[rows - 1]![cols - 1]!;
}

/** Closest candidate within a small typo budget, or undefined. */
export function closestName(value: string, candidates: string[]): string | undefined {
	const needle = value.trim().toLowerCase();
	let best: string | undefined;
	let bestDistance = 3;
	for (const candidate of candidates) {
		const distance = editDistance(needle, candidate.toLowerCase());
		if (distance < bestDistance) {
			best = candidate;
			bestDistance = distance;
		}
	}
	return best;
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
	agent: "Learning",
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
	reload: "Controls",
	restart: "Controls",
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
	fleet: "Controls",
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
export function commandDetail(command: SlashCommand): string {
	const category = COMMAND_CATEGORIES[command.name] ?? "Other";
	const aliasList = (command as { aliases?: string[] }).aliases ?? [];
	const aliases = aliasList.length
		? `  ·  aliases: ${aliasList.map((alias) => `/${alias}`).join(" ")}`
		: "";
	const lines = [
		`/${usage(command)}`,
		`${category}${aliases}`,
		"",
		command.description?.trim() || "No description.",
	];
	if (command.name !== "help" && command.getArgumentCompletions) {
		const choices = command.getArgumentCompletions("") ?? [];
		if (Array.isArray(choices) && choices.length) {
			lines.push("", "Options:");
			for (const choice of choices.slice(0, 16)) {
				const detail = choice.description ? ` — ${choice.description}` : "";
				lines.push(`- ${choice.value}${detail}`);
			}
		}
	}
	return lines.join("\n");
}

export function helpText(commands: SlashCommand[], query = ""): string {
	const needle = query.trim();
	if (needle) {
		const command = findCommand(commands, needle);
		if (!command) {
			const names = commands.map((candidate) => candidate.name);
			const suggestion = closestName(needle.replace(/^\//, ""), names);
			return suggestion
				? `Unknown command ${needle.startsWith("/") ? needle : `/${needle}`}. Did you mean /${suggestion}? Type /help for the list.`
				: `Unknown command ${needle.startsWith("/") ? needle : `/${needle}`}. Type /help for the list.`;
		}
		return commandDetail(command);
	}
	const groups = new Map<string, string[]>();
	for (const command of commands) {
		const category = COMMAND_CATEGORIES[command.name] ?? "Other";
		const names = groups.get(category) ?? [];
		names.push(`/${command.name}`);
		groups.set(category, names);
	}
	const order = ["Chat", "Sessions", "Context", "Learning", "Models", "Controls", "Workspace", "Automation", "Integrations", "Other"];
	const sections = order
		.filter((category) => groups.has(category))
		.map((category) => {
			const names = groups.get(category)!.sort().join("  ");
			return `${category}\n  ${names}`;
		});
	return [
		"Commands by category",
		...sections,
		"Type /help <command> for usage and details.",
	].join("\n\n");
}
