// Model menu: provider-grouped, catalog-first, curated fallback.
//
// `/models` (no args) opens one searchable picker whose rows are grouped by
// provider. The session's selected provider comes first; every other provider
// (built-ins and user-added named entries) follows in its own section.
// Catalogs come from the gateway (models.list) — the live OpenAI-account/Codex
// catalog with per-model reasoning efforts and context windows, and
// user-added providers' pulled `/models` lists. Providers without a discovery
// endpoint keep their curated offline rows, which stay fallback-only.
//
// The menu filter matches label, value and description, so typing a provider
// ("deepseek") or a model family ("gpt") narrows to those rows; section
// headers stay attached to every group that still has a matching row.
//
// A selected model row carries its provider, even when another provider has
// the same model ID. `/models <query>` searches all groups;
// `/models catalog` prints the selected provider's catalog as a table.

import type { SelectItem } from "@earendil-works/pi-tui";
import { keyValues, markdownTable } from "../format.ts";
import type { ConfigSetResult, ModelsListResult, ProvidersListResult } from "../protocol.ts";
import { RpcError } from "../protocol.ts";
import { splitSub } from "../commands.ts";
import { pickRoutingMode } from "./routing.ts";
import { type Command, type FeatureHost } from "./types.ts";

export interface ModelEntry {
	model: string;
	provider: "openrouter" | "openai" | "anthropic" | "chatgpt" | "google" | "mistral" | "groq" | "together" | "deepseek" | "xai" | "grok" | "opencode" | "kimi" | "kiro" | "hermes" | "custom" | "ollama" | string;
	description: string;
	displayName?: string;
	contextWindow?: number | null;
	efforts?: string[];
}

const PROVIDER_ALIASES: Record<string, string> = {
	"hermes-proxy": "hermes",
};

/** Canonical provider name for legacy aliases (saved routes/old stores). */
export function canonicalProvider(name: string): string {
	const normalized = String(name ?? "").trim().toLowerCase();
	return PROVIDER_ALIASES[normalized] ?? normalized;
}

const PROVIDER_LABELS: Record<string, string> = {
	openai: "OpenAI",
	anthropic: "Anthropic",
	google: "Google",
	deepseek: "DeepSeek",
	xai: "xAI",
	grok: "Grok subscription",
	groq: "Groq",
	mistral: "Mistral",
	together: "Together AI",
	openrouter: "OpenRouter",
	opencode: "OpenCode Zen",
	hermes: "Hermes proxy",
	"hermes-proxy": "Hermes proxy",
	kimi: "Kimi Code",
	kiro: "Kiro local proxy",
	chatgpt: "ChatGPT subscription",
	copilot: "GitHub Copilot",
	"claude-code": "Claude Code",
	"opencode-go": "OpenCode Go",
	ollama: "Ollama (local)",
	custom: "Custom endpoint",
};

// Offline fallback rows for the full Kiro account catalog. The live gateway
// `/v1/models` answer plus the authenticated `kiro-cli` catalog remains
// authoritative; these rows keep the picker complete before either answers.
const KIRO_CURATED_MODELS: ModelEntry[] = [
	{ model: "auto", provider: "kiro", description: "Kiro auto model selection", contextWindow: 1_000_000 },
	{ model: "claude-opus-5.5", provider: "kiro", description: "Claude Opus 5.5 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-sonnet-5.5", provider: "kiro", description: "Claude Sonnet 5.5 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-haiku-5.5", provider: "kiro", description: "Claude Haiku 5.5 via Kiro", contextWindow: 1_000_000 },
	{ model: "gpt-5.6-sol", provider: "kiro", description: "OpenAI GPT-5.6 Sol via Kiro", contextWindow: 986_000 },
	{ model: "gpt-5.6-terra", provider: "kiro", description: "OpenAI GPT-5.6 Terra via Kiro", contextWindow: 986_000 },
	{ model: "gpt-5.6-luna", provider: "kiro", description: "OpenAI GPT-5.6 Luna via Kiro", contextWindow: 986_000 },
	{ model: "kimi-k3", provider: "kiro", description: "Kimi K3 (Kiro excluded model)", contextWindow: 1_000_000 },
	{ model: "claude-opus-5", provider: "kiro", description: "Claude Opus 5 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-sonnet-5", provider: "kiro", description: "Claude Sonnet 5 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-opus-4.8", provider: "kiro", description: "Claude Opus 4.8 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-opus-4.7", provider: "kiro", description: "Claude Opus 4.7 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-opus-4.6", provider: "kiro", description: "Claude Opus 4.6 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-sonnet-4.6", provider: "kiro", description: "Claude Sonnet 4.6 via Kiro", contextWindow: 1_000_000 },
	{ model: "claude-opus-4.5", provider: "kiro", description: "Claude Opus 4.5 via Kiro", contextWindow: 200_000 },
	{ model: "claude-sonnet-4.5", provider: "kiro", description: "Claude Sonnet 4.5 via Kiro", contextWindow: 200_000 },
	{ model: "claude-haiku-4.5", provider: "kiro", description: "Claude Haiku 4.5 via Kiro", contextWindow: 200_000 },
	{ model: "deepseek-3.2", provider: "kiro", description: "DeepSeek V3.2 via Kiro", contextWindow: 164_000 },
	{ model: "minimax-m2.5", provider: "kiro", description: "MiniMax M2.5 via Kiro", contextWindow: 196_000 },
	{ model: "minimax-m2.1", provider: "kiro", description: "MiniMax M2.1 via Kiro", contextWindow: 196_000 },
	{ model: "glm-5", provider: "kiro", description: "GLM-5 via Kiro", contextWindow: 200_000 },
	{ model: "qwen3-coder-next", provider: "kiro", description: "Qwen3 Coder Next via Kiro", contextWindow: 256_000 },
];

// Offline fallback only: the real catalogs (OpenAI account + user-added
// providers) are fetched at runtime; this list keeps `/models` useful when
// no catalog is reachable. The chatgpt row is the catalog's priority-1 slug.
export const CURATED_MODELS: ModelEntry[] = [
	{ model: "openrouter/free", provider: "openrouter", description: "Default free tier (multi-model)" },
	{ model: "gpt-6.1-sol", provider: "openai", description: "OpenAI direct flagship" },
	{ model: "gpt-6-luna", provider: "openai", description: "OpenAI direct, efficient model" },
	{ model: "claude-sonnet-5-5", provider: "anthropic", description: "Anthropic direct flagship" },
	{ model: "gpt-6-luna", provider: "chatgpt", description: "ChatGPT subscription — /login sign-in first" },
	{ model: "gpt-6.1-sol", provider: "copilot", description: "GitHub Copilot — /login copilot sign-in first" },
	{ model: "gpt-4o", provider: "copilot", description: "GitHub Copilot legacy model" },
	{ model: "gpt-4.1", provider: "copilot", description: "GitHub Copilot GPT-4.1" },
	{ model: "sonnet", provider: "claude-code", description: "Claude Code login — /login claude sign-in first" },
	{ model: "opus", provider: "claude-code", description: "Claude Code Opus alias" },
	{ model: "gemini-4-argon", provider: "google", description: "Google direct, 1M context" },
	{ model: "mistral-large-4", provider: "mistral", description: "Mistral direct flagship" },
	{ model: "qwen/qwen3.8-27b", provider: "groq", description: "Groq direct, fast inference" },
	{ model: "deepseek-ai/DeepSeek-V4.1-Flash", provider: "together", description: "Together AI, current open model" },
	{ model: "deepseek-v4-flash", provider: "deepseek", description: "DeepSeek direct, 1M context" },
	{ model: "grok-4.7", provider: "xai", description: "xAI API key, current flagship" },
	{ model: "grok-4.7", provider: "grok", description: "Grok subscription — /login grok first" },
	{ model: "grok-4.7-build-fast", provider: "grok", description: "Grok subscription, faster build variant" },
	{ model: "grok-4.6", provider: "grok", description: "Grok subscription, previous flagship" },
	{ model: "grok-4.5", provider: "grok", description: "Grok subscription, stable fallback" },
	{ model: "grok-4.3", provider: "grok", description: "Grok subscription, 1M-context option" },
	{ model: "grok-build-0.1", provider: "grok", description: "Grok subscription, agentic coding" },
	{ model: "deepseek-v4.1-flash", provider: "opencode-go", description: "OpenCode Go subscription — /login opencode sign-in first" },
	{ model: "muse-ember-1.1-free", provider: "opencode-go", description: "OpenCode Go free specialist — deep review (high effort)" },
	{ model: "big-pickle", provider: "opencode", description: "OpenCode Zen gateway (set OPENCODE_API_KEY)" },
	{ model: "kimi-for-coding", provider: "kimi", description: "Kimi Code membership (set KIMI_API_KEY)" },
	...KIRO_CURATED_MODELS,
	{ model: "llama3.1", provider: "ollama", description: "Local via Ollama" },
	{ model: "mistral", provider: "ollama", description: "Local via Ollama" },
	{ model: "codellama", provider: "ollama", description: "Local code model" },
	{ model: "phi3", provider: "ollama", description: "Local, small and fast" },
];

/** Warm-cache window for the provider-grouped picker. `/models catalog` is
 *  the explicit live refresh; an ordinary reopen should paint instantly. */
const MODEL_GROUPS_TTL_MS = 60_000;

interface CachedModelGroups {
	key: string;
	at: number;
	grouped: GroupedModels;
}

const modelGroupsCache = new WeakMap<FeatureHost, CachedModelGroups>();

function modelGroupsCacheKey(host: FeatureHost): string {
	const session = host.session();
	return session ? `${session.id}::${session.provider ?? ""}` : "new";
}

function invalidateModelGroups(host: FeatureHost): void {
	modelGroupsCache.delete(host);
}

export async function applyModel(host: FeatureHost, entry: ModelEntry, persist = false): Promise<void> {
	// Only send `persist` when saving the default, so the session-scoped
	// `/models` request shape is unchanged.
	const extra = persist ? { persist: true } : {};
	const providerResult = await host.request<ConfigSetResult>("config.set", { key: "provider", value: entry.provider, ...extra });
	host.onConfig(providerResult);
	const modelResult = await host.request<ConfigSetResult>("config.set", { key: "model", value: entry.model, ...extra });
	host.onConfig(modelResult);
	// Sessions pin model/provider at creation: without this the switch would
	// only affect future sessions and the current chat would keep failing.
	const session = host.session();
	if (session) {
		await host.request("session.setModel", { sessionId: session.id, model: entry.model, provider: entry.provider });
	}
	host.print(`Model: ${entry.model} (${entry.provider})${persist ? " (saved as default)" : ""}`, "success");
	invalidateModelGroups(host);
}

/** Compact token count for table display ("500K", "1.05M"). */
export function formatContextWindow(tokens: number | null | undefined): string {
	if (!tokens || tokens <= 0) return "—";
	if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 ? 2 : 0)}M`;
	if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`;
	return String(tokens);
}

/** Model catalog request outcome: transport failure and capability gap stay distinct. */
export type CatalogFetch =
	| { ok: true; result: ModelsListResult }
	| { ok: false; reason: "unsupported" | "error"; message: string };

function errorMessage(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

/** Ask the gateway for the request session's models. A METHOD_NOT_FOUND
 *  (-32601) answer means an older gateway without the catalog; every other
 *  failure is a real transport/server error and keeps its message. Session
 *  identity lets a resumed session list ITS pinned provider (round-3 review
 *  finding 10). */
export async function fetchCatalog(host: FeatureHost, refresh = false): Promise<CatalogFetch> {
	const session = host.session();
	const params: Record<string, unknown> = {};
	if (refresh) params.refresh = true;
	if (session) params.sessionId = session.id;
	try {
		return { ok: true, result: await host.request<ModelsListResult>("models.list", params) };
	} catch (error) {
		if (error instanceof RpcError && error.code === -32601) {
			return { ok: false, reason: "unsupported", message: error.message };
		}
		return { ok: false, reason: "error", message: errorMessage(error) };
	}
}

export function catalogToEntries(result: ModelsListResult): ModelEntry[] {
	// Coerce every field: a provider row with a missing/renamed id must never
	// reach the picker as `undefined` (the renderer calls string methods on
	// labels). Older gateways may still answer with the CLI `model` key.
	return result.models
		.map((entry) => {
			const raw = entry as unknown as { id?: unknown; model?: unknown };
			const model = String(raw.id ?? raw.model ?? "").trim();
			return {
				model,
				provider: canonicalProvider(String(result.provider ?? "")),
				displayName: typeof entry.displayName === "string" ? entry.displayName : undefined,
				contextWindow: entry.contextWindow ?? null,
				efforts: entry.efforts,
				description: String(entry.description ?? ""),
			};
		})
		.filter((entry) => entry.model.length > 0);
}

// ─── provider-grouped listing ────────────────────────────────────────────────

/** One provider's rows in the grouped model picker. */
export interface ModelGroup {
	provider: string;
	/** "builtin" | "named" (from providers.list; named = user-added). */
	kind: string;
	/** True for the session's selected provider (rendered first). */
	current: boolean;
	entries: ModelEntry[];
	/** True when entries came from the provider catalog, false for curated fallback rows. */
	fromCatalog: boolean;
	/** Catalog source ("live" | "cache" | "fallback" | "none") when known. */
	source: string | null;
	/** Why live discovery did not answer, when the gateway said so. */
	fetchError: string | null;
}

export interface GroupedModels {
	current: string;
	groups: ModelGroup[];
}

/** A picker row: a model entry, or a non-selectable provider section header. */
export type ModelPickerRow = SelectItem & { section?: true };

function toSelectItem(e: ModelEntry): SelectItem {
	const model = String(e.model ?? "");
	const provider = String(e.provider ?? "");
	const label = e.displayName && e.displayName !== model ? String(e.displayName) : model;
	const bits = [model];
	const window = formatContextWindow(e.contextWindow);
	if (window !== "—") bits.push(`ctx ${window}`);
	if (e.efforts?.length) bits.push(`effort: ${e.efforts.join("/")}`);
	if (e.description) bits.push(String(e.description));
	return {
		value: `${provider}::${model}`,
		label,
		description: bits.join(" · "),
	};
}

/**
 * Pull every provider's catalog and assemble the grouped listing.
 *
 * One `providers.list` decides the provider order (the session's selected
 * provider first, then the gateway's order — user-added named entries
 * included). Every provider is then asked for its catalog in parallel.
 *
 * `fast: true` asks the gateway to answer from warm caches only (no live
 * discovery). The model picker uses it so opening the menu never waits on a
 * ChatGPT account round-trip or a named provider's stale-cache refresh;
 * `/models catalog` remains the explicit live refresh. Providers the gateway
 * cannot answer for keep their curated fallback rows.
 *
 * Older gateways without `providers.list` keep the legacy single-provider
 * catalog call; the groups then come from the curated list order.
 */
export async function fetchModelGroups(host: FeatureHost, fast = false): Promise<GroupedModels> {
	const cacheKey = modelGroupsCacheKey(host);
	if (fast) {
		const cached = modelGroupsCache.get(host);
		if (cached && cached.key === cacheKey && Date.now() - cached.at < MODEL_GROUPS_TTL_MS) {
			return cached.grouped;
		}
	}
	const sessionProvider = canonicalProvider(host.session()?.provider ?? "");
	let listed: ProvidersListResult | undefined;
	try {
		listed = await host.request<ProvidersListResult>("providers.list");
	} catch {
		listed = undefined;
	}
	const current = sessionProvider || canonicalProvider(listed?.selected ?? "") || "openrouter";
	const sessionId = host.session()?.id;

	const kinds = new Map<string, string>();
	const names: string[] = [];
	const push = (name: string) => {
		if (name && !names.includes(name)) names.push(name);
	};
	push(current);
	if (listed) {
		for (const provider of listed.providers) {
			const name = canonicalProvider(provider.name);
			kinds.set(name, provider.kind);
			push(name);
		}
	} else {
		for (const entry of CURATED_MODELS) push(entry.provider);
	}

	const results = new Map<string, ModelsListResult>();
	if (listed) {
		const settled = await Promise.allSettled(
			names.map(async (name) => {
				const params: Record<string, unknown> = { provider: name };
				if (sessionId) params.sessionId = sessionId;
				if (fast) params.fast = true;
				const result = await host.request<ModelsListResult>("models.list", params);
				return { name, result };
			}),
		);
		for (const outcome of settled) {
			if (outcome.status === "fulfilled") {
				results.set(outcome.value.name, outcome.value.result);
			}
		}
	} else {
		const catalog = await fetchCatalog(host);
		if (catalog.ok) results.set(catalog.result.provider || current, catalog.result);
	}

	const groups = names.map((name): ModelGroup => {
		const curated = CURATED_MODELS.filter((entry) => entry.provider === name);
		const catalog = results.get(name);
		const fromCatalog = catalog !== undefined && catalog.models.length > 0;
		return {
			provider: name,
			kind: kinds.get(name) ?? (curated.length ? "builtin" : "named"),
			current: name === current,
			entries: fromCatalog ? catalogToEntries(catalog) : curated,
			fromCatalog,
			source: catalog?.source ?? null,
			fetchError: catalog?.fetchError ?? null,
		};
	});
	const grouped: GroupedModels = { current, groups };
	modelGroupsCache.set(host, { key: cacheKey, at: Date.now(), grouped });
	return grouped;
}

/** Picker rows: each non-empty group gets a dim section header, then its
 *  rows. Header values can never collide with a model value (provider names
 *  cannot start with "_"). */
export function buildModelPickerRows(groups: ModelGroup[]): ModelPickerRow[] {
	const rows: ModelPickerRow[] = [];
	for (const group of groups) {
		if (!group.entries.length) continue;
		const label = PROVIDER_LABELS[group.provider] ?? group.provider;
		rows.push({
			value: `__section__::${group.provider}`,
			label: `── ${label}${group.current ? " · current" : ""} · ${group.entries.length} ──`,
			section: true,
		});
		for (const entry of group.entries) rows.push(toSelectItem(entry));
	}
	return rows;
}

/** Narrow groups to entries matching *query* (provider name, model id or
 *  description), dropping empty groups. */
export function filterModelGroups(groups: ModelGroup[], query: string): ModelGroup[] {
	const q = query.trim().toLowerCase();
	if (!q) return groups;
	return groups
		.map((group) => ({
			...group,
			entries: group.entries.filter((entry) => {
				const model = String(entry.model ?? "").toLowerCase();
				const provider = String(entry.provider ?? "").toLowerCase();
				const description = String(entry.description ?? "").toLowerCase();
				return model.includes(q) || provider.includes(q) || description.includes(q);
			}),
		}))
		.filter((group) => group.entries.length > 0);
}

export function filterCuratedModels(query: string): ModelEntry[] {
	const q = query.trim().toLowerCase();
	if (!q) return CURATED_MODELS;
	return CURATED_MODELS.filter(
		(e) =>
			e.model.toLowerCase().includes(q) ||
			e.provider.includes(q) ||
			e.description.toLowerCase().includes(q),
	);
}

/**
 * Apply the exact picked model row, including its provider route.
 */
export async function applyGroupedPick(host: FeatureHost, grouped: GroupedModels, value: string): Promise<ModelEntry | undefined> {
	const separator = value.indexOf("::");
	if (separator <= 0) return undefined;
	const provider = value.slice(0, separator);
	const model = value.slice(separator + 2);
	const entries = grouped.groups.flatMap((group) => group.entries);
	const picked = entries.find((entry) => entry.provider === provider && entry.model === model);
	if (!picked) return undefined;
	await applyModel(host, picked, true);
	const group = grouped.groups.find((candidate) => candidate.provider === picked.provider);
	if (group?.fromCatalog) {
		host.print(`Catalog: ${group.entries.length} model(s) from ${group.provider} (${group.source})`, "plain");
	}
	if (group?.fetchError) {
		host.print(`Live catalog for ${group.provider} failed: ${group.fetchError}`, "warning");
	}
	return picked;
}

/** Open the grouped picker; applies the selection through applyGroupedPick. */
export async function openGroupedModelPicker(
	host: FeatureHost,
	grouped: GroupedModels,
	warnMissingCurrent = true,
	showRoutingShortcut = true,
): Promise<void> {
	const currentGroup = grouped.groups.find((group) => group.provider === grouped.current);
	if (warnMissingCurrent && (!currentGroup || !currentGroup.entries.length)) {
		const reason = currentGroup?.fetchError ? `: ${currentGroup.fetchError}` : "";
		host.print(
			`No live catalog for provider "${grouped.current}"${reason}. Other providers are listed below.`,
			"warning",
		);
	}
	const rows = buildModelPickerRows(grouped.groups);
	if (!rows.length) {
		host.print("No models available from any provider right now.", "warning");
		return;
	}
	if (showRoutingShortcut) {
		rows.push({
			value: "__routing__",
			label: "Routing mode: Multi Auto / Single Model",
			description: "Multi Auto is the default. Choose either mode in /routing mode.",
		});
	}
	const choice = await host.pick("Models (Enter to apply)", rows);
	if (!choice) return;
	if (choice.value === "__routing__") {
		await pickRoutingMode(host);
		return;
	}
	const applied = await applyGroupedPick(host, grouped, choice.value);
	if (!applied) return;
	const hints: Array<[string, unknown]> = [];
	if (applied.provider === "chatgpt") {
		hints.push(["Efforts", "OpenAI account models accept low/medium/high/xhigh/max per model — see /models catalog"]);
	}
	if (applied.provider === "chatgpt" || applied.provider === "grok" || applied.provider === "copilot" || applied.provider === "claude-code") {
		const label = applied.provider === "claude-code" ? "claude" : applied.provider;
		hints.push(["Sign-in", `Account access is managed with /login ${label}`]);
	} else if (applied.provider === "kiro") {
		hints.push(["Proxy", "Manage the Kiro local gateway with /login kiro"]);
	} else {
		hints.push(["Keys", "Missing provider key? See /keys"]);
	}
	host.print(keyValues(hints), "plain");
}

async function printCatalog(host: FeatureHost): Promise<void> {
	const fetched = await fetchCatalog(host, true);
	if (!fetched.ok) {
		if (fetched.reason === "unsupported") {
			throw new Error("This gateway cannot list provider catalogs. Update Machina or use /models with a curated id.");
		}
		throw new Error(`Model catalog request failed: ${fetched.message}`);
	}
	const result = fetched.result;
	// A live catalog read supersedes the picker snapshot; the next menu open
	// should see it rather than the previous warm cache.
	invalidateModelGroups(host);
	if (!result.models.length) {
		host.print(
			`No live catalog for provider "${result.provider}"${result.fetchError ? `: ${result.fetchError}` : ""}. Built-in direct providers do not expose a catalog here; use /models to pick a curated id.`,
			"warning",
		);
		return;
	}
	const rows = result.models.map((entry) => [
		String((entry as unknown as { id?: unknown; model?: unknown }).id ?? (entry as unknown as { model?: unknown }).model ?? ""),
		entry.efforts?.length ? entry.efforts.join("/") : "—",
		formatContextWindow(entry.contextWindow),
		entry.source ?? result.source,
	]);
	let body = markdownTable(["Model", "Efforts", "Context", "Source"], rows, 48);
	body += `\n\nProvider: ${result.provider} · source: ${result.source}`;
	if (result.fetchError) body += ` · live fetch failed: ${result.fetchError}`;
	host.print(body, "plain");
}

export const modelsCommand: Command = {
	name: "models",
	description: "Pick a concrete model by provider",
	argumentHint: "[query|catalog]",
	getArgumentCompletions: (prefix: string) => {
		const typed = prefix.trimStart().toLowerCase();
		if (/\s/.test(typed)) return null;
		const items = [
			{ value: "catalog", label: "catalog", description: "List the selected provider's models (efforts, context)" },
		].filter((item) => item.value.startsWith(typed));
		return items.length ? items : null;
	},
	async run(args, host) {
		const [sub] = splitSub(args);
		if (sub === "catalog" || sub === "list") {
			await printCatalog(host);
			return;
		}
		// The picker is a cache-only view: paint it immediately, and leave
		// live discovery to the explicit `/models catalog` action.
		const grouped = await fetchModelGroups(host, true);
		if (!sub) {
			await openGroupedModelPicker(host, grouped);
			return;
		}
		const matches = filterModelGroups(grouped.groups, args);
		if (!matches.length) {
			host.print(`No model matches "${args.trim()}" across providers.`, "warning");
			return;
		}
		await openGroupedModelPicker(host, { current: grouped.current, groups: matches }, false, false);
	},
};
