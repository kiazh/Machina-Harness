// Approval and structured-question controller: the exact-review dock, one
// decision per captured session binding, retained evidence across navigation,
// server-side rehydration, and the one-at-a-time question picker.
//
// Interface invariants:
// - A card is bound to the session/turn captured when the pause frame
//   arrived. Every resolve revalidates that binding immediately before
//   dispatch: a wrong-session, retired-turn or post-navigation decision never
//   leaves this flow.
// - Evidence is retained in TurnSessionStore while its session is hidden so a
//   return can rebuild the card; exit and disconnect invalidate without
//   issuing a resolve RPC.
// - The dock shows the first retained dialog, hides competing overlays while
//   it owns Chat, and restores them (or the composer) when it releases.
// - Rehydration is one bounded `approvals.list` read per return, fenced by
//   the visible session and its live run; it never decides anything.
// - Questions are parked for hidden sessions and flushed in order; one picker
//   per request id is open at a time.
import type { SelectItem } from "@earendil-works/pi-tui";
import { ApprovalCard, type ApprovalDecision } from "../components/ApprovalCard.ts";
import { describeError } from "../debug.ts";
import type { GatewayEvent } from "../protocol.ts";
import {
	approvalCardDetails,
	approvalEntryBound,
	approvalSessionScope,
	focusActiveApproval,
	rehydrationAllowed,
	rehydrationEvents,
	restorableApprovalEvents,
} from "./approvalScope.ts";
import type { ApprovalHost } from "./contracts.ts";

type ApprovalPromptEvent = Extract<GatewayEvent, { type: "needs_approval" | "permission.required" }>;
type QuestionPromptEvent = Extract<GatewayEvent, { type: "question.asked" }>;

export class ApprovalController {
	private readonly host: ApprovalHost;
	/** Questions waiting for their owning session to become visible. */
	private readonly pendingQuestions = new Map<string, QuestionPromptEvent[]>();
	/** Question request IDs whose picker is already open. */
	private readonly openQuestions = new Set<string>();

	constructor(host: ApprovalHost) {
		this.host = host;
	}

	/**
	 * Exact approval review: capture the immutable event binding, open a
	 * dedicated review card for the bound visible session, and resolve once
	 * through approvals.resolve with the supported session binding. Repeat
	 * events for an open request are ignored; navigation, exit and
	 * disconnect invalidate the local prompt without any resolve RPC.
	 */
	prompt(event: ApprovalPromptEvent, options: { trustedChild?: boolean } = {}): void {
		const binding = {
			requestId: event.requestId,
			sessionId: event.sessionId,
			originTurnId: event.originTurnId,
			transportTurnId: event.turnId,
		};
		if (this.host.turnSession.hasApprovalDialog(binding.requestId)) return;
		const scope = approvalSessionScope(this.host, event.sessionId, options.trustedChild);
		if (!scope) return;
		this.host.log.info("approval.prompt", {
			request: binding.requestId.slice(0, 12),
			session: binding.sessionId,
			child: scope.child,
			operation: event.operation,
			tool: event.tool ?? null,
			target: event.target,
			backend: event.backend,
			timeout: event.timeout ?? null,
		});
		const card = new ApprovalCard(approvalCardDetails(event), {
			tui: this.host.tui,
			docked: true,
			onDecision: (decision) => void this.resolve(binding.requestId, decision),
		});
		this.host.transcript.pauseForApproval();
		let finish: () => void = () => {};
		const dialog = new Promise<void>((done) => { finish = done; });
		let settled = false;
		const close = () => {
			if (settled) return;
			settled = true;
			this.host.turnSession.deleteApprovalDialog(binding.requestId);
			finish();
			this.showDock();
		};
		this.host.turnSession.setApprovalDialog(binding.requestId, {
			...binding,
			parentSessionId: scope.parentSessionId,
			card,
			evidenceAdded: false,
			close,
			dialog,
		});
		this.showDock();
		this.host.tui.requestRender();
	}

	showDock(): void {
		const next = this.host.turnSession.firstApprovalDialog();
		this.host.log.debug("approval.dock", {
			waiting: this.host.turnSession.approvalDialogCount(),
			view: this.host.view(),
			request: next?.requestId.slice(0, 12) ?? null,
		});
		if (next && !next.evidenceAdded) {
			this.host.transcript.addComponent(next.card.evidence);
			next.evidenceAdded = true;
		}
		this.host.setDock(next?.card);
		if (next) this.host.footer.status = "awaiting_approval";
		else if (this.host.footer.status === "awaiting_approval") this.host.footer.status = this.host.running() ? "working" : "ready";
		this.host.invalidateChrome();
		// The dock owns the decision. A Quick Open list underneath would keep
		// painting and compete for keys, so close it rather than leave it hidden.
		if (next) this.host.closeQuickOpen();
		const previous = this.host.dialogs.at(-1);
		if (next && this.host.view() === "chat") {
			for (const dialog of this.host.dialogs) { dialog.handle.setHidden(true); dialog.hidden = true; }
			this.host.scrollTranscriptToEnd();
			this.host.tui.setFocus(next.card);
		} else if (!next && previous) {
			// The dock is gone: restore the dialog it hid so the draft is never
			// stranded, and hand it the keys back.
			for (const dialog of this.host.dialogs) {
				if (dialog.hidden) { dialog.handle.setHidden(false); dialog.hidden = false; }
			}
			previous.handle.focus();
		} else if (!next && this.host.view() === "chat" && !this.host.isExiting()) {
			// Releasing the last approval on Chat returns focus to the composer
			// (finding 3) through the region router, so the editor-scoped gates
			// read the region that actually owns keys.
			this.host.focusChat();
		}
		this.host.syncCursorBlink();
		this.host.tui.requestRender();
	}

	/** Dispatch one deliberate decision with the captured session binding. */
	async resolve(requestId: string, decision: ApprovalDecision): Promise<void> {
		const entry = this.host.turnSession.approvalDialog(requestId);
		if (!entry) return;
		// Revalidate immediately before dispatch: wrong-session, retired-turn
		// and post-navigation decisions never leave this UI flow. A delegated
		// child has no local prompt turn; its live `delegatedRunning` marker is
		// the binding, and the resolve still carries the child session id.
		const bound = approvalEntryBound(this.host, entry);
		if (!bound) {
			this.host.log.warn("approval.unbound", { request: requestId.slice(0, 12), session: entry.sessionId });
			entry.close();
			this.host.turnSession.deletePendingApproval(requestId);
			return;
		}
		entry.card.setResolving(true);
		this.host.log.info("approval.decide", {
			request: requestId.slice(0, 12),
			session: entry.sessionId,
			verdict: decision.verdict,
			grant: decision.grant,
		});
		this.host.tui.requestRender();
		try {
			await this.host.clientRequest("approvals.resolve", {
				requestId: entry.requestId,
				sessionId: entry.sessionId,
				verdict: decision.verdict,
				grant: decision.grant,
			});
		} catch (error) {
			const message = error instanceof Error ? error.message : String(error);
			const terminal = /unknown approval|already consumed|not permitted|expired|does not belong/i.test(message);
			this.host.log.warn("approval.failed", { request: requestId.slice(0, 12), error: describeError(error) });
			if (terminal) {
				// A request that can never resolve is stale (expired, consumed
				// elsewhere, or owned by another session). Drop the dead card so
				// it cannot block every later pending approval behind it.
				this.host.turnSession.deletePendingApproval(requestId);
				entry.close();
				this.host.transcript.addNotice(
					`Approval ${requestId.slice(0, 8)} could not be resolved: ${message}. Reloading pending approvals.`,
					"warning",
				);
				void this.rehydrate(entry.sessionId);
			} else {
				entry.card.setError(message);
				this.host.invalidateChrome(); // the error row changes the dock height
			}
			this.host.tui.requestRender();
			return;
		}
		// Decision recorded; execution is proven only by later tool events.
		this.host.log.info("approval.recorded", { request: requestId.slice(0, 12), verdict: decision.verdict });
		entry.card.setRecorded(`approval ${decision.verdict}`);
		entry.close();
		this.host.turnSession.deletePendingApproval(requestId);
		this.host.tui.requestRender();
	}

	/** Invalidate pending approval cards without resolving (navigation/exit/disconnect). */
	invalidate(sessionId?: string): void {
		for (const entry of this.host.turnSession.approvalDialogEntries()) {
			if (sessionId === undefined || entry.sessionId !== sessionId) {
				entry.close();
				this.host.turnSession.deleteApprovalDialog(entry.requestId);
			}
		}
		// Navigation retains evidence so the card can be rebuilt on return
		// (R15); exit and disconnect drop it: nothing can be decided after.
		if (sessionId === undefined) this.host.turnSession.clearPendingApprovals();
	}

	/** Retire approval evidence and cards for a session whose turn ended. */
	clear(sessionId: string): void {
		for (const [requestId, event] of this.host.turnSession.pendingApprovalEntries()) {
			if (event.sessionId === sessionId) this.host.turnSession.deletePendingApproval(requestId);
		}
		for (const entry of this.host.turnSession.approvalDialogEntries()) {
			if (entry.sessionId === sessionId) {
				entry.card.setRecorded("request ended");
				entry.close();
			}
		}
	}

	/** Rebuild review cards retained while their session was hidden (R15). */
	restore(sessionId: string): void {
		if (!this.host.turnSession.isRunning(sessionId)) return;
		for (const event of restorableApprovalEvents(this.host, sessionId)) void this.prompt(event);
	}

	/**
	 * F-30: pending approvals are parked server-side in the permission store;
	 * a session hidden while its approval arrived never received the event, so
	 * returning to it re-reads the pending rows and reopens decision-capable
	 * cards. Rows are the same redacted public view the wire event is shaped
	 * from (`machina/protocol.approval_fields`), and the synthesized event
	 * mirrors that mapping exactly. Best-effort: a failed or stale re-read
	 * keeps whatever retained prompts already show and never resolves
	 * anything by itself.
	 */
	async rehydrate(sessionId: string): Promise<void> {
		if (!rehydrationAllowed(this.host, sessionId)) return;
		const result = await this.host
			.clientRequest<{ approvals?: unknown }>("approvals.list", { sessionId, includeChildren: true })
			.catch(() => undefined);
		if (result === undefined || !rehydrationAllowed(this.host, sessionId)) return;
		for (const event of rehydrationEvents(sessionId, result.approvals, this.host.turnSession)) {
			this.host.turnSession.rememberPendingApproval(event);
			this.prompt(event, { trustedChild: event.sessionId !== sessionId });
		}
	}

	/** Park a question whose owning session is not visible; flushed on return. */
	park(event: QuestionPromptEvent): void {
		const pending = this.pendingQuestions.get(event.sessionId) ?? [];
		if (!pending.some((item) => item.requestId === event.requestId)) pending.push(event);
		this.pendingQuestions.set(event.sessionId, pending);
	}

	/** Drop every parked question for a deleted child session. */
	discard(sessionId: string): void {
		this.pendingQuestions.delete(sessionId);
	}

	flushQuestions(sessionId: string): void {
		if (this.host.current()?.id !== sessionId) return;
		const pending = this.pendingQuestions.get(sessionId);
		if (!pending?.length) return;
		const next = pending[0]!;
		void this.promptQuestion(next);
	}

	/**
	 * One structured question at a time. The tool call is waiting for this
	 * answer, so a cancelled picker is reported explicitly rather than
	 * silently leaving the turn blocked.
	 */
	async promptQuestion(event: QuestionPromptEvent): Promise<void> {
		if (this.openQuestions.has(event.requestId)) return;
		if (this.host.current()?.id !== event.sessionId) {
			this.park(event);
			return;
		}
		this.openQuestions.add(event.requestId);
		try {
			const options = event.options.map(
				(option): SelectItem => ({
					value: String(option.id),
					label: String(option.label),
					...(option.description ? { description: String(option.description) } : {}),
				}),
			);
			if (event.allowOther) {
				options.push({ value: "__other__", label: "Other…", description: "Type a different answer" });
			}
			if (!options.length) options.push({ value: "__skip__", label: "Skip this question" });
			const choice = await this.host.pick(event.question, options);
			let answer: string | undefined;
			if (choice?.value === "__other__") {
				answer = await this.host.askText({
					title: "Your answer",
					description: event.question,
					maxLength: 4_000,
				});
			} else if (choice && choice.value !== "__skip__") {
				answer = choice.label;
			}
			await this.host.request("question.answer", {
				sessionId: event.sessionId,
				requestId: event.requestId,
				...(answer === undefined ? { cancelled: true } : { answer }),
			});
		} catch (error) {
			this.host.print(`Could not answer the question: ${message(error)}`, "error");
		} finally {
			this.openQuestions.delete(event.requestId);
			const pending = this.pendingQuestions.get(event.sessionId);
			if (pending) {
				const rest = pending.filter((item) => item.requestId !== event.requestId);
				if (rest.length) {
					this.pendingQuestions.set(event.sessionId, rest);
					this.flushQuestions(event.sessionId);
				} else {
					this.pendingQuestions.delete(event.sessionId);
				}
			}
			this.host.tui.requestRender();
		}
	}

	/** Reclaim focus for the first open approval when another control stole it. */
	ensureFocus(): void {
		focusActiveApproval(this.host);
	}
}

function message(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}
