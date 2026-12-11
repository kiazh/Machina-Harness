"""Shared terminal presentation for setup, uninstall, and the offline preview."""

from __future__ import annotations

import os
import select
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from itertools import count
from typing import Literal

import typer
from rich import box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from machina import __version__

console = Console()

# Installer palette. Saturated color stays on the wordmark, progress and focus.
INK = "#16111c"
SURFACE = "#251c2c"
SELECTION = "#3d293e"
TEXT = "#fff1e5"
MUTED = "#cdb8cb"
ACCENT = "#ffbe76"
SUCCESS = "#f6cfaa"
DANGER = "#ff9d9c"
Layout = Literal[
    "pixel", "field-guide", "departure-board", "signal", "receipt", "patch-bay", "spotlight"
]

BOARD_INK = "#141b24"
BOARD_CARD = "#253342"
BOARD_TICKET = "#ffda77"
BOARD_TEXT = "#edf4ff"
BOARD_MUTED = "#a8c1d6"
SIGNAL_INK = "#120d1e"
SIGNAL_LIME = "#dcff7a"
SIGNAL_PAPER = "#f1eaff"
SIGNAL_WAVE = "⣀⣄⣤⣦⣶⣷⣿⣷⣶⣦⣤⣄"
RECEIPT_INK = "#29231c"
RECEIPT_PAPER = "#f1e5cb"
RECEIPT_STAMP = "#943d31"
SPOTLIGHT_ACCENT = "#aab2ff"
SPOTLIGHT_SELECTION = "#252943"
SPOTLIGHT_INK = "#edf0ff"
DEFAULT_LAYOUT: Layout = "spotlight"

WORKING_FRAMES = ("▏", "▎", "▍", "▌", "▋", "▊", "▉", "█")

_WORDMARK = (
    ("10001", "01110", "01111", "10001", "11111", "10001", "01110"),
    ("11011", "10001", "10000", "10001", "00100", "11001", "10001"),
    ("10101", "11111", "10000", "11111", "00100", "10101", "11111"),
    ("10001", "10001", "10000", "10001", "00100", "10011", "10001"),
    ("10001", "10001", "01111", "10001", "11111", "10001", "10001"),
)
_WORDMARK_COLORS = ("#ffd398", "#ffbe76", "#ffab7e", "#f69791", "#dd87aa")

SETUP_STAGES = ("Storage", "Model", "Access", "Connect", "Finish")
UNINSTALL_STAGES = ("Review", "Choose", "Confirm", "Remove")


def can_navigate() -> bool:
    return (
        sys.stdin.isatty()
        and console.is_terminal
        and not console.is_dumb_terminal
        and not os.environ.get("CI")
    )


def motion_enabled() -> bool:
    reduced = os.environ.get("MACHINA_UI_REDUCED_MOTION", "").strip()
    reduced = reduced or os.environ.get("AH_UI_REDUCED_MOTION", "").strip()
    return can_navigate() and reduced.lower() not in {"1", "true"}


def surface(text: Text, *, background: str = SURFACE) -> Text:
    text.no_wrap = True
    text.overflow = "ellipsis"
    if console.is_terminal and not console.is_dumb_terminal and not console.no_color:
        text.truncate(min(console.width, 68), overflow="ellipsis", pad=True)
        text.stylize_before(f"on {background}")
    return text


def _guide_rule() -> Text:
    return Text("  " + "─" * min(62, max(1, console.width - 2)), style="dim")


def signal_wave(phase: int, *, width: int = 24, color: str = SIGNAL_LIME) -> Text:
    size = len(SIGNAL_WAVE)
    return Text(
        "".join(SIGNAL_WAVE[(column + phase) % size] for column in range(width)),
        style=color,
    )


def spotlight_activity(label: str, frame: int, *, removing: bool = False) -> Text:
    wave = signal_wave(-frame if removing else frame, width=10, color=SPOTLIGHT_ACCENT)
    return Text.assemble(("  ", ""), wave, (f"  {label}", "bold"))


@contextmanager
def spotlight_status(label: str, *, removing: bool = False) -> Iterator[None]:
    """Animate while a real task runs. The caller reports its outcome."""
    if not motion_enabled():
        yield
        return

    frames = count()
    with Live(
        console=console,
        get_renderable=lambda: spotlight_activity(label, next(frames), removing=removing),
        refresh_per_second=10,
        transient=True,
    ):
        yield


def _wordmark_rows() -> Iterator[str]:
    blocks = str.maketrans("01", " █")
    for pixels in _WORDMARK:
        yield " ".join(letter.translate(blocks) for letter in pixels)


def _compact_wordmark() -> Iterator[str]:
    rows = list(_wordmark_rows())
    rows.append(" " * len(rows[-1]))
    glyphs = (" ", "▄", "▀", "█")
    for top, bottom in zip(rows[::2], rows[1::2], strict=True):
        yield "".join(
            glyphs[(above == "█") * 2 + (below == "█")]
            for above, below in zip(top, bottom, strict=True)
        )


def _signal_line(line: Text) -> Text:
    width = min(console.width, 60)
    line.truncate(width, overflow="ellipsis")
    room = width - line.cell_len
    centered = Text(" " * (room // 2)).append(line).append(" " * (room - room // 2))
    centered.stylize_before(f"on {SIGNAL_INK}")
    return centered


def receipt_line(content: Text) -> Text:
    if not console.is_terminal or console.is_dumb_terminal or console.width < 16:
        return Text("  ").append(content)
    line = content.copy()
    line.truncate(min(58, console.width) - 4, overflow="ellipsis", pad=True)
    ticket = Text("┆ ", no_wrap=True).append(line).append(" ┆")
    ticket.stylize_before(f"{RECEIPT_INK} on {RECEIPT_PAPER}")
    return ticket


def _receipt_rule() -> Text:
    return receipt_line(Text("┈" * min(54, max(1, console.width - 4))))


def patch_wire(label: str, level: int, *, complete: bool = False, removing: bool = False) -> Text:
    """Draw two connected segments. During removal, the plugs end open."""
    if complete and removing:
        return Text.assemble(("  ○         ○  ", "bright_magenta"), (label, "bold"))
    left, right = min(level, 4), max(level - 4, 0)
    connected = complete
    inlet = "●" if connected or level else "○"
    elbow = "╮" if left == 4 else " "
    outlet = "●" if connected else "○" if complete or right else " "
    wire = f"  {inlet}{'─' * left:<4}{elbow}\n       {'╰' if left == 4 else ' '}{'─' * right:<4}{outlet}  "
    return Text.assemble((wire, "bright_magenta"), (label, "bold" if complete else "dim"))


def banner(
    mode: str, subtitle: str, *, wordmark: bool = True, layout: Layout = DEFAULT_LAYOUT
) -> None:
    console.print()
    if layout == "spotlight":
        wide = (
            wordmark
            and console.is_terminal
            and not console.is_dumb_terminal
            and console.width >= 45
        )
        if wide:
            for row in _compact_wordmark():
                console.print(Text(f"  {row}", style=SPOTLIGHT_ACCENT))
        console.print(
            Text.assemble(
                ("  ⌕  ", SPOTLIGHT_ACCENT),
                (mode if wide else f"Machina  /  {mode}", "bold"),
                (f"  v{__version__}", "dim"),
            )
        )
        console.print(Text(f"  {subtitle}", style="dim"))
        return
    if layout == "patch-bay":
        console.print(
            Text.assemble(
                ("  ◎────╮  ", "bright_magenta"),
                ("MACHINA", "bold"),
                (f"  v{__version__}", "dim"),
                ("\n       ╰────●  ", "bright_magenta"),
                (mode, "bold"),
            )
        )
        console.print(Text(f"  {subtitle}", style="dim"))
        return
    if layout == "receipt":
        console.print(_receipt_rule())
        console.print(receipt_line(Text("MACHINA", style="bold")))
        console.print(receipt_line(Text(f"{mode.upper()}  /  v{__version__}")))
        console.print(_receipt_rule())
        console.print(Text(f"  {subtitle}", style="dim"))
        return
    if layout == "signal":
        if console.is_terminal and not console.is_dumb_terminal:
            console.print(_signal_line(signal_wave(0, width=min(console.width, 29))))
            console.print(_signal_line(Text("M A C H I N A", style=f"bold {SIGNAL_PAPER}")))
            console.print(
                _signal_line(Text(f"{mode.upper()}    v{__version__}", style=SIGNAL_LIME))
            )
        else:
            console.print(Text(f"  MACHINA · {mode} · v{__version__}", style="bold"))
        console.print(Text(f"  {subtitle}", style="dim"))
        return
    if layout == "departure-board":
        console.print(
            surface(
                Text.assemble(
                    ("  MACHINA  ", f"bold {BOARD_INK} on {BOARD_TICKET}"),
                    (f"   {mode.upper()}   /   v{__version__}", f"bold {BOARD_TEXT}"),
                ),
                background=BOARD_INK,
            )
        )
        console.print(Text(f"  {subtitle}", style="dim"))
        return
    if layout == "field-guide":
        console.print(
            Text.assemble(("  Machina", "bold"), (f"  /  {mode}   v{__version__}", "dim"))
        )
        console.print(_guide_rule())
        console.print(Text(f"  {subtitle}"))
        return
    if wordmark and console.is_terminal and not console.is_dumb_terminal and console.width >= 45:
        console.print(surface(Text(""), background=INK))
        for row, color in zip(_wordmark_rows(), _WORDMARK_COLORS, strict=True):
            console.print(surface(Text(f"  {row}", style=color), background=INK))
        console.print(surface(Text(""), background=INK))
        heading = Text.assemble(("  ", ""), (mode, f"bold {TEXT}"), (f"  /  v{__version__}", MUTED))
        console.print(surface(heading, background=SURFACE))
    else:
        console.print(Text(f"  MACHINA  /  {mode}  /  v{__version__}", style="bold"))
    console.print(Text(f"  {subtitle}", style="dim"))


def step(
    number: int,
    title: str,
    subtitle: str = "",
    *,
    stages: Sequence[str] = SETUP_STAGES,
    layout: Layout = DEFAULT_LAYOUT,
) -> None:
    if layout == "spotlight":
        stops = Text("  ")
        for index, name in enumerate(stages, start=1):
            if index > 1:
                stops.append(" › ", style="dim")
            stops.append(name, style=f"bold {SPOTLIGHT_ACCENT}" if index == number else "dim")
        console.print()
        if stops.cell_len <= console.width:
            console.print(stops)
        console.print(
            Text.assemble((f"  {number:02}/{len(stages):02}  ", SPOTLIGHT_ACCENT), (title, "bold"))
        )
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        return

    if layout == "patch-bay":
        console.print()
        previous = stages[number - 2] if number > 1 else "Start"
        following = stages[number] if number < len(stages) else "Done"
        console.print(
            Text.assemble(
                (f"  {previous} ", "dim"),
                ("──◎ ", "bright_magenta"),
                (stages[number - 1], "bold"),
            )
        )
        console.print(
            Text.assemble(
                (" " * (len(previous) + 5) + "╰── ", "bright_magenta"),
                (
                    title if title != stages[number - 1] else following,
                    "bold" if title != stages[number - 1] else "dim",
                ),
            )
        )
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        return

    if layout == "receipt":
        console.print()
        console.print(
            receipt_line(Text(f"{number:02}/{len(stages):02}   {title.upper()}", style="bold"))
        )
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        return

    if layout == "signal":
        console.print()
        if console.is_terminal and not console.is_dumb_terminal:
            console.print(
                _signal_line(
                    Text(f"{number:02} / {len(stages):02}   {title}", style=f"bold {SIGNAL_PAPER}")
                )
            )
        else:
            console.print(Text(f"  {number:02} / {len(stages):02}   {title}", style="bold"))
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        return

    if layout == "departure-board":
        route = Text("  ")
        for index, name in enumerate(stages, start=1):
            if index > 1:
                route.append(" ─ ", style=BOARD_MUTED)
            mark = "●" if index < number else "◉" if index == number else "○"
            route.append(
                f"{mark} {name}", style=f"bold {BOARD_TICKET}" if index == number else BOARD_MUTED
            )
        if route.cell_len > min(68, console.width):
            route = Text(
                f"  ◉ {number}/{len(stages)}  {stages[number - 1]}", style=f"bold {BOARD_TICKET}"
            )
        console.print()
        console.print(surface(route, background=BOARD_INK))
        if title != stages[number - 1]:
            console.print(Text(f"  {title}", style="bold"))
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        console.print()
        return

    if layout == "field-guide":
        console.print()
        console.print(Text(f"  Step {number} of {len(stages)}", style="dim"))
        console.print(Text(f"  {title}", style="bold"))
        if subtitle:
            console.print(Text(f"  {subtitle}", style="dim"))
        console.print()
        return

    # Complete, current and upcoming steps remain distinguishable in monochrome.
    track = Text.assemble(
        ("━" * (number - 1), SUCCESS), ("◆", ACCENT), ("─" * (len(stages) - number), MUTED)
    )
    header = Text.assemble(
        ("  ", ""),
        (f"{number:02}/{len(stages):02}", f"bold {ACCENT}"),
        ("   ", ""),
        track,
        (f"   {stages[number - 1].upper()}", MUTED),
    )
    console.print()
    console.print(surface(header))
    if title.casefold() != stages[number - 1].casefold():
        console.print(Text(f"  {title}", style="bold"))
    if subtitle:
        console.print(Text(f"  {subtitle}", style="dim"))
    console.print()


def review(
    title: str,
    rows: Sequence[tuple[str, str]],
    *,
    destructive: bool = False,
    layout: Layout = DEFAULT_LAYOUT,
) -> None:
    if layout == "spotlight":
        grid = Table.grid(padding=(0, 1))
        grid.add_column(style="dim", max_width=max(10, console.width // 3))
        grid.add_column()
        for number, (label, value) in enumerate(rows, start=1):
            item = f"{number:02} {label}".rstrip() if destructive else label
            grid.add_row(Text(item), Text(value, style="bold"))
        console.print()
        console.print(
            Panel(
                grid,
                title=title,
                title_align="left",
                border_style="red" if destructive else SPOTLIGHT_ACCENT,
                box=box.ROUNDED,
                width=min(64, console.width),
            )
        )
        return

    if layout == "patch-bay":
        console.print()
        console.print(Text(f"  {title}", style="bold"))
        for index, (label, value) in enumerate(rows):
            joint = "╰" if index == len(rows) - 1 else "├"
            console.print(
                Text.assemble(
                    (
                        f"  {joint}─{'○' if destructive else '●'}  ",
                        "red" if destructive else "bright_magenta",
                    ),
                    (f"{label}  " if label else "", "dim"),
                    (value, "bold"),
                )
            )
        return

    if layout == "receipt":
        console.print()
        console.print(_receipt_rule())
        heading = Text(title.upper(), style=f"bold {RECEIPT_STAMP}" if destructive else "bold")
        console.print(receipt_line(heading))
        console.print(_receipt_rule())
        width = max(1, min(58, console.width) - 4)
        for label, value in rows:
            line = Text(label)
            if label:
                dots = max(2, width - line.cell_len - Text(value).cell_len - 2)
                line.append(f" {'.' * dots} ")
            line.append(value, style="bold")
            for part in line.wrap(console, width, overflow="fold"):
                console.print(receipt_line(part))
        console.print(_receipt_rule())
        return

    if layout == "signal":
        console.print()
        console.print(Text(f"  {title}", style="bold red" if destructive else "bold"))
        for label, value in rows:
            if label:
                console.print(Text(f"  {label.upper()}", style="dim"))
            console.print(Text(f"  {value}", style="bold"))
        return

    if layout == "departure-board":
        ticket = Table(
            title=title,
            title_justify="left",
            title_style="bold",
            box=box.SQUARE,
            border_style="red" if destructive else "yellow",
            show_header=False,
            padding=(0, 2),
            width=min(62, console.width),
        )
        ticket.add_column(style="dim")
        ticket.add_column()
        for label, value in rows:
            ticket.add_row(Text(label), Text(value))
        console.print()
        console.print(ticket)
        return

    rail = DANGER if destructive else ACCENT
    labels = max((len(label) for label, _ in rows), default=0)
    grid = Table.grid(padding=(0, 1))
    if layout == "pixel" or not labels:
        grid.add_column(style="dim", no_wrap=True)
    if labels:
        grid.add_column(style="dim", max_width=min(labels, max(10, console.width // 3)))
    grid.add_column()
    for label, value in rows:
        cells = [Text(label), Text(value)] if labels else [Text(value)]
        if layout == "pixel" or not labels:
            cells.insert(0, Text("  ·"))
        grid.add_row(*cells)
    console.print()
    if layout == "field-guide":
        console.print(Text(f"  {title}", style="bold red" if destructive else "bold"))
        console.print(_guide_rule())
        console.print(grid)
    else:
        console.print(surface(Text.assemble(("  ◇  ", rail), (title, f"bold {TEXT}"))))
        console.print(grid)


def choice_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    table = Table(box=box.SIMPLE_HEAD, header_style="bold", border_style="dim", padding=(0, 1))
    for index, header in enumerate(headers):
        table.add_column(header, style="bold" if index == 0 else "dim")
    for row in rows:
        table.add_row(*(Text(cell) for cell in row))
    console.print(table)


def pick_choice(answer: str, choices: Sequence[str], *, label: str) -> str:
    text = answer.strip().lower()
    number = text.lstrip("0")
    if number.isascii() and number.isdigit() and len(number) <= len(str(len(choices))):
        index = int(number)
        if 1 <= index <= len(choices):
            return choices[index - 1]
    for choice in choices:
        if text == choice.lower():
            return choice
    raise ValueError(f"{label} must be 1..{len(choices)} or one of: {', '.join(choices)}")


def _spotlight_matches(choices: Sequence[tuple[str, str]], query: str) -> list[tuple[str, str]]:
    terms = query.casefold().split()
    return [
        (value, detail)
        for value, detail in choices
        if all(term in f"{value} {detail}".casefold() for term in terms)
    ]


def _spotlight_picker(
    label: str, matches: Sequence[tuple[str, str]], selected: int, query: str
) -> Panel:
    width = min(console.width, 64)
    body = Text(no_wrap=True, overflow="ellipsis")
    body.append("⌕  ", style=SPOTLIGHT_ACCENT)
    body.append(query or "Type to filter", style="bold" if query else "dim")
    body.append("\n")
    body.append(f"{len(matches)} {'match' if len(matches) == 1 else 'matches'}\n", style="dim")
    if matches:
        limit = min(len(matches), max(1, min(7, console.height - 10)))
        start = max(0, min(selected - limit // 2, len(matches) - limit))
        for index in range(start, start + limit):
            name, detail = matches[index]
            active = index == selected
            row = Text.assemble(
                ("› " if active else "  ", "bold"),
                (name, "bold" if active else ""),
                (f"  {detail}" if not active else "", "dim"),
            )
            row.truncate(max(1, width - 4), overflow="ellipsis", pad=active)
            if active:
                row.stylize_before(f"{SPOTLIGHT_INK} on {SPOTLIGHT_SELECTION}")
            body.append(row)
            body.append("\n")
        detail = matches[selected][1]
        if detail:
            body.append("\n")
            details = Text(detail, style="dim").wrap(
                console, width=max(1, width - 4), overflow="fold"
            )
            body.append(Text("\n").join(details))
            body.append("\n")
    else:
        body.append("No matches. Edit your search.\n")
    body.append("↑↓ Move  ·  Enter Select  ·  Esc Cancel", style="dim")
    return Panel(
        body,
        title=label,
        title_align="left",
        border_style=SPOTLIGHT_ACCENT,
        box=box.ROUNDED,
        width=width,
    )


def _patch_picker(choices: Sequence[tuple[str, str]], selected: int) -> Text:
    limit = min(len(choices), max(1, min(7, console.height - 8)))
    start = max(0, min(selected - limit // 2, len(choices) - limit))
    end = start + limit
    body = Text(no_wrap=True, overflow="ellipsis")
    body.append("  ◎\n", style="bright_magenta")
    for index in range(start, end):
        value, description = choices[index]
        active = index == selected
        joint = "╰" if index == end - 1 else "├"
        body.append(f"  {joint}{'━━●' if active else '──○'}  ", style="bright_magenta")
        body.append(value, style="bold" if active else "")
        if not active:
            body.append(f"  {description}", style="dim")
        body.append("\n")
        if active:
            trunk = "│" if index < end - 1 else " "
            body.append(f"  {trunk}  ╰── ", style="bright_magenta")
            body.append(description, style="bold")
            body.append("\n")
    body.append(
        f"  {selected + 1}/{len(choices)}  ·  ↑↓ Move  ·  Enter Select  ·  Esc Cancel", style="dim"
    )
    return body


def _signal_picker(choices: Sequence[tuple[str, str]], selected: int) -> Text:
    value, description = choices[selected]
    lines = [
        _signal_line(signal_wave(selected, width=min(console.width, 29))),
        _signal_line(Text(f"⟨   {value}   ⟩", style=f"bold {SIGNAL_PAPER}")),
        _signal_line(Text(description, style=SIGNAL_PAPER)),
        _signal_line(Text(f"{selected + 1:02} / {len(choices):02}", style=SIGNAL_LIME)),
    ]
    if len(choices) > 2:
        previous = choices[(selected - 1) % len(choices)][0]
        following = choices[(selected + 1) % len(choices)][0]
        half = max(1, min(console.width, 60) // 2 - 1)
        left, right = Text(f"← {previous}"), Text(f"{following} →")
        left.truncate(half, overflow="ellipsis", pad=True)
        right.truncate(half, overflow="ellipsis")
        neighbors = left.append("  ").append(right)
        neighbors.stylize(SIGNAL_PAPER)
        lines.append(_signal_line(neighbors))
    lines.append(Text("  ← → Browse  ·  Enter Select  ·  Esc Cancel", style="dim"))
    return Text("\n", no_wrap=True, overflow="ellipsis").join(lines)


def _board_picker(choices: Sequence[tuple[str, str]], selected: int, columns: int) -> Text:
    # Each option uses a title and detail line. Scroll whole card rows together.
    card_width = (min(68, console.width) - 2 * (columns + 1)) // columns
    row_count = (len(choices) + columns - 1) // columns
    visible_rows = max(1, min(4, (console.height - 6) // 3))
    start = max(0, min(selected // columns - visible_rows // 2, row_count - visible_rows))
    body = Text(no_wrap=True, overflow="ellipsis")
    for row in range(start, min(row_count, start + visible_rows)):
        titles = Text("  ")
        descriptions = Text("  ")
        for index in range(row * columns, min(len(choices), (row + 1) * columns)):
            value, description = choices[index]
            active = index == selected
            fg, bg = (BOARD_INK, BOARD_TICKET) if active else (BOARD_TEXT, BOARD_CARD)
            for line, content in (
                (titles, f" {'▶' if active else '·'} {value}"),
                (descriptions, f"   {description}"),
            ):
                cell = Text(content, style=f"{'bold ' if line is titles else ''}{fg} on {bg}")
                cell.truncate(max(1, card_width), overflow="ellipsis", pad=True)
                line.append(cell)
                line.append("  ")
        body.append(titles)
        body.append("\n")
        body.append(descriptions)
        body.append("\n\n")
    arrows = "←↑↓→" if columns == 2 else "↑↓"
    body.append(
        Text(
            f"  {selected + 1}/{len(choices)}  ·  {arrows} Move  ·  Enter Select  ·  Esc Cancel",
            style="dim",
        )
    )
    return body


def _board_move(key: str, selected: int, count: int, columns: int) -> int:
    row, column = divmod(selected, columns)
    if key in {"left", "right"}:
        target = column + (1 if key == "right" else -1)
        candidate = row * columns + target
        return candidate if 0 <= target < columns and candidate < count else selected
    rows = (count + columns - 1) // columns
    target = (row + (1 if key == "down" else -1)) % rows
    return min(target * columns + column, count - 1)


def select_option(
    label: str,
    choices: Sequence[tuple[str, str]],
    *,
    default: int = 0,
    layout: Layout = DEFAULT_LAYOUT,
) -> str:
    selected = default
    if layout == "receipt" or not can_navigate():
        values = [value for value, _ in choices]
        if layout == "receipt":
            console.print(receipt_line(Text(label.upper(), style="bold")))
        for index, (value, description) in enumerate(choices, start=1):
            if layout == "receipt":
                row = Text.assemble((f"{index:02}  ", "bold"), (value, "bold"), f"  {description}")
                console.print(receipt_line(row))
            else:
                console.print(Text(f"  {index}. {value}  {description}"))
        prompt = "Number or name" if layout == "receipt" else label
        while True:
            answer = typer.prompt(prompt, default=values[default])
            try:
                return pick_choice(answer, values, label=label)
            except ValueError as error:
                console.print(Text(str(error), style=DANGER))

    searchable = layout == "spotlight"
    query = ""
    matches = choices

    def render() -> Text | Panel:
        if searchable:
            return _spotlight_picker(label, matches, selected, query)
        if layout == "patch-bay":
            return _patch_picker(choices, selected)
        if layout == "signal":
            return _signal_picker(choices, selected)
        if layout == "departure-board":
            columns = 2 if console.width >= 60 and len(choices) > 1 else 1
            return _board_picker(choices, selected, columns)
        guide = layout == "field-guide"
        split = guide and console.width >= 64 and len(choices) > 1
        reserve = 8 if guide and not split else 6
        limit = min(len(choices), max(1, min(9 if guide else 7, console.height - reserve)))
        start = max(0, min(selected - limit // 2, len(choices) - limit))
        body = Text(no_wrap=True, overflow="ellipsis")
        details: Sequence[Text] = ()
        if split:
            lines = Text(choices[selected][1]).wrap(console, width=console.width - 34)
            details = [Text("DETAILS", style="dim"), *lines] if len(lines) < limit else lines
        for index in range(start, start + limit):
            value, description = choices[index]
            active = index == selected
            if guide:
                row = Text.assemble(
                    ("  → " if active else "    ", "bold blue"),
                    (value, "bold" if active else "dim"),
                )
                if split:
                    row.truncate(30, overflow="ellipsis", pad=True)
                    row.append(" │  ", style="dim")
                    if index - start < len(details):
                        row.append(details[index - start])
                body.append(row)
            else:
                row = Text.assemble(
                    (" ▌  " if active else "    ", ACCENT),
                    (value, f"bold {TEXT}" if active else ""),
                    (f"  {description}", MUTED if active else "dim"),
                )
                body.append(surface(row, background=SELECTION) if active else row)
            body.append("\n")
        position = f"{selected + 1}/{len(choices)}   " if len(choices) > limit else ""
        if guide:
            if not split:
                detail = Text.assemble(("  ", ""), (choices[selected][1], "italic"))
                detail.truncate(console.width, overflow="ellipsis")
                body.append(detail)
                body.append("\n")
            body.append(Text(f"  {position}↑↓ Move  ·  Enter Select  ·  Esc Cancel", style="dim"))
        else:
            body.append(
                surface(
                    Text(f"  {position}↑↓ Move   ↵ Select   Esc Cancel", style=MUTED),
                    background=INK,
                )
            )
        return body

    menu = Live(console=console, auto_refresh=False, redirect_stdout=False, redirect_stderr=False)
    with _menu_input():
        try:
            if not searchable:
                console.print(Text(f"  {label}", style="bold"))
            menu.update(render())
            menu.start(refresh=True)
            while True:
                key = _read_key(searchable=searchable)
                if searchable and (len(key) == 1 or key in {"backspace", "clear"}):
                    if key == "backspace":
                        query = query[:-1]
                    elif key == "clear":
                        query = ""
                    else:
                        query += key
                    matches = _spotlight_matches(choices, query)
                    selected = 0
                    menu.update(render(), refresh=True)
                    continue
                if key == "enter" and matches:
                    value = matches[selected][0]
                    marker = "  Selected  " if layout == "field-guide" else "  ✓ "
                    menu.update(
                        Text.assemble(
                            (marker, "dim" if layout == "field-guide" else SUCCESS), (value, "bold")
                        )
                    )
                    return value
                if key == "cancel":
                    menu.transient = True
                    raise typer.Abort()
                if layout == "departure-board" and key in {"up", "down", "left", "right"}:
                    columns = 2 if console.width >= 60 and len(choices) > 1 else 1
                    selected = _board_move(key, selected, len(choices), columns)
                    menu.update(render(), refresh=True)
                elif matches and (
                    key in {"up", "down"} or (layout == "signal" and key in {"left", "right"})
                ):
                    selected = (selected + (1 if key in {"down", "right"} else -1)) % len(matches)
                    menu.update(render(), refresh=True)
        finally:
            menu.stop()


@contextmanager
def _menu_input() -> Iterator[None]:
    if os.name == "nt":
        yield
        return

    import termios

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    attrs = termios.tcgetattr(fd)
    attrs[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
    attrs[6][termios.VMIN] = 1
    attrs[6][termios.VTIME] = 0
    try:
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)


def _read_key(*, searchable: bool = False) -> str:
    keys = {
        "\r": "enter",
        "\n": "enter",
        "\x03": "cancel",
        "\x04": "cancel",
        "\x1b": "cancel",
        "\x08": "backspace",
        "\x7f": "backspace",
        "\x15": "clear",
    }
    if os.name == "nt":
        import msvcrt

        first = msvcrt.getwch()
        if first in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(msvcrt.getwch(), "other")
    else:
        fd = sys.stdin.fileno()
        raw = os.read(fd, 1)
        if not raw:
            return "cancel"
        first = raw.decode("ascii", errors="ignore")

    if os.name != "nt" and first == "\x1b":
        sequence = b""
        for _ in range(2):
            if not select.select([fd], [], [], 0.05)[0]:
                break
            sequence += os.read(fd, 1)
            if sequence[:1] not in (b"[", b"O"):
                break
        directions = {b"A": "up", b"B": "down", b"C": "right", b"D": "left"}
        if sequence[:1] in (b"[", b"O"):
            return directions.get(sequence[1:], "other")
        return "other" if sequence else "cancel"
    if searchable and first and first.isprintable():
        return first
    return "cancel" if first == "q" else keys.get(first, "other")
