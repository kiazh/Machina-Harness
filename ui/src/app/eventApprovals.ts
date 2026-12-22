// Approval frame handling for the gateway event router.
//
// Interface invariants:
// - A handled frame returns `true`; the caller stops routing it (the original
//   approval branches always returned after their side effects).
// - Malformed approval identities are dropped, never opened as a card.
// - Approval evidence is retained even while its session is hidden; a card is
//   opened only in the bound visible session.
// - A terminal status in a pause frame is a resolution, not a card: any open
//   card and retained evidence retire without issuing a decision.
import type { TUI } from "@earendil-works/pi-tui";
import type { LogSink } from "./contracts.ts";
import type { GatewayEvent, SessionInfo } from "../protocol.ts";
import type { Transcript } from "../transcript.ts";
import type { ApprovalPromptEvent, TurnSessionStore } from "../turnSessionStore.ts";
import { approvalOwnerVisible } from "./approvalScope.ts";

/** The composition-root calls approval routing makes. */
export interface ApprovalEventHost {
	readonly tui: Pick<TUI, "requestRender">;
	readonly log: Pick<LogSink, "enabled" | "warn">;
	readonly transcript: Pick<Transcript, "addNotice" | "apply">;
	readonly turnSession: TurnSessionStore;

	current(): SessionInfo | undefined;
	isFamilyMember?(sessionId: string): boolean;
	promptApproval(event: ApprovalPromptEvent): void;
}

/**
 * Route one approval frame. Returns true when the frame was consumed here;
 * false leaves every other frame type to the event router.
 */
export function handleApprovalEvent(host: ApprovalEventHost, event: GatewayEvent): boolean {
	if (event.type === "needs_approval" || event.type === "permission.required") {
		// A malformed frame has no resolvable identity; dropping it is safer
		// than opening a card whose request id cannot be a string.
		if (typeof event.requestId !== "string" || !event.requestId
			|| typeof event.sessionId !== "string" || !event.sessionId) {
			if (host.log.enabled) host.log.warn("approval.invalid", { type: event.type });
			return true;
		}
		// R4-065: a pause frame can carry a terminal status — the broker's
		// deadline (or another transport) already resolved the request.
		// That is a resolution, not a card: retire any open card and
		// retained evidence without issuing a decision the record refuses.
		if (event.status !== undefined && event.status !== "pending") {
			host.turnSession.deletePendingApproval(event.requestId);
			const stale = host.turnSession.approvalDialog(event.requestId);
			stale?.card.setRecorded(`approval ${event.status}`);
			stale?.close();
			if (event.sessionId === host.current()?.id) {
				host.transcript.addNotice(
					`Approval ${event.requestId.slice(0, 8)} ${event.status}.`,
					event.status === "approved" ? "success" : event.status === "denied" ? "error" : "warning",
				);
			}
			host.tui.requestRender();
			return true;
		}
		// Retain the review evidence even while its session is hidden
		// (R15); the card itself opens only in the bound visible session
		// and never carries a dialog into another session (T7 owns the
		// review card/queue). A later return rebuilds it via
		// restoreApprovals.
		host.turnSession.rememberPendingApproval(event);
		if (!approvalOwnerVisible(host, event.sessionId)) return true;
		// Approval card bound to this exact session/turn — a delegated child
		// in the visible family prompts in the main chat; switching sessions
		// never approves the wrong session (Phase 5.6).
		host.promptApproval(event);
		host.tui.requestRender();
		return true;
	}
	if (event.type === "approval.resolved" || event.type === "permission.resolved") {
		if (typeof event.requestId !== "string" || !event.requestId) {
			if (host.log.enabled) host.log.warn("approval.resolved.invalid", { type: event.type });
			return true;
		}
		// The decision is durable regardless of which session is visible.
		host.turnSession.deletePendingApproval(event.requestId);
		if (!approvalOwnerVisible(host, event.sessionId)) return true;
		const pending = host.turnSession.approvalDialog(event.requestId);
		pending?.card.setRecorded(`approval ${event.status}`);
		pending?.close();
		host.transcript.addNotice(
			`${event.sessionId === host.current()?.id ? "Approval" : "Subagent approval"} ${event.requestId.slice(0, 8)} ${event.status}.`,
			event.status === "approved" ? "success" : event.status === "denied" ? "error" : "warning",
		);
		host.tui.requestRender();
		return true;
	}
	if (event.type === "approval.resumed") {
		// The review is no longer pending; the approved action continues
		// under a fresh bound turn.
		host.turnSession.deletePendingApproval(event.requestId);
		if (host.turnSession.applyApprovalResume(event.sessionId, event.originTurnId, event.turnId)
			&& event.sessionId === host.current()?.id) {
			host.transcript.apply({ ...event, type: "message.start" });
		}
		if (!approvalOwnerVisible(host, event.sessionId)) return true;
		host.transcript.addNotice(`Approval ${event.requestId.slice(0, 8)} resumed.`);
		host.tui.requestRender();
		return true;
	}
	return false;
}
