// Fullscreen TUI factory: keeps pi-tui's selection behavior but paints the
// highlight with the active skin's contrast-checked selection ink/fill
// instead of bare reverse video, so mouse highlighting is unmistakable on
// every palette (and still falls back to reverse video on transparent canvases).

import { TuiAltScreen, type Terminal, type TuiAltScreenOptions } from "@earendil-works/pi-tui";
import { styleSelectionText } from "./design/theme.ts";

interface SelectionStyler {
	applySelectionHighlight(text: string): string;
}

/** Replace the renderer's reverse-only selection style with the theme span. */
export function installThemeSelection(tui: TuiAltScreen): TuiAltScreen {
	(tui as unknown as SelectionStyler).applySelectionHighlight = (text: string) => styleSelectionText(text);
	return tui;
}

/** Construct the production alternate-screen TUI with theme-aware selection. */
export function createMachinaTui(terminal: Terminal, options?: TuiAltScreenOptions): TuiAltScreen {
	return installThemeSelection(new TuiAltScreen(terminal, undefined, undefined, options));
}
