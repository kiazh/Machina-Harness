"""Whole-line-or-pointer packing for bounded evidence views.

A bounded view of journal, checkpoint, reducer, or retrieved-evidence lines
must never end with half a line: a cut line silently changes a command,
number, or path. This module keeps a line whole when it fits, and otherwise
replaces it with an exact recovery pointer (artifact id + character span, or a
chunk id) supplied by the caller. Lines without a usable pointer are dropped
and counted, never truncated.

The pointer format is intentionally small and parseable::

    [machina pointer: artifact=<uuid> chars=<start>-<end>]

``artifact_read(artifact_id, offset=start, limit=end-start)`` recovers the
exact line. Callers that hold a context chunk can pass a ``context_read``
pointer instead; the same rule applies: the pointer names an exact source.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

__all__ = ["PackedLines", "pack_lines", "truncate_lines_safe", "pointer_line"]

_POINTER_RE = re.compile(
    r"^\[machina pointer: (?P<kind>artifact|chunk)=(?P<id>[^\s\]]+)"
    r"(?: chars=(?P<start>\d+)-(?P<end>\d+))?\]$"
)


@dataclass(frozen=True)
class LinePointer:
    """An exact, recoverable source span named by a packed view."""

    kind: str
    identifier: str
    char_start: int | None = None
    char_end: int | None = None


def pointer_line(pointer: LinePointer) -> str:
    """Stable model-visible pointer text."""
    if pointer.kind == "artifact" and pointer.char_start is not None:
        return (
            f"[machina pointer: artifact={pointer.identifier} "
            f"chars={pointer.char_start}-{pointer.char_end}]"
        )
    return f"[machina pointer: {pointer.kind}={pointer.identifier}]"


def parse_pointer(line: str) -> LinePointer | None:
    """Parse a pointer line emitted by :func:`pointer_line` (round-trip check)."""
    match = _POINTER_RE.match(line.strip())
    if not match:
        return None
    start = match.group("start")
    end = match.group("end")
    return LinePointer(
        kind=match.group("kind"),
        identifier=match.group("id"),
        char_start=int(start) if start is not None else None,
        char_end=int(end) if end is not None else None,
    )


@dataclass
class PackedLines:
    """Result of packing: emitted text plus honest omission accounting."""

    text: str
    kept: int
    omitted: int
    pointers: list[LinePointer] = field(default_factory=list)


def pack_lines(
    lines: Iterable[str],
    max_chars: int,
    *,
    pointer_for: Callable[[str], LinePointer | None] | None = None,
    separator: str = "\n",
) -> PackedLines:
    """Pack whole lines into *max_chars*, replacing over-budget lines by pointers.

    The budget includes separators and pointer lines. A line that does not fit
    is represented by ``pointer_for(line)`` when that returns a pointer; the
    pointer line itself must fit, otherwise the line is counted as omitted.
    Every emitted content line is byte-identical to an input line.
    """
    budget = max(0, int(max_chars))
    kept: list[str] = []
    pointers: list[LinePointer] = []
    omitted = 0
    used = 0
    for line in lines:
        line = str(line)
        cost = len(line) + (len(separator) if kept else 0)
        if used + cost <= budget:
            kept.append(line)
            used += cost
            continue
        pointer = pointer_for(line) if pointer_for is not None else None
        if pointer is not None:
            marker = pointer_line(pointer)
            marker_cost = len(marker) + (len(separator) if kept else 0)
            if used + marker_cost <= budget:
                kept.append(marker)
                pointers.append(pointer)
                used += marker_cost
                continue
        omitted += 1
    return PackedLines(
        text=separator.join(kept),
        kept=len(kept) - len(pointers),
        omitted=omitted,
        pointers=pointers,
    )


def truncate_lines_safe(
    text: str,
    max_chars: int,
    *,
    pointer_for: Callable[[str], LinePointer | None] | None = None,
    disclosure: str = "",
) -> str:
    """Return a whole-line prefix plus an optional bounded disclosure.

    ``disclosure`` (for example an omission/recovery note) is appended only
    when it fits inside the budget; it is never cut. When the first line alone
    exceeds the budget and has no pointer, the result is just the disclosure
    (possibly empty), never a partial line.
    """
    budget = max(0, int(max_chars))
    packed = pack_lines((text or "").splitlines(), budget, pointer_for=pointer_for)
    result = packed.text
    note = disclosure.strip()
    if note:
        addition = ("\n" if result else "") + note
        if len(result) + len(addition) <= budget:
            result += addition
    return result
