// Control-fleet actions for the Activity Fleet panel. Every action goes
// through the same gateway RPC contracts the CLI/HTTP surfaces use; external
// authority, approvals, and governed ship confirmation stay server-side.

import type { FleetActionHandlers, FleetShip } from "../fleet.ts";

export interface FleetControllerHost {
	request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
	currentSessionId(): string | undefined;
	onChanged(): void;
}

interface AcpConnectResult {
	session?: { id?: string; agent?: string };
	machinaSessionId?: string;
}

interface ShipResult {
	ship?: FleetShip;
}

export class FleetController implements FleetActionHandlers {
	private readonly host: FleetControllerHost;
	private readonly log?: (message: string, fields?: Record<string, unknown>) => void;

	constructor(host: FleetControllerHost, log?: (message: string, fields?: Record<string, unknown>) => void) {
		this.host = host;
		this.log = log;
	}

	refresh(): void {
		this.host.onChanged();
	}

	async connectAgent(agent: string): Promise<string> {
		const params: Record<string, unknown> = { agent, permissionMode: "ask" };
		const current = this.host.currentSessionId();
		if (current) params.machinaSessionId = current;
		const result = await this.host.request<AcpConnectResult>("acp.connect", params);
		this.log?.("fleet.acp.connect", { agent });
		this.host.onChanged();
		return `Connected ${agent} · ACP session ${result.session?.id ?? "started"} (permission mode ask).`;
	}

	async prompt(sessionId: string, text: string): Promise<string> {
		const result = await this.host.request<{ queued?: boolean }>("acp.prompt.steer", { sessionId, text });
		this.host.onChanged();
		return result.queued
			? "Steer queued for the next turn boundary."
			: "Prompt started; streamed updates appear here.";
	}

	async cancel(sessionId: string): Promise<string> {
		await this.host.request("acp.cancel", { sessionId });
		this.host.onChanged();
		return "Cancellation sent to the external agent.";
	}

	async resolveApproval(machinaSessionId: string, requestId: string, verdict: "approved" | "denied"): Promise<string> {
		await this.host.request("acp.resolvePermission", {
			machinaSessionId,
			requestId,
			verdict,
			grant: "once",
		});
		this.log?.("fleet.acp.resolve", { requestId, verdict });
		this.host.onChanged();
		return `${verdict === "approved" ? "Approved" : "Denied"} ${requestId.slice(0, 8)} (one-shot, broker-bound).`;
	}

	async closeSession(sessionId: string): Promise<string> {
		await this.host.request("acp.close", { sessionId });
		this.host.onChanged();
		return "ACP session disconnected and process torn down.";
	}

	async planShip(worktreeId: string, mode: "commit" | "pr", branchHint?: string): Promise<string> {
		const title = `Ship ${branchHint || worktreeId.slice(0, 8)}`;
		const params: Record<string, unknown> = {
			worktreeId,
			title,
			commit: true,
			push: mode === "pr",
			pr: mode === "pr",
			draft: true,
		};
		if (mode === "pr") params.body = "Draft PR prepared from the Machina Activity fleet panel.";
		const result = await this.host.request<ShipResult>("ship.plan", params);
		const ship = result.ship;
		this.host.onChanged();
		if (!ship) return "Ship plan created.";
		const findings = ship.plan?.review?.total ?? 0;
		const blockers = ship.plan?.blockers ?? [];
		const suffix = blockers.length ? ` · blockers: ${blockers.join("; ")}` : "";
		return `Ship plan ${ship.id.slice(0, 8)} [${ship.status}] · digest ${ship.digest.slice(0, 12)} · ${findings} finding(s)${suffix}`;
	}

	async executeShip(shipId: string, digest: string): Promise<string> {
		const result = await this.host.request<ShipResult>("ship.execute", {
			shipId,
			digest,
			confirm: true,
		});
		this.host.onChanged();
		const ship = result.ship;
		if (!ship) return "Ship executed.";
		const bits = [`Ship ${ship.status}`];
		if (ship.result?.commit) bits.push(`commit ${ship.result.commit.slice(0, 8)}`);
		if (ship.result?.prUrl) bits.push(ship.result.prUrl);
		if (ship.result?.error || ship.error) bits.push(ship.result?.error || ship.error);
		return bits.join(" · ");
	}

	async abortShip(shipId: string): Promise<string> {
		await this.host.request("ship.abort", { shipId });
		this.host.onChanged();
		return "Ship plan aborted; nothing executed.";
	}

	async cleanupWorktree(worktreeId: string): Promise<string> {
		const result = await this.host.request<{ worktree?: { status?: string } }>("worktrees.cleanup", {
			worktreeId,
			confirm: true,
			discard: true,
		});
		this.host.onChanged();
		return `Worktree ${result.worktree?.status ?? "cleaned up"} (git worktree pruned, Machina branch removed).`;
	}

	async setTrigger(triggerId: string, enabled: boolean): Promise<string> {
		await this.host.request("triggers.update", { triggerId, enabled });
		this.host.onChanged();
		return enabled ? "Trigger resumed." : "Trigger paused; deliveries are rejected until resumed.";
	}

	async approveDelivery(deliveryId: string): Promise<string> {
		const result = await this.host.request<{ delivery?: { status?: string; turnId?: string } }>("triggers.approve", {
			deliveryId,
		});
		this.host.onChanged();
		const turn = result.delivery?.turnId ? `turn ${String(result.delivery.turnId).slice(0, 12)}` : "turn queued";
		return `Delivery approved → durable ${turn} (ask-capped).`;
	}

	async rejectDelivery(deliveryId: string): Promise<string> {
		await this.host.request("triggers.reject", { deliveryId });
		this.host.onChanged();
		return "Delivery rejected; no turn created.";
	}
}
