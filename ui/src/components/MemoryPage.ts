// Full-screen /memory manager: browse stored memories, learned notes (growth
// lessons/preferences), and pending approvals; add, edit, and forget without
// restarting the session. Every mutation reloads from the gateway so the list
// and the next turn see the same durable state.

import {
	Key,
	matchesKey,
	stripTerminalSequences,
	truncateToWidth,
	visibleWidth,
	type Component,
	type TUI,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import { selectionWindow } from "../design/inspect.ts";
import { sanitizeDisplay, wrapDisplay } from "../design/text.ts";
import type { MemoryInfo, PendingMemoryInfo } from "../protocol.ts";
import { selectionBar, theme } from "../theme.ts";

export type MemoryTab = "memories" | "learned" | "pending";

export interface LearnedNoteView {
	/** Full notes key, e.g. lesson:avoid.terminal.coding */
	key: string;
	kind: "preference" | "style" | "lesson" | string;
	name: string;
	content: string;
}

export interface MemoryStatsView {
	pending: number;
	approved: number;
	rejected: number;
	total: number;
}

export interface MemoryPageData {
	tab: MemoryTab;
	memories: MemoryInfo[];
	total: number;
	learned: LearnedNoteView[];
	pending: PendingMemoryInfo[];
	query: string;
	category: string | undefined;
	loading: boolean;
	error: string;
	notice: string;
	stats: MemoryStatsView;
	rsi?: { enabled: boolean; revision: number };
}

export interface MemoryPageCallbacks {
	onClose: () => void;
	onTab: (tab: MemoryTab) => void;
	onRefresh: () => void;
	onPrimary: () => void;
	onAdd: () => void;
	onEdit: () => void;
	onDelete: () => void;
	onSearch: () => void;
	onCategory: () => void;
	onClearSearch: () => void;
}

interface Hitbox {
	x: number;
	y: number;
	width: number;
	item?: number;
	action?: string;
}

const ITEM_ROWS = 4;
const TABS: ReadonlyArray<{ id: MemoryTab; label: string; hotkey: string }> = [
	{ id: "memories", label: "Memories", hotkey: "1" },
	{ id: "learned", label: "Learned", hotkey: "2" },
	{ id: "pending", label: "Pending", hotkey: "3" },
];

function shortId(id: string): string {
	const clean = String(id ?? "");
	return clean.length > 8 ? clean.slice(0, 8) : clean;
}

function lineText(value: string): string {
	return sanitizeDisplay(value).replace(/\s+/g, " ").trim();
}

function clip(value: string, width: number): string {
	const clean = lineText(value);
	return clean.length > width ? `${clean.slice(0, Math.max(1, width - 1))}…` : clean;
}

function twoLines(content: string, width: number): [string, string] {
	const wrapped = wrapDisplay(lineText(content), Math.max(8, width));
	const first = wrapped[0] ?? "";
	const second = wrapped.length > 1 ? wrapped[1]! : "";
	const truncated = wrapped.length > 2 && second.length > 1
		? `${second.slice(0, -1)}…`
		: second;
	return [first, truncated];
}

export class MemoryPage implements Component {
	private readonly options: MemoryPageCallbacks & { tui: Pick<TUI, "terminal" | "requestRender"> };
	private data: MemoryPageData = {
		tab: "memories",
		memories: [],
		total: 0,
		learned: [],
		pending: [],
		query: "",
		category: undefined,
		loading: true,
		error: "",
		notice: "",
		stats: { pending: 0, approved: 0, rejected: 0, total: 0 },
	};
	private selected = 0;
	private hitboxes: Hitbox[] = [];
	private visibleItems = 1;

	constructor(
		tui: Pick<TUI, "terminal" | "requestRender">,
		callbacks: MemoryPageCallbacks,
	) {
		this.options = { ...callbacks, tui };
	}

	invalidate(): void {
		this.hitboxes = [];
	}

	update(patch: Partial<MemoryPageData>): void {
		const tabChanged = patch.tab !== undefined && patch.tab !== this.data.tab;
		this.data = { ...this.data, ...patch };
		if (tabChanged) this.selected = 0;
		this.clampSelection();
		this.options.tui.requestRender();
	}

	activeTab(): MemoryTab {
		return this.data.tab;
	}

	selectedMemory(): MemoryInfo | undefined {
		return this.data.memories[this.selected];
	}

	selectedLearned(): LearnedNoteView | undefined {
		return this.data.learned[this.selected];
	}

	selectedPending(): PendingMemoryInfo | undefined {
		return this.data.pending[this.selected];
	}

	private itemCount(): number {
		if (this.data.tab === "memories") return this.data.memories.length;
		if (this.data.tab === "learned") return this.data.learned.length;
		return this.data.pending.length;
	}

	private clampSelection(): void {
		const count = this.itemCount();
		this.selected = Math.max(0, Math.min(Math.max(0, count - 1), this.selected));
	}

	private switchTab(tab: MemoryTab): void {
		if (this.data.tab === tab) return;
		this.data = { ...this.data, tab, notice: "", error: "" };
		this.selected = 0;
		this.options.onTab(tab);
		this.options.tui.requestRender();
	}

	handleInput(data: string): void {
		if (matchesKey(data, Key.escape) || matchesKey(data, Key.ctrl("c"))) {
			this.options.onClose();
			return;
		}
		if (matchesKey(data, Key.tab) || data === "\x1b[Z") {
			const index = TABS.findIndex((tab) => tab.id === this.data.tab);
			const next = TABS[(index + (data === "\x1b[Z" ? -1 : 1) + TABS.length) % TABS.length]!;
			this.switchTab(next.id);
			return;
		}
		const hotkey = TABS.find((tab) => tab.hotkey === data);
		if (hotkey) {
			this.switchTab(hotkey.id);
			return;
		}
		if (data === "j" || matchesKey(data, Key.down)) {
			this.selected += 1;
			this.clampSelection();
			this.options.tui.requestRender();
			return;
		}
		if (data === "k" || matchesKey(data, Key.up)) {
			this.selected -= 1;
			this.clampSelection();
			this.options.tui.requestRender();
			return;
		}
		if (matchesKey(data, Key.pageDown)) {
			this.selected += Math.max(1, this.visibleItems);
			this.clampSelection();
			this.options.tui.requestRender();
			return;
		}
		if (matchesKey(data, Key.pageUp)) {
			this.selected -= Math.max(1, this.visibleItems);
			this.clampSelection();
			this.options.tui.requestRender();
			return;
		}
		if (matchesKey(data, Key.home)) {
			this.selected = 0;
			this.options.tui.requestRender();
			return;
		}
		if (matchesKey(data, Key.end)) {
			this.selected = Math.max(0, this.itemCount() - 1);
			this.options.tui.requestRender();
			return;
		}
		if (matchesKey(data, Key.enter) || data === "\r" || data === "\n") {
			this.options.onPrimary();
			return;
		}
		if (data === "a") { this.options.onAdd(); return; }
		if (data === "e") { this.options.onEdit(); return; }
		if (data === "d" || matchesKey(data, Key.delete) || matchesKey(data, Key.backspace)) {
			this.options.onDelete();
			return;
		}
		if (data === "s" || data === "/") { this.options.onSearch(); return; }
		if (data === "f") { this.options.onCategory(); return; }
		if (data === "x") { this.options.onClearSearch(); return; }
		if (data === "r" || data === "R") { this.options.onRefresh(); return; }
		if (data === "p") { this.switchTab("pending"); return; }
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; focus?: boolean; render?: boolean } | undefined {
		if (event.type === "wheel") {
			const delta = event.wheelDelta ?? 0;
			if (!delta) return undefined;
			this.selected += delta > 0 ? 1 : -1;
			this.clampSelection();
			this.options.tui.requestRender();
			return { handled: true, focus: true, render: true };
		}
		if (event.type !== "click" || event.button !== "left") return undefined;
		const hit = this.hitboxes.find((candidate) =>
			event.y === candidate.y && event.x >= candidate.x && event.x < candidate.x + candidate.width,
		);
		if (!hit) return undefined;
		if (hit.item !== undefined) {
			if (this.selected === hit.item) this.options.onPrimary();
			else this.selected = hit.item;
			this.options.tui.requestRender();
			return { handled: true, focus: true, render: true };
		}
		if (hit.action) {
			const actions: Record<string, () => void> = {
				close: this.options.onClose,
				refresh: this.options.onRefresh,
				primary: this.options.onPrimary,
				add: this.options.onAdd,
				edit: this.options.onEdit,
				delete: this.options.onDelete,
				search: this.options.onSearch,
				category: this.options.onCategory,
				tabs: () => {
					const index = TABS.findIndex((tab) => tab.id === this.data.tab);
					this.switchTab(TABS[(index + 1) % TABS.length]!.id);
				},
				memories: () => this.switchTab("memories"),
				learned: () => this.switchTab("learned"),
				pending: () => this.switchTab("pending"),
			};
			actions[hit.action]?.();
			return { handled: true, focus: true, render: true };
		}
		return undefined;
	}

	private headerLines(width: number): string[] {
		const stats = this.data.stats;
		const pending = Math.max(stats.pending, this.data.pending.length);
		const rsi = this.data.rsi ? ` · RSI rev ${this.data.rsi.revision}${this.data.rsi.enabled ? "" : " (off)"}` : "";
		const summary = `${this.data.total} stored · ${pending} pending · ${this.data.learned.length} learned${rsi}`;
		const lines = [
			truncateToWidth(`${theme.bold("Memory")}${theme.dim(` · ${summary}`)}`, width, "…", true),
		];
		const tabs = TABS.map((tab) => {
			const label = ` ${tab.hotkey} ${tab.label} `;
			return tab.id === this.data.tab
				? theme.bold(theme.toolBg(label))
				: theme.dim(label);
		}).join(" ");
		lines.push(truncateToWidth(tabs, width, "…", true));
		if (this.data.tab === "memories") {
			const filters: string[] = [];
			if (this.data.query) filters.push(`search "${clip(this.data.query, 28)}"`);
			if (this.data.category) filters.push(`category ${this.data.category}`);
			lines.push(truncateToWidth(
				theme.muted(filters.length ? `${filters.join(" · ")} · x clear · s search · f category` : "s search · f category · Enter actions · a add · e edit · d forget"),
				width, "…", true,
			));
		} else if (this.data.tab === "learned") {
			lines.push(truncateToWidth(
				theme.muted("Always in context (persona growth + repeated-failure lessons) · Enter edit/delete · a add"),
				width, "…", true,
			));
		} else {
			lines.push(truncateToWidth(
				theme.muted("Writes queued by the approval gate · Enter approve/reject"),
				width, "…", true,
			));
		}
		if (this.data.error) lines.push(truncateToWidth(theme.error(`✗ ${lineText(this.data.error)}`), width, "…", true));
		if (this.data.notice) lines.push(truncateToWidth(theme.success(`• ${lineText(this.data.notice)}`), width, "…", true));
		return lines;
	}

	private footerSegments(): Array<{ label: string; action: string }> {
		if (this.data.tab === "pending") {
			return [
				{ label: "Enter Approve/Reject", action: "primary" },
				{ label: "r Refresh", action: "refresh" },
				{ label: "Tab Tabs", action: "tabs" },
				{ label: "Esc Close", action: "close" },
			];
		}
		if (this.data.tab === "learned") {
			return [
				{ label: "Enter Edit/Delete", action: "primary" },
				{ label: "a Add", action: "add" },
				{ label: "d Forget", action: "delete" },
				{ label: "Tab Tabs", action: "tabs" },
				{ label: "r Refresh", action: "refresh" },
				{ label: "Esc Close", action: "close" },
			];
		}
		return [
			{ label: "Enter Actions", action: "primary" },
			{ label: "a Add", action: "add" },
			{ label: "e Edit", action: "edit" },
			{ label: "d Forget", action: "delete" },
			{ label: "s Search", action: "search" },
			{ label: "f Category", action: "category" },
			{ label: "Tab Tabs", action: "tabs" },
			{ label: "Esc Close", action: "close" },
		];
	}

	private itemLines(index: number, width: number, selected: boolean, hits: Hitbox[], y: number): string[] {
		const marker = selected ? "❯" : " ";
		const metaWidth = Math.max(8, width - 2);
		let meta = "";
		let content = "";
		if (this.data.tab === "memories") {
			const memory = this.data.memories[index]!;
			const score = typeof memory.score === "number" ? ` · ${memory.score.toFixed(2)}` : "";
			meta = `${marker} ${theme.accent(`[${memory.category}]`)} ${memory.importance.toFixed(2)}${score} · ${shortId(memory.id)}`;
			content = memory.content;
		} else if (this.data.tab === "learned") {
			const note = this.data.learned[index]!;
			meta = `${marker} ${theme.secondary(note.kind)} · ${note.key}`;
			content = note.content;
		} else {
			const pending = this.data.pending[index]!;
			meta = `${marker} ${theme.warning(`[${pending.category}]`)} ${pending.importance.toFixed(2)} · ${shortId(pending.id)}`;
			content = pending.content;
		}
		const plainMeta = clip(stripTerminalSequences(meta), metaWidth);
		const metaLine = selected ? selectionBar(plainMeta, metaWidth) : truncateToWidth(meta, metaWidth, "…", true);
		const [first, second] = twoLines(content, metaWidth - 2);
		const lines = [
			metaLine,
			`  ${theme.text(first)}`,
			`  ${theme.text(second)}`,
			"",
		];
		for (let offset = 0; offset < 2; offset++) {
			hits.push({ x: 0, y: y + offset, width, item: index });
		}
		return lines;
	}

	private emptyLine(): string {
		if (this.data.loading) return "Reading memory…";
		if (this.data.error) return "Could not load memory; press r to retry.";
		if (this.data.tab === "memories") {
			return this.data.query ? `Nothing matches "${clip(this.data.query, 40)}".` : "No memories yet. Press a to add one.";
		}
		if (this.data.tab === "learned") {
			return "No learned notes yet. Press a to add one; repeated failures are saved here automatically.";
		}
		return "No memories waiting for approval.";
	}

	render(width: number): string[] {
		const columns = Math.max(1, width);
		const rows = Math.max(1, this.options.tui.terminal.rows ?? 24);
		const out: string[] = [];
		const hits: Hitbox[] = [];
		this.hitboxes = [];
		this.clampSelection();
		const header = this.headerLines(columns);
		out.push(...header.map((line) => truncateToWidth(line, columns, "…", true)));
		const segments = this.footerSegments();
		const footerWidth = Math.max(1, columns - 2);
		const footerLines: Array<{ line: string; hits: Array<{ x: number; width: number; action: string }> }> = [];
		let currentLine = "";
		let currentHits: Array<{ x: number; width: number; action: string }> = [];
		for (const segment of segments) {
			const rendered = `[${segment.label}]`;
			const pieceWidth = visibleWidth(rendered);
			if (currentLine && visibleWidth(currentLine) + 1 + pieceWidth > footerWidth) {
				footerLines.push({ line: currentLine, hits: currentHits });
				currentLine = "";
				currentHits = [];
			}
			const x = 2 + (currentLine ? visibleWidth(currentLine) + 1 : 0);
			currentLine += `${currentLine ? " " : ""}${theme.muted(rendered)}`;
			currentHits.push({ x, width: pieceWidth, action: segment.action });
		}
		if (currentLine) footerLines.push({ line: currentLine, hits: currentHits });
		const footer = footerLines.slice(0, 2);
		const footerHeight = Math.max(1, footer.length);
		const bodyEnd = Math.max(out.length, rows - footerHeight);
		const bodyRows = Math.max(0, bodyEnd - out.length);
		const count = this.itemCount();
		if (count === 0) {
			if (out.length < bodyEnd) {
				out.push(truncateToWidth(`  ${theme.muted(this.emptyLine())}`, columns, "…", true));
			}
		} else {
			this.visibleItems = Math.max(1, Math.floor(bodyRows / ITEM_ROWS));
			const selected = Math.max(0, Math.min(count - 1, this.selected));
			this.selected = selected;
			const start = selectionWindow(selected, this.visibleItems, count);
			let index = start;
			while (index < count && out.length < bodyEnd) {
				const y = out.length;
				const lines = this.itemLines(index, columns, index === selected, hits, y);
				for (const line of lines) {
					if (out.length >= bodyEnd) break;
					out.push(truncateToWidth(line, columns, "…", true));
				}
				index += 1;
			}
		}
		this.hitboxes.push(...hits);
		while (out.length < bodyEnd) out.push("");
		for (let offset = 0; offset < footer.length; offset++) {
			const y = bodyEnd + offset;
			const item = footer[offset]!;
			out.push(truncateToWidth(`  ${item.line}`, columns, "…", true));
			for (const hit of item.hits) {
				this.hitboxes.push({ x: hit.x, y, width: hit.width, action: hit.action });
			}
		}
		while (out.length < rows) out.push("");
		return out.slice(0, rows).map((line) => truncateToWidth(line, columns, "", true));
	}
}
