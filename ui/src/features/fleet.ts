// /fleet — open the Activity control-fleet section (or print a live summary
// on hosts without a panel). The panel itself consumes live fleet.overview
// RPC state; this command never renders mock or cached data.

import { fleetAllRows, fleetSummaryLines, type FleetOverview } from "../fleet.ts";
import { options, type Command } from "./types.ts";

const HELP = [
	"fleet — open Activity › Fleet with live external harnesses, ACP sessions,",
	"        worktrees/ship plans, event triggers, and team membership.",
	"",
	"In the panel: Tab cycles filters, 0 opens Fleet, arrows/j/k select rows,",
	"r refreshes, Enter expands history, ? opens keyboard shortcuts, Esc closes.",
	"Context actions (shown in the detail pane):",
	"  harness: c connect ACP session",
	"  ACP session: p prompt/steer · c cancel turn · a approve · d deny · x disconnect",
	"  worktree: s plan commit ship · P plan draft PR · x execute planned ship · b abort · d discard",
	"  trigger: t pause/resume · delivery: a approve · x reject",
].join("\n");

export const fleetCommand: Command = {
	name: "fleet",
	argumentHint: "[status|help]",
	description: "Open Activity › Fleet: harnesses, live ACP sessions, worktrees, ship, triggers, team",
	getArgumentCompletions: options([
		["status", "Open the Activity Fleet panel"],
		["help", "Show fleet panel actions and keys"],
	]),
	async run(args, host) {
		const sub = args.trim().toLowerCase();
		if (sub && !["status", "help"].includes(sub)) {
			host.print(`Unknown /fleet option "${sub}". Usage: /fleet [status|help]`, "error");
			return;
		}
		if (sub === "help") {
			host.print(HELP, "plain");
			return;
		}
		if (host.openFleet) {
			host.openFleet();
			return;
		}
		// Hosts without the Activity page still get the live summary.
		try {
			const overview = await host.request<FleetOverview>("fleet.overview", {});
			const lines = [
				...fleetSummaryLines(overview),
				...fleetAllRows(overview).map(row => `  ${row.state.padEnd(18)} ${row.label} — ${row.detail}`),
				...(overview.sources ?? []).filter(source => !source.ok).map(source => `  ! ${source.name} unavailable: ${source.error}`),
			];
			host.print(lines.join("\n"), "plain");
		} catch (error) {
			host.print(
				`Fleet unavailable: ${error instanceof Error ? error.message : String(error)}`,
				"error",
			);
		}
	},
};
