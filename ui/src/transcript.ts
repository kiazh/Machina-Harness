// Turns gateway events into transcript widgets.
//
// Kept separate from the App so the event -> widget logic can be tested by
// rendering a plain Container, with no terminal involved.

import { Container, type Component, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { transcriptCopyText } from "./chatText.ts";
import { AssistantTurn } from "./components/AssistantTurn.ts";
import { Notice } from "./components/Notice.ts";
import { ToolTurn, type ToolOutcome } from "./components/ToolTurn.ts";
import { ThoughtTurn } from "./components/ThoughtTurn.ts";
import { TurnSummary as TurnSummaryLine } from "./components/TurnSummary.ts";
import { UserTurn } from "./components/UserTurn.ts";
import { WorkGroup } from "./components/WorkGroup.ts";
import { ACTIVITY_INTERVAL_MS, type ActivitySource, type AnimationCoordinator, type AnimationSubscription } from "./design/motion.ts";
import type { NoticeKind } from "./features/index.ts";
import { uiLog } from "./debug.ts";
import type { GatewayEvent, HistoryEntry } from "./protocol.ts";

const log = uiLog.scope("transcript");

/** Retain settled scrollback rows so scrolling doesn't flatten every block on every frame. */
export class TranscriptView extends Container {
	private cachedRows: { width: number; rows: string[] } | undefined;
	private lastWidth = 0;
	private hasLiveRows = () => false;

	setLiveRowSource(hasLiveRows: () => boolean): void {
		this.hasLiveRows = hasLiveRows;
		this.invalidateRows();
	}

	invalidateRows(): void {
		this.cachedRows = undefined;
	}

	override addChild(component: Component): void {
		super.addChild(component);
		this.invalidateRows();
	}

	override removeChild(component: Component): void {
		super.removeChild(component);
		this.invalidateRows();
	}

	override clear(): void {
		super.clear();
		this.invalidateRows();
	}

	override invalidate(): void {
		super.invalidate();
		this.invalidateRows();
	}

	override handleMouse(event: TuiMouseEvent): ReturnType<Container["handleMouse"]> {
		const result = super.handleMouse(event);
		if (result && result.render !== false) this.invalidateRows();
		return result;
	}

	override render(width: number): string[] {
		const live = this.hasLiveRows();
		if (!live && this.cachedRows?.width === width) return this.cachedRows.rows;
		const rows = super.render(width);
		this.lastWidth = width;
		this.cachedRows = live ? undefined : { width, rows };
		return rows;
	}

	/**
	 * Plain text of the retained transcript pane only (no nav/sidebar/
	 * composer/footer chrome), rendered at the pane's last layout width.
	 */
	copyText(fallbackWidth = 80): string {
		const width = this.lastWidth > 0 ? this.lastWidth : Math.max(1, fallbackWidth);
		return transcriptCopyText(this.render(width));
	}
}

export interface TurnSummary {
	tokens: number;
	cancelled: boolean;
}

/**
 * Map a typed streamed outcome to its rendered state. The backend
 * `_tool_outcome` taxonomy is authoritative when present; legacy events
 * without an outcome keep the `isError` contract unchanged. A `paused` call
 * was NOT executed, so it uses the neutral awaiting-approval state, and a
 * `denied` call gets its own state — never the success check.
 */
function toolOutcomeState(outcome: string | undefined, isError: boolean): ToolOutcome {
	switch (outcome) {
		case "queued":
			return "queued";
		case "running":
			return "running";
		case "interrupted":
			return "interrupted";
		case "denied":
			return "denied";
		case "paused":
			return "awaiting_approval";
		case "outcome_unknown":
			return "outcome_unknown";
		case "failed":
			return "error";
		default:
			return isError ? "error" : "success";
	}
}

export class Transcript {
	/** Hard bound on retained transcript blocks; older blocks are dropped. */
	private static readonly MAX_BLOCKS = 2000;
	/** Large live answers no longer need an animated marker every 200 ms. */
	private static readonly STREAM_ANIMATION_LIMIT = 8192;

	private readonly container: Container;
	/** Shown while waiting for the model; removed as soon as output arrives. */
	private readonly spinner: Component & { start(): void; stop(): void; setMessage?(message: string): void };
	private readonly coordinator: AnimationCoordinator | undefined;
	private readonly onOpenFile: ((path: string) => void) | undefined;
	private current: AssistantTurn | undefined;
	private wroteText = false;
	/** True while the current block is still marked streaming. */
	private assistantStreaming = false;
	/** Text rendered via deltas this turn; reconciled with canonical final. */
	private displayedChunks: string[] = [];
	/** Lazily joined projection; invalidated per appended delta. */
	private displayedJoined: string | undefined;
	/** Spinner presence is tracked explicitly, never rediscovered per delta. */
	private spinnerVisible = false;
	private readonly tools = new Map<string, ToolTurn>();
	private readonly toolSubs = new Map<string, AnimationSubscription>();
	private lastTool: ToolTurn | undefined;
	private work: WorkGroup | undefined;
	private lastWork: WorkGroup | undefined;
	private turnStartedAt = 0;
	private turnTools = 0;
	private assistantSub: AnimationSubscription | undefined;
	/** Terminal delivery guard: a repeated completion for this turn is inert. */
	private lastCompletedTurn: string | undefined;
	/** One-time disclosure that the oldest scrollback was dropped. */
	private trimNotice: Notice | undefined;

	constructor(
		container: Container,
		spinner: Component & { start(): void; stop(): void },
		coordinator?: AnimationCoordinator,
		onOpenFile?: (path: string) => void,
	) {
		this.container = container;
		this.spinner = spinner;
		this.coordinator = coordinator;
		this.onOpenFile = onOpenFile;
		if (container instanceof TranscriptView) {
			container.setLiveRowSource(() =>
				this.spinnerVisible || this.current !== undefined || this.work !== undefined || this.toolSubs.size > 0,
			);
		}
	}

	private invalidateRows(): void {
		if (this.container instanceof TranscriptView) this.container.invalidateRows();
	}

	/** Frame source for widgets: live coordinator or a static stub. */
	private get activity(): ActivitySource {
		return this.coordinator ?? { frame: (frames) => frames[0] ?? "" };
	}

	/** Joined delta text, computed only when a completion/reconcile reads it. */
	private displayedText(): string {
		if (this.displayedJoined === undefined) this.displayedJoined = this.displayedChunks.join("");
		return this.displayedJoined;
	}

	private appendDisplayed(text: string): void {
		if (text.length === 0) return;
		this.displayedChunks.push(text);
		this.displayedJoined = undefined;
	}

	private resetDisplayed(text = ""): void {
		this.displayedChunks = text.length > 0 ? [text] : [];
		this.displayedJoined = text;
	}

	addComponent(component: Component): void {
		this.retain(component);
	}

	toggleLastTool(): boolean {
		if (this.lastWork && (this.lastWork.toolCount >= 3 || this.lastWork.collapsedNow)) {
			this.lastWork.toggle();
			this.invalidateRows();
			return true;
		}
		if (!this.lastTool) return false;
		this.lastTool.toggle();
		this.invalidateRows();
		return true;
	}

	pauseForApproval(): void {
		this.hideSpinner();
	}

	/** System-authored worker prompts are evidence for the parent, not chat. */
	private static readonly INTERNAL_WORKER_REPORT = "[internal:worker-report]";

	addUser(text: string): void {
		if (text.startsWith(Transcript.INTERNAL_WORKER_REPORT)) return;
		this.retain(new UserTurn(text));
	}

	addNotice(text: string, kind: NoticeKind = "info"): void {
		if (text.startsWith(Transcript.INTERNAL_WORKER_REPORT)) return;
		this.retain(new Notice(text, kind));
	}

	addMarkdown(text: string, label = "assistant"): void {
		this.retain(this.assistant(text, undefined, label));
	}

	private assistant(text = "", activity?: ActivitySource, label = "assistant"): AssistantTurn {
		return new AssistantTurn(text, activity, label, this.onOpenFile);
	}

	/**
	 * Append one retained block, then enforce the scrollback bound. Trimming
	 * preserves the spinner, active work, and the trim disclosure. The oldest
	 * other block is dropped first.
	 */
	private retain(component: Component): void {
		if (component instanceof ToolTurn && this.container.children.at(-1) instanceof ToolTurn) {
			component.joinPreviousTool();
		}
		this.container.addChild(component);
		this.enforceScrollbackCap();
	}

	private retainWork(component: Component, kind: "thought" | "tool", toolName = ""): void {
		if (!this.work) this.work = new WorkGroup();
		if (!this.container.children.includes(this.work)) {
			this.container.addChild(this.work);
			this.enforceScrollbackCap();
		}
		this.work.add(component, kind, toolName);
		this.lastWork = this.work;
	}

	private enforceScrollbackCap(): void {
		const children = this.container.children;
		if (children.length <= Transcript.MAX_BLOCKS) return;
		if (!this.trimNotice) {
			this.trimNotice = new Notice(
				"Scrollback trimmed — earlier output was removed to bound memory.",
				"warning",
			);
		}
		if (!children.includes(this.trimNotice)) children.unshift(this.trimNotice);
		while (children.length > Transcript.MAX_BLOCKS) {
			const index = children.findIndex(
				(child) => child !== this.spinner && child !== this.trimNotice && child !== this.current && child !== this.work,
			);
			if (index === -1) break;
			children.splice(index, 1);
		}
		if (this.lastWork && !children.includes(this.lastWork)) this.lastWork = undefined;
		if (this.lastTool && !children.includes(this.lastTool) && !this.lastWork?.contains(this.lastTool)) {
			this.lastTool = undefined;
		}
	}

	clear(): void {
		this.hideSpinner();
		this.stopAssistant();
		this.stopTools();
		this.container.clear();
		this.current = undefined;
		this.resetDisplayed();
		this.wroteText = false;
		this.trimNotice = undefined;
		this.spinnerVisible = false;
		this.tools.clear();
		this.lastTool = undefined;
		this.work = undefined;
		this.lastWork = undefined;
		this.lastCompletedTurn = undefined;
		this.turnStartedAt = 0;
		this.turnTools = 0;
	}

	/** Stop live tool subscriptions without clearing content. */
	private stopTools(): void {
		for (const sub of this.toolSubs.values()) sub.stop();
		this.toolSubs.clear();
	}

	private stopAssistant(): void {
		this.current?.dispose();
		this.current?.setStreaming(false);
		this.assistantStreaming = false;
		this.assistantSub?.stop();
		this.assistantSub = undefined;
	}

	/** Re-resolve theme colors without dropping transcript content (skin switch). */
	restyle(): void {
		this.invalidateRows();
		for (const child of this.container.children) {
			if (child && typeof child === "object" && "refreshSkin" in child) {
				(child as { refreshSkin(): void }).refreshSkin();
			}
		}
	}

	/** Re-render a stored conversation (from session.resume). */
	replay(history: HistoryEntry[]): void {
		let index = 0;
		const addTool = (entry: HistoryEntry): ToolTurn => {
			const item = entry as HistoryEntry & { tool?: string; content: string };
			const card = new ToolTurn(item.tool ?? "tool", {}, this.activity);
			card.settle({ text: item.content, backendTruncated: false, locallyTruncated: false }, "historical");
			this.lastTool = card;
			return card;
		};
		while (index < history.length) {
			const entry = history[index];
			if (entry.role === "user") {
				this.addUser(entry.content);
				index += 1;
				const segment: HistoryEntry[] = [];
				while (index < history.length && history[index]?.role !== "user") {
					segment.push(history[index]!);
					index += 1;
				}
				let finalIndex = -1;
				for (let cursor = segment.length - 1; cursor >= 0; cursor--) {
					if (segment[cursor]?.role === "assistant") {
						finalIndex = cursor;
						break;
					}
				}
				const group = new WorkGroup();
				const notices: HistoryEntry[] = [];
				for (let cursor = 0; cursor < segment.length; cursor++) {
					if (cursor === finalIndex) continue;
					const item = segment[cursor]!;
					if (item.role === "assistant") {
						group.add(new ThoughtTurn(this.assistant(item.content), true), "thought");
					} else if (item.role === "tool") {
						group.add(addTool(item), "tool", item.tool ?? "tool");
					} else {
						notices.push(item);
					}
				}
				if (!group.empty) {
					this.container.addChild(group);
					group.finish(0);
					this.lastWork = group;
				}
				if (finalIndex >= 0) {
					const final = segment[finalIndex]!;
					if (final.role === "assistant") this.retain(this.assistant(final.content));
				}
				for (const item of notices) this.addNotice(item.content);
				continue;
			}
			if (entry.role === "assistant") this.retain(this.assistant(entry.content));
			else if (entry.role === "tool") this.retain(addTool(entry));
			else this.addNotice(entry.content);
			index += 1;
		}
	}

	/** Apply one event. Returns a summary when the turn completes. */
	apply(event: GatewayEvent): TurnSummary | undefined {
		this.invalidateRows();
		switch (event.type) {
		case "message.start":
			this.stopAssistant();
			this.current = undefined;
				this.work = undefined;
			this.wroteText = false;
			this.resetDisplayed();
			this.lastCompletedTurn = undefined;
			this.turnStartedAt = Date.now();
			this.turnTools = 0;
			this.showSpinner();
			return undefined;
		case "message.delta":
			this.hideSpinner();
			if (typeof event.text !== "string" || !event.text) {
				log.warn("message.delta.invalid", { session: event.sessionId, turn: event.turnId, type: typeof event.text });
				return undefined;
			}
			if (!this.current) {
				this.current = this.assistant("", this.activity);
				this.current.setStreaming(true);
				this.assistantStreaming = true;
				this.retainWork(this.current, "thought");
				this.assistantSub = this.coordinator?.subscribe("assistant:stream", ACTIVITY_INTERVAL_MS);
			}
			this.current.append(event.text);
			if (this.current.getText().length > Transcript.STREAM_ANIMATION_LIMIT && this.assistantStreaming) {
				this.stopAssistant();
			}
			this.appendDisplayed(event.text);
			this.wroteText = true;
			return undefined;
		case "tool.start": {
			this.hideSpinner();
			this.stopAssistant();
			if (typeof event.id !== "string" || !event.id) {
				log.warn("tool.start.invalid", { session: event.sessionId, turn: event.turnId, name: event.name });
				return undefined;
			}
			if (this.current && this.work) {
				const thought = new ThoughtTurn(this.current);
				this.work.replace(this.current, thought);
			}
			this.current = undefined; // text after the tool starts a new block
			const card = new ToolTurn(event.name, event.args, this.activity);
			this.turnTools += 1;
			this.tools.set(event.id, card);
			this.lastTool = card;
			this.retainWork(card, "tool", event.name);
			if (this.coordinator) {
				this.toolSubs.get(event.id)?.stop();
				this.toolSubs.set(event.id, this.coordinator.subscribe(`tool:${event.id}`, ACTIVITY_INTERVAL_MS));
			}
			return undefined;
		}
		case "tool.complete": {
			// Unknown tool IDs never manufacture a tool card.
			if (typeof event.id !== "string" || !event.id) {
				log.warn("tool.complete.invalid", { session: event.sessionId, turn: event.turnId, name: event.name });
				return undefined;
			}
			const card = this.tools.get(event.id);
			card?.settle(
				{ text: event.result, backendTruncated: event.truncated ?? false, locallyTruncated: false },
				toolOutcomeState(event.outcome, event.isError),
			);
			this.toolSubs.get(event.id)?.stop();
			this.toolSubs.delete(event.id);
			this.tools.delete(event.id);
			this.showSpinner();
			return undefined;
		}
			case "usage":
				return undefined;
			case "error":
				this.hideSpinner();
				this.stopAssistant();
				this.addNotice(
					typeof event.message === "string" && event.message
						? event.message
						: "The gateway reported an error without a message.",
					"error",
				);
				return undefined;
		case "message.stopping":
			// AH-AUDIT-028: cleanup state — the turn is stopping but
			// ownership is not yet released. Stay blocked; the terminal
			// message.complete still follows exactly once. Activity goes
			// static; the guard lives in the App.
			this.suspend();
			this.addNotice("Stopping…", "warning");
			return undefined;
			case "turn.started":
				return undefined;
			case "needs_approval":
			case "permission.required":
				return undefined;
			case "approval.resolved":
			case "permission.resolved":
				return undefined;
			case "approval.resumed":
				return undefined;
			case "turn.ownership_lost":
				this.hideSpinner();
				this.stopAssistant();
				this.addNotice("Turn ownership was lost; stopping the running action.", "warning");
				return undefined;
		case "turn.cleanup_pending":
			this.hideSpinner();
			this.addNotice("Stopping: waiting for the running action to finish cleanup.", "warning");
			return undefined;
		case "message.complete": {
			this.hideSpinner();
			// Duplicate terminal delivery for an already-retired turn is inert.
			if (this.lastCompletedTurn !== undefined && this.lastCompletedTurn === event.turnId) return undefined;
			this.lastCompletedTurn = event.turnId;
			const completion = typeof event.text === "string" ? event.text : "";
			// AH-AUDIT-027: reconcile with the canonical final content.
			// Deltas alone may omit a withheld redaction tail: when the
			// canonical text extends what was displayed, append exactly
			// the missing suffix (never a duplicate). With no deltas,
			// render the canonical text once. When the canonical text
			// replaces streamed content instead of extending it, reconcile
			// the current text block to the canonical content so discarded
			// raw deltas are never exposed alongside it.
			if (!this.wroteText && completion) {
				this.retain(this.assistant(completion));
				this.resetDisplayed(completion);
			} else if (completion && completion !== this.displayedText()) {
				const displayed = this.displayedText();
				if (completion.startsWith(displayed)) {
					const missing = completion.slice(displayed.length);
					if (missing) {
						if (this.current) this.current.append(missing);
						else {
							this.current = this.assistant(missing);
							this.retain(this.current);
						}
						this.appendDisplayed(missing);
					}
				} else if (this.current) {
					this.current.setText(completion);
					this.resetDisplayed(completion);
				} else {
					this.retain(this.assistant(completion));
					this.resetDisplayed(completion);
				}
			}
			if (event.cancelled) {
				this.addNotice("Stopped.", "warning");
				for (const card of this.tools.values()) {
					card.settle({ text: "", backendTruncated: false, locallyTruncated: false }, "interrupted");
				}
			} else {
				// A missing tool completion is not evidence of success.
				for (const card of this.tools.values()) {
					card.settle({ text: "", backendTruncated: false, locallyTruncated: false }, "outcome_unknown");
				}
			}
			const elapsed = this.turnStartedAt > 0 ? Date.now() - this.turnStartedAt : 0;
			const final = this.current;
			if (this.work) {
				if (final) {
					this.work.detach(final);
					if (!this.container.children.includes(final)) this.container.addChild(final);
				}
				this.work.finish(elapsed);
				if (!this.work.empty) {
					this.lastWork = this.work;
				}
				if (this.work.empty) {
					this.container.removeChild(this.work);
					this.lastWork = undefined;
				}
				this.work = undefined;
			}
			this.stopAssistant();
			this.stopTools();
			this.tools.clear();
			this.current = undefined;
			this.turnStartedAt = 0;
			this.retain(
				new TurnSummaryLine({
					elapsedMs: elapsed,
					tools: this.turnTools,
					tokens: event.tokens,
					completionTokens: event.completionTokens,
					cancelled: event.cancelled,
				}),
			);
			this.turnTools = 0;
			return { tokens: event.tokens, cancelled: event.cancelled };
		}
	}
}

	private showSpinner(): void {
		if (this.spinnerVisible) return;
		this.spinnerVisible = true;
		this.container.addChild(this.spinner);
		this.spinner.start();
		// The shared animation coordinator owns render demand; elapsed text
		// (if shown) derives from timestamps at render. No private ticker here.
		this.spinner.setMessage?.("Thinking…");
	}

	private hideSpinner(): void {
		if (!this.spinnerVisible) return;
		this.spinnerVisible = false;
		this.spinner.stop();
		this.container.removeChild(this.spinner);
	}

	/** Stop activity presentation without clearing content (disconnect/exit/switch). */
	suspend(phase: "stopping" | "cleanup_pending" = "stopping"): void {
		this.invalidateRows();
		this.hideSpinner();
		this.stopAssistant();
		this.stopTools();
		for (const card of this.tools.values()) card.setMotionPaused(phase);
	}
}
