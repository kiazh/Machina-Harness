// The transcript stays on one canvas: user prompts get one surface block,
// assistant prose and tool work do not paint their own bands. This keeps the
// colour count low after the sidebar moved context out of the transcript.

import assert from "node:assert/strict";
import { test } from "node:test";
import { AssistantTurn } from "../src/components/AssistantTurn.ts";
import { ToolTurn } from "../src/components/ToolTurn.ts";

const ACTIVITY = { frame: (frames: readonly string[]) => frames[0] ?? "" };

test("assistant prose does not paint a surface band", () => {
	const raw = new AssistantTurn("hello").render(80).join("\n");
	assert.ok(!raw.includes("\x1b[48;"), "assistant rows stay on the canvas");
});

test("tool work does not paint an outcome band", () => {
	for (const outcome of ["success", "error"] as const) {
		const tool = new ToolTurn("terminal", { command: "true" }, ACTIVITY);
		tool.settle({ text: "ok", backendTruncated: false, locallyTruncated: false }, outcome);
		const raw = tool.render(80).join("\n");
		assert.ok(!raw.includes("\x1b[48;"), `${outcome} rows stay on the canvas`);
	}
});
