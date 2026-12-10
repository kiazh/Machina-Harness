import assert from "node:assert/strict";
import { test } from "node:test";
import { Container, stripTerminalSequences, visibleWidth } from "@earendil-works/pi-tui";
import { ICONS } from "../src/design/icons.ts";
import { AnimationCoordinator, reducedMotionFromEnv } from "../src/design/motion.ts";
import { Footer } from "../src/components/Footer.ts";
import type { GatewayEvent } from "../src/protocol.ts";
import { Transcript } from "../src/transcript.ts";

function coordinatorWithCounter(reducedMotion = false): { coordinator: AnimationCoordinator; renders: () => number } {
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, reducedMotion);
	return { coordinator, renders: () => renders };
}

test("the working pulse turns the snowflake through four forms", () => {
	assert.deepEqual([...ICONS.workingFrames], ["✶", "✼", "✽", "✻"]);
	for (const frame of ICONS.workingFrames) assert.equal(visibleWidth(frame), 1, `${frame} must be one cell`);
	assert.equal(new Set(ICONS.workingFrames).size, 4, "four distinct forms animate");
});

test("streaming response renders at 50fps and settles on completion", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => { renders += 1; }, false);
	const view = new Container();
	const spinner = { start() {}, stop() {}, render: () => [], invalidate() {} };
	const transcript = new Transcript(view, spinner, coordinator);
	t.after(() => coordinator.dispose());
	const event = (value: Record<string, unknown>): GatewayEvent => ({ sessionId: "s", turnId: "t", ...value }) as GatewayEvent;
	transcript.apply(event({ type: "message.start" }));
	transcript.apply(event({ type: "message.delta", text: "Hello" }));
	assert.equal(coordinator.timerCount, 1);
	t.mock.timers.tick(19);
	assert.equal(renders, 0, "stream frames wait for the 20ms cadence");
	t.mock.timers.tick(1);
	assert.equal(renders, 1, "stream text repaints at 50fps");
	const rawFirst = view.render(80).join("\n");
	const first = stripTerminalSequences(rawFirst);
	t.mock.timers.tick(50);
	const second = stripTerminalSequences(view.render(80).join("\n"));
	assert.notEqual(second, first, "the snowflake turns while text streams");
	transcript.apply(event({ type: "message.complete", text: "Hello", tokens: 0, cancelled: false }));
	assert.equal(coordinator.timerCount, 0, "completion retires the frame animation");
	const settled = view.render(80).map(stripTerminalSequences).join("\n");
	t.mock.timers.tick(1000);
	assert.equal(view.render(80).map(stripTerminalSequences).join("\n"), settled);
});

test("a long streaming answer stops its redraw timer but continues to show new text", (t) => {
	const coordinator = new AnimationCoordinator(() => {}, false);
	t.after(() => coordinator.dispose());
	const view = new Container();
	const transcript = new Transcript(view, { start() {}, stop() {}, render: () => [], invalidate() {} }, coordinator);
	const event = (text: string): GatewayEvent => ({ sessionId: "s", turnId: "t", type: "message.delta", text }) as GatewayEvent;
	transcript.apply(event("x".repeat(8193)));
	assert.equal(coordinator.size, 0);
	transcript.apply(event("tail"));
	assert.match(view.render(80).map(stripTerminalSequences).join("\n"), /tail/);
});

test("streaming response frame stays still with reduced motion and retires on suspend", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const coordinator = new AnimationCoordinator(() => {}, true);
	const view = new Container();
	const spinner = { start() {}, stop() {}, render: () => [], invalidate() {} };
	const transcript = new Transcript(view, spinner, coordinator);
	t.after(() => coordinator.dispose());
	transcript.apply({ sessionId: "s", turnId: "t", type: "message.delta", text: "Hello" } as GatewayEvent);
	assert.equal(coordinator.timerCount, 0);
	const first = view.render(80).map(stripTerminalSequences).join("\n");
	t.mock.timers.tick(1000);
	assert.equal(view.render(80).map(stripTerminalSequences).join("\n"), first);
	transcript.suspend();
	assert.equal(coordinator.size, 0);
});

test("working footer pulses without relying on thinking or tool subscriptions", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter();
	const footer = new Footer(coordinator);
	t.after(() => { footer.dispose(); coordinator.dispose(); });
	footer.status = "working";
	const rows = footer.chatStatus.render(80).map(stripTerminalSequences);
	assert.equal(rows.length, 1);
	assert.match(rows[0]!, /^ {4}[·∘○◉]{13} {2}esc×2 interrupt +0 tokens \(0%\) {2}$/u);
	assert.match(stripTerminalSequences(footer.render(80)[0]!), /working.*shortcuts/);
	assert.equal(footer.chatStatusRows(), 1);
	footer.contextTokens = 12_400;
	footer.contextPercent = 6.1;
	const [lit] = footer.chatStatus.render(80);
	assert.match(stripTerminalSequences(lit!), /12\.4K tokens \(6%\) {2}$/);
	for (const width of [1, 20, 40, 80, 120]) {
		const [line] = footer.chatStatus.render(width);
		assert.ok(visibleWidth(line!) <= width, `status row wider than ${width}`);
	}
	assert.match(stripTerminalSequences(footer.chatStatus.render(24)[0]!), /esc×2 +12\.4K \(6%\)/);
	footer.compact = true;
	assert.equal(footer.chatStatusRows(), 1, "short viewports keep one live row");
	assert.equal(footer.chatStatus.render(80).length, 1);
	footer.compact = false;
	assert.equal(coordinator.timerCount, 1);
	t.mock.timers.tick(132);
	const [next] = footer.chatStatus.render(80);
	assert.equal(renders(), 4, "working motion redraws every 33ms");
	assert.notEqual(next, lit, "the ripple expands and changes color");
	footer.setChatStatusVisible(false);
	t.mock.timers.tick(132);
	assert.equal(renders(), 4, "hidden status stops requesting frames");
	footer.setChatStatusVisible(true);
	t.mock.timers.tick(33);
	assert.equal(renders(), 5, "returning to chat resumes the animation");
	assert.equal(
		stripTerminalSequences(next!).indexOf("esc×2"),
		stripTerminalSequences(lit!).indexOf("esc×2"),
		"the track keeps the shortcut in place",
	);
	for (const status of ["awaiting_approval", "stopping", "cleanup_pending", "offline", "ready"] as const) {
		footer.status = status;
		assert.equal(coordinator.timerCount, 0, `${status} retires working motion`);
		assert.equal(footer.chatStatusRows(), 1);
		assert.equal(footer.render(80).length, 1);
		assert.match(stripTerminalSequences(footer.render(80)[0]!), /□$/);
		footer.status = "working";
	}
	footer.dispose();
	assert.equal(coordinator.timerCount, 0);
});

test("working and learning share one timer, with static reduced motion", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter();
	const footer = new Footer(coordinator);
	t.after(() => { footer.dispose(); coordinator.dispose(); });
	footer.status = "working";
	footer.pulseGrowth();
	assert.equal(coordinator.timerCount, 1);
	t.mock.timers.tick(800);
	footer.render(80);
	assert.equal(coordinator.size, 1, "learning expires while working continues");
	footer.reducedMotion = true;
	assert.equal(coordinator.timerCount, 0);
	const first = footer.chatStatus.render(80);
	const count = renders();
	t.mock.timers.tick(1000);
	assert.deepEqual(footer.chatStatus.render(80), first);
	assert.equal(renders(), count);
	footer.status = "ready";
	assert.equal(coordinator.size, 0);
});

test("default_activity_stays_one_cell_and_advances_every_50ms", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter();
	t.after(() => coordinator.dispose());
	const activity = coordinator.subscribe("thinking");
	for (const frame of ICONS.toolActiveFrames) assert.equal(visibleWidth(frame), 1);
	assert.equal(coordinator.frame(ICONS.toolActiveFrames), "·");
	t.mock.timers.tick(49);
	assert.equal(renders(), 0, "activity must not request an early frame");
	assert.equal(coordinator.frame(ICONS.toolActiveFrames), "·");
	t.mock.timers.tick(1);
	assert.equal(renders(), 1);
	assert.equal(coordinator.frame(ICONS.toolActiveFrames), "•");
	for (const expected of ["●", "•", "·"]) {
		t.mock.timers.tick(50);
		assert.equal(coordinator.frame(ICONS.toolActiveFrames), expected);
	}
	activity.stop();
	assert.equal(coordinator.timerCount, 0);
	const settled = renders();
	t.mock.timers.tick(6000);
	assert.equal(renders(), settled, "idle activity must stop rendering");
});

test("unchanged_activity_demand_preserves_tick_cadence_until_disposal", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter();
	coordinator.subscribe("thinking", 100);
	t.mock.timers.tick(300);
	assert.equal(renders(), 3, "each elapsed interval must render while demand is stable");
	assert.equal(coordinator.timerCount, 1);
	coordinator.dispose();
	t.mock.timers.tick(300);
	assert.equal(renders(), 3, "disposal cancels the continuing ticker");
	assert.equal(coordinator.timerCount, 0);
});

test("many_activity_sources_use_one_timer", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator } = coordinatorWithCounter();
	t.after(() => coordinator.dispose());
	coordinator.subscribe("thinking", 100);
	coordinator.subscribe("tool:fixture-turn-a:1", 100);
	coordinator.subscribe("tool:fixture-turn-a:2", 100);
	coordinator.subscribe("approval:fixture-session-a:req-1", 220);
	coordinator.subscribe("growth", 200, 800);
	assert.equal(coordinator.size, 5);
	assert.equal(coordinator.timerCount, 1);
	// Frames are fixed-width so labels never shift.
	for (const frame of ICONS.toolActiveFrames) assert.equal(visibleWidth(frame), 1);
	const a = coordinator.frame(ICONS.toolActiveFrames, 100, 1000);
	t.mock.timers.tick(100);
	const b = coordinator.frame(ICONS.toolActiveFrames, 100, 1000);
	assert.notEqual(a, b);
	// A second source started later begins at its own start on the same timer.
	t.mock.timers.tick(50);
	assert.equal(coordinator.frame(ICONS.toolActiveFrames, 100, 1150), ICONS.toolActiveFrames[0]);
});

test("reused_key_old_handle_cannot_stop_new_subscription", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator } = coordinatorWithCounter();
	t.after(() => coordinator.dispose());
	const first = coordinator.subscribe("tool:fixture-turn-a:1", 100);
	const second = coordinator.subscribe("tool:fixture-turn-a:1", 100);
	assert.equal(coordinator.size, 1);
	first.stop();
	assert.equal(coordinator.size, 1, "stale handle must not kill the newer subscription");
	second.stop();
	assert.equal(coordinator.size, 0);
	assert.equal(coordinator.timerCount, 0);
	first.stop();
	assert.equal(coordinator.size, 0, "stop is idempotent");
});

test("dispose_prevents_future_renders", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter();
	coordinator.subscribe("thinking", 100);
	assert.equal(coordinator.timerCount, 1);
	coordinator.dispose();
	assert.equal(coordinator.timerCount, 0);
	assert.equal(coordinator.size, 0);
	const settled = renders();
	t.mock.timers.tick(5000);
	assert.equal(renders(), settled, "no callbacks after dispose");
	const noop = coordinator.subscribe("thinking", 100);
	assert.equal(coordinator.size, 0);
	assert.equal(coordinator.timerCount, 0);
	noop.stop();
});

test("reduced_motion_has_no_frame_timer", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator, renders } = coordinatorWithCounter(true);
	t.after(() => coordinator.dispose());
	coordinator.subscribe("thinking", 100);
	coordinator.subscribe("tool:fixture-turn-a:1", 100);
	assert.equal(coordinator.timerCount, 0, "recurring activity never ticks in reduced motion");
	const first = coordinator.frame(ICONS.toolActiveFrames, 100, 1000);
	t.mock.timers.tick(1000);
	assert.equal(coordinator.frame(ICONS.toolActiveFrames, 100, 1000), first, "static in reduced motion");
	// A finite acknowledgment may use the single one-shot deadline timer.
	const before = renders();
	coordinator.subscribe("growth", 200, 800);
	assert.equal(coordinator.timerCount, 1);
	t.mock.timers.tick(800);
	assert.equal(coordinator.timerCount, 0);
	assert.ok(renders() > before, "final idle render after expiry");
});

test("growth_pulse_expires_and_cooldown_coalesces", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, false);
	const footer = new Footer(coordinator);
	t.after(() => {
		footer.dispose();
		coordinator.dispose();
	});
	const idle = footer.render(80).map((line) => stripTerminalSequences(line)).join("\n");
	assert.match(idle, /□$/);
	assert.equal(footer.pulseGrowth(), true);
	const lit = footer.render(80)[0]!;
	assert.notEqual(stripTerminalSequences(lit), idle);
	t.mock.timers.tick(50);
	const advanced = footer.render(80)[0]!;
	assert.notEqual(advanced, lit, "learning square brightness must pulse");
	assert.equal(stripTerminalSequences(advanced), stripTerminalSequences(lit), "square shape and footer positions stay fixed");
	// A burst of 20 updates never restarts or queues the acknowledgment.
	for (let i = 0; i < 20; i++) assert.equal(footer.pulseGrowth(), false);
	assert.equal(footer.render(80)[0], advanced);
	t.mock.timers.tick(750);
	assert.equal(footer.render(80).map((line) => stripTerminalSequences(line)).join("\n"), idle);
	const settled = renders;
	t.mock.timers.tick(20000);
	assert.equal(renders, settled, "no background rendering while idle");
	assert.equal(footer.pulseGrowth(), false, "cooldown refuses before 30s");
	t.mock.timers.tick(10000);
	assert.equal(footer.pulseGrowth(), true, "cooldown accepts at the 30s boundary");
});

test("growth_dispose_during_pulse_stops_renders", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, false);
	const footer = new Footer(coordinator);
	assert.equal(footer.pulseGrowth(), true);
	footer.dispose();
	coordinator.dispose();
	const settled = renders;
	t.mock.timers.tick(5000);
	assert.equal(renders, settled);
});

test("growth_pulse_reduced_motion_is_static_then_idle", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	let renders = 0;
	const coordinator = new AnimationCoordinator(() => renders++, true);
	const footer = new Footer(coordinator);
	t.after(() => {
		footer.dispose();
		coordinator.dispose();
	});
	footer.pulseGrowth();
	const initial = footer.render(40).map((line) => stripTerminalSequences(line)).join("\n");
	t.mock.timers.tick(400);
	assert.equal(footer.render(40).map((line) => stripTerminalSequences(line)).join("\n"), initial);
	t.mock.timers.tick(1000);
	assert.match(footer.render(40).map((line) => stripTerminalSequences(line)).join("\n"), /□$/);
});

test("footer_keeps_right_edge_on_one_row", (t) => {
	t.mock.timers.enable({ apis: ["Date", "setInterval", "setTimeout"], now: 1000 });
	const { coordinator } = coordinatorWithCounter();
	const footer = new Footer(coordinator);
	t.after(() => {
		footer.dispose();
		coordinator.dispose();
	});
	for (const width of [20, 40, 80, 120]) {
		const lines = footer.render(width);
		assert.equal(lines.length, 1);
		assert.ok(lines.every((line) => visibleWidth(line) <= width));
		assert.match(stripTerminalSequences(lines[0]!), /[□▪■▣]$/);
	}
	footer.model = "codex-model";
	footer.cwd = "/Users/dev/Machina1";
	footer.branch = "main";
	footer.contextTokens = 12400;
	footer.compact = true;
	const narrow = stripTerminalSequences(footer.render(40)[0]!);
	assert.match(stripTerminalSequences(footer.chatStatus.render(40)[0]!), /12\.4K/, "token count survives narrow widths");
	assert.match(narrow, /[□▪■▣]$/, "square stays docked at 40 columns");
});

// F-23: one shared reader for the reduced-motion environment. The legacy
// `AH_UI_REDUCED_MOTION` name keeps working, but an explicit
// `MACHINA_UI_REDUCED_MOTION` value must always win over it.
test("F-23 reducedMotionFromEnv: MACHINA_UI_REDUCED_MOTION wins; AH_UI_REDUCED_MOTION is the fallback", () => {
	const previous = {
		primary: process.env.MACHINA_UI_REDUCED_MOTION,
		legacy: process.env.AH_UI_REDUCED_MOTION,
	};
	try {
		delete process.env.MACHINA_UI_REDUCED_MOTION;
		delete process.env.AH_UI_REDUCED_MOTION;
		assert.equal(reducedMotionFromEnv(process.env), false, "nothing set means animated");
		process.env.AH_UI_REDUCED_MOTION = "1";
		assert.equal(reducedMotionFromEnv(process.env), true, "legacy name applies while primary unset");
		assert.equal(reducedMotionFromEnv(process.env), true, "legacy accepts the truthy spellings");
		process.env.AH_UI_REDUCED_MOTION = "off";
		assert.equal(reducedMotionFromEnv(process.env), false, "legacy 0/false/off stays animated");
		// Explicit primary beats every legacy value, including an affirmative one.
		process.env.AH_UI_REDUCED_MOTION = "1";
		process.env.MACHINA_UI_REDUCED_MOTION = "0";
		assert.equal(reducedMotionFromEnv(process.env), false, "explicit MACHINA_UI_REDUCED_MOTION=0 blocks the legacy fallback");
		process.env.MACHINA_UI_REDUCED_MOTION = "true";
		assert.equal(reducedMotionFromEnv(process.env), true, "primary true applies");
	} finally {
		if (previous.primary === undefined) delete process.env.MACHINA_UI_REDUCED_MOTION;
		else process.env.MACHINA_UI_REDUCED_MOTION = previous.primary;
		if (previous.legacy === undefined) delete process.env.AH_UI_REDUCED_MOTION;
		else process.env.AH_UI_REDUCED_MOTION = previous.legacy;
	}
});
