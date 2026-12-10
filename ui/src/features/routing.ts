// Routing command: choose the orchestration mode or explain one prompt's route.

import type { ConfigSetResult, ProvidersListResult, RoutingInfo } from "../protocol.ts";
import { splitSub } from "../commands.ts";
import { options, rejectChoice, requireArgs, type Command, type FeatureHost } from "./types.ts";

type RoutingMode = RoutingInfo["mode"];
type RoutingChoice = "multi_auto" | "single";

const MODE_LABELS: Record<RoutingMode, string> = {
	multi_auto: "Multi Auto",
	multi_pinned: "Multi Auto (pinned)",
	single: "Single Model",
};

/** Switch the first-class orchestration mode and persist it. */
export async function applyRoutingMode(host: FeatureHost, mode: RoutingChoice): Promise<void> {
	const values: Array<[string, unknown]> =
		mode === "multi_auto"
			? [
					["orchestration_mode", "multi_model"],
					["model_selection", "auto"],
					["auto_parallel_delegation", true],
				]
			: [
					["orchestration_mode", "single_model"],
					["model_selection", "auto"],
				];
	for (const [key, value] of values) {
		const result = await host.request<ConfigSetResult>("config.set", { key, value, persist: true });
		host.onConfig(result);
	}
	if (mode === "multi_auto") {
		host.print(
			"Routing: Multi Auto - planner/supervisor/worker routes are chosen from connected models. The current model stays the session/planner anchor; explicit parallel requests are harness-planned.",
			"success",
		);
	} else {
		host.print("Routing: Single Model - every role uses the current session route.", "success");
	}
}

async function currentRoutingMode(host: FeatureHost): Promise<RoutingMode | undefined> {
	try {
		const listed = await host.request<ProvidersListResult>("providers.list");
		return listed.routing?.mode;
	} catch {
		return undefined;
	}
}

export async function pickRoutingMode(host: FeatureHost): Promise<void> {
	const current = await currentRoutingMode(host);
	const title = current ? `Routing mode: ${MODE_LABELS[current]}` : "Routing mode";
	const choice = await host.pick(title, [
		{
			value: "multi_auto",
			label: `Multi Auto${current === "multi_auto" ? " - current" : ""}`,
			description:
				"Planner, supervisor, and worker routes chosen from connected models. Explicit parallel requests are harness-planned.",
		},
		{
			value: "single",
			label: `Single Model${current === "single" ? " - current" : ""}`,
			description: "One session route for every role. Choose a concrete model with /models to change it.",
		},
	]);
	if (!choice) return;
	if (choice.value === "multi_auto" || choice.value === "single") {
		await applyRoutingMode(host, choice.value);
	}
}

export const modeCommand: Command = {
	name: "mode",
	description: "Choose Single Model or Multi Auto",
	argumentHint: "[single|multi|auto|status]",
	getArgumentCompletions: options([
		["single", "Use one session route for every role"],
		["multi", "Choose planner, supervisor, and worker routes"],
		["auto", "Alias for multi"],
		["status", "Show the current routing mode"],
	]),
	async run(args, host) {
		const [sub, rest] = splitSub(args);
		if (rest) throw new Error("Usage: /mode [single|multi|auto|status]");
		if (sub === "status") {
			const current = await currentRoutingMode(host);
			host.print(current ? `Mode: ${MODE_LABELS[current]}` : "Mode: unknown (provider inventory unavailable)", "plain");
			return;
		}
		if (!sub) {
			await pickRoutingMode(host);
			return;
		}
		if (sub === "single") {
			await applyRoutingMode(host, "single");
			return;
		}
		if (sub === "multi" || sub === "auto") {
			await applyRoutingMode(host, "multi_auto");
			return;
		}
		rejectChoice(host, "mode", sub, ["single", "multi", "auto", "status"], "/mode [single|multi|auto|status]");
		return;
	},
};

export const routeCommand: Command = {
	name: "route",
	description: "Explain how one prompt would route",
	argumentHint: "<prompt>",
	async run(args, host) {
		let prompt = args.trim();
		if (!prompt) {
			const answer = await host.askText({
				title: "Explain a route",
				description: "Describe the prompt to route; no model call is made.",
				placeholder: "refactor the auth middleware",
			});
			if (answer === undefined) return;
			prompt = answer.trim();
		}
		prompt = requireArgs(prompt, "/route <prompt>");
		const session = host.session();
		const result = await host.request<{ explanation: string }>("model.route", {
			prompt,
			sessionId: session?.id,
		});
		host.print(result.explanation, "plain");
	},
};
