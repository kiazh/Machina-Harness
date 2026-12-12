import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences } from "@earendil-works/pi-tui";
import { FilePreviewPane } from "../src/components/FilePreviewPane.ts";
import { markdownBlocks } from "../src/components/previewBlocks.ts";
import { latexBlocks } from "../src/editor/latexDocument.ts";

const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";
const IMAGE = {
	source: "shot.png",
	path: "shot.png",
	alt: "shot",
	mime: "image/png",
	base64: PNG,
};

test("markdown blocks split resolved images out of the text", () => {
	const blocks = markdownBlocks("Before\n\n![shot](shot.png)\n\nAfter", [IMAGE]);
	assert.equal(blocks.length, 3);
	assert.equal(blocks[0]?.kind, "text");
	assert.equal(blocks[1]?.kind, "image");
	assert.equal(blocks[2]?.kind, "text");
});

test("latex documents render sections, math, lists and images", () => {
	const source = [
		"\\section{Intro}",
		"Inline $x^2$.",
		"\\begin{itemize}",
		"\\item One",
		"\\item Two",
		"\\end{itemize}",
		"\\includegraphics{shot.png}",
	].join("\n");
	const blocks = latexBlocks(source, [IMAGE]);
	const text = blocks.filter((block) => block.kind === "markdown").map((block) => block.text).join("\n");
	assert.match(text, /#+ Intro/);
	assert.match(text, /\$x\^2\$/);
	assert.match(text, /- One/);
	assert.match(text, /- Two/);
	assert.ok(blocks.some((block) => block.kind === "image"));
});

test("latex preview pane renders the document body", () => {
	const pane = new FilePreviewPane({
		data: {
			uri: "file:///tmp/paper.tex",
			path: "paper.tex",
			name: "paper.tex",
			mime: "application/x-tex",
			kind: "latex",
			sizeBytes: 40,
			text: "\\section{Intro}\nInline $x^2$.",
		},
		onClose: () => {},
	});
	pane.setRows(12);
	const text = pane.render(60).map(stripTerminalSequences).join("\n");
	assert.match(text, /Intro/);
	assert.match(text, /x²/);
});

test("markdown preview pane renders an embedded image or an honest fallback", () => {
	const pane = new FilePreviewPane({
		data: {
			uri: "file:///tmp/PLAN.md",
			path: "PLAN.md",
			name: "PLAN.md",
			mime: "text/markdown",
			kind: "markdown",
			sizeBytes: 40,
			text: "# Plan\n\n![shot](shot.png)",
			images: [IMAGE],
		},
		onClose: () => {},
	});
	pane.setRows(12);
	const text = pane.render(60).map(stripTerminalSequences).join("\n");
	assert.match(text, /Plan/);
	assert.match(text, /shot\.png|image\/png/);
});

test("pdf preview pane exposes page navigation", () => {
	let requested = -1;
	const pane = new FilePreviewPane({
		data: {
			uri: "file:///tmp/scan.pdf",
			path: "scan.pdf",
			name: "scan.pdf",
			mime: "image/png",
			kind: "pdf",
			sizeBytes: 40,
			pages: 2,
			page: 0,
			base64: PNG,
		},
		onClose: () => {},
		onPageChange: (page) => { requested = page; },
	});
	pane.setRows(12);
	const text = pane.render(60).map(stripTerminalSequences).join("\n");
	assert.match(text, /page 1\/2/);
	pane.handleInput("]");
	assert.equal(requested, 1);
});

test("latex keeps spaces around inline math and turns display math into $$ blocks", () => {
	const blocks = latexBlocks("Inline $x^2$ and $y$.\n\\begin{equation}\n\\frac{a}{b}\n\\end{equation}");
	const text = blocks.filter((block) => block.kind === "markdown").map((block) => block.text).join("\n");
	assert.match(text, /Inline \$x\^2\$ and \$y\$\./);
	assert.match(text, /\$\$\n\\frac\{a\}\{b\}\n\$\$/);
});

test("deep markdown headings render as bold text, not literal hashes", () => {
	const pane = new FilePreviewPane({
		data: {
			uri: "file:///tmp/notes.md",
			path: "notes.md",
			name: "notes.md",
			mime: "text/markdown",
			kind: "markdown",
			sizeBytes: 20,
			text: "### Deep heading",
		},
		onClose: () => {},
	});
	pane.setRows(12);
	const text = pane.render(60).map(stripTerminalSequences).join("\n");
	assert.match(text, /Deep heading/);
	assert.doesNotMatch(text, /### Deep heading/);
});
