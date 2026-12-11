"""Try the Machina setup and uninstall flows using sample data."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from functools import partial
from time import sleep
from typing import cast

import typer
from rich.live import Live
from rich.text import Text

from machina.cli.setup_providers import (
    default_model_for,
    provider_auth_modes,
    provider_connection_type,
)
from machina.cli.setup_ui import (
    ACCENT,
    BOARD_INK,
    BOARD_TEXT,
    BOARD_TICKET,
    DEFAULT_LAYOUT,
    MUTED,
    RECEIPT_STAMP,
    SIGNAL_INK,
    SIGNAL_LIME,
    SIGNAL_PAPER,
    SPOTLIGHT_ACCENT,
    SUCCESS,
    TEXT,
    UNINSTALL_STAGES,
    WORKING_FRAMES,
    Layout,
    banner,
    choice_table,
    console,
    motion_enabled,
    patch_wire,
    receipt_line,
    review,
    select_option,
    signal_wave,
    spotlight_activity,
    step,
    surface,
)
from machina.core.provider.specs import PROVIDERS

LAYOUTS: dict[Layout, str] = {
    "spotlight": "Live search, connection details, and animated progress",
    "pixel": "Pixel lettering and animated progress blocks",
    "field-guide": "Spare type and a split-pane picker",
    "departure-board": "Route stops and a two-column picker",
    "signal": "One-choice dial and a moving waveform",
    "receipt": "Typewriter animation and an itemized paper form",
    "patch-bay": "Wired branches and provider connection groups",
}


COMPLETION_STYLES: dict[Layout, str] = {
    "pixel": SUCCESS,
    "field-guide": "bold",
    "departure-board": "bold yellow",
    "signal": SIGNAL_LIME,
    "receipt": f"bold {RECEIPT_STAMP}",
    "patch-bay": "bright_magenta",
    "spotlight": SPOTLIGHT_ACCENT,
}


def simulate(stages: Sequence[str], *, layout: Layout, removing: bool = False) -> None:
    for label in stages:
        completed = Text.assemble(("  ✓  ", COMPLETION_STYLES[layout]), (label, ""))
        if layout == "patch-bay":
            completed = patch_wire(label, 0 if removing else 8, complete=True, removing=removing)
        elif layout == "receipt":
            completed = receipt_line(
                Text.assemble(("[OK]  ", COMPLETION_STYLES[layout]), (label, ""))
            )
        elif layout == "departure-board":
            completed = Text.assemble(("  DONE  ", "bold yellow"), (label, ""))
        if not motion_enabled():
            console.print(completed)
            continue
        with Live(console=console, auto_refresh=False, redirect_stdout=False) as live:
            for frame, marker in enumerate(WORKING_FRAMES, start=1):
                if layout == "spotlight":
                    row = spotlight_activity(label, frame, removing=removing)
                elif layout == "patch-bay":
                    row = patch_wire(
                        label, len(WORKING_FRAMES) - frame if removing else frame, removing=removing
                    )
                elif layout == "receipt":
                    length = (len(label) * frame + len(WORKING_FRAMES) - 1) // len(WORKING_FRAMES)
                    row = receipt_line(Text(f">     {label[:length]}▌"))
                elif layout == "signal":
                    phase = -frame if removing else frame
                    wave = signal_wave(phase, width=min(24, max(4, console.width // 3)))
                    row = surface(
                        Text.assemble(("  ", ""), wave, (f"  {label}", SIGNAL_PAPER)),
                        background=SIGNAL_INK,
                    )
                elif layout == "departure-board":
                    pulse = ("·", "··", "···", "··")[((frame - 1) // 2) % 4]
                    row = surface(
                        Text.assemble(
                            ("  ", ""),
                            (
                                f"{'REMOVING' if removing else 'WORKING'} {pulse:<3}",
                                f"bold {BOARD_TICKET}",
                            ),
                            (f"  {label}", BOARD_TEXT),
                        ),
                        background=BOARD_INK,
                    )
                elif layout == "field-guide":
                    index = len(WORKING_FRAMES) - frame if removing else frame - 1
                    trail = Text.assemble(
                        ("·" * index, "dim"),
                        ("●", "blue"),
                        ("·" * (len(WORKING_FRAMES) - index - 1), "dim"),
                    )
                    row = Text.assemble(("  ", ""), trail, (f"  {label}", ""))
                else:
                    filled = len(WORKING_FRAMES) - frame if removing else frame
                    track = Text.assemble(
                        (" ▰" * filled, ACCENT), (" ▱" * (len(WORKING_FRAMES) - filled), MUTED)
                    )
                    amount = (filled * 100) // len(WORKING_FRAMES)
                    row = Text.assemble((f"  {marker}  ", ACCENT), (label, TEXT))
                    if row.cell_len + track.cell_len + 6 <= min(68, console.width):
                        row.append(track)
                        row.append(f"  {amount:3}%", style=MUTED)
                    row = surface(row)
                live.update(row, refresh=True)
                sleep(0.08)
            live.update(completed)


_PROVIDER_GROUPS = (
    "API key",
    "Subscription sign-in",
    "Local gateway or runtime",
    "Custom endpoint",
)


def _choose_patch_provider(options: list[tuple[str, str]]) -> str:
    groups: dict[str, list[tuple[str, str]]] = {name: [] for name in _PROVIDER_GROUPS}
    for name, description in options:
        groups[provider_connection_type(name)].append((name, description))
    categories = [
        (group, f"{len(providers)} available") for group, providers in groups.items() if providers
    ]
    back = "Back to connection types"
    while True:
        group = select_option("Connection type", categories, layout="patch-bay")
        provider = select_option(
            "Provider",
            [*groups[group], (back, "Choose a different connection type")],
            layout="patch-bay",
        )
        if provider != back:
            return provider


def install_preview(*, wordmark: bool, layout: Layout) -> None:
    choose = partial(select_option, layout=layout)
    show_step = partial(step, layout=layout)
    banner("Install preview", "Set up a sample agent workbench.", wordmark=wordmark, layout=layout)
    simulate(("Verify release", "Prepare the runtime", "Build the workbench"), layout=layout)

    show_step(1, "Storage", "Choose where the workbench would keep sessions and memory.")
    storage = choose(
        "Database",
        [
            ("native", "Use local PostgreSQL"),
            ("docker", "Run PostgreSQL in Docker"),
            ("existing", "Use an existing PostgreSQL server"),
            ("auto", "Detect a suitable local database"),
        ],
    )

    show_step(2, "Model", "Choose a sample provider and model.")
    models = {name: default_model_for(name) for name in PROVIDERS}
    models["custom"] = "example-model"
    options = [
        (name, "OpenAI-compatible endpoint · enter a model" if name == "custom" else model)
        for name, model in models.items()
    ]
    if layout == "spotlight":
        options = [
            (name, f"{model} · {provider_connection_type(name)}") for name, model in models.items()
        ]
    provider = (
        _choose_patch_provider(options) if layout == "patch-bay" else choose("Provider", options)
    )
    model = typer.prompt("Model ID", default=models[provider]).strip() or models[provider]

    show_step(3, "Provider access", f"Preview access to {provider}.")
    sample_access = {
        "subscription": ("Simulate sign-in", "Use a sample subscription"),
        "api-key": ("Use a sample API key", "Use demo data"),
    }
    access_choices = [sample_access[mode] for mode in provider_auth_modes(provider)]
    if access_choices:
        access = choose("Access", [*access_choices, ("Skip for now", "Continue with setup")])
    else:
        access = "No key prompt"
        console.print(Text(f"  {access} for {provider} in setup.", style="dim"))

    show_step(4, "Cloud connectors", "Optional. Add a sample service or continue.")
    connector = choose(
        "Connectors",
        [
            ("Continue", "Browse later in /mcp"),
            ("GitHub", "Repositories and issues"),
            ("Google Drive", "Workspace documents"),
            ("Notion", "Pages and databases"),
        ],
    )
    review(
        "Setup choices",
        [
            ("Storage", storage),
            ("Model", f"{provider} / {model}"),
            ("Access", access),
            ("Connectors", "Skipped" if connector == "Continue" else connector),
        ],
        layout=layout,
    )

    show_step(5, "Apply settings")
    simulate(
        ("Save sample settings", "Check sample database", "Open sample workbench"), layout=layout
    )
    console.print(Text("\n  ✓  Install preview complete.", style=COMPLETION_STYLES[layout]))


def uninstall_preview(*, wordmark: bool, layout: Layout) -> None:
    show_step = partial(step, layout=layout, stages=UNINSTALL_STAGES)
    banner(
        "Uninstall preview",
        "Review what would be removed from a sample installation.",
        wordmark=wordmark,
        layout=layout,
    )
    show_step(1, "Review this installation")
    items = [
        ("PATH + shim", "~/.local/bin/machina"),
        ("Virtualenv", "~/machina/.venv"),
        ("Env file", "~/machina/.env"),
        ("Local config", "~/.machina"),
        ("Postgres database", "machina"),
        ("Source checkout", "~/machina"),
    ]
    if layout == "receipt":
        review("Sample installation", items, layout=layout)
    else:
        choice_table(("Sample item", "Example location"), items)

    show_step(2, "Choose what to remove")
    mode = select_option(
        "Uninstall mode",
        [
            ("Choose items", "Select each sample item individually"),
            ("Remove everything", "Select all sample items"),
            ("Cancel", "Close the preview"),
        ],
        layout=layout,
    )
    if mode == "Cancel":
        raise typer.Abort()
    selected = items
    if mode == "Choose items":
        selected = [
            (name, location)
            for index, (name, location) in enumerate(items)
            if typer.confirm(f"Remove sample {name}?", default=index == 0)
        ]
    if not selected:
        console.print("No sample items selected.")
        return

    show_step(3, "Confirm the plan")
    review("Uninstall plan", selected, destructive=True, layout=layout)
    if mode == "Remove everything":
        if (
            typer.prompt("Type DELETE to preview removal", default="", show_default=False)
            != "DELETE"
        ):
            raise typer.Abort()
    elif not typer.confirm("Preview these removals?", default=False):
        raise typer.Abort()

    show_step(4, "Apply removals")
    simulate([f"Remove sample {name}" for name, _ in selected], layout=layout, removing=True)
    console.print(
        Text(
            "\n  ✓  Uninstall preview complete.",
            style=COMPLETION_STYLES[layout],
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", nargs="?", choices=("install", "uninstall"))
    parser.add_argument("--layout", choices=tuple(LAYOUTS), help="Choose a visual layout")
    args = parser.parse_args()
    try:
        layout: Layout = args.layout or DEFAULT_LAYOUT
        flow = args.flow
        if flow is None:
            if args.layout is None:
                console.print(Text("\n  Machina installer previews", style="bold"))
                layout = cast(Layout, select_option("Layout", list(LAYOUTS.items())))
            banner("Preview", "Sample data only.", layout=layout)
            flow = select_option(
                "Choose a flow",
                [("install", "Set up a workbench"), ("uninstall", "Review removals")],
                layout=layout,
            )
        if flow == "install":
            install_preview(wordmark=args.flow is not None, layout=layout)
        else:
            uninstall_preview(wordmark=args.flow is not None, layout=layout)
    except (typer.Abort, KeyboardInterrupt):
        console.print(Text("\n  Preview closed.", style=MUTED))


if __name__ == "__main__":
    main()
