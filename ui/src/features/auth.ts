// /login — account sign-in for ChatGPT, Grok, GitHub Copilot, OpenCode Go, and
// Claude Code (through the installed Claude CLI), plus one-click setup for
// the Kiro and Hermes local proxies.
//
// The gateway owns every browser/device flow and every token store. The UI
// receives public metadata only (status fields, device codes, terminal events).
// No credential value is printed or retained here. Kiro/Hermes OAuth consent
// stays in the third-party CLI; Setup installs it when missing, opens the
// consent handoff, and starts the loopback proxy.

import type {
	ChatGPTAuthStatus,
	ChatGPTImportResult,
	ChatGPTLoginResult,
	ChatGPTStatusResult,
	ConfigSetResult,
	KiroFallback,
	KiroGatewayStatus,
	KiroStartResult,
	KiroStatusResult,
	KiroStopResult,
	KiroUsage,
	KiroUsageResult,
	ModelsListResult,
	SubscriptionLoginResult,
	SubscriptionStatus,
	SubscriptionStatusResult,
} from "../protocol.ts";
import { splitSub } from "../commands.ts";
import { options, type Command, type FeatureHost } from "./types.ts";

type Provider = "chatgpt" | "grok" | "copilot" | "opencode" | "claude" | "kiro";

const SUBCOMMANDS: Array<[string, string]> = [
	["status", "Show sign-in status for all providers"],
	["chatgpt", "OpenAI account: status, sign-in, import-codex, sign-out"],
	["grok", "Grok subscription: status, sign-in, sign-out"],
	["copilot", "GitHub Copilot: status, sign-in, import-gh, sign-out"],
	["opencode", "OpenCode Go: status, sign-in, sign-out"],
	["claude", "Claude Code: status, sign-in, sign-out (uses the installed Claude CLI)"],
	["kiro", "Kiro account: status, usage, start, stop, setup (local proxy)"],
	["hermes", "Hermes proxy: status, setup, start, stop (one-click install + sign-in)"],
	["sign-in", "Alias for /login chatgpt sign-in"],
	["import-codex", "Alias for /login chatgpt import-codex"],
	["sign-out", "Alias for /login chatgpt sign-out"],
];

const LOGIN_SETTLE_MS = 310_000;
const POLL_INTERVAL_MS = 1_000;

const PROVIDER_DEFAULT_MODEL: Record<Provider | "hermes", string> = {
	chatgpt: "gpt-6.1-sol",
	grok: "grok-4.7",
	copilot: "gpt-6.1-sol",
	opencode: "deepseek-v4.1-flash",
	claude: "sonnet",
	kiro: "auto",
	hermes: "auto",
};

type AuthOutcome =
	| { kind: "completed"; accountId: string | null; expiry: number | null }
	| { kind: "failed"; reason: string }
	| { kind: "timeout" };

function sourceLabel(status: ChatGPTAuthStatus): string {
	if (status.source === "codex") return "Codex CLI credentials";
	if (status.source === "machina") return "Machina token store";
	return "unknown source";
}

export function formatAuthExpiry(value: number | null): string {
	if (typeof value !== "number") return "unknown";
	return new Date(value * 1000).toISOString().replace(".000Z", "Z");
}

export function renderAuthStatus(status: ChatGPTAuthStatus): string {
	if (!status.signedIn) {
		return "ChatGPT subscription: not signed in.";
	}
	const state = status.expired
		? `signed in via ${sourceLabel(status)} (expired — refreshes on next use)`
		: `signed in via ${sourceLabel(status)}`;
	return [
		`ChatGPT subscription: ${state}`,
		`  Account: ${status.accountId ?? "unknown"}`,
		`  Expires: ${formatAuthExpiry(status.expiresAt)}`,
		`  Last refresh: ${status.lastRefresh ?? "—"}`,
	].join("\n");
}

function renderGrokStatus(status: SubscriptionStatus): string {
	if (!status.signedIn) return "Grok subscription: not signed in.";
	const expiry = status.expiresAt
		? `expires ${formatAuthExpiry(status.expiresAt)}${status.expired ? " (refresh on use)" : ""}`
		: "expiry unknown";
	return `Grok subscription: signed in (${status.accountId ?? "xAI account"}, ${expiry}).`;
}

function renderCopilotStatus(status: SubscriptionStatus): string {
	if (!status.signedIn) return "GitHub Copilot: not signed in.";
	return `GitHub Copilot: signed in (${status.accountId ?? "GitHub account"}, ${status.tokenFamily ?? "token"}).`;
}

function renderClaudeStatus(status: SubscriptionStatus): string {
	if (status.installed === false) {
		return "Claude Code: not installed. Install Claude Code from https://code.claude.com/docs/en/setup, then run claude auth login.";
	}
	if (!status.signedIn) {
		return `Claude Code: not signed in.${status.loginHint ? ` ${status.loginHint}` : " Run /login claude sign-in."}`;
	}
	const version = status.version ? ` v${status.version}` : "";
	const method = status.authMethod ? ` via ${status.authMethod}` : "";
	const api = status.apiProvider ? ` (${status.apiProvider})` : "";
	return `Claude Code: signed in${version}${method}${api}.`;
}

function renderOpenCodeStatus(status: SubscriptionStatus): string {
	if (!status.signedIn) {
		return "OpenCode Go: not signed in. Run /login opencode sign-in.";
	}
	const expiry = status.expiresAt
		? `${formatAuthExpiry(status.expiresAt)}${status.expired ? " (expired)" : ""}`
		: "unknown";
	return [
		`OpenCode Go: signed in${status.expired ? " (expired)" : ""}.`,
		`  Email: ${status.email ?? "unknown"}`,
		`  Organization: ${status.orgName ?? status.orgId ?? "unknown"} (${status.orgId ?? "unknown"})`,
		`  Expires: ${expiry}`,
	].join("\n");
}

function kiroStateLabel(status: KiroGatewayStatus): string {
	if (status.reachable) {
		return status.managed ? "local proxy running (managed)" : "local proxy running (external)";
	}
	if (status.state === "starting") return "local proxy starting";
	if (status.state === "error") return "local proxy error";
	return "local proxy stopped";
}

export function renderKiroStatus(status: KiroGatewayStatus): string {
	const cli = status.cliInstalled ? "Kiro CLI installed" : "Kiro CLI not found";
	const login = status.loginDetected ? "login database detected" : "no login database detected";
	const lines = [`Kiro account: ${kiroStateLabel(status)}; ${cli}; ${login}.`];
	if (status.detail) lines.push(`  ${status.detail}`);
	lines.push(`  Endpoint: ${status.baseUrl}`);
	if (!status.launchConfigured && !status.reachable) {
		lines.push("  Launcher: not configured (set MACHINA_KIRO_GATEWAY_DIR).");
	}
	if (status.state === "error" && status.logPath) lines.push(`  Log: ${status.logPath}`);
	return lines.join("\n");
}

async function kiroStatus(host: FeatureHost): Promise<KiroGatewayStatus | null> {
	try {
		const result = await host.request<KiroStatusResult>("auth.kiro.status");
		return result.status;
	} catch {
		return null;
	}
}

async function showStatus(host: FeatureHost, only?: Provider | "hermes"): Promise<void> {
	const wanted = (provider: Provider | "hermes"): boolean => only === undefined || only === provider;
	// A scoped status (`/login grok status`) reads that provider only. Fetching
	// every provider would spend four irrelevant round-trips and let an
	// unrelated slow status delay the one the user asked for.
	const [chatgpt, grok, copilot, opencode, claude, kiro, hermes] = await Promise.all([
		wanted("chatgpt")
			? host.request<ChatGPTStatusResult>("auth.chatgpt.status").then((result) => result.status).catch(() => null)
			: null,
		wanted("grok")
			? host.request<SubscriptionStatusResult>("auth.grok.status").then((result) => result.status).catch(() => null)
			: null,
		wanted("copilot")
			? host.request<SubscriptionStatusResult>("auth.copilot.status").then((result) => result.status).catch(() => null)
			: null,
		wanted("opencode")
			? host.request<SubscriptionStatusResult>("auth.opencode.status").then((result) => result.status).catch(() => null)
			: null,
		wanted("claude")
			? host.request<SubscriptionStatusResult>("auth.claude.status").then((result) => result.status).catch(() => null)
			: null,
		wanted("kiro") ? kiroStatus(host) : null,
		wanted("hermes") ? hermesStatus(host) : null,
	]);
	const lines: string[] = [];
	if (!only || only === "chatgpt") lines.push(chatgpt ? renderAuthStatus(chatgpt) : "ChatGPT subscription: status unavailable.");
	if (!only || only === "grok") lines.push(grok ? renderGrokStatus(grok) : "Grok subscription: status unavailable.");
	if (!only || only === "copilot") lines.push(copilot ? renderCopilotStatus(copilot) : "GitHub Copilot: status unavailable.");
	if (!only || only === "opencode") lines.push(opencode ? renderOpenCodeStatus(opencode) : "OpenCode Go: status unavailable.");
	if (!only || only === "claude") lines.push(claude ? renderClaudeStatus(claude) : "Claude Code: status unavailable.");
	if (!only || only === "kiro") lines.push(kiro ? renderKiroStatus(kiro) : "Kiro account: status unavailable.");
	if (!only || only === "hermes") lines.push(hermes ? renderHermesStatus(hermes) : "Hermes proxy: status unavailable.");
	lines.push("");
	lines.push("Actions: /login sign-in · /login import-codex · /login sign-out");
	lines.push("More: /login chatgpt · /login grok · /login copilot · /login opencode · /login claude · /login kiro · /login hermes");
	host.print(lines.join("\n"), "plain");
}

function failureText(provider: Provider, reason: string): string {
	if (reason === "timeout") {
		return provider === "chatgpt"
			? "Sign-in timed out before the browser callback arrived. Run /login sign-in to try again."
			: `${provider} sign-in timed out. Run /login ${provider} sign-in to try again.`;
	}
	if (reason === "access_denied") {
		return provider === "chatgpt" ? "The sign-in was denied in the browser." : `The ${provider} sign-in was denied.`;
	}
	return `${provider} sign-in failed (${reason}). Run /login ${provider} sign-in to try again.`;
}

async function waitForOutcome(
	host: FeatureHost,
	provider: Provider,
	statusRequest: () => Promise<SubscriptionStatus | null>,
): Promise<AuthOutcome> {
	if (host.onGatewayEvent) {
		const subscribe = host.onGatewayEvent.bind(host);
		const completed = `auth.${provider}.completed`;
		const failed = `auth.${provider}.failed`;
		return await new Promise<AuthOutcome>((resolve) => {
			let unsubscribe: () => void = () => {};
			const timer = setTimeout(() => {
				unsubscribe();
				resolve({ kind: "timeout" });
			}, LOGIN_SETTLE_MS);
			unsubscribe = subscribe((event) => {
				if (event.type !== completed && event.type !== failed) return;
				clearTimeout(timer);
				unsubscribe();
				if (event.type === failed) {
					resolve({ kind: "failed", reason: (event as { reason: string }).reason });
					return;
				}
				const completedEvent = event as { account_id?: string | null; expiry?: number | null };
				resolve({ kind: "completed", accountId: completedEvent.account_id ?? null, expiry: completedEvent.expiry ?? null });
				return;
			});
		});
	}
	const deadline = Date.now() + LOGIN_SETTLE_MS;
	while (Date.now() < deadline) {
		await new Promise<void>((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
		const status = await statusRequest();
		if (status?.signedIn) return { kind: "completed", accountId: status.accountId ?? null, expiry: status.expiresAt ?? null };
	}
	return { kind: "timeout" };
}

/** Apply the newly authorized provider and a catalog-backed model so the
 *  next turn does not keep using an API-key provider/model combination. */
async function activateProvider(host: FeatureHost, provider: Provider | "hermes"): Promise<void> {
	let model = PROVIDER_DEFAULT_MODEL[provider];
	const providerId = provider === "opencode" ? "opencode-go" : provider === "claude" ? "claude-code" : provider;
	try {
		const catalog = await host.request<ModelsListResult>("models.list", { provider: providerId });
		const first = catalog.models.find((entry) => entry.id);
		if (first?.id) model = first.id;
	} catch {
		// The provider default is still a valid fallback.
	}
	try {
		const providerResult = await host.request<ConfigSetResult>("config.set", {
			key: "provider",
			value: providerId,
			persist: true,
		});
		host.onConfig(providerResult);
		const modelResult = await host.request<ConfigSetResult>("config.set", {
			key: "model",
			value: model,
			persist: true,
		});
		host.onConfig(modelResult);
		const session = host.session();
		if (session) {
			await host.request("session.setModel", { sessionId: session.id, model, provider: providerId });
		}
		host.print(`Active provider: ${providerId} · model: ${model}`, "success");
	} catch {
		host.print(`Signed in. Choose a ${providerId} model with /models to use the account.`, "warning");
	}
}

async function signInChatGPT(host: FeatureHost): Promise<void> {
	const { url } = await host.request<ChatGPTLoginResult>("auth.chatgpt.login", {});
	host.print(`Open this in your browser to sign in with OpenAI:\n${url}\nWaiting for the sign-in to complete…`, "plain");
	const outcome = await waitForOutcome(host, "chatgpt", async () => {
		const result = await host.request<ChatGPTStatusResult>("auth.chatgpt.status");
		return {
			signedIn: result.status.signedIn,
			source: result.status.source,
			expired: result.status.expired,
			expiresAt: result.status.expiresAt,
			accountId: result.status.accountId,
		};
	});
	if (outcome.kind === "timeout") {
		host.print("The sign-in window closed without a callback. Run /login chatgpt sign-in to try again.", "warning");
		return;
	}
	if (outcome.kind === "failed") {
		host.print(failureText("chatgpt", outcome.reason), "error");
		return;
	}
	const account = outcome.accountId ? ` (${outcome.accountId})` : "";
	const expiry =
		outcome.expiry === null ? "" : ` Access token expires ${formatAuthExpiry(outcome.expiry)}.`;
	host.print(
		`Signed in to OpenAI${account}.${expiry} Choose a ChatGPT model with /models to use the account.`,
		"success",
	);
	await activateProvider(host, "chatgpt");
}

/** Copy and provider-specific device-flow wording for a subscription sign-in. */
interface SubscriptionSignIn {
	provider: "grok" | "copilot" | "opencode";
	/** Provider name in success copy ("GitHub Copilot", "OpenCode Go"). */
	label: string;
	/** Short provider name in the timeout hint ("Copilot", "OpenCode Go"). */
	timeoutLabel: string;
	pending: string;
	prompt(started: SubscriptionLoginResult): string;
}

/**
 * Shared device-flow sign-in: start, show the code, wait for the gateway's
 * completion event, then pin the provider. Provider-specific text stays in
 * the descriptor so the flows cannot drift apart.
 */
async function signInSubscription(host: FeatureHost, config: SubscriptionSignIn): Promise<void> {
	const started = await host.request<SubscriptionLoginResult>(`auth.${config.provider}.login`, {});
	if (started.pending) {
		host.print(config.pending, "plain");
		return;
	}
	host.print(config.prompt(started), "plain");
	const outcome = await waitForOutcome(host, config.provider, async () => {
		const result = await host.request<SubscriptionStatusResult>(`auth.${config.provider}.status`);
		return result.status;
	});
	if (outcome.kind === "timeout") {
		host.print(`${config.timeoutLabel} sign-in timed out. Run /login ${config.provider} sign-in to try again.`, "warning");
		return;
	}
	if (outcome.kind === "failed") {
		host.print(failureText(config.provider, outcome.reason), "error");
		return;
	}
	host.print(`Signed in to ${config.label}${outcome.accountId ? ` (${outcome.accountId})` : ""}.`, "success");
	await activateProvider(host, config.provider);
}

async function signInGrok(host: FeatureHost): Promise<void> {
	await signInSubscription(host, {
		provider: "grok",
		label: "Grok",
		timeoutLabel: "Grok",
		pending: "A Grok sign-in is already waiting for approval.",
		prompt: (started) =>
			`Open this in your browser to approve Grok:\n${started.url ?? ""}\nCode: ${started.userCode ?? ""}\nWaiting for approval…`,
	});
}

async function signInCopilot(host: FeatureHost): Promise<void> {
	await signInSubscription(host, {
		provider: "copilot",
		label: "GitHub Copilot",
		timeoutLabel: "Copilot",
		pending: "A Copilot sign-in is already waiting for approval.",
		prompt: (started) =>
			`Open ${started.url ?? "https://github.com/login/device"} and enter code: ${started.userCode ?? ""}\nWaiting for approval…`,
	});
}

async function signInOpenCode(host: FeatureHost): Promise<void> {
	await signInSubscription(host, {
		provider: "opencode",
		label: "OpenCode Go",
		timeoutLabel: "OpenCode Go",
		pending: "An OpenCode Go sign-in is already waiting for approval.",
		prompt: (started) =>
			`Open this URL to sign in to OpenCode Go:\n${started.url ?? ""}\nDevice code: ${started.userCode ?? ""}\nWaiting for approval…`,
	});
}

async function signInClaude(host: FeatureHost): Promise<void> {
	const started = await host.request<{
		started: boolean;
		message: string;
		command?: string;
		status: SubscriptionStatus;
	}>("auth.claude.login", {});
	host.print(started.message, "plain");
	if (started.status?.signedIn) {
		await activateProvider(host, "claude");
		return;
	}
	if (!started.started && started.status?.installed === false) {
		return;
	}
	const deadline = Date.now() + 300_000;
	let signedIn = false;
	let lastStatus: SubscriptionStatus | null = started.status ?? null;
	while (Date.now() < deadline) {
		await new Promise<void>((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
		try {
			const result = await host.request<SubscriptionStatusResult>("auth.claude.status");
			lastStatus = result.status;
			if (result.status?.signedIn) {
				signedIn = true;
				break;
			}
		} catch {
			// Transient status failures keep polling until the deadline.
		}
	}
	if (signedIn) {
		host.print(`Signed in to Claude Code${lastStatus?.version ? ` v${lastStatus.version}` : ""}.`, "success");
		await activateProvider(host, "claude");
		return;
	}
	host.print("Claude Code sign-in timed out. Run /login claude sign-in to try again.", "warning");
}

async function importCodex(host: FeatureHost): Promise<void> {
	const result = await host.request<ChatGPTImportResult>("auth.chatgpt.importCodex", {});
	if (result.imported) {
		host.print(`Imported the Codex CLI's OpenAI credentials.\n${renderAuthStatus(result.status)}`, "success");
		await activateProvider(host, "chatgpt");
		return;
	}
	host.print("Nothing imported: no Codex CLI credentials at ~/.codex/login.json, or Machina already has its own tokens.", "warning");
}

async function importCopilot(host: FeatureHost): Promise<void> {
	const result = await host.request<{ imported: boolean; status: SubscriptionStatus }>("auth.copilot.importGh", {});
	if (result.imported) {
		host.print(`Imported the GitHub CLI credential.\n${renderCopilotStatus(result.status)}`, "success");
		await activateProvider(host, "copilot");
		return;
	}
	host.print("Nothing imported: no gh CLI credential found, or Machina already has its own Copilot token.", "warning");
}

async function signOut(host: FeatureHost, provider: Provider): Promise<void> {
	const method = `auth.${provider}.logout`;
	const result = await host.request<{ removed: boolean; status?: SubscriptionStatus }>(method, {});
	if (provider === "chatgpt") {
		if (result.removed) {
			host.print(
				"Signed out; Machina's OpenAI token store was removed. Codex CLI credentials (~/.codex/login.json) were left untouched.",
				"success",
			);
		} else {
			host.print("Already signed out — Machina has no OpenAI token store to remove.", "plain");
		}
		if (result.status?.signedIn && result.status.source === "codex") {
			host.print(
				"Codex CLI credentials remain and are imported automatically on the next chatgpt call.",
				"plain",
			);
		}
		return;
	}
	const label = provider === "opencode" ? "OpenCode Go" : provider === "claude" ? "Claude Code" : provider;
	if (result.removed) host.print(`Signed out of ${label}.`, "success");
	else host.print(`Already signed out of ${label}.`, "plain");
}

async function providerStatus(host: FeatureHost, provider: Provider): Promise<SubscriptionStatus | null> {
	if (provider === "kiro") return null;
	if (provider === "chatgpt") {
		try {
			const result = await host.request<ChatGPTStatusResult>("auth.chatgpt.status");
			return {
				signedIn: result.status.signedIn,
				source: result.status.source,
				expired: result.status.expired,
				expiresAt: result.status.expiresAt,
				accountId: result.status.accountId,
				lastRefresh: result.status.lastRefresh,
			};
		} catch {
			return null;
		}
	}
	try {
		const result = await host.request<SubscriptionStatusResult>(`auth.${provider}.status`);
		return result.status;
	} catch {
		return null;
	}
}

function providerLabel(provider: Provider, status: SubscriptionStatus | null): string {
	const state = status?.signedIn ? `signed in${status.accountId ? ` as ${status.accountId}` : ""}` : "signed out";
	if (provider === "chatgpt") return `ChatGPT subscription — ${state}`;
	if (provider === "grok") return `Grok subscription — ${state}`;
	if (provider === "opencode") return `OpenCode Go — ${state}`;
	if (provider === "claude") return `Claude Code — ${state}${status?.version ? ` (v${status.version})` : ""}`;
	if (provider === "kiro") return "Kiro account — local proxy";
	return `GitHub Copilot — ${state}`;
}

function providerDisplayName(provider: Provider): string {
	if (provider === "chatgpt") return "ChatGPT";
	if (provider === "grok") return "Grok";
	if (provider === "copilot") return "GitHub Copilot";
	if (provider === "opencode") return "OpenCode Go";
	if (provider === "claude") return "Claude Code";
	return "Kiro";
}

function kiroProviderLabel(status: KiroGatewayStatus | null): string {
	if (!status) return "Kiro account — status unavailable";
	if (status.reachable) return `Kiro account — local proxy running${status.managed ? " (managed)" : ""}`;
	if (status.state === "starting") return "Kiro account — local proxy starting";
	if (status.state === "error") return "Kiro account — local proxy error";
	if (status.loginDetected) return "Kiro account — login database detected, proxy stopped";
	if (status.cliInstalled) return "Kiro account — CLI installed, not signed in";
	return "Kiro account — not configured";
}

function errorText(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

async function showKiroStatus(host: FeatureHost): Promise<void> {
	const status = await kiroStatus(host);
	if (!status) {
		host.print("Kiro account: gateway status unavailable.", "warning");
		return;
	}
	host.print(
		[
			renderKiroStatus(status),
			"",
			"Actions: /login kiro start · /login kiro stop · /login kiro usage · /login kiro setup",
			"Community interop only; see docs/KIRO_PROXY.md and review Kiro's terms.",
		].join("\n"),
		"plain",
	);
}

export function renderKiroUsage(usage: KiroUsage): string {
	const amount = (value: number) =>
		value.toLocaleString("en-US", { maximumFractionDigits: 2 });
	const unit = usage.unit || "Credits";
	const reset = usage.nextResetAt
		? new Date(usage.nextResetAt).toLocaleDateString("en-US", {
				year: "numeric",
				month: "short",
				day: "numeric",
			})
		: "unknown";
	const lines = [
		`Kiro usage: ${amount(usage.used)} / ${amount(usage.limit)} ${unit} used (${usage.percentUsed.toFixed(2)}%)`,
		`Remaining: ${amount(usage.remaining)} ${unit} · resets ${reset}`,
		`Plan: ${usage.subscription}${usage.plan ? ` (${usage.plan})` : ""}`,
	];
	if (usage.stale) lines.push("Values are cached; the last upstream refresh failed.");
	return lines.join("\n");
}

async function showKiroUsage(host: FeatureHost): Promise<void> {
	host.print("Reading Kiro usage…", "plain");
	let result: KiroUsageResult;
	try {
		result = await host.request<KiroUsageResult>("auth.kiro.usage", {});
	} catch (error) {
		host.print(`Kiro usage unavailable: ${errorText(error)}`, "error");
		return;
	}
	host.print(renderKiroUsage(result.usage), "plain");
	try {
		const fallback = await host.request<KiroFallback>("auth.kiro.fallback", {});
		host.print(
			fallback.provider && fallback.model
				? `Fallback when exhausted: ${fallback.provider} / ${fallback.model}`
				: fallback.reason ?? "No Kiro fallback provider is available.",
			fallback.provider ? "plain" : "warning",
		);
	} catch (error) {
		host.print(`Kiro fallback unavailable: ${errorText(error)}`, "warning");
	}
	if (result.usage.remaining <= 0) {
		host.print(
			"Kiro credits are exhausted. Machina will switch this chat to the fallback on the next failed Kiro turn.",
			"warning",
		);
	}
}

async function startKiro(host: FeatureHost): Promise<void> {
	host.print("Starting the local Kiro gateway…", "plain");
	let result: KiroStartResult;
	try {
		result = await host.request<KiroStartResult>("auth.kiro.start", {});
	} catch (error) {
		host.print(`Kiro gateway did not start: ${errorText(error)}`, "error");
		return;
	}
	if (result.ready) {
		host.print(
			result.started ? "Kiro local proxy is running." : "Kiro local proxy was already running.",
			"success",
		);
		await activateProvider(host, "kiro");
		return;
	}
	host.print(
		`Kiro gateway start did not become ready.\n${renderKiroStatus(result.status)}`,
		"warning",
	);
}

async function stopKiro(host: FeatureHost): Promise<void> {
	let result: KiroStopResult;
	try {
		result = await host.request<KiroStopResult>("auth.kiro.stop", {});
	} catch (error) {
		host.print(`Kiro gateway did not stop: ${errorText(error)}`, "error");
		return;
	}
	if (result.stopped) {
		host.print("Kiro local proxy stopped.", "success");
		return;
	}
	host.print(
		`Kiro local proxy was not stopped (only a process Machina started can be stopped).\n${renderKiroStatus(result.status)}`,
		"warning",
	);
}

async function setupKiro(host: FeatureHost): Promise<void> {
	host.print("Setting up the Kiro gateway — installing it if needed. This is the only step.", "plain");
	let result: { installed: boolean; installing: boolean; message: string; result: KiroStartResult | null };
	try {
		result = await host.request("auth.kiro.setup", {});
	} catch (error) {
		host.print(`Kiro setup did not complete: ${errorText(error)}`, "error");
		return;
	}
	if (result.installing) {
		host.print(result.message, "plain");
		return;
	}
	if (result.message) {
		host.print(result.message, "warning");
		return;
	}
	if (result.result?.ready) {
		host.print("Kiro gateway is set up and running.", "success");
		await activateProvider(host, "kiro");
		return;
	}
	host.print("Kiro gateway installed, but it did not become ready yet. Run /login kiro status.", "warning");
}

interface HermesStatus {
	installed: boolean;
	binary: string | null;
	running: boolean;
	owned: boolean;
	port: number;
	base_url: string;
	provider: string;
	readyProviders: string[];
	error: string | null;
}

async function hermesStatus(host: FeatureHost): Promise<HermesStatus | null> {
	try {
		const result = await host.request<{ status: HermesStatus }>("auth.hermes.status", {});
		return result.status;
	} catch {
		return null;
	}
}

function hermesLabel(status: HermesStatus | null): string {
	if (!status) return "Hermes proxy — status unavailable";
	if (status.running) return `Hermes proxy — running on port ${status.port}${status.owned ? " (managed)" : ""}`;
	if (!status.installed) return "Hermes proxy — not installed";
	if (status.readyProviders.length) return "Hermes proxy — signed in, proxy stopped";
	return "Hermes proxy — installed, sign-in required";
}

export function renderHermesStatus(status: HermesStatus): string {
	const lines = [
		`Hermes proxy: ${status.running ? "running" : "stopped"} on port ${status.port}${status.owned ? " (managed by Machina)" : ""}.`,
		`  Binary: ${status.binary ?? "not found"}`,
		`  Signed-in upstreams: ${status.readyProviders.length ? status.readyProviders.join(", ") : "none"}`,
	];
	if (status.provider) lines.push(`  Active upstream: ${status.provider}`);
	if (status.error) lines.push(`  ${status.error}`);
	return lines.join("\n");
}

async function setupHermes(host: FeatureHost): Promise<void> {
	host.print("Setting up Hermes — install if needed, sign in, then start the proxy. This is the only step.", "plain");
	let result: { started: boolean; message: string; status: HermesStatus };
	try {
		result = await host.request("auth.hermes.setup", { provider: "auto" });
	} catch (error) {
		host.print(`Hermes setup did not complete: ${errorText(error)}`, "error");
		return;
	}
	// Background install / OAuth handoff is not success yet: only claim it
	// once the proxy actually answers.
	host.print(result.message, result.status.running ? "success" : result.started ? "plain" : "warning");
	if (result.status.running) await activateProvider(host, "hermes");
}

async function startHermes(host: FeatureHost): Promise<void> {
	let result: { started: boolean; message: string; status: HermesStatus };
	try {
		result = await host.request("auth.hermes.start", {});
	} catch (error) {
		host.print(`Hermes proxy did not start: ${errorText(error)}`, "error");
		return;
	}
	if (result.status.running) {
		host.print(result.message, "success");
		await activateProvider(host, "hermes");
		return;
	}
	host.print(`${result.message}\n${renderHermesStatus(result.status)}`, "warning");
}

async function stopHermes(host: FeatureHost): Promise<void> {
	let result: { stopped: boolean; message: string; status: HermesStatus };
	try {
		result = await host.request("auth.hermes.stop", {});
	} catch (error) {
		host.print(`Hermes proxy did not stop: ${errorText(error)}`, "error");
		return;
	}
	host.print(result.message, result.stopped ? "success" : "warning");
}

async function hermesMenu(host: FeatureHost): Promise<void> {
	const status = await hermesStatus(host);
	const items: Array<{ value: string; label: string; description?: string }> = [
		{
			value: "setup",
			label: status?.installed ? "Set up or sign in again" : "Set up Hermes (install + sign in + start)",
			description: "One action: installs the official CLI if needed, opens sign-in, starts the proxy",
		},
	];
	if (!status?.running) {
		items.push({ value: "start", label: "Start the Hermes proxy", description: "Start it now if an upstream is signed in" });
	}
	if (status?.running && status.owned) {
		items.push({ value: "stop", label: "Stop the Hermes proxy", description: "Stop only the process Machina started" });
	}
	items.push({ value: "status", label: "Show status" });
	const choice = await host.pick(`${hermesLabel(status)} — choose an action`, items);
	if (!choice) return;
	if (choice.value === "setup") await setupHermes(host);
	else if (choice.value === "start") await startHermes(host);
	else if (choice.value === "stop") await stopHermes(host);
	else {
		const latest = await hermesStatus(host);
		host.print(latest ? renderHermesStatus(latest) : "Hermes proxy status unavailable.", "plain");
	}
}

async function kiroMenu(host: FeatureHost): Promise<void> {
	const status = await kiroStatus(host);
	const running = status?.reachable === true;
	const items: Array<{ value: string; label: string; description?: string }> = [];
	if (!running) {
		items.push({
			value: "start",
			label: "Start the Kiro local proxy",
			description: status?.launchConfigured
				? "Launch the configured gateway and use Kiro"
				: "A configured gateway checkout is required first",
		});
	}
	if (running && status?.managed) {
		items.push({ value: "stop", label: "Stop the Kiro local proxy", description: "Stop the child Machina started" });
	}
	items.push({
		value: "setup",
		label: status?.launchConfigured ? "Set up and start the gateway" : "Set up the Kiro gateway automatically",
		description: "Installs the checkout and dependencies if needed, then starts it",
	});
	items.push({ value: "usage", label: "Show Kiro usage and remaining credits" });
	items.push({ value: "status", label: "Show status" });
	const choice = await host.pick(`${kiroProviderLabel(status)} — choose an action`, items);
	if (!choice) return;
	await dispatch(host, "kiro", String(choice.value));
}

async function providerMenu(host: FeatureHost, provider: Provider): Promise<void> {
	if (provider === "kiro") {
		await kiroMenu(host);
		return;
	}
	const status = await providerStatus(host, provider);
	const signedIn = status?.signedIn === true;
	const name = providerDisplayName(provider);
	const signInDescription =
		provider === "claude"
			? "Runs Claude Code's own sign-in command in a terminal window"
			: signedIn
				? "Re-run authorization and replace the stored token"
				: "Browser/device authorization";
	const items: Array<{ value: string; label: string; description?: string }> = [
		{
			value: "sign-in",
			label: signedIn ? `Sign in again to ${name}` : `Sign in to ${name}`,
			description: signInDescription,
		},
	];
	if (signedIn) {
		items.push({
			value: "sign-out",
			label: `Sign out of ${name}`,
			description: provider === "claude" ? "Runs Claude Code's own logout command" : "Remove Machina's token store for this provider",
		});
	}
	items.push({ value: "status", label: "Show status" });
	if (provider === "chatgpt") items.push({ value: "import-codex", label: "Import Codex CLI credentials" });
	if (provider === "copilot") items.push({ value: "import-gh", label: "Import gh CLI credentials" });
	const choice = await host.pick(`${providerLabel(provider, status)} — choose an action`, items);
	if (!choice) return;
	await dispatch(host, provider, String(choice.value));
}

async function openAuthMenu(host: FeatureHost): Promise<void> {
	// Paint instantly. Status probes (Kiro's TCP/CLI check and Hermes'
	// `hermes proxy status` subprocess) run only after a row is chosen or
	// for the explicit /login status card; the main menu must never wait on
	// them.
	const items = [
		{ value: "chatgpt", label: "ChatGPT subscription", description: "OpenAI account — sign in or manage status" },
		{ value: "grok", label: "Grok subscription", description: "xAI Grok account — sign in or manage status" },
		{ value: "copilot", label: "GitHub Copilot", description: "GitHub Copilot seat — sign in or manage status" },
		{ value: "opencode", label: "OpenCode Go", description: "OpenCode Go subscription — sign in or manage status" },
		{ value: "claude", label: "Claude Code", description: "Claude Pro/Max or Claude Code login — sign in or manage status" },
		{ value: "kiro", label: "Kiro account — local proxy", description: "Kiro through a local OpenAI-compatible proxy (community interop)" },
		{ value: "hermes", label: "Hermes proxy — local proxy", description: "Hermes local proxy (Nous Portal / xAI OAuth) — one-click setup" },
		{ value: "status", label: "Show all sign-in statuses", description: "Fetch status for every account (may take a moment)" },
	];
	const choice = await host.pick("Accounts — sign in, or set up the Kiro/Hermes local proxies", items);
	if (!choice) return;
	if (choice.value === "status") {
		await showStatus(host);
		return;
	}
	if (choice.value === "hermes") {
		await hermesMenu(host);
		return;
	}
	await providerMenu(host, choice.value as Provider);
}

async function dispatchHermes(host: FeatureHost, sub: string): Promise<void> {
	const command = sub || "menu";
	if (command === "menu") return hermesMenu(host);
	if (command === "setup" || command === "sign-in" || command === "login") return setupHermes(host);
	if (command === "start") return startHermes(host);
	if (command === "stop") return stopHermes(host);
	if (command === "status") return showStatus(host, "hermes");
	throw new Error(`Unknown /login hermes option "${command}". Try: status, setup, start, stop.`);
}

async function dispatch(host: FeatureHost, provider: Provider, sub: string): Promise<void> {
	const command = sub || "menu";
	if (provider === "kiro") {
		if (command === "menu") {
			await kiroMenu(host);
			return;
		}
		if (command === "status") {
			await showKiroStatus(host);
			return;
		}
		if (command === "usage") {
			await showKiroUsage(host);
			return;
		}
		if (command === "start") {
			await startKiro(host);
			return;
		}
		if (command === "stop") {
			await stopKiro(host);
			return;
		}
		if (command === "setup") {
			await setupKiro(host);
			return;
		}
		if (command === "sign-in" || command === "login") {
			host.print(
				"Kiro sign-in is handled by the official CLI, not Machina. Run `kiro-cli login`, then /login kiro start. See /login kiro setup.",
				"plain",
			);
			return;
		}
		throw new Error(
			`Unknown /login kiro option "${command}". Try: status, start, stop, setup.`,
		);
	}
	if (command === "menu") {
		await providerMenu(host, provider);
		return;
	}
	if (command === "status") {
		await showStatus(host, provider);
		return;
	}
	if (command === "sign-in" || command === "login") {
		if (provider === "chatgpt") await signInChatGPT(host);
		else if (provider === "grok") await signInGrok(host);
		else if (provider === "copilot") await signInCopilot(host);
		else if (provider === "claude") await signInClaude(host);
		else await signInOpenCode(host);
		return;
	}
	if (provider === "chatgpt" && command === "import-codex") {
		await importCodex(host);
		return;
	}
	if (provider === "copilot" && command === "import-gh") {
		await importCopilot(host);
		return;
	}
	if (command === "sign-out" || command === "logout") {
		await signOut(host, provider);
		return;
	}
	throw new Error(`Unknown /login ${provider} option "${command}". Try: status, sign-in, sign-out${provider === "chatgpt" ? ", import-codex" : provider === "copilot" ? ", import-gh" : ""}.`);
}

export const authCommand: Command = {
	name: "login",
	description: "Sign in to a provider, or manage its credentials",
	argumentHint: "[provider] [action]",
	getArgumentCompletions: options(SUBCOMMANDS),
	async run(args, host) {
		const [sub, rest] = splitSub(args);
		switch (sub) {
			case "":
				await openAuthMenu(host);
				return;
			case "status":
				await showStatus(host);
				return;
			case "chatgpt":
			case "openai":
				await dispatch(host, "chatgpt", rest);
				return;
			case "grok":
				await dispatch(host, "grok", rest);
				return;
			case "copilot":
				await dispatch(host, "copilot", rest);
				return;
			case "opencode":
				await dispatch(host, "opencode", rest);
				return;
			case "claude":
			case "claude-code":
				await dispatch(host, "claude", rest);
				return;
			case "kiro":
				await dispatch(host, "kiro", rest);
				return;
			case "hermes":
				await dispatchHermes(host, rest);
				return;
			case "sign-in":
			case "login":
				await signInChatGPT(host);
				return;
			case "import-codex":
				await importCodex(host);
				return;
			case "sign-out":
			case "logout":
				await signOut(host, "chatgpt");
				return;
			default:
				throw new Error(
					`Unknown /login option "${sub}". Try: status, sign-in, import-codex, sign-out, or chatgpt/grok/copilot/opencode/claude/kiro/hermes.`,
				);
		}
	},
};
