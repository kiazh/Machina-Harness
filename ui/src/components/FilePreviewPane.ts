// Side-pane file preview: rendered Markdown/LaTeX, bounded text, inline
// terminal images, and PDF page images plus extracted text. It owns its scroll
// window and exact row count so EditorPane can swap it in without changing
// shell geometry.

import {
	Key,
	Markdown,
	getImageDimensions,
	imageFallback,
	matchesKey,
	renderImage,
	truncateToWidth,
	visibleWidth,
	type Component,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import type { WorkspacePreviewImage, WorkspacePreviewResult } from "../workspace/protocol.ts";
import { sanitizeDisplay, wrapDisplay } from "../design/text.ts";
import { isOpaqueBackground, markdownTheme, surfaceLine, theme } from "../theme.ts";
import { spaceBeforeHeadings } from "./AssistantTurn.ts";
import { latexBlocks } from "../editor/latexDocument.ts";
import { markdownBlocks } from "./previewBlocks.ts";

/** Clamp deep Markdown headings to bold text (pi-tui prints ### prefixes). */
function previewMarkdown(markdown: string): string {
	const lines = markdown.split("\n");
	const out: string[] = [];
	let inFence = false;
	for (const line of lines) {
		if (/^\s*(```|~~~)/.test(line)) inFence = !inFence;
		if (!inFence) {
			const deep = /^(#{3,6})\s+(.+)$/.exec(line);
			if (deep) {
				out.push(`**${deep[2]}**`);
				continue;
			}
		}
		out.push(line);
	}
	return spaceBeforeHeadings(out.join("\n"));
}

export interface FilePreviewOptions {
	data: WorkspacePreviewResult;
	onClose(): void;
	onOpenExternal?(): void;
	onEditSource?(): void;
	onPageChange?(page: number): void;
}

export class FilePreviewPane implements Component {
	private data: WorkspacePreviewResult;
	private readonly onClose: () => void;
	private readonly onOpenExternal?: () => void;
	private readonly onEditSource?: () => void;
	private readonly onPageChange?: (page: number) => void;
	private rows = 24;
	private top = 0;
	private bodyCache: { width: number; lines: string[] } | undefined;

	constructor(options: FilePreviewOptions) {
		this.data = options.data;
		this.onClose = options.onClose;
		this.onOpenExternal = options.onOpenExternal;
		this.onEditSource = options.onEditSource;
		this.onPageChange = options.onPageChange;
	}

	setRows(rows: number): void {
		const next = Math.max(1, Math.floor(rows));
		if (next === this.rows) return;
		this.rows = next;
		this.bodyCache = undefined;
	}

	setData(data: WorkspacePreviewResult): void {
		this.data = data;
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
		if (data === "e" && this.canEditSource() && this.onEditSource) {
			this.onEditSource();
			return true;
		}
		if (this.data.kind === "pdf" && this.onPageChange) {
			const pages = this.data.pages ?? 0;
			const page = this.data.page ?? 0;
			if (data === "[" && page > 0) {
				this.onPageChange(page - 1);
				return true;
			}
			if (data === "]" && page + 1 < pages) {
				this.onPageChange(page + 1);
				return true;
			}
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

	private canEditSource(): boolean {
		return this.data.kind === "text" || this.data.kind === "markdown" || this.data.kind === "latex";
	}

	private scrollBy(delta: number): void {
		const max = Math.max(0, this.bodyCache?.lines.length ?? 0) - this.bodyRows();
		this.top = Math.max(0, Math.min(this.top + delta, max));
	}

	private framed(): boolean {
		// Borders cost two rows; keep the header, one body row and the footer
		// visible (6 rows); shorter panes fall back to the unframed surface.
		return !isOpaqueBackground() && this.rows >= 6;
	}

	private bodyRows(): number {
		const borderRows = this.framed() ? 2 : 0;
		return Math.max(1, this.rows - this.header().length - this.footer().length - borderRows);
	}

	private header(): string[] {
		const size = this.data.sizeBytes > 0 ? ` · ${formatBytes(this.data.sizeBytes)}` : "";
		const pages = this.data.pages
			? ` · page ${(this.data.page ?? 0) + 1}/${this.data.pages}`
			: "";
		const kind = this.data.kind === "latex"
			? " · LaTeX"
			: this.data.kind === "markdown"
			? " · Markdown"
			: "";
		return [
			`${theme.accentBold("Preview")} ${theme.text(sanitizeDisplay(this.data.name))}${theme.dim(size + pages + kind)}`,
			theme.dim(sanitizeDisplay(this.data.path)),
		];
	}

	private footer(): string[] {
		const open = this.onOpenExternal ? " · o open externally" : "";
		const edit = this.canEditSource() && this.onEditSource ? " · e edit source" : "";
		const pages = this.data.kind === "pdf" && (this.data.pages ?? 0) > 1 ? " · [ ] page" : "";
		return [theme.dim(`esc close · ↑↓ scroll · pgup/pgdn${pages}${edit}${open}`)];
	}

	private bodyLines(width: number): string[] {
		if (this.bodyCache?.width === width) return this.bodyCache.lines;
		const lines: string[] = [];
		if (this.data.kind === "markdown" && this.data.text) {
			for (const block of markdownBlocks(this.data.text, this.data.images)) {
				if (block.kind === "image") {
					lines.push(this.imageLine(width, block.image));
				} else {
					const markdown = new Markdown(
						block.text,
						0,
						0,
						markdownTheme,
						{ color: theme.text },
						{ transform: previewMarkdown },
					);
					lines.push(...markdown.render(width));
				}
			}
		} else if (this.data.kind === "latex" && this.data.text) {
			for (const block of latexBlocks(this.data.text, this.data.images)) {
				if (block.kind === "image") {
					lines.push(this.imageLine(width, block.image));
				} else {
					const markdown = new Markdown(
						block.text,
						0,
						0,
						markdownTheme,
						{ color: theme.text },
						{ transform: previewMarkdown },
					);
					lines.push(...markdown.render(width));
				}
			}
		} else if (this.data.kind === "pdf") {
			const page = this.data.base64
				? this.imageLine(width, {
					source: this.data.path,
					path: this.data.path,
					alt: `PDF page ${(this.data.page ?? 0) + 1}`,
					mime: this.data.mime,
					base64: this.data.base64,
				})
				: undefined;
			if (page) lines.push(page);
			else if (this.data.text) lines.push(...wrapDisplay(this.data.text, width));
			else lines.push(...wrapDisplay(
				this.data.message || "No preview available. Press o to open this PDF externally.",
				width,
			));
		} else if (this.data.kind === "image") {
			lines.push(this.imageLine(width, {
				source: this.data.path,
				path: this.data.path,
				alt: this.data.name,
				mime: this.data.mime,
				base64: this.data.base64 ?? "",
			}));
		} else if (this.data.text) {
			lines.push(...wrapDisplay(this.data.text, width));
		} else {
			lines.push(...wrapDisplay(this.data.message || "This file has no text preview.", width));
		}
		this.bodyCache = { width, lines };
		return lines;
	}

	private imageLine(width: number, image: WorkspacePreviewImage): string {
		if (!image.base64) return theme.dim(`No image data for ${sanitizeDisplay(image.alt || image.path)}.`);
		const dimensions = getImageDimensions(image.base64, image.mime);
		const rendered = dimensions
			? renderImage(image.base64, dimensions, {
				maxWidthCells: width,
				maxHeightCells: Math.max(1, this.bodyRows()),
			})
			: null;
		if (rendered) return rendered.sequence;
		return theme.dim(imageFallback(image.mime, dimensions ?? undefined, image.path));
	}

	render(width: number): string[] {
		const total = Math.max(1, Math.floor(width));
		const inner = Math.max(1, total - 2);
		const header = this.header();
		const footer = this.footer();
		const framed = this.framed();
		const body = this.bodyLines(inner);
		const borderRows = framed ? 2 : 0;
		const rowBudget = this.rows - borderRows;
		const budget = Math.max(1, rowBudget - header.length - footer.length);
		const max = Math.max(0, body.length - budget);
		this.top = Math.max(0, Math.min(this.top, max));
		const visible = body.slice(this.top, this.top + budget);
		const out = [...header, ...visible, ...footer];
		while (out.length < rowBudget) out.push("");
		if (out.length > rowBudget) out.length = rowBudget;
		if (!framed) {
			return out.map((line) => {
				// Image protocol lines are placement commands, never text rows.
				if (line.includes("\x1b_G") || line.includes("\x1b]1337;File=")) return line;
				return surfaceLine(truncateToWidth(line, total), total, true);
			});
		}
		const border = theme.border;
		const rule = (left: string, right: string): string =>
			border(`${left}${"─".repeat(Math.max(0, total - 2))}${right}`);
		const rows = out.map((line) => {
			if (line.includes("\x1b_G") || line.includes("\x1b]1337;File=")) return line;
			const clipped = truncateToWidth(line, inner, "…");
			const padded = `${clipped}${" ".repeat(Math.max(0, inner - visibleWidth(clipped)))}`;
			return `${border("│")}${padded}${border("│")}`;
		});
		return [rule("╭", "╮"), ...rows, rule("╰", "╯")];
	}
}

function formatBytes(value: number): string {
	if (value >= 1_048_576) return `${(value / 1_048_576).toFixed(1)} MiB`;
	if (value >= 1_024) return `${(value / 1_024).toFixed(1)} KiB`;
	return `${value} B`;
}
