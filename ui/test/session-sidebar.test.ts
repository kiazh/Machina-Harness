import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences } from "@earendil-works/pi-tui";
import { SessionSidebar, type SessionSidebarSnapshot } from "../src/components/SessionSidebar.ts";

function snapshot(overrides: Partial<SessionSidebarSnapshot> = {}): SessionSidebarSnapshot {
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

function text(sidebar: SessionSidebar, width = 32): string {
	return sidebar.render(width).map(stripTerminalSequences).join("\n");
}

test("the rail carries context, subagents and MCP without rules or fills", () => {
	const raw = new SessionSidebar(() => snapshot()).render(32).join("\n");
	assert.ok(raw.includes("\x1b[48;"), "the rail owns a surface distinct from the chat");
	const plain = text(new SessionSidebar(() => snapshot()));
	assert.doesNotMatch(plain, /Housing shortlist/, "the top bar owns the title");
	assert.match(plain, /522\.4K tokens/);
	assert.match(plain, /52% used/);
	assert.match(plain, /1 running · 2 total/);
	assert.match(plain, /researcher: compar/);
	assert.match(plain, /coder: parser fix/, "idle subagents stay visible");
	assert.match(plain, /machina/);
	assert.match(plain, /connected/);
	assert.doesNotMatch(plain, /[│─╭╮╰╯]/);
});

test("the rail stays bounded and hides the main row", () => {
	const family = [
		{ title: "main", main: true, running: false },
		...Array.from({ length: 9 }, (_, index) => ({ title: `worker ${index}`, running: true })),
	];
	const plain = text(new SessionSidebar(() => snapshot({ family })));
	assert.doesNotMatch(plain, /○ main\b/);
	assert.match(plain, /\+3 more/);
	assert.equal(plain.split("\n").filter((line) => line.includes("worker")).length, 6);
});

test("narrow rails render nothing rather than clipping into the chat", () => {
	assert.deepEqual(new SessionSidebar(() => snapshot()).render(7), []);
});
