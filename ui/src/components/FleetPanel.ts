// Activity › Fleet panel: one unified, live work list combining external
// harnesses (status, background jobs, streamed ACP sessions, approvals) with
// control-plane worktrees, ships, triggers, deliveries and teams. Embedded in
// StatusPage; selection and refresh stay keyed by stable entry keys.

import {
	Key,
	matchesKey,
	truncateToWidth,
	visibleWidth,
	type TUI,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import { inspectLayout, selectionWindow } from "../design/inspect.ts";
import { sanitizeDisplay, wrapDisplay } from "../design/text.ts";
import { describeError, uiLog } from "../debug.ts";
import {
	approvalSummary,
	fleetActionHints,
	fleetSourceErrors,
	formatElapsed,
	latestShipForWorktree,
	type FleetActionHandlers,
	type FleetOverview,
	type FleetRow,
} from "../fleet.ts";
import {
	buildFleetEntries,
	fleetEntriesFlat,
	fleetSummaryLine,
	type FleetEntry,
} from "../fleetView.ts";
import {
	firstPendingApproval,
	firstRunningAcp,
	firstRunningJob,
	formatIsoElapsed,
	harnessActionHints,
	preferredAcpSession,
	type HarnessActionHandlers,
	type HarnessActionOutcome,
	type HarnessJobView,
	type HarnessSnapshot,
	type HarnessStateTone,
	type HarnessViewRow,
} from "../harnesses.ts";
import { selectionBar, theme } from "../theme.ts";

const log = uiLog.scope("fleet");

interface PromptState {
	kind: "confirm" | "input";
	title: string;
	detail: string;
	value?: string;
	submit: (value?: string) => void;
}

interface Hitbox {
	x: number;
	width: number;
	y: number;
	key?: string;
}

type FeedbackTone = "success" | "error" | "info";
type WrappedPush = (text: string, tone?: (value: string) => string, prefix?: string) => void;

function lineText(text: string): string {
	return sanitizeDisplay(text).replace(/\s+/g, " ").trim();
}

function clipLine(text: string, max: number): string {
	const clean = lineText(text);
	return clean.length > max ? `${clean.slice(0, Math.max(1, max - 1))}…` : clean;
}

function clipTail(text: string, max: number): string {
	const clean = sanitizeDisplay(text).trim();
	return clean.length > max ? `…${clean.slice(-max)}` : clean;
}

function between(left: string, right: string, width: number): string {
	const w = Math.max(1, width);
	if (!right) return truncateToWidth(left, w, "…");
	const maxRight = Math.max(1, Math.min(visibleWidth(right), Math.floor(w * 0.62)));
	const rightText = truncateToWidth(right, maxRight, "…");
	const room = Math.max(0, w - visibleWidth(rightText) - 1);
	const first = truncateToWidth(left, room, "…");
	const gap = Math.max(0, w - visibleWidth(first) - visibleWidth(rightText));
	return `${first}${" ".repeat(gap)}${rightText}`;
}

function toneForState(tone: HarnessStateTone): (text: string) => string {
	switch (tone) {
		case "error": return theme.error;
		case "warning": return theme.warning;
		case "success": return theme.success;
		default: return theme.muted;
	}
}

function stateStyle(state: string | undefined): (text: string) => string {
	const value = (state ?? "").toLowerCase();
	if (/(error|failed|denied|disconnected|offline)/.test(value)) return theme.error;
	if (/(pending|queued|paused|starting|awaiting)/.test(value)) return theme.warning;
	if (/\b(running|connected|ok|ready|active|approved|live|passed)\b/.test(value) && !/\bnot\b/.test(value)) {
		return theme.success;
	}
	return theme.muted;
}

/** Compact streamed ACP line: plain text for answers/thoughts, verb for tools. */
function acpEventLine(event: HarnessViewRow["acpSessions"][number]["historyTail"][number]): string {
	if (event.type === "text") return String(event.content ?? "");
	if (event.type === "thought") return `thought · ${String(event.content ?? "")}`;
	if (event.type === "tool_call") {
		return `tool · ${String(event.title ?? event.name ?? event.toolCallId ?? "tool")}${event.kind ? ` (${String(event.kind)})` : ""}`;
	}
	if (event.type === "tool_update") {
		return `tool · ${String(event.title ?? event.toolCallId ?? "tool")} · ${String(event.toolStatus ?? "")}`;
	}
	if (event.type === "plan") return `plan · ${Array.isArray(event.entries) ? event.entries.length : 0} step(s)`;
	if (event.type === "usage") return `usage · ${String(event.used ?? "?")}/${String(event.size ?? "?")}`;
	if (event.type === "notice") return `notice · ${String(event.severity ?? "")} ${String(event.description ?? "")}`.trim();
	if (event.type === "error") return `error · ${String(event.error ?? "failed")}`;
	if (event.type === "done") {
		return `done · ${String(event.stopReason ?? "end_turn")}${event.timedOut ? " (timed out)" : ""}${event.backpressureDropped ? ` · ${String(event.backpressureDropped)} update(s) dropped` : ""}`;
	}
	if (event.type === "update") return `update · ${String(event.sessionUpdate ?? "event")}`;
	return String(event.type);
}

function message(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

function acpSessionIssue(session: { state: string; promptState?: { stopReason?: string | null; error?: string } }): boolean {
	const prompt = session.promptState;
	return session.state === "failed"
		|| session.state === "closed"
		|| prompt?.stopReason === "failed"
		|| prompt?.stopReason === "refusal"
		|| Boolean(prompt?.error);
}

export class FleetPanel {
	private readonly tui: TUI;
	private readonly snapshot: () => HarnessSnapshot;
	private readonly harnessActions: HarnessActionHandlers;
	private readonly fleetActions?: FleetActionHandlers;
	private prompt: PromptState | undefined;
	private feedback: { text: string; tone: FeedbackTone } | undefined;
	private selectedKey: string | undefined;
	private preferredKey: string | undefined;
	private readonly expanded = new Set<string>();
	private detailScroll = 0;
	private detailMax = 0;
	private detailPage = 8;
	private hitboxes: Hitbox[] = [];
	private wheelRegions: Array<{ x: number; width: number; y0: number; y1: number; kind: "list" | "detail" }> = [];

	constructor(
		tui: TUI,
		snapshot: () => HarnessSnapshot,
		harnessActions: HarnessActionHandlers,
		fleetActions?: FleetActionHandlers,
	) {
		this.tui = tui;
		this.snapshot = snapshot;
		this.harnessActions = harnessActions;
		this.fleetActions = fleetActions;
	}

	/** Total selectable entries (used by Activity's Fleet tab count). */
	rowCount(): number {
		return fleetEntriesFlat(this.snapshot()).length;
	}

	/** Refresh the harness/fleet sources (also used when switching to Fleet). */
	refresh(): void {
		this.harnessActions.refresh();
		this.fleetActions?.refresh();
	}

	/** Preselect one harness (used by `/harnesses <key>`) once data arrives. */
	preferHarness(key: string): void {
		const normalized = key.trim().toLowerCase();
		if (!normalized) return;
		this.preferredKey = normalized;
		const snap = this.snapshot();
		this.applyPreferred(fleetEntriesFlat(snap), snap);
		this.tui.requestRender();
	}

	/** True while a confirm/input prompt owns the keyboard. */
	promptActive(): boolean {
		return this.prompt !== undefined;
	}

	/** Drop any open prompt when Activity switches away from Fleet. */
	resetPrompt(): void {
		this.prompt = undefined;
	}

	dispose(): void {
		this.invalidate();
	}

	invalidate(): void {
		this.hitboxes = [];
		this.wheelRegions = [];
	}

	private applyPreferred(entries: FleetEntry[], snap: HarnessSnapshot): void {
		if (!this.preferredKey) return;
		const needle = this.preferredKey;
		const match = entries.find((entry) =>
			entry.kind === "harness" && entry.harness !== undefined
			&& (entry.harness.key.toLowerCase() === needle
				|| entry.harness.acpAgentName.toLowerCase() === needle
				|| entry.harness.label.toLowerCase() === needle),
		);
		if (match) {
			if (this.selectedKey !== match.key) {
				this.selectedKey = match.key;
				this.detailScroll = 0;
			}
			this.preferredKey = undefined;
			return;
		}
		if (entries.length > 0 || snap.interop || snap.fleet) this.preferredKey = undefined;
	}

	private syncSelection(entries: FleetEntry[]): FleetEntry | undefined {
		const current = this.selectedKey ? entries.find((entry) => entry.key === this.selectedKey) : undefined;
		if (current) return current;
		const next = entries[0];
		if (this.selectedKey !== next?.key) {
			this.selectedKey = next?.key;
			this.detailScroll = 0;
		}
		return next;
	}

	private selectIndex(entries: FleetEntry[], index: number): void {
		if (!entries.length) return;
		const target = entries[Math.max(0, Math.min(entries.length - 1, index))];
		if (!target) return;
		if (target.key !== this.selectedKey) {
			this.preferredKey = undefined;
			this.selectedKey = target.key;
			this.detailScroll = 0;
			this.tui.requestRender();
		}
	}

	private moveSelection(entries: FleetEntry[], delta: number): void {
		if (!entries.length) return;
		const index = Math.max(0, entries.findIndex((entry) => entry.key === this.selectedKey));
		this.selectIndex(entries, index + delta);
	}

	handleInput(data: string): boolean {
		if (this.prompt) {
			this.handlePromptInput(data);
			return true;
		}
		const snap = this.snapshot();
		const entries = fleetEntriesFlat(snap);
		this.applyPreferred(entries, snap);
		const selected = this.syncSelection(entries);
		if (data === "j" || matchesKey(data, Key.down)) {
			this.moveSelection(entries, 1);
			return true;
		}
		if (data === "k" || matchesKey(data, Key.up)) {
			this.moveSelection(entries, -1);
			return true;
		}
		if (matchesKey(data, Key.home)) {
			this.selectIndex(entries, 0);
			return true;
		}
		if (matchesKey(data, Key.end)) {
			this.selectIndex(entries, entries.length - 1);
			return true;
		}
		if (matchesKey(data, Key.pageUp) || matchesKey(data, Key.pageDown)) {
			const direction = matchesKey(data, Key.pageUp) ? -1 : 1;
			this.detailScroll = Math.max(
				0,
				Math.min(this.detailMax, this.detailScroll + direction * Math.max(1, this.detailPage)),
			);
			this.tui.requestRender();
			return true;
		}
		if (data === "r") {
			this.refresh();
			this.setFeedback("Refreshing fleet…", "info");
			return true;
		}
		if (!selected) return false;
		if (data === " " || matchesKey(data, Key.enter)) {
			if (this.expanded.has(selected.key)) this.expanded.delete(selected.key);
			else this.expanded.add(selected.key);
			this.detailScroll = 0;
			this.tui.requestRender();
			return true;
		}
		if (selected.kind !== "harness") return this.handleFleetAction(selected, data, snap);
		const row = selected.harness;
		if (!row) return false;
		switch (data) {
			case "g": this.beginRegister(row); return true;
			case "u": this.beginUnregister(row); return true;
			case "n": this.beginRun(row, snap); return true;
			case "c": this.beginConnect(row); return true;
			case "p": this.beginAcpPrompt(row); return true;
			case "s": this.beginStopJob(row); return true;
			case "t": this.beginCancelAcp(row); return true;
			case "a": this.beginApproval(row, "approved"); return true;
			case "d": this.beginApproval(row, "denied"); return true;
			case "x": this.beginDisconnectAcp(row); return true;
			case "o": this.beginOpenSession(row); return true;
			default: return false;
		}
	}

	/** Control-plane row keys: worktrees, ships, triggers, deliveries. */
	private handleFleetAction(entry: FleetEntry, data: string, snap: HarnessSnapshot): boolean {
		const row = entry.fleet;
		const overview = snap.fleet;
		if (!row || !overview) return false;
		if (row.kind === "team" || row.kind === "team-summary") return false;
		if ((row.kind === "worktree" && row.worktree) || (row.kind === "ship" && row.ship)) {
			const worktree = row.worktree;
			const ship = row.kind === "ship" ? row.ship : (worktree ? latestShipForWorktree(overview, worktree.id) : undefined);
			const planned = ship?.status === "planned";
			if (data === "s" && row.kind === "worktree" && worktree) {
				const action = this.fleetAction(() => this.fleetActions!.planShip(worktree.id, "commit", worktree.branch));
				if (action) this.runAction("Planning ship", action);
				return true;
			}
			if (data === "P" && row.kind === "worktree" && worktree) {
				const action = this.fleetAction(() => this.fleetActions!.planShip(worktree.id, "pr", worktree.branch));
				if (action) this.runAction("Planning PR ship", action);
				return true;
			}
			if (data === "x") {
				if (!planned || !ship) {
					this.setFeedback("Create a ship plan first (s commit, P draft PR), then confirm execution.", "info");
					return true;
				}
				const actionsBits = ship.plan?.actions ?? {};
				const review = ship.plan?.review?.total ?? 0;
				const checks = (ship.plan?.checks ?? []).map((check) => check.name).join(", ") || "none";
				this.confirmFleetAction(
					`Execute ship ${ship.id.slice(0, 8)}?`,
					`Branch ${ship.branch} → ${ship.baseBranch || "base"} · digest ${ship.digest} · ` +
						`actions commit=${Boolean(actionsBits.commit)} push=${Boolean(actionsBits.push)} pr=${Boolean(actionsBits.pr)} · ` +
						`review ${review} finding(s) · checks: ${checks}. ` +
						"Fixed argv git/gh run only after this explicit confirmation; failures stop before later steps.",
					`Execute ship ${ship.id.slice(0, 8)}`,
					() => this.fleetActions!.executeShip(ship.id, ship.digest),
				);
				return true;
			}
			if (data === "b") {
				if (!planned || !ship) {
					this.setFeedback("No planned ship to abort.", "info");
					return true;
				}
				this.confirmFleetAction(
					`Abort planned ship ${ship.id.slice(0, 8)}?`,
					"Nothing has executed yet; the plan is marked aborted and requires a new plan.",
					`Abort ship ${ship.id.slice(0, 8)}`,
					() => this.fleetActions!.abortShip(ship.id),
				);
				return true;
			}
			if (data === "d" && row.kind === "worktree" && worktree) {
				this.confirmFleetAction(
					`Discard worktree ${worktree.branch}?`,
					`Removes ${worktree.path || "the worktree"} (${worktree.status}, ${worktree.changedFiles.length} changed file(s), ` +
						`ahead ${worktree.aheadCommits}/behind ${worktree.behindCommits}). Uncommitted changes are lost.`,
					"Discard & clean",
					() => this.fleetActions!.cleanupWorktree(worktree.id),
				);
				return true;
			}
		}
		if (row.kind === "trigger" && row.trigger && data === "t") {
			const trigger = row.trigger;
			const next = !trigger.enabled;
			this.confirmFleetAction(
				`${next ? "Resume" : "Pause"} trigger ${trigger.name}?`,
				next
					? "Resumed triggers accept signed deliveries again (approval-paused by default)."
					: "Paused triggers reject deliveries until resumed; pending deliveries still require a decision.",
				`${next ? "Resume" : "Pause"} trigger`,
				() => this.fleetActions!.setTrigger(trigger.id, next),
			);
			return true;
		}
		if (row.kind === "delivery" && row.delivery && (data === "a" || data === "x")) {
			const delivery = row.delivery;
			if (delivery.status !== "pending_approval") {
				this.setFeedback(`Delivery is ${delivery.status}; no decision needed.`, "info");
				return true;
			}
			const approve = data === "a";
			this.confirmFleetAction(
				approve ? "Approve trigger delivery?" : "Reject trigger delivery?",
				`Trigger ${delivery.triggerName || delivery.triggerId} · event ${delivery.eventType || "event"} · ` +
					`key ${delivery.deliveryKey} · ${approve ? "maps to a durable ask-capped turn on the trigger session." : "no turn is created."}`,
				approve ? "Approve delivery" : "Reject delivery",
				() => approve
					? this.fleetActions!.approveDelivery(delivery.id)
					: this.fleetActions!.rejectDelivery(delivery.id),
			);
			return true;
		}
		return false;
	}

	private fleetAction(action: () => Promise<string>): (() => Promise<HarnessActionOutcome>) | undefined {
		if (!this.fleetActions) {
			this.setFeedback("Fleet actions are unavailable in this host.", "error");
			return undefined;
		}
		return async () => ({ ok: true, message: await action() });
	}

	private confirmFleetAction(
		title: string,
		detail: string,
		label: string,
		action: () => Promise<string>,
	): void {
		const wrapped = this.fleetAction(action);
		if (!wrapped) return;
		this.openPrompt({ kind: "confirm", title, detail, submit: () => this.runAction(label, wrapped) });
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; focus?: boolean; render?: boolean } | undefined {
		if (event.type === "wheel") {
			const delta = event.wheelDelta ?? 0;
			if (!delta) return undefined;
			const region = this.wheelRegions.find((area) =>
				event.x >= area.x && event.x < area.x + area.width && event.y >= area.y0 && event.y < area.y1,
			);
			if (!region) return undefined;
			if (region.kind === "list") {
				const entries = fleetEntriesFlat(this.snapshot());
				this.moveSelection(entries, delta > 0 ? 1 : -1);
			} else {
				const step = Math.max(1, Math.floor(this.detailPage / 2));
				this.detailScroll = Math.max(0, Math.min(this.detailMax, this.detailScroll + (delta > 0 ? step : -step)));
				this.tui.requestRender();
			}
			return { handled: true, focus: true, render: true };
		}
		if (event.type !== "click" || event.button !== "left") return undefined;
		const hit = this.hitboxes.find((candidate) =>
			event.y === candidate.y && event.x >= candidate.x && event.x < candidate.x + candidate.width,
		);
		if (!hit?.key) return undefined;
		const entries = fleetEntriesFlat(this.snapshot());
		const target = entries.find((entry) => entry.key === hit.key);
		if (!target) return undefined;
		this.preferredKey = undefined;
		if (this.selectedKey !== target.key) {
			this.selectedKey = target.key;
			this.detailScroll = 0;
		}
		this.tui.requestRender();
		return { handled: true, focus: true, render: true };
	}

	private setFeedback(text: string, tone: FeedbackTone): void {
		this.feedback = { text, tone };
		this.tui.requestRender();
	}

	private openPrompt(prompt: PromptState): void {
		this.prompt = prompt;
		this.detailScroll = 0;
		this.tui.requestRender();
	}

	private runAction(label: string, action: () => Promise<HarnessActionOutcome>): void {
		this.setFeedback(`${label}…`, "info");
		void action()
			.then((outcome) => {
				this.setFeedback(outcome?.message || `${label} complete.`, outcome?.ok ? "success" : "error");
			})
			.catch((error) => {
				this.setFeedback(`${label} failed: ${message(error)}`, "error");
			});
	}

	private confirmAction(
		title: string,
		detail: string,
		label: string,
		action: () => Promise<HarnessActionOutcome>,
	): void {
		this.openPrompt({ kind: "confirm", title, detail, submit: () => this.runAction(label, action) });
	}

	private inputAction(
		title: string,
		detail: string,
		label: string,
		action: (value: string) => Promise<HarnessActionOutcome>,
	): void {
		this.openPrompt({
			kind: "input",
			title,
			detail,
			submit: (value) => this.runAction(label, () => action(value ?? "")),
		});
	}

	private handlePromptInput(data: string): void {
		const prompt = this.prompt;
		if (!prompt) return;
		if (matchesKey(data, Key.escape)) {
			this.prompt = undefined;
			this.setFeedback(
				prompt.kind === "input" ? "Cancelled; nothing was sent." : "Cancelled; nothing was changed.",
				"info",
			);
			return;
		}
		if (prompt.kind === "confirm") {
			if (data === "y" || data === "Y") {
				this.prompt = undefined;
				prompt.submit();
				return;
			}
			if (data === "n" || data === "N") {
				this.prompt = undefined;
				this.setFeedback("Cancelled; nothing was changed.", "info");
			}
			return;
		}
		if (matchesKey(data, Key.enter)) {
			const value = (prompt.value ?? "").trim();
			if (!value) {
				this.setFeedback("Enter prompt text before sending (Esc cancels).", "error");
				return;
			}
			this.prompt = undefined;
			prompt.submit(value);
			return;
		}
		if (matchesKey(data, Key.backspace) || matchesKey(data, Key.delete)) {
			prompt.value = (prompt.value ?? "").slice(0, -1);
			this.tui.requestRender();
			return;
		}
		if (data.startsWith("\x1b")) return;
		const printable = Array.from(data)
			.filter((char) => {
				const code = char.codePointAt(0) ?? 0;
				return code >= 0x20 && code !== 0x7f;
			})
			.join("");
		if (printable) {
			prompt.value = `${prompt.value ?? ""}${printable}`.slice(0, 20_000);
			this.tui.requestRender();
		}
	}

	private beginRegister(row: HarnessViewRow): void {
		if (!row.interop) {
			this.setFeedback(`${row.label} has no interop registration entry; only detected harnesses can be registered.`, "info");
			return;
		}
		const key = row.interop.key;
		this.confirmAction(
			`Register Machina's MCP server with ${row.label}?`,
			`This writes ${row.label} config outside this repository.`,
			"Register",
			() => this.harnessActions.register(key),
		);
	}

	private beginUnregister(row: HarnessViewRow): void {
		if (!row.interop) {
			this.setFeedback(`${row.label} has no interop registration entry.`, "info");
			return;
		}
		const key = row.interop.key;
		this.confirmAction(
			`Remove Machina's MCP server registration from ${row.label}?`,
			`This edits ${row.label} config outside this repository.`,
			"Unregister",
			() => this.harnessActions.unregister(key),
		);
	}

	private beginRun(row: HarnessViewRow, snap: HarnessSnapshot): void {
		if (!row.runSupported) {
			this.setFeedback(
				`${row.label}: running a task is not supported${row.runHint ? ` — ${row.runHint}` : ""}.`,
				"info",
			);
			return;
		}
		const timeout = snap.interop?.runTimeoutSeconds;
		if (typeof timeout !== "number" || !Number.isFinite(timeout) || timeout <= 0) {
			this.setFeedback(
				`${row.label}: this gateway does not report its harness run deadline; refusing to start a task the UI could not wait for. Update Machina, or run it from the shell: machina harnesses run ${row.key} "<prompt>".`,
				"error",
			);
			return;
		}
		const key = row.interop?.key ?? row.key;
		this.openPrompt({
			kind: "input",
			title: `Run a task in ${row.label}`,
			detail: `${row.runHint ?? "Delegates one prompt into the external harness."} The harness runs with access to this host.`,
			submit: (value) => {
				const promptText = (value ?? "").trim();
				if (!promptText) {
					this.setFeedback("Empty prompt — nothing was run.", "info");
					return;
				}
				this.openPrompt({
					kind: "confirm",
					title: `Run this prompt inside ${row.label}?`,
					detail: "It executes in the external harness with host access (files, network, tools).",
					submit: () => this.runAction("Run task", () => this.harnessActions.runTask(key, promptText)),
				});
			},
		});
	}

	private beginConnect(row: HarnessViewRow): void {
		const agent = row.acpAgentName;
		if (!row.acpAvailable) {
			this.setFeedback(`${agent} is not installed or on PATH; install its ACP adapter first.`, "error");
			return;
		}
		if (row.connected) {
			this.setFeedback(`${row.label} already has a live ACP session.`, "info");
			return;
		}
		this.confirmAction(
			`Connect ${agent} over ACP?`,
			"Starts the external agent over stdio with a scrubbed environment (no Machina/provider secrets). It runs under its own authority; mutating/executing permission requests create durable Machina approvals (mode ask).",
			"Connect ACP",
			() => this.harnessActions.connectAgent(agent),
		);
	}

	private beginAcpPrompt(row: HarnessViewRow): void {
		const session = preferredAcpSession(row);
		if (!session) {
			this.setFeedback(
				row.acpAvailable
					? `No live ACP session for ${row.label}; press c to connect.`
					: `No live ACP session for ${row.label}; the ACP adapter is not installed.`,
				"info",
			);
			return;
		}
		const running = Boolean(session.promptState?.running);
		this.inputAction(
			running ? `Steer ${session.agent} (queued after current turn)` : `Prompt ${session.agent}`,
			"External ACP content is untrusted; Machina bridges permission requests through its broker and never auto-approves them.",
			"Prompt",
			(value) => this.harnessActions.promptAcp(session.id, value),
		);
	}

	private beginStopJob(row: HarnessViewRow): void {
		const job = firstRunningJob(row);
		if (!job) {
			this.setFeedback(`No running background job for ${row.label}.`, "info");
			return;
		}
		this.confirmAction(
			`Stop ${row.label} job ${job.id}?`,
			`Stops the background task: ${clipLine(job.task, 160)}. Partial effects may be uncertain.`,
			"Stop job",
			() => this.harnessActions.stopJob(job.owner_session_id, job.id),
		);
	}

	private beginCancelAcp(row: HarnessViewRow): void {
		const session = firstRunningAcp(row);
		if (!session) {
			this.setFeedback(`No live ACP turn to cancel for ${row.label}.`, "info");
			return;
		}
		this.confirmAction(
			`Cancel ${session.agent} turn?`,
			`Sends session/cancel to the external agent (${session.id}). Cancellation is best effort; partial effects may be uncertain.`,
			"Cancel ACP turn",
			() => this.harnessActions.cancelAcp(session.id),
		);
	}

	private beginApproval(row: HarnessViewRow, verdict: "approved" | "denied"): void {
		const found = firstPendingApproval(row);
		if (!found) {
			this.setFeedback(`No pending permission request for ${row.label}.`, "info");
			return;
		}
		const { session, approval } = found;
		const machinaSessionId = approval.sessionId || session.machinaSessionId || "";
		if (!machinaSessionId) {
			this.setFeedback("Approval has no bound Machina session; refusing to send a decision.", "error");
			return;
		}
		const bits = [
			`Operation: ${approval.operation || "action"}`,
			`Target: ${approval.target || "—"}`,
			`CWD: ${approval.cwd || "—"}`,
			`Argv: ${JSON.stringify(approval.argv ?? [])}`,
			approval.shell ? `Shell: ${approval.shell}` : "",
			`Digest: ${approval.digest || approval.contentDigest || "—"}`,
			approval.contentPreview ? `Preview: ${approval.contentPreview}` : "",
			"One-shot decision bound to the exact reviewed action; never auto-approved.",
		];
		this.confirmAction(
			verdict === "approved" ? "Approve exact external action?" : "Deny exact external action?",
			bits.filter(Boolean).join(" · "),
			verdict === "approved" ? "Approve" : "Deny",
			() => this.harnessActions.resolveApproval(machinaSessionId, approval.requestId, verdict),
		);
	}

	private beginDisconnectAcp(row: HarnessViewRow): void {
		const session = preferredAcpSession(row);
		if (!session) {
			this.setFeedback(`No live ACP session to disconnect for ${row.label}.`, "info");
			return;
		}
		this.confirmAction(
			`Disconnect ${session.agent}?`,
			`Closes ACP session ${session.id}; tears down its process${session.processId ? ` pid ${session.processId}` : ""}. Pending approvals for it are invalidated.`,
			"Disconnect ACP",
			() => this.harnessActions.closeAcp(session.id),
		);
	}

	private beginOpenSession(row: HarnessViewRow): void {
		const target = row.openTarget;
		if (!target) {
			this.setFeedback(`No conversation to open yet for ${row.label}.`, "info");
			return;
		}
		this.setFeedback(`Opening ${target.label}…`, "info");
		void this.harnessActions.openSession(target.sessionId).catch((error) => {
			this.setFeedback(`Could not open conversation: ${message(error)}`, "error");
		});
	}

	render(width: number): string[] {
		const rows = Math.max(1, this.tui.terminal.rows ?? 24);
		return this.renderEmbedded(width, rows);
	}

	/** Render the embedded panel body for Activity's combined Fleet tab. */
	renderEmbedded(width: number, rows: number): string[] {
		const columns = Math.max(1, width);
		const heightRows = Math.max(1, rows);
		let lines: string[];
		try {
			lines = this.build(columns, heightRows);
		} catch (error) {
			log.error("render.failed", { error: describeError(error) });
			lines = [
				theme.error("Fleet is unavailable."),
				theme.dim(` ${error instanceof Error ? error.message : String(error)}`),
			];
		}
		while (lines.length < heightRows) lines.push(" ".repeat(columns));
		return lines.slice(0, heightRows).map((line) => truncateToWidth(line, columns, "", true));
	}

	private build(width: number, rows: number): string[] {
		const columns = Math.max(1, width);
		const snap = this.snapshot();
		const groups = buildFleetEntries(snap);
		const allEntries = groups.flatMap((group) => group.entries);
		this.applyPreferred(allEntries, snap);
		const selected = this.syncSelection(allEntries);
		const anyData = Boolean(snap.interop || snap.fleet || allEntries.length > 0);
		const out: string[] = [];
		const push = (line = ""): void => { out.push(line); };
		this.hitboxes = [];
		this.wheelRegions = [];

		const summary = fleetSummaryLine(snap);
		if (summary) {
			const active = allEntries.some((entry) => entry.live);
			const glyph = active ? theme.success("●") : theme.muted("○");
			const pieces = wrapDisplay(summary, Math.max(8, columns - 4));
			for (const [index, piece] of pieces.entries()) {
				push(truncateToWidth(
					index === 0 ? ` ${glyph} ${theme.muted(piece)}` : `   ${theme.muted(piece)}`,
					columns, "…", true,
				));
			}
		}
		const sourceErrors = fleetSourceErrors(snap.fleet);
		if (sourceErrors.length > 0) {
			const wrapped = wrapDisplay(`Sources degraded — ${sourceErrors.join(" · ")}`, Math.max(8, columns - 3));
			for (const line of wrapped.slice(0, 2)) {
				push(truncateToWidth(` ${theme.warning("!")} ${theme.warning(line)}`, columns, "…", true));
			}
		}
		if (snap.interop?.cached) {
			const checked = snap.interop.checkedAt ? ` · checked ${lineText(snap.interop.checkedAt)}` : "";
			push(truncateToWidth(
				`  ${theme.muted(`Cached harness snapshot · live probes refreshing${checked}`)}`,
				columns, "…", true,
			));
		}
		if (snap.error) {
			const label = anyData ? "stale" : "offline";
			push(truncateToWidth(
				` ${theme.warning("!")} ${theme.warning(lineText(`Fleet ${label}: ${snap.error}`))}`,
				columns, "…", true,
			));
		} else if (snap.stale && anyData) {
			push(truncateToWidth(`  ${theme.muted("Showing the last fleet snapshot (stale).")}`, columns, "…", true));
		}
		if (this.feedback) {
			const tone = this.feedback.tone === "success" ? theme.success
				: this.feedback.tone === "error" ? theme.error : theme.info;
			push(truncateToWidth(` ${tone("•")} ${tone(lineText(this.feedback.text))}`, columns, "…", true));
		}
		if (this.prompt) {
			const isConfirm = this.prompt.kind === "confirm";
			push(truncateToWidth(
				`  ${theme.warning(`${isConfirm ? "Confirm" : "Input"}: ${lineText(this.prompt.title)}`)}`,
				columns, "…", true,
			));
			push(truncateToWidth(
				`  ${theme.muted(isConfirm ? "Press y to confirm · n or Esc to cancel" : "Type the prompt · Enter send · Esc cancel")}`,
				columns, "…", true,
			));
		}
		if (rows >= 14) push("");
		const bottom = Math.max(out.length, rows - 1);
		const bodyTop = out.length;
		const height = Math.max(1, bottom - out.length);
		if (!selected) {
			const emptyLine = snap.error
				? "Fleet is offline; check the gateway connection and press r to retry."
				: snap.loading
					? "Loading fleet status…"
					: "No harnesses or fleet work yet. Press r to refresh.";
			push(truncateToWidth(`  ${theme.text(emptyLine)}`, columns, "…", true));
			while (out.length < bottom) push("");
			push(truncateToWidth(`  ${theme.muted("r Refresh  Esc Chat  ? Keys")}`, columns, "…", true));
			return out;
		}

		const layout = inspectLayout(columns, height);
		const indexed: Array<{ section?: string; entry?: FleetEntry }> = [];
		for (const group of groups) {
			indexed.push({ section: group.label });
			for (const entry of group.entries) indexed.push({ entry });
		}
		const selectedIndex = Math.max(0, indexed.findIndex((item) => item.entry?.key === selected.key));
		const start = selectionWindow(selectedIndex, layout.listRows, indexed.length);
		const list = indexed.slice(start, start + layout.listRows);
		const gap = layout.split || height <= 5 ? 0 : 1;
		const detailHeight = Math.max(1, height - (layout.split ? 0 : list.length + gap));
		const detailContent = this.detailLines(selected, snap, layout.detailWidth);
		const needsPager = detailHeight > 1 && detailContent.length > detailHeight;
		const visibleHeight = needsPager ? detailHeight - 1 : detailHeight;
		this.detailMax = Math.max(0, detailContent.length - visibleHeight);
		this.detailPage = Math.max(1, visibleHeight - 1);
		this.detailScroll = Math.max(0, Math.min(this.detailScroll, this.detailMax));
		const detail = detailContent.slice(this.detailScroll, this.detailScroll + visibleHeight);
		if (needsPager) {
			const end = this.detailScroll + detail.length;
			detail.push(theme.muted(`Lines ${this.detailScroll + 1}–${end} of ${detailContent.length} · PgUp/PgDn`));
		}
		const detailRow = (offset: number): string => detail[offset] ?? "";
		const listRow = (offset: number, y: number): string => {
			const item = list[offset];
			if (!item) return "";
			if (item.section) {
				return theme.dim(truncateToWidth(` ${lineText(item.section)}`, layout.listWidth, "…"));
			}
			const entry = item.entry!;
			this.hitboxes.push({ x: layout.inset, width: layout.listWidth, y, key: entry.key });
			const current = entry.key === selected.key;
			const tone = toneForState(entry.stateTone);
			const prefix = current ? "❯ " : `  ${entry.glyph} `;
			const label = between(
				`${prefix}${lineText(entry.label)}`,
				current ? entry.listState : tone(entry.listState),
				layout.listWidth,
			);
			return current ? selectionBar(label, layout.listWidth) : theme.text(label);
		};
		const listBottom = layout.split ? bottom : Math.min(bottom, bodyTop + list.length);
		this.wheelRegions = layout.split
			? [
				{ x: layout.inset, width: layout.listWidth, y0: bodyTop, y1: bottom, kind: "list" },
				{ x: layout.inset + layout.listWidth + 3, width: layout.detailWidth, y0: bodyTop, y1: bottom, kind: "detail" },
			]
			: [
				{ x: layout.inset, width: layout.listWidth, y0: bodyTop, y1: listBottom, kind: "list" },
				{ x: layout.inset, width: layout.listWidth, y0: listBottom, y1: bottom, kind: "detail" },
			];
		if (layout.split) {
			for (let index = 0; index < height; index++) {
				push(layout.combine(listRow(index, out.length), detailRow(index)));
			}
		} else {
			for (let index = 0; index < list.length; index++) {
				push(layout.combine(listRow(index, out.length)));
			}
			if (gap) push("");
			for (let index = 0; index < detail.length; index++) {
				if (out.length >= bottom) break;
				push(layout.combine("", detailRow(index)));
			}
		}
		while (out.length < bottom) push("");
		const expanded = this.expanded.has(selected.key);
		const footer = `↑↓ Select  Tab Filters  Space ${expanded ? "Less" : "More"}  r Refresh  Esc Chat  ? Keys`;
		push(truncateToWidth(`  ${theme.muted(footer)}`, columns, "…", true));
		return out;
	}

	private detailLines(entry: FleetEntry, snap: HarnessSnapshot, width: number): string[] {
		const lines: string[] = [];
		const wrapWidth = Math.max(4, width);
		const pushWrapped: WrappedPush = (text, tone = theme.text, prefix = "") => {
			if (text === "") {
				lines.push("");
				return;
			}
			const room = Math.max(1, wrapWidth - visibleWidth(prefix));
			const pieces = wrapDisplay(text, room);
			if (!pieces.length) lines.push("");
			for (const piece of pieces) lines.push(`${prefix}${tone(piece)}`);
		};
		const blank = (): void => { lines.push(""); };

		if (this.prompt) {
			pushWrapped(this.prompt.title, theme.warning);
			pushWrapped(this.prompt.detail, theme.text);
			if (this.prompt.kind === "input") {
				pushWrapped(`Prompt: ${sanitizeDisplay(this.prompt.value ?? "") || "…"}`, theme.text);
			}
			blank();
		}

		if (entry.kind !== "harness" || !entry.harness) {
			if (entry.fleet && snap.fleet) {
				this.fleetDetailLines(entry.fleet, snap.fleet, pushWrapped, blank);
			}
			return lines;
		}
		const row = entry.harness;
		const expanded = this.expanded.has(entry.key);
		pushWrapped(lineText(row.label), theme.bold);
		pushWrapped(row.stateLine, toneForState(row.stateTone));
		const hints = harnessActionHints(row);
		if (hints.length) {
			const pairs: string[] = [];
			for (let index = 0; index + 1 < hints.length; index += 2) pairs.push(`${hints[index]} ${hints[index + 1]}`);
			pushWrapped(`Actions: ${pairs.join("  ")}`, theme.muted);
		} else {
			pushWrapped("No actions available yet.", theme.muted);
		}

		blank();
		pushWrapped("Status", theme.dim);
		if (row.interop) {
			const bits = [
				row.interop.installed ? `installed${row.interop.version ? ` (${row.interop.version})` : ""}` : "not installed",
				row.interop.running ? "CLI process running" : "CLI process idle",
				row.interop.registered ? `registered${row.interop.scope ? ` (${row.interop.scope})` : ""}` : "not registered",
				row.interop.runSupported
					? `run supported — ${row.interop.runHint ?? "yes"}`
					: `run unsupported — ${row.interop.runHint ?? "not available"}`,
			];
			pushWrapped(`Interop: ${bits.join(" · ")}`);
		} else if (row.fleetHarness) {
			const bits = [
				row.fleetHarness.installed ? `installed${row.fleetHarness.version ? ` (${row.fleetHarness.version})` : ""}` : "not installed",
				row.fleetHarness.running ? "CLI process running" : "CLI process idle",
				row.fleetHarness.registered ? `registered${row.fleetHarness.scope ? ` (${row.fleetHarness.scope})` : ""}` : "not registered",
				row.fleetHarness.runSupported
					? `run supported — ${row.fleetHarness.runHint ?? "yes"}`
					: `run unsupported — ${row.fleetHarness.runHint ?? "not available"}`,
			];
			pushWrapped(`Interop: ${bits.join(" · ")}`);
		} else {
			pushWrapped("Interop: no interop.list row for this key (ACP-only or unmanaged platform).", theme.muted);
		}
		if (row.agent) {
			const bits = [
				row.agent.found ? `found${row.agent.installedPath ? ` at ${row.agent.installedPath}` : ""}` : "not found on PATH",
				row.agent.configured ? "configured" : "not configured",
				row.agent.vendor ? `vendor ${row.agent.vendor}` : "",
				row.agent.description || "",
			].filter(Boolean);
			pushWrapped(`ACP agent ${row.acpAgentName}: ${bits.join(" · ")}`);
		} else if (row.acpSessions.length > 0) {
			pushWrapped(`ACP agent ${row.acpAgentName}: live session(s) reported (no discovery row loaded).`);
		} else if (snap.fleet) {
			pushWrapped(`ACP agent ${row.acpAgentName}: no discovery row.`, theme.muted);
		}
		if (snap.interop?.stateFile) pushWrapped(`State file: ${snap.interop.stateFile}`, theme.dim);
		if (snap.interop) {
			const detection = snap.interop.cached
				? `Detection: cached snapshot${snap.interop.checkedAt ? ` · last complete check ${snap.interop.checkedAt}` : ""}${snap.interop.refreshing ? " · live probes refreshing" : ""}`
				: `Detection: live snapshot${snap.interop.refreshing ? " · probes refreshing" : ""}`;
			pushWrapped(detection, theme.dim);
		}
		if (!row.installed) {
			pushWrapped("Not installed or not on PATH. Install the harness CLI or configure an ACP adapter, then press r to refresh.", theme.warning);
		} else if (row.acpAvailable && !row.connected) {
			pushWrapped(`Press c to connect ${row.acpAgentName} over ACP (mode ask; mutating/executing requests create durable approvals).`, theme.muted);
		}

		blank();
		pushWrapped(row.live ? "Activity · live" : "Activity", theme.dim);
		const jobLimit = 8;
		if (row.jobs.length > 0) {
			pushWrapped(row.activeJobs.length > 0 ? `Jobs · ${row.activeJobs.length} running` : "Recent jobs", theme.muted);
			for (const job of row.jobs.slice(0, jobLimit)) this.pushJob(pushWrapped, job, expanded);
			if (row.jobs.length > jobLimit) pushWrapped(`…and ${row.jobs.length - jobLimit} older job(s) not shown.`, theme.dim);
		}
		if (row.acpSessions.length > 0) {
			pushWrapped(`ACP sessions (${row.acpSessions.length})`, theme.muted);
			for (const session of row.acpSessions) this.pushAcpSession(pushWrapped, session, expanded);
		}
		if (row.jobs.length === 0 && row.acpSessions.length === 0) {
			pushWrapped("No active work.", theme.muted);
			if (row.interop && !row.registered) {
				pushWrapped(`Press g to register Machina's MCP server with ${row.label}, or n to delegate a task.`, theme.muted);
			}
		}
		return lines;
	}

	private fleetDetailLines(
		row: FleetRow,
		data: FleetOverview,
		pushWrapped: WrappedPush,
		blank: () => void,
	): void {
		pushWrapped(row.label, theme.bold);
		pushWrapped(`${row.badge ? `${row.badge} · ` : ""}${row.state}`, stateStyle(row.state));
		const hints = fleetActionHints(row, data);
		if (hints.length) {
			const pairs: string[] = [];
			for (let index = 0; index + 1 < hints.length; index += 2) pairs.push(`${hints[index]} ${hints[index + 1]}`);
			pushWrapped(`Actions: ${pairs.join("  ")}`, theme.muted);
		}
		blank();
		if (row.kind === "worktree" && row.worktree) {
			const wt = row.worktree;
			const ship = latestShipForWorktree(data, wt.id);
			pushWrapped(`Source: delegation_worktrees + live git inspection${wt.live === false ? " (not live)" : ""}`, theme.dim);
			pushWrapped(`Parent session: ${wt.parentSessionId || "—"}${wt.parentTitle ? ` · ${wt.parentTitle}` : ""} · worker ${wt.sessionId || "—"}`);
			pushWrapped(`Status: ${wt.status} · ${wt.dirty ? "dirty" : "clean"} · ahead ${wt.aheadCommits} · behind ${wt.behindCommits}${wt.unmerged ? " · UNMERGED" : ""}${wt.liveError ? ` · live error ${wt.liveError}` : ""}`, stateStyle(wt.status));
			pushWrapped(`Branch: ${wt.branch} · base ${wt.baseCommit.slice(0, 10)} · head ${wt.headCommit.slice(0, 10)} · submodules ${wt.submoduleCount}`);
			pushWrapped(`Repo: ${wt.repoRoot} · path: ${wt.path || "—"}`);
			if (wt.error) pushWrapped(`Error: ${wt.error}`, theme.error);
			pushWrapped(`Changed files (${wt.changedFiles.length}): ${wt.changedFiles.slice(0, 8).join(", ") || "none"}${wt.changedFiles.length > 8 ? " …" : ""}`);
			if (wt.diffStat) {
				pushWrapped("Diff stat:", theme.muted);
				for (const line of wt.diffStat.split(/\r?\n/).slice(0, 4)) pushWrapped(`  ${line}`, theme.dim);
			}
			if (ship) {
				blank();
				pushWrapped(`Latest ship ${ship.id.slice(0, 8)} [${ship.status}] · digest ${ship.digest.slice(0, 12)}`, stateStyle(ship.status));
				pushWrapped(`  actions commit=${Boolean(ship.plan?.actions?.commit)} push=${Boolean(ship.plan?.actions?.push)} pr=${Boolean(ship.plan?.actions?.pr)} · review ${ship.plan?.review?.total ?? 0} finding(s) · checks ${(ship.plan?.checks ?? []).map(c => c.name).join(", ") || "none"}`);
				const blockers = ship.plan?.blockers ?? [];
				if (blockers.length) pushWrapped(`  blockers: ${blockers.join("; ")}`, theme.warning);
				if (ship.result?.commit) pushWrapped(`  commit ${ship.result.commit}`);
				if (ship.result?.prUrl) pushWrapped(`  PR ${ship.result.prUrl}`, theme.success);
				if (ship.error || ship.result?.error) pushWrapped(`  error: ${ship.error || ship.result?.error}`, theme.error);
				if (ship.status === "planned") pushWrapped("  Planned: press x then y to execute (fixed git/gh argv), or b to abort.");
				else pushWrapped("  Press s/P for a new plan (review/diff/checks are read-only until confirmed).", theme.muted);
			} else {
				pushWrapped("No ship plan yet. Press s to plan a commit ship or P to plan commit+push+draft PR (read-only until confirmed).", theme.muted);
			}
			pushWrapped("Worktree isolation prevents peer workers from colliding in one checkout; it is not a filesystem sandbox.", theme.dim);
		} else if (row.kind === "ship" && row.ship) {
			const ship = row.ship;
			pushWrapped(`Source: ship_runs · digest ${ship.digest}`, theme.dim);
			pushWrapped(`Workspace: ${ship.workspaceRoot} · branch ${ship.branch} → ${ship.baseBranch || "base"} · worktree ${ship.worktreeId || "—"}`);
			pushWrapped(`Actions: commit=${Boolean(ship.plan?.actions?.commit)} push=${Boolean(ship.plan?.actions?.push)} pr=${Boolean(ship.plan?.actions?.pr)} draft=${Boolean(ship.plan?.actions?.draft)}`);
			pushWrapped(`Review: ${ship.plan?.review?.total ?? 0} finding(s) · checks: ${(ship.plan?.checks ?? []).map(c => `${c.name} ${JSON.stringify(c.argv)}`).join("; ") || "none"}`);
			const blockers = ship.plan?.blockers ?? [];
			if (blockers.length) pushWrapped(`Blockers: ${blockers.join("; ")}`, theme.warning);
			pushWrapped(`Changed files: ${(ship.plan?.changedFiles ?? []).slice(0, 10).join(", ") || "—"}${(ship.plan?.changedFiles?.length ?? 0) > 10 ? " …" : ""}`);
			if (ship.result?.commit) pushWrapped(`Commit: ${ship.result.commit}`, theme.success);
			if (ship.result?.prUrl) pushWrapped(`PR: ${ship.result.prUrl}`, theme.success);
			for (const step of ship.result?.steps ?? []) pushWrapped(`  step ${step.name}: ${step.status}${step.detail ? ` · ${step.detail}` : ""}`);
			if (ship.error || ship.result?.error) pushWrapped(`Error: ${ship.error || ship.result?.error}`, theme.error);
			if (ship.status === "planned") pushWrapped("Press x then y to execute (explicit confirmation + digest), or b to abort.", theme.muted);
		} else if (row.kind === "trigger" && row.trigger) {
			const trigger = row.trigger;
			pushWrapped(`Source: event_triggers · ${trigger.enabled ? "enabled" : "paused"}`, theme.dim);
			pushWrapped(`Kind: ${trigger.kind} · require approval: ${trigger.requireApproval ? "yes (default pause)" : "no (auto-queue)"} · session: ${trigger.sessionId || "—"}`);
			pushWrapped(`Verification secret env: ${trigger.secretEnv} (name only; value never shown or stored)`);
			pushWrapped(`Allowed events: ${trigger.allowedEvents.join(", ") || "any known event"} · rate ${trigger.rateLimitPerMinute}/min · payload ≤ ${trigger.maxPayloadBytes} bytes`);
			pushWrapped(`Pending deliveries: ${trigger.pendingDeliveries ?? 0}`);
			const last = trigger.lastDelivery;
			if (last) pushWrapped(`Last delivery: ${last.id.slice(0, 8)} [${last.status}] · ${last.eventType || "event"} · ${last.createdAt || ""}`);
			pushWrapped("Transport: signed webhook / GitHub HMAC / MCP push endpoints; secrets fail closed when missing or rotated.", theme.dim);
		} else if (row.kind === "delivery" && row.delivery) {
			const delivery = row.delivery;
			pushWrapped(`Source: trigger_deliveries · ${delivery.status}`, theme.dim);
			pushWrapped(`Trigger: ${delivery.triggerName || delivery.triggerId} · event ${delivery.eventType || "event"} · key ${delivery.deliveryKey}`);
			pushWrapped(`Body SHA-256: ${delivery.bodySha256 || "—"} · created ${delivery.createdAt || "—"}`);
			pushWrapped(`Summary: ${JSON.stringify(delivery.summary || {}).slice(0, 400)}`);
			if (delivery.turnId) pushWrapped(`Durable turn: ${delivery.turnId}`);
			if (delivery.approvedBy) pushWrapped(`Decided by: ${delivery.approvedBy} · ${delivery.decidedAt || ""}`);
			if (delivery.error) pushWrapped(`Note: ${delivery.error}`, theme.warning);
			for (const entry of (delivery.history ?? []).slice(-6)) pushWrapped(`  ${entry.status} · ${entry.detail} · ${entry.createdAt || ""}`, theme.dim);
			if (delivery.status === "pending_approval") pushWrapped("Pending approval: press a then y to approve (durable ask-capped turn) or x then y to reject.", theme.muted);
		} else if (row.kind === "team" && row.team) {
			const team = row.team;
			pushWrapped(`Source: team_members (authorized membership view)`, theme.dim);
			pushWrapped(`Team: ${team.name} · slug ${team.slug} · your role ${team.role || "member"}`);
			pushWrapped(`Mode: ${data.settings.teamMode ? "team" : "single-operator"} · principal ${data.team.principal} (${data.team.method})`);
			pushWrapped("Members:", theme.muted);
			for (const member of (team.members ?? []).slice(0, 12)) {
				pushWrapped(`  ${member.principal} · ${member.role}${member.displayName ? ` · ${member.displayName}` : ""}${member.email ? ` · ${member.email}` : ""}`);
			}
			pushWrapped("Role rules: only owners assign admin/owner; last owner cannot be removed or demoted; self role changes are refused; session ACL grants require manage access.", theme.dim);
		} else if (row.kind === "team-summary") {
			pushWrapped(`Source: team identity (${data.team.available ? "live" : "unavailable"})`, theme.dim);
			pushWrapped(`Principal: ${data.team.principal} (${data.team.method}) · mode: ${data.team.teamMode ? "team" : "single-operator"}`);
			pushWrapped(data.team.available
				? (data.team.teams.length
					? "Teams: see team rows above."
					: "No team memberships for this principal. Single-operator mode keeps historical API-key/OIDC compatibility.")
				: "Team store unavailable (database offline); single-operator API-key access is unchanged.");
			pushWrapped("Manage locally: `machina team --help` or /api/v1/teams (operator credential required).", theme.dim);
		}
	}

	private pushJob(pushWrapped: WrappedPush, job: HarnessJobView, expanded: boolean): void {
		const running = job.status === "running";
		const elapsed = running
			? formatIsoElapsed(job.started_at)
			: formatIsoElapsed(job.started_at, job.ended_at);
		const statusLabel = job.needs_input && !running ? "needs input" : job.status;
		const headingBits = [
			`Job ${job.id}`,
			statusLabel,
			...(elapsed ? [elapsed] : []),
			...(!running && job.exit_code !== null ? [`exit ${job.exit_code}`] : []),
		];
		const tone = running ? theme.success
			: job.status === "error" ? theme.error
				: statusLabel === "needs input" || job.status === "stopped" ? theme.warning
					: theme.text;
		pushWrapped(`• ${headingBits.join(" · ")}`, tone);
		pushWrapped(`  Task: ${job.task || "(no task recorded)"}`, theme.text);
		if (job.command.length > 0) pushWrapped(`  Command: ${job.command.join(" ")}`, theme.dim);
		if (job.needs_input && !running) {
			pushWrapped("  Needs direction: the harness asked a question in its output. Press o to open the conversation and reply.", theme.warning);
		}
		if (job.error) pushWrapped(`  Error: ${job.error}`, theme.error);
		const stdout = job.stdout
			? sanitizeDisplay(job.stdout).split(/\r?\n/).filter((line) => line.trim())
			: [];
		const stderr = job.stderr
			? sanitizeDisplay(job.stderr).split(/\r?\n/).filter((line) => line.trim())
			: [];
		const progress = (job.progress ?? [])
			.map((line) => sanitizeDisplay(String(line)))
			.filter((line) => line.trim());
		if (running) {
			const limit = expanded ? 24 : 5;
			const shown = progress.slice(-limit);
			if (shown.length === 0) {
				pushWrapped("  Starting… waiting for the first output line.", theme.muted);
			} else {
				pushWrapped("  Progress (live):", theme.bold);
				for (const line of shown) pushWrapped(line, theme.text, "    ");
				if (progress.length > limit) {
					pushWrapped(`  Showing last ${shown.length} of ${progress.length} line(s) · ${expanded ? "Space collapses" : "Space expands"}`, theme.dim);
				}
			}
		} else {
			const primary = stdout.length > 0 ? stdout : progress;
			const limit = expanded ? 24 : 4;
			const shown = primary.slice(-limit);
			if (primary.length > 0) {
				pushWrapped(stdout.length > 0 ? "  Output:" : "  Streamed output:", theme.bold);
				for (const line of shown) pushWrapped(line, theme.text, "    ");
				if (primary.length > limit) {
					pushWrapped(`  Showing last ${shown.length} of ${primary.length} line(s) · ${expanded ? "Space collapses" : "Space expands"}`, theme.dim);
				}
			}
			if (stderr.length > 0) {
				const errLimit = expanded ? 12 : 2;
				const errShown = stderr.slice(-errLimit);
				pushWrapped("  Stderr:", theme.bold);
				for (const line of errShown) pushWrapped(line, theme.error, "    ");
				if (stderr.length > errLimit) {
					pushWrapped(`  Showing last ${errShown.length} of ${stderr.length} line(s) · ${expanded ? "Space collapses" : "Space expands"}`, theme.dim);
				}
			}
			if (primary.length === 0 && stderr.length === 0 && !job.error) {
				pushWrapped("  No output captured.", theme.muted);
			}
		}
		blankLine(pushWrapped);
	}

	private pushAcpSession(
		pushWrapped: WrappedPush,
		session: HarnessViewRow["acpSessions"][number],
		expanded: boolean,
	): void {
		const prompt = session.promptState;
		const running = Boolean(prompt?.running);
		const elapsed = running ? formatElapsed(prompt.startedAt) : "";
		const agentName = session.agentInfo?.name || session.agent || "agent";
		const headingTone = running ? theme.warning
			: session.state === "ready" ? theme.success
				: acpSessionIssue(session) ? theme.error
					: theme.muted;
		pushWrapped(
			`• ACP ${agentName} · ${session.id.slice(0, 12)} · ${session.state}${running ? " · turn running" : ""}${elapsed ? ` · ${elapsed}` : ""}`,
			headingTone,
		);
		const meta = [
			`process ${session.processAlive ? `alive pid ${session.processId ?? "?"}` : "not running"}`,
			`permission mode ${session.permissionMode || "ask"}`,
			session.vendor ? `vendor ${session.vendor}` : "",
			session.agentInfo?.version ? `agent v${session.agentInfo.version}` : "",
			session.machinaSessionId ? `chat ${session.machinaSessionId}` : "",
		].filter(Boolean).join(" · ");
		pushWrapped(`  ${meta}`, theme.dim);
		const where = [
			session.cwd ? `cwd ${session.cwd}` : "",
			session.branch || session.worktreeBranch ? `branch ${session.branch || session.worktreeBranch}` : "",
			session.worktreeId ? `worktree ${session.worktreeId.slice(0, 8)}` : "",
			session.sessions?.length ? `ACP sessions ${session.sessions.join(", ")}` : "",
		].filter(Boolean).join(" · ");
		if (where) pushWrapped(`  ${where}`, theme.dim);
		const promptBits = [
			running ? `running${elapsed ? ` ${elapsed}` : ""}` : prompt?.stopReason ? `last ${prompt.stopReason}` : "idle",
			prompt?.timedOut ? "timed out" : "",
			prompt?.pendingSteer ? "steer queued" : "",
			prompt?.backpressureDropped ? `${prompt.backpressureDropped} update(s) dropped` : "",
			prompt?.error ? `error ${prompt.error}` : "",
		].filter(Boolean).join(" · ");
		pushWrapped(
			`  Prompt: ${promptBits}`,
			running ? theme.warning : prompt?.error ? theme.error : theme.text,
		);
		if (prompt?.text) {
			pushWrapped(`  Answer stream: ${clipTail(prompt.text, 1600)}`, theme.text);
		} else if (session.preview) {
			pushWrapped(`  Latest output: ${clipTail(session.preview, 600)}`, theme.text);
		}

		const approvals = session.pendingApprovals ?? [];
		const approvalCount = Math.max(approvals.length, session.pendingApprovalCount ?? 0);
		if (approvalCount > 0) {
			pushWrapped(`  Pending approvals: ${approvalCount}`, theme.warning);
			const limit = expanded ? 6 : 2;
			for (const approval of approvals.slice(0, limit)) {
				pushWrapped(`  Exact action: ${approvalSummary(approval)}`, theme.warning);
				const detail = [
					`Operation: ${approval.operation || "action"}`,
					`Target: ${approval.target || "—"}`,
					`CWD: ${approval.cwd || "—"}`,
					`Argv: ${JSON.stringify(approval.argv ?? [])}`,
					approval.shell ? `Shell: ${approval.shell}` : "",
					`Digest: ${approval.digest || approval.contentDigest || "—"}`,
					approval.contentPreview ? `Preview: ${approval.contentPreview}` : "",
				].filter(Boolean).join(" · ");
				pushWrapped(`    ${detail}`, theme.dim);
			}
			if (approvals.length > limit) {
				pushWrapped(`    …and ${approvals.length - limit} more pending approval(s) · Space expands`, theme.dim);
			}
			if (approvals.length > 0) {
				pushWrapped("    One-shot decision bound to the exact reviewed action; never auto-approved.", theme.dim);
			}
		}

		const history = session.historyTail ?? [];
		const historyLimit = expanded ? 40 : 6;
		const historyShown = history.slice(-historyLimit);
		if (historyShown.length > 0) {
			pushWrapped(
				`  Streamed updates (external · untrusted)${history.length > historyShown.length ? ` · showing last ${historyShown.length} of ${history.length}` : ""}:`,
				theme.bold,
			);
			for (const event of historyShown) {
				const updateTone = event.type === "error" ? theme.error
					: event.type === "done" ? theme.muted
						: event.type === "thought" ? theme.dim
							: theme.text;
				pushWrapped(clipLine(acpEventLine(event), 600), updateTone, "    ");
			}
			if (!expanded && history.length > historyShown.length) {
				pushWrapped("    Space expands the bounded history preview.", theme.dim);
			}
		} else {
			pushWrapped("  No streamed updates yet.", theme.muted);
		}
		blankLine(pushWrapped);
	}
}

function blankLine(pushWrapped: WrappedPush): void {
	pushWrapped("");
}
