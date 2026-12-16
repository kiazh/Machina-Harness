// /login: the ChatGPT-account sign-in command surface. The gateway is faked;
// no network, no browser, and no token material anywhere in the flow.

import assert from "node:assert/strict";
import { test } from "node:test";
import type { SelectItem } from "@earendil-works/pi-tui";
import { parseCommand } from "../src/commands.ts";
import {
	authCommand,
	formatAuthExpiry,
	renderAuthStatus,
	renderKiroStatus,
	renderKiroUsage,
} from "../src/features/auth.ts";
import {
	type FeatureHost,
	type NoticeKind,
	runCommand,
	SLASH_COMMANDS,
} from "../src/features/index.ts";
import type { AskTextOptions, OAuthProgressHandle, OAuthProgressOptions } from "../src/features/types.ts";
import type {
	ChatGPTAuthStatus,
	GatewayEvent,
	KiroGatewayStatus,
	KiroUsage,
	SessionInfo,
} from "../src/protocol.ts";

const SESSION: SessionInfo = {
	id: "11111111-2222-3333-4444-555555555555",
	title: "current",
	model: "m",
	provider: "openrouter",
	status: "active",
	lastActivity: null,
};

const SIGNED_IN: ChatGPTAuthStatus = {
	signedIn: true,
	source: "machina",
	expired: false,
	expiresAt: 1_800_000_000,
	accountId: "acct-ui",
	lastRefresh: "2026-10-14T00:00:00Z",
};

const SIGNED_OUT: ChatGPTAuthStatus = {
	signedIn: false,
	source: null,
	expired: null,
	expiresAt: null,
	accountId: null,
	lastRefresh: null,
};

const KIRO_STOPPED: KiroGatewayStatus = {
	cliInstalled: true,
	loginDetected: true,
	reachable: false,
	managed: false,
	state: "stopped",
	baseUrl: "http://127.0.0.1:8000/v1",
	autostart: true,
	launchConfigured: true,
	detail: "Kiro login detected. Start the local gateway with /login kiro start.",
	logPath: "/x/.machina/logs/kiro-gateway.log",
};

const KIRO_RUNNING: KiroGatewayStatus = {
	...KIRO_STOPPED,
	reachable: true,
	managed: true,
	state: "running",
	detail: "Local gateway is running (started by Machina).",
};

const KIRO_USAGE: KiroUsage = {
	subscription: "KIRO STUDENT",
	plan: "Q_DEVELOPER_STANDALONE_STUDENT",
	used: 37.5,
	limit: 1000,
	remaining: 962.5,
	percentUsed: 3.75,
	unit: "Credits",
	nextResetAt: "2026-12-01T00:00:00+00:00",
	stale: false,
};

class AuthFakeHost implements FeatureHost {
	calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	printed: Array<{ text: string; kind: NoticeKind }> = [];
	responses: Record<string, unknown | ((params: Record<string, unknown>) => unknown)> = {};
	handlers = new Set<(event: GatewayEvent) => void>();

	async request<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
		this.calls.push({ method, params });
		const response = this.responses[method];
		if (response === undefined) throw new Error(`unexpected request ${method}`);
		return (typeof response === "function"
			? (response as (p: Record<string, unknown>) => unknown)(params)
			: response) as T;
	}
	print(text: string, kind: NoticeKind = "info") {
		this.printed.push({ text, kind });
	}
	printMarkdown(_text: string) {}
	session() {
		return SESSION;
	}
	async submitTurn(_text: string) {}
	switchTo(_session: SessionInfo, _history: never[]) {}
	updateSession(_session: SessionInfo) {}
	async pick(_title: string, items: SelectItem[]) {
		return items[0];
	}
	async pickMany(_title: string, _items: SelectItem[]) {
		return undefined;
	}
	async pickTheme() {
		return undefined;
	}
	async askText(_options: AskTextOptions): Promise<string | undefined> {
		return undefined;
	}
	async inspectOutput(_toolId?: string) {}
	profileId() {
		return "default";
	}
	setProfile(_userId: string) {}
	sessionAgent() {
		return undefined;
	}
	async writeFile(path: string, _text: string) {
		return `/abs/${path}`;
	}
	onConfig(_result: unknown) {}
	clear() {}
	restyle() {}
	async exit() {}
	showOAuthProgress(_options: OAuthProgressOptions): OAuthProgressHandle {
		return { update() {}, dispose() {} };
	}
	onGatewayEvent(handler: (event: GatewayEvent) => void): () => void {
		this.handlers.add(handler);
		return () => {
			this.handlers.delete(handler);
		};
	}
	emit(event: GatewayEvent): void {
		for (const handler of [...this.handlers]) handler(event);
	}
	text(): string {
		return this.printed.map((item) => item.text).join("\n");
	}
}

const run = (text: string, host: AuthFakeHost) => runCommand(parseCommand(text)!, host);

const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

function completedEvent(accountId: string | null, expiry: number | null): GatewayEvent {
	return {
		protocolVersion: 2,
		sessionId: "",
		turnId: "",
		type: "auth.chatgpt.completed",
		account_id: accountId,
		expiry,
	};
}

function failedEvent(reason: string): GatewayEvent {
	return { protocolVersion: 2, sessionId: "", turnId: "", type: "auth.chatgpt.failed", reason };
}

// ─── status card ─────────────────────────────────────────────────────────────


test("/login (bare) prints the signed-in status card with actions", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.status"] = { status: SIGNED_IN };
	host.responses["auth.kiro.status"] = { status: KIRO_STOPPED };
	await run("/login status", host);
	assert.equal(host.calls[0]!.method, "auth.chatgpt.status");
	assert.deepEqual(
		host.calls.slice(1).map((call) => call.method),
		[
			"auth.grok.status",
			"auth.copilot.status",
			"auth.opencode.status",
			"auth.claude.status",
			"auth.kiro.status",
			"auth.hermes.status",
		],
	);
	const text = host.text();
	assert.match(text, /signed in via Machina token store/);
	assert.match(text, /acct-ui/);
	assert.match(text, /Expires:?\s+2027-01-15T08:00:00Z/);
	assert.match(text, /Last refresh:?\s+2026-10-14T00:00:00Z/);
	assert.match(text, /Kiro account: local proxy stopped/);
	assert.match(text, /Actions: \/login sign-in · \/login import-codex · \/login sign-out/);
});

test("/login status reports an honest signed-out state", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.status"] = { status: SIGNED_OUT };
	await run("/login status", host);
	assert.match(host.text(), /not signed in/);
	assert.match(host.text(), /\/login sign-in/);
});

test("/login reports an expired token honestly", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.status"] = {
		status: { ...SIGNED_IN, source: "codex", expired: true },
	};
	await run("/login status", host);
	assert.match(host.text(), /signed in via Codex CLI credentials \(expired — refreshes on next use\)/);
});

// ─── sign-in ─────────────────────────────────────────────────────────────────


test("/login sign-in prints the URL and settles on the completed event", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.login"] = { url: "https://auth.example/x?state=s", state: "s" };
	const pending = run("/login sign-in", host);
	await flush();
	assert.deepEqual(host.calls[0], { method: "auth.chatgpt.login", params: {} });
	assert.match(host.text(), /Open this in your browser/);
	assert.match(host.text(), /https:\/\/auth\.example\/x\?state=s/);
	assert.match(host.text(), /Waiting for the sign-in/);

	host.emit(completedEvent("acct-ui", 1_800_000_000));
	await pending;
	assert.match(host.text(), /Signed in to OpenAI \(acct-ui\)/);
	assert.match(host.text(), /expires 2027-01-15T08:00:00Z/);
	assert.match(host.text(), /Choose a ChatGPT model with \/models to use the account/);
	assert.equal(host.handlers.size, 0, "the settle subscription must be released");
});

test("/login login is an alias with the same RPC", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.login"] = { url: "https://auth.example/y", state: "s" };
	const pending = run("/login login", host);
	await flush();
	host.emit(completedEvent(null, null));
	await pending;
	assert.equal(host.calls[0]!.method, "auth.chatgpt.login");
	assert.match(host.text(), /Signed in to OpenAI\./);
});

test("/login sign-in surfaces a failed event with guidance", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.login"] = { url: "https://auth.example/z", state: "s" };
	const pending = run("/login sign-in", host);
	await flush();
	host.emit(failedEvent("timeout"));
	await pending;
	assert.match(host.text(), /timed out before the browser callback/);
	assert.equal(host.handlers.size, 0);
});

test("/login sign-in matches its own events only", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.login"] = { url: "https://auth.example/w", state: "s" };
	const pending = run("/login sign-in", host);
	await flush();
	host.emit({ protocolVersion: 2, sessionId: "other", turnId: "t", type: "usage", tokens: 1 });
	host.emit({ protocolVersion: 2, sessionId: "other", turnId: "t", type: "message.delta", text: "hi" });
	host.emit(completedEvent("acct-ui", null));
	await pending;
	assert.match(host.text(), /Signed in to OpenAI \(acct-ui\)/);
});

// ─── import / sign-out ───────────────────────────────────────────────────────


test("/login import-codex reports the import and the resulting status", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.importCodex"] = { imported: true, status: SIGNED_IN };
	await run("/login import-codex", host);
	assert.equal(host.calls[0]!.method, "auth.chatgpt.importCodex");
	assert.equal(host.printed[0]!.kind, "success");
	assert.match(host.text(), /Imported the Codex CLI's OpenAI credentials/);
	assert.match(host.text(), /acct-ui/);
});

test("/login import-codex is honest when nothing was imported", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.importCodex"] = { imported: false, status: SIGNED_OUT };
	await run("/login import-codex", host);
	assert.equal(host.printed[0]!.kind, "warning");
	assert.match(host.text(), /Nothing imported/);
});

test("/login sign-out reports the removal and codex files left alone", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.logout"] = {
		removed: true,
		status: { ...SIGNED_IN, source: "codex" },
	};
	await run("/login sign-out", host);
	assert.deepEqual(host.calls, [{ method: "auth.chatgpt.logout", params: {} }]);
	assert.match(host.text(), /token store was removed/);
	assert.match(host.text(), /Codex CLI credentials \(~\/\.codex\/login\.json\) were left untouched/);
	assert.match(host.text(), /Codex CLI credentials remain/);
});

test("/login logout alias reports an idempotent sign-out", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.logout"] = { removed: false, status: SIGNED_OUT };
	await run("/login logout", host);
	assert.equal(host.calls[0]!.method, "auth.chatgpt.logout");
	assert.match(host.text(), /Already signed out/);
});

test("unknown /login options are rejected with the available subcommands", async () => {
	const host = new AuthFakeHost();
	await run("/login nope", host);
	assert.match(host.text(), /Unknown \/login option "nope"/);
	assert.match(host.text(), /status, sign-in, import-codex, sign-out/);
});

// ─── completions and help wiring ─────────────────────────────────────────────


test("/login offers completion-friendly subcommands", async () => {
	const completions = (await authCommand.getArgumentCompletions!("")) ?? [];
	const values = completions.map((item) => item.value);
	assert.deepEqual(values, [
		"status",
		"chatgpt",
		"grok",
		"copilot",
		"opencode",
		"claude",
		"kiro",
		"hermes",
		"sign-in",
		"import-codex",
		"sign-out",
	]);
	const signIn = (await authCommand.getArgumentCompletions!("sign-i")) ?? [];
	assert.deepEqual(
		signIn.map((item) => item.value),
		["sign-in"],
	);
	const signOut = (await authCommand.getArgumentCompletions!("sign-o")) ?? [];
	assert.deepEqual(
		signOut.map((item) => item.value),
		["sign-out"],
	);
	assert.equal(await authCommand.getArgumentCompletions!("zzz"), null);
	assert.equal(await authCommand.getArgumentCompletions!("sign-in "), null);
	assert.ok(SLASH_COMMANDS.some((command) => command.name === "login"));
});

test("/provider points OpenAI-account models at /login", async () => {
	const host = new AuthFakeHost();
	host.responses["config.get"] = { config: { provider: "openrouter" }, secrets: [] };
	await run("/provider", host);
	assert.match(host.text(), /OpenAI account models need no API key — sign in with \/login/);
});

test("/keys list points OpenAI-account models at /login", async () => {
	const host = new AuthFakeHost();
	host.responses["secrets.list"] = { secrets: [], envFile: "/x/.env" };
	await run("/keys list", host);
	assert.match(host.text(), /OpenAI account models need no key — sign in with \/login/);
});

// ─── pure renderers ──────────────────────────────────────────────────────────


test("renderAuthStatus and formatAuthExpiry handle unknown values", () => {
	assert.equal(formatAuthExpiry(null), "unknown");
	assert.equal(formatAuthExpiry(0), "1970-01-01T00:00:00Z");
	assert.match(renderAuthStatus(SIGNED_OUT), /not signed in/);
	assert.match(renderAuthStatus(SIGNED_IN), /signed in via Machina token store/);
});

// ─── Grok and Copilot subscription surfaces ────────────────────────────────

test("/login grok sign-in waits for the device-flow event and activates the provider", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.grok.status"] = { status: { signedIn: false, source: null } };
	host.responses["auth.grok.login"] = {
		url: "https://accounts.x.ai/device",
		userCode: "ABCD-EFGH",
		verificationUri: "https://accounts.x.ai/device",
		expiresIn: 300,
	};
	host.responses["models.list"] = { provider: "grok", source: "models.dev", models: [{ id: "grok-4.7" }] };
	host.responses["config.set"] = { key: "provider", value: "grok" };
	host.responses["session.setModel"] = { sessionId: SESSION.id, model: "grok-4.7", provider: "grok" };
	const pending = run("/login grok sign-in", host);
	await flush();
	assert.match(host.text(), /ABCD-EFGH/);
	host.emit({
		protocolVersion: 2,
		sessionId: "",
		turnId: "",
		type: "auth.grok.completed",
		account_id: "grok-user",
		expiry: 1_800_000_000,
	});
	await pending;
	assert.match(host.text(), /Signed in to Grok/);
	assert.equal(host.handlers.size, 0);
});

test("/login copilot status is shown alongside the other providers", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.status"] = { status: SIGNED_OUT };
	host.responses["auth.grok.status"] = { status: { signedIn: false, source: null } };
	host.responses["auth.copilot.status"] = {
		status: { signedIn: true, source: "gh", accountId: "octocat", tokenFamily: "fine-grained" },
	};
	await run("/login status", host);
	assert.match(host.text(), /GitHub Copilot: signed in \(octocat, fine-grained\)/);
	assert.match(host.text(), /\/login grok/);
});

test("/login claude status reads the Claude Code CLI login state", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.claude.status"] = {
		status: {
			signedIn: true,
			installed: true,
			source: "claude-code",
			version: "2.1.150",
			authMethod: "oauth_token",
			apiProvider: "firstParty",
		},
	};
	await run("/login claude status", host);
	assert.deepEqual(host.calls.map((call) => call.method), ["auth.claude.status"]);
	const text = host.text();
	assert.match(text, /Claude Code: signed in v2\.1\.150 via oauth_token \(firstParty\)/);
});

test("/login claude sign-in activates the claude-code provider when already signed in", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.claude.login"] = {
		started: false,
		message: "Claude Code is already signed in.",
		command: "claude auth login",
		status: { signedIn: true, installed: true, version: "2.1.150" },
	};
	host.responses["models.list"] = {
		provider: "claude-code",
		source: "models.dev",
		models: [{ id: "sonnet", displayName: "Claude Sonnet" }],
	};
	host.responses["config.set"] = { key: "provider", value: "claude-code" };
	host.responses["session.setModel"] = {
		sessionId: "s1",
		model: "sonnet",
		provider: "claude-code",
	};
	await run("/login claude sign-in", host);
	assert.match(host.text(), /Claude Code is already signed in/);
	assert.match(host.text(), /Active provider: claude-code · model: sonnet/);
});

test("/login <provider> status reads only the requested provider", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.grok.status"] = { status: { signedIn: false, source: null } };
	await run("/login grok status", host);
	assert.deepEqual(host.calls.map((call) => call.method), ["auth.grok.status"]);
	assert.match(host.text(), /Grok subscription/);
	assert.doesNotMatch(host.text(), /ChatGPT subscription|GitHub Copilot|OpenCode Go/);
});

test("/login opencode status shows organization, expiry, and sign-in hint", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.opencode.status"] = {
		status: {
			signedIn: true,
			expired: false,
			expiresAt: 1_900_000_000,
			email: "user@example.test",
			orgId: "org-1",
			orgName: "Primary",
			accountId: "account-1",
			storagePath: "/private/login.json",
		},
	};
	await run("/login status", host);
	assert.match(host.text(), /OpenCode Go: signed in/);
	assert.match(host.text(), /user@example\.test/);
	assert.match(host.text(), /Primary \(org-1\)/);
	assert.match(host.text(), /Expires: 2030-03-17T17:46:40Z/);
	assert.match(host.text(), /\/login opencode/);

	const signedOut = new AuthFakeHost();
	signedOut.responses["auth.opencode.status"] = {
		status: {
			signedIn: false,
			expired: false,
			expiresAt: null,
			email: null,
			orgId: null,
			orgName: null,
			accountId: null,
			storagePath: "/private/login.json",
		},
	};
	await run("/login opencode status", signedOut);
	assert.match(signedOut.text(), /Run \/login opencode sign-in/);
});

test("/login opencode sign-in prints device details and activates the model", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.opencode.login"] = {
		url: "https://opencode.ai/verify?code=ABCD-EFGH",
		userCode: "ABCD-EFGH",
		verificationUri: "https://opencode.ai/verify",
		expiresIn: 300,
	};
	host.responses["models.list"] = { provider: "opencode-go", source: "models.dev", models: [] };
	host.responses["config.set"] = { key: "provider", value: "opencode-go" };
	host.responses["session.setModel"] = {
		sessionId: SESSION.id,
		model: "deepseek-v4.1-flash",
		provider: "opencode-go",
	};
	const pending = run("/login opencode sign-in", host);
	await flush();
	assert.ok(host.calls.some((call) => call.method === "auth.opencode.login"));
	assert.match(host.text(), /https:\/\/opencode\.ai\/verify\?code=ABCD-EFGH/);
	assert.match(host.text(), /Device code: ABCD-EFGH/);
	host.emit({
		protocolVersion: 2,
		sessionId: "",
		turnId: "",
		type: "auth.opencode.completed",
		account_id: "account-1",
		expiry: 1_900_000_000,
		org_id: "org-1",
	});
	await pending;
	assert.match(host.text(), /Signed in to OpenCode Go \(account-1\)/);
	assert.ok(host.calls.some((call) => call.method === "models.list" && call.params.provider === "opencode-go"));
	assert.ok(host.calls.some((call) => call.method === "config.set" && call.params.value === "opencode-go"));
	assert.ok(host.calls.some((call) => call.method === "config.set" && call.params.value === "deepseek-v4.1-flash"));
	assert.match(host.text(), /Active provider: opencode-go/);
	assert.match(host.text(), /model: deepseek-v4\.1-flash/);
	assert.equal(host.handlers.size, 0);
});

test("/login opencode sign-out calls the provider logout method", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.opencode.logout"] = {
		removed: true,
		status: { signedIn: false },
	};
	await run("/login opencode sign-out", host);
	assert.deepEqual(host.calls, [{ method: "auth.opencode.logout", params: {} }]);
	assert.match(host.text(), /Signed out of OpenCode Go/);
});

// ─── Kiro local-gateway lifecycle ───────────────────────────────────────────

test("/login kiro status is a single bounded RPC", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.kiro.status"] = { status: KIRO_STOPPED };
	await run("/login kiro status", host);
	assert.deepEqual(host.calls, [{ method: "auth.kiro.status", params: {} }]);
	const text = host.text();
	assert.match(text, /Kiro account: local proxy stopped/);
	assert.match(text, /Endpoint: http:\/\/127\.0\.0\.1:8000\/v1/);
	assert.match(text, /\/login kiro start/);
	assert.match(text, /Community interop only/);
});

test("/login kiro start launches the proxy and activates Kiro", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.kiro.start"] = {
		started: true,
		ready: true,
		status: KIRO_RUNNING,
	};
	host.responses["models.list"] = {
		provider: "kiro",
		source: "live",
		models: [{ id: "auto" }],
		fetchError: null,
	};
	host.responses["config.set"] = { key: "provider", value: "kiro" };
	host.responses["session.setModel"] = {
		sessionId: SESSION.id,
		model: "auto",
		provider: "kiro",
	};

	await run("/login kiro start", host);

	assert.equal(host.calls[0]!.method, "auth.kiro.start");
	assert.ok(host.calls.some((call) => call.method === "models.list"));
	assert.match(host.text(), /Kiro local proxy is running/);
	assert.match(host.text(), /Active provider: kiro/);
	assert.match(host.text(), /model: auto/);
});

test("/login kiro stop reports a managed stop", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.kiro.stop"] = { stopped: true, status: KIRO_STOPPED };
	await run("/login kiro stop", host);
	assert.equal(host.calls[0]!.method, "auth.kiro.stop");
	assert.match(host.text(), /Kiro local proxy stopped/);
});

test("/login kiro setup provisions and starts the gateway in one action", async () => {
	const setupHost = new AuthFakeHost();
	setupHost.responses["auth.kiro.setup"] = {
		installed: true,
		installing: false,
		message: "",
		result: { started: true, ready: true, status: KIRO_STOPPED },
	};
	await run("/login kiro setup", setupHost);
	assert.equal(setupHost.calls[0]!.method, "auth.kiro.setup");
	assert.match(setupHost.text(), /Kiro gateway is set up and running/);

	const installingHost = new AuthFakeHost();
	installingHost.responses["auth.kiro.setup"] = {
		installed: false,
		installing: true,
		message: "Installing the Kiro gateway in the background.",
		result: null,
	};
	await run("/login kiro setup", installingHost);
	assert.match(installingHost.text(), /Installing the Kiro gateway/);

	const loginHost = new AuthFakeHost();
	await run("/login kiro login", loginHost);
	assert.equal(loginHost.calls.length, 0);
	assert.match(loginHost.text(), /kiro-cli login/);
	assert.match(loginHost.text(), /\/login kiro start/);
});

test("/login hermes setup is one request and starts the proxy", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.hermes.setup"] = {
		started: true,
		message: "Hermes proxy started (nous) at http://127.0.0.1:8645/v1.",
		status: {
			installed: true,
			binary: "/usr/bin/hermes",
			running: true,
			owned: true,
			port: 8645,
			base_url: "http://127.0.0.1:8645/v1",
			provider: "nous",
			readyProviders: ["nous"],
			error: null,
		},
	};
	await run("/login hermes setup", host);
	assert.equal(host.calls[0]!.method, "auth.hermes.setup");
	assert.match(host.text(), /Hermes proxy started/);
});

test("renderKiroStatus shows the actionable error and log path", () => {
	const rendered = renderKiroStatus({
		...KIRO_STOPPED,
		state: "error",
		detail: "Kiro gateway process exited with code 1.",
	});
	assert.match(rendered, /local proxy error/);
	assert.match(rendered, /exited with code 1/);
	assert.match(rendered, /Log: \/x\/\.machina\/logs\/kiro-gateway\.log/);
});

test("/login kiro usage is one bounded RPC and renders credits", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.kiro.usage"] = { usage: KIRO_USAGE };
	host.responses["auth.kiro.fallback"] = {
		provider: "chatgpt",
		model: "gpt-6.1-sol",
		reason: null,
	};

	await run("/login kiro usage", host);

	assert.deepEqual(
		host.calls.map((call) => call.method),
		["auth.kiro.usage", "auth.kiro.fallback"],
	);
	const text = host.text();
	assert.match(text, /37\.5 \/ 1,000 Credits used \(3\.75%\)/);
	assert.match(text, /Remaining: 962\.5 Credits/);
	assert.match(text, /KIRO STUDENT/);
	assert.match(text, /Fallback when exhausted: chatgpt \/ gpt-6\.1-sol/);
});

test("renderKiroUsage marks cached values honestly", () => {
	const rendered = renderKiroUsage({ ...KIRO_USAGE, stale: true });
	assert.match(rendered, /cached; the last upstream refresh failed/);
});

test("/login menu exposes Kiro and routes to its actions", async () => {
	const host = new AuthFakeHost();
	host.responses["auth.chatgpt.status"] = { status: SIGNED_OUT };
	host.responses["auth.grok.status"] = { status: { signedIn: false, source: null } };
	host.responses["auth.copilot.status"] = { status: { signedIn: false, source: null } };
	host.responses["auth.kiro.status"] = { status: KIRO_STOPPED };
	let picks = 0;
	host.pick = async (_title: string, items: SelectItem[]) => {
		picks += 1;
		const value = picks === 1 ? "kiro" : "status";
		return items.find((item) => item.value === value) ?? items[0]!;
	};

	await run("/login", host);

	assert.ok(picks >= 2);
	assert.match(host.text(), /Kiro account: local proxy stopped/);
	assert.match(host.text(), /\/login kiro start/);
	assert.ok(host.calls.some((call) => call.method === "auth.kiro.status"));
});
