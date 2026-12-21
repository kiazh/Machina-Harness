// A live work index with a separate evidence view for the selected item.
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
import { selectionBar, theme } from "../theme.ts";
import { describeError, uiLog } from "../debug.ts";
import {
	acpUpdateLine,
	approvalSummary,
	buildFleetRows,
	fleetActionHints,
	fleetAllRows,
	fleetSourceErrors,
	fleetSummaryLines,
	formatElapsed,
	latestShipForWorktree,
	type FleetActionHandlers,
	type FleetActivityState,
	type FleetOverview,
	type FleetRow,
} from "../fleet.ts";
import {
	buildHarnessRows,
	type HarnessActionHandlers,
	type HarnessSnapshot,
} from "../harnesses.ts";
import { HarnessesPage } from "./HarnessesPage.ts";

const log = uiLog.scope("status");

export interface StatusRow {
	/** Stable identity so refresh does not lose selection/expansion. */
	id?: string;
	label: string;
	detail?: string;
	state?: string;
	/** ISO timestamp used for the updated column. */
	updatedAt?: string;
	/** Bounded local evidence shown under the selected row. */
	logs?: string[];
	/** Actual output when the retained log also contains setup and bookkeeping. */
	preview?: string[];
	/** Resident/child/archived session row: hidden unless the workers toggle is on. */
	worker?: boolean;
}

export interface StatusSnapshot {
	agents: StatusRow[];
	/** Recent persisted sessions (may include the current session). */
	sessions?: StatusRow[];
	shells: StatusRow[];
	tools: StatusRow[];
	mcp: StatusRow[];
	harnesses: StatusRow[];
	/** Human-gated self-improvement proposals (Activity > RSI). */
	rsi?: StatusRow[];
	/** Retained RSI revisions the user can roll back to. */
	versions?: StatusRow[];
	queued: number;
	approvals: number;
	updatedAt: string;
	error?: string;
	/** Control-fleet snapshot for the Activity Fleet section (live RPC state). */
	fleet?: FleetActivityState;
}

export type StatusFilter = "all" | "sessions" | "agents" | "shells" | "tools" | "mcp" | "harnesses" | "rsi" | "versions" | "fleet";

const FILTERS: ReadonlyArray<{ id: StatusFilter; label: string }> = [
	{ id: "all", label: "All" },
	{ id: "sessions", label: "Sessions" },
	{ id: "agents", label: "Agents" },
	{ id: "shells", label: "Shells" },
	{ id: "tools", label: "Tools" },
	{ id: "mcp", label: "MCP" },
	{ id: "harnesses", label: "Harnesses" },
	{ id: "rsi", label: "RSI" },
	{ id: "versions", label: "Versions" },
	{ id: "fleet", label: "Fleet" },
];

interface FleetPromptState {
	kind: "confirm" | "input";
	title: string;
	detail: string;
	value?: string;
	action: (value?: string) => Promise<string>;
}

interface ActivityEntry {
	key: string;
	row: StatusRow;
	section: string;
}

interface Hitbox {
	x: number;
	width: number;
	y: number;
	key?: string;
	filter?: StatusFilter;
	toggleWorkers?: boolean;
}

function stateStyle(state: string | undefined): (text: string) => string {
	const value = (state ?? "").toLowerCase();
	if (/(error|failed|denied|disconnected|offline)/.test(value)) return theme.error;
	if (/(pending|queued|paused|starting)/.test(value)) return theme.warning;
	if (/\b(running|connected|ok|ready|active|approved|live|passed)\b/.test(value) && !/\bnot\b/.test(value)) return theme.success;
	return theme.muted;
}

function between(left: string, right: string, width: number): string {
	const room = Math.max(0, width - visibleWidth(right) - 1);
	const first = truncateToWidth(left, room, "…");
	const gap = Math.max(0, room - visibleWidth(first));
	return `${first}${" ".repeat(gap)} ${truncateToWidth(right, width, "…")}`;
}

function lineText(text: string): string {
	return sanitizeDisplay(text).replace(/\s+/g, " ").trim();
}

function age(iso: string | undefined): string {
	if (!iso) return "";
	const then = new Date(iso).getTime();
	if (!Number.isFinite(then)) return "";
	const seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
	if (seconds < 60) return "now";
	if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
	if (seconds < 86_400) return `${Math.floor(seconds / 3600)}h ago`;
	return `${Math.floor(seconds / 86_400)}d ago`;
}

export class StatusPage implements Component {
	private readonly tui: TUI;
	private readonly snapshot: () => StatusSnapshot;
	private readonly onOpen?: (row: StatusRow, section: string | undefined) => boolean;
	private readonly fleetActions?: FleetActionHandlers;
	private readonly harnessSnapshot?: () => HarnessSnapshot;
	private readonly harnessActions?: HarnessActionHandlers;
	private readonly harnessesPanel?: HarnessesPage;
	private harnessPanelTop = 0;
	private fleetPrompt: FleetPromptState | undefined;
	private fleetFeedback: { text: string; tone: "success" | "error" | "info" } | undefined;
	private filter: StatusFilter = "all";
	/** Debug view: show Maki/worker/archived sessions as well as user chats. */
	private showWorkers = false;
	private viewportRows: number | undefined;
	private selectedKey: string | undefined;
	private logScroll = 0;
	private logPage = { size: 1, max: 0 };
	private readonly expanded = new Set<string>();
	private hitboxes: Hitbox[] = [];
	private wheelRegions: Array<{ x: number; width: number; y0: number; y1: number; kind: "list" | "detail" }> = [];

	constructor(
		tui: TUI,
		snapshot: () => StatusSnapshot,
		onOpen?: (row: StatusRow, section: string | undefined) => boolean,
		fleetActions?: FleetActionHandlers,
		harnessSnapshot?: () => HarnessSnapshot,
		harnessActions?: HarnessActionHandlers,
	) {
		this.tui = tui;
		this.snapshot = snapshot;
		this.onOpen = onOpen;
		this.fleetActions = fleetActions;
		this.harnessSnapshot = harnessSnapshot;
		this.harnessActions = harnessActions;
		if (harnessSnapshot && harnessActions) {
			this.harnessesPanel = new HarnessesPage(tui, harnessSnapshot, harnessActions);
		}
	}

	setViewportRows(rows: number): void {
		this.viewportRows = rows;
	}

	/** Preselect a filter programmatically (e.g. `/rsi` opening the RSI tab, `/fleet`). */
	setFilter(filter: StatusFilter): void {
		const changed = this.filter !== filter;
		this.filter = filter;
		this.selectedKey = undefined;
		this.fleetPrompt = undefined;
		this.harnessesPanel?.resetPrompt();
		this.logScroll = 0;
		this.selectFirst();
		if (changed && filter === "fleet") this.fleetActions?.refresh();
		if (changed && filter === "harnesses") this.harnessActions?.refresh();
		this.tui.requestRender();
	}

	/** Focus one harness in Activity › Harnesses once its live state loads. */
	preferHarness(key: string): void {
		this.harnessesPanel?.preferHarness(key);
	}

	/** Current filter id (tests/controllers may inspect without private access). */
	filterId(): StatusFilter {
		return this.filter;
	}

	dispose(): void {
		this.harnessesPanel?.dispose();
		this.invalidate();
	}

	invalidate(): void {
		this.hitboxes = [];
		this.wheelRegions = [];
		this.harnessesPanel?.invalidate();
	}

	handleInput(data: string): boolean {
		if (this.filter === "harnesses" && this.harnessesPanel?.promptActive()) {
			this.harnessesPanel.handleInput(data);
			return true;
		}
		if (this.filter === "fleet" && this.fleetPrompt) {
			this.handleFleetPromptInput(data);
			return true;
		}
		const shortcutIndex = data === "0" ? FILTERS.findIndex(entry => entry.id === "fleet") : /^[1-9]$/.test(data) ? Number(data) - 1 : -1;
		if (shortcutIndex >= 0) {
			const entry = FILTERS[shortcutIndex];
			if (entry) {
				this.setFilterId(entry.id);
				return true;
			}
		}
		if (data.toLowerCase() === "w" && this.filter !== "fleet" && !(this.filter === "harnesses" && this.harnessesPanel)) {
			this.toggleWorkers();
			return true;
		}
		if (matchesKey(data, Key.tab) || data === "\x1b[Z") {
			this.cycleFilter(data === "\x1b[Z" ? -1 : 1);
			return true;
		}
		if (this.filter === "fleet" && this.handleFleetInput(data)) return true;
		if (this.filter === "harnesses" && this.harnessesPanel) return this.harnessesPanel.handleInput(data);
		if (matchesKey(data, Key.pageUp) || matchesKey(data, Key.pageDown)) {
			if (this.scrollSelectedLogs(matchesKey(data, Key.pageUp) ? -1 : 1)) {
				this.tui.requestRender();
				return true;
			}
		}
		if (matchesKey(data, Key.up) || matchesKey(data, Key.down)
			|| matchesKey(data, Key.pageUp) || matchesKey(data, Key.pageDown)
			|| matchesKey(data, Key.home) || matchesKey(data, Key.end)) {
			this.moveSelection(data);
			return true;
		}
		if (matchesKey(data, Key.enter)) {
			if (!this.selectedKey) this.selectFirst();
			if (this.filter === "fleet") {
				this.toggleExpanded();
				return true;
			}
			const selected = this.rows().find(line => line.key === this.selectedKey);
			if (selected?.row && this.onOpen?.(selected.row, selected.section)) {
				this.tui.requestRender();
				return true;
			}
			if (this.selectedKey) {
				if (this.expanded.has(this.selectedKey)) this.expanded.delete(this.selectedKey);
				else this.expanded.add(this.selectedKey);
				this.logScroll = 0;
			}
			this.tui.requestRender();
			return true;
		}
		if (data === " ") {
			if (!this.selectedKey) this.selectFirst();
			else if (this.expanded.has(this.selectedKey)) this.expanded.delete(this.selectedKey);
			else this.expanded.add(this.selectedKey);
			this.logScroll = 0;
			this.tui.requestRender();
			return true;
		}
		return false;
	}

	private setFilterId(filter: StatusFilter): void {
		this.setFilter(filter);
	}

	private toggleExpanded(): void {
		if (!this.selectedKey) return;
		if (this.expanded.has(this.selectedKey)) this.expanded.delete(this.selectedKey);
		else this.expanded.add(this.selectedKey);
		this.tui.requestRender();
	}

	private routeHarnessMouse(event: TuiMouseEvent): { handled: boolean; focus?: boolean; render?: boolean } | undefined {
		if (!this.harnessesPanel) return undefined;
		const y = event.y - this.harnessPanelTop;
		if (y < 0) return undefined;
		return this.harnessesPanel.handleMouse({ ...event, y, screenY: event.screenY - this.harnessPanelTop } as TuiMouseEvent);
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; focus?: boolean; render?: boolean } | undefined {
		if (event.type === "wheel") {
			const delta = event.wheelDelta ?? 0;
			if (!delta) return undefined;
			if (this.filter === "harnesses" && this.harnessesPanel) return this.routeHarnessMouse(event);
			const region = this.wheelRegions.find(area =>
				event.x >= area.x && event.x < area.x + area.width && event.y >= area.y0 && event.y < area.y1);
			if (!region) return undefined;
			if (region.kind === "list") {
				this.moveSelection(delta > 0 ? "\x1b[B" : "\x1b[A");
				return { handled: true, render: true };
			}
			if (this.selectedKey && !this.expanded.has(this.selectedKey) && delta > 0) {
				this.expanded.add(this.selectedKey);
				this.logScroll = 0;
			} else if (this.scrollSelectedLogs(delta > 0 ? 1 : -1)) {
				// Paged the retained output.
			} else {
				return undefined;
			}
			this.tui.requestRender();
			return { handled: true, render: true };
		}
		if (event.type !== "click" || event.button !== "left") return undefined;
		const hit = this.hitboxes.find(candidate =>
			event.y === candidate.y && event.x >= candidate.x && event.x < candidate.x + candidate.width,
		);
		if (!hit) {
			if (this.filter === "harnesses" && this.harnessesPanel) return this.routeHarnessMouse(event);
			return undefined;
		}
		if (hit.toggleWorkers) {
			this.toggleWorkers();
			return { handled: true, focus: true, render: true };
		}
		if (hit.filter) {
			this.setFilterId(hit.filter);
			return { handled: true, focus: true, render: true };
		}
		if (hit.key) {
			if (this.selectedKey !== hit.key) {
				this.selectedKey = hit.key;
				this.logScroll = 0;
			}
			this.tui.requestRender();
			return { handled: true, focus: true, render: true };
		}
		return undefined;
	}

	render(width: number): string[] {
		const columns = Math.max(1, width);
		const rows = Math.max(1, this.viewportRows ?? this.tui.terminal.rows ?? 24);
		let lines: string[];
		try {
			lines = this.build(columns, rows);
		} catch (error) {
			log.error("render.failed", { error: describeError(error) });
			lines = [
				theme.error("Activity is unavailable."),
				theme.dim(` ${error instanceof Error ? error.message : String(error)}`),
			];
		}
		while (lines.length < rows) lines.push(" ".repeat(columns));
		return lines.slice(0, rows).map(line => truncateToWidth(line, columns, "", true));
	}

	private build(width: number, rows: number): string[] {
		const snap = this.snapshot();
		const out: string[] = [];
		const push = (line = ""): void => { out.push(line); };
		this.hitboxes = [];
		const workersLabel = this.showWorkers ? "Hide workers" : "Show workers";
		const header = `  Recent work  ·  w ${workersLabel}`;
		push(between(
			theme.bold(theme.text(header)),
			width >= 62 ? theme.muted(snap.updatedAt ? `Updated ${lineText(snap.updatedAt)}  ` : "Refreshing…  ") : "",
			width,
		));
		const filters = FILTERS.map((entry, index) => {
			const count = this.filterCount(snap, entry.id);
			const active = entry.id === this.filter;
			const short = width < 52 && rows < 14;
			const name = short && entry.label.length > 5 ? entry.label.slice(0, 4) : entry.label;
			const shortcut = entry.id === "fleet" ? 0 : index + 1;
			const label = `${shortcut} ${name}${width >= 65 && count ? ` ${count}` : ""}`;
			const plain = active ? `[${label}]` : ` ${label} `;
			return {
				entry,
				plain,
				text: active ? selectionBar(plain, visibleWidth(plain)) : theme.text(plain),
			};
		});
		const filterRows: Array<{
			text: string;
			pieces: Array<{ entry: StatusFilter; x: number; width: number }>;
			plainWidth: number;
		}> = [];
		for (const piece of filters) {
			const pieceWidth = visibleWidth(piece.plain);
			let row = filterRows.at(-1);
			const nextWidth = row ? row.plainWidth + 1 + pieceWidth : pieceWidth;
			if (!row || nextWidth > Math.max(1, width - 1)) {
				row = { text: "", pieces: [], plainWidth: 0 };
				filterRows.push(row);
			}
			const x = 1 + (row.pieces.length ? row.plainWidth + 1 : 0);
			row.text += `${row.pieces.length ? " " : ""}${piece.text}`;
			row.plainWidth += (row.pieces.length ? 1 : 0) + pieceWidth;
			row.pieces.push({ entry: piece.entry.id, x, width: pieceWidth });
		}
		this.hitboxes = [];
		this.wheelRegions = [];
		this.hitboxes.push({ x: 2, width: visibleWidth(header) - 2, y: 0, toggleWorkers: true });
		const filterTop = out.length;
		for (const [rowIndex, row] of filterRows.entries()) {
			push(truncateToWidth(` ${row.text}`, width, "…", true));
			for (const piece of row.pieces) {
				this.hitboxes.push({
					x: piece.x,
					width: piece.width,
					y: filterTop + rowIndex,
					filter: piece.entry,
				});
			}
		}
		if (this.filter === "fleet") return this.buildFleet(width, rows, snap, out, push);
		if (this.filter === "harnesses" && this.harnessesPanel) return this.buildHarnesses(width, rows, out);
		if (snap.error) {
			push(truncateToWidth(` ${theme.warning("!")} ${theme.warning(lineText(snap.error))}`, width, "…", true));
		}
		if (rows >= 12) push("");

		const bottom = Math.max(out.length, rows - 1);
		const bodyTop = out.length;
		const height = Math.max(1, bottom - out.length);
		const layout = inspectLayout(width, height);
		const entries = this.rows(snap);
		const selected = entries.find(item => item.key === this.selectedKey) ?? entries[0];
		if (this.selectedKey !== selected?.key) this.logScroll = 0;
		this.selectedKey = selected?.key;
		if (!selected) {
			push(`  ${theme.text(this.filter === "all" ? "No recent activity." : "No activity in this category.")}`);
			push(`  ${theme.dim(this.filter === "all" ? "New sessions, tools and shell work appear here." : "Press 1 to see all activity.")}`);
		} else {
			const index: Array<ActivityEntry | string> = [];
			for (const entry of entries) {
				const previous = index.at(-1);
				if (layout.split && (typeof previous === "string" || previous?.section !== entry.section)) index.push(entry.section);
				index.push(entry);
			}
			const start = selectionWindow(index.indexOf(selected), layout.listRows, index.length);
			const list = index.slice(start, start + layout.listRows);
			const gap = layout.split || height <= 5 ? 0 : 1;
			const detailHeight = Math.max(1, height - (layout.split ? 0 : list.length + gap));
			const detail = this.detail(selected, layout.detailWidth, detailHeight, !layout.split);
			const listRow = (offset: number, y: number): string => {
				const line = list[offset];
				if (!line) return "";
				if (typeof line === "string") return theme.bold(theme.text(` ${line}`));
				this.hitboxes.push({ x: layout.inset, width: layout.listWidth, y, key: line.key });
				const current = line === selected;
				const state = lineText(line.row.state ?? "");
				const label = between(`${current ? "❯" : " "} ${lineText(line.row.label)}`,
					current ? state : stateStyle(line.row.state)(state), layout.listWidth);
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
				for (let i = 0; i < height; i++) push(layout.combine(listRow(i, out.length), detail[i]));
			} else {
				for (let i = 0; i < list.length; i++) push(layout.combine(listRow(i, out.length)));
				if (gap) push("");
				for (const line of detail) if (out.length < bottom) push(layout.combine("", line));
			}
		}
		while (out.length < bottom) push("");
		const help = selected?.row.logs?.length ? "↑↓ Select   Space Output   PgUp/PgDn Read   w Workers" : "↑↓ Select   Enter Open   w Workers";
		push(`  ${theme.muted(`${help}   ? Keys`)}`);
		return out;
	}

	private detail(entry: ActivityEntry, width: number, height: number, stacked: boolean): string[] {
		const row = entry.row;
		const updated = age(row.updatedAt);
		const name = lineText(row.label);
		const titles = wrapDisplay(name, width).slice(0, height >= 8 ? 2 : 1);
		const lines = titles.map(title => theme.bold(theme.text(title)));
		if (height >= 3) {
			const state = stateStyle(row.state)(lineText(row.state ?? "unknown"));
			lines.push(`${stacked ? `${theme.muted(entry.section)} · ` : ""}${state}${updated ? theme.muted(` · ${updated}`) : ""}`);
		}
		if (row.detail && height >= 6) lines.push(theme.text(lineText(row.detail)));
		const logs = row.logs ?? [];
		if (!logs.length) {
			this.logPage = { size: 1, max: 0 };
			if (height >= 5) lines.push("", theme.muted("No additional details."));
			return lines;
		}
		const expanded = this.expanded.has(entry.key);
		const output = Boolean(row.preview) || entry.section === "Shells";
		const heading = output ? (expanded ? "Retained output" : "Output preview") : "Details";
		if (height - lines.length >= 5) lines.push("", theme.bold(theme.text(heading)));
		const source = !expanded && row.preview ? row.preview : logs;
		const capacity = Math.max(1, height - lines.length);
		const wrapped: string[] = [];
		for (const raw of source) {
			wrapped.push(...wrapDisplay(raw, width));
			if (!expanded && wrapped.length > Math.min(3, capacity)) break;
		}
		if (!wrapped.length) {
			lines.push(theme.muted("No output yet. Space shows details."));
			return lines;
		}
		const more = wrapped.length > Math.min(3, capacity) || Boolean(row.preview);
		const spaceForLogs = Math.max(1, capacity - Number(expanded ? wrapped.length > Math.min(40, capacity) : more));
		const size = expanded ? Math.min(40, spaceForLogs) : Math.min(3, spaceForLogs);
		const max = expanded ? Math.max(0, wrapped.length - size) : 0;
		const first = expanded ? Math.min(this.logScroll, max) : 0;
		this.logPage = { size, max };
		lines.push(...wrapped.slice(first, first + size).map(line => theme.text(line)));
		if (capacity > size && (expanded ? max > 0 : more)) lines.push(theme.muted(expanded
			? `${first + 1}–${Math.min(first + size, wrapped.length)} of ${wrapped.length} lines · PgUp/PgDn`
			: row.preview ? "Space shows full details" : "More lines · Space to expand"));
		return lines;
	}

	/** Selectable rows in reading order (shared by keys and the viewport). */
	private rows(snap = this.snapshot()): ActivityEntry[] {
		const groups = [
			["sessions", "Sessions", this.visibleSessions(snap)],
			["agents", "Agents", snap.agents],
			["shells", "Shells", snap.shells],
			["tools", "Tools", snap.tools],
			["mcp", "MCP", snap.mcp],
			["harnesses", "Harnesses", snap.harnesses],
			["rsi", "RSI", snap.rsi ?? []],
			["versions", "Versions", snap.versions ?? []],
		] as const;
		const entries: ActivityEntry[] = groups.flatMap(([filter, section, items]) => this.filter === "all" || this.filter === filter
			? items.map((row, i) => ({ key: row.id ?? `${filter}:${i}:${row.label}`, row, section }))
			: []);
		if (this.filter === "all" && (snap.queued || snap.approvals)) {
			entries.push({ key: "queue:summary", section: "Queue", row: {
				label: "queued guidance", state: "queued",
				logs: [`Queued guidance: ${snap.queued}`, `Pending approvals: ${snap.approvals}`],
			} });
		}
		return entries;
	}

	selectDefault(): void {
		const rows = this.rows();
		this.selectedKey = rows.find(line => line.key && !line.key.startsWith("queue:"))?.key
			?? rows.find(line => line.key)?.key;
		this.logScroll = 0;
		this.tui.requestRender();
	}

	private toggleWorkers(): void {
		this.showWorkers = !this.showWorkers;
		this.selectedKey = undefined;
		this.logScroll = 0;
		this.selectFirst();
		this.tui.requestRender();
	}

	/** Session rows after the default resident/worker/archived filter. */
	private visibleSessions(snap: StatusSnapshot): StatusRow[] {
		const sessions = snap.sessions ?? [];
		return this.showWorkers ? sessions : sessions.filter(row => !row.worker);
	}

	private selectFirst(): void {
		if (this.filter === "fleet") this.selectedKey = this.fleetRows()[0]?.key;
		else if (this.filter === "harnesses" && this.harnessesPanel) this.selectedKey = undefined;
		else this.selectedKey = this.rows().find(line => line.key)?.key;
		this.logScroll = 0;
	}

	private buildHarnesses(width: number, rows: number, out: string[]): string[] {
		const remaining = Math.max(1, rows - out.length);
		this.harnessPanelTop = out.length;
		const lines = this.harnessesPanel!.renderEmbedded(width, remaining);
		for (let index = 0; index < remaining; index++) out.push(lines[index] ?? "");
		return out.slice(0, rows);
	}

	private scrollSelectedLogs(direction: 1 | -1): boolean {
		const selected = this.rows().find(line => line.key === this.selectedKey);
		if (!selected?.row.logs?.length) return false;
		if (!this.expanded.has(selected.key)) {
			if (direction === 1) {
				this.expanded.add(selected.key);
				return true;
			}
			return false;
		}
		this.logScroll = Math.max(0, Math.min(this.logPage.max, this.logScroll + direction * this.logPage.size));
		return true;
	}

	private moveSelection(data: string): void {
		const keys = this.filter === "fleet"
			? this.fleetRows().map(row => row.key)
			: this.rows().flatMap(line => line.key ? [line.key] : []);
		if (!keys.length) return;
		const current = this.selectedKey ? keys.indexOf(this.selectedKey) : -1;
		let next = current;
		if (matchesKey(data, Key.up)) next -= 1;
		else if (matchesKey(data, Key.down)) next += 1;
		else if (matchesKey(data, Key.pageUp)) next -= 10;
		else if (matchesKey(data, Key.pageDown)) next += 10;
		else if (matchesKey(data, Key.home)) next = 0;
		else if (matchesKey(data, Key.end)) next = keys.length - 1;
		this.selectedKey = keys[Math.max(0, Math.min(keys.length - 1, next))];
		this.logScroll = 0;
		this.tui.requestRender();
	}

	private cycleFilter(direction: 1 | -1): void {
		const current = FILTERS.findIndex(entry => entry.id === this.filter);
		const next = (current + direction + FILTERS.length) % FILTERS.length;
		this.setFilterId(FILTERS[next]!.id);
	}


	// ─── Activity › Fleet section ──────────────────────────────────────────
	private fleetRows(): FleetRow[] {
		const data = this.snapshot().fleet?.data;
		return data ? fleetAllRows(data) : [];
	}

	private setFleetFeedback(text: string, tone: "success" | "error" | "info"): void {
		this.fleetFeedback = { text, tone };
		this.tui.requestRender();
	}

	private fleetTone(tone: "success" | "error" | "info"): (text: string) => string {
		if (tone === "success") return theme.success;
		if (tone === "error") return theme.error;
		return theme.info;
	}

	private runFleetAction(label: string, action: (() => Promise<string>) | undefined): void {
		if (!action) {
			this.setFleetFeedback(`${label} is unavailable in this host.`, "error");
			return;
		}
		this.setFleetFeedback(`${label}…`, "info");
		void action()
			.then(message => this.setFleetFeedback(message || `${label} complete.`, "success"))
			.catch(error => this.setFleetFeedback(
				`${label} failed: ${error instanceof Error ? error.message : String(error)}`,
				"error",
			));
	}

	private openFleetConfirm(title: string, detail: string, action: () => Promise<string>): void {
		this.fleetPrompt = { kind: "confirm", title, detail, action };
		this.tui.requestRender();
	}

	private openFleetInput(title: string, detail: string, action: (value?: string) => Promise<string>): void {
		this.fleetPrompt = { kind: "input", title, detail, value: "", action };
		this.tui.requestRender();
	}

	private handleFleetPromptInput(data: string): void {
		const prompt = this.fleetPrompt;
		if (!prompt) return;
		if (matchesKey(data, Key.escape)) {
			this.fleetPrompt = undefined;
			this.setFleetFeedback("Cancelled; nothing was sent.", "info");
			return;
		}
		if (prompt.kind === "confirm") {
			if (data === "y" || data === "Y") {
				this.fleetPrompt = undefined;
				this.runFleetAction(prompt.title, () => prompt.action());
				return;
			}
			if (data === "n" || data === "N") {
				this.fleetPrompt = undefined;
				this.setFleetFeedback("Cancelled; nothing was changed.", "info");
			}
			return;
		}
		if (matchesKey(data, Key.enter)) {
			const value = (prompt.value ?? "").trim();
			if (!value) {
				this.setFleetFeedback("Enter prompt text before sending (Esc cancels).", "error");
				return;
			}
			this.fleetPrompt = undefined;
			this.runFleetAction("Prompt", () => prompt.action(value));
			return;
		}
		if (matchesKey(data, Key.backspace) || matchesKey(data, Key.delete)) {
			prompt.value = (prompt.value ?? "").slice(0, -1);
			this.tui.requestRender();
			return;
		}
		const printable = Array.from(data)
			.filter(char => {
				const code = char.codePointAt(0) ?? 0;
				return code >= 0x20 && code !== 0x7f;
			})
			.join("");
		if (printable) {
			prompt.value = `${prompt.value ?? ""}${printable}`.slice(0, 20_000);
			this.tui.requestRender();
		}
	}

	private approvalConfirmDetail(approval: NonNullable<FleetRow["acp"]>["pendingApprovals"][number]): string {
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
		return bits.filter(Boolean).join(" · ");
	}

	private handleFleetInput(data: string): boolean {
		const actions = this.fleetActions;
		const state = this.snapshot().fleet;
		const overview = state?.data;
		if (!overview) {
			if (data === "r") {
				actions?.refresh();
				this.setFleetFeedback("Refreshing fleet…", "info");
				return true;
			}
			return false;
		}
		const rows = fleetAllRows(overview);
		const row = rows.find(item => item.key === this.selectedKey) ?? rows[0];
		if (!row) return false;
		if (data === "j" || data === "k") {
			this.moveSelection(data === "j" ? "\x1b[B" : "\x1b[A");
			return true;
		}
		if (data === "r") {
			actions?.refresh();
			this.setFleetFeedback("Refreshing fleet…", "info");
			return true;
		}
		const requireActions = (): boolean => {
			if (!actions) {
				this.setFleetFeedback("Fleet actions are unavailable in this host.", "error");
				return false;
			}
			return true;
		};
		if (data === "c" && row.kind === "harness") {
			const agent = row.agent?.name ?? row.harness?.key;
			const found = Boolean(row.agent?.found || row.harness?.installed);
			if (!agent) return true;
			if (!found) {
				this.setFleetFeedback(`${agent} is not installed or on PATH; install its ACP adapter first.`, "error");
				return true;
			}
			if (row.state === "connected") {
				this.setFleetFeedback(`${agent} already has a live ACP session.`, "info");
				return true;
			}
			if (!requireActions()) return true;
			this.openFleetConfirm(
				`Connect ${agent} over ACP?`,
				"Starts the external agent over stdio with a scrubbed environment (no Machina/provider secrets). " +
					"It runs under its own authority; mutating/executing permission requests create durable Machina approvals (mode ask).",
				() => actions!.connectAgent(agent),
			);
			return true;
		}
		if (row.kind === "acp" && row.acp) {
			const session = row.acp;
			const running = Boolean(session.promptState?.running);
			if (data === "p") {
				if (!requireActions()) return true;
				this.openFleetInput(
					running ? `Steer ${session.agent} (queued after current turn)` : `Prompt ${session.agent}`,
					"External ACP content is untrusted; Machina bridges permission requests through its broker and never auto-approves them.",
					value => actions!.prompt(session.id, value ?? ""),
				);
				return true;
			}
			if (data === "c") {
				if (!running) {
					this.setFleetFeedback("No live ACP turn to cancel; press p to prompt the agent.", "info");
					return true;
				}
				if (!requireActions()) return true;
				this.openFleetConfirm(
					`Cancel ${session.agent} turn?`,
					`Sends session/cancel to the external agent (${session.id}). Cancellation is best effort; partial effects may be uncertain.`,
					() => actions!.cancel(session.id),
				);
				return true;
			}
			if (data === "a" || data === "d") {
				const approval = session.pendingApprovals[0];
				if (!approval) {
					this.setFleetFeedback("No pending permission request for this ACP session.", "info");
					return true;
				}
				if (!requireActions()) return true;
				const machinaSessionId = approval.sessionId || session.machinaSessionId || "";
				if (!machinaSessionId) {
					this.setFleetFeedback("Approval has no bound Machina session; refusing.", "error");
					return true;
				}
				const verdict = data === "a" ? "approved" : "denied";
				this.openFleetConfirm(
					data === "a" ? "Approve exact external action?" : "Deny external action?",
					this.approvalConfirmDetail(approval),
					() => actions!.resolveApproval(machinaSessionId, approval.requestId, verdict),
				);
				return true;
			}
			if (data === "x") {
				if (!requireActions()) return true;
				this.openFleetConfirm(
					`Disconnect ${session.agent}?`,
					`Closes ACP session ${session.id}, cancels live turns, and terminates the external process (stdin close → terminate → kill).`,
					() => actions!.closeSession(session.id),
				);
				return true;
			}
		}
		if ((row.kind === "worktree" && row.worktree) || (row.kind === "ship" && row.ship)) {
			const worktree = row.worktree;
			const ship = row.kind === "ship" ? row.ship : (worktree ? latestShipForWorktree(overview, worktree.id) : undefined);
			const planned = ship?.status === "planned";
			if (data === "s" && row.kind === "worktree" && worktree) {
				if (!requireActions()) return true;
				this.runFleetAction("Planning ship", () => actions!.planShip(worktree.id, "commit", worktree.branch));
				return true;
			}
			if (data === "P" && row.kind === "worktree" && worktree) {
				if (!requireActions()) return true;
				this.runFleetAction("Planning PR ship", () => actions!.planShip(worktree.id, "pr", worktree.branch));
				return true;
			}
			if (data === "x") {
				if (!planned || !ship) {
					this.setFleetFeedback("Create a ship plan first (s commit, P draft PR), then confirm execution.", "info");
					return true;
				}
				if (!requireActions()) return true;
				const actionsBits = ship.plan?.actions ?? {};
				const review = ship.plan?.review?.total ?? 0;
				const checks = (ship.plan?.checks ?? []).map(check => check.name).join(", ") || "none";
				this.openFleetConfirm(
					`Execute ship ${ship.id.slice(0, 8)}?`,
					`Branch ${ship.branch} → ${ship.baseBranch || "base"} · digest ${ship.digest} · ` +
						`actions commit=${Boolean(actionsBits.commit)} push=${Boolean(actionsBits.push)} pr=${Boolean(actionsBits.pr)} · ` +
						`review ${review} finding(s) · checks: ${checks}. ` +
						"Fixed argv git/gh run only after this explicit confirmation; failures stop before later steps.",
					() => actions!.executeShip(ship.id, ship.digest),
				);
				return true;
			}
			if (data === "b") {
				if (!planned || !ship) {
					this.setFleetFeedback("No planned ship to abort.", "info");
					return true;
				}
				if (!requireActions()) return true;
				this.openFleetConfirm(
					`Abort planned ship ${ship.id.slice(0, 8)}?`,
					"Nothing has executed yet; the plan is marked aborted and requires a new plan.",
					() => actions!.abortShip(ship.id),
				);
				return true;
			}
			if (data === "d" && row.kind === "worktree" && worktree) {
				if (!requireActions()) return true;
				this.openFleetConfirm(
					`Discard worktree ${worktree.branch}?`,
					`Removes ${worktree.path || "the worktree"} (${worktree.status}, ${worktree.changedFiles.length} changed file(s), ` +
						`ahead ${worktree.aheadCommits}/behind ${worktree.behindCommits}). Uncommitted changes are lost.`,
					() => actions!.cleanupWorktree(worktree.id),
				);
				return true;
			}
		}
		if (row.kind === "trigger" && row.trigger) {
			if (data === "t") {
				if (!requireActions()) return true;
				const trigger = row.trigger;
				const next = !trigger.enabled;
				this.openFleetConfirm(
					`${next ? "Resume" : "Pause"} trigger ${trigger.name}?`,
					next
						? "Resumed triggers accept signed deliveries again (approval-paused by default)."
						: "Paused triggers reject deliveries until resumed; pending deliveries still require a decision.",
					() => actions!.setTrigger(trigger.id, next),
				);
				return true;
			}
		}
		if (row.kind === "delivery" && row.delivery) {
			const delivery = row.delivery;
			if (data === "a" || data === "x") {
				if (delivery.status !== "pending_approval") {
					this.setFleetFeedback(`Delivery is ${delivery.status}; no decision needed.`, "info");
					return true;
				}
				if (!requireActions()) return true;
				this.openFleetConfirm(
					data === "a" ? "Approve trigger delivery?" : "Reject trigger delivery?",
					`Trigger ${delivery.triggerName || delivery.triggerId} · event ${delivery.eventType || "event"} · ` +
						`key ${delivery.deliveryKey} · ${data === "a" ? "maps to a durable ask-capped turn on the trigger session." : "no turn is created."}`,
					() => data === "a" ? actions!.approveDelivery(delivery.id) : actions!.rejectDelivery(delivery.id),
				);
				return true;
			}
		}
		return false;
	}

	private buildFleet(
		width: number,
		rows: number,
		snap: StatusSnapshot,
		out: string[],
		push: (line?: string) => void,
	): string[] {
		const state = snap.fleet;
		const data = state?.data;
		const groups = data ? buildFleetRows(data) : [];
		const allRows = groups.flatMap(group => group.rows);
		const selectedRow = allRows.find(row => row.key === this.selectedKey) ?? allRows[0];
		if (selectedRow && this.selectedKey !== selectedRow.key) this.selectedKey = selectedRow.key;
		if (snap.error) {
			push(truncateToWidth(` ${theme.warning("!")} ${theme.warning(lineText(snap.error))}`, width, "…", true));
		}
		if (data) {
			for (const line of fleetSummaryLines(data)) {
				push(truncateToWidth(` ${theme.accent("◆")} ${theme.text(lineText(line))}`, width, "…", true));
			}
			const errors = fleetSourceErrors(data);
			if (errors.length) {
				const wrapped = wrapDisplay(`Sources degraded — ${errors.join(" · ")}`, Math.max(8, width - 3));
				for (const line of wrapped.slice(0, 2)) {
					push(truncateToWidth(` ${theme.warning("!")} ${theme.warning(line)}`, width, "…", true));
				}
			}
		} else if (state?.loading) {
			push(truncateToWidth(`  ${theme.muted("Loading fleet status…")}`, width, "…", true));
		}
		if (state?.error) {
			const label = data ? "stale" : "offline";
			push(truncateToWidth(
				` ${theme.warning("!")} ${theme.warning(lineText(`Fleet ${label}: ${state.error}`))}`,
				width, "…", true,
			));
		} else if (state?.stale && data) {
			push(truncateToWidth(`  ${theme.muted("Showing the last fleet snapshot (stale).")}`, width, "…", true));
		}
		if (this.fleetFeedback) {
			const tone = this.fleetTone(this.fleetFeedback.tone);
			push(truncateToWidth(` ${tone("•")} ${tone(lineText(this.fleetFeedback.text))}`, width, "…", true));
		}
		if (this.fleetPrompt) {
			const prompt = this.fleetPrompt;
			const isConfirm = prompt.kind === "confirm";
			push(truncateToWidth(`  ${theme.warning(`${isConfirm ? "Confirm" : "Input"}: ${lineText(prompt.title)}`)}`, width, "…", true));
			push(truncateToWidth(
				`  ${theme.muted(isConfirm ? "Press y to confirm · n or Esc to cancel" : "Type the prompt · Enter send · Esc cancel")}`,
				width, "…", true,
			));
		}
		if (rows >= 14) push("");
		const bottom = Math.max(out.length, rows - 1);
		if (!data || !selectedRow) {
			const emptyLine = state?.error
				? "Fleet is offline; check the gateway connection and press r to retry."
				: state?.loading
					? "Waiting for fleet.overview…"
					: "No fleet state yet. Press r to refresh.";
			push(truncateToWidth(`  ${theme.text(emptyLine)}`, width, "…", true));
			while (out.length < bottom) push("");
			push(truncateToWidth(`  ${theme.muted("0 Fleet  Tab Filters  r Refresh  Esc Chat  ? Keys")}`, width, "…", true));
			return out;
		}
		const bodyTop = out.length;
		const height = Math.max(1, bottom - out.length);
		const layout = inspectLayout(width, height);
		const entries: Array<{ section?: string; row?: FleetRow }> = [];
		for (const group of groups) {
			entries.push({ section: group.label });
			for (const row of group.rows) entries.push({ row });
		}
		const selectedIndex = Math.max(0, entries.findIndex(entry => entry.row?.key === selectedRow.key));
		const start = selectionWindow(selectedIndex, layout.listRows, entries.length);
		const list = entries.slice(start, start + layout.listRows);
		const gap = layout.split || height <= 5 ? 0 : 1;
		const detailHeight = Math.max(1, height - (layout.split ? 0 : list.length + gap));
		const detail = this.fleetDetail(selectedRow, data, layout.detailWidth, detailHeight);
		const listRow = (offset: number, y: number): string => {
			const item = list[offset];
			if (!item) return "";
			if (item.section) return theme.bold(theme.text(truncateToWidth(` ${lineText(item.section)}`, layout.listWidth, "…")));
			const row = item.row!;
			this.hitboxes.push({ x: layout.inset, width: layout.listWidth, y, key: row.key });
			const current = row === selectedRow;
			const stateText = `${row.badge ? `${row.badge} · ` : ""}${lineText(row.state)}`;
			const label = between(
				`${current ? "❯" : " "} ${lineText(row.label)}`,
				current ? stateText : stateStyle(row.badge ? "pending" : row.state)(stateText),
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
			for (let i = 0; i < height; i++) push(layout.combine(listRow(i, out.length), detail[i]));
		} else {
			for (let i = 0; i < list.length; i++) push(layout.combine(listRow(i, out.length)));
			if (gap) push("");
			for (const line of detail) if (out.length < bottom) push(layout.combine("", line));
		}
		while (out.length < bottom) push("");
		const hints = fleetActionHints(selectedRow, data);
		const hintText = hints.length ? `  ${hints.join(" ")}` : "";
		const footer = `↑↓ Select  Tab Filters  0 Fleet  r Refresh  Enter Details${hintText}  ? Keys`;
		push(truncateToWidth(`  ${theme.muted(footer)}`, width, "…", true));
		return out;
	}

	private fleetDetail(row: FleetRow, data: FleetOverview, width: number, height: number): string[] {
		const lines: string[] = [];
		const wrap = Math.max(4, width);
		const pushWrapped = (text: string, tone?: (value: string) => string, limit = 999): void => {
			if (lines.length >= limit) return;
			for (const piece of wrapDisplay(sanitizeDisplay(text), wrap)) {
				if (lines.length >= height) return;
				lines.push(tone ? tone(piece) : theme.text(piece));
			}
		};
		const blank = (): void => { if (lines.length < height) lines.push(""); };
		if (this.fleetPrompt) {
			pushWrapped(this.fleetPrompt.title, theme.warning);
			pushWrapped(this.fleetPrompt.detail);
			if (this.fleetPrompt.kind === "input") {
				pushWrapped(`Prompt: ${sanitizeDisplay(this.fleetPrompt.value ?? "") || "…"}`, theme.text);
			}
			blank();
		}
		pushWrapped(row.label, theme.bold);
		pushWrapped(`${row.state} · Activity › Fleet · live control-plane state`, stateStyle(row.state));
		blank();
		if (row.kind === "harness") {
			const agent = row.agent;
			const interop = row.harness ?? data.harnesses.find(item => item.key === agent?.name);
			pushWrapped(`Source: ACP discovery${interop ? " + interop harness cache" : ""}`);
			pushWrapped(`Vendor: ${agent?.vendor || "—"}`);
			pushWrapped(`Configured: ${agent?.configured ? "yes" : "no"} · Installed: ${agent?.found ? (agent.installedPath || "yes") : "no"}`);
			if (interop) {
				pushWrapped(
					`Interop: ${interop.installed ? `installed${interop.version ? ` v${interop.version}` : ""}` : "not installed"}` +
					` · ${interop.running ? "running" : "not running"}` +
					` · ${interop.registered ? `registered${interop.scope ? ` (${interop.scope})` : ""}` : "not registered"}`,
				);
			}
			const live = data.acpSessions.filter(session => session.agent === agent?.name || session.agent === interop?.key);
			pushWrapped(`Live ACP sessions: ${live.length}${live.length ? ` (${live.map(session => `${session.state}${session.processAlive ? "" : " · stopped"}`).join(", ")})` : ""}`);
			if (!(agent?.found || interop?.installed)) {
				pushWrapped("Not installed or not on PATH. Install the ACP adapter or add a name+command entry under `acp_agents` config.", theme.warning);
			} else if (row.state !== "connected") {
				pushWrapped("Press c to connect over ACP. The external agent keeps its own runtime/authority; Machina passes no provider secrets and never auto-approves mutating requests.", theme.muted);
			} else {
				pushWrapped("Connected — select its live ACP session row to prompt, steer, approve/deny, cancel, or disconnect.");
			}
		} else if (row.kind === "acp" && row.acp) {
			const session = row.acp;
			const prompt = session.promptState;
			const running = Boolean(prompt?.running);
			const elapsed = running ? formatElapsed(prompt.startedAt) : "";
			pushWrapped(`Source: live external ACP client session · untrusted updates · honest external authority`);
			pushWrapped(
				`Agent: ${session.agentInfo?.name || session.agent}${session.agentInfo?.version ? ` v${session.agentInfo.version}` : ""}` +
				` · vendor ${session.vendor || "—"} · permission mode ${session.permissionMode || "ask"}`,
			);
			pushWrapped(
				`Process: ${session.processAlive ? `alive pid ${session.processId ?? "?"}` : "not running"}` +
				` · ACP sessions ${session.sessions.join(", ") || "—"} · Machina ${session.machinaSessionId || "—"} · turn ${session.turnId || "—"}`,
			);
			pushWrapped(`CWD: ${session.cwd} · branch/worktree ${session.branch || session.worktreeBranch || "—"}${session.worktreeId ? ` (${session.worktreeId.slice(0, 8)})` : ""}`);
			pushWrapped(
				`Prompt: ${running ? `running ${elapsed}` : prompt?.stopReason ? `last ${prompt.stopReason}` : "idle"}` +
				`${prompt?.timedOut ? " (timed out)" : ""}${prompt?.backpressureDropped ? ` · ${prompt.backpressureDropped} update(s) dropped` : ""}` +
				`${prompt?.pendingSteer ? " · steer queued" : ""}${prompt?.error ? ` · error ${prompt.error}` : ""}`,
				running ? theme.warning : undefined,
			);
			if (prompt?.text) pushWrapped(`Last answer preview: ${prompt.text.slice(0, 260)}`);
			if (session.stats && Object.keys(session.stats).length) {
				pushWrapped(`Stats: updates ${session.stats.updatesReceived ?? 0} · dropped ${session.stats.updatesDropped ?? 0} · permissions ${session.stats.permissionRequests ?? 0} · prompts ${session.stats.prompts ?? 0} · cancels ${session.stats.cancels ?? 0}`, theme.dim);
			}
			pushWrapped(`Pending approvals: ${session.pendingApprovals.length}`, session.pendingApprovals.length ? theme.warning : theme.muted);
			for (const approval of session.pendingApprovals.slice(0, 3)) {
				pushWrapped(`Exact action: ${approvalSummary(approval)}`, theme.warning);
				pushWrapped(`  cwd: ${approval.cwd || "—"} · argv: ${JSON.stringify(approval.argv ?? [])}${approval.shell ? ` · shell: ${approval.shell}` : ""}`);
				pushWrapped(`  digest: ${approval.digest || approval.contentDigest || "—"} · one-shot, broker-bound · press a approve / d deny`);
				if (approval.contentPreview) pushWrapped(`  preview: ${approval.contentPreview.slice(0, 200)}`, theme.dim);
			}
			if (session.pendingApprovals.length > 3) pushWrapped(`…and ${session.pendingApprovals.length - 3} more pending approval(s).`, theme.dim);
			pushWrapped(`Streamed updates / history (external · untrusted):`, theme.bold);
			const expanded = this.selectedKey ? this.expanded.has(this.selectedKey) : false;
			const history = [...session.historyTail];
			const limit = expanded ? 40 : 8;
			for (const event of history.slice(-limit)) pushWrapped(`  ${acpUpdateLine(event)}`);
			if (!history.length) pushWrapped("  No updates yet. Press p to prompt the agent.", theme.muted);
			if (history.length > limit) pushWrapped(`  Enter expands the bounded history preview.`, theme.dim);
		} else if (row.kind === "worktree" && row.worktree) {
			const wt = row.worktree;
			const ship = latestShipForWorktree(data, wt.id);
			pushWrapped(`Source: delegation_worktrees + live git inspection${wt.live === false ? " (not live)" : ""}`);
			pushWrapped(`Parent session: ${wt.parentSessionId || "—"}${wt.parentTitle ? ` · ${wt.parentTitle}` : ""} · worker ${wt.sessionId || "—"}`);
			pushWrapped(`Status: ${wt.status} · ${wt.dirty ? "dirty" : "clean"} · ahead ${wt.aheadCommits} · behind ${wt.behindCommits}${wt.unmerged ? " · UNMERGED" : ""}${wt.liveError ? ` · live error ${wt.liveError}` : ""}`, stateStyle(wt.status));
			pushWrapped(`Branch: ${wt.branch} · base ${wt.baseCommit.slice(0, 10)} · head ${wt.headCommit.slice(0, 10)} · submodules ${wt.submoduleCount}`);
			pushWrapped(`Repo: ${wt.repoRoot} · path: ${wt.path || "—"}`);
			if (wt.error) pushWrapped(`Error: ${wt.error}`, theme.error);
			pushWrapped(`Changed files (${wt.changedFiles.length}): ${wt.changedFiles.slice(0, 8).join(", ") || "none"}${wt.changedFiles.length > 8 ? " …" : ""}`);
			if (wt.diffStat) {
				pushWrapped("Diff stat:", theme.bold);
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
			pushWrapped(`Source: ship_runs · digest ${ship.digest}`);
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
			pushWrapped(`Source: event_triggers · ${trigger.enabled ? "enabled" : "paused"}`);
			pushWrapped(`Kind: ${trigger.kind} · require approval: ${trigger.requireApproval ? "yes (default pause)" : "no (auto-queue)"} · session: ${trigger.sessionId || "—"}`);
			pushWrapped(`Verification secret env: ${trigger.secretEnv} (name only; value never shown or stored)`);
			pushWrapped(`Allowed events: ${trigger.allowedEvents.join(", ") || "any known event"} · rate ${trigger.rateLimitPerMinute}/min · payload ≤ ${trigger.maxPayloadBytes} bytes`);
			pushWrapped(`Pending deliveries: ${trigger.pendingDeliveries ?? 0}`);
			const last = trigger.lastDelivery;
			if (last) pushWrapped(`Last delivery: ${last.id.slice(0, 8)} [${last.status}] · ${last.eventType || "event"} · ${last.createdAt || ""}`);
			pushWrapped("Transport: signed webhook / GitHub HMAC / MCP push endpoints; secrets fail closed when missing or rotated.", theme.dim);
		} else if (row.kind === "delivery" && row.delivery) {
			const delivery = row.delivery;
			pushWrapped(`Source: trigger_deliveries · ${delivery.status}`);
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
			pushWrapped(`Source: team_members (authorized membership view)`);
			pushWrapped(`Team: ${team.name} · slug ${team.slug} · your role ${team.role || "member"}`);
			pushWrapped(`Mode: ${data.settings.teamMode ? "team" : "single-operator"} · principal ${data.team.principal} (${data.team.method})`);
			pushWrapped("Members:", theme.bold);
			for (const member of (team.members ?? []).slice(0, 12)) {
				pushWrapped(`  ${member.principal} · ${member.role}${member.displayName ? ` · ${member.displayName}` : ""}${member.email ? ` · ${member.email}` : ""}`);
			}
			pushWrapped("Role rules: only owners assign admin/owner; last owner cannot be removed or demoted; self role changes are refused; session ACL grants require manage access.", theme.dim);
		} else if (row.kind === "team-summary") {
			pushWrapped(`Source: team identity (${data.team.available ? "live" : "unavailable"})`);
			pushWrapped(`Principal: ${data.team.principal} (${data.team.method}) · mode: ${data.team.teamMode ? "team" : "single-operator"}`);
			pushWrapped(data.team.available
				? (data.team.teams.length
					? "Teams: see team rows above."
					: "No team memberships for this principal. Single-operator mode keeps historical API-key/OIDC compatibility.")
				: "Team store unavailable (database offline); single-operator API-key access is unchanged.");
			pushWrapped("Manage locally: `machina team --help` or /api/v1/teams (operator credential required).", theme.dim);
		}
		const hints = fleetActionHints(row, data);
		if (hints.length) {
			blank();
			pushWrapped(`Actions: ${hints.join("  ")}`, theme.accent);
		}
		return lines.slice(0, height);
	}

	private filterCount(snap: StatusSnapshot, filter: StatusFilter): number {
		switch (filter) {
			case "sessions": return this.visibleSessions(snap).length;
			case "agents": return snap.agents.length;
			case "shells": return snap.shells.length;
			case "tools": return snap.tools.length;
			case "mcp": return snap.mcp.length;
			case "harnesses": return this.harnessFilterCount(snap);
			case "rsi": return (snap.rsi ?? []).length;
			case "versions": return (snap.versions ?? []).length;
			case "fleet": return snap.fleet?.data ? fleetAllRows(snap.fleet.data).length : 0;
			case "all": return this.visibleSessions(snap).length + snap.agents.length + snap.shells.length + snap.tools.length + snap.mcp.length + snap.harnesses.length + (snap.rsi ?? []).length + (snap.versions ?? []).length;
		}
	}

	private harnessFilterCount(snap: StatusSnapshot): number {
		if (this.harnessSnapshot && this.harnessesPanel) {
			const live = this.harnessSnapshot();
			if (live.interop || live.fleet || live.jobs.length > 0) return buildHarnessRows(live).length;
		}
		return snap.harnesses.length;
	}
}
