// Delegated-child approval helpers shared by the event router and dock
// controller. Kept out of the ratcheted controller files so parent/child
// binding, rehydration and focus recovery stay pure and testable.
import type { TUI } from "@earendil-works/pi-tui";
import type { ApprovalDetails } from "../components/ApprovalCard.ts";
import type { ApprovalPromptEvent, TurnSessionStore } from "../turnSessionStore.ts";
import type { ApprovalHost } from "./contracts.ts";

export interface ApprovalEventScopeHost {
	current(): { id: string } | undefined;
	readonly turnSession: TurnSessionStore;
	isFamilyMember?(sessionId: string): boolean;
}

export function approvalOwnerVisible(host: ApprovalEventScopeHost, sessionId: string): boolean {
	return sessionId === host.current()?.id
		|| host.turnSession.delegatedRunning.has(sessionId)
		|| host.isFamilyMember?.(sessionId) === true;
}

export function approvalSessionScope(
	host: ApprovalHost,
	sessionId: string,
	trustedChild = false,
): { child: boolean; parentSessionId?: string } | undefined {
	const parentSessionId = host.current()?.id;
	const child = sessionId !== parentSessionId;
	const allowed = child
		? trustedChild || host.turnSession.delegatedRunning.has(sessionId)
		: host.turnSession.isRunning(sessionId);
	return allowed ? { child, parentSessionId: child ? parentSessionId : undefined } : undefined;
}

export function approvalCardDetails(event: ApprovalPromptEvent): ApprovalDetails {
	const fileDiff = event.fileDiff && typeof event.fileDiff === "object"
		? event.fileDiff as { diff?: unknown; truncated?: unknown }
		: undefined;
	return {
		requestId: event.requestId,
		sessionId: event.sessionId,
		originTurnId: event.originTurnId,
		transportTurnId: event.turnId,
		operation: event.operation,
		tool: event.tool,
		target: event.target,
		argv: event.argv ?? [],
		cwd: event.cwd,
		backend: event.backend,
		shell: event.shell,
		timeout: event.timeout,
		capabilities: event.capabilities ?? [],
		network: event.network,
		contentDigest: event.contentDigest,
		contentPreview: event.contentPreview,
		contentLength: event.contentLength,
		fileDiff: fileDiff && typeof fileDiff.diff === "string"
			? { diff: fileDiff.diff, truncated: fileDiff.truncated === true }
			: undefined,
		durable: event.durable,
	};
}

export function approvalEntryBound(
	host: ApprovalHost,
	entry: NonNullable<ReturnType<TurnSessionStore["approvalDialog"]>>,
): boolean {
	const visibleId = host.current()?.id;
	const delegated = host.turnSession.delegatedRunning.has(entry.sessionId);
	const record = host.turnSession.turnBinding(entry.sessionId);
	const turnBound = record !== undefined
		&& host.turnSession.isInFlight(entry.sessionId)
		&& (record.turnId === entry.transportTurnId
			|| (entry.originTurnId !== undefined && record.turnId === entry.originTurnId));
	const ownVisible = entry.sessionId === visibleId && (delegated || turnBound);
	// A delegated child approval opened while its parent is visible stays
	// bound to that exact parent; switching sessions invalidates the card.
	const childOfVisible = entry.sessionId !== visibleId
		&& entry.parentSessionId !== undefined
		&& entry.parentSessionId === visibleId;
	return ownVisible || childOfVisible;
}

export function restorableApprovalEvents(host: ApprovalHost, sessionId: string): ApprovalPromptEvent[] {
	const events: ApprovalPromptEvent[] = [];
	for (const [requestId, event] of host.turnSession.pendingApprovalEntries()) {
		const child = event.sessionId !== sessionId;
		const owned = !child || host.turnSession.delegatedRunning.has(event.sessionId);
		if (owned && !host.turnSession.hasApprovalDialog(requestId)) events.push(event);
	}
	return events;
}

export function rehydrationAllowed(host: ApprovalHost, sessionId: string): boolean {
	return !host.isExiting()
		&& host.current()?.id === sessionId
		&& host.turnSession.isRunning(sessionId);
}

export function rehydrationEvents(
	sessionId: string,
	rows: unknown,
	turnSession: TurnSessionStore,
): ApprovalPromptEvent[] {
	if (!Array.isArray(rows)) return [];
	const events: ApprovalPromptEvent[] = [];
	for (const row of rows) {
		const event = approvalRowEvent(sessionId, row);
		if (!event) continue;
		if (turnSession.hasApprovalDialog(event.requestId)
			|| turnSession.pendingApproval(event.requestId) !== undefined) continue;
		events.push(event);
	}
	return events;
}

export function focusActiveApproval(host: ApprovalHost): void {
	const next = host.turnSession.firstApprovalDialog();
	if (!next || host.view() !== "chat") return;
	const probe = host.tui as TUI & { getFocusedComponent?(): unknown; focused?: unknown };
	const focused = typeof probe.getFocusedComponent === "function" ? probe.getFocusedComponent() : probe.focused;
	if (focused !== next.card) host.tui.setFocus(next.card);
}

/**
 * Synthesize the wire `needs_approval` event for a stored pending row.
 * Keeps the stored child session binding so main-chat cards resolve against
 * the owning child instead of the visible parent.
 */
function approvalRowEvent(sessionId: string, row: unknown): ApprovalPromptEvent | undefined {
	if (!row || typeof row !== "object") return undefined;
	const record = row as Record<string, unknown>;
	const text = (value: unknown): string => (typeof value === "string" ? value : "");
	const list = (value: unknown): string[] => (
		Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []
	);
	const requestId = text(record.request_id);
	if (!requestId) return undefined;
	const proposal = record.proposal && typeof record.proposal === "object" && !Array.isArray(record.proposal)
		? record.proposal as Record<string, unknown>
		: {};
	const turnId = text(record.turn_id);
	const ownerSessionId = text(record.session_id) || sessionId;
	return {
		protocolVersion: 2,
		type: "needs_approval",
		sessionId: ownerSessionId,
		turnId,
		requestId,
		operation: text(record.operation) || text(proposal.operation),
		tool: text(proposal.tool),
		target: text(record.target) || list(proposal.targets).join("|"),
		argv: list(proposal.argv),
		shell: text(proposal.shell),
		cwd: text(proposal.cwd),
		backend: text(proposal.backend),
		timeout: typeof proposal.timeout === "number" ? proposal.timeout : 60,
		network: list(proposal.network),
		capabilities: list(proposal.capabilities),
		contentDigest: text(proposal.content_digest),
		contentPreview: text(record.content_preview) || text(proposal.content_preview),
		contentLength: typeof proposal.content_length === "number" ? proposal.content_length : 0,
		fileDiff: record.file_diff && typeof record.file_diff === "object"
			? record.file_diff as Record<string, unknown>
			: {},
		durable: typeof record.durable === "boolean" || record.durable === null ? record.durable : undefined,
		status: text(record.status) || "pending",
		originTurnId: turnId,
	};
}
