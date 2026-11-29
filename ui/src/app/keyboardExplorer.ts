// Explorer key matching shared by the chat and workspace key routes.
//
// Interface invariants:
// - Ctrl+T is the primary binding; Ctrl+Shift+E is the browser-safe alias
//   (Chrome/Edge reserve Ctrl+T before the page sees it) and Alt+E the
//   terminal-safe alias.
// - The helper only answers whether the key matches; toggling and its repeat
//   suppression stay in the keyboard router.
export interface ExplorerBindings {
	matches(data: string, id: "explorer" | "explorerAlt" | "explorerSafe"): boolean;
}

/** True for Ctrl+T / Ctrl+Shift+E / Alt+E. */
export function matchesExplorerKey(bindings: ExplorerBindings, data: string): boolean {
	return (
		bindings.matches(data, "explorer") ||
		bindings.matches(data, "explorerAlt") ||
		bindings.matches(data, "explorerSafe")
	);
}
