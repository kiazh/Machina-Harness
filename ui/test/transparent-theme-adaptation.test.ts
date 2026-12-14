// Transparent canvases paint no theme background: every theme's foreground
// roles must be re-derived against the terminal's own default background so
// light and dark skins remain legible whatever surface sits behind the UI.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
	SKIN_NAMES,
	getSkin,
	getTerminalBackground,
	isOpaqueBackground,
	semanticPalette,
	setOpaqueBackground,
	setSkin,
	setTerminalBackground,
	setTerminalColorScheme,
	theme,
} from "../src/design/theme.ts";
import { referenceFixture } from "./support/reference.ts";

/* eslint-disable no-control-regex -- SGR inspection needs the ESC character */

function luminance(hex: string): number {
	const [r, g, b] = hex.slice(1).match(/../g)!.map((pair) => {
		const channel = Number.parseInt(pair, 16) / 255;
		return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
	});
	return r! * 0.2126 + g! * 0.7152 + b! * 0.0722;
}

function contrast(first: string, second: string): number {
	const values = [luminance(first), luminance(second)].sort((left, right) => right - left);
	return (values[0]! + 0.05) / (values[1]! + 0.05);
}

function restoreTheme(previousSkin: string): void {
	setOpaqueBackground(true);
	setTerminalColorScheme(undefined);
	setTerminalBackground(undefined);
	setSkin(previousSkin);
}

test("every skin adapts its foreground roles to dark and light terminal backgrounds", () => {
	const previousSkin = getSkin();
	try {
		setOpaqueBackground(false);
		for (const background of ["#12141a", "#f7f5ef"]) {
			setTerminalBackground(background);
			for (const name of SKIN_NAMES) {
				setSkin(name);
				const palette = semanticPalette(name)!;
				assert.equal(palette.background.toLowerCase(), background, `${name} resolves against ${background}`);
				const text = contrast(palette.background, palette.text);
				const muted = contrast(palette.background, palette.muted);
				const faint = contrast(palette.background, palette.faint);
				assert.ok(text >= 6.9, `${name} on ${background}: text ${text.toFixed(2)}`);
				assert.ok(muted >= 5.2, `${name} on ${background}: muted ${muted.toFixed(2)}`);
				assert.ok(faint >= 4.8, `${name} on ${background}: faint ${faint.toFixed(2)}`);
				assert.ok(text >= muted + 0.5, `${name} on ${background}: text > muted`);
				assert.ok(muted >= faint + 0.5, `${name} on ${background}: muted > faint`);
				for (const role of ["accent", "secondary", "success", "warning", "danger"] as const) {
					const ratio = contrast(palette.background, palette[role]);
					assert.ok(ratio >= 4.8, `${name} on ${background}: ${role} ${ratio.toFixed(2)}`);
				}
				assert.ok(contrast(palette.background, palette.border) >= 3, `${name} on ${background}: border`);
				assert.notEqual(palette.accent.toLowerCase(), palette.secondary.toLowerCase(), `${name}: accents distinct`);
				const ink = theme.text("row");
				assert.ok(/\x1b\[38;/.test(ink), `${name}: explicit foreground ink`);
				assert.ok(!/\x1b\[48;|\x1b\[49m/.test(ink), `${name}: no background SGR`);
			}
		}
	} finally {
		restoreTheme(previousSkin);
	}
});

test("adaptation preserves hue while fixing polarity against a mismatched terminal", () => {
	const previousSkin = getSkin();
	try {
		setOpaqueBackground(false);
		setSkin("paper");
		setTerminalBackground("#101216");
		const darkCanvas = semanticPalette("paper")!;
		assert.ok(luminance(darkCanvas.text) > 0.25, "a light skin on a dark terminal lifts its ink");
		assert.ok(contrast(darkCanvas.background, darkCanvas.text) >= 7);
		assert.ok(contrast(darkCanvas.background, darkCanvas.accent) >= 4.8);

		setSkin("codex");
		setTerminalBackground("#f5f2ea");
		const lightCanvas = semanticPalette("codex")!;
		assert.ok(luminance(lightCanvas.text) < 0.25, "a dark skin on a light terminal darkens its ink");
		assert.ok(contrast(lightCanvas.background, lightCanvas.text) >= 7);
		assert.ok(contrast(lightCanvas.background, lightCanvas.warning) >= 4.8);
	} finally {
		restoreTheme(previousSkin);
	}
});

test("terminal background and scheme changes invalidate the adapted palette; opaque stays fixed", () => {
	const previousSkin = getSkin();
	try {
		setOpaqueBackground(false);
		setSkin("nord");
		setTerminalColorScheme(undefined);
		setTerminalBackground("#0b0d12");
		assert.equal(getTerminalBackground(), "#0b0d12");
		const onDark = semanticPalette("nord")!;
		assert.equal(setTerminalBackground("#0b0d12"), false, "same background is a no-op");
		assert.equal(setTerminalBackground("#f7f5ef"), true, "changed background restyles");
		const onLight = semanticPalette("nord")!;
		assert.notEqual(onDark.text, onLight.text, "ink changes with background polarity");
		assert.equal(onLight.background, "#f7f5ef");

		setTerminalBackground(undefined);
		setTerminalColorScheme("light");
		assert.equal(getTerminalBackground(), "#f6f3ec", "scheme fallback uses a light surface");
		const schemeLight = semanticPalette("nord")!;
		assert.equal(schemeLight.background, "#f6f3ec");
		setTerminalColorScheme("dark");
		assert.equal(getTerminalBackground(), "#0b0b0c", "scheme fallback uses a dark surface");
		assert.notEqual(semanticPalette("nord")!.text, schemeLight.text);

		setOpaqueBackground(true);
		setSkin("paper");
		const before = semanticPalette("paper")!;
		setTerminalBackground("#000000");
		const after = semanticPalette("paper")!;
		assert.deepEqual(after, before, "opaque palette ignores terminal background queries");
	} finally {
		restoreTheme(previousSkin);
	}
});

test("the app resolves terminal background when transparency is active", async () => {
	const previousSkin = getSkin();
	const fixture = await referenceFixture(100, 28, {
		approval: false,
		responses: {
			"config.get": {
				config: { theme: "paper", nowplaying_enabled: false, transparent_background: true },
			},
		},
	});
	try {
		assert.equal(isOpaqueBackground(), false);
		const tui = fixture.tui as unknown as {
			queryTerminalColors: (options: unknown) => Promise<unknown>;
		};
		tui.queryTerminalColors = async () => ({
			background: { r: 9, g: 10, b: 11 },
			foreground: { r: 230, g: 230, b: 230 },
		});
		(fixture.app as unknown as { refreshTerminalTheme(): void }).refreshTerminalTheme();
		for (let index = 0; index < 3; index++) await new Promise((resolve) => setImmediate(resolve));
		assert.equal(getTerminalBackground(), "#090a0b");
		const palette = semanticPalette("paper")!;
		assert.equal(palette.background, "#090a0b");
		assert.ok(contrast(palette.background, palette.text) >= 7);
		fixture.tui.renderNow(true);
		const output = fixture.tui.getScreenLines().join("\n");
		const leak = output.match(/\x1b\[(?:48;[^m]*|49)m/g);
		assert.equal(leak, null, `rendered frame paints no background fill: ${leak?.slice(0, 3).join(" ")}`);
		assert.ok(/\x1b\[38;/.test(output), "rendered frame keeps adapted foreground ink");
	} finally {
		await fixture.app.exit();
		restoreTheme(previousSkin);
	}
});
