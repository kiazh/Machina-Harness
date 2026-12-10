// Side-pane file preview: rendered Markdown/LaTeX, bounded text, inline
// terminal images, and PDF text. It owns its scroll window and exact row count
// so EditorPane can swap it in without changing shell geometry.

import {
	Key,
	Markdown,
	getImageDimensions,
	imageFallback,
	matchesKey,
	renderImage,
	truncateToWidth,
	type Component,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import type { WorkspacePreviewResult } from "../workspace/protocol.ts";
import { sanitizeDisplay, wrapDisplay } from "../design/text.ts";
import { markdownTheme, surfaceLine, theme } from "../theme.ts";
import { spaceBeforeHeadings } from "./AssistantTurn.ts";

export interface FilePreviewOptions {
	data: WorkspacePreviewResult;
	onClose(): void;
	onOpenExternal?(): void;
}

export class FilePreviewPane implements Component {
	private readonly data: WorkspacePreviewResult;
	private readonly onClose: () => void;
	private readonly onOpenExternal?: () => void;
	private readonly markdown: Markdown | undefined;
	private rows = 24;
	private top = 0;
	private bodyCache: { width: number; lines: string[] } | undefined;

	constructor(options: FilePreviewOptions) {
		this.data = options.data;
		this.onClose = options.onClose;
		this.onOpenExternal = options.onOpenExternal;
		this.markdown = this.data.kind === "markdown" && this.data.text
			? new Markdown(this.data.text, 0, 0, markdownTheme, { color: theme.text }, {
				transform: spaceBeforeHeadings,
			})
			: undefined;
	}

	setRows(rows: number): void {
		const next = Math.max(1, Math.floor(rows));
		if (next === this.rows) return;
		this.rows = next;
		this.bodyCache = undefined;
	}

	handleInput(data: string): boolean {
		if (matchesKey(data, Key.escape)) {
			this.onClose();
			return true;
		}
		if (data === "o" && this.onOpenExternal) {
			this.onOpenExternal();
			return true;
		}
		if (matchesKey(data, Key.up)) this.scrollBy(-1);
		else if (matchesKey(data, Key.down)) this.scrollBy(1);
		else if (matchesKey(data, Key.pageUp)) this.scrollBy(-Math.max(1, this.bodyRows() - 1));
		else if (matchesKey(data, Key.pageDown)) this.scrollBy(Math.max(1, this.bodyRows() - 1));
		else if (matchesKey(data, Key.home)) this.top = 0;
		else if (matchesKey(data, Key.end)) this.top = Number.MAX_SAFE_INTEGER;
		else return false;
		return true;
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; render: boolean } | undefined {
		if (event.type !== "wheel") return undefined;
		const delta = event.wheelDelta ?? 0;
		if (!delta) return undefined;
		this.scrollBy(delta);
		return { handled: true, render: true };
	}

	invalidate(): void {
		this.bodyCache = undefined;
	}

	private scrollBy(delta: number): void {
		const max = Math.max(0, this.bodyCache?.lines.length ?? 0) - this.bodyRows();
		this.top = Math.max(0, Math.min(this.top + delta, max));
	}

	private bodyRows(): number {
		return Math.max(1, this.rows - this.header().length - this.footer().length);
	}

	private header(): string[] {
		const size = this.data.sizeBytes > 0 ? ` · ${formatBytes(this.data.sizeBytes)}` : "";
		const pages = this.data.pages ? ` · ${this.data.pages} pages` : "";
		return [
			`${theme.accentBold("Preview")} ${theme.text(sanitizeDisplay(this.data.name))}${theme.dim(size + pages)}`,
			theme.dim(sanitizeDisplay(this.data.path)),
		];
	}

	private footer(): string[] {
		const open = this.onOpenExternal ? " · o open externally" : "";
		return [theme.dim(`esc close · ↑↓ scroll · pgup/pgdn${open}`)];
	}

	private bodyLines(width: number): string[] {
		if (this.bodyCache?.width === width) return this.bodyCache.lines;
		let lines: string[];
		if (this.markdown) {
			lines = this.markdown.render(width);
		} else if (this.data.kind === "image") {
			lines = [this.imageLine(width)];
		} else if (this.data.kind === "pdf") {
			lines = this.data.text
				? wrapDisplay(this.data.text, width)
				: wrapDisplay(this.data.message || "No extracted text. Press o to open this PDF externally.", width);
		} else if (this.data.text) {
			lines = wrapDisplay(this.data.text, width);
		} else {
			lines = wrapDisplay(this.data.message || "This file has no text preview.", width);
		}
		this.bodyCache = { width, lines };
		return lines;
	}

	private imageLine(width: number): string {
		const data = this.data.base64;
		if (!data) return theme.dim("No image data.");
		const dimensions = getImageDimensions(data, this.data.mime);
		const rendered = dimensions
			? renderImage(data, dimensions, {
				maxWidthCells: width,
				maxHeightCells: Math.max(1, this.bodyRows()),
			})
			: null;
		if (rendered) return rendered.sequence;
		return theme.dim(imageFallback(this.data.mime, dimensions ?? undefined, this.data.path));
	}

	render(width: number): string[] {
		const total = Math.max(1, Math.floor(width));
		const inner = Math.max(1, total - 2);
		const header = this.header();
		const footer = this.footer();
		const body = this.bodyLines(inner);
		const budget = Math.max(1, this.rows - header.length - footer.length);
		const max = Math.max(0, body.length - budget);
		this.top = Math.max(0, Math.min(this.top, max));
		const visible = body.slice(this.top, this.top + budget);
		const out = [...header, ...visible, ...footer];
		while (out.length < this.rows) out.push("");
		if (out.length > this.rows) out.length = this.rows;
		return out.map((line) => {
			// Image protocol lines are placement commands, never text rows.
			if (line.includes("\x1b_G") || line.includes("\x1b]1337;File=")) return line;
			return surfaceLine(truncateToWidth(line, total), total, true);
		});
	}
}

function formatBytes(value: number): string {
	if (value >= 1_048_576) return `${(value / 1_048_576).toFixed(1)} MiB`;
	if (value >= 1_024) return `${(value / 1_024).toFixed(1)} KiB`;
	return `${value} B`;
}
