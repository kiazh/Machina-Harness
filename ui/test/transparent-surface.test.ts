// Regression coverage for transparent (terminal default) surfaces: no fills,
// exact widths, and explicit frames owned by components that draw boxes.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
	stripTerminalSequences,
	visibleWidth,
	type TUI,
	type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import { ComposerBox } from "../src/components.ts";
import { ApprovalCard } from "../src/components/ApprovalCard.ts";
import { FilePreviewPane } from "../src/components/FilePreviewPane.ts";
import { Footer } from "../src/components/Footer.ts";
import { Menu } from "../src/components/Menu.ts";
import { NavBar, type NavSnapshot } from "../src/components/NavBar.ts";
import { SessionSidebar, type SessionSidebarSnapshot } from "../src/components/SessionSidebar.ts";
import { WorkspaceDivider } from "../src/components/WorkspaceShell.ts";
import { AnimationCoordinator } from "../src/design/motion.ts";
import {
	editorTheme,
	isOpaqueBackground,
	setOpaqueBackground,
	surfaceLine,
	theme,
} from "../src/theme.ts";

/* eslint-disable no-control-regex -- SGR inspection needs the ESC character */

const BG_OPEN = /\x1b\[48;/;
const BG_CLOSE = "\x1b[49m";
const FULL_RESET = "\x1b[0m";

function assertNoBackground(raw: string, label: string): void {
	assert.ok(!BG_OPEN.test(raw), `${label}: paints no background colour`);
	assert.ok(!raw.includes(BG_CLOSE), `${label}: paints no background reset`);
}

function sidebarSnapshot(overrides: Partial<SessionSidebarSnapshot> = {}): SessionSidebarSnapshot {
	return {
		title: "Housing shortlist",
		model: "deepseek-v4",
		mode: "ask",
		branch: "main",
		contextTokens: 522_425,
		contextPercent: 52,
		family: [
			{ title: "main", main: true, running: false },
			{ title: "researcher: compare leases", running: true },
			{ title: "coder: parser fix", running: false },
		],
		mcp: [
			{ id: "mcp:machina", label: "machina", state: "connected" },
			{ id: "mcp:linkedin", label: "linkedin", state: "connected" },
		],
		queued: 0,
		approvals: 0,
		...overrides,
	};
}

function navSnapshot(overrides: Partial<NavSnapshot> = {}): NavSnapshot {
	return {
		view: "chat",
		title: "Overhaul the terminal UI",
		project: "machina",
		branch: "main",
		model: "qwen/qwen4-max",
		status: "ready",
		activityCount: 2,
		changeCount: 3,
		...overrides,
	};
}

function click(x: number, y: number, width: number): TuiMouseEvent {
	return {
		type: "click",
		button: "left",
		x,
		y,
		screenX: x,
		screenY: y,
		width,
		height: 24,
		shift: false,
		alt: false,
		ctrl: false,
	};
}

test("surfaceLine transparent keeps ink and margins, drops fills, and never adds rails", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const accentOpen = theme.accent("menu").split("menu")[0]!;
		const textInk = theme.text("x").split("x")[0]!;

		const out = surfaceLine(`${theme.accent("menu")} ${theme.dim("2")}`, 20);
		assertNoBackground(out, "surfaceLine");
		assert.ok(out.includes(accentOpen), "explicit foreground ink is preserved");
		assert.ok(out.startsWith(" "), "left margin");
		assert.ok(stripTerminalSequences(out).startsWith(" "), "visible left margin");
		assert.ok(stripTerminalSequences(out).endsWith(" "), "visible right margin");
		assert.ok(out.endsWith(FULL_RESET), "ends in a full reset");
		assert.equal(visibleWidth(out), 20);

		// Background SGR embedded in the content is stripped, not passed through.
		const filled = surfaceLine(`${theme.warning("warn")}\x1b[48;2;1;2;3mfake\x1b[49m`, 30);
		assertNoBackground(filled, "surfaceLine with embedded fill");
		assert.match(stripTerminalSequences(filled), /warnfake/);
		assert.ok(filled.endsWith(FULL_RESET));

		// Nested resets are followed by explicit theme ink again.
		const nested = surfaceLine(`a${FULL_RESET}b`, 8);
		assert.ok(nested.includes(`a${FULL_RESET}${textInk}b`), "nested reset keeps explicit ink");

		for (const width of [3, 4, 10, 40]) {
			const row = surfaceLine("hello", width);
			const plain = stripTerminalSequences(row);
			assert.equal(visibleWidth(row), width, `width ${width}`);
			assert.equal(plain.length, width, `ASCII width ${width}`);
			assert.ok(plain.startsWith(" "), `left margin at width ${width}`);
			assert.ok(plain.endsWith(" "), `right margin at width ${width}`);
			assert.ok(!plain.includes("│"), `no rails at width ${width}`);
			assertNoBackground(row, `surfaceLine width ${width}`);
			assert.ok(row.endsWith(FULL_RESET));
		}

		// Below three columns there is no room for margins; content still fits.
		for (const width of [0, 1, 2]) {
			const row = surfaceLine("hi", width);
			assert.equal(visibleWidth(row), width);
			assertNoBackground(row, `surfaceLine narrow width ${width}`);
			assert.ok(!stripTerminalSequences(row).includes("│"));
			assert.ok(row.endsWith(FULL_RESET));
		}
		assert.equal(stripTerminalSequences(surfaceLine("hi", 2)), "hi");
	} finally {
		setOpaqueBackground(previous);
	}
});

test("Menu transparent renders a complete frame with selection inside the rails", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const menu = new Menu("Pick", [
			{ value: "a", label: "Alpha", description: "first" },
			{ value: "b", label: "Beta" },
			{ value: "c", label: "Gamma" },
		]);
		for (const width of [40, 60]) {
			const raw = menu.render(width);
			const plain = raw.map(stripTerminalSequences);
			assert.equal(plain[0], `╭${"─".repeat(width - 2)}╮`, `top rule at width ${width}`);
			assert.equal(plain.at(-1), `╰${"─".repeat(width - 2)}╯`, `bottom rule at width ${width}`);
			for (const [index, row] of raw.entries()) {
				assert.equal(visibleWidth(row), width, `width ${width} row ${index}`);
				assertNoBackground(row, `Menu width ${width} row ${index}`);
				if (index > 0 && index < raw.length - 1) {
					assert.ok(plain[index]!.startsWith("│"), `row ${index} starts with left rail`);
					assert.ok(plain[index]!.endsWith("│"), `row ${index} ends with right rail`);
				}
			}
			const selected = plain.find(row => row.includes("Alpha"));
			assert.ok(selected, `selected item visible at width ${width}`);
			assert.ok(selected!.startsWith("│") && selected!.endsWith("│"), "selection stays inside the side rails");
			assert.match(selected!, /│\s+❯ Alpha/);
			const selectedRaw = raw[plain.indexOf(selected!)];
			assert.ok(selectedRaw?.includes("\x1b[7m"), "selection uses reverse video without a fill");
			assert.match(plain.join("\n"), /Pick/);
		}
		const plain = menu.render(60).map(stripTerminalSequences);
		assert.match(plain[1]!, /\(3\/3\)/);
		assert.match(plain.join("\n"), /Type to filter/);
		assert.match(plain.join("\n"), /enter select · esc back/);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("Menu transparent keeps filtering and keyboard navigation working", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const menu = new Menu("Pick", [
			{ value: "a", label: "Alpha" },
			{ value: "b", label: "Beta" },
			{ value: "c", label: "Gamma" },
		]);
		menu.render(60);
		menu.handleInput("\x1b[B");
		assert.equal(menu.getSelectedItem()?.value, "b", "down arrow moves the selection");
		menu.handleInput("\x1b[A");
		assert.equal(menu.getSelectedItem()?.value, "a", "up arrow moves back");

		menu.handleInput("ga");
		assert.equal(menu.getFilter(), "ga");
		assert.equal(menu.getSelectedItem()?.value, "c", "selection clamps to the filtered item");
		const plain = menu.render(60).map(stripTerminalSequences);
		assert.match(plain.join("\n"), /Filter: ga/);
		assert.match(plain.join("\n"), /Gamma/);
		assert.doesNotMatch(plain.join("\n"), /Alpha|Beta/);
		assert.ok(plain[0]!.startsWith("╭") && plain.at(-1)!.startsWith("╰"), "frame survives filtering");

		let cancels = 0;
		menu.onCancel = () => { cancels += 1; };
		menu.handleInput("\x1b");
		assert.equal(cancels, 1);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("Menu transparent multi-select mouse mapping accounts for the frame offset", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const menu = new Menu("Pick\nsecond line", [
			{ value: "a", label: "Alpha", description: "first" },
			{ value: "b", label: "Beta", description: "second" },
		], { multiSelect: true });
		const width = 60;
		const plain = menu.render(width).map(stripTerminalSequences);
		// Rows: top rule, two title rows, filter, Alpha, Beta, hint, bottom rule.
		assert.match(plain[0]!, /^╭─+╮$/);
		assert.match(plain[1]!, /Pick/);
		assert.match(plain[2]!, /second line/);
		assert.match(plain[3]!, /Type to filter/);
		assert.match(plain[4]!, /Alpha/);
		assert.match(plain[5]!, /Beta/);

		assert.equal(menu.handleMouse(click(4, 0, width)), undefined, "top border is not an item row");
		assert.equal(menu.handleMouse(click(4, 1, width)), undefined, "title is not an item row");
		assert.equal(menu.handleMouse(click(4, 2, width)), undefined, "second title row is not an item row");
		assert.equal(menu.handleMouse(click(4, 3, width)), undefined, "filter row is not an item row");

		const first = menu.handleMouse(click(4, 4, width));
		assert.equal(first?.handled, true);
		let rendered = menu.render(width).map(stripTerminalSequences);
		assert.match(rendered.join("\n"), /\[x\] Alpha/);
		assert.match(rendered.join("\n"), /1 checked/);

		const second = menu.handleMouse(click(4, 5, width));
		assert.equal(second?.handled, true);
		rendered = menu.render(width).map(stripTerminalSequences);
		assert.match(rendered.join("\n"), /\[x\] Beta/);
		assert.match(rendered.join("\n"), /2 checked/);

		menu.handleMouse(click(4, 5, width));
		rendered = menu.render(width).map(stripTerminalSequences);
		assert.doesNotMatch(rendered.join("\n"), /\[x\] Beta/);
		assert.match(rendered.join("\n"), /1 checked/);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("SessionSidebar transparent draws one left divider per row at exact width", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const sidebar = new SessionSidebar(() => sidebarSnapshot());
		sidebar.setRows(30);
		const width = 32;
		const raw = sidebar.render(width);
		assert.equal(raw.length, 30, "pads the rail to the requested row count");
		for (const [index, row] of raw.entries()) {
			const plain = stripTerminalSequences(row);
			assert.ok(plain.startsWith("│"), `row ${index} starts with the divider: ${JSON.stringify(plain)}`);
			assert.ok(!plain.slice(1).includes("│"), `row ${index} has no trailing or inner rail`);
			assert.doesNotMatch(plain.slice(1), /[─╭╮╰╯]/, `row ${index} has no other box drawing`);
			assert.equal(visibleWidth(row), width, `row ${index} width`);
			assertNoBackground(row, `sidebar row ${index}`);
		}
		const text = raw.map(stripTerminalSequences).join("\n");
		assert.match(text, /Context/);
		assert.match(text, /522\.4K tokens/);
		assert.match(text, /researcher: compar/);
		assert.match(text, /machina/);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("SessionSidebar opaque mode stays filled and borderless", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(true);
		const sidebar = new SessionSidebar(() => sidebarSnapshot());
		const width = 32;
		const raw = sidebar.render(width);
		const plain = raw.map(stripTerminalSequences);
		assert.equal(plain[0], "", "opaque rail keeps its blank spacer row");
		assert.ok(raw.join("\n").includes("\x1b[48;"), "opaque rail paints its surface");
		assert.doesNotMatch(plain.join("\n"), /[│─╭╮╰╯]/, "opaque rail has no rules or corners");
		assert.match(plain.join("\n"), /Context/);
		for (const row of raw.slice(1)) assert.equal(visibleWidth(row), width);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("NavBar transparent keeps a padded borderless row without fills", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const nav = new NavBar(() => navSnapshot(), () => {}, () => 24);
		for (const width of [40, 80, 120]) {
			const raw = nav.render(width);
			assert.equal(raw.length, 1);
			const row = raw[0]!;
			const plain = stripTerminalSequences(row);
			assert.equal(visibleWidth(row), width, `fits width ${width}`);
			assert.ok(plain.startsWith(" "), `left margin at ${width}`);
			assert.ok(plain.endsWith(" "), `right margin at ${width}`);
			assert.ok(!plain.includes("│"), `no side rails at ${width}`);
			assertNoBackground(row, `NavBar width ${width}`);
			assert.ok(row.endsWith(FULL_RESET));
		}
		const wide = stripTerminalSequences(nav.render(120)[0]!);
		assert.match(wide, /MACHINA/);
		assert.match(wide, /\[Chat\]/);
		assert.match(wide, /ready/);
	} finally {
		setOpaqueBackground(previous);
	}
});

test("Footer transparent keeps a padded borderless row without fills", () => {
	const previous = isOpaqueBackground();
	const coordinator = new AnimationCoordinator(() => {}, true);
	const footer = new Footer(coordinator);
	footer.model = "test-model";
	footer.branch = "main";
	footer.mode = "ask";
	try {
		setOpaqueBackground(false);
		for (const width of [40, 80, 120]) {
			const raw = footer.render(width);
			assert.equal(raw.length, 1);
			const row = raw[0]!;
			const plain = stripTerminalSequences(row);
			assert.equal(visibleWidth(row), width, `fits width ${width}`);
			assert.ok(plain.startsWith(" "), `left margin at ${width}`);
			assert.ok(plain.endsWith(" "), `right margin at ${width}`);
			assert.ok(!plain.includes("│"), `no side rails at ${width}`);
			assertNoBackground(row, `Footer width ${width}`);
			assert.ok(row.endsWith(FULL_RESET));
		}
		const wide = stripTerminalSequences(footer.render(80)[0]!);
		assert.match(wide, /test-model/);
		assert.match(wide, /ready/);
	} finally {
		footer.dispose();
		coordinator.dispose();
		setOpaqueBackground(previous);
	}
});

test("ComposerBox transparent renders a complete box with consistent width and no fills", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const tui = {
			terminal: { rows: 24, columns: 80 },
			requestRender() {},
			invalidate() {},
		} as unknown as TUI;
		const composer = new ComposerBox(tui, editorTheme);
		const width = 80;

		let raw = composer.render(width);
		let plain = raw.map(stripTerminalSequences);
		assert.ok(plain.length >= 3);
		assert.match(plain[0]!, /^ {2}╭─+╮$/);
		assert.match(plain.at(-1)!, /^ {2}╰─+╯$/);
		const frameWidth = visibleWidth(raw[0]!);
		assert.ok(frameWidth <= width, "composer frame fits the pane");
		for (const [index, row] of raw.entries()) {
			assert.equal(visibleWidth(row), frameWidth, `row ${index} matches frame width`);
			assertNoBackground(row, `ComposerBox row ${index}`);
			if (index > 0 && index < raw.length - 1) {
				assert.ok(plain[index]!.startsWith("  │"), `row ${index} starts with the frame rail`);
				assert.ok(plain[index]!.endsWith("│"), `row ${index} ends with the frame rail`);
			}
		}
		assert.match(plain.join("\n"), /Ask anything/);

		composer.editor.setText("hello world");
		raw = composer.render(width);
		plain = raw.map(stripTerminalSequences);
		assert.match(plain.join("\n"), /❯ hello world/);
		assert.ok(raw.every(row => visibleWidth(row) === frameWidth), "typed rows keep one consistent width");
		for (const [index, row] of raw.entries()) {
			assertNoBackground(row, `typed ComposerBox row ${index}`);
			if (index > 0 && index < raw.length - 1) {
				assert.ok(plain[index]!.startsWith("  │") && plain[index]!.endsWith("│"));
			}
		}
	} finally {
		setOpaqueBackground(previous);
	}
});

test("App with saved transparent background paints framed boxes and no background SGR", async () => {
	const previous = isOpaqueBackground();
	const { referenceFixture } = await import("./support/reference.ts");
	const fixture = await referenceFixture(100, 30, {
		responses: {
			"config.get": {
				config: { theme: "codex", nowplaying_enabled: false, transparent_background: true },
			},
		},
	});
	try {
		assert.equal(isOpaqueBackground(), false, "saved config turns the canvas transparent");
		const raw = fixture.tui.getScreenLines();
		const joined = raw.join("\n");
		assertNoBackground(joined, "App transparent screen");
		const plain = raw.map(stripTerminalSequences);
		assert.ok(plain.some(line => /^\s*╭─+╮\s*$/.test(line)), "composer top rule is drawn");
		assert.ok(plain.some(line => /^\s*╰─+╯\s*$/.test(line)), "composer bottom rule is drawn");
		assert.ok(plain.some(line => line.includes("❯ Queue a message")), "composer input is framed");
		assert.ok(plain.some(line => line.includes("Approval required")), "approval dock is rendered");
	} finally {
		await fixture.app.exit();
		setOpaqueBackground(previous);
	}
});

test("FilePreviewPane transparent frames rows to the exact height and width", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const pane = new FilePreviewPane({
			data: {
				uri: "file:///tmp/notes.txt",
				path: "notes.txt",
				name: "notes.txt",
				mime: "text/plain",
				kind: "text",
				sizeBytes: 32,
				text: Array.from({ length: 8 }, (_, index) => `line ${index + 1}`).join("\n"),
			},
			onClose: () => {},
		});
		const width = 60;
		// Six rows is the minimum that keeps header + body + footer inside the
		// two border rows; five rows stays unframed so the footer survives.
		pane.setRows(5);
		const short = pane.render(width);
		assert.equal(short.length, 5, "renders exactly 5 rows");
		assert.match(short.map(stripTerminalSequences).join("\n"), /esc close/, "footer remains visible");
		for (const [index, row] of short.entries()) {
			assert.equal(visibleWidth(row), width, `short row ${index} fits width`);
			assertNoBackground(row, `FilePreviewPane short row ${index}`);
		}
		for (const rows of [6, 10]) {
			pane.setRows(rows);
			const raw = pane.render(width);
			assert.equal(raw.length, rows, `renders exactly ${rows} rows`);
			const plain = raw.map(stripTerminalSequences);
			assert.equal(plain[0], `╭${"─".repeat(width - 2)}╮`, `top rule at ${rows} rows`);
			assert.equal(plain.at(-1), `╰${"─".repeat(width - 2)}╯`, `bottom rule at ${rows} rows`);
			for (const [index, row] of raw.entries()) {
				assert.equal(visibleWidth(row), width, `row ${index} fits width`);
				assert.ok(visibleWidth(row) <= width);
				assertNoBackground(row, `FilePreviewPane row ${index}`);
				if (index > 0 && index < raw.length - 1) {
					assert.ok(plain[index]!.startsWith("│"), `row ${index} left rail`);
					assert.ok(plain[index]!.endsWith("│"), `row ${index} right rail`);
				}
			}
			const text = plain.join("\n");
			assert.match(text, /Preview notes\.txt/);
			assert.match(text, /line 1/);
			assert.match(text, /esc close/);
		}
	} finally {
		setOpaqueBackground(previous);
	}
});

test("ApprovalCard docked transparent draws a complete box without fills or overflow", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const card = new ApprovalCard({
			requestId: "req-1",
			sessionId: "session-1",
			operation: "write_file",
			tool: "write_file",
			target: "install.sh",
			argv: [],
			cwd: "/repo",
			backend: "local",
			capabilities: ["file.write"],
		}, { docked: true });
		for (const width of [40, 80, 120]) {
			const raw = card.render(width);
			const plain = raw.map(stripTerminalSequences);
			assert.ok(plain.length >= 3);
			assert.ok(plain[0]!.startsWith("╭") && plain[0]!.endsWith("╮"), `top frame at width ${width}`);
			assert.ok(plain.at(-1)!.startsWith("╰") && plain.at(-1)!.endsWith("╯"), `bottom frame at width ${width}`);
			for (const [index, row] of raw.entries()) {
				assert.equal(visibleWidth(row), width, `row ${index} spans width ${width}`);
				assert.ok(visibleWidth(row) <= width, `row ${index} does not overflow width ${width}`);
				assertNoBackground(row, `ApprovalCard width ${width} row ${index}`);
				if (index > 0 && index < raw.length - 1) {
					assert.ok(plain[index]!.startsWith("│"), `row ${index} left rail at width ${width}`);
					assert.ok(plain[index]!.endsWith("│"), `row ${index} right rail at width ${width}`);
				}
			}
			const selected = plain.find(row => row.includes("Allow once"));
			assert.ok(selected, `Allow once rendered at width ${width}`);
			assert.ok(selected!.startsWith("│") && selected!.endsWith("│"));
			assert.match(selected!, /› Allow once/);
			const selectedRaw = raw[plain.indexOf(selected!)];
			assert.ok(selectedRaw?.includes("\x1b[7m"), "selected choice uses reverse video");
			assert.match(plain.join("\n"), /Approval required/);
		}
	} finally {
		setOpaqueBackground(previous);
	}
});

test("WorkspaceDivider transparent renders a blank gap instead of a rule", () => {
	const previous = isOpaqueBackground();
	try {
		setOpaqueBackground(false);
		const divider = new WorkspaceDivider(
			{ requestRender() {} } as unknown as TUI,
			{ onRatioChange() {} },
		);
		divider.setResult({ chat: { rows: 6 } } as never);
		const rows = divider.render(1);
		assert.equal(rows.length, 6);
		for (const row of rows) {
			assert.equal(row, " ");
			assert.equal(stripTerminalSequences(row), " ");
			assert.ok(!row.includes("│"));
		}
	} finally {
		setOpaqueBackground(previous);
	}
});
