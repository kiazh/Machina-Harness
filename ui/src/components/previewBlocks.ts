// Markdown block splitting for the preview pane. The terminal Markdown
// renderer has no image primitive, so image references that the backend
// resolved are split out as blocks and rendered with the terminal image
// protocol; everything else stays with the normal Markdown renderer.

import type { WorkspacePreviewImage } from "../workspace/protocol.ts";

export type PreviewBlock =
	| { kind: "text"; text: string }
	| { kind: "image"; image: WorkspacePreviewImage };

export function markdownBlocks(
	markdown: string,
	images: WorkspacePreviewImage[] = [],
): PreviewBlock[] {
	if (images.length === 0) return [{ kind: "text", text: markdown }];
	const pattern = /!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^)\s]+))(?:\s+["'][^"']*["'])?\s*\)/g;
	const blocks: PreviewBlock[] = [];
	let cursor = 0;
	for (const match of markdown.matchAll(pattern)) {
		const source = (match[2] ?? match[3] ?? "").trim();
		const base = source.split("/").pop() ?? source;
		const image = images.find((candidate) => candidate.source === source)
			?? images.find((candidate) => (candidate.path.split("/").pop() ?? candidate.path) === base);
		if (!image) continue;
		const index = match.index ?? 0;
		if (index > cursor) blocks.push({ kind: "text", text: markdown.slice(cursor, index) });
		blocks.push({ kind: "image", image });
		cursor = index + match[0].length;
	}
	if (cursor < markdown.length) blocks.push({ kind: "text", text: markdown.slice(cursor) });
	return blocks.length > 0 ? blocks : [{ kind: "text", text: markdown }];
}
