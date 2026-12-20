// Status/Fleet refresh source requests and result adapters extracted from
// StatusController so refresh() stays below the architecture line ratchet.
// Behavior and RPC cadence are identical to the inline implementation.

import type { ShellJob, SteeringItem } from "../activity.ts";
import type { StatusRow } from "../components/StatusPage.ts";
import { isFleetOverview, type FleetActivityState, type FleetOverview } from "../fleet.ts";
import type { InteropStatusResult, MCPServerView, SessionListResult } from "../protocol.ts";
import type { StatusHost } from "./contracts.ts";
import type { HarnessJobView, RsiProposalView, RsiRevisionView } from "./statusRows.ts";

export async function fetchStatusSources(
	host: StatusHost,
	sessionId: string | undefined,
	slow: boolean,
	wantFleet: boolean,
) {
	return await Promise.allSettled([
		slow ? host.request<InteropStatusResult>("interop.status") : Promise.resolve(null),
		slow ? host.request<{ servers?: MCPServerView[] }>("mcp.list") : Promise.resolve(null),
		sessionId ? host.request<{ jobs?: ShellJob[] }>("shell.jobs", { sessionId }) : Promise.resolve({ jobs: [] }),
		sessionId ? host.request<{ jobs?: HarnessJobView[] }>("interop.jobs", { sessionId }) : Promise.resolve({ jobs: [] }),
		sessionId ? host.request<{ items?: SteeringItem[] }>("prompt.steering", { sessionId }) : Promise.resolve({ items: [] }),
		// Fetch a wider window so hidden worker/archived rows cannot crowd user chats out of the visible 40-row projection.
		slow ? host.request<SessionListResult>("session.list", { limit: 200 }) : Promise.resolve(null),
		// RSI proposals/versions are agent-level, so they load even before a session is open; keep them on the slow cadence.
		slow && sessionId
			? host.request<{ proposals?: RsiProposalView[]; rsi?: { revision?: number; history?: RsiRevisionView[] } }>("growth.proposals", { sessionId })
			: Promise.resolve(null),
		wantFleet ? host.request<FleetOverview>("fleet.overview") : Promise.resolve(null),
	]);
}

export function harnessRowsFromInterop(value: InteropStatusResult): StatusRow[] {
	return (value.platforms ?? []).map((row) => ({
		id: `harness:${row.platform}`,
		label: row.label || row.platform,
		detail: [row.version, row.scope, row.notes?.[0]].filter(Boolean).join(" · "),
		state: row.running ? "running" : row.installed ? "installed" : "not installed",
		logs: [
			`Platform: ${row.platform}`,
			`Installed: ${row.installed ? "yes" : "no"}`,
			`Running: ${row.running ? "yes" : "no"}`,
			`Version: ${row.version || "unknown"}`,
			`Scope: ${row.scope || "none"}`,
			...(row.notes?.length ? ["", "Notes:", ...row.notes] : []),
		],
	}));
}

export function mcpRowsFromServers(value: { servers?: MCPServerView[] }): StatusRow[] {
	return (value.servers ?? []).map((server) => ({
		id: `mcp:${server.id}`,
		label: server.display_name || server.id,
		detail: [server.transport, server.server_version, server.error].filter(Boolean).join(" · "),
		state: server.error ? "error" : server.state,
		logs: [
			`ID: ${server.id}`,
			`Transport: ${server.transport}`,
			`State: ${server.state}`,
			`Server: ${server.server_name || "unknown"}${server.server_version ? ` ${server.server_version}` : ""}`,
			`Protocol: ${server.protocol_version || "unknown"}`,
			...(server.error ? [`Error: ${server.error}`] : []),
		],
	}));
}

export function applyFleetRefreshResult(
	previous: FleetActivityState,
	result: PromiseSettledResult<FleetOverview | null>,
): FleetActivityState {
	if (result.status === "fulfilled" && result.value === null) return previous;
	if (result.status === "fulfilled" && isFleetOverview(result.value)) {
		return {
			loading: false,
			data: result.value,
			stale: false,
			error: "",
			updatedAt: result.value.generatedAt,
		};
	}
	if (result.status === "fulfilled") {
		return {
			...previous,
			loading: false,
			stale: Boolean(previous.data),
			error: "fleet.overview returned an invalid payload",
		};
	}
	const reason = result.reason;
	const message = reason instanceof Error ? reason.message : String(reason ?? "fleet.overview failed");
	return {
		...previous,
		loading: false,
		stale: Boolean(previous.data),
		error: message || "fleet.overview failed",
	};
}
