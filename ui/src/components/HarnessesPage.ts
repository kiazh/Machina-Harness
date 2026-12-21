// Live Harnesses panel (embedded in Activity › Harnesses, also renderable
// standalone): one row per external harness (status + current work) with a
// selectable detail pane showing background jobs, streamed progress, live ACP
// sessions, approvals and actions. Rows refresh from the gateway snapshot;
// selection stays keyed by harness so updates never lose the cursor.

import {
	Key,
	matchesKey,
	truncateToWidth,
	visibleWidth,
	type Component,
	type TUI,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import { inspectLayout, selectionWindow } from "../design/inspect.ts";
import { sanitizeDisplay, wrapDisplay } from "../design/text.ts";
import { describeError, uiLog } from "../debug.ts";
import { acpUpdateLine, approvalSummary, formatElapsed } from "../fleet.ts";
import {
	buildHarnessRows,
	firstPendingApproval,
	firstRunningAcp,
	firstRunningJob,
	formatIsoElapsed,
	harnessActionHints,
	harnessSummaryLines,
	preferredAcpSession,
	type HarnessActionHandlers,
	type HarnessActionOutcome,
	type HarnessJobView,
	type HarnessSnapshot,
	type HarnessStateTone,
	type HarnessViewRow,
} from "../harnesses.ts";
import { selectionBar, theme } from "../theme.ts";

const log = uiLog.scope("harnesses");

interface HarnessPromptState {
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

export class HarnessesPage implements Component {
	private readonly tui: TUI;
	private readonly snapshot: () => HarnessSnapshot;
	private readonly actions: HarnessActionHandlers;
	private prompt: HarnessPromptState | undefined;
	private feedback: { text: string; tone: FeedbackTone } | undefined;
	private selectedKey: string | undefined;
	private preferredKey: string | undefined;
	private readonly expanded = new Set<string>();
	private detailScroll = 0;
	private detailMax = 0;
	private detailPage = 8;
	private viewportRows: number | undefined;
	private hitboxes: Hitbox[] = [];
	private wheelRegions: Array<{ x: number; width: number; y0: number; y1: number; kind: "list" | "detail" }> = [];

	constructor(
		tui: TUI,
		snapshot: () => HarnessSnapshot,
		actions: HarnessActionHandlers,
	) {
		this.tui = tui;
		this.snapshot = snapshot;
		this.actions = actions;
	}

	setViewportRows(rows: number): void {
		this.viewportRows = rows;
	}

	/** Preselect one harness (used by `/harnesses <key>`) once data arrives. */
	preferHarness(key: string): void {
		const normalized = key.trim().toLowerCase();
		if (!normalized) return;
		this.preferredKey = normalized;
		const snap = this.snapshot();
		this.applyPreferred(buildHarnessRows(snap), snap);
		this.tui.requestRender();
	}

	/** True while a confirm/input prompt owns the keyboard. */
	promptActive(): boolean {
		return this.prompt !== undefined;
	}

	/** Drop any open prompt when Activity switches away from Harnesses. */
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

	private applyPreferred(rows: HarnessViewRow[], snap: HarnessSnapshot): void {
		if (!this.preferredKey) return;
		const needle = this.preferredKey;
		const match = rows.find((row) =>
			row.key.toLowerCase() === needle
			|| row.acpAgentName.toLowerCase() === needle
			|| row.label.toLowerCase() === needle,
		);
		if (match) {
			if (this.selectedKey !== match.key) {
				this.selectedKey = match.key;
				this.detailScroll = 0;
			}
			this.preferredKey = undefined;
			return;
		}
		if (rows.length > 0 || snap.interop || snap.fleet) this.preferredKey = undefined;
	}

	private syncSelection(rows: HarnessViewRow[]): HarnessViewRow | undefined {
		const current = this.selectedKey ? rows.find((row) => row.key === this.selectedKey) : undefined;
		if (current) return current;
		const next = rows[0];
		if (this.selectedKey !== next?.key) {
			this.selectedKey = next?.key;
			this.detailScroll = 0;
		}
		return next;
	}

	private selectIndex(rows: HarnessViewRow[], index: number): void {
		if (!rows.length) return;
		const target = rows[Math.max(0, Math.min(rows.length - 1, index))];
		if (!target) return;
		if (target.key !== this.selectedKey) {
			this.preferredKey = undefined;
			this.selectedKey = target.key;
			this.detailScroll = 0;
			this.tui.requestRender();
		}
	}

	private moveSelection(rows: HarnessViewRow[], delta: number): void {
		if (!rows.length) return;
		const index = Math.max(0, rows.findIndex((row) => row.key === this.selectedKey));
		this.selectIndex(rows, index + delta);
	}

	handleInput(data: string): boolean {
		if (this.prompt) {
			this.handlePromptInput(data);
			return true;
		}
		const snap = this.snapshot();
		const rows = buildHarnessRows(snap);
		this.applyPreferred(rows, snap);
		const selected = this.syncSelection(rows);
		if (data === "j" || matchesKey(data, Key.down)) {
			this.moveSelection(rows, 1);
			return true;
		}
		if (data === "k" || matchesKey(data, Key.up)) {
			this.moveSelection(rows, -1);
			return true;
		}
		if (matchesKey(data, Key.home)) {
			this.selectIndex(rows, 0);
			return true;
		}
		if (matchesKey(data, Key.end)) {
			this.selectIndex(rows, rows.length - 1);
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
			this.actions.refresh();
			this.setFeedback("Refreshing harness state…", "info");
			return true;
		}
		if (!selected) return false;
		if (data === " ") {
			if (this.expanded.has(selected.key)) this.expanded.delete(selected.key);
			else this.expanded.add(selected.key);
			this.detailScroll = 0;
			this.tui.requestRender();
			return true;
		}
		switch (data) {
			case "g": this.beginRegister(selected); return true;
			case "u": this.beginUnregister(selected); return true;
			case "n": this.beginRun(selected, snap); return true;
			case "c": this.beginConnect(selected); return true;
			case "p": this.beginAcpPrompt(selected); return true;
			case "s": this.beginStopJob(selected); return true;
			case "t": this.beginCancelAcp(selected); return true;
			case "a": this.beginApproval(selected, "approved"); return true;
			case "d": this.beginApproval(selected, "denied"); return true;
			case "x": this.beginDisconnectAcp(selected); return true;
			case "o": this.beginOpenSession(selected); return true;
			default: return false;
		}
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
				const rows = buildHarnessRows(this.snapshot());
				this.moveSelection(rows, delta > 0 ? 1 : -1);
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
		const rows = buildHarnessRows(this.snapshot());
		const target = rows.find((row) => row.key === hit.key);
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

	private openPrompt(prompt: HarnessPromptState): void {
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
			() => this.actions.register(key),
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
			() => this.actions.unregister(key),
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
					submit: () => this.runAction("Run task", () => this.actions.runTask(key, promptText)),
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
			() => this.actions.connectAgent(agent),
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
			(value) => this.actions.promptAcp(session.id, value),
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
			() => this.actions.stopJob(job.owner_session_id, job.id),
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
			() => this.actions.cancelAcp(session.id),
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
			() => this.actions.resolveApproval(machinaSessionId, approval.requestId, verdict),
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
			() => this.actions.closeAcp(session.id),
		);
	}

	private beginOpenSession(row: HarnessViewRow): void {
		const target = row.openTarget;
		if (!target) {
			this.setFeedback(`No conversation to open yet for ${row.label}.`, "info");
			return;
		}
		this.setFeedback(`Opening ${target.label}…`, "info");
		void this.actions.openSession(target.sessionId).catch((error) => {
			this.setFeedback(`Could not open conversation: ${message(error)}`, "error");
		});
	}

	render(width: number): string[] {
		const rows = Math.max(1, this.viewportRows ?? this.tui.terminal.rows ?? 24);
		return this.renderRows(width, rows, false);
	}

	/** Render only the body (no page title row) for Activity's Harnesses tab. */
	renderEmbedded(width: number, rows: number): string[] {
		return this.renderRows(width, Math.max(1, rows), true);
	}

	private renderRows(width: number, rows: number, embedded: boolean): string[] {
		const columns = Math.max(1, width);
		let lines: string[];
		try {
			lines = this.build(columns, rows, embedded);
		} catch (error) {
			log.error("render.failed", { error: describeError(error) });
			lines = [
				theme.error("Harnesses are unavailable."),
				theme.dim(` ${error instanceof Error ? error.message : String(error)}`),
			];
		}
		while (lines.length < rows) lines.push(" ".repeat(columns));
		return lines.slice(0, rows).map((line) => truncateToWidth(line, columns, "", true));
	}

	private build(width: number, rows: number, embedded = false): string[] {
		const columns = Math.max(1, width);
		const snap = this.snapshot();
		const allRows = buildHarnessRows(snap);
		this.applyPreferred(allRows, snap);
		const selected = this.syncSelection(allRows);
		const anyData = Boolean(snap.interop || snap.fleet || allRows.length > 0);
		const out: string[] = [];
		const push = (line = ""): void => { out.push(line); };
		this.hitboxes = [];
		this.wheelRegions = [];

		if (!embedded) {
			const right = snap.updatedAt
				? `Updated ${lineText(snap.updatedAt)}${snap.interop?.refreshing ? " · refreshing" : ""}  `
				: snap.loading ? "Refreshing…  " : "";
			push(between(
				`  ${theme.bold(theme.text("Harnesses"))}${columns >= 52 ? theme.muted("  ·  live external agents") : ""}`,
				columns >= 52 ? theme.muted(right) : "",
				columns,
			));
		}

		const summary = harnessSummaryLines(allRows);
		if (summary.length > 0) {
			if (rows < 14) {
				const compact = summary.flatMap((line) => line.split(" · ")).join(" · ");
				push(truncateToWidth(` ${theme.accent("◆")} ${theme.text(compact)}`, columns, "…", true));
			} else {
				for (const summaryLine of summary) {
					const pieces = wrapDisplay(summaryLine, Math.max(8, columns - 3));
					const shown = pieces.length > 0 ? pieces : [summaryLine];
					for (const [index, piece] of shown.entries()) {
						push(truncateToWidth(
							index === 0
								? ` ${theme.accent("◆")} ${theme.text(piece)}`
								: `   ${theme.text(piece)}`,
							columns, "…", true,
						));
					}
				}
			}
		}

		if (snap.interop?.cached) {
			const checked = snap.interop.checkedAt ? ` Last complete check: ${lineText(snap.interop.checkedAt)}.` : "";
			push(truncateToWidth(
				`  ${theme.info(`Cached harness snapshot — live probes refreshing in background.${checked}`)}`,
				columns, "…", true,
			));
		}
		if (snap.error) {
			const label = anyData ? "stale" : "offline";
			push(truncateToWidth(
				` ${theme.warning("!")} ${theme.warning(lineText(`Harness state ${label}: ${snap.error}`))}`,
				columns, "…", true,
			));
		} else if (snap.stale && anyData) {
			push(truncateToWidth(`  ${theme.muted("Showing the last harness snapshot (stale).")}`, columns, "…", true));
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
				? "Harnesses are offline; check the gateway connection and press r to retry."
				: snap.loading
					? "Loading live harness state…"
					: anyData
						? "No external harnesses detected. Press r to refresh or install a harness CLI."
						: "No harness state yet. Press r to refresh.";
			push(truncateToWidth(`  ${theme.text(emptyLine)}`, columns, "…", true));
			while (out.length < bottom) push("");
			push(truncateToWidth(`  ${theme.muted("r Refresh  Esc Chat  ? Keys")}`, columns, "…", true));
			return out;
		}

		const layout = inspectLayout(columns, height);
		const selectedIndex = Math.max(0, allRows.findIndex((row) => row.key === selected.key));
		const start = selectionWindow(selectedIndex, layout.listRows, allRows.length);
		const list = allRows.slice(start, start + layout.listRows);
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
			const row = list[offset];
			if (!row) return "";
			this.hitboxes.push({ x: layout.inset, width: layout.listWidth, y, key: row.key });
			const current = row.key === selected.key;
			const tone = toneForState(row.stateTone);
			const label = between(
				`${current ? "❯" : " "} ${lineText(row.label)}`,
				current ? row.stateLine : tone(row.stateLine),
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
			const detailRows = detail.length;
			for (let index = 0; index < detailRows; index++) {
				if (out.length >= bottom) break;
				push(layout.combine("", detailRow(index)));
			}
		}
		while (out.length < bottom) push("");
		const expanded = this.expanded.has(selected.key);
		const footer = `↑↓ Select  Space ${expanded ? "Less" : "More"}  r Refresh  Esc Chat  ? Keys`;
		push(truncateToWidth(`  ${theme.muted(footer)}`, columns, "…", true));
		return out;
	}

	private detailLines(row: HarnessViewRow, snap: HarnessSnapshot, width: number): string[] {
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
		const expanded = this.expanded.has(row.key);

		if (this.prompt) {
			pushWrapped(this.prompt.title, theme.warning);
			pushWrapped(this.prompt.detail, theme.text);
			if (this.prompt.kind === "input") {
				pushWrapped(`Prompt: ${sanitizeDisplay(this.prompt.value ?? "") || "…"}`, theme.text);
			}
			blank();
		}

		pushWrapped(lineText(row.label), theme.bold);
		pushWrapped(`${row.stateLine} · Harnesses · live state`, toneForState(row.stateTone));
		const hints = harnessActionHints(row);
		if (hints.length) {
			const pairs: string[] = [];
			for (let index = 0; index + 1 < hints.length; index += 2) pairs.push(`${hints[index]} ${hints[index + 1]}`);
			pushWrapped(`Actions: ${pairs.join("  ")}`, theme.accent);
		} else {
			pushWrapped("Actions: none available for this harness yet.", theme.muted);
		}

		blank();
		pushWrapped("Status", theme.bold);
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
		pushWrapped(`Live activity${row.live ? " · updating" : ""}`, theme.bold);
		const jobLimit = 8;
		if (row.jobs.length > 0) {
			pushWrapped(row.activeJobs.length > 0 ? `Background jobs (${row.activeJobs.length} running)` : "Recent background jobs", theme.bold);
			for (const job of row.jobs.slice(0, jobLimit)) this.pushJob(pushWrapped, job, expanded);
			if (row.jobs.length > jobLimit) pushWrapped(`…and ${row.jobs.length - jobLimit} older job(s) not shown.`, theme.dim);
		}
		if (row.acpSessions.length > 0) {
			pushWrapped(`ACP sessions (${row.acpSessions.length})`, theme.bold);
			for (const session of row.acpSessions) this.pushAcpSession(pushWrapped, session, expanded);
		}
		if (row.jobs.length === 0 && row.acpSessions.length === 0) {
			pushWrapped("Idle — no background jobs or live ACP sessions for this harness.", theme.muted);
			if (row.interop && !row.registered) {
				pushWrapped(`Press g to register Machina's MCP server with ${row.label}, or n to delegate a task.`, theme.muted);
			}
		}
		return lines;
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
				pushWrapped(clipLine(acpUpdateLine(event), 600), updateTone, "    ");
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
