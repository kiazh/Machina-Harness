// Transcript and chrome widgets built from pi-tui primitives.

import { basename } from "node:path";
import {
	Box,
	type Component,
	CURSOR_MARKER,
	Editor,
    Key,
    matchesKey,
	type EditorOptions,
	type EditorTheme,
	type SelectItem,
	stripTerminalSequences,
	truncateToWidth,
	type TuiMouseEvent,
	visibleWidth,
	type TUI,
} from "@earendil-works/pi-tui";
import { ACTIVITY_INTERVAL_MS, type AnimationCoordinator, type AnimationSubscription } from "./design/motion.ts";
import { ICONS } from "./design/icons.ts";
import { hasTerminalPasteResidue, sanitizeDisplay, sanitizePastedText } from "./design/text.ts";
import { LIMITS } from "./design/tokens.ts";
import { transcriptInset } from "./design/spacing.ts";
import { Menu } from "./components/Menu.ts";
import { isOpaqueBackground, styleComposerText, styleSelectionColumns, surfaceLine, theme } from "./theme.ts";

export { Footer } from "./components/Footer.ts";

/**
 * Coordinator-driven thinking indicator: fixed-width dot frames plus an
 * elapsed counter derived from timestamps at render. No private ticker;
 * the shared coordinator owns the single render timer. Implements the same
 * start/stop/setMessage shape the transcript expects from a spinner.
 */
export class ThinkingIndicator implements Component {
	private sub: AnimationSubscription | undefined;
	private startedAt = 0;
	private baseMessage = "Thinking…";
	private readonly activity: AnimationCoordinator;

	constructor(activity: AnimationCoordinator) {
		this.activity = activity;
	}

	start(): void {
		if (this.sub) return;
		this.startedAt = Date.now();
		this.sub = this.activity.subscribe("thinking", ACTIVITY_INTERVAL_MS);
	}

	stop(): void {
		this.sub?.stop();
		this.sub = undefined;
	}

	setMessage(message: string): void {
		if (message) this.baseMessage = message.replace(/\s+\d+s$/, "");
	}

	render(width: number): string[] {
		if (!this.sub) return [];
		const dot = theme.accent(this.activity.frame(ICONS.workingFrames, ACTIVITY_INTERVAL_MS, this.startedAt));
		const secs = Math.floor((Date.now() - this.startedAt) / 1000);
		const base = this.baseMessage.replace(/[.\s]+$/, "");
		const msg = secs > 0 ? `${base} (${secs}s)` : base;
		const gutter = " ".repeat(transcriptInset(width));
		return [truncateToWidth(`${gutter}${dot} ${theme.muted(msg)}`, width)];
	}

	invalidate(): void {}
}

// Compact transcript widgets live in components/*. New code imports them
// directly; this facade keeps the shared transcript surface.
export { AssistantTurn } from "./components/AssistantTurn.ts";
export { ApprovalCard } from "./components/ApprovalCard.ts";
export type { ApprovalDecision, ApprovalDetails } from "./components/ApprovalCard.ts";
export { DiffBlock, styleDiffLine } from "./components/DiffBlock.ts";
export { Notice } from "./components/Notice.ts";
export { OutputStore, OutputViewer } from "./components/OutputViewer.ts";
export type { OutputRecord, OutputViewerOptions } from "./components/OutputViewer.ts";
export { formatToolArgs, ToolTurn } from "./components/ToolTurn.ts";
export type { ToolOutcome, ToolResultView } from "./components/ToolTurn.ts";
export { TurnSummary } from "./components/TurnSummary.ts";
export type { TurnSummaryInfo } from "./components/TurnSummary.ts";
export { UserTurn } from "./components/UserTurn.ts";


/** Actual session metadata supplied by the gateway. */
export interface SessionHeaderInfo {
	model: string;
	provider: string;
	cwd: string;
	branch: string;
	title?: string;
}

/** Basename of a cwd for the header's right-side workspace label. */
function workspaceName(cwd: string): string {
	return basename(cwd) || cwd;
}

/** One quiet context row: brand, session title, and workspace. */
export function header(_version: string, info?: SessionHeaderInfo): Component {
	return {
		render(width: number): string[] {
			const brand = isOpaqueBackground()
				? theme.accentBg(theme.onAccent(" MACHINA "))
				: theme.accentBold("MACHINA");
			const title = info?.title ? theme.muted(sanitizeDisplay(info.title)) : "";
			const where = info?.cwd ? theme.dim(sanitizeDisplay(workspaceName(info.cwd))) : "";
			const left = title ? `${brand}  ${title}` : brand;
			const room = Math.max(0, width - visibleWidth(where) - 1);
			const first = truncateToWidth(left, room, "…", true);
			const gap = Math.max(0, width - visibleWidth(first) - visibleWidth(where));
			return [truncateToWidth(`${first}${" ".repeat(gap)}${where}`, width)];
		},
		invalidate(): void {},
	};
}

/** Private Editor layout fields the popup flip needs (read-only use). */
interface EditorPopupLayout {
	renderedAutocompleteHeight: number;
}

/** A bounded view of the editor's rendered rows plus its row mapping. */
export interface ComposerWindow {
	/** Rendered rows, popup first when present; marker rows included. */
	rows: string[];
	/** Native body rows before windowing (excludes the popup). */
	bodyRows: number;
	/** First native body row index included in the window. */
	start: number;
	/** Visible native body rows (excludes marker rows). */
	contentRows: number;
	/** 1 when the window opens with an `↑ N more` marker row. */
	markerAbove: 0 | 1;
}

/** Window start that keeps the cursor row in view with trailing preference. */
function windowStart(bodyRows: number, contentRows: number, at: number): number {
	return Math.max(0, Math.min(bodyRows - contentRows, at - contentRows + 1));
}

/**
 * Bound the editor rows around the real cursor instead of clipping the tail:
 * the cursor row stays visible with preference for trailing context, while
 * hidden draft rows are disclosed with the same `↑ N more` / `↓ N more`
 * markers the editor's own borders use (review round 4, R4-094). Autocomplete
 * popup rows (already moved above the input) are preserved. The returned
 * mapping lets the mouse handler translate screen rows back to editor-native
 * rows across the window start and marker rows.
 */
export function composerWindow(rows: string[], budget: number, popupHeight = 0): ComposerWindow {
	const popup = popupHeight > 0 ? rows.slice(0, popupHeight) : [];
	const body = popupHeight > 0 ? rows.slice(popupHeight) : rows;
	if (body.length <= budget) {
		return { rows: [...popup, ...body], bodyRows: body.length, start: 0, contentRows: body.length, markerAbove: 0 };
	}
	const cap = Math.max(1, budget);
	const cursor = body.findIndex((line) => line.includes(CURSOR_MARKER) || line.includes("\x1b[7m"));
	const at = cursor < 0 ? body.length - 1 : cursor;
	if (cap <= 2) {
		// No room for a marker next to the cursor row: keep the cursor row.
		const start = windowStart(body.length, cap, at);
		return { rows: [...popup, ...body.slice(start, start + cap)], bodyRows: body.length, start, contentRows: cap, markerAbove: 0 };
	}
	// One probing window first: blank border rows never justify a marker, so
	// reclaim their budget for draft rows when nothing textual is hidden.
	const probe = windowStart(body.length, cap, at);
	const probeAbove = body.slice(0, probe).some((line) => line !== "");
	const probeBelow = body.slice(probe + cap).some((line) => line !== "");
	const markerCount = (probeAbove ? 1 : 0) + (probeBelow ? 1 : 0);
	if (markerCount === 0) {
		return { rows: [...popup, ...body.slice(probe, probe + cap)], bodyRows: body.length, start: probe, contentRows: cap, markerAbove: 0 };
	}
	const content = cap - markerCount;
	const start = windowStart(body.length, content, at);
	const end = start + content;
	const hiddenAbove = body.slice(0, start).filter((line) => line !== "").length;
	const hiddenBelow = body.slice(end).filter((line) => line !== "").length;
	const out: string[] = [];
	const markerAbove = hiddenAbove > 0 ? 1 : 0;
	if (markerAbove) out.push(theme.muted(`↑ ${hiddenAbove} more`));
	out.push(...body.slice(start, end));
	if (hiddenBelow > 0) out.push(theme.muted(`↓ ${hiddenBelow} more`));
	return { rows: [...popup, ...out], bodyRows: body.length, start, contentRows: content, markerAbove };
}

/**
 * Move trailing popup lines above the input block, Codex style. The Editor
 * renders `[top, text, bottom, ...popup]`; the composer shows
 * `[...popup, top, text, bottom]` so the `/` menu opens upward into the
 * transcript area instead of pushing past the footer.
 */
export function popAbove(lines: string[], popupHeight: number): string[] {
	if (!(popupHeight > 0) || popupHeight >= lines.length) return lines;
	return [...lines.slice(lines.length - popupHeight), ...lines.slice(0, lines.length - popupHeight)];
}

/**
 * pi-tui's Editor paints its fake caret by wrapping the grapheme under the
 * cursor in reverse video (`\x1b[7m<g>\x1b[0m`). When the app's blink phase is
 * off we unwrap it so the character shows through unchanged. This is the only
 * `\x1b[7m` the Editor emits, so the match is unambiguous.
 */
// eslint-disable-next-line no-control-regex -- matching the Editor's reverse-video caret is the point.
const COMPOSER_CARET_RE = /\x1b\[7m([\s\S]*?)\x1b\[0m/;
function stripFakeComposerCursor(line: string): string {
	return line.replace(COMPOSER_CARET_RE, "$1");
}

/**
 * Codex-style composer input: the pi-tui Editor with its rules replaced by
 * filled rows, so the input reads as one solid block instead of ruled lines.
 * Scroll position survives via a muted `↑ N more` marker.
 */
interface EditorVisualLine {
	logicalLine: number;
	startCol: number;
	length: number;
}

/** Runtime-private pi-tui Editor members ComposerInput reuses for selection. */
interface EditorInternals {
	state: { lines: string[]; cursorLine: number; cursorCol: number };
	scrollOffset: number;
	renderedVisibleLineCount: number;
	lastWidth: number;
	preferredVisualCol: number | null;
	snappedFromCursorCol: number | null;
	moveCursor(deltaLine: number, deltaCol: number): void;
	moveWordBackwards(): void;
	moveWordForwards(): void;
	moveToLineStart(): void;
	moveToLineEnd(): void;
	setCursorCol(col: number): void;
	pushUndoSnapshot(): void;
	cancelAutocomplete(): void;
	exitHistoryBrowsing(): void;
	buildVisualLineMap(width: number): EditorVisualLine[];
	segment(text: string, mode: "grapheme" | "word"): Iterable<{ segment: string; index: number }>;
}

export class ComposerInput extends Editor {
	onPaste?: (text: string) => boolean;
	onSubmitBlocked?: () => boolean;
	/** Copy a selected draft span through the host clipboard path. */
	onCopySelection?: (text: string) => void;
	/** ComposerBox's editable-row budget for the draft window (setMaxRows). */
	windowRows: number = LIMITS.composerMaxRows;
	/**
	 * App-owned caret blink phase. When false the fake caret cell renders as
	 * plain text (the character under it shows through); the zero-width IME
	 * marker from the base Editor is untouched. Defaults to always visible so
	 * the composer stays usable without a host.
	 */
	cursorBlockVisible: () => boolean = () => true;
	private attachmentPaste: string | undefined;
	private selectionAnchorOffset: number | undefined;
	private dragSelecting = false;

	private internals(): EditorInternals {
		return this as unknown as EditorInternals;
	}

	private lineStartOffset(lineIndex: number, lines = this.getLines()): number {
		let offset = 0;
		for (let i = 0; i < lineIndex; i++) offset += (lines[i]?.length ?? 0) + 1;
		return offset;
	}

	private cursorOffset(): number {
		const cursor = this.getCursor();
		return this.lineStartOffset(cursor.line) + cursor.col;
	}

	private offsetPoint(offset: number, text = this.getText()): { line: number; col: number } {
		const clamped = Math.max(0, Math.min(text.length, offset));
		const before = text.slice(0, clamped);
		const newline = before.lastIndexOf("\n");
		let line = 0;
		for (let i = 0; i < before.length; i++) if (before.charCodeAt(i) === 10) line += 1;
		return { line, col: clamped - (newline + 1) };
	}

	private setCursorOffset(offset: number): void {
		const text = this.getText();
		const clamped = Math.max(0, Math.min(text.length, offset));
		const point = this.offsetPoint(clamped, text);
		const internals = this.internals();
		internals.state.cursorLine = point.line;
		internals.state.cursorCol = point.col;
		internals.setCursorCol(point.col);
	}

	/** Current non-empty draft selection range, if any. */
	selectionRange(): { start: number; end: number } | undefined {
		if (this.selectionAnchorOffset === undefined) return undefined;
		const focus = this.cursorOffset();
		if (focus === this.selectionAnchorOffset) return undefined;
		return focus < this.selectionAnchorOffset
			? { start: focus, end: this.selectionAnchorOffset }
			: { start: this.selectionAnchorOffset, end: focus };
	}

	hasSelection(): boolean {
		return this.selectionRange() !== undefined;
	}

	selectedText(): string {
		const range = this.selectionRange();
		return range ? this.getText().slice(range.start, range.end) : "";
	}

	clearSelection(): void {
		this.selectionAnchorOffset = undefined;
		this.dragSelecting = false;
	}

	/** Select the whole draft (Ctrl+A in a text field). */
	selectAllDraft(): void {
		const length = this.getText().length;
		if (length === 0) {
			this.clearSelection();
			return;
		}
		this.selectionAnchorOffset = 0;
		this.setCursorOffset(length);
		this.tui.requestRender();
	}

	private copySelection(): boolean {
		const text = this.selectedText();
		if (!text) return false;
		this.onCopySelection?.(text);
		return true;
	}

	private deleteSelectionOnly(notify = true): boolean {
		const range = this.selectionRange();
		if (!range) {
			this.selectionAnchorOffset = undefined;
			return false;
		}
		const text = this.getText();
		const next = text.slice(0, range.start) + text.slice(range.end);
		const internals = this.internals();
		internals.pushUndoSnapshot();
		internals.cancelAutocomplete();
		internals.exitHistoryBrowsing();
		internals.state.lines = next.split("\n");
		const point = this.offsetPoint(range.start, next);
		internals.state.cursorLine = point.line;
		internals.state.cursorCol = point.col;
		internals.setCursorCol(point.col);
		this.clearSelection();
		if (notify) this.onChange?.(this.getText());
		return true;
	}

	private extendSelectionKey(data: string): boolean {
		const left = matchesKey(data, Key.shift("left"));
		const right = matchesKey(data, Key.shift("right"));
		const up = matchesKey(data, Key.shift("up"));
		const down = matchesKey(data, Key.shift("down"));
		const home = matchesKey(data, Key.shift("home"));
		const end = matchesKey(data, Key.shift("end"));
		const wordLeft = matchesKey(data, Key.ctrlShift("left")) || matchesKey(data, Key.shiftAlt("left"));
		const wordRight = matchesKey(data, Key.ctrlShift("right")) || matchesKey(data, Key.shiftAlt("right"));
		if (!(left || right || up || down || home || end || wordLeft || wordRight)) return false;
		if (this.selectionAnchorOffset === undefined) this.selectionAnchorOffset = this.cursorOffset();
		const internals = this.internals();
		if (wordLeft) internals.moveWordBackwards();
		else if (wordRight) internals.moveWordForwards();
		else if (left) internals.moveCursor(0, -1);
		else if (right) internals.moveCursor(0, 1);
		else if (up) internals.moveCursor(-1, 0);
		else if (down) internals.moveCursor(1, 0);
		else if (home) internals.moveToLineStart();
		else if (end) internals.moveToLineEnd();
		this.tui.requestRender();
		return true;
	}

	override setText(text: string): void {
		this.clearSelection();
		super.setText(text);
	}

	override insertTextAtCursor(text: string): void {
		this.clearSelection();
		super.insertTextAtCursor(text);
	}

	override handleInput(data: string): void {
		// A terminal with mouse reporting can deliver a raw SGR mouse report if
		// the host did not decode it. Never let that leak into the draft.
		// eslint-disable-next-line no-control-regex -- raw mouse reports intentionally match ESC
		if (/\x1b\[<\d+(?:;\d+)*[Mm]/.test(data)) return;
		if (this.extendSelectionKey(data)) return;
		const selected = this.selectionRange();
		if (selected) {
			if (matchesKey(data, Key.ctrl("c"))) {
				this.copySelection();
				return;
			}
			if (matchesKey(data, Key.backspace) || matchesKey(data, Key.delete)
				|| matchesKey(data, Key.shift("backspace")) || matchesKey(data, Key.shift("delete"))) {
				this.deleteSelectionOnly();
				this.tui.requestRender();
				return;
			}
			if (matchesKey(data, Key.left) || matchesKey(data, Key.up)
				|| matchesKey(data, Key.home) || matchesKey(data, Key.ctrl("home"))) {
				this.setCursorOffset(selected.start);
				this.clearSelection();
				this.tui.requestRender();
				return;
			}
			if (matchesKey(data, Key.right) || matchesKey(data, Key.down)
				|| matchesKey(data, Key.end) || matchesKey(data, Key.ctrl("end"))) {
				this.setCursorOffset(selected.end);
				this.clearSelection();
				this.tui.requestRender();
				return;
			}
			if (matchesKey(data, Key.enter) || matchesKey(data, Key.escape) || matchesKey(data, Key.tab)) {
				this.clearSelection();
			} else if (data.includes("\x1b[200~") || hasTerminalPasteResidue(data)
				|| (data.length > 0 && data.charCodeAt(0) >= 32 && !data.startsWith("\x1b"))) {
				this.deleteSelectionOnly();
			} else {
				this.clearSelection();
			}
		}
		if (matchesKey(data, Key.ctrl("a"))) {
			this.selectAllDraft();
			return;
		}
		if (matchesKey(data, Key.enter) && this.onSubmitBlocked?.()) return;
		if (this.attachmentPaste !== undefined || data.includes("\x1b[200~")) {
			if (this.attachmentPaste === undefined) {
				const start = data.indexOf("\x1b[200~");
				if (start > 0) super.handleInput(data.slice(0, start));
				this.attachmentPaste = "";
				data = data.slice(start + 6);
			}
			this.attachmentPaste += data;
			const end = this.attachmentPaste.indexOf("\x1b[201~");
			if (end < 0) return;
			const text = sanitizePastedText(this.attachmentPaste.slice(0, end));
			const remaining = this.attachmentPaste.slice(end + 6);
			this.attachmentPaste = undefined;
			if (!this.onPaste?.(text)) super.handleInput(`\x1b[200~${text}\x1b[201~`);
			if (remaining) this.handleInput(remaining);
			return;
		}
		if (hasTerminalPasteResidue(data)) {
			// Non-bracketed paste (notably right-click paste on Windows) reaches
			// this branch as one text chunk. Keep its controls out of the draft.
			const clean = sanitizePastedText(data);
			if (clean) this.insertTextAtCursor(clean);
			return;
		}
		if (!this.onPaste?.(data)) super.handleInput(data);
	}

	override renderTopBorder(_width: number, hiddenLineCount: number): string {
		if (hiddenLineCount > 0) return theme.muted(`↑ ${hiddenLineCount} more`);
		return "";
	}

	override renderBottomBorder(_width: number, hiddenLineCount: number): string {
		if (hiddenLineCount > 0) return theme.muted(`↓ ${hiddenLineCount} more`);
		return "";
	}

	private highlightRenderedBody(body: string[], width: number): string[] {
		const range = this.selectionRange();
		if (!range) return body;
		const internals = this.internals();
		const visible = internals.buildVisualLineMap(internals.lastWidth).slice(
			internals.scrollOffset,
			internals.scrollOffset + internals.renderedVisibleLineCount,
		);
		const lines = this.getLines();
		const starts: number[] = [];
		let offset = 0;
		for (const line of lines) {
			starts.push(offset);
			offset += line.length + 1;
		}
		const contentStart = internals.scrollOffset > 0 ? 1 : 0;
		const paddingX = Math.min(this.getPaddingX(), Math.max(0, Math.floor((width - 1) / 2)));
		const out = [...body];
		for (let row = 0; row < visible.length && contentStart + row < out.length; row++) {
			const visual = visible[row]!;
			const logical = lines[visual.logicalLine] ?? "";
			const lineStart = starts[visual.logicalLine] ?? 0;
			const chunkStart = lineStart + visual.startCol;
			const chunkEnd = chunkStart + Math.min(visual.length, Math.max(0, logical.length - visual.startCol));
			const from = Math.max(range.start, chunkStart);
			const to = Math.min(range.end, chunkEnd);
			if (to <= from) continue;
			const localFrom = Math.max(0, from - lineStart);
			const localTo = Math.max(0, to - lineStart);
			const colStart = paddingX + visibleWidth(logical.slice(visual.startCol, localFrom));
			const colEnd = colStart + visibleWidth(logical.slice(localFrom, localTo));
			out[contentStart + row] = styleSelectionColumns(out[contentStart + row]!, colStart, colEnd);
		}
		return out;
	}

	override render(width: number): string[] {
		const lines = super.render(width);
		const { renderedAutocompleteHeight: popupHeight } = this as unknown as EditorPopupLayout;
		// The base Editor always emits a top and a bottom border row. The
		// composer paints its own full-width rules, so drop those empty rows:
		// otherwise the prompt marker lands on the blank border and the draft
		// appears one row below it, indented. Non-empty scroll markers
		// (`↑/↓ N more`) are real information and stay.
		const popup = popupHeight > 0 ? lines.slice(lines.length - popupHeight) : [];
		const body = popupHeight > 0 ? lines.slice(0, lines.length - popupHeight) : lines.slice();
		const top = body.shift();
		const bottom = body.pop();
		if (top !== undefined && visibleWidth(top) > 0) body.unshift(top);
		if (bottom !== undefined && visibleWidth(bottom) > 0) body.push(bottom);
		const blockVisible = this.cursorBlockVisible();
		const styled = body.map((line) => {
			const colored = styleComposerText(line);
			return blockVisible ? colored : stripFakeComposerCursor(colored);
		});
		return [...popup, ...this.highlightRenderedBody(styled, width)];
	}

	private mapMouseEvent(event: TuiMouseEvent): { y: number; inPopup: boolean } | undefined {
		const { renderedAutocompleteHeight: popupHeight } = this as unknown as EditorPopupLayout;
		const window = composerWindow(this.render(event.width), this.windowRows, popupHeight);
		const clipped = window.start > 0 || window.contentRows !== window.bodyRows;
		if (!(popupHeight > 0) && !clipped) {
			// The composer drops the editor's empty top border row; the
			// editor's own hit-testing still counts that row.
			return { y: event.y + 1, inPopup: false };
		}
		if (event.y < popupHeight) return { y: window.bodyRows + 2 + event.y, inPopup: true };
		const contentIndex = event.y - popupHeight - window.markerAbove;
		if (contentIndex < 0 || contentIndex >= window.contentRows) return undefined; // `↑/↓ more` marker row
		return { y: 1 + window.start + contentIndex, inPopup: false };
	}

	private offsetAtMouse(event: TuiMouseEvent, nativeY: number): number {
		const internals = this.internals();
		const visualLines = internals.buildVisualLineMap(internals.lastWidth);
		const lines = this.getLines();
		const row = nativeY - 1;
		const scrollOffset = internals.scrollOffset;
		const visibleCount = Math.max(1, internals.renderedVisibleLineCount);
		if (row < 0) {
			const first = visualLines[scrollOffset] ?? visualLines[0];
			return first ? this.lineStartOffset(first.logicalLine, lines) + first.startCol : 0;
		}
		if (row >= visibleCount) {
			const last = visualLines[Math.min(visualLines.length - 1, scrollOffset + visibleCount - 1)];
			if (!last) return this.getText().length;
			const logical = lines[last.logicalLine] ?? "";
			return this.lineStartOffset(last.logicalLine, lines) + Math.min(logical.length, last.startCol + last.length);
		}
		const visualLine = visualLines[scrollOffset + row];
		if (!visualLine) return this.getText().length;
		const logicalLine = lines[visualLine.logicalLine] ?? "";
		const chunk = logicalLine.slice(visualLine.startCol, visualLine.startCol + visualLine.length);
		const paddingX = Math.min(this.getPaddingX(), Math.max(0, Math.floor((event.width - 1) / 2)));
		const targetColumn = Math.max(0, event.x - paddingX);
		let visibleColumn = 0;
		let targetIndex = chunk.length;
		let lastGraphemeIndex = 0;
		for (const grapheme of [...internals.segment(chunk, "grapheme")]) {
			const nextColumn = visibleColumn + visibleWidth(grapheme.segment);
			lastGraphemeIndex = grapheme.index;
			if (targetColumn < nextColumn) {
				targetIndex = grapheme.index;
				break;
			}
			visibleColumn = nextColumn;
		}
		const visualIndex = scrollOffset + row;
		const isLastSegment = visualIndex === visualLines.length - 1
			|| visualLines[visualIndex + 1]?.logicalLine !== visualLine.logicalLine;
		if (!isLastSegment && targetIndex === chunk.length && chunk.length > 0) targetIndex = lastGraphemeIndex;
		return this.lineStartOffset(visualLine.logicalLine, lines) + visualLine.startCol + targetIndex;
	}

	override handleMouse(event: TuiMouseEvent): ReturnType<Editor["handleMouse"]> {
		const mapped = this.mapMouseEvent(event);
		if (!mapped) return undefined;
		if (!mapped.inPopup && event.button === "left") {
			if (event.type === "press") {
				const offset = this.offsetAtMouse(event, mapped.y);
				this.selectionAnchorOffset = offset;
				this.dragSelecting = true;
				this.setCursorOffset(offset);
				this.tui.requestRender();
				return { handled: true, focus: true, capture: true, render: true };
			}
			if (event.type === "drag" && this.dragSelecting) {
				this.setCursorOffset(this.offsetAtMouse(event, mapped.y));
				this.tui.requestRender();
				return { handled: true, focus: true, capture: true, render: true };
			}
			if (event.type === "release" && this.dragSelecting) {
				this.setCursorOffset(this.offsetAtMouse(event, mapped.y));
				this.dragSelecting = false;
				if (this.selectionRange()) this.copySelection();
				else this.selectionAnchorOffset = undefined;
				this.tui.requestRender();
				return { handled: true, focus: true, capture: true, render: true };
			}
			if (event.type === "click") this.clearSelection();
		}
		const result = super.handleMouse({ ...event, y: mapped.y });
		// Picker-first actions open as soon as the command is selected.
		const { renderedAutocompleteHeight: popupHeight } = this as unknown as EditorPopupLayout;
		const popupCommand = mapped.inPopup && event.y < popupHeight && /^\/[\w-]*$/.test(this.getText().trim());
		if (popupCommand && !this.isShowingAutocomplete() && ["/delegate", "/delete"].includes(this.getText().trim())) {
			this.onSubmit?.(this.getText());
		}
		return result;
	}
}

/** Muted composer placeholder (the Editor cannot render its own). */
export const COMPOSER_PLACEHOLDER = "Ask anything, or type / for commands.";
const QUEUE_PLACEHOLDER = "Queue a message · after the current step";

/**
 * Docked input on a raised surface. Rendering and hit-testing share the
 * same editor width so wrapping and cursor placement agree at the edge.
 */
export class ComposerBox extends Box {
	readonly editor: ComposerInput;
	queueing = false;
	private readonly tui: TUI;
	private degradedMode = false;
	/** Last measured chrome height, keyed by the inputs that can change it. */
	private measuredRows: { width: number; framed: boolean; text: string; windowRows: number; degraded: boolean; popupHeight: number; rows: number } | undefined;

	constructor(tui: TUI, editorTheme: EditorTheme, options?: EditorOptions) {
		super(0, 0, theme.userBg);
		this.tui = tui;
		// The composer owns the left gutter (`❯ ` / two spaces); the inner
		// Editor must not add a second one or the draft starts one cell too
		// far right.
		this.editor = new ComposerInput(tui, editorTheme, { ...options, paddingX: 0 });
		this.addChild(this.editor);
	}

	/** Viewport-derived editable-row budget (shell density, rules included). */
	setMaxRows(rows: number): void {
		const chrome = (this.tui.terminal.rows ?? 24) >= 12 ? 2 : 0;
		this.editor.windowRows = Math.max(1, rows - chrome);
	}

	/** Safe degraded mode: draft preserved, editing deferred until resize. */
	setDegradedMode(degraded: boolean): void {
		this.degradedMode = degraded;
	}

	/** Chrome height without a second full render when nothing changed. */
	measureRows(width: number): number {
		const text = this.editor.getText();
		const popupHeight = (this.editor as unknown as EditorPopupLayout).renderedAutocompleteHeight ?? 0;
		const cached = this.measuredRows;
		if (
			cached &&
			cached.width === width &&
			cached.framed === this.geometry(width).framed &&
			cached.text === text &&
			cached.windowRows === this.editor.windowRows &&
			cached.degraded === this.degradedMode &&
			cached.popupHeight === popupHeight
		) {
			return cached.rows;
		}
		return this.render(width).length;
	}

	override render(width: number): string[] {
		const prefix = (index: number): string => index === 0 ? theme.accent("❯ ") : "  ";
		const total = Math.max(0, width);
		const { framed, inset, outer, editorWidth: inner } = this.geometry(total);
		const margin = " ".repeat(inset);
		const transparent = !isOpaqueBackground();
		const paint = (line: string) => `${margin}${surfaceLine(truncateToWidth(line, outer, "…", true), outer, true)}`;
		// Transparent canvas: a real box (corners, side rules) so the input is
		// an object on the terminal instead of floating text.
		const boxInner = Math.max(0, outer - 2);
		const paintBox = (line: string): string => {
			const clipped = truncateToWidth(line, boxInner, "…");
			const padded = `${clipped}${" ".repeat(Math.max(0, boxInner - visibleWidth(clipped)))}`;
			return `${margin}${theme.border("│")}${padded}${theme.border("│")}`;
		};
		const boxTop = (): string => `${margin}${theme.border(`╭${"─".repeat(Math.max(0, outer - 2))}╮`)}`;
		const boxBottom = (): string => `${margin}${theme.border(`╰${"─".repeat(Math.max(0, outer - 2))}╯`)}`;
		const withDock = (rows: string[]): string[] =>
			framed
				? [
					transparent ? boxTop() : paint(""),
					...rows.map(line => {
						const innerLine = `  ${truncateToWidth(line, outer - 4, "…")}`;
						return transparent ? paintBox(innerLine) : paint(innerLine);
					}),
					transparent ? boxBottom() : paint(""),
				]
				: rows;
		if (this.degradedMode) {
			const rows = withDock([truncateToWidth(
				`${theme.accent("❯ ")}${theme.muted(truncateToWidth("Too small - resize to continue (draft kept)", inner))}`,
				total,
			)]);
			this.rememberMeasurement(width, framed, rows.length);
			return rows;
		}
		let body: string[];
		let inputStart = 0;
		if (this.editor.getText() === "") {
			const placeholder = this.queueing
				? (inner >= visibleWidth(QUEUE_PLACEHOLDER) ? QUEUE_PLACEHOLDER : "Queue a message")
				: COMPOSER_PLACEHOLDER;
			body = [theme.muted(truncateToWidth(placeholder, inner))];
		} else {
			const rendered = this.editor.render(inner);
			const { renderedAutocompleteHeight: popupHeight } = this.editor as unknown as EditorPopupLayout;
			const window = composerWindow(rendered, this.editor.windowRows, popupHeight);
			body = window.rows;
			inputStart = Math.min(body.length - 1, popupHeight + window.markerAbove);
			// A retained `↑/↓ N more` marker may sit on the first content row;
			// the prompt marker belongs on the draft line below it.
			while (inputStart < body.length - 1 && /^[↑↓]\s/.test(stripTerminalSequences(body[inputStart] ?? "").trim())) {
				inputStart++;
			}
		}
		const rows = withDock(body.map((line, index) =>
			truncateToWidth(`${index === inputStart ? prefix(0) : "  "}${line}`, total),
		));
		this.rememberMeasurement(width, framed, rows.length);
		return rows;
	}

	private geometry(width: number) {
		const framed = width >= 8 && (this.tui.terminal.rows ?? 24) >= 12;
		const inset = framed ? transcriptInset(width) : 0;
		const outer = width - inset * 2;
		return { framed, inset, outer, editorWidth: Math.max(1, outer - (framed ? 6 : 2)) };
	}

	private rememberMeasurement(width: number, framed: boolean, rows: number): void {
		this.measuredRows = {
			width,
			framed,
			text: this.editor.getText(),
			windowRows: this.editor.windowRows,
			degraded: this.degradedMode,
			popupHeight: (this.editor as unknown as EditorPopupLayout).renderedAutocompleteHeight ?? 0,
			rows,
		};
	}

	override handleMouse(event: TuiMouseEvent): ReturnType<Box["handleMouse"]> {
		const { framed, inset, editorWidth } = this.geometry(event.width);
		const topRule = framed ? 1 : 0;
		const border = framed && !isOpaqueBackground() ? 1 : 0;
		const xOffset = inset + border + (framed ? 4 : 2);
		if (event.x < xOffset || event.x >= xOffset + editorWidth || event.y < topRule) return undefined;
		return super.handleMouse({
			...event,
			y: event.y - topRule,
			x: event.x - xOffset,
			width: editorWidth,
		});
	}
}

/**
 * A titled, filterable list shown as an overlay (e.g. the session picker).
 * Implemented over Menu: every picker owns a real filter buffer matched
 * against label, value and description. Kept for existing callers; new code
 * uses Menu directly. The row budget follows Menu's documented bounded
 * default ({@link DEFAULT_MENU_VISIBLE_ROWS}), clamped by the live viewport;
 * a caller may pass an explicit cap, or `"full"` to opt out for a huge view.
 */
export class Picker implements Component {
	private readonly menu: Menu;

	constructor(title: string, items: SelectItem[], onSelect: (item: SelectItem) => void, onCancel: () => void, visibleRows?: number | "full", hint = "enter select · esc back", tui?: TUI, count?: string | false) {
		this.menu = new Menu(title, items, { visibleRows, hint, tui, count });
		this.menu.onSelect = onSelect;
		this.menu.onCancel = onCancel;
	}

	handleInput(data: string): void {
		this.menu.handleInput(data);
	}

	render(width: number): string[] {
		return this.menu.render(width);
	}

	invalidate(): void {
		this.menu.invalidate();
	}
}


export { DEFAULT_MENU_VISIBLE_ROWS, Menu } from "./components/Menu.ts";
export type { MenuOptions } from "./components/Menu.ts";
export { SecretForm, SecretInput, TextForm } from "./components/Form.ts";
export type { SecretFormOptions, TextFormOptions } from "./components/Form.ts";
