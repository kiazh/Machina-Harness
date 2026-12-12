"""Structural, line-safe chunking for retained tool artifacts.

Ranked artifact search needs chunks that preserve the structure a reader uses
to orient: Markdown heading paths and whole fenced code blocks. The chunker is
deliberately deterministic and lossless in offsets: every chunk is an exact
substring of the source (``char_start``/``char_end``), so a search hit can point
at an exact artifact offset without a second representation.

Rules:

- Target chunks are about 4 KB; a chunk may exceed the target to finish a
  Markdown heading path or a fenced code block.
- Splits are always between lines. A single line is never cut; an oversized
  line becomes its own chunk rather than being truncated.
- Markdown ATX headings are tracked outside fenced blocks. Each chunk records
  the active heading path; search text carries that path so a heading-only
  query can still match its section.
- A fenced block is kept whole unless it is larger than the hard bound; then
  it is split at line boundaries (still line-safe) and the heading path is
  retained.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["ArtifactChunk", "chunk_text", "heading_path_text"]

TARGET_CHARS = 4_000
HARD_MAX_CHARS = 8_000

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class ArtifactChunk:
    """One exact source span with structure metadata."""

    index: int
    content: str
    char_start: int
    char_end: int
    heading_path: tuple[str, ...]
    kind: str

    @property
    def size(self) -> int:
        return self.char_end - self.char_start


def heading_path_text(path: tuple[str, ...]) -> str:
    """Render a heading path the way a reader would cite it."""
    return " > ".join(path)


def _lines(text: str) -> list[tuple[str, int, int]]:
    """Split into ``(line_with_ending, start, end)`` preserving offsets."""
    result: list[tuple[str, int, int]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        result.append((line, offset, offset + len(line)))
        offset += len(line)
    if offset < len(text):
        result.append((text[offset:], offset, len(text)))
    return result


def _fence_open(line: str) -> tuple[str, int] | None:
    match = _FENCE_RE.match(line)
    if not match:
        return None
    marker = match.group(1)
    return marker[0], len(marker)


def _fence_closes(line: str, marker: str, width: int) -> bool:
    stripped = line.lstrip(" ")
    if not stripped.startswith(marker * width):
        return False
    run = len(stripped) - len(stripped.lstrip(marker))
    return run >= width and not stripped[run:].strip()


def chunk_text(
    text: str,
    *,
    target_chars: int = TARGET_CHARS,
    hard_max_chars: int = HARD_MAX_CHARS,
) -> list[ArtifactChunk]:
    """Split *text* into deterministic, line-safe structural chunks.

    ``target_chars`` is a soft ceiling used to choose a natural boundary;
    ``hard_max_chars`` is the point where a chunk closes even without a blank
    line or heading. Neither bound cuts a line, and neither ever splits inside
    a fenced block that fits the hard bound.
    """
    if not isinstance(text, str) or not text:
        return []
    target = max(256, int(target_chars))
    hard_max = max(target, int(hard_max_chars))
    lines = _lines(text)
    if not lines:
        return []

    chunks: list[ArtifactChunk] = []
    path: list[str] = []
    fence: tuple[str, int] | None = None
    current: list[str] = []
    current_path: tuple[str, ...] = ()
    start = 0
    end = 0
    index = 0

    def close() -> None:
        nonlocal current, start, end, index
        if not current:
            return
        chunks.append(
            ArtifactChunk(
                index=index,
                content="".join(current),
                char_start=start,
                char_end=end,
                heading_path=current_path,
                kind="markdown" if current_path else "text",
            )
        )
        index += 1
        current = []

    for line, line_start, line_end in lines:
        if not current:
            start = line_start
            current_path = tuple(path)
        # A heading starts a new chunk only when the current chunk has other
        # content; the heading then belongs to the new section's first chunk.
        heading_match = None if fence is not None else _HEADING_RE.match(line)
        if heading_match is not None:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if current:
                close()
                start = line_start
                path = path[: level - 1]
            path = [*path[: level - 1], title]
            current_path = tuple(path)
        current.append(line)
        end = line_end

        if fence is None:
            opened = _fence_open(line)
            if opened is not None:
                fence = opened
        elif _fence_closes(line, fence[0], fence[1]):
            fence = None

        used = end - start
        if used < target:
            continue
        # Whole fence: keep reading until the closing marker, unless the block
        # itself is past the hard bound (then a line-safe split is required).
        if fence is not None and used < hard_max:
            continue
        if used < hard_max and not _natural_boundary(line):
            # Keep scanning a little for a heading or blank line so the next
            # chunk does not start mid-paragraph.
            continue
        close()

    close()
    return chunks


def _natural_boundary(line: str) -> bool:
    """True when closing after *line* leaves a reader-friendly seam."""
    return not line.strip() or _HEADING_RE.match(line) is not None
