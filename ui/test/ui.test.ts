import assert from "node:assert/strict";
import { test } from "node:test";
import { type Component, Container, stripTerminalSequences, visibleWidth } from "@earendil-works/pi-tui";
import { helpText, parseCommand } from "../src/commands.ts";
import { Footer, Notice, ToolTurn, UserTurn } from "../src/components.ts";
import { TurnSummary } from "../src/components/TurnSummary.ts";
import { styleDiffLine } from "../src/components/DiffBlock.ts";
import { formatToolArgs } from "../src/components/ToolTurn.ts";
import { AnimationCoordinator, type ActivitySource } from "../src/design/motion.ts";
import { SLASH_COMMANDS } from "../src/features/index.ts";
import type { GatewayEvent } from "../src/protocol.ts";
import { Transcript } from "../src/transcript.ts";

class FakeSpinner implements Component {
	running = false;
	start(): void {
		this.running = true;
	}
	stop(): void {
		this.running = false;
	}
	render(): string[] {
		return ["(spinner)"];
	}
	invalidate(): void {}
}

const ev = (e: Record<string, unknown>) => ({ sessionId: "s", turnId: "t", ...e }) as GatewayEvent;

/** Static frame source for pure widget rendering (no coordinator timer). */
const staticActivity: ActivitySource = { frame: (frames) => frames[0] ?? "" };

function plain(component: Component, width = 60): string {
	return component
		.render(width)
		.map((line) => stripTerminalSequences(line))
		.join("\n");
}

test("learning square stays at the right edge, pulses briefly and coalesces frequent updates", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, false);
	const footer = new Footer(coordinator);
	t.after(() => {
		footer.dispose();
		coordinator.dispose();
	});
	const idle = plain(footer, 80);
	assert.match(idle, /□$/);
	assert.equal(footer.pulseGrowth(), true);
	const initialStyled = footer.render(80)[0];
	const initial = plain(footer, 80);
	assert.notEqual(initial, idle);
	t.mock.timers.tick(200);
	const advanced = plain(footer, 80);
	assert.equal(advanced, initial, "learning square keeps the same shape and position");
	assert.notEqual(footer.render(80)[0], initialStyled, "learning square brightness pulses");
	assert.equal(footer.pulseGrowth(), false);
	assert.equal(plain(footer, 80), advanced, "a burst never restarts the animation");
	for (const width of [1, 2, 20, 40, 80, 120]) {
		const lines = footer.render(width);
		assert.equal(lines.length, 1);
		assert.equal(visibleWidth(lines[0]!), width);
		assert.match(stripTerminalSequences(lines[0]!), /[□▪■▣]$/);
		assert.ok(lines.every(line => visibleWidth(line) <= width));
	}
	t.mock.timers.tick(1000);
	assert.equal(plain(footer, 80), idle);
	const settled = renders;
	t.mock.timers.tick(20000);
	assert.equal(renders, settled, "no background rendering while idle");
	assert.equal(footer.pulseGrowth(), false);
	t.mock.timers.tick(10000);
	assert.equal(footer.pulseGrowth(), true);
	footer.dispose();
	coordinator.dispose();
	const stopped = renders;
	t.mock.timers.tick(2000);
	assert.equal(renders, stopped);
});

test("reduced motion keeps learning feedback static and clears it without animation", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, true);
	const footer = new Footer(coordinator);
	t.after(() => {
		footer.dispose();
		coordinator.dispose();
	});
	footer.pulseGrowth();
	const initial = plain(footer, 40);
	t.mock.timers.tick(400);
	assert.equal(plain(footer, 40), initial);
	t.mock.timers.tick(1000);
	assert.match(plain(footer, 40), /□$/);
	assert.equal(coordinator.timerCount, 0, "no repeating frame timer in reduced motion");
});

test("parseCommand recognizes canonical commands and plain prompts", () => {
	assert.deepEqual(parseCommand("/new  My title "), { name: "new", args: "My title" });
	assert.deepEqual(parseCommand("/quit"), { name: "quit", args: "" });
	assert.deepEqual(parseCommand("/MODELS openai/gpt-4o"), { name: "models", args: "openai/gpt-4o" });
	assert.equal(parseCommand("explain /etc/hosts"), undefined);
	assert.equal(parseCommand("//not a command"), undefined);
	assert.equal(parseCommand("/"), undefined);
});

test("every registered command parses back to itself", () => {
	for (const command of SLASH_COMMANDS) {
		assert.deepEqual(parseCommand(`/${command.name}`), { name: command.name, args: "" }, command.name);
	}
});

test("help lists every command by category", () => {
	const help = helpText(SLASH_COMMANDS);
	for (const command of SLASH_COMMANDS) assert.match(help, new RegExp(`/${command.name}\\b`));
	assert.match(help, /^Chat$/m);
	assert.match(help, /^ {2}\/activity {2}\/changes/m, "commands are separated for scanning");
	assert.match(help, /^Sessions$/m);
	assert.match(help, /\n\nSessions\n/, "categories have breathing room");
	assert.ok(help.length < 2500, `help is too long: ${help.length} chars`);
	assert.doesNotMatch(help, /^Other$/m, "every command has a category");
});

test("every command and alias resolves to a detail view", () => {
	for (const command of SLASH_COMMANDS) {
		const detail = helpText(SLASH_COMMANDS, command.name);
		assert.match(detail, new RegExp(`^/${command.name}\\b`), command.name);
		assert.notEqual(detail, `Unknown command /${command.name}. Type /help for the list.`);
	}
	for (const command of SLASH_COMMANDS) {
		for (const alias of (command as { aliases?: string[] }).aliases ?? []) {
			const detail = helpText(SLASH_COMMANDS, alias);
			assert.match(detail, new RegExp(`^/${command.name}\\b`), alias);
		}
	}
});

test("help <command> returns usage, aliases, description, and options", () => {
	const help = helpText(SLASH_COMMANDS, "model");
	assert.match(help, /^\/models /m);
	assert.match(help, /Models/);
	assert.match(help, /aliases: \/model/);
	assert.match(help, /Pick a concrete model/);
	assert.match(help, /\n\nOptions:/, "detail sections are separated");
	assert.match(help, /^- catalog/m, "options render as a list");
});

test("a streamed turn renders text, a tool card and a final summary", () => {
	const view = new Container();
	const spinner = new FakeSpinner();
	const transcript = new Transcript(view, spinner);

	transcript.addUser("read a.py");
	transcript.apply(ev({ type: "message.start" }));
	assert.ok(spinner.running, "spinner shows while waiting");

	transcript.apply(ev({ type: "message.delta", text: "Let me " }));
	transcript.apply(ev({ type: "message.delta", text: "look." }));
	assert.ok(!spinner.running, "spinner hides once text arrives");

	transcript.apply(ev({ type: "tool.start", id: "1", name: "read_file", args: { path: "a.py" } }));
	transcript.apply(ev({ type: "tool.complete", id: "1", name: "read_file", result: "print('hi')", isError: false }));
	transcript.apply(ev({ type: "message.delta", text: "It prints hi." }));
	const summary = transcript.apply(
		ev({ type: "message.complete", text: "It prints hi.", tokens: 120, iterations: 2, toolCalls: 1, cancelled: false }),
	);

	assert.deepEqual(summary, { tokens: 120, cancelled: false });
	const out = plain(view);
	assert.match(out, /read a\.py/);
	assert.match(out, /\+ 1 thought, 1 read/, "the finished turn collapses into one row");
	assert.match(out, /It prints hi\./);
	assert.doesNotMatch(out, /Let me look\./, "the thought is folded away");
	assert.doesNotMatch(out, /✔ Read file a\.py/, "the tool card is folded away");
	assert.equal(out.match(/It prints hi\./g)?.length, 1, "final text is not duplicated");
	assert.doesNotMatch(out, /\(spinner\)/);
	assert.equal(transcript.toggleLastTool(), true);
	const expanded = plain(view);
	assert.match(expanded, /Thought/);
	assert.match(expanded, /Let me look\./);
	assert.match(expanded, /✔ Read file a\.py/);
	assert.match(expanded, /print\('hi'\)/);
});

test("toggleLastTool expands and collapses the newest tool card", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	assert.equal(transcript.toggleLastTool(), false);
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "tool.start", id: "1", name: "terminal", args: { command: "pytest" } }));
	transcript.apply(ev({ type: "tool.complete", id: "1", name: "terminal", result: "one\ntwo\nthree", isError: false }));
	assert.doesNotMatch(plain(view), /three/);
	assert.equal(transcript.toggleLastTool(), true);
	assert.match(plain(view), /three/);
	assert.equal(transcript.toggleLastTool(), true);
	assert.doesNotMatch(plain(view), /three/);
});

test("a withheld redaction tail reconciles exactly once (AH-AUDIT-027)", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "message.delta", text: "Hello " }));
	// The canonical final extends the displayed deltas by the flushed tail.
	const summary = transcript.apply(
		ev({ type: "message.complete", text: "Hello world", tokens: 5, iterations: 1, toolCalls: 0, cancelled: false }),
	);
	assert.deepEqual(summary, { tokens: 5, cancelled: false });
	const out = plain(view);
	assert.match(out, /Hello world/);
	assert.equal(out.match(/Hello /g)?.length, 1, "tail appended exactly once, never duplicated");
});

test("message.stopping is non-terminal (AH-AUDIT-028)", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.apply(ev({ type: "message.start" }));
	const summary = transcript.apply(ev({ type: "message.stopping", reason: "cancelled" }));
	assert.equal(summary, undefined, "stopping emits no terminal summary");
	assert.match(plain(view), /Stopping/);
});

test("a reply with no streamed text still shows the final answer", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(
		ev({ type: "message.complete", text: "LLM provider error: 401", tokens: 0, iterations: 1, toolCalls: 0, cancelled: false }),
	);
	assert.match(plain(view), /LLM provider error: 401/);
});

test("cancelling marks unfinished tools interrupted and says so", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "tool.start", id: "1", name: "terminal", args: { command: "pytest" } }));
	const summary = transcript.apply(
		ev({ type: "message.complete", text: "", tokens: 0, iterations: 0, toolCalls: 0, cancelled: true }),
	);
	assert.equal(summary?.cancelled, true);
	const out = plain(view);
	assert.match(out, /\+ 1 command/, "the interrupted tool is folded into the turn row");
	assert.match(out, /Stopped\./);
	assert.doesNotMatch(out, /✔ Shell/, "interruption is a presentation fact, never success");
	assert.equal(transcript.toggleLastTool(), true);
	const expanded = plain(view);
	assert.match(expanded, /○ Shell pytest/);
	assert.match(expanded, /interrupted; outcome unknown/);
});

test("a normal completion marks unfinished tools unknown, never success or interrupted", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "tool.start", id: "1", name: "terminal", args: { command: "pytest" } }));
	const summary = transcript.apply(
		ev({ type: "message.complete", text: "", tokens: 10, iterations: 1, toolCalls: 1, cancelled: false }),
	);
	assert.equal(summary?.cancelled, false);
	const out = plain(view);
	assert.match(out, /\+ 1 command/, "the unfinished tool is folded into the turn row");
	assert.doesNotMatch(out, /interrupted/, "unfinished tool is not marked interrupted on normal completion");
	assert.doesNotMatch(out, /Stopped\./, "no cancellation notice on normal completion");
	assert.equal(transcript.toggleLastTool(), true);
	const expanded = plain(view);
	assert.match(expanded, /\? Shell pytest/);
	assert.match(expanded, /completion not reported/, "missing completion is honestly unknown");
	assert.doesNotMatch(expanded, /✔ Shell/, "missing completion is never success");
});

test("replay renders stored history", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.replay([
		{ role: "user", content: "hello" },
		{ role: "tool", tool: "web_search", content: "3 results" },
		{ role: "assistant", content: "**Hi** there" },
	]);
	const out = plain(view);
	assert.match(out, /hello/);
	assert.match(out, /\+ 1 tool/, "replayed work is collapsed");
	assert.match(out, /Hi there/);
	assert.doesNotMatch(out, /web_search/);
	assert.equal(transcript.toggleLastTool(), true);
	assert.match(plain(view), /web_search/);
	assert.equal(transcript.toggleLastTool(), true);
	assert.match(plain(view), /3 results/);
});

test("every widget respects the render width", async () => {
	const { Picker, header } = await import("../src/components.ts");
	const card = new ToolTurn("search_files", { pattern: "x".repeat(200) }, staticActivity);
	card.settle(
		{ text: `${"long line ".repeat(40)}\n${Array.from({ length: 20 }, (_, i) => `row ${i}`).join("\n")}`, backendTruncated: false, locallyTruncated: false },
		"success",
	);
	const widthCoordinator = new AnimationCoordinator(() => {}, false);
	const footer = new Footer(widthCoordinator);
	Object.assign(footer, { cwd: "C:\\Users\\someone\\a\\very\\long\\path\\to\\a\\project", branch: "main", model: "anthropic/claude-3.5-sonnet", contextTokens: 123456 });
	const picker = new Picker("Sessions", [{ value: "a", label: "session-a" }, { value: "b", label: "session-b" }], () => {}, () => {});

	for (const width of [20, 40, 80, 120]) {
		for (const line of [...card.render(width), ...footer.render(width), ...picker.render(width), ...header("0.1.0").render(width)]) {
			assert.ok(visibleWidth(line) <= width, `line wider than ${width}: ${stripTerminalSequences(line)}`);
		}
	}
	assert.match(plain(card, 80), /more lines/, "long results are truncated");
	assert.match(plain(footer.chatStatus, 120), /123\.5K tokens/);
	assert.match(plain(picker, 80), /Sessions/);
	assert.doesNotMatch(
		picker.render(80).map((line) => stripTerminalSequences(line)).join("\n"),
		/[╭╮╰╯│]/,
		"menu is borderless",
	);
});

test("formatToolArgs summarizes arguments", () => {
	assert.equal(formatToolArgs({ path: "a.py", limit: 20, flags: ["-n"] }), 'path=a.py, limit=20, flags=["-n"]');
});

test("assistant output is clean prose and respects width", async () => {
	const { AssistantTurn, header } = await import("../src/components.ts");
	const message = new AssistantTurn("hello **world**");
	message.append(" more");
	for (const width of [20, 40, 80, 120]) {
		for (const line of message.render(width)) {
			assert.ok(visibleWidth(line) <= width, `line wider than ${width}`);
		}
	}
	const rendered = plain(message, 80);
	assert.match(rendered, /hello/);
	assert.doesNotMatch(rendered, /[┌┐└┘│]/);
	assert.match(rendered, /hello world/);
	assert.doesNotMatch(rendered, /[┌┐└┘│]/);
	const banner = plain(header("0.1.0"), 80);
	assert.match(banner, /MACHINA/);
	assert.doesNotMatch(banner, /─/);
});

test("a long turn collapses its work and leaves the final answer visible", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.addUser("ship it");
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "message.delta", text: "Let me inspect first." }));
	for (let index = 0; index < 3; index++) {
		transcript.apply(ev({ type: "tool.start", id: `t${index}`, name: "terminal", args: { command: `step-${index}` } }));
		transcript.apply(ev({ type: "tool.complete", id: `t${index}`, name: "terminal", result: `out-${index}`, isError: false }));
	}
	transcript.apply(ev({ type: "message.delta", text: "Everything passed." }));
	transcript.apply(ev({
		type: "message.complete",
		text: "Everything passed.",
		tokens: 5,
		iterations: 1,
		toolCalls: 3,
		cancelled: false,
	}));
	const collapsed = plain(view, 80);
	assert.match(collapsed, /3 commands/);
	assert.match(collapsed, /Everything passed\./);
	assert.doesNotMatch(collapsed, /Let me inspect first/);
	assert.doesNotMatch(collapsed, /step-0/);
	assert.equal(transcript.toggleLastTool(), true);
	const expanded = plain(view, 80);
	assert.match(expanded, /Thought/);
	assert.match(expanded, /Let me inspect first/);
	assert.match(expanded, /Shell step-0/);
});

test("turn summary shows average tokens per second beside total tokens", () => {
	const text = plain(new TurnSummary({ elapsedMs: 2000, tools: 1, tokens: 100, cancelled: false }), 80);
	assert.match(text, /100 tokens/);
	assert.match(text, /50 tok\/s/);
	const withOutput = plain(new TurnSummary({ elapsedMs: 2000, tools: 1, tokens: 10_000, completionTokens: 100, cancelled: false }), 80);
	assert.match(withOutput, /10k tokens/);
	assert.match(withOutput, /100 out/);
	assert.match(withOutput, /50 tok\/s/, "rate uses generated tokens, not prompt tokens");
});

test("a thought row expands and collapses on click", async () => {
	const { AssistantTurn } = await import("../src/components/AssistantTurn.ts");
	const { ThoughtTurn } = await import("../src/components/ThoughtTurn.ts");
	const thought = new ThoughtTurn(new AssistantTurn("I should inspect the installer."));
	const expanded = plain(thought, 80);
	assert.match(expanded, /Thought/);
	assert.doesNotMatch(expanded, /Thought ·/);
	assert.match(expanded, /I should inspect the installer\./);
	assert.equal(thought.handleMouse({ type: "click", button: "left", x: 0, y: 0 } as never)?.handled, true);
	const collapsed = plain(thought, 80);
	assert.doesNotMatch(collapsed, /I should inspect/);
	assert.equal(thought.handleMouse({ type: "click", button: "left", x: 0, y: 0 } as never)?.handled, true);
	assert.match(plain(thought, 80), /I should inspect the installer\./);
});

test("a short turn collapses and expands like a longer one", () => {
	const view = new Container();
	const transcript = new Transcript(view, new FakeSpinner());
	transcript.addUser("check it");
	transcript.apply(ev({ type: "message.start" }));
	transcript.apply(ev({ type: "tool.start", id: "one", name: "read_file", args: { path: "a.py" } }));
	transcript.apply(ev({ type: "tool.complete", id: "one", name: "read_file", result: "ok", isError: false }));
	transcript.apply(ev({ type: "message.complete", text: "Looks good.", tokens: 2, iterations: 1, toolCalls: 1, cancelled: false }));
	const out = plain(view, 80);
	assert.match(out, /\+ 1 read/);
	assert.doesNotMatch(out, /Read file a\.py/);
	assert.equal(transcript.toggleLastTool(), true);
	assert.match(plain(view, 80), /Read file a\.py/);
});

test("user turns are plain dim-prefixed text without boxes", async () => {
	const { UserTurn } = await import("../src/components.ts");
	const user = new UserTurn("read a.py\nsecond line");
	const out = plain(user, 40);
	assert.match(out, /❯ read a\.py/);
	assert.match(out, /second line/);
	assert.doesNotMatch(out, /[┌┐└┘│]/);
	for (const line of user.render(40)) assert.ok(visibleWidth(line) <= 40);
});

test("transcript blocks leave a margin row so corners never touch", async () => {
	const { AssistantTurn, Notice, ToolTurn, UserTurn } = await import("../src/components.ts");
	const card = new ToolTurn("read_file", { path: "a.py" }, staticActivity);
	const blocks = [
		new UserTurn("hello"),
		new AssistantTurn("hi **there**"),
		new Notice("a note", "plain"),
		card,
	];
	for (const block of blocks) {
		const lines = block.render(80).map((line) => stripTerminalSequences(line));
		assert.equal(lines[0], "", `${block.constructor.name} opens with a blank margin row`);
		assert.ok(lines.length > 1, `${block.constructor.name} still renders content after the margin`);
	}
	const tool = new ToolTurn("search_files", { pattern: "x" }, staticActivity);
	tool.settle({ text: "ok", backendTruncated: false, locallyTruncated: false }, "success");
	for (const line of tool.render(40)) assert.ok(visibleWidth(line) <= 40, "margin row respects width");
});

test("codex-style diff coloring marks additions and deletions", () => {
	assert.match(styleDiffLine("+ added"), /added/);
	assert.match(styleDiffLine("- removed"), /removed/);
	assert.match(styleDiffLine("@@ -1 +1 @@"), /@@/);
	assert.equal(stripTerminalSequences(styleDiffLine("+ added")), "+ added");
	assert.notEqual(styleDiffLine("+ added"), "+ added", "additions carry color");
	assert.notEqual(styleDiffLine("- removed"), "- removed", "deletions carry color");
	assert.equal(stripTerminalSequences(styleDiffLine("  context")), "  context");
	assert.equal(styleDiffLine("  context").length > 0, true);
});

test("key hints join bold labels with dot separators", async () => {
	const { hintLine } = await import("../src/format.ts");
	const out = hintLine([
		["Enter", "send"],
		["Esc", "stop"],
	]);
	assert.match(out, /Enter/);
	assert.match(out, /send/);
	assert.match(out, /·/);
	assert.equal(stripTerminalSequences(out), "Enter send · Esc stop");
});

test("fill repair keeps background after nested resets", async () => {
	const { repairFill } = await import("../src/theme.ts");
	// Simulate a Box-filled line containing a nested pill (bg open … reset).
	const nested = `ab\x1b[48;2;250;178;131mCD\x1b[49m  `;
	const filled = `\x1b[48;2;10;10;10m${nested}\x1b[49m`;
	const out = repairFill("userBg", filled);
	assert.equal(stripTerminalSequences(out), stripTerminalSequences(filled));
	const opens = out.split("\x1b[48;2;").length - 1;
	assert.ok(opens >= 2, "fill background is re-asserted after the nested reset");
	assert.ok(out.endsWith("\x1b[49m"));
});

test("selected rows paint an accent background pill", async () => {
	const { selectListTheme } = await import("../src/theme.ts");
	const row = selectListTheme.selectedText("model");
	assert.match(stripTerminalSequences(row), /model/);
	assert.ok(row.includes("\x1b[48;2;") || row.includes("\x1b[48;5;"), "selection carries a background fill in the terminal's color mode");
});

test("selection bars recognize the active selection and preserve foreground styling", async () => {
	const { isSelectionRow, selectionBar, selectListTheme } = await import("../src/theme.ts");
	for (const fill of ["\x1b[48;2;1;2;3m", "\x1b[48;5;123m"]) {
		const row = `${fill}\x1b[38;5;7malpha\x1b[49m`;
		assert.equal(isSelectionRow(row), false, "ordinary filled menu rows are not selections");
		assert.equal(isSelectionRow(selectListTheme.selectedText("alpha")), true);
		const bar = selectionBar(row, 40);
		assert.equal(visibleWidth(bar), 40);
		assert.equal(stripTerminalSequences(bar), `alpha${" ".repeat(35)}`);
		assert.ok(!bar.includes(fill), "the old partial background is removed before repainting");
		assert.ok(bar.includes("\x1b[38;5;7m"), "foreground styling survives");
	}
	assert.equal(isSelectionRow("\x1b[38;5;123malpha"), false);
});

test("picker menu is a docked codex-style list with a full-width bar", async () => {
	const { Picker } = await import("../src/components.ts");
	const picker = new Picker("Models", [{ value: "a", label: "alpha" }, { value: "b", label: "beta-longer" }], () => {}, () => {});
	const lines = picker.render(40).map((line) => stripTerminalSequences(line));
	assert.match(lines[0] ?? "", /Models/);
	assert.match(lines.at(-1) ?? "", /enter select · esc back/);
	const bar = lines.find((line) => line.includes("alpha")) ?? "";
	assert.equal(visibleWidth(bar), 40, "selected row spans the full width");
	assert.match(lines.join("\n"), /beta-longer/);
});

test("slash menu opens above the input", async () => {
	const { ComposerBox, popAbove } = await import("../src/components.ts");
	assert.deepEqual(popAbove(["t", "b", "p1", "p2"], 2), ["p1", "p2", "t", "b"]);
	assert.deepEqual(popAbove(["t", "b"], 0), ["t", "b"]);
	assert.deepEqual(popAbove(["t"], 5), ["t"]);

	const { editorTheme } = await import("../src/theme.ts");
	const tui = { terminal: { rows: 40 }, requestRender() {}, invalidate() {} } as never;
	const box = new ComposerBox(tui, editorTheme, { paddingX: 1 });
	box.editor.setAutocompleteProvider({
		triggerCharacters: ["/"],
		getSuggestions: async () => ({
			items: [
				{ value: "help", label: "help", description: "Show help" },
				{ value: "new", label: "new", description: "New session" },
			],
			prefix: "/",
		}),
		applyCompletion: (lines: string[]) => ({ lines, cursorLine: 0, cursorCol: 1 }),
	} as never);
	box.editor.handleInput("/");
	let popupRow = -1;
	let inputRow = -1;
	for (let i = 0; i < 30; i++) {
		await new Promise((r) => setTimeout(r, 100));
		const rows = box.render(60).map((line) => stripTerminalSequences(line));
		popupRow = rows.findIndex((line) => line.includes("Show help"));
		inputRow = rows.findIndex((line) => line.includes("❯"));
		if (popupRow !== -1 && inputRow !== -1) break;
	}
	assert.ok(popupRow !== -1, "menu opened");
	assert.ok(inputRow !== -1, "input rendered");
	assert.ok(popupRow < inputRow, "menu renders above the input");
	const press = {
		type: "press", button: "left", x: 6, y: popupRow,
		screenX: 6, screenY: popupRow, width: 60, height: 10,
		shift: false, alt: false, ctrl: false,
	} as never;
	const res = box.handleMouse(press);
	assert.ok(res && res.handled, "menu click is handled");
});

for (const command of ["delegate", "delete"]) test(`clicking ${command} in the slash menu opens its flow immediately`, async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { ArgumentAwareAutocompleteProvider } = await import("../src/autocomplete.ts");
	const { editorTheme } = await import("../src/theme.ts");
	const box = new ComposerBox({ terminal: { rows: 40 }, requestRender() {} } as never, editorTheme);
	box.editor.setAutocompleteProvider(new ArgumentAwareAutocompleteProvider([
		{ name: command, description: "Choose items" },
	], process.cwd()));
	const submitted: string[] = [];
	box.editor.onSubmit = text => { submitted.push(text.trim()); };
	box.editor.handleInput("/");
	for (let i = 0; i < 30 && !box.editor.isShowingAutocomplete(); i++) {
		await new Promise(resolve => setTimeout(resolve, 20));
	}
	const rows = box.render(60).map(stripTerminalSequences);
	const y = rows.findIndex(row => row.includes("Choose items"));
	assert.ok(y >= 0);
	const x = rows[y]!.indexOf(command);
	box.handleMouse({ type: "click", button: "left", x, y, screenX: x, screenY: y, width: 60, height: rows.length, shift: false, alt: false, ctrl: false });
	assert.deepEqual(submitted, [`/${command}`]);
});

test("codex skin ships with the clones", async () => {
	const { SKIN_NAMES, skinDescription } = await import("../src/theme.ts");
	assert.ok(SKIN_NAMES.includes("codex"));
	assert.match(skinDescription("codex"), /codex/i);
});

test("composer is a raised input dock with one accent marker", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme } = await import("../src/theme.ts");
	const composer = new ComposerBox({ terminal: { rows: 40 } } as never, editorTheme);
	assert.equal(stripTerminalSequences(composer.editor.renderTopBorder(40, 0)), "");
	assert.equal(stripTerminalSequences(composer.editor.renderBottomBorder(40, 0)), "");
	assert.match(stripTerminalSequences(composer.editor.renderTopBorder(40, 3)), /↑ 3 more/);
	for (const width of [20, 40, 80]) {
		for (const line of composer.render(width)) {
			assert.ok(visibleWidth(line) <= width, `line wider than ${width}`);
		}
	}
	const rows = composer.render(80).map((line) => stripTerminalSequences(line));
	assert.doesNotMatch(rows.join("\n"), /Chat input/, "the composer has no title label");
	assert.match(rows[1] ?? "", /^ {4}❯ Ask anything/, "the input row carries the accent marker");
	assert.equal(rows.at(-1)!.trim(), "", "the raised surface ends with one padding row");
	assert.equal(composer.handleMouse({ x: 0, y: 0 } as never), undefined);
	composer.editor.setText("hello");
	const typed = composer.render(80).map((line) => stripTerminalSequences(line));
	assert.doesNotMatch(typed.join("\n"), /Ask anything/, "placeholder hides once typing starts");
	assert.match(typed[1] ?? "", /^ {4}❯ hello/, "the prompt marker and draft share one row");
	assert.equal(typed.length, 3, "one input row, header and padding");
	assert.equal(typed.at(-1)!.trim(), "");
});

test("the queue hint stays readable in narrow panes", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme } = await import("../src/theme.ts");
	const composer = new ComposerBox({ terminal: { rows: 24 } } as never, editorTheme);
	composer.queueing = true;
	assert.equal(composer.render(38).map(stripTerminalSequences)[1]?.trim(), "❯ Queue a message");
	assert.match(composer.render(80).map(stripTerminalSequences)[1] ?? "", /Queue a message · after the current step/);
});

test("composer height follows a height-only resize and keeps the draft", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme } = await import("../src/theme.ts");
	const terminal = { rows: 12 };
	const composer = new ComposerBox({ terminal } as never, editorTheme);
	const draft = "日本語 👩‍💻 café مرحبا";
	composer.editor.setText(draft);
	composer.setMaxRows(1);
	assert.equal(composer.measureRows(40), 3);

	terminal.rows = 11;
	composer.setMaxRows(1);
	assert.equal(composer.measureRows(40), 1);
	assert.equal(composer.editor.getText(), draft);

	terminal.rows = 12;
	composer.setMaxRows(1);
	assert.equal(composer.measureRows(40), 3);
	assert.equal(composer.editor.getText(), draft);
});

test("the composer wraps at its visible edge without dropping draft cells", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme } = await import("../src/theme.ts");
	const composer = new ComposerBox({ terminal: { rows: 24 } } as never, editorTheme);
	const draft = "1234567890".repeat(7);
	composer.editor.setText(draft);
	const rows = composer.render(40).map(stripTerminalSequences);
	const displayed = rows.slice(1, -1).map(row => row.slice(6).trimEnd()).join("");
	assert.equal(displayed, draft);
});

test("composer draft uses theme ink before and after the editor cursor", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme, getSkin, setSkin, theme } = await import("../src/theme.ts");
	const previous = getSkin();
	try {
		for (const skin of ["linen", "lagoon", "afterglow"]) {
			setSkin(skin);
			const composer = new ComposerBox({ terminal: { rows: 40 }, requestRender() {} } as never, editorTheme, { paddingX: 1 });
			composer.editor.setText("hello world");
			for (let i = 0; i < 5; i++) composer.editor.handleInput("\x1b[D");
			const line = composer.render(60).find((row) => row.includes("hello"));
			assert.ok(line, `${skin} renders the draft`);
			const ink = theme.text("x").split("x")[0];
			const head = line.indexOf("hello");
			const reset = line.indexOf("\x1b[0m", head);
			const tail = line.indexOf("orld", reset);
			assert.ok(head > 0 && reset > head && tail > reset, `${skin} renders text around the cursor`);
			assert.ok(line.slice(0, head).includes(ink), `${skin} uses theme ink for typed text`);
			assert.ok(line.slice(reset, tail).includes(ink), `${skin} restores theme ink after the cursor`);
		}
	} finally {
		setSkin(previous);
	}
});

test("light theme composer placeholder uses readable muted ink", async () => {
	const { ComposerBox } = await import("../src/components.ts");
	const { editorTheme, getSkin, setSkin, theme } = await import("../src/theme.ts");
	const previous = getSkin();
	try {
		for (const skin of ["linen", "lagoon"]) {
			setSkin(skin);
			const composer = new ComposerBox({ terminal: { rows: 40 } } as never, editorTheme);
			const line = composer.render(60).find((row) => row.includes("Ask anything"));
			assert.ok(line, `${skin} renders the placeholder`);
			const ink = theme.muted("x").split("x")[0];
			assert.ok(line.slice(0, line.indexOf("Ask anything")).endsWith(ink), `${skin} placeholder uses muted ink`);
		}
	} finally {
		setSkin(previous);
	}
});

test("session header is a quiet context line", async () => {
	const { header } = await import("../src/components.ts");
	const out = plain(header("0.1.0", { model: "gpt-x", provider: "acme", cwd: "/repo", branch: "main" }), 80);
	assert.match(out, /MACHINA/);
	assert.match(out, /repo$/, "the workspace sits quietly on the right");
	assert.doesNotMatch(out, /[┌┐└┘│]/);
});

test("tool turns are one-line activity with honest markers", async () => {
	const { ToolTurn } = await import("../src/components.ts");
	const running = new ToolTurn("terminal", { command: "pytest" }, staticActivity);
	assert.match(plain(running, 60), /Shell/);
	assert.match(plain(running, 60), /running/);
	running.settle({ text: "ok", backendTruncated: false, locallyTruncated: false }, "success");
	assert.match(plain(running, 60), /✔ Shell/);
	const failed = new ToolTurn("terminal", { command: "pytest" }, staticActivity);
	failed.settle({ text: "boom", backendTruncated: false, locallyTruncated: false }, "error");
	assert.match(plain(failed, 60), /✖ Shell/);
	for (const width of [20, 40, 80]) {
		for (const line of failed.render(width)) assert.ok(visibleWidth(line) <= width);
	}
	assert.doesNotMatch(plain(failed, 60), /[┌┐└┘│]/, "tool activity is unframed");
});

test("skins switch palette and art, unknown names throw", async () => {
	const { SKIN_NAMES, getSkin, setSkin, skinArt, skinDescription } = await import("../src/theme.ts");
	assert.ok(SKIN_NAMES.includes("default") && SKIN_NAMES.length >= 5);
	for (const clone of ["tokyonight", "catppuccin", "dracula", "gruvbox", "rosepine", "nord", "everforest", "matrix", "monokai", "github", "solarized", "kanagawa", "palenight", "catppuccin-frappe", "cobalt2", "ayu", "nightowl", "one-dark", "flexoki"]) {
		assert.ok(SKIN_NAMES.includes(clone), `missing theme: ${clone}`);
		assert.ok(skinDescription(clone).length > 0, `${clone} has a description`);
		assert.doesNotMatch(skinDescription(clone), /cloned exactly/);
	}
	const before = getSkin();
	try {
		for (const name of SKIN_NAMES) {
			setSkin(name);
			assert.equal(getSkin(), name);
			assert.ok(skinArt(name).length > 0);
		}
		assert.throws(() => setSkin("nope"), /Unknown skin/);
	} finally {
		setSkin(before);
	}
});

test("transcript blocks re-skin live without losing content", async () => {
	const { getSkin, setSkin } = await import("../src/theme.ts");
	const before = getSkin();
	try {
		const note = new Notice("all systems go", "success");
		const user = new UserTurn("hello");
		const firstPaint = [...note.render(80), ...user.render(80)];
		setSkin("tokyonight");
		note.refreshSkin();
		user.refreshSkin();
		const secondPaint = [...note.render(80), ...user.render(80)];
		assert.deepEqual(
			secondPaint.map((line) => stripTerminalSequences(line)),
			firstPaint.map((line) => stripTerminalSequences(line)),
			"text survives the skin switch",
		);
		const before = note.render(80).map((line) => stripTerminalSequences(line));
		note.refreshSkin();
		assert.deepEqual(
			note.render(80).map((line) => stripTerminalSequences(line)),
			before,
			"re-styling is idempotent (no doubled markers)",
		);
	} finally {
		setSkin(before);
	}
});

test("transcript restyle keeps every block", async () => {
	const container = new Container();
	const transcript = new Transcript(container, new FakeSpinner());
	transcript.addUser("hello");
	transcript.addNotice("working", "plain");
	const count = container.children.length;
	transcript.restyle();
	assert.equal(container.children.length, count, "restyle drops nothing");
});

test("guidance notices read as a clean next-steps column", () => {
	const notice = new Notice("No activity yet.\n\n1. Send a message.\n2. Try /activity again.", "guidance");
	const rendered = notice.render(80);
	const text = rendered.map((line) => stripTerminalSequences(line)).join("\n");
	assert.match(text, /next/);
	assert.match(text, /No activity yet/);
	assert.match(text, /Try \/activity again/);
	assert.doesNotMatch(text, /[┌┐└┘│]/);
	for (const width of [20, 40, 80, 160]) {
		assert.ok(
			notice.render(width).every((line) => visibleWidth(line) <= width),
			`the notice stays inside a ${width}-column pane`,
		);
	}
});

test("every skin keeps its accent roles distinct", async () => {
	const { SKIN_NAMES, skinBase } = await import("../src/theme.ts");
	for (const name of SKIN_NAMES) {
		const base = skinBase(name);
		assert.ok(base, `${name} has a palette`);
		const roles = [base.accent, base.secondary, base.success, base.warning, base.error, base.info].map((h) =>
			h.toLowerCase(),
		);
		assert.equal(new Set(roles).size, roles.length, `${name} reuses a color across roles`);
	}
});

test("V01 multiline user text stays plain and assistant markdown is unframed", async () => {
	const { AssistantTurn, UserTurn } = await import("../src/components.ts");
	const user = new UserTurn("first line\nsecond **not markdown**");
	const rendered = plain(user, 40);
	assert.match(rendered, /❯ first line/);
	assert.match(rendered, /second \*\*not markdown\*\*/);
	assert.doesNotMatch(rendered, /[┌┐└┘│]/);
	const assistant = new AssistantTurn();
	assistant.append("Hello ");
	assistant.append("**world**");
	const aria = plain(assistant, 60);
	assert.match(aria, /world/);
	assert.doesNotMatch(aria, /[┌┐└┘│]/);
	assert.match(aria, /Hello world/, "streamed markdown renders as clean prose");
});

test("V02 tool previews count wrapping with honest local and backend truncation", async () => {
	const { ToolTurn } = await import("../src/components.ts");
	const turn = new ToolTurn("terminal", { command: "npm test" }, staticActivity);
	// Routine successes show two rows and retain an honest omitted count.
	turn.settle(
		{ text: ["r1", "r2", "r3", "r4", "r5", "r6"].join("\n"), backendTruncated: false, locallyTruncated: false },
		"success",
	);
	const out = plain(turn, 80);
	assert.match(out, /✔ Shell/);
	assert.match(out, /r2/);
	assert.doesNotMatch(out, /r3/, "routine preview keeps two physical rows");
	assert.match(out, /… 4 more lines/, "local count covers retained rendered rows only");
	const singular = new ToolTurn("terminal", {}, staticActivity);
	singular.settle({ text: ["a", "b", "c"].join("\n"), backendTruncated: false, locallyTruncated: false }, "success");
	assert.match(plain(singular, 80), /… 1 more line/m, "singular omitted counts read correctly");
	// A long wrapped row counts physical rows, not logical lines.
	const wrapped = new ToolTurn("terminal", {}, staticActivity);
	wrapped.settle({ text: "x".repeat(100), backendTruncated: false, locallyTruncated: false }, "success");
	const narrow = plain(wrapped, 20).split("\n");
	assert.ok(narrow.length > 3, "wrapping expands the physical row count");
	// Backend truncation is reported without inventing an upstream count.
	const truncated = new ToolTurn("terminal", {}, staticActivity);
	truncated.settle({ text: "partial", backendTruncated: true, locallyTruncated: false }, "success");
	const tout = plain(truncated, 60);
	assert.match(tout, /server output truncated/);
	assert.doesNotMatch(tout, /more lines/, "unknown upstream counts are never invented");
	// Empty results invent no preview.
	const empty = new ToolTurn("terminal", {}, staticActivity);
	empty.settle({ text: "", backendTruncated: false, locallyTruncated: false }, "success");
	assert.doesNotMatch(plain(empty, 60), /more lines/);
});

test("V03 diff headers, additions, deletions and whitespace classify correctly", async () => {
	const { DiffBlock } = await import("../src/components/DiffBlock.ts");
	const block = new DiffBlock(
		[
			"diff --git a/f b/f",
			"+++ b/f",
			"--- a/f",
			"@@ -1,2 +1,2 @@",
			"+added",
			"-removed",
			"  context",
			"    indented",
		],
		20,
	);
	const out = plain(block, 80);
	for (const line of ["diff --git", "+++ b/f", "@@", "+added", "-removed", "  context", "    indented"]) {
		assert.match(out, new RegExp(line.replace(/[+]/g, "\\+")));
	}
	assert.match(out, / {4}indented/, "leading whitespace is preserved");
	const styled = block.render(80).join("\n");
	assert.notEqual(styled, plain(block, 80), "diff lines carry semantic styling");
	const bounded = new DiffBlock(["a", "b", "c", "d", "e", "f"]);
	assert.match(plain(bounded, 80), /… 2 more lines/, "default preview keeps four physical rows");
});
