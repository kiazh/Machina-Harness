import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences } from "@earendil-works/pi-tui";
import { AssistantTurn } from "../src/components/AssistantTurn.ts";
import { FilePreviewPane } from "../src/components/FilePreviewPane.ts";
import { extractFileLinks } from "../src/links.ts";

const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";

test("file links find Markdown targets, bare paths, and ignore URLs", () => {
	assert.deepEqual(extractFileLinks("See [the plan](openspec/changes/demo/proposal.md)."), [
		{ label: "the plan", path: "openspec/changes/demo/proposal.md" },
	]);
	assert.deepEqual(extractFileLinks("Plan: `plans/demo/PLAN.md`"), [
		{ label: "plans/demo/PLAN.md", path: "plans/demo/PLAN.md" },
	]);
	assert.deepEqual(extractFileLinks("[site](https://example.com/readme.md)"), []);
	assert.deepEqual(extractFileLinks("Version v1.2.3 is not a file"), []);
});

test("assistant prose opens a file link on click", () => {
	let opened = "";
	const turn = new AssistantTurn(
		"I made `openspec/changes/demo/proposal.md` for you.",
		undefined,
		"assistant",
		(path) => { opened = path; },
	);
	const rows = turn.render(80);
	const plain = rows.map(stripTerminalSequences);
	const y = plain.findIndex((line) => line.includes("openspec/changes/demo/proposal.md"));
	assert.ok(y >= 0, plain.join("\n"));
	const x = plain[y]!.indexOf("openspec/changes/demo/proposal.md");
	assert.deepEqual(
		turn.handleMouse({
			type: "click", button: "left", x, y, width: 80, height: rows.length,
			screenX: x, screenY: y, shift: false, alt: false, ctrl: false,
		}),
		{ handled: true, render: false },
	);
	assert.equal(opened, "openspec/changes/demo/proposal.md");
});

test("assistant Markdown renders inline and display LaTeX", () => {
	const turn = new AssistantTurn("Inline $x^2$ and display $$\\frac{a}{b}$$.");
	const text = turn.render(80).map(stripTerminalSequences).join("\n");
	assert.match(text, /x²/);
	assert.match(text, /a\/b/);
	assert.doesNotMatch(text, /\$x\^2\$/);
});

test("markdown preview renders LaTeX and image preview falls back honestly", () => {
	let closed = 0;
	const markdown = new FilePreviewPane({
		data: {
			uri: "file:///tmp/PLAN.md",
			path: "plans/PLAN.md",
			name: "PLAN.md",
			mime: "text/markdown",
			kind: "markdown",
			sizeBytes: 20,
			text: "# Plan\n\n$x^2$",
		},
		onClose: () => { closed += 1; },
	});
	markdown.setRows(12);
	const text = markdown.render(60).map(stripTerminalSequences).join("\n");
	assert.match(text, /Plan/);
	assert.match(text, /x²/);
	markdown.handleInput("\x1b");
	assert.equal(closed, 1);

	const image = new FilePreviewPane({
		data: {
			uri: "file:///tmp/shot.png",
			path: "shot.png",
			name: "shot.png",
			mime: "image/png",
			kind: "image",
			sizeBytes: 68,
			base64: PNG,
		},
		onClose: () => {},
	});
	image.setRows(12);
	const imageText = image.render(60).map(stripTerminalSequences).join("\n");
	assert.match(imageText, /shot\.png|image\/png/);
});
