// Plain-text extraction for copying the chat transcript (Ctrl+A) without
// grabbing the surrounding chrome: nav strip, sidebar, composer, footer or
// editor panes. Pure so both the transcript view and tests share one shaping.

import { stripTerminalSequences } from "@earendil-works/pi-tui";

/**
 * Reduce rendered transcript rows to the text a person reads in the chat pane:
 * escape sequences removed, right padding trimmed, outer blank rows dropped,
 * common layout indentation removed, and long blank runs bounded to one row.
 */
export function transcriptCopyText(rows: readonly string[]): string {
	const cleaned = rows.map((row) =>
		stripTerminalSequences(row)
			.replace(/\r/g, "")
			.replace(/[ \t]+$/g, ""),
	);
	while (cleaned.length > 0 && cleaned[0]!.trim() === "") cleaned.shift();
	while (cleaned.length > 0 && cleaned[cleaned.length - 1]!.trim() === "") cleaned.pop();
	if (cleaned.length === 0) return "";
	const indents = cleaned
		.filter((row) => row.trim() !== "")
		.map((row) => /^[ \t]*/.exec(row)![0].length);
	const common = indents.length > 0 ? Math.min(...indents) : 0;
	const out: string[] = [];
	let blank = false;
	for (const row of cleaned) {
		if (row.trim() === "") {
			if (!blank) out.push("");
			blank = true;
			continue;
		}
		blank = false;
		out.push(common > 0 ? row.slice(common) : row);
	}
	while (out.length > 0 && out[out.length - 1] === "") out.pop();
	return out.join("\n");
}
