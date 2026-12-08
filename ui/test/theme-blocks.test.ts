// Colour-block separation: transcript items carry distinct surfaces instead of
// relying on rules. These pin the assistant band and the outcome-tinted tool
// fills so a theme change cannot silently flatten them again.

import assert from "node:assert/strict";
import { test } from "node:test";
import { resetCapabilitiesCache, setCapabilityOverrides } from "@earendil-works/pi-tui";

// Pin truecolor before the theme module reads the terminal capability. The
// production fallback keeps 256-colour terminals readable, but the item-band
// values are designed and asserted in truecolor.
setCapabilityOverrides({ trueColor: true });
resetCapabilitiesCache();
const { AssistantTurn } = await import("../src/components/AssistantTurn.ts");
const { ToolTurn } = await import("../src/components/ToolTurn.ts");
const { getSkin, setOpaqueBackground, setSkin, theme } = await import("../src/theme.ts");

const ACTIVITY = { frame: (frames: readonly string[]) => frames[0] ?? "" };

function fillOf(value: string): string | undefined {
	// eslint-disable-next-line no-control-regex -- SGR fill inspection
	return value.match(/\x1b\[48;[^m]+m/)?.[0];
}

function withTheme(run: () => void): void {
	const previousSkin = getSkin();
	const previousOpaque = true;
	try {
		setOpaqueBackground(previousOpaque);
		run();
	} finally {
		setSkin(previousSkin);
		setOpaqueBackground(previousOpaque);
	}
}

test("assistant prose paints its own surface band", () => {
	withTheme(() => {
		setSkin("codex");
		const raw = new AssistantTurn("hello").render(80).join("\n");
		assert.equal(fillOf(raw), fillOf(theme.assistantBg("x")), "assistant rows carry the assistant fill");
		assert.notEqual(fillOf(raw), fillOf(theme.toolBg("x")), "assistant rows do not borrow the tool fill");
	});
});

test("quiet skins keep assistant and tool bands distinct", () => {
	withTheme(() => {
		for (const skin of ["codex", "moonstone"]) {
			setSkin(skin);
			assert.notEqual(theme.assistantBg("x"), theme.toolBg("x"), `${skin} separates assistant from tool`);
			assert.notEqual(theme.userBg("x"), theme.assistantBg("x"), `${skin} separates user from assistant`);
		}
	});
});

test("tool outcomes use success and failure fills", () => {
	withTheme(() => {
		setSkin("codex");
		const success = new ToolTurn("terminal", { command: "true" }, ACTIVITY);
		success.settle({ text: "ok", backendTruncated: false, locallyTruncated: false }, "success");
		const successRaw = success.render(80).join("\n");
		assert.equal(fillOf(successRaw), fillOf(theme.toolOkBg("x")), "success rows carry the success fill");
		assert.notEqual(fillOf(successRaw), fillOf(theme.toolErrBg("x")), "success rows do not carry the failure fill");

		const failed = new ToolTurn("terminal", { command: "false" }, ACTIVITY);
		failed.settle({ text: "no", backendTruncated: false, locallyTruncated: false }, "error");
		const failedRaw = failed.render(80).join("\n");
		assert.equal(fillOf(failedRaw), fillOf(theme.toolErrBg("x")), "failed rows carry the failure fill");
		assert.notEqual(fillOf(failedRaw), fillOf(theme.toolOkBg("x")), "failed rows do not carry the success fill");
	});
});
