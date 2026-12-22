// `/memory` interactive menu: list/edit/add/forget, learned notes, pending
// approvals, clickable rows/footer, and live host opening.
import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, visibleWidth, type TUI, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { MemoryPage, type MemoryPageCallbacks } from "../src/components/MemoryPage.ts";
import { memoryCommand } from "../src/features/memory.ts";
import type { FeatureHost } from "../src/features/types.ts";
import type { MemoryInfo } from "../src/protocol.ts";

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

const MEMORIES: MemoryInfo[] = [
	{
		id: "aaaa1111-2222-3333-4444-555555555555",
		content: "Prefer concise answers with concrete evidence.",
		category: "preference",
		importance: 0.8,
		accessCount: 3,
		createdAt: "2026-12-20T12:00:00Z",
		sessionId: null,
	},
	{
		id: "bbbb2222-3333-4444-5555-666666666666",
		content: "Deployment targets PostgreSQL 16 on loopback.",
		category: "fact",
		importance: 0.7,
		accessCount: 0,
		createdAt: "2026-12-21T12:00:00Z",
		sessionId: null,
	},
];

function makePage() {
	const calls: string[] = [];
	const callbacks: MemoryPageCallbacks = {
		onClose: () => { calls.push("close"); },
		onTab: (tab) => { calls.push(`tab:${tab}`); },
		onRefresh: () => { calls.push("refresh"); },
		onPrimary: () => { calls.push("primary"); },
		onAdd: () => { calls.push("add"); },
		onEdit: () => { calls.push("edit"); },
		onDelete: () => { calls.push("delete"); },
		onSearch: () => { calls.push("search"); },
		onCategory: () => { calls.push("category"); },
		onClearSearch: () => { calls.push("clear"); },
	};
	let renders = 0;
	const tui = {
		terminal: { columns: 100, rows: 30 },
		requestRender: () => { renders += 1; },
	} as unknown as TUI;
	const page = new MemoryPage(tui, callbacks);
	page.update({
		memories: MEMORIES,
		total: 2,
		learned: [{ key: "lesson:avoid.terminal.coding", kind: "lesson", name: "avoid.terminal.coding", content: "Check permissions before mkdir." }],
		pending: [{
			id: "cccc3333-4444-5555-6666-777777777777",
			content: "Staged fact waiting for approval.",
			category: "fact",
			importance: 0.5,
			redactions: [],
			status: "pending",
			createdAt: null,
		}],
		stats: { pending: 1, approved: 2, rejected: 0, total: 3 },
		rsi: { enabled: true, revision: 4 },
		loading: false,
	});
	const lines = (width = 100, rows = 30) => {
		(tui.terminal as { columns: number; rows: number }).columns = width;
		(tui.terminal as { columns: number; rows: number }).rows = rows;
		return page.render(width).map((line) => stripTerminalSequences(line));
	};
	const text = (width = 100, rows = 30) => lines(width, rows).join("\n");
	return { page, calls, lines, text, renders: () => renders };
}

const click = (x: number, y: number, width = 100, height = 30) => ({
	type: "click",
	button: "left",
	x,
	y,
	screenX: x,
	screenY: y,
	width,
	height,
	shift: false,
	alt: false,
	ctrl: false,
}) as unknown as TuiMouseEvent;

test("Memory menu lists stored memories, learned notes and pending counts", () => {
	const view = makePage();
	const screen = view.text();
	assert.match(screen, /Memory · 2 stored · 1 pending · 1 learned · RSI rev 4/);
	assert.match(screen, /\[1 Memories\]|1 Memories/);
	assert.match(screen, /2 Learned/);
	assert.match(screen, /3 Pending/);
	assert.match(screen, /❯ \[preference\] 0\.80 · aaaa1111/);
	assert.match(screen, /Prefer concise answers with concrete evidence\./);
	assert.match(screen, /fact\] 0\.70 · bbbb2222/);
	assert.match(screen, /\[Enter Actions\] \[a Add\] \[e Edit\] \[d Forget\]/);
	const rendered = view.lines(80, 24);
	assert.equal(rendered.length, 24);
	for (const line of rendered) assert.ok(visibleWidth(line) <= 80);
});

test("Memory menu keyboard and mouse actions stay wired", () => {
	const view = makePage();
	view.page.handleInput("j");
	assert.match(view.text(), /❯ \[fact\] 0\.70 · bbbb2222/);
	view.page.handleInput("k");
	assert.match(view.text(), /❯ \[preference\] 0\.80 · aaaa1111/);
	view.page.handleInput("\r");
	view.page.handleInput("e");
	view.page.handleInput("a");
	view.page.handleInput("d");
	view.page.handleInput("s");
	view.page.handleInput("f");
	view.page.handleInput("x");
	view.page.handleInput("r");
	assert.deepEqual(view.calls, ["primary", "edit", "add", "delete", "search", "category", "clear", "refresh"]);

	// Click a row to select; clicking the selected row opens its action menu.
	const lines = view.lines();
	const secondY = lines.findIndex((line) => line.includes("bbbb2222"));
	assert.ok(secondY > 0);
	view.page.handleMouse(click(4, secondY));
	assert.match(view.text(), /❯ \[fact\] 0\.70 · bbbb2222/);
	assert.equal(view.calls.at(-1), "refresh");
	view.page.handleMouse(click(4, secondY));
	assert.equal(view.calls.at(-1), "primary");

	// Footer buttons are clickable.
	const footerY = lines.findIndex((line) => line.includes("[Esc Close]"));
	const addX = lines[footerY]!.indexOf("[a Add]") + 2;
	view.page.handleMouse(click(addX, footerY));
	assert.equal(view.calls.at(-1), "add");
});

test("Memory menu switches to learned and pending views and edits their entries", () => {
	const view = makePage();
	view.page.handleInput("2");
	assert.match(view.text(), /lesson · lesson:avoid\.terminal\.coding/);
	assert.match(view.text(), /Always in context/);
	assert.match(view.text(), /\[Enter Edit\/Delete\]/);
	assert.equal(view.calls.at(-1), "tab:learned");
	view.page.handleInput("\r");
	view.page.handleInput("2");
	assert.equal(view.calls.includes("tab:pending"), false);
	view.page.handleInput("3");
	assert.match(view.text(), /Staged fact waiting for approval\./);
	assert.match(view.text(), /\[Enter Approve\/Reject\]/);
	view.page.handleInput("\r");
	assert.equal(view.calls.at(-1), "primary");
});

test("bare /memory opens the interactive menu when the host supports it", async () => {
	let opened = 0;
	const host = {
		openMemory: () => { opened += 1; },
		request: async () => ({}),
		print: () => {},
		session: () => undefined,
		pick: async () => undefined,
		askText: async () => undefined,
	} as unknown as FeatureHost;
	await memoryCommand.run("", host);
	await tick();
	assert.equal(opened, 1);
});
