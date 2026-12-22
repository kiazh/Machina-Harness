// Fullscreen TUI factory: keeps pi-tui's selection behavior but paints the
// highlight with the active skin's contrast-checked selection ink/fill
// instead of bare reverse video, so mouse highlighting is unmistakable on
// every palette (and still falls back to reverse video on transparent canvases).

import { sliceByColumn, stripTerminalSequences, TuiAltScreen, type Terminal, type TuiAltScreenOptions } from "@earendil-works/pi-tui";
import { isSelectionTextGlyph, styleSelectionText } from "./design/theme.ts";

interface SelectionStyler {
	applySelectionHighlight(text: string): string;
}

interface SelectionInternals {
	previousScreen?: string[];
	handleSelectionMouseEvent?: (event: { button: number; x: number; y: number; release: boolean }) => void;
}

/** Replace the renderer's reverse-only selection style with the theme span. */
export function installThemeSelection(tui: TuiAltScreen): TuiAltScreen {
	const internals = tui as unknown as SelectionStyler & SelectionInternals;
	internals.applySelectionHighlight = (text: string) => styleSelectionText(text);
	// Fullscreen mouse selection previously started on any blank cell and then
	// painted the whole background. Start a selection only when the press lands
	// on real text; the highlight itself also skips whitespace/chrome glyphs.
	const originalSelection = internals.handleSelectionMouseEvent;
	if (originalSelection) {
		const original = originalSelection.bind(tui);
		internals.handleSelectionMouseEvent = (event) => {
			const button = event.button & 3;
			const press = !event.release && button === 0 && (event.button & 32) === 0;
			if (press) {
				const line = internals.previousScreen?.[event.y] ?? "";
				const cell = stripTerminalSequences(sliceByColumn(line, event.x, 1, true));
				if (![...cell].some(isSelectionTextGlyph)) return;
			}
			original(event);
		};
	}
	return tui;
}

/** Construct the production alternate-screen TUI with theme-aware selection. */
export function createMachinaTui(terminal: Terminal, options?: TuiAltScreenOptions): TuiAltScreen {
	return installThemeSelection(new TuiAltScreen(terminal, undefined, undefined, options));
}
