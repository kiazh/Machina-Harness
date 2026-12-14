// Terminal default-background and color-scheme bridge for transparent-canvas
// theme adaptation. Kept outside the app bootstrap so boot stays lean and the
// tracked bootstrap ratchet stays flat.

import type { TerminalColors, TUI } from "@earendil-works/pi-tui";
import { isOpaqueBackground, setTerminalBackground, setTerminalColorScheme } from "./design/theme.ts";

export class TerminalThemeSync {
	private readonly tui: TUI;
	private readonly onRestyle: () => void;
	private disposer: (() => void) | undefined;
	private query = 0;

	constructor(tui: TUI, onRestyle: () => void) {
		this.tui = tui;
		this.onRestyle = onRestyle;
	}

	/** Subscribe to scheme reports and query the terminal's default colors. */
	sync(): void {
		if (isOpaqueBackground()) return;
		const tui = this.tui as TUI & {
			onTerminalColorSchemeChange?: (listener: (scheme: "dark" | "light") => void) => () => void;
			setTerminalColorSchemeNotifications?: (enabled: boolean) => void;
		};
		if (!this.disposer && typeof tui.onTerminalColorSchemeChange === "function") {
			try {
				this.disposer = tui.onTerminalColorSchemeChange((scheme) => {
					const changed = setTerminalColorScheme(scheme);
					if (!isOpaqueBackground()) {
						if (changed) this.onRestyle();
						this.queryColors();
					}
				});
				tui.setTerminalColorSchemeNotifications?.(true);
			} catch {
				this.disposer = undefined;
			}
		}
		this.queryColors();
	}

	private queryColors(): void {
		if (isOpaqueBackground()) return;
		if (typeof this.tui.queryTerminalColors !== "function") return;
		const query = ++this.query;
		const apply = (colors: TerminalColors): void => {
			if (query !== this.query) return;
			const background = colors?.background;
			if (!background) return;
			if (setTerminalBackground(background) && !isOpaqueBackground()) this.onRestyle();
		};
		try {
			const pending = this.tui.queryTerminalColors({
				timeoutMs: 250,
				onLateReply: (colors) => apply(colors),
			});
			void Promise.resolve(pending).then(apply).catch(() => {});
		} catch {
			// Terminals that do not answer color queries keep the fallback.
		}
	}

	dispose(): void {
		this.query += 1;
		this.disposer?.();
		this.disposer = undefined;
	}
}
