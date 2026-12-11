"""CLI for the closed-loop harness optimizer.

``python -m tools.harness_optimize`` keeps the model fixed and evolves one bounded
harness mechanism at a time against a frozen task suite. The runner and
proposer are injectable; the default proposer is Ember 1.1 max through the
OpenCode CLI, and ``--proposer grid`` explores without any model call.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from machina.cli.output import console
from machina.core.harness_variant import BASELINE_ID, HarnessVariant
from tools.harness_optimize.loop import (
    DEFAULT_PROPOSER_COMMAND,
    CommandProposer,
    CommandRunner,
    GridProposer,
    HarnessLoopError,
    HarnessOptimizer,
    HarnessSuite,
    OptimizationConfig,
    command_from_text,
    load_suite,
    save_suite,
)
from tools.harness_optimize.search import DEFAULT_PROPOSER_MODEL, PromotionConfig

app = typer.Typer(help="Evolve the harness against a frozen task suite.")

_TEMPLATE: dict[str, Any] = {
    "name": "my-harness-suite",
    "description": "One dev task and one held-out test task; edit freely.",
    "model": "",
    "runner": [],
    "tasks": [
        {
            "task_id": "write-report",
            "split": "dev",
            "prompt": "Write a file named output/report.md containing the word ok.",
            "verify": ["test -s output/report.md"],
            "timeout": 600,
        },
        {
            "task_id": "write-result",
            "split": "test",
            "prompt": "Write a file named output/result.txt containing the word ok.",
            "verify": ["test -s output/result.txt"],
            "timeout": 600,
        },
    ],
}


def _default_out() -> Path:
    return Path(".machina") / "harness"


def _reset(out: Path) -> None:
    for name in ("state.json", "test_report.json", "report.md", "trials.jsonl"):
        (out / name).unlink(missing_ok=True)
    for name in ("runs", "variants", "proposals"):
        shutil.rmtree(out / name, ignore_errors=True)


def _load_optimizer(
    suite_path: Path,
    out: Path,
    *,
    proposer: Any = None,
    config: OptimizationConfig | None = None,
    baseline: HarnessVariant | None = None,
) -> HarnessOptimizer:
    suite = load_suite(suite_path)
    return HarnessOptimizer(
        suite,
        out,
        proposer=proposer,
        runner=CommandRunner(suite.runner, model=suite.model),
        config=config,
        suite_path=suite_path,
        baseline=baseline,
    )


def _baseline(path: Path | None) -> HarnessVariant | None:
    if path is None:
        return None
    try:
        payload = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise typer.BadParameter(f"cannot read --baseline: {error}") from None
    if not isinstance(payload, dict):
        raise typer.BadParameter("--baseline must contain a JSON object")
    return HarnessVariant(
        BASELINE_ID,
        None,
        dict(payload.get("mechanisms") or {}),
    )


def _proposer(
    kind: str,
    command: str,
    model: str,
) -> Any:
    normalized = (kind or "grid").strip().lower()
    if normalized == "none":
        return None
    if normalized == "grid":
        return GridProposer()
    if normalized == "command":
        argv = command_from_text(command) if command.strip() else DEFAULT_PROPOSER_COMMAND
        return CommandProposer(argv, model=model)
    raise typer.BadParameter("--proposer must be grid, command, or none")


@app.command("init")
def init(
    suite: Path | None = typer.Option(
        None, "--suite", help="Existing suite JSON to freeze; omit for a starter suite."
    ),
    out: Path = typer.Option(_default_out(), "--out", help="Artifact directory."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing suite.json."),
) -> None:
    """Create an artifact directory and a frozen suite."""
    target = out / "suite.json"
    if target.exists() and not force:
        console.print(f"[red]{target} already exists; use --force to overwrite.[/red]")
        raise typer.Exit(1)
    out.mkdir(parents=True, exist_ok=True)
    if suite is not None:
        frozen = load_suite(suite)
    else:
        frozen = HarnessSuite.from_dict(_TEMPLATE)
    save_suite(frozen, target)
    console.print(f"Wrote [bold]{target}[/bold]")
    console.print(f"Next: [bold]python -m tools.harness_optimize run --out {out}[/bold]")


@app.command("run")
def run(
    suite: Path | None = typer.Option(
        None, "--suite", help="Suite JSON; defaults to OUT/suite.json."
    ),
    out: Path = typer.Option(_default_out(), "--out", help="Artifact directory."),
    candidates: int = typer.Option(6, "--candidates", min=0, max=100),
    trials: int = typer.Option(3, "--trials", min=1, max=10),
    proposer: str = typer.Option(
        "command",
        "--proposer",
        help="command (Ember via OpenCode), grid (no model), or none.",
    ),
    proposer_command: str = typer.Option(
        "", "--proposer-command", help="Override the proposer argv (shell-like)."
    ),
    proposer_model: str = typer.Option(
        DEFAULT_PROPOSER_MODEL, "--proposer-model", help="Proposer model id."
    ),
    test: bool = typer.Option(True, "--test/--no-test", help="Evaluate the held-out split once."),
    keep_workspaces: bool = typer.Option(
        False, "--keep-workspaces", help="Keep per-trial workspaces for inspection."
    ),
    max_rejections: int = typer.Option(3, "--max-consecutive-rejections", min=1, max=100),
    baseline: Path | None = typer.Option(
        None, "--baseline", help="Start from this variant JSON instead of the defaults."
    ),
    min_delta: float = typer.Option(0.02, "--min-delta", min=0.0, max=1.0),
    all_pass_bonus: float = typer.Option(0.05, "--all-pass-bonus", min=0.0, max=1.0),
    token_cost_per_1k: float = typer.Option(0.002, "--token-cost-per-1k", min=0.0),
    fresh: bool = typer.Option(False, "--fresh", help="Delete prior state in OUT first."),
    json_output: bool = typer.Option(False, "--json", help="Print the summary as JSON."),
) -> None:
    """Run propose → trial → promote until the candidate budget or a stop rule."""
    suite_path = suite or (out / "suite.json")
    if not suite_path.is_file():
        console.print(
            f"[red]No suite at {suite_path}. Run `python -m tools.harness_optimize init` first.[/red]"
        )
        raise typer.Exit(1)
    if fresh:
        _reset(out)
    config = OptimizationConfig(
        trials=trials,
        max_candidates=candidates,
        max_consecutive_rejections=max_rejections,
        keep_workspaces=keep_workspaces,
        promotion=PromotionConfig(
            min_delta=min_delta,
            all_pass_bonus=all_pass_bonus,
            token_cost_per_1k=token_cost_per_1k,
        ),
    )
    try:
        optimizer = _load_optimizer(
            suite_path,
            out,
            proposer=_proposer(proposer, proposer_command, proposer_model),
            config=config,
            baseline=_baseline(baseline),
        )
        summary = optimizer.run()
        if summary.get("error"):
            optimizer.report()
            console.print(f"[red]{summary['error']}[/red]")
            raise typer.Exit(1)
        if test:
            optimizer.evaluate_test()
        optimizer.report()
    except HarnessLoopError as error:
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(1) from None
    if json_output:
        console.print(json.dumps(summary, indent=2, sort_keys=True))
        return
    _print_summary(summary)
    console.print(f"Report: [bold]{out / 'report.md'}[/bold]")


@app.command("status")
def status(
    out: Path = typer.Option(_default_out(), "--out", help="Artifact directory."),
    json_output: bool = typer.Option(False, "--json", help="Print raw state as JSON."),
) -> None:
    """Show the frontier and candidate decisions without running anything."""
    state_path = out / "state.json"
    if not state_path.is_file():
        console.print(f"[red]No state at {state_path}.[/red]")
        raise typer.Exit(1)
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        console.print(f"[red]Cannot read state: {error}[/red]")
        raise typer.Exit(1) from None
    if json_output:
        console.print(json.dumps(state, indent=2, sort_keys=True))
        return
    table = Table(title=f"Harness optimization: {state.get('suite_name', out.name)}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("suite hash", str(state.get("suite_hash", ""))[:16])
    table.add_row("champion", str(state.get("champion_id", "")))
    table.add_row("frontier", " → ".join(state.get("frontier") or []))
    table.add_row("stop reason", str(state.get("stop_reason", "")))
    table.add_row("candidates", str(len(state.get("history") or [])))
    test_report = state.get("test_report") or {}
    if test_report:
        table.add_row("held-out variants", ", ".join(sorted(test_report.get("variants") or {})))
    console.print(table)
    history = state.get("history") or []
    if history:
        rows = Table(title="Decisions")
        rows.add_column("Candidate")
        rows.add_column("Mechanism")
        rows.add_column("Value")
        rows.add_column("Pooled", justify="right")
        rows.add_column("Delta", justify="right")
        rows.add_column("Decision")
        for item in history:
            rows.add_row(
                str(item.get("candidate_id", "")),
                str(item.get("mechanism", "")),
                json.dumps(item.get("value")),
                f"{float(item.get('pooled_score') or 0):.4f}",
                f"{float(item.get('delta') or 0):+.4f}",
                str(item.get("reason", "")),
            )
        console.print(rows)


@app.command("report")
def report(
    out: Path = typer.Option(_default_out(), "--out", help="Artifact directory."),
) -> None:
    """Regenerate report.md from the stored state."""
    suite_path = out / "suite.json"
    if not suite_path.is_file():
        console.print(f"[red]No frozen suite at {suite_path}.[/red]")
        raise typer.Exit(1)
    try:
        optimizer = _load_optimizer(suite_path, out)
        optimizer.report()
    except HarnessLoopError as error:
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(1) from None
    console.print(f"Report: [bold]{out / 'report.md'}[/bold]")


@app.command("apply")
def apply(
    out: Path = typer.Option(_default_out(), "--out", help="Artifact directory."),
    export: bool = typer.Option(
        False, "--export", help="Print only the shell export for the champion."
    ),
    write: Path | None = typer.Option(
        None, "--write", help="Write the champion variant JSON to this path."
    ),
) -> None:
    """Show (or export) the champion variant for a live session."""
    state_path = out / "state.json"
    if not state_path.is_file():
        console.print(f"[red]No state at {state_path}.[/red]")
        raise typer.Exit(1)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    champion_id = str(state.get("champion_id") or "")
    payload = (state.get("variants") or {}).get(champion_id)
    if not payload:
        console.print("[red]No champion variant recorded.[/red]")
        raise typer.Exit(1)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    if write is not None:
        write.parent.mkdir(parents=True, exist_ok=True)
        write.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        console.print(f"Wrote [bold]{write}[/bold]")
    line = f"export MACHINA_HARNESS_VARIANT='{encoded}'"
    if export:
        console.print(line, markup=False, highlight=False)
        return
    table = Table(title=f"Champion: {champion_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("variant", json.dumps(payload.get("mechanisms") or {}, sort_keys=True))
    table.add_row("export", line)
    console.print(table)


def _print_summary(summary: dict[str, Any]) -> None:
    table = Table(title=f"Harness optimization: {summary.get('suite', '')}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("champion", str(summary.get("champion_id", "")))
    table.add_row("stop", str(summary.get("stop_reason", "")))
    table.add_row("frontier", " → ".join(summary.get("frontier") or []))
    for label in ("baseline", "champion"):
        item = summary.get(label) or {}
        if item:
            table.add_row(
                label,
                f"mean={item.get('mean_score', 0):.4f} pooled={item.get('pooled_score', 0):.4f} "
                f"all_pass={item.get('all_pass')} tokens={item.get('mean_tokens', 0):.0f}",
            )
    console.print(table)
    for item in summary.get("candidates") or []:
        console.print(
            f"  {item.get('candidate_id')}: {item.get('mechanism')}="
            f"{json.dumps(item.get('value'))} → {item.get('decision')} "
            f"({item.get('reason')})"
        )


if __name__ == "__main__":
    app()
