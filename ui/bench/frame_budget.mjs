// Full-frame budget benchmark for the terminal UI.
//
// Run from ui/:
//   node bench/frame_budget.mjs
//
// Adds 200 assistant messages, renders the full 120x40 frame 100 times, and
// reports median/p95/worst frame time. A 50fps stream budget is 20ms; the
// ambient footer ripple runs at 33ms and the activity glyph at 50ms.

import { referenceFixture } from "../test/support/reference.ts";

const fixture = await referenceFixture(120, 40, { approval: false });
const transcript = fixture.app.transcript;
const body = Array.from({ length: 20 }, (_, index) => `Paragraph ${index} with **bold** and \`code\`.\n`).join("\n");
for (let index = 0; index < 200; index += 1) {
	transcript.addMarkdown(`## Section ${index}\n\n${body}`);
}
fixture.tui.renderNow(true);

const samples = [];
for (let index = 0; index < 100; index += 1) {
	const started = performance.now();
	fixture.tui.renderNow(true);
	samples.push(performance.now() - started);
}
samples.sort((left, right) => left - right);
const at = (fraction) => samples[Math.min(samples.length - 1, Math.floor(samples.length * fraction))];
console.log(JSON.stringify({
	rows: fixture.tui.getScreenLines().length,
	frames: samples.length,
	p50_ms: Number(at(0.5).toFixed(2)),
	p95_ms: Number(at(0.95).toFixed(2)),
	max_ms: Number(at(1).toFixed(2)),
	stream_budget_ms: 20,
}, null, 2));
await fixture.app.exit();
