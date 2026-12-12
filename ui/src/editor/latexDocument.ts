// Best-effort LaTeX document rendering for the terminal preview pane.
//
// This is deliberately not a TeX engine. It extracts the document body,
// renders common structure (sections, lists, equations, verbatim) and delegates
// math to pi-tui's `renderLatex`. Unsupported commands are reduced to their
// text so a paper remains readable instead of showing raw markup.

import { renderLatex } from "@earendil-works/pi-tui";
import type { WorkspacePreviewImage } from "../workspace/protocol.ts";

export type LatexBlock =
	| { kind: "text"; text: string }
	| { kind: "image"; image: WorkspacePreviewImage };

const MAX_BLOCKS = 4000;
const SECTION_MARKERS: Record<string, string> = {
	section: "▌",
	subsection: "▸",
	subsubsection: "·",
	paragraph: "›",
};

function stripComments(source: string): string {
	return source
		.replace(/\r\n?/g, "\n")
		.split("\n")
		.map((line) => {
			for (let index = 0; index < line.length; index++) {
				if (line[index] !== "%") continue;
				let backslashes = 0;
				for (let cursor = index - 1; cursor >= 0 && line[cursor] === "\\"; cursor--) backslashes++;
				if (backslashes % 2 === 0) return line.slice(0, index);
			}
			return line;
		})
		.join("\n");
}

function commandArg(source: string, command: string): string {
	const match = new RegExp(`\\\\${command}\\*?\\{([^{}]*)\\}`).exec(source);
	return match?.[1]?.trim() ?? "";
}

function renderMath(source: string, display = false): string {
	const text = source.trim();
	if (!text) return "";
	return renderLatex(text, { display }) ?? text;
}

function replaceMath(text: string): string {
	return text
		.replace(/\$\$([\s\S]*?)\$\$/g, (_raw, body: string) => renderMath(body, true))
		.replace(/\\\[([\s\S]*?)\\\]/g, (_raw, body: string) => renderMath(body, true))
		.replace(/\\\(([\s\S]*?)\\\)/g, (_raw, body: string) => renderMath(body))
		.replace(/(?<!\\)\$([^$\n]+?)(?<!\\)\$/g, (_raw, body: string) => renderMath(body));
}

function replaceCommandArgs(text: string, command: string, render: (body: string) => string): string {
	const pattern = new RegExp(`\\\\${command}\\*?\\{([^{}]*)\\}`, "g");
	let previous = "";
	let current = text;
	while (current !== previous) {
		previous = current;
		current = current.replace(pattern, (_raw, body: string) => render(body));
	}
	return current;
}

function cleanupInline(source: string): string {
	let text = replaceMath(source);
	for (const command of ["textbf", "textit", "emph", "texttt", "underline", "textsc"]) {
		text = replaceCommandArgs(text, command, (body) => body);
	}
	text = text.replace(/\\href\{([^{}]*)\}\{([^{}]*)\}/g, (_raw, url: string, label: string) => (
		label && url ? `${label} (${url})` : label || url
	));
	text = text.replace(/\\url\{([^{}]*)\}/g, "$1");
	text = text.replace(/\\footnote\{([^{}]*)\}/g, " [note: $1]");
	text = text.replace(/\\cite[a-zA-Z]*\{([^{}]*)\}/g, "[cite: $1]");
	text = text.replace(/\\ref\{([^{}]*)\}/g, "[ref: $1]");
	text = text.replace(/\\(?:label|index|glossary)\{[^{}]*\}/g, "");
	text = text.replace(/\\caption\{([^{}]*)\}/g, "Caption: $1");
	text = text.replace(/\\includegraphics(?:\[[^\]]*\])?\{([^{}]*)\}/g, "[image: $1]");
	text = text.replace(/\\(?:newline|linebreak|par)\b/g, "\n");
	text = text.replace(/\\\\/g, "\n");
	text = text.replace(/\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?/g, "");
	text = text.replace(/[{}]/g, "");
	text = text.replace(/~/g, " ");
	text = text.replace(/\\([&%_#$])/g, "$1");
	return text.replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
}

function imageFor(images: WorkspacePreviewImage[], source: string): WorkspacePreviewImage | undefined {
	const clean = source.trim();
	const base = clean.split("/").pop() ?? clean;
	return images.find((image) => image.source === clean || image.path === clean)
		?? images.find((image) => (image.path.split("/").pop() ?? image.path) === base);
}

function pushText(blocks: LatexBlock[], text: string): void {
	const value = text.trim();
	if (!value) return;
	const last = blocks[blocks.length - 1];
	if (last?.kind === "text") last.text = `${last.text}\n${value}`.trim();
	else blocks.push({ kind: "text", text: value });
}

function renderList(lines: string[], start: number, ordered: boolean): { blocks: LatexBlock[]; next: number } {
	const blocks: LatexBlock[] = [];
	let index = start + 1;
	let item: string[] = [];
	let number = 1;
	const flush = () => {
		if (item.length === 0) return;
		const text = cleanupInline(item.join(" "));
		if (text) pushText(blocks, `${ordered ? `${number++}.` : "•"} ${text}`);
		item = [];
	};
	while (index < lines.length) {
		const line = lines[index] ?? "";
		if (/^\s*\\end\{(?:itemize|enumerate)\}/.test(line)) break;
		const itemMatch = /^\s*\\item\b(?:\[[^\]]*\])?\s*(.*)$/.exec(line);
		if (itemMatch) {
			flush();
			item.push(itemMatch[1] ?? "");
		} else if (line.trim()) {
			if (item.length === 0) item.push(line);
			else item.push(line);
		}
		index++;
	}
	flush();
	return { blocks, next: index };
}

function renderEnvironment(lines: string[], start: number, kind: string): { blocks: LatexBlock[]; next: number } {
	const body: string[] = [];
	let index = start + 1;
	while (index < lines.length && !new RegExp(`^\\s*\\\\end\\{${kind.replace("*", "\\*")}\\}`).test(lines[index] ?? "")) {
		body.push(lines[index] ?? "");
		index++;
	}
	const text = kind === "verbatim" || kind === "lstlisting" || kind === "minted"
		? body.map((line) => `  ${line}`).join("\n")
		: renderMath(body.join("\n"), true);
	return { blocks: text.trim() ? [{ kind: "text", text }] : [], next: index };
}

export function latexBlocks(source: string, images: WorkspacePreviewImage[] = []): LatexBlock[] {
	const text = stripComments(source);
	const bodyMatch = /\\begin\{document\}([\s\S]*?)\\end\{document\}/.exec(text);
	const preamble = bodyMatch ? text.slice(0, bodyMatch.index) : "";
	const body = bodyMatch?.[1] ?? text;
	const blocks: LatexBlock[] = [];
	const title = commandArg(preamble, "title");
	const author = commandArg(preamble, "author");
	const date = commandArg(preamble, "date");
	const heading = [title, author, date].filter(Boolean).join("\n");
	if (heading) blocks.push({ kind: "text", text: heading });

	const lines = body.split("\n");
	let index = 0;
	while (index < lines.length && blocks.length < MAX_BLOCKS) {
		const line = lines[index] ?? "";
		const environment = /^\s*\\begin\{([^}]+)\}/.exec(line)?.[1];
		if (environment && /^(?:equation\*?|align\*?|gather\*?|multline\*?|displaymath)$/.test(environment)) {
			const rendered = renderEnvironment(lines, index, environment);
			blocks.push(...rendered.blocks);
			index = rendered.next;
			continue;
		}
		if (environment && /^(?:itemize|enumerate)$/.test(environment)) {
			const rendered = renderList(lines, index, environment === "enumerate");
			blocks.push(...rendered.blocks);
			index = rendered.next;
			continue;
		}
		if (environment && /^(?:verbatim|lstlisting|minted)$/.test(environment)) {
			const rendered = renderEnvironment(lines, index, environment);
			blocks.push(...rendered.blocks);
			index = rendered.next;
			continue;
		}
		const include = /\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}/.exec(line);
		if (include) {
			const before = cleanupInline(line.slice(0, include.index));
			if (before) pushText(blocks, before);
			const image = imageFor(images, include[1] ?? "");
			if (image) blocks.push({ kind: "image", image });
			else pushText(blocks, `[image: ${include[1] ?? ""}]`);
			const after = cleanupInline(line.slice(include.index + include[0].length));
			if (after) pushText(blocks, after);
			index++;
			continue;
		}
		const section = /^\s*\\(section|subsection|subsubsection|paragraph)\*?\{([^{}]*)\}/.exec(line);
		if (section) {
			const marker = SECTION_MARKERS[section[1] ?? ""] ?? "▌";
			pushText(blocks, `${marker} ${cleanupInline(section[2] ?? "")}`);
			index++;
			continue;
		}
		if (/^\s*\\begin\{(?:center|flushleft|flushright|quote|quotation|abstract)\}/.test(line)
			|| /^\s*\\end\{(?:center|flushleft|flushright|quote|quotation|abstract)\}/.test(line)
			|| /^\s*\\(?:maketitle|tableofcontents|newpage|clearpage|vspace|hspace)\b/.test(line)) {
			index++;
			continue;
		}
		const cleaned = cleanupInline(line);
		if (cleaned) pushText(blocks, cleaned);
		index++;
	}
	return blocks.slice(0, MAX_BLOCKS);
}
