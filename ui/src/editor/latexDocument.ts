// Best-effort LaTeX → Markdown conversion for the terminal preview pane.
//
// The Markdown renderer already owns heading styles, lists, code blocks,
// tables and math. Converting a LaTeX document to that vocabulary gives the
// preview a consistent hierarchy without reimplementing a TeX engine.

import type { WorkspacePreviewImage } from "../workspace/protocol.ts";

export type LatexBlock =
	| { kind: "markdown"; text: string }
	| { kind: "image"; image: WorkspacePreviewImage };

const MAX_BLOCKS = 4000;
const MATH_RE = /(\$\$[\s\S]*?\$\$|\$[^$\n]+?\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\))/g;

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

function normalizeMath(source: string): string {
	if (source.startsWith("\\[") && source.endsWith("\\]")) {
		return `$$${source.slice(2, -2)}$$`;
	}
	if (source.startsWith("\\(") && source.endsWith("\\)")) {
		return `$${source.slice(2, -2)}$`;
	}
	return source;
}

function replaceCommandArgs(source: string, command: string, render: (body: string) => string): string {
	const pattern = new RegExp(`\\\\${command}\\*?\\{([^{}]*)\\}`, "g");
	let previous = "";
	let current = source;
	while (current !== previous) {
		previous = current;
		current = current.replace(pattern, (_raw, body: string) => render(body));
	}
	return current;
}

function cleanupText(source: string): string {
	let text = source;
	text = replaceCommandArgs(text, "textbf", (body) => `**${body}**`);
	text = replaceCommandArgs(text, "textit", (body) => `*${body}*`);
	text = replaceCommandArgs(text, "emph", (body) => `*${body}*`);
	text = replaceCommandArgs(text, "texttt", (body) => `\`${body}\``);
	text = replaceCommandArgs(text, "underline", (body) => body);
	text = replaceCommandArgs(text, "textsc", (body) => body);
	text = text.replace(/\\href\{([^{}]*)\}\{([^{}]*)\}/g, (_raw, url: string, label: string) => (
		label && url ? `[${label}](${url})` : label || url
	));
	text = text.replace(/\\url\{([^{}]*)\}/g, "<$1>");
	text = text.replace(/\\footnote\{([^{}]*)\}/g, " [note: $1]");
	text = text.replace(/\\cite[a-zA-Z]*\{([^{}]*)\}/g, "[cite: $1]");
	text = text.replace(/\\ref\{([^{}]*)\}/g, "[ref: $1]");
	text = text.replace(/\\(?:label|index|glossary)\{[^{}]*\}/g, "");
	text = text.replace(/\\caption\{([^{}]*)\}/g, "*Caption: $1*");
	text = text.replace(/\\includegraphics(?:\[[^\]]*\])?\{([^{}]*)\}/g, "");
	text = text.replace(/\\(?:newline|linebreak|par)\b/g, "\n");
	text = text.replace(/\\\\/g, "\n");
	text = text.replace(/\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?/g, "");
	text = text.replace(/[{}]/g, "");
	text = text.replace(/~/g, " ");
	text = text.replace(/\\([&%_#$])/g, "$1");
	text = text.replace(/\s*&\s*/g, " | ");
	text = text.replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
	return text;
}

/** Convert inline LaTeX to Markdown while preserving math segments. */
function inlineMarkdown(source: string): string {
	return source
		.split(MATH_RE)
		.map((part, index) => {
			if (index % 2 === 1) return normalizeMath(part);
			const cleaned = cleanupText(part);
			if (!cleaned) return /\s/.test(part) ? (part.includes("\n") ? "\n" : " ") : "";
			const leading = /^\s/.test(part) ? " " : "";
			const trailing = /\s$/.test(part) ? " " : "";
			return `${leading}${cleaned}${trailing}`;
		})
		.join("");
}

function heading(level: number, text: string): string {
	return `${"#".repeat(Math.max(1, Math.min(6, level)))} ${inlineMarkdown(text)}`;
}

function fencedCode(body: string[]): string {
	return ["```", ...body, "```"].join("\n");
}

function table(rows: string[][]): string {
	const cleaned = rows.map((row) => row.map((cell) => inlineMarkdown(cell).replace(/\|/g, "\\|")));
	const width = Math.max(...cleaned.map((row) => row.length));
	if (width === 0) return "";
	const padded = cleaned.map((row) => [...row, ...Array(width - row.length).fill("")]);
	const lines = [
		`| ${padded[0]!.join(" | ")} |`,
		`| ${Array(width).fill("---").join(" | ")} |`,
		...padded.slice(1).map((row) => `| ${row.join(" | ")} |`),
	];
	return lines.join("\n");
}

function collectEnvironment(
	lines: string[],
	start: number,
	kind: string,
): { body: string[]; next: number } {
	const body: string[] = [];
	let index = start + 1;
	while (
		index < lines.length
		&& !new RegExp(`^\\s*\\\\end\\{${kind.replace("*", "\\*")}\\}`).test(lines[index] ?? "")
	) {
		body.push(lines[index] ?? "");
		index++;
	}
	return { body, next: Math.min(lines.length, index + 1) };
}

export function latexBlocks(source: string, images: WorkspacePreviewImage[] = []): LatexBlock[] {
	const text = stripComments(source);
	const bodyMatch = /\\begin\{document\}([\s\S]*?)\\end\{document\}/.exec(text);
	const preamble = bodyMatch ? text.slice(0, bodyMatch.index) : "";
	const body = bodyMatch?.[1] ?? text;
	const title = commandArg(preamble, "title");
	const author = commandArg(preamble, "author");
	const date = commandArg(preamble, "date");

	const blocks: LatexBlock[] = [];
	let markdown: string[] = [];
	const flushMarkdown = () => {
		if (markdown.length === 0) return;
		blocks.push({ kind: "markdown", text: markdown.join("\n\n") });
		markdown = [];
	};
	const push = (value: string) => {
		const cleaned = value.trim();
		if (cleaned) markdown.push(cleaned);
	};
	const imageFor = (path: string): WorkspacePreviewImage | undefined => {
		const clean = path.trim();
		const base = clean.split("/").pop() ?? clean;
		return images.find((image) => image.source === clean || image.path === clean)
			?? images.find((image) => (image.path.split("/").pop() ?? image.path) === base);
	};

	if (title) push(heading(1, title));
	if (author) push(`*${inlineMarkdown(author)}*`);
	if (date) push(`*${inlineMarkdown(date)}*`);

	const sectionBase = title ? 2 : 1;
	const lines = body.split("\n");
	let index = 0;
	let paragraph: string[] = [];
	const flushParagraph = () => {
		if (paragraph.length === 0) return;
		const value = inlineMarkdown(paragraph.join(" "));
		paragraph = [];
		push(value);
	};

	while (index < lines.length && blocks.length < MAX_BLOCKS) {
		const line = lines[index] ?? "";
		if (!line.trim()) {
			flushParagraph();
			index++;
			continue;
		}
		const environment = /^\s*\\begin\{([^}]+)\}/.exec(line)?.[1];
		if (environment && /^(?:equation\*?|align\*?|gather\*?|multline\*?|displaymath)$/.test(environment)) {
			flushParagraph();
			const collected = collectEnvironment(lines, index, environment);
			const math = collected.body
				.join("\n")
				.replace(/\\label\{[^}]*\}/g, "")
				.replace(/\\nonumber/g, "")
				.replace(/&/g, " ")
				.replace(/\\\\/g, "\n")
				.trim();
			if (math) push(`$$\n${math}\n$$`);
			index = collected.next;
			continue;
		}
		if (environment && /^(?:itemize|enumerate)$/.test(environment)) {
			flushParagraph();
			const collected = collectEnvironment(lines, index, environment);
			const ordered = environment === "enumerate";
			const items: string[] = [];
			let item: string[] = [];
			let number = 1;
			const flushItem = () => {
				if (item.length === 0) return;
				const value = inlineMarkdown(item.join(" "));
				if (value) items.push(`${ordered ? `${number++}.` : "-"} ${value}`);
				item = [];
			};
			for (const raw of collected.body) {
				const match = /^\s*\\item\b(?:\[[^\]]*\])?\s*(.*)$/.exec(raw);
				if (match) {
					flushItem();
					item.push(match[1] ?? "");
				} else if (raw.trim()) {
					item.push(raw);
				}
			}
			flushItem();
			if (items.length > 0) push(items.join("\n"));
			index = collected.next;
			continue;
		}
		if (environment && /^(?:verbatim|lstlisting|minted)$/.test(environment)) {
			flushParagraph();
			const collected = collectEnvironment(lines, index, environment);
			push(fencedCode(collected.body));
			index = collected.next;
			continue;
		}
		if (environment && /^(?:tabular|tabularx|longtable)$/.test(environment)) {
			flushParagraph();
			const collected = collectEnvironment(lines, index, environment);
			const rows = collected.body
				.join("\n")
				.replace(/\\hline/g, "")
				.split(/\\\\/)
				.map((row) => row.split("&"))
				.filter((row) => row.some((cell) => cell.trim().length > 0));
			if (rows.length > 0) push(table(rows));
			index = collected.next;
			continue;
		}
		const include = /\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}/.exec(line);
		if (include) {
			flushParagraph();
			const image = imageFor(include[1] ?? "");
			if (image) {
				flushMarkdown();
				blocks.push({ kind: "image", image });
			} else {
				push(`[image: ${include[1] ?? ""}]`);
			}
			index++;
			continue;
		}
		const section = /^\s*\\(section|subsection|subsubsection|paragraph)\*?\{([^{}]*)\}/.exec(line);
		if (section) {
			flushParagraph();
			const kind = section[1] ?? "";
			const text = inlineMarkdown(section[2] ?? "");
			if (kind === "section") push(heading(sectionBase, text));
			else if (kind === "subsubsection" || kind === "paragraph") push(`*${text}*`);
			else push(`**${text}**`);
			index++;
			continue;
		}
		if (/^\s*\\(?:begin|end)\{[^}]+\}/.test(line)) {
			index++;
			continue;
		}
		if (/^\s*\\(?:maketitle|tableofcontents|newpage|clearpage|vspace|hspace)\b/.test(line)) {
			index++;
			continue;
		}
		paragraph.push(line);
		index++;
	}
	flushParagraph();
	flushMarkdown();
	return blocks.slice(0, MAX_BLOCKS);
}
