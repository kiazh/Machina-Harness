// Workspace text helpers: display-safe chrome text, fenced attachment blocks
// and the identifier prefix used to request inline completions.
//
// Interface invariants:
// - `inlineSafe` is one line with no controls or backticks.
// - `fenceFor` picks a fence long enough that no backtick run in the body can
//   close it, and `fenceLanguage` emits identifier characters only.
// - The completion prefix stops at punctuation/whitespace, so it never spans
//   tokens.
import { sanitizeDisplay } from "../editor/display.ts";

/** Inline-safe display text: one line, no controls or backticks. */
export function inlineSafe(text: string): string {
	return sanitizeDisplay(text).replace(/`+/g, "").trim();
}

/** Fence long enough that no backtick run inside the text can close it. */
export function fenceFor(text: string): string {
	let longest = 0;
	for (const run of text.match(/`+/g) ?? []) longest = Math.max(longest, run.length);
	return "`".repeat(Math.max(3, longest + 1));
}

/** Fence language token: identifier characters only (never markup). */
export function fenceLanguage(languageId: string): string {
	return languageId.replace(/[^A-Za-z0-9_+.#-]/g, "");
}

/** Completion-prefix characters: the identifier run before the caret. */
export const COMPLETION_PREFIX_CHAR = /[A-Za-z0-9_$]/;

/**
 * Trailing identifier at `cursorOffset`, used to request matching suggestions.
 * Punctuation/whitespace end the run, so the prefix never spans tokens.
 */
export function completionPrefixBefore(text: string, cursorOffset: number): string {
	const offset = Math.max(0, Math.min(cursorOffset, text.length));
	let start = offset;
	while (start > 0 && COMPLETION_PREFIX_CHAR.test(text[start - 1] ?? "")) start -= 1;
	return text.slice(start, offset);
}
