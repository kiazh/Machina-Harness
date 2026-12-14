// Searchable menu: the filter buffer is owned here, matched
// case-insensitively against label, value and description. Stable values stay
// separate from displayed labels. The installed SelectList only prefix-matches
// on values, so this menu filters explicitly and renders its own rows.

import { Key, matchesKey, truncateToWidth, visibleWidth, type Component, type OverlayOptions, type SelectItem, type TUI, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { ICONS } from "../design/icons.ts";
import { sanitizeDisplay } from "../design/text.ts";
import { isOpaqueBackground, selectionBar, surfaceLine, theme } from "../theme.ts";

export type { SelectItem };

/**
 * A non-selectable section header row for grouped menus (e.g. the provider
 * sections in the model picker). Marked rows render dim and are skipped by
 * ↑/↓/home/end/page keys and Enter. A typed filter keeps the header for every
 * group that still has a matching row, so search results stay organized.
 * Purely additive: menus without marked rows behave exactly as before.
 */
export interface MenuSectionItem extends SelectItem {
	section: true;
	/** Render this informational row dim instead of the section secondary ink. */
	muted?: boolean;
}

function isSection(item: SelectItem): boolean {
	return (item as { section?: unknown }).section === true;
}

export interface MenuOptions {
	hint?: string;
	/**
	 * Explicit row cap (overrides {@link DEFAULT_MENU_VISIBLE_ROWS}); the live
	 * viewport still bounds it. Pass `"full"` to opt out of the default cap and
	 * use the whole live viewport — reserved for legitimately huge views where
	 * scrolling is undesirable. Omit to use the documented default.
	 */
	visibleRows?: number | "full";
	/** Live viewport for row budgets (title + filter + hint rows reserved). */
	tui?: TUI;
	/** Initially selected value (defaults to the first item). */
	initialValue?: string;
	multiSelect?: boolean;
	/**
	 * Replace the automatic `(matched/total)` title counter. A string renders
	 * dim in its place; `false` hides the counter for menus whose rows are not
	 * all the same kind (e.g. configured servers plus action rows).
	 */
	count?: string | false;
}

// Rendered chrome above and below the item rows (title, filter, hint) plus
// one slack row so the bottom-anchored overlay never claims the exact
// terminal height.
const MENU_RESERVED_ROWS = 4;
/** Breathing room inside every menu so rows don't touch the panel edge. */
const MENU_PADDING_X = 2;

/**
 * Default number of item rows a Menu (and every Picker wrapping it) shows
 * before it scrolls. Bounding the viewport keeps a long list — e.g. the
 * 53-skin theme menu — from covering the page while the title/filter chrome
 * stays on top and the hint stays pinned at the bottom. Call sites that want
 * a different height pass an explicit `visibleRows`; a menu that genuinely
 * needs the whole viewport opts out with `visibleRows: "full"`.
 */
export const DEFAULT_MENU_VISIBLE_ROWS = 12;

/**
 * Shared overlay geometry for menu/picker dialogs. Wider than the old
 * 68-column MCP panel and centered. Height stays 100% so the Menu's own live
 * row budget (which reserves the title/filter/hint chrome) keeps the close
 * controls visible even on a 9-row terminal.
 */
export const MENU_OVERLAY_OPTIONS: OverlayOptions = {
	width: 92,
	minWidth: 64,
	maxHeight: "100%",
	anchor: "center",
};

export class Menu implements Component {
	onSelect: ((item: SelectItem) => void) | undefined;
	onCancel: (() => void) | undefined;
	onSelectionChange: ((item: SelectItem) => void) | undefined;
	onConfirm: ((items: SelectItem[]) => void) | undefined;

	private readonly title: string;
	private readonly items: SelectItem[];
	private readonly hint: string;
	private visibleRows: number | "full";
	private readonly tui: TUI | undefined;
	private filter = "";
	private selectedValue: string | undefined;
	private readonly multiSelect: boolean;
	private readonly countOverride: string | false | undefined;
	private readonly checked = new Set<string>();

	constructor(title: string, items: SelectItem[], options: MenuOptions = {}) {
		this.title = title;
		this.items = items;
		this.multiSelect = options.multiSelect ?? false;
		this.countOverride = options.count;
		this.hint = options.hint ?? (this.multiSelect ? "↑↓ move · space check · enter review · esc cancel" : "enter select · esc back");
		this.visibleRows = options.visibleRows === undefined
			? DEFAULT_MENU_VISIBLE_ROWS
			: options.visibleRows === "full"
				? "full"
				: Math.max(1, options.visibleRows);
		this.tui = options.tui;
		const initial = options.initialValue === undefined
			? undefined
			: items.find((item) => item.value === options.initialValue);
		this.selectedValue = initial && !isSection(initial)
			? initial.value
			: items.find((item) => !isSection(item))?.value;
	}

	/** Currently applied filter text (for tests and budget restores). */
	getFilter(): string {
		return this.filter;
	}

	getSelectedItem(): SelectItem | null {
		return this.selectable().find((item) => item.value === this.selectedValue) ?? null;
	}

	/** Rows navigation can land on: filtered items minus section headers. */
	private selectable(): SelectItem[] {
		return this.filtered().filter((item) => !isSection(item));
	}

	/** Update the row budget cap (e.g. on resize), preserving the selection. */
	setVisibleRows(rows: number | "full"): void {
		this.visibleRows = rows === "full" ? "full" : Math.max(1, rows);
		this.clampSelection();
	}

	filtered(): SelectItem[] {
		const query = this.filter.toLowerCase();
		if (!query) return [...this.items];
		const matches = (item: SelectItem): boolean =>
			`${item.label ?? item.value} ${item.value} ${item.description ?? ""}`.toLowerCase().includes(query);
		// Keep each section header attached to the rows below it. A header is
		// shown when at least one of its rows matches; when the header itself
		// matches (e.g. searching a provider name), keep its whole group.
		const out: SelectItem[] = [];
		let header: SelectItem | undefined;
		let headerMatches = false;
		let rows: SelectItem[] = [];
		const flush = (): void => {
			const matchingRows = rows.filter(matches);
			if (header) {
				if (headerMatches || matchingRows.length > 0) {
					out.push(header);
					out.push(...(headerMatches ? rows : matchingRows));
				}
			} else {
				out.push(...matchingRows);
			}
			header = undefined;
			headerMatches = false;
			rows = [];
		};
		for (const item of this.items) {
			if (isSection(item)) {
				flush();
				header = item;
				headerMatches = matches(item);
			} else {
				rows.push(item);
			}
		}
		flush();
		return out;
	}

	private clampSelection(): void {
		const visible = this.selectable();
		if (!visible.some((item) => item.value === this.selectedValue)) {
			this.selectedValue = visible[0]?.value;
			const current = this.getSelectedItem();
			if (current) this.onSelectionChange?.(current);
		}
	}

	private select(value: string | undefined): void {
		if (value === this.selectedValue) return;
		this.selectedValue = value;
		const current = this.getSelectedItem();
		if (current) this.onSelectionChange?.(current);
	}

	private move(delta: number): void {
		const visible = this.selectable();
		if (visible.length === 0) return;
		const at = visible.findIndex((item) => item.value === this.selectedValue);
		const next = Math.max(0, Math.min(visible.length - 1, (at < 0 ? 0 : at) + delta));
		this.select(visible[next]!.value);
	}

	private jump(to: "start" | "end"): void {
		const visible = this.selectable();
		if (visible.length === 0) return;
		this.select((to === "start" ? visible[0] : visible.at(-1))!.value);
	}

	private toggle(value: string): void {
		if (this.checked.has(value)) this.checked.delete(value);
		else this.checked.add(value);
	}

	/** Effective row budget: the cap (explicit or default) bounded by the live viewport. */
	private rowBudget(): number {
		const cap = this.visibleRows;
		if (!this.tui) return cap === "full" ? Number.MAX_SAFE_INTEGER : cap;
		const frameRows = isOpaqueBackground() ? 0 : 2;
		const live = Math.max(1, (this.tui.terminal.rows ?? 24) - MENU_RESERVED_ROWS - frameRows);
		return cap === "full" ? live : Math.min(cap, live);
	}

	/** Sanitized title lines. Titles are untrusted (session titles, recall
	 * previews) and may carry embedded newlines, so the title occupies more
	 * than one physical row. */
	private titleLines(): string[] {
		return sanitizeDisplay(this.title).split("\n");
	}

	/**
	 * Raw physical rows for one filtered item, before padding/styling. This
	 * is the single physical-row→item map shared by layout (render),
	 * hit-testing (handleMouse) and viewport budgeting (visibleWindow): an
	 * embedded newline in a label or description is one more physical row
	 * here and everywhere. The `[x]`/`[ ]` and selection markers are fixed
	 * width, so spans never shift under selection or checks.
	 */
	private itemRows(item: SelectItem, content: number, selected: string | undefined): { rows: string[]; section: boolean } {
		if (isSection(item)) {
			return { rows: sanitizeDisplay(item.label ?? item.value).split("\n"), section: true };
		}
		const label = `${this.multiSelect ? (this.checked.has(item.value) ? "[x] " : "[ ] ") : ""}${sanitizeDisplay(item.label ?? item.value)}`;
		const head = item.value === selected
			? `${ICONS.selectedMarker} ${label}`
			: `  ${theme.text(label)}`;
		// Descriptions yield at narrow widths; primary labels carry actions.
		const room = Math.max(0, content - visibleWidth(head) - 2);
		const description = item.description && room > 4 ? truncateToWidth(sanitizeDisplay(item.description), room) : "";
		const tail = description ? `  ${item.value === selected ? description : theme.muted(description)}` : "";
		return { rows: `${head}${tail}`.split("\n"), section: false };
	}

	private visibleWindow(visible: SelectItem[], content: number): SelectItem[] {
		if (visible.length === 0) return [];
		// The budget counts physical rows, not items: a two-line entry
		// consumes two rows of the viewport. Measure rows lazily: with a
		// thousands-row menu, shaping every item's label/description just to
		// count spans costs far more than the visible window itself.
		const budget = this.rowBudget();
		const selected = this.selectedValue;
		const spanAt = (index: number): number => this.itemRows(visible[index]!, content, selected).rows.length;
		const at = Math.max(0, visible.findIndex(item => item.value === selected));
		// Center the selection by physical rows, then fill leftover budget.
		const before = Math.floor(Math.max(0, budget - spanAt(at)) / 2);
		let start = at;
		let rowsBefore = 0;
		while (start > 0) {
			const span = spanAt(start - 1);
			if (rowsBefore + span > before) break;
			rowsBefore += span;
			start--;
		}
		let end = at;
		let rows = 0;
		for (let i = start; i <= end; i++) rows += spanAt(i);
		while (end + 1 < visible.length) {
			const span = spanAt(end + 1);
			if (rows + span > budget) break;
			end++;
			rows += span;
		}
		while (start > 0) {
			const span = spanAt(start - 1);
			if (rows + span > budget) break;
			start--;
			rows += span;
		}
		return visible.slice(start, end + 1);
	}

	handleMouse(event: TuiMouseEvent): ReturnType<NonNullable<Component["handleMouse"]>> {
		if (event.type === "wheel") {
			const delta = event.wheelDelta ?? 0;
			if (!delta) return undefined;
			this.move(delta > 0 ? 1 : -1);
			return { handled: true, focus: true, render: true };
		}
		if (!this.multiSelect || event.button !== "left") return undefined;
		const framed = !isOpaqueBackground() && event.width >= 4;
		const content = Math.max(1, event.width - (framed ? 2 : 0));
		const pad = content >= 8 ? MENU_PADDING_X : content >= 4 ? 1 : 0;
		const inner = Math.max(1, content - pad * 2);
		const selected = this.selectedValue;
		const window = this.visibleWindow(this.filtered(), inner);
		// Item rows start after the top border (transparent frame), the
		// (possibly multi-line) title, and the filter row.
		let row = event.y - (framed ? 1 : 0) - this.titleLines().length - 1;
		if (row < 0) return undefined;
		for (const item of window) {
			const entry = this.itemRows(item, inner, selected);
			if (row < entry.rows.length) {
				if (entry.section) return undefined;
				if (event.type === "click") {
					this.select(item.value);
					this.toggle(item.value);
					return { handled: true, focus: true, render: true };
				}
				if (event.type === "press") return { handled: true, focus: true };
				return undefined;
			}
			row -= entry.rows.length;
		}
		return undefined;
	}

	handleInput(data: string): void {
		if (matchesKey(data, Key.escape) || matchesKey(data, Key.ctrl("c"))) {
			this.onCancel?.();
			return;
		}
		if (matchesKey(data, Key.enter)) {
			if (this.multiSelect) {
				if (this.checked.size) this.onConfirm?.(this.items.filter(item => this.checked.has(item.value)));
				return;
			}
			const item = this.getSelectedItem();
			if (item) this.onSelect?.(item);
			return;
		}
		if (this.multiSelect && data === " ") {
			const item = this.getSelectedItem();
			if (item) this.toggle(item.value);
			return;
		}
		if (matchesKey(data, Key.up)) {
			this.move(-1);
			return;
		}
		if (matchesKey(data, Key.down)) {
			this.move(1);
			return;
		}
		if (matchesKey(data, Key.home) || matchesKey(data, Key.pageUp)) {
			if (matchesKey(data, Key.pageUp)) this.move(-this.rowBudget());
			else this.jump("start");
			return;
		}
		if (matchesKey(data, Key.end) || matchesKey(data, Key.pageDown)) {
			if (matchesKey(data, Key.pageDown)) this.move(this.rowBudget());
			else this.jump("end");
			return;
		}
		if (matchesKey(data, Key.backspace)) {
			this.filter = this.filter.slice(0, -1);
			this.clampSelection();
			return;
		}
		// Printable filter input only: escape sequences and controls never
		// become a chat prompt or corrupt the buffer.
		if (data.includes("\x1b") || data.includes("\x9b")) return;
		if ([...data].some((ch) => {
			const code = ch.charCodeAt(0);
			return code < 32 || code === 0x7f || (code >= 0x80 && code <= 0x9f);
		})) {
			return;
		}
		if (!data) return;
		this.filter += data;
		this.clampSelection();
	}

	render(width: number): string[] {
		const total = Math.max(0, width);
		const framed = !isOpaqueBackground() && total >= 4;
		const content = Math.max(1, total - (framed ? 2 : 0));
		const pad = content >= 8 ? MENU_PADDING_X : content >= 4 ? 1 : 0;
		const inner = Math.max(1, content - pad * 2);
		const frame = (line: string): string => {
			const clipped = truncateToWidth(line, inner);
			const fill = Math.max(0, inner - visibleWidth(clipped));
			return `${" ".repeat(pad)}${clipped}${" ".repeat(fill)}${" ".repeat(pad)}`;
		};
		const visible = this.filtered();
		// The selected value is already the canonical selection; resolving it
		// through getSelectedItem() would re-filter the whole list on every
		// render for a value we already hold.
		const selected = this.selectedValue;
		// Section headers are chrome, not items: counts and navigation only
		// see selectable rows.
		const rows = visible.filter((item) => !isSection(item)).length;
		const totalItems = this.items.filter((item) => !isSection(item)).length;
		const count = this.countOverride === false
			? ""
			: theme.dim(this.countOverride ?? `(${rows}/${totalItems}${this.multiSelect ? ` · ${this.checked.size} checked` : ""})`);
		// Titles/labels/descriptions are untrusted (session titles, recall
		// previews, model IDs): sanitize first, then split embedded newlines
		// into physical rows so a payload cannot corrupt the viewport.
		const titleRows = this.titleLines();
		const out = titleRows
			.map((line, index) => frame(truncateToWidth(`${theme.accentBold(line)}${index === 0 && count ? ` ${count}` : ""}`, inner)));
		out.push(
			frame(truncateToWidth(
				this.filter
					? `${theme.secondary("Filter:")} ${theme.text(this.filter)}`
					: theme.dim("Type to filter"),
				inner,
			)),
		);
		if (visible.length === 0) {
			out.push(frame(truncateToWidth(theme.dim("(no matches — esc to go back)"), inner)));
		} else {
			// Live budget: follow the constructed cap and the viewport so the
			// selection and cancel hint stay visible on short windows.
			for (const item of this.visibleWindow(visible, inner)) {
				const entry = this.itemRows(item, inner, selected);
				if (entry.section) {
					const style = (item as MenuSectionItem).muted ? theme.dim : theme.secondary;
					for (const line of entry.rows) {
						out.push(frame(style(line)));
					}
					continue;
				}
				// Each embedded newline becomes its own physical row; the
				// selection bar spans every row of the selected entry.
				for (const row of entry.rows) {
					const full = frame(row);
					out.push(item.value === selected ? selectionBar(full, content) : full);
				}
			}
		}
		// The action hint keeps the full row: it is a footer, and truncating it
		// for decorative side padding would hide the escape/confirm affordance.
		// Indent it only when the complete hint still fits inside the padding.
		if (framed) {
			const hintPad = Math.max(1, Math.min(pad, content - 1));
			const hint = truncateToWidth(theme.dim(this.hint), Math.max(1, content - hintPad * 2));
			out.push(`${" ".repeat(hintPad)}${hint}`);
		} else {
			const hint = truncateToWidth(theme.dim(this.hint), content);
			out.push(
				visibleWidth(this.hint) + pad * 2 <= content
					? `${" ".repeat(pad)}${hint}`
					: hint,
			);
		}
		if (framed) {
			const border = theme.border;
			const padTo = (line: string): string => {
				const clipped = truncateToWidth(line, content);
				return `${clipped}${" ".repeat(Math.max(0, content - visibleWidth(clipped)))}`;
			};
			const rule = (left: string, right: string): string =>
				border(`${left}${"─".repeat(Math.max(0, total - 2))}${right}`);
			return [
				rule("╭", "╮"),
				...out.map((line) => `${border("│")}${padTo(line)}${border("│")}`),
				rule("╰", "╯"),
			];
		}
		return out.map((line) => surfaceLine(truncateToWidth(line, total), total, true));
	}

	invalidate(): void {}
}

