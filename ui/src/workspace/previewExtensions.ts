// File extensions the side pane can render instead of opening as text.

import { extname } from "node:path";

const PREVIEW_EXTENSIONS = new Set([
	".pdf",
	".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
	".avif", ".tif", ".tiff", ".svg", ".heic", ".heif",
	".md", ".markdown", ".mdx",
	".tex", ".latex", ".ltx",
]);

export function isPreviewablePath(path: string): boolean {
	return PREVIEW_EXTENSIONS.has(extname(path).toLowerCase());
}
