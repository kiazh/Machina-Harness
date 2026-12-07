"""Plain Rich output helpers for the non-interactive ``machina`` commands.

The interactive UI lives in ``ui/`` (TypeScript). These helpers only cover the
one-shot admin commands: status lines, tables, errors and spinners.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from machina.core.config import SECRET_KEYS

__all__ = [
    "console",
    "success",
    "error",
    "muted",
    "status_line",
    "spinner",
    "sessions_table",
    "context_table",
    "skills_table",
    "config_table",
    "memory_table",
]


def _ensure_utf8_stream(stream: Any, *, is_windows: bool | None = None) -> None:
    """Keep verbose CLI glyphs (→, ✓, ✗) from crashing on legacy Windows.

    Rich writes through the stream's configured encoding. PowerShell redirection
    often leaves stdout as cp1252 even though the tool output is UTF-8, which
    turned a normal tool event into a UnicodeEncodeError. Modern Windows
    terminals and redirected files both accept UTF-8; only touch non-UTF
    streams and never let a stream that cannot be reconfigured fail loudly.
    """
    if is_windows is None:
        is_windows = os.name == "nt"
    if not is_windows:
        return
    encoding = str(getattr(stream, "encoding", "") or "").lower()
    if encoding in {"utf-8", "utf8", "cp65001"}:
        return
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass


_ensure_utf8_stream(sys.stdout)
_ensure_utf8_stream(sys.stderr)

console = Console()
# Machine-facing CLI metadata (for example the MCP session id) goes to stderr
# so model replies and tool output on stdout cannot spoof it.
error_console = Console(stderr=True)

_LEVEL_STYLES = {"success": "green", "error": "red", "warning": "yellow", "info": "cyan"}
_CHECK_MARK = "\u2713"
_CROSS_MARK = "\u2717"


def _marker(preferred: str, fallback: str) -> str:
    """Pick a console-safe marker for legacy Windows code pages.

    Rich writes to the terminal's configured encoding. A cp1252 console cannot
    encode the Unicode check/cross glyphs, and an error path must not crash
    while reporting an error.
    """
    stream = getattr(console, "file", None)
    encoding = getattr(stream, "encoding", None) or getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        preferred.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return fallback
    return preferred


def success(message: str) -> None:
    """Print a success line; *message* is user text and rendered literally."""
    console.print(f"[bold green]{_marker(_CHECK_MARK, '+')}[/bold green] {escape(str(message))}")


def muted(message: str, *, stderr: bool = False) -> None:
    """Print a dim line; *message* is user text and rendered literally.

    ``stderr=True`` keeps machine-facing metadata out of stdout, where a
    model reply or tool result could otherwise spoof it.
    """
    target = error_console if stderr else console
    target.print(escape(str(message)), style="dim")


def error(message: str, suggestion: str = "") -> None:
    """Print an error, with an optional next-step suggestion.

    Both parts are user text and rendered literally (a ``[/b]`` in a
    session title must not raise Rich's MarkupError).
    """
    console.print(f"[bold red]{_marker(_CROSS_MARK, 'x')}[/bold red] {escape(str(message))}")
    if suggestion:
        console.print(f"  {escape(str(suggestion))}", style="dim")


def status_line(label: str, value: str, level: str = "info") -> None:
    """Print a labeled status line; label and value render literally."""
    style = _LEVEL_STYLES.get(level, "white")
    console.print(f"  {escape(str(label))}: [{style}]{escape(str(value))}[/{style}]")


@contextmanager
def spinner(label: str) -> Iterator[None]:
    """Show a transient spinner while the body runs (no-op when not a TTY)."""
    with console.status(label, spinner="dots"):
        yield


def _ts(value: Any) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "—"


def sessions_table(sessions: list[Any]) -> None:
    table = Table(title=f"Sessions ({len(sessions)})", header_style="bold cyan")
    for col in ("ID", "Title", "Status", "Agent", "Goal", "Last Activity"):
        table.add_column(col, no_wrap=col == "ID")
    for s in sessions:
        table.add_row(
            escape(str(s.id))[:8],
            escape(s.title or "(untitled)"),
            escape(s.status),
            escape(s.agent_id),
            escape((s.goal or "")[:40]),
            _ts(s.last_activity),
        )
    console.print(table)


def context_table(chunks: list[Any], session_id: Any) -> None:
    table = Table(title=f"Context ({escape(str(session_id))[:8]})", header_style="bold cyan")
    for col in ("Type", "Agent", "Tokens", "Created"):
        table.add_column(col)
    for c in chunks:
        table.add_row(
            escape(c.chunk_type),
            escape(c.agent_id),
            escape(str(c.token_count)),
            _ts(c.created_at),
        )
    console.print(table)


def skills_table(skills: list[Any]) -> None:
    table = Table(title=f"Skills ({len(skills)})", header_style="bold cyan")
    for col in ("Name", "Description", "Triggers", "Uses", "Views", "Last Activity"):
        table.add_column(col)
    for s in skills:
        table.add_row(
            escape(s.name),
            escape((s.description or "")[:60]),
            escape(", ".join(s.triggers[:3])),
            escape(str(s.usage_count)),
            escape(str(s.view_count)),
            _ts(s.last_activity_at),
        )
    console.print(table)


def config_table(values: dict[str, Any]) -> None:
    """Print configuration, masking secret values."""
    table = Table(title="Configuration", header_style="bold cyan")
    table.add_column("Key")
    table.add_column("Value")
    for key, value in values.items():
        if key in SECRET_KEYS:
            shown = "[green]set[/green]" if value else "[dim]not set[/dim]"
        else:
            shown = escape(str(value))
        table.add_row(escape(str(key)), shown)
    console.print(table)


def memory_table(memories: list[Any]) -> None:
    table = Table(title=f"Memories ({len(memories)})", header_style="bold cyan")
    for col in ("ID", "Category", "Importance", "Content"):
        table.add_column(col, no_wrap=col == "ID")
    for m in memories:
        table.add_row(
            escape(str(m.id))[:8],
            escape(m.category),
            escape(f"{m.importance:.2f}"),
            escape(m.content[:80]),
        )
    console.print(table)
