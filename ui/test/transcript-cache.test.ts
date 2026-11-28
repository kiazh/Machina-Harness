import assert from "node:assert/strict";
import test from "node:test";
import { stripTerminalSequences, type Component } from "@earendil-works/pi-tui";
import { AssistantTurn } from "../src/components/AssistantTurn.ts";
import { Notice } from "../src/components/Notice.ts";
import { ToolTurn } from "../src/components/ToolTurn.ts";
import { UserTurn } from "../src/components/UserTurn.ts";
import { Transcript, TranscriptView } from "../src/transcript.ts";

function plain(component: Component, width = 80): string {
	return component.render(width).map((line) => stripTerminalSequences(line)).join("\n");
}

test("settled transcript scrolling reuses its rows and a rendered mouse change invalidates them", () => {
	const view = new TranscriptView();
	let text = "collapsed";
	let renders = 0;
	view.addChild({
		render: () => {
			renders += 1;
			return [text];
		},
		handleMouse: () => {
			text = "expanded";
			return { handled: true, render: true };
		},
		invalidate() {},
	});
	const rows = view.render(80);
	assert.equal(view.render(80), rows);
	assert.equal(renders, 1);
	view.handleMouse({
		type: "click", button: "left", x: 0, y: 0, screenX: 0, screenY: 0,
		width: 80, height: 1, shift: false, alt: false, ctrl: false,
	});
	assert.deepEqual(view.render(80), ["expanded"]);
	assert.equal(renders, 2);
	view.invalidate();
	assert.notEqual(view.render(80), rows);
});

test("streaming and completed events both update the rendered transcript", () => {
	const view = new TranscriptView();
	const transcript = new Transcript(view, {
		render: () => ["Waiting…"], start() {}, stop() {}, invalidate() {},
	});
	const id = { sessionId: "fixture-session", turnId: "fixture-turn" };
	transcript.addUser("One prompt");
	const settled = view.render(80);
	transcript.apply({ type: "message.start", ...id });
	assert.match(plain(view), /Waiting/);
	const live = view.render(80);
	assert.notEqual(view.render(80), live);
	transcript.apply({ type: "message.delta", text: "First response", ...id });
	assert.match(plain(view), /First response/);
	transcript.apply({
		type: "message.complete", text: "Canonical response",
		tokens: 12, iterations: 1, toolCalls: 0, cancelled: false, ...id,
	});
	const completed = view.render(80);
	assert.match(plain(view), /Canonical response/);
	assert.doesNotMatch(plain(view), /Waiting|First response/);
	assert.notEqual(completed, settled);
	assert.equal(view.render(80), completed);
});

test("the progress shortcut stops targeting work once it leaves retained scrollback", () => {
	const view = new TranscriptView();
	const transcript = new Transcript(view, {
		render: () => [], start() {}, stop() {}, invalidate() {},
	});
	const id = { sessionId: "fixture-session", turnId: "fixture-turn" };
	transcript.apply({ type: "message.start", ...id });
	for (let index = 0; index < 3; index++) {
		const tool = `tool-${index}`;
		transcript.apply({ type: "tool.start", id: tool, name: "terminal", args: {}, ...id });
		transcript.apply({ type: "tool.complete", id: tool, name: "terminal", result: "done", isError: false, ...id });
	}
	transcript.apply({
		type: "message.complete", text: "Finished work", tokens: 10,
		iterations: 1, toolCalls: 3, cancelled: false, ...id,
	});
	assert.equal(transcript.toggleLastTool(), true);
	for (let index = 0; index < 2_001; index++) transcript.addUser(`Later prompt ${index}`);
	assert.equal(transcript.toggleLastTool(), false);
});

test("finished transcript blocks reuse rendered rows until content, width, or skin changes", () => {
	const blocks: Component[] = [
		new AssistantTurn("A **response**"),
		new UserTurn("A prompt"),
		new Notice("done"),
	];
	const tool = new ToolTurn("read_file", { path: "a.py" }, { frame: (frames) => frames[0] ?? "" });
	tool.settle({ text: "content", backendTruncated: false, locallyTruncated: false }, "success");
	blocks.push(tool);
	for (const block of blocks) {
		const first = block.render(80);
		assert.equal(block.render(80), first, "unchanged block reuses the same rows");
		assert.notEqual(block.render(79), first, "width changes invalidate the cached rows");
		assert.equal(block.render(80), first, "split-layout measurement widths do not evict the visible width");
		block.invalidate();
		assert.notEqual(block.render(80), first, "theme invalidation rebuilds the rows");
	}
	const assistant = blocks[0] as AssistantTurn;
	const prior = assistant.render(80);
	assistant.append(" more");
	assert.notEqual(assistant.render(80), prior);
});

test("streamed deltas keep a split escape tail out of the visible text", () => {
	// Untrusted output can split an OSC title across two deltas. The carry
	// holds the incomplete sequence until its terminator arrives, so no part
	// of the title is ever shown.
	const turn = new AssistantTurn("");
	turn.append("visible ");
	turn.append("\x1b]0;hostile-title");
	assert.match(plain(turn), /visible/);
	assert.doesNotMatch(plain(turn), /hostile-title/);
	turn.append("\x07 tail");
	const out = plain(turn);
	assert.match(out, /visible\s+tail/);
	assert.doesNotMatch(out, /hostile-title/);
	assert.equal(turn.getText(), "visible \x1b]0;hostile-title\x07 tail", "raw text is preserved verbatim");
});

test("a streaming marker reuses the rendered prose between content changes", () => {
	let phase = 0;
	const turn = new AssistantTurn("First paragraph.\n\nSecond paragraph.", {
		frame: (frames) => frames[phase] ?? "",
	});
	turn.setStreaming(true);
	const before = turn.render(80);
	assert.equal(turn.render(80), before);
	phase = 1;
	const animated = turn.render(80);
	assert.equal(animated.filter((line, index) => line !== before[index]).length, 1);
	assert.match(plain(turn), /Second paragraph/);
	turn.append("\n\nMore arrives.");
	assert.match(plain(turn), /More arrives/);
	turn.setStreaming(false);
	assert.notDeepEqual(turn.render(80), animated);
});

test("coalesced deltas and the final canonical text never lose or duplicate content", () => {
	const turn = new AssistantTurn("");
	turn.append("one ");
	turn.append("two ");
	turn.append("three");
	assert.match(plain(turn), /one two three/);
	// Canonical reconciliation is synchronous, even with a flush scheduled.
	turn.append(" stale");
	turn.setText("canonical answer");
	const out = plain(turn);
	assert.match(out, /canonical answer/);
	assert.doesNotMatch(out, /stale/);
});
