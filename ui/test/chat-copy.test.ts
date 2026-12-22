/* eslint-disable no-control-regex -- assertions inspect ANSI selection escapes */
// Chat copy and in-pane text selection: Ctrl+A copies only the chat transcript
// (or the prompt draft when it has text), mouse drag highlights the prompt or
// transcript with the skin's selection colors, and copied text never includes
// the nav strip, sidebar, composer chrome or footer.

import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, visibleWidth } from "@earendil-works/pi-tui";
import { referenceFixture } from "./support/reference.ts";
import { transcriptCopyText } from "../src/chatText.ts";
import { setOpaqueBackground, styleSelectionColumns, styleSelectionText } from "../src/theme.ts";

interface ComposerProbe {
	getText(): string;
	selectedText(): string;
	hasSelection(): boolean;
	selectionRange(): { start: number; end: number } | undefined;
	setText(text: string): void;
	handleInput(data: string): void;
}

function composerOf(app: unknown): ComposerProbe {
	return (app as { composer: { editor: ComposerProbe } }).composer.editor;
}

function sgr(code: number, x: number, y: number, release = false): string {
	return `\x1b[<${code};${x + 1};${y + 1}${release ? "m" : "M"}`;
}

test("transcriptCopyText extracts only pane text, trims chrome padding and bounds blank runs", () => {
	const text = transcriptCopyText([
		"",
		"\x1b[38;2;1;2;3m    ❯ Fix the parser\x1b[39m            ",
		"      ",
		"",
		"",
		"  \x1b[1mAnswer\x1b[0m line   ",
		"",
		"",
		"",
		"    code();",
		"",
	]);
	assert.equal(text, "  ❯ Fix the parser\n\nAnswer line\n\n  code();");
	assert.equal(transcriptCopyText(["   ", "", "  "]), "");
	assert.equal(transcriptCopyText([]), "");
});

test("selection styling uses theme ink/fill, keeps nested resets highlighted and preserves text", () => {
	const styled = styleSelectionText("plain");
	assert.ok(styled.includes("\x1b[1m"));
	assert.ok(styled.includes("\x1b[38;") && styled.includes("\x1b[48;"));
	assert.notEqual(styled, "\x1b[7mplain\x1b[27m");
	assert.ok(styled.trimEnd().endsWith("\x1b[22m\x1b[49m\x1b[39m"));
	assert.equal(stripTerminalSequences(styled), "plain");

	const nested = styleSelectionText(`a\x1b[31mb\x1b[0mc`);
	assert.equal(stripTerminalSequences(nested), "abc");
	assert.ok(nested.indexOf("\x1b[48;") < nested.indexOf("\x1b[31m"));
	assert.ok(nested.lastIndexOf("\x1b[48;") > nested.indexOf("\x1b[31m"), "highlight re-asserts after nested SGR");

	const source = "\x1b[38;2;1;2;3mhello world\x1b[39m";
	const columns = styleSelectionColumns(source, 6, 11);
	assert.equal(stripTerminalSequences(columns), "hello world");
	assert.equal(visibleWidth(columns), 11);
	assert.ok(columns.includes("world\x1b[22m\x1b[49m\x1b[39m"), "selected columns are wrapped");
	assert.equal(styleSelectionColumns(source, 4, 4), source);

	try {
		setOpaqueBackground(false);
		const transparent = styleSelectionText("x");
		assert.equal(transparent, "\x1b[1m\x1b[7mx\x1b[27m\x1b[22m");
	} finally {
		setOpaqueBackground(true);
	}
});

test("selection highlight covers text glyphs only, never padding, spaces or chrome art", () => {
	const styled = styleSelectionText("  │ hello world │  ");
	assert.equal(stripTerminalSequences(styled), "  │ hello world │  ");
	// Only the two text words are wrapped; spaces, box drawing and padding stay untouched.
	assert.equal((styled.match(/\x1b\[48;/g) ?? []).length, 2);
	assert.doesNotMatch(styled, /\x1b\[48;[^m]*m +/, "spaces never receive the selection fill");
	assert.doesNotMatch(styled, /\x1b\[48;[^m]*m[^\x1b]{0,1}[│─]/, "box-drawing chrome is never highlighted");

	const columns = styleSelectionColumns("  │ hello world │  ", 0, 17);
	assert.equal(stripTerminalSequences(columns), "  │ hello world │  ");
	assert.doesNotMatch(columns, /\x1b\[48;[^m]*m +/, "column selection skips whitespace");
	assert.doesNotMatch(columns, /\x1b\[48;[^m]*m[^\x1b]{0,1}[│─]/);
});

test("a mouse press on blank background never starts a selection", async () => {
	const fixture = await referenceFixture(120, 34, { approval: false });
	try {
		fixture.tui.renderNow(true);
		const blankRow = fixture.plain().findIndex((line, row) => row > 2 && line.trim().length === 0);
		assert.ok(blankRow > 0, "fixture has a blank transcript row");
		const tui = fixture.tui as unknown as { getActiveSelectionText(): string | undefined };
		fixture.type(sgr(0, 10, blankRow));
		fixture.type(sgr(32, 40, blankRow));
		fixture.type(sgr(0, 40, blankRow, true));
		fixture.tui.renderNow(true);
		assert.equal(tui.getActiveSelectionText(), undefined, "blank cell selection is ignored");
	} finally {
		await fixture.app.exit();
	}
});

test("Ctrl+A with an empty prompt copies the chat transcript pane only", async () => {
	const fixture = await referenceFixture(120, 34, { approval: false });
	const copied: string[] = [];
	fixture.app.copyText = async (text: string) => {
		copied.push(text);
		return true;
	};
	try {
		fixture.tui.renderNow(true);
		fixture.type("\x01");
		await fixture.settle();
		assert.equal(copied.length, 1);
		const text = copied[0]!;
		assert.match(text, /Fix the installer so it preserves my custom database URL\./);
		assert.match(text, /The proposed change preserves the existing URL\./);
		assert.doesNotMatch(text, /MACHINA|Activity|Changes|Preview|Context|0 tokens|\/ commands|shortcuts|machina · main/);
		assert.doesNotMatch(text, /Fix the installer[^\n]*0 tokens/, "sidebar cells never bleed into the copy");
		assert.ok(text.split("\n").every((line) => !/ {60,}/.test(line)), "right layout padding is trimmed");
	} finally {
		await fixture.app.exit();
	}
});

test("Ctrl+A with prompt text selects and copies only the draft, then typing replaces it", async () => {
	const fixture = await referenceFixture(120, 34, { approval: false });
	const copied: string[] = [];
	fixture.app.copyText = async (text: string) => {
		copied.push(text);
		return true;
	};
	try {
		fixture.tui.renderNow(true);
		for (const ch of "draft text") fixture.type(ch);
		fixture.tui.renderNow(true);
		const editor = composerOf(fixture.app);
		fixture.type("\x01");
		await fixture.settle();
		fixture.tui.renderNow(true);
		assert.deepEqual(copied, ["draft text"]);
		assert.equal(editor.selectedText(), "draft text");
		assert.deepEqual(editor.selectionRange(), { start: 0, end: 10 });
		const row = fixture.plain().findIndex((line) => line.includes("draft text"));
		assert.ok(row > 0);
		const raw = fixture.tui.getScreenLines()[row]!;
		assert.ok(raw.includes("\x1b[1m\x1b[38;"), "prompt selection uses the theme highlight");
		assert.match(stripTerminalSequences(raw), /draft text/);
		assert.equal(visibleWidth(stripTerminalSequences(raw)), 120);

		fixture.type("X");
		fixture.tui.renderNow(true);
		assert.equal(editor.getText(), "X");
		assert.equal(editor.hasSelection(), false);
	} finally {
		await fixture.app.exit();
	}
});

test("mouse drag highlights and copies prompt text, Ctrl+C copies, and edits replace/delete it", async () => {
	const fixture = await referenceFixture(120, 34, { approval: false });
	const copied: string[] = [];
	fixture.app.copyText = async (text: string) => {
		copied.push(text);
		return true;
	};
	try {
		fixture.tui.renderNow(true);
		for (const ch of "hello world draft") fixture.type(ch);
		fixture.tui.renderNow(true);
		const editor = composerOf(fixture.app);
		const lines = fixture.plain();
		const row = lines.findIndex((line) => line.includes("hello world draft"));
		const col = lines[row]!.indexOf("hello");
		assert.ok(row > 0 && col > 0);
		fixture.type(sgr(0, col, row));
		fixture.type(sgr(32, col + 5, row));
		fixture.type(sgr(32, col + 11, row));
		fixture.type(sgr(0, col + 11, row, true));
		await fixture.settle();
		fixture.tui.renderNow(true);
		assert.deepEqual(copied, ["hello world"]);
		assert.equal(editor.selectedText(), "hello world");
		const raw = fixture.tui.getScreenLines()[row]!;
		assert.ok(raw.includes("\x1b[1m\x1b[38;"), "drag selection uses the theme highlight");
		assert.equal(visibleWidth(stripTerminalSequences(raw)), 120);
		assert.match(stripTerminalSequences(raw), /hello world draft/, "highlight preserves the text");

		// Ctrl+C copies the live selection instead of clearing the draft.
		copied.length = 0;
		fixture.type("\x03");
		await fixture.settle();
		assert.deepEqual(copied, ["hello world"]);
		assert.equal(editor.getText(), "hello world draft");
		assert.equal(editor.selectedText(), "hello world");

		// Typing replaces the selection.
		fixture.type("X");
		fixture.tui.renderNow(true);
		assert.equal(editor.getText(), "X draft");
		assert.equal(editor.hasSelection(), false);

		// Shift+Left extends a keyboard selection from the cursor; Backspace deletes it.
		fixture.type("\x1b[1;2D");
		fixture.tui.renderNow(true);
		assert.equal(editor.selectedText(), "X");
		fixture.type("\x7f");
		fixture.tui.renderNow(true);
		assert.equal(editor.getText(), " draft");
	} finally {
		await fixture.app.exit();
	}
});

test("dragging over the transcript highlights with theme colors and copies only selected chat text", async () => {
	const fixture = await referenceFixture(120, 34, { approval: false });
	try {
		fixture.tui.renderNow(true);
		const lines = fixture.plain();
		const row = lines.findIndex((line) => line.includes("Fix the installer"));
		const col = lines[row]!.indexOf("Fix");
		assert.ok(row > 0 && col > 0);
		fixture.type(sgr(0, col, row));
		fixture.type(sgr(32, col + 10, row));
		fixture.type(sgr(32, col + 20, row));
		fixture.type(sgr(0, col + 20, row, true));
		fixture.tui.renderNow(true);
		const selected = (fixture.tui as unknown as { getActiveSelectionText(): string | undefined }).getActiveSelectionText();
		assert.equal(selected, "Fix the installer so");
		const raw = fixture.tui.getScreenLines()[row]!;
		assert.ok(raw.includes("\x1b[1m\x1b[38;"), "transcript highlight uses the theme selection colors");
		assert.equal(visibleWidth(stripTerminalSequences(raw)), 120);
	} finally {
		await fixture.app.exit();
	}
});
