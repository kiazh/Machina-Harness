// Unified Activity › Fleet view-model: live per-harness work plus the broader
// control-plane rows (worktrees, ships, triggers, deliveries, team) in one
// ordered, selectable list. Pure shaping only; FleetPanel owns interaction.

import {
	buildFleetRows,
	type FleetRow,
} from "./fleet.ts";
import {
	buildHarnessRows,
	type HarnessSnapshot,
	type HarnessStateTone,
	type HarnessViewRow,
} from "./harnesses.ts";

export type FleetEntryKind =
	| "harness"
	| "worktree"
	| "ship"
	| "trigger"
	| "delivery"
	| "team"
	| "team-summary";

export interface FleetEntry {
	/** Stable key across refreshes: `harness:<key>` or the fleet row key. */
	key: string;
	kind: FleetEntryKind;
	groupId: string;
	label: string;
	stateLine: string;
	/** Short right-aligned summary for narrow list rows (detail keeps full state). */
	listState: string;
	stateTone: HarnessStateTone;
	live: boolean;
	glyph: string;
	harness?: HarnessViewRow;
	fleet?: FleetRow;
}

export interface FleetEntryGroup {
	id: string;
	label: string;
	entries: FleetEntry[];
}

const FLEET_GROUP_LABELS: Record<string, string> = {
	worktrees: "Worktrees",
	ships: "Ships",
	triggers: "Triggers",
	deliveries: "Deliveries",
	team: "Team",
};

function fleetRowTone(row: FleetRow): HarnessStateTone {
	const text = `${row.badge ?? ""} ${row.state}`.toLowerCase();
	if (/(error|failed|denied|disconnected|offline|rejected)/.test(text)) return "error";
	if (/(pending|queued|paused|planned|awaiting|approval|starting|creating)/.test(text)) return "warning";
	if (/\b(running|connected|ok|ready|active|approved|live|passed|complete)\b/.test(text) && !/\bnot\b/.test(text)) {
		return "success";
	}
	return "muted";
}

function harnessListState(row: HarnessViewRow): string {
	const parts: string[] = [];
	if (row.pendingApprovals > 0) parts.push(`approval ${row.pendingApprovals}`);
	if (row.activeJobs.length > 0) parts.push(row.activeJobs.length === 1 ? "job running" : `${row.activeJobs.length} jobs`);
	if (row.runningPrompts > 0) parts.push(row.runningPrompts === 1 ? "ACP running" : `${row.runningPrompts} ACP turns`);
	if (row.needsInput > 0) parts.push("needs input");
	return parts.length > 0 ? parts.join(" · ") : row.stateLine;
}

/** Build grouped unified entries: harnesses first, then non-empty fleet groups. */
export function buildFleetEntries(snapshot: HarnessSnapshot): FleetEntryGroup[] {
	const groups: FleetEntryGroup[] = [];
	const harnessEntries: FleetEntry[] = buildHarnessRows(snapshot).map((row) => ({
		key: `harness:${row.key}`,
		kind: "harness" as const,
		groupId: "harnesses",
		label: row.label,
		stateLine: row.stateLine,
		listState: harnessListState(row),
		stateTone: row.stateTone,
		live: row.live,
		glyph: row.live ? "●" : "○",
		harness: row,
	}));
	if (harnessEntries.length > 0) {
		groups.push({ id: "harnesses", label: "Harnesses", entries: harnessEntries });
	}
	const overview = snapshot.fleet;
	if (!overview) return groups;
	for (const group of buildFleetRows(overview)) {
		const label = FLEET_GROUP_LABELS[group.id];
		if (!label) continue; // harness/ACP rows are merged into the harness entries above
		// Empty/default team state is not actionable work; real teams still appear.
		const rows = group.rows.filter((row) => row.kind !== "team-summary");
		const entries: FleetEntry[] = rows.map((row) => {
			const stateTone = fleetRowTone(row);
			const live = stateTone !== "muted";
			const stateLine = `${row.badge ? `${row.badge} · ` : ""}${row.state}`;
			return {
				key: row.key,
				kind: row.kind as FleetEntryKind,
				groupId: group.id,
				label: row.label,
				stateLine,
				listState: stateLine,
				stateTone,
				live,
				glyph: live ? "●" : "○",
				fleet: row,
			};
		});
		if (entries.length > 0) groups.push({ id: group.id, label, entries });
	}
	return groups;
}

export function fleetEntriesFlat(snapshot: HarnessSnapshot): FleetEntry[] {
	return buildFleetEntries(snapshot).flatMap((group) => group.entries);
}

/** One quiet context line for the Fleet header; empty when nothing is loaded. */
export function fleetSummaryLine(snapshot: HarnessSnapshot): string {
	const groups = buildFleetEntries(snapshot);
	const harness = groups.find((group) => group.id === "harnesses")?.entries ?? [];
	if (groups.length === 0) return "";
	const overview = snapshot.fleet;
	const parts: string[] = [];
	if (harness.length > 0) {
		parts.push(`${harness.length} harness${harness.length === 1 ? "" : "es"}`);
		const connected = harness.filter((entry) => entry.harness?.connected).length;
		if (connected > 0) parts.push(`${connected} connected`);
		const jobs = harness.reduce((total, entry) => total + (entry.harness?.activeJobs.length ?? 0), 0);
		if (jobs > 0) parts.push(`${jobs} job${jobs === 1 ? "" : "s"} running`);
		const turns = harness.reduce((total, entry) => total + (entry.harness?.runningPrompts ?? 0), 0);
		if (turns > 0) parts.push(`${turns} ACP turn${turns === 1 ? "" : "s"}`);
		const acpApprovals = harness.reduce((total, entry) => total + (entry.harness?.pendingApprovals ?? 0), 0);
		const deliveryApprovals = overview?.triggerDeliveries?.filter((row) => row.status === "pending_approval").length ?? 0;
		const approvals = acpApprovals + deliveryApprovals;
		if (approvals > 0) parts.push(`${approvals} approval${approvals === 1 ? "" : "s"}`);
		const needsInput = harness.reduce((total, entry) => total + (entry.harness?.needsInput ?? 0), 0);
		if (needsInput > 0) parts.push(`${needsInput} needs input`);
	}
	const nouns: Record<string, string> = {
		worktrees: "worktree",
		ships: "ship",
		triggers: "trigger",
		deliveries: "delivery",
		team: "team",
	};
	for (const group of groups) {
		if (group.id === "harnesses") continue;
		const count = group.entries.length;
		const noun = nouns[group.id] ?? group.id;
		parts.push(`${count} ${noun}${count === 1 ? "" : "s"}`);
	}
	return parts.join(" · ");
}
