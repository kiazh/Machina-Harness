// Small side-effect helpers kept outside the ratcheted KeyboardRouter file.
import type { KeyboardHost } from "./keyboard.ts";

/** Reclaim approval-card focus before a decision key reaches the TUI. */
export function ensureApprovalFocus(host: KeyboardHost): void {
	host.ensureApprovalFocus?.();
}

/** Return a consumption result after letting page-owned nested Esc run. */
export function consumePageEscape(host: KeyboardHost): { consume: true } {
	if (host.screen() === "status" && host.statusPage().handleEscape?.()) return { consume: true };
	host.closeScreen();
	return { consume: true };
}
