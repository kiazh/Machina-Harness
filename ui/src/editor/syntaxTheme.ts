// SyntaxKind -> active-theme style mapping.
//
// Kept separate from `syntax.ts` (pure) so the tokenizer stays import-free.
// Every role resolves through `theme` at call time, so `setSkin()` recolors
// the editor without a restart. There is no fixed VS Code rainbow: the active
// skin owns keyword/type/function/string/number/comment/punctuation, while
// current-line and selection use the same skin's contrast-checked chrome.
//
// `visibleWidth` is preserved: styles only wrap text in SGR sequences.

import { selectionFill, selectionInk, theme } from "../design/theme.ts";
import type { SyntaxKind, SyntaxSpan } from "./syntax.ts";

type StyleFn = (text: string) => string;

/** Token roles owned by the active theme. */
export type SyntaxRole =
	| "keyword"
	| "type"
	| "function"
	| "string"
	| "number"
	| "comment"
	| "punctuation"
	| "decorator"
	| "operator";

/**
 * The active skin's token roles. Functions resolve `theme` lazily, so this
 * object can be captured once and still follows a later `setSkin()`.
 */
export function syntaxRoles(): Record<SyntaxRole, StyleFn> {
	return {
		keyword: theme.accent,
		type: theme.info,
		function: theme.secondary,
		string: theme.dim,
		number: theme.muted,
		comment: theme.dim,
		punctuation: theme.muted,
		decorator: theme.accentBold,
		operator: theme.muted,
	};
}

const ROLE_BY_KIND: Record<Exclude<SyntaxKind, "plain">, SyntaxRole> = {
	keyword: "keyword",
	type: "type",
	function: "function",
	string: "string",
	number: "number",
	comment: "comment",
	operator: "operator",
	decorator: "decorator",
};

/** Active-line gutter ink. */
export function currentLineStyle(text: string): string {
	return theme.accent(text);
}

/** Active selection fill/ink, already contrast-checked by the theme. */
export function selectionFillHex(): string {
	return selectionFill();
}

export function selectionInkHex(): string {
	return selectionInk();
}

/**
 * LSP diagnostic ink. Severity 1/2/3/4 maps to the active skin's error,
 * warning, info and muted roles; switching skins recolors diagnostics too.
 */
export function diagnosticStyle(severity: number): StyleFn {
	switch (severity) {
		case 1: return theme.error;
		case 2: return theme.warning;
		case 3: return theme.info;
		default: return theme.muted;
	}
}

/** Style one already-extracted span; plain (or unknown) renders verbatim. */
export function styleSpan(kind: SyntaxKind, text: string): string {
	if (kind === "plain") return text;
	const role = ROLE_BY_KIND[kind as Exclude<SyntaxKind, "plain">];
	const style = role ? syntaxRoles()[role] : undefined;
	return style ? style(text) : text;
}

/**
 * Apply syntax spans to a plain line. Spans must come from the same text
 * (offsets are UTF-16); malformed spans are skipped rather than guessed at.
 * Uncovered ranges render plain.
 */
export function applySyntax(line: string, spans: readonly SyntaxSpan[]): string {
	if (spans.length === 0) return line;
	let out = "";
	let cursor = 0;
	for (const span of spans) {
		if (
			span.kind === "plain" ||
			span.start < cursor ||
			span.end <= span.start ||
			span.end > line.length
		) {
			continue;
		}
		if (span.start > cursor) out += line.slice(cursor, span.start);
		out += styleSpan(span.kind, line.slice(span.start, span.end));
		cursor = span.end;
	}
	return out + line.slice(cursor);
}
