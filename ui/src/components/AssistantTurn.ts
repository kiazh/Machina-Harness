// Assistant prose in a quiet square frame. The box is content-aware (plan §6):
// width follows the measured Markdown rows (compact content-fit -> medium ->
// full pane width) and height is the real rendered row count, never guessed.
// Streaming deltas extend the block; only its one-cell heading marker
// animates while text is arriving.
/* eslint-disable no-control-regex -- terminal escape boundaries are the subject matter here. */

import {
	Markdown,
	stripTerminalSequences,
	truncateToWidth,
	visibleWidth,
	type Component,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import { ACTIVITY_INTERVAL_MS, type ActivitySource } from "../design/motion.ts";
import { ICONS } from "../design/icons.ts";
import type { ResponseGeometry } from "../design/responseLayout.ts";
import { chatColumnWidth, transcriptInset } from "../design/spacing.ts";
import { sanitizeDisplay, sanitizeLabelText } from "../design/text.ts";
import { BLOCK_GAP } from "../design/tokens.ts";
import { markdownTheme, theme } from "../theme.ts";
import { extractFileLinks, type FileLink } from "../links.ts";

/** Per-frame delta coalescing: one sanitize/Markdown update per animation frame. */
const STREAM_FLUSH_MS = 16;

/**
 * Ensure one blank line before every ATX heading so sections in a long answer
 * are visually separated. Only inserts a separator when the previous line has
 * content; never touches the first line, fenced code blocks, or existing
 * blank lines, so it cannot double-space or disturb code. Exported for tests.
 */
export function spaceBeforeHeadings(markdown: string): string {
	const lines = markdown.split("\n");
	const out: string[] = [];
	let inFence = false;
	for (let i = 0; i < lines.length; i++) {
		const line = lines[i];
		if (/^\s*(```|~~~)/.test(line)) inFence = !inFence;
		if (
			!inFence
			&& /^#{1,6}\s/.test(line)
			&& out.length > 0
			&& out[out.length - 1].trim() !== ""
		) {
			out.push("");
		}
		out.push(line);
	}
	return out.join("\n");
}

interface RenderedAssistant {
	rows: string[];
	marker: string;
	streaming: boolean;
	firstBody: string | undefined;
	firstBodyIndex: number;
}

/**
 * Index after the last byte that can be sanitized without risking a control
 * sequence split across two streamed chunks. An unterminated OSC/APC/CSI/ESC
 * suffix is held as `carry` until the next delta completes it; visible text
 * before it is safe to sanitize now.
 */
function safeEscapeBoundary(text: string): number {
	const length = text.length;
	const oscEnd = (from: number): number => {
		for (let index = from; index < length; index++) {
			const code = text.charCodeAt(index);
			if (code === 0x07 || code === 0x9c) return index + 1;
			if (code === 0x1b && text.charCodeAt(index + 1) === 0x5c) return index + 2;
		}
		return -1;
	};
	const csiEnd = (start: number): number => {
		const match = /^[\x1b\x9b]\[[0-?]*[ -/]*[@-~]/.exec(text.slice(start));
		if (match) return start + match[0].length;
		return /^[\x1b\x9b]\[[0-?]*[ -/]*$/.test(text.slice(start)) ? -1 : start + 1;
	};
	let index = 0;
	while (index < length) {
		const code = text.charCodeAt(index);
		if (code === 0x1b) {
			if (index + 1 >= length) return index;
			const next = text.charCodeAt(index + 1);
			if (next === 0x5d) {
				const end = oscEnd(index + 2);
				if (end < 0) return index;
				index = end;
				continue;
			}
			if (next === 0x50 || next === 0x58 || next === 0x5e || next === 0x5f) {
				const end = oscEnd(index + 2);
				if (end < 0) return index;
				index = end;
				continue;
			}
			if (next === 0x5b) {
				const end = csiEnd(index);
				if (end < 0) return index;
				index = end;
				continue;
			}
			if (next === 0x28 || next === 0x29 || next === 0x23) {
				if (index + 2 >= length) return index;
				index += 3;
				continue;
			}
			index += 2;
			continue;
		}
		if (code === 0x9d || code === 0x90 || code === 0x98 || code === 0x9e || code === 0x9f) {
			const end = oscEnd(index + 1);
			if (end < 0) return index;
			index = end;
			continue;
		}
		if (code === 0x9b) {
			const end = csiEnd(index);
			if (end < 0) return index;
			index = end;
			continue;
		}
		index += 1;
	}
	return length;
}

interface LinkHit {
	y: number;
	x1: number;
	x2: number;
	path: string;
}

export class AssistantTurn implements Component {
	private readonly md: Markdown;
	private readonly label: string;
	private readonly onOpenFile: ((path: string) => void) | undefined;
	private links: FileLink[] = [];
	private linkHits: LinkHit[] = [];
	private content: string;
	/** Sanitized projection of `content`; measurement only ever sees this. */
	private display = "";
	/** Raw streamed suffix held because it may end inside a control sequence. */
	private sanitizeCarry = "";
	/** Deltas not sanitized yet; committed at most once per frame. */
	private pending = "";
	private flushTimer: ReturnType<typeof setTimeout> | undefined;
	/** Bumps on every committed append/setText; keys the geometry cache. */
	private revision = 0;
	private cachedGeometry: { revision: number; paneWidth: number; geometry: ResponseGeometry } | undefined;
	private readonly cachedRows = new Map<number, RenderedAssistant>();
	private readonly activity: ActivitySource | undefined;
	private streaming = false;
	private startedAt = 0;

	constructor(
		text = "",
		activity?: ActivitySource,
		label = "assistant",
		onOpenFile?: (path: string) => void,
	) {
		this.content = text;
		this.activity = activity;
		this.label = sanitizeLabelText(label);
		this.onOpenFile = onOpenFile;
		// Untrusted content path: assistant prose can echo repo files, web
		// pages, model output. Sanitize the ASSEMBLED content (not per-delta)
		// so a control sequence split across deltas cannot evade the filter
		// (wave-3 hotfix; same sanitizer as UserTurn/ToolTurn/ApprovalCard).
		// The incremental pass keeps an incomplete escape tail as carry, so
		// sanitizing chunk-by-chunk is equivalent to one assembled pass.
		this.display = this.sanitizeStreamChunk(text);
		this.links = extractFileLinks(this.display);
		this.md = new Markdown(this.display, 0, 0, markdownTheme, { color: theme.text }, {
			// Give sections room to breathe: guarantee one blank line before
			// each heading (unless it is the very first line or already
			// spaced). The renderer owns paragraph spacing; this only adds the
			// heading separation that makes a long answer scannable instead of
			// a wall. Deterministic, so streaming height stays stable.
			transform: spaceBeforeHeadings,
		});
	}

	setStreaming(active: boolean): void {
		if (this.streaming === active) return;
		this.streaming = active;
		if (active) this.startedAt = Date.now();
		else {
			this.flush();
			this.links = extractFileLinks(this.display);
		}
	}

	append(delta: string): void {
		if (typeof delta !== "string" || delta.length === 0) return;
		this.content += delta;
		this.pending += delta;
		this.scheduleFlush();
	}

	/** Reconcile to canonical final text (replaces incompatible streamed content). */
	setText(text: string): void {
		const safe = typeof text === "string" ? text : "";
		this.cancelFlush();
		this.pending = "";
		this.sanitizeCarry = "";
		this.content = safe;
		this.display = this.sanitizeStreamChunk(safe);
		this.links = extractFileLinks(this.display);
		this.md.setText(this.display);
		this.revision++;
		this.cachedRows.clear();
	}

	getText(): string {
		return this.content;
	}

	/** Sanitize one streamed chunk, holding an incomplete escape tail for later. */
	private sanitizeStreamChunk(chunk: string): string {
		const raw = this.sanitizeCarry + chunk;
		const boundary = safeEscapeBoundary(raw);
		this.sanitizeCarry = raw.slice(boundary);
		return sanitizeDisplay(raw.slice(0, boundary));
	}

	private scheduleFlush(): void {
		if (this.flushTimer !== undefined) return;
		// Coalesce bursts of gateway deltas into one sanitize + Markdown update.
		// The final canonical setText and every render flush synchronously, so
		// visible text is never delayed past the next frame.
		this.flushTimer = setTimeout(() => {
			this.flushTimer = undefined;
			this.flush();
		}, STREAM_FLUSH_MS);
		this.flushTimer.unref?.();
	}

	private cancelFlush(): void {
		if (this.flushTimer === undefined) return;
		clearTimeout(this.flushTimer);
		this.flushTimer = undefined;
	}

	/** Commit pending deltas now (render/measure/canonical completion). */
	private flush(): void {
		this.cancelFlush();
		if (this.pending.length === 0) return;
		const pending = this.pending;
		this.pending = "";
		this.display += this.sanitizeStreamChunk(pending);
		this.md.setText(this.display);
		this.revision++;
		this.cachedRows.clear();
	}

	/** Re-resolve theme colors (render is lazy; text was never baked). */
	refreshSkin(): void {
		this.invalidate();
	}

	/**
	 * A stable prose column. Assistant text is not a card: the column is the
	 * same at every pane width up to a readable measure, with a two-cell
	 * gutter and no frame. Kept as a method for callers that measure it.
	 */
	responseGeometry(paneWidth: number): ResponseGeometry {
		this.flush();
		const width = Math.max(0, Math.floor(paneWidth));
		const cached = this.cachedGeometry;
		if (cached && cached.revision === this.revision && cached.paneWidth === width) {
			return cached.geometry;
		}
		const indent = transcriptInset(width);
		const contentWidth = Math.max(1, chatColumnWidth(width) - 2);
		const geometry: ResponseGeometry = {
			paneWidth: width,
			widthClass: "full",
			framed: false,
			indent,
			span: Math.max(0, Math.min(width - indent, contentWidth + 2)),
			contentWidth,
			frameRows: 0,
		};
		this.cachedGeometry = { revision: this.revision, paneWidth: width, geometry };
		return geometry;
	}

	render(width: number): string[] {
		this.flush();
		const cached = this.cachedRows.get(width);
		if (!this.streaming && cached && !cached.streaming) return cached.rows;
		const geometry = this.responseGeometry(width);
		if (geometry.span <= 0) return [...BLOCK_GAP];
		const pad = " ".repeat(geometry.indent);
		// Degenerate widths can be narrower than gutter + marker + prose.
		const bodyFits = geometry.indent + 2 + geometry.contentWidth <= width;
		const marker = this.streaming
			? theme.accent(this.activity?.frame(ICONS.workingFrames, ACTIVITY_INTERVAL_MS, this.startedAt) ?? ICONS.workingFrames[0])
			: theme.secondary("·");
		if (cached) {
			if (cached.marker !== marker && cached.firstBody !== undefined) {
				// An animation frame repaints one cell without rewrapping the prose.
				cached.rows = cached.rows.slice();
				// The body column was measured to fit `width` (see responseGeometry),
				// so only the caller-supplied label can need truncation.
				const first = `${pad}${marker} ${cached.firstBody}`;
				cached.rows[cached.firstBodyIndex] = bodyFits ? first : truncateToWidth(first, width);
			}
			cached.marker = marker;
			cached.streaming = this.streaming;
			return cached.rows;
		}
		const rows = this.md.render(geometry.contentWidth);
		const output = [...BLOCK_GAP];
		this.linkHits = [];
		const label = this.label && this.label !== "assistant" ? theme.secondary(this.label) : "";
		if (label) output.push(truncateToWidth(`${pad}${label}`, width));
		const firstBodyIndex = output.length;
		rows.forEach((line, index) => {
			// `chatColumnWidth` and the two-cell gutter guarantee the assembled
			// body is at most `width` cells wide; skipping a second ANSI-aware
			// truncation per row roughly halves large-answer render time.
			const body = `${pad}${index === 0 ? marker : " "} ${line}`;
			output.push(bodyFits ? body : truncateToWidth(body, width));
		});
		this.indexInlineLinks(output, firstBodyIndex, output.length);
		if (this.links.length > 0 && !this.streaming) {
			const footerStart = output.length;
			output.push("");
			output.push(truncateToWidth(`${pad}  ${this.fileFooterLine(footerStart + 1, pad)}`, width));
		}
		if (this.cachedRows.size >= 4) this.cachedRows.clear();
		this.cachedRows.set(width, { rows: output, marker, streaming: this.streaming, firstBody: rows[0], firstBodyIndex });
		return output;
	}

	private indexInlineLinks(lines: string[], start: number, end: number): void {
		for (let y = start; y < end; y += 1) {
			const plain = stripTerminalSequences(lines[y] ?? "");
			for (const link of this.links) {
				if (!link.label) continue;
				let from = 0;
				while (from < plain.length) {
					const at = plain.indexOf(link.label, from);
					if (at < 0) break;
					const x = visibleWidth(plain.slice(0, at));
					this.linkHits.push({
						y,
						x1: x,
						x2: x + visibleWidth(link.label) - 1,
						path: link.path,
					});
					from = at + link.label.length;
				}
			}
		}
	}

	private fileFooterLine(y: number, pad: string): string {
		const shown = this.links.slice(0, 3);
		let line = `${theme.dim("files")} `;
		let x = visibleWidth("files ");
		const baseX = visibleWidth(pad) + 2;
		for (const [index, link] of shown.entries()) {
			if (index > 0) {
				line += theme.dim(" · ");
				x += 3;
			}
			const label = truncateToWidth(link.label, 48);
			line += markdownTheme.link(label);
			const width = visibleWidth(label);
			this.linkHits.push({ y, x1: baseX + x, x2: baseX + x + width - 1, path: link.path });
			x += width;
		}
		if (this.links.length > shown.length) {
			line += theme.dim(` +${this.links.length - shown.length}`);
		}
		return line;
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; render: boolean } | undefined {
		if (event.type !== "click" || event.button !== "left" || !this.onOpenFile) return undefined;
		const hit = this.linkHits.find(
			(item) => item.y === event.y && event.x >= item.x1 && event.x <= item.x2,
		);
		if (!hit) return undefined;
		this.onOpenFile(hit.path);
		return { handled: true, render: false };
	}

	invalidate(): void {
		this.md.invalidate();
		this.cachedRows.clear();
		this.linkHits = [];
	}

	/** Commit any pending streamed deltas and drop the frame timer. */
	dispose(): void {
		this.flush();
	}
}
