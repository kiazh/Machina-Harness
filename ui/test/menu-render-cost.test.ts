// Menu render cost: the viewport shows a bounded window, so shaping every
// item's label/description just to count physical rows makes a large menu
// (hundreds of models/sessions, thousands of skill rows) pay for rows the
// user never sees. The window must measure only the rows it can display.
import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences } from "@earendil-works/pi-tui";
import { DEFAULT_MENU_VISIBLE_ROWS, Menu } from "../src/components/Menu.ts";

const CHROME_ROWS = 3; // title + filter + hint

function countedItems(count: number): { items: Array<{ value: string; label: string }>; reads: () => number } {
	let reads = 0;
	const items = Array.from({ length: count }, (_, index) => {
		const item = { value: `v${index}` } as { value: string; label: string };
		Object.defineProperty(item, "label", {
			enumerable: true,
			get() {
				reads += 1;
				return `Row ${index}`;
			},
		});
		return item;
	});
	return { items, reads: () => reads };
}

test("a large menu shapes only the rows inside its visible window", () => {
	const { items, reads } = countedItems(5_000);
	const menu = new Menu("Large", items);
	const lines = menu.render(80);
	// Rendering the visible window (plus centering slack) touches a handful of
	// labels, never every item in the list.
	assert.ok(reads() < 100, `read ${reads()} labels for a ${DEFAULT_MENU_VISIBLE_ROWS}-row window`);
	assert.equal(lines.length, DEFAULT_MENU_VISIBLE_ROWS + CHROME_ROWS);
});

test("a deep initial selection still renders its centered window", () => {
	const items = Array.from({ length: 500 }, (_, index) => ({
		value: `v${index}`,
		label: `Row ${index}`,
	}));
	const menu = new Menu("Deep", items, { initialValue: "v250" });
	assert.equal(menu.getSelectedItem()?.value, "v250");
	const lines = menu.render(80).map((line) => stripTerminalSequences(line));
	assert.equal(lines.length, DEFAULT_MENU_VISIBLE_ROWS + CHROME_ROWS);
	const body = lines.join("\n");
	assert.match(body, /Row 250\b/, "the selected row stays visible");
	assert.match(body, /Row 245\b/, "the window centers above the selection");
	assert.doesNotMatch(body, /Row 244\b/, "rows far above stay scrolled out");
});
