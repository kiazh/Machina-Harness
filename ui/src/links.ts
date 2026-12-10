// Detect file references in assistant prose so the transcript can make them
// clickable. This is intentionally conservative: known file extensions only,
// no URLs, no spaces in paths. Markdown links win over bare paths.

export interface FileLink {
	/** Visible label in the rendered transcript. */
	label: string;
	/** Path or file:// target to open. */
	path: string;
}

const EXTENSIONS = new Set([
	"md", "markdown", "mdx", "tex", "latex", "pdf", "png", "jpg", "jpeg", "gif",
	"webp", "bmp", "ico", "avif", "svg", "txt", "json", "jsonl", "yaml", "yml",
	"toml", "ini", "cfg", "conf", "py", "ts", "tsx", "js", "jsx", "mjs", "cjs",
	"go", "rs", "java", "kt", "kts", "c", "cc", "cpp", "h", "hpp", "cs", "rb",
	"php", "sh", "bash", "zsh", "ps1", "sql", "html", "css", "scss", "less",
	"xml", "csv", "tsv", "ipynb", "lock", "env",
]);

const MARKDOWN_LINK = /\[([^\]\n]{1,160})\]\(([^)\n]{1,1000})\)/g;
const BARE_PATH = /(?:^|[\s(>"'`])((?:~\/|\/|\.{1,2}\/)?[\w.@+/-]+\.[A-Za-z0-9]{1,8})(?=$|[\s)<>"'`.,;:!?])/g;

function isFileTarget(value: string): boolean {
	const clean = value.replace(/^<|>$/g, "").replace(/^file:\/\//, "");
	const name = clean.split(/[?#]/, 1)[0] ?? "";
	const dot = name.lastIndexOf(".");
	if (dot < 0) return false;
	return EXTENSIONS.has(name.slice(dot + 1).toLowerCase());
}

function normalizeTarget(value: string): string {
	return value.trim().replace(/^<|>$/g, "").replace(/[.,;:!?]+$/, "");
}

/** Extract unique file references in reading order. */
export function extractFileLinks(text: string): FileLink[] {
	const source = String(text ?? "");
	const links: FileLink[] = [];
	const seen = new Set<string>();
	const add = (label: string, path: string): void => {
		const target = normalizeTarget(path);
		if (!target || seen.has(target) || !isFileTarget(target)) return;
		seen.add(target);
		links.push({ label: label.trim() || target, path: target });
	};
	for (const match of source.matchAll(MARKDOWN_LINK)) {
		const label = match[1] ?? "";
		const target = match[2] ?? "";
		if (/^[a-z][a-z0-9+.-]*:\/\//i.test(target) && !target.startsWith("file://")) continue;
		add(label, target);
	}
	for (const match of source.matchAll(BARE_PATH)) {
		const path = match[1] ?? "";
		const index = match.index ?? 0;
		const prefix = source.slice(Math.max(0, index - 12), index);
		if (prefix.includes("://")) continue;
		add(path, path);
	}
	return links;
}
