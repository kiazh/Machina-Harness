// Permission, approvals, and grants commands: /permission, /approvals, /grants.

import { shortId, markdownTable } from "../format.ts";
import { splitSub } from "../commands.ts";
import { options, rejectChoice, requireSession, type Command, type FeatureHost } from "./types.ts";
import type { ApprovalsListResult, ModeResult, PolicyListResult } from "../protocol.ts";

const MODE_HELP = [
	"ask — routine project tools proceed; risky actions ask (default)",
	"workspace — routine project tools proceed; crossing boundaries asks",
	"sandbox — isolated Docker backend with scoped mounts",
	"full — explicit FULL HOST grant (session-scoped by default)",
].join("\n");

async function refreshModeInfo(host: FeatureHost): Promise<ModeResult> {
	// Finding 8: status must resolve the ACTIVE session's authority, never
	// the global default. Without the session ID the gateway answers
	// mode.get with the process-global default (ask), so a full session
	// would be reported as ask.
	const session = host.session();
	return host.request<ModeResult>(
		"mode.get",
		session ? { sessionId: session.id } : {},
	);
}

async function refreshMode(host: FeatureHost): Promise<string> {
	const { mode } = await refreshModeInfo(host);
	return mode;
}

export const permissionCommand: Command = {
	name: "permission",
	description: "Show or set execution permission",
	argumentHint: "[ask|workspace|sandbox|full|rules] [default]",
	getArgumentCompletions: options([
		["ask", "Ask for risky actions (default)"],
		["workspace", "Project operation"],
		["sandbox", "Isolated container"],
		["full", "Explicit full-host access"],
		["rules", "List ordered policy rules"],
	]),
	async run(args, host) {
		const [rawSub, rawRest] = splitSub(args);
		let sub = rawSub;
		let saveDefault = false;
		if (rawSub === "default") {
			const [nextMode] = splitSub(rawRest);
			sub = nextMode;
			saveDefault = true;
		} else if (rawRest.trim().toLowerCase() === "default" || rawRest.trim().toLowerCase() === "--default") {
			saveDefault = true;
		}
		if (sub === "rules") {
			const { rules } = await host.request<PolicyListResult>("policy.list", {});
			if (!rules.length) {
				host.print(
					"No policy rules configured. Add policy_rules to ~/.machina/config.yaml.",
					"plain",
				);
				return;
			}
			host.print(
				`${markdownTable(
					["#", "Action", "Resource", "Effect", "Source"],
					rules.map((rule, index) => [
						String(index + 1),
						rule.action,
						rule.resource,
						rule.effect,
						rule.source || "config",
					]),
					40,
				)}\n\nLast matching rule wins each action/resource pair; the strictest result wins overall. Deny and ask always win. An allow can skip a card, but never an irreversible send or a derived risk capability without its own rule.`,
				"plain",
			);
			return;
		}
		if (!sub) {
			const info = await refreshModeInfo(host);
			const saved = info.default ? ` (saved default: ${info.default})` : "";
			host.print(
				`Permission: ${info.mode}${saved}\n${MODE_HELP}\nTip: add \`default\` (e.g. /permission workspace default) to remember across new chats.`,
				"plain",
			);
			return;
		}
		if (!["ask", "workspace", "sandbox", "full"].includes(sub)) {
			rejectChoice(
				host,
				"permission",
				sub,
				["ask", "workspace", "sandbox", "full", "rules"],
				"/permission [ask|workspace|sandbox|full|rules] [default]",
			);
			return;
		}
		const params: Record<string, unknown> = { mode: sub };
		const session = host.session();
		if (session) params.sessionId = session.id;
		if (sub === "full") {
			const choice = await host.pick(
				saveDefault
					? "FULL HOST access — grant and remember as your default?"
					: "FULL HOST access — grant to this session or remember as default?",
				[
					{ label: "Grant this session", value: "session" },
					{ label: "Grant & remember as default", value: "global" },
					{ label: "Cancel", value: "cancel" },
				],
			);
			if (!choice || choice.value === "cancel") {
				host.print("Full permission not activated.", "plain");
				return;
			}
			if (choice.value === "global") {
				saveDefault = true;
			} else {
				saveDefault = false;
				params.scope = "session";
			}
		}
		if (saveDefault) {
			params.scope = "global";
			params.persist = true;
			if (session) params.applyToSession = true;
		}
		const result = await host.request<ModeResult>("mode.set", params);
		host.print(
			sub === "full"
				? saveDefault
					? `FULL HOST active and saved as your default: host operations proceed without further approval, including credential access, elevation, and destructive system ops. /grants revoke to leave.`
					: `FULL HOST active for this session: host operations proceed without further approval, including credential access, elevation, and destructive system ops. This session only. /grants revoke to leave.`
				: `Permission: ${result.mode}${saveDefault ? " (saved as default)" : ""} (backend: ${result.backend})`,
			sub === "full" ? "warning" : "success",
		);
	},
};

export const approvalsCommand: Command = {
	name: "approvals",
	description: "List pending approvals, or allow/deny one",
	argumentHint: "[list|allow <id>|deny <id>]",
	getArgumentCompletions: options([
		["list", "Pending approvals"],
		["allow", "Approve a pending request <id>"],
		["deny", "Deny a pending request <id>"],
	]),
	async run(args, host) {
		const session = requireSession(host);
		const [sub, rest] = splitSub(args);
		if (sub === "allow" || sub === "deny") {
			const { approvals } = await host.request<ApprovalsListResult>("approvals.list", {
				sessionId: session.id,
			});
			let match: (typeof approvals)[number] | undefined;
			if (!rest) {
				if (!approvals.length) {
					host.print("No pending approvals.", "plain");
					return;
				}
				const choice = await host.pick(
					`${sub === "allow" ? "Approve" : "Deny"} which request?`,
					approvals.map((approval) => ({
						value: approval.request_id,
						label: `${approval.operation} ${approval.target}`,
						description: `${shortId(approval.request_id)}  ${approval.agent_id}`,
					})),
				);
				if (!choice) return;
				match = approvals.find((approval) => approval.request_id === choice.value);
				if (!match) return;
			} else {
				const matches = approvals.filter((a) => a.request_id.startsWith(rest));
				if (!matches.length) throw new Error(`No pending approval starts with "${rest}".`);
				if (matches.length > 1) {
					const candidates = matches
						.map((a) => `${shortId(a.request_id)} (${a.operation} ${a.target})`)
						.join("\n");
					throw new Error(
						`"${rest}" matches ${matches.length} pending approvals; use a longer id:\n${candidates}`,
					);
				}
				match = matches[0]!;
			}
			await host.request("approvals.resolve", {
				requestId: match.request_id,
				verdict: sub === "allow" ? "approved" : "denied",
				sessionId: session.id,
			});
			host.print(`Approval ${sub}ed: ${match.operation} ${match.target}`, "success");
			return;
		}
		if (sub && sub !== "list") {
			rejectChoice(host, "approvals", sub, ["list", "allow", "deny"], "/approvals [list|allow [id]|deny [id]]");
			return;
		}
		const { approvals } = await host.request<ApprovalsListResult>("approvals.list", {
			sessionId: session.id,
		});
		if (!approvals.length) {
			host.print("No pending approvals.", "plain");
			return;
		}
		host.print(
			`${markdownTable(
				["ID", "Operation", "Target", "Agent"],
				approvals.map((a) => [shortId(a.request_id), a.operation, a.target, a.agent_id]),
				40,
			)}\n\nUse /approvals allow <id> or /approvals deny <id>.`,
			"plain",
		);
	},
};

export const grantsCommand: Command = {
	name: "grants",
	description: "Revoke reusable session grants",
	argumentHint: "[revoke]",
	getArgumentCompletions: options([["revoke", "Revoke session grants"]]),
	async run(args, host) {
		const session = requireSession(host);
		const [sub] = splitSub(args);
		if (sub === "revoke") {
			await host.request("mode.revoke", { sessionId: session.id });
			host.print("Grants revoked; back to ask permission.", "success");
			return;
		}
		if (sub) {
			rejectChoice(host, "grants", sub, ["revoke"], "/grants [revoke]");
			return;
		}
		const mode = await refreshMode(host);
		host.print(`Permission: ${mode}. Reusable grants are active; /grants revoke to clear them.`, "plain");
	},
};
