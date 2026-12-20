"""Export, verify, inspect, attach, and wrap Work Receipts (v0.1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.table import Table

from machina.cli import output
from machina.cli.common import _db_connected, _resolve_session, _run
from machina.cli.output import console
from machina.db.connection import db

app = typer.Typer(help="Export, verify, inspect, attach, and wrap Work Receipts.")


def _print_capture_rows(rows: list[dict[str, Any]]) -> None:
    if not rows:
        output.muted("No receipts found.")
        return
    table = Table(title=f"Work Receipts ({len(rows)})")
    table.add_column("Turn")
    table.add_column("Status")
    table.add_column("Provenance")
    table.add_column("Checks")
    table.add_column("Disclosures")
    table.add_column("Receipt hash")
    for row in rows:
        checks = row.get("checks") or {}
        disclosures = row.get("disclosures") or {}
        table.add_row(
            escape(str(row.get("turnId") or "")),
            escape(str(row.get("status") or "")),
            escape(str(row.get("provenanceLevel") or "")),
            f"{checks.get('passed', 0)}/{checks.get('total', 0)} final={checks.get('finalDiff', 0)}",
            ", ".join(disclosures.get("flags") or []) or "none",
            escape(str(row.get("receiptHash") or "")[:16]),
        )
    console.print(table)


@app.command("status")
def status_command(
    session: str | None = typer.Option(
        None, "--session", "-s", help="Session ID (default: last active)"
    ),
    turn: str | None = typer.Option(None, "--turn", "-t", help="Turn ID"),
    limit: int = typer.Option(20, "--limit", "-n", help="Maximum rows"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """List durable Work Receipt captures for a session or turns."""

    async def run():
        from machina.receipts import service

        async with _db_connected():
            await db.initialize_runtime_schema()
            resolved = await _resolve_session(session)
            return await service.receipt_status(
                session_id=str(resolved.id), turn_id=turn, limit=limit
            )

    result = _run(run())
    if json_output:
        typer.echo(json.dumps(result, indent=2, sort_keys=True))
        return
    _print_capture_rows(list(result.get("receipts") or []))


@app.command("export")
def export_command(
    turn: str | None = typer.Option(
        None, "--turn", "-t", help="Turn ID (default: latest in session)"
    ),
    session: str | None = typer.Option(
        None, "--session", "-s", help="Session ID (default: last active)"
    ),
    out: str | None = typer.Option(None, "--out", "-o", help="Bundle output directory"),
    signer: str = typer.Option("local", "--signer", help="local | sigstore | none"),
    include_evidence: bool = typer.Option(
        False, "--include-evidence", help="Opt in to redacted diff evidence attachments"
    ),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Sign and export a Work Receipt bundle (receipt.json, HTML, attestations)."""
    if signer not in ("local", "sigstore", "none"):
        output.error("signer must be local, sigstore, or none")
        raise typer.Exit(1)

    async def run():
        from machina.receipts import service

        async with _db_connected():
            await db.initialize_runtime_schema()
            resolved = await _resolve_session(session)
            return await service.export_turn_receipt(
                session_id=str(resolved.id),
                turn_id=turn,
                out_dir=out,
                signer=signer,
                include_evidence=include_evidence,
            )

    try:
        result = _run(run())
    except Exception as error:
        output.error(str(error)[:400])
        raise typer.Exit(1) from None
    summary = {key: value for key, value in result.items() if key != "receipt"}
    if json_output:
        typer.echo(json.dumps(summary, indent=2, sort_keys=True))
        return
    output.success(f"Exported Work Receipt {result.get('receiptId')} to {result.get('outDir')}")
    console.print(f"  hash: {escape(str(result.get('receiptHash') or ''))}")
    console.print(f"  files: {len(result.get('files') or [])} ({result.get('bytes', 0)} bytes)")
    labels = result.get("signatureLabels") or []
    for label in labels:
        console.print(
            f"  signature: {escape(str(label.get('label')))} ({escape(str(label.get('identity')))})"
        )
    if not labels:
        console.print("  signature: none (unsigned receipt)")


@app.command("verify")
def verify_command(
    bundle: str = typer.Argument(..., help="Bundle directory or receipt JSON file"),
    policy: str | None = typer.Option(
        None, "--policy", "-p", help="Policy file (or repo policy path with --policy-ref)"
    ),
    policy_ref: str | None = typer.Option(
        None, "--policy-ref", help="Read --policy from this git ref (base-branch policy semantics)"
    ),
    repo: str = typer.Option(
        ".", "--repo", "-r", help="Repository/workspace root to verify against"
    ),
    reexecute: bool = typer.Option(
        False, "--reexecute", help="Re-run declared checks in a clean temporary copy"
    ),
    reexecute_timeout: int = typer.Option(
        120, "--reexecute-timeout", help="Per-check timeout (seconds)"
    ),
    output_format: str = typer.Option(
        "human", "--format", "-f", help="human | json | sarif | html"
    ),
    out: str | None = typer.Option(None, "--out", "-o", help="Write the report to this file"),
) -> None:
    """Deterministically verify a receipt bundle; never mutates the workspace."""
    if output_format not in ("human", "json", "sarif", "html"):
        output.error("format must be human, json, sarif, or html")
        raise typer.Exit(1)
    from machina.receipts.bundle import load_bundle
    from machina.receipts.reports import render_html, render_human, render_json, to_sarif
    from machina.receipts.service import verify_receipt_path

    result = verify_receipt_path(
        bundle,
        policy_path=policy if not policy_ref else None,
        policy_ref=policy_ref,
        repo_policy_path=policy if policy_ref else None,
        repo=repo,
        reexecute=reexecute,
        reexecute_timeout=reexecute_timeout,
    )
    if output_format == "json":
        text = render_json(result)
    elif output_format == "sarif":
        text = json.dumps(to_sarif(result), indent=2, sort_keys=True) + "\n"
    elif output_format == "html":
        try:
            receipt = load_bundle(bundle).receipt
        except Exception:
            receipt = None
        text = render_html(result, receipt)
    else:
        text = render_human(result)
    if out:
        try:
            Path(out).expanduser().write_text(text, encoding="utf-8")
        except OSError as error:
            output.error(f"could not write report: {error}")
            raise typer.Exit(1) from None
        output.success(
            f"Wrote {output_format} verification report to {out} (status: {result.get('status')})"
        )
    else:
        typer.echo(text, nl=False)
    status = result.get("status")
    if status == "pass":
        raise typer.Exit(0)
    if status == "review":
        raise typer.Exit(2)
    raise typer.Exit(1)


@app.command("attach-pr")
def attach_pr_command(
    bundle: str = typer.Option(..., "--bundle", "-b", help="Bundle directory or receipt JSON"),
    repo: str = typer.Option(".", "--repo", "-r", help="Repository root"),
    pr: str | None = typer.Option(None, "--pr", help="PR number (default: current branch PR)"),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm posting the receipt comment"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Attach a receipt to a PR with fixed `gh pr comment` argv after explicit confirmation."""
    from machina.receipts.github import GateError, attach_receipt_to_pr

    try:
        result = attach_receipt_to_pr(
            repo,
            bundle,
            pr_number=pr,
            confirmed=confirm,
            confirm_fn=lambda prompt: typer.confirm(prompt, default=False) if not confirm else True,
        )
    except (GateError, ValueError) as error:
        output.error(str(error)[:400])
        raise typer.Exit(1) from None
    if json_output:
        typer.echo(json.dumps(result, indent=2, sort_keys=True))
        return
    output.success(f"Attached receipt to PR #{result.get('pr')} ({result.get('bytes')} bytes)")


@app.command("wrap", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def wrap_command(
    ctx: typer.Context,
    harness: str = typer.Option(
        "generic", "--harness", help="claude | claude-code | codex | opencode | hermes | generic"
    ),
    task: str = typer.Option("", "--task", help="Task request (stored as hash + redacted excerpt)"),
    repo: str = typer.Option(".", "--repo", "-r", help="Repository/workspace root"),
    out: str | None = typer.Option(None, "--out", "-o", help="Bundle output directory"),
    hooks_file: str | None = typer.Option(
        None, "--hooks-file", help="Observed hook events JSONL from the Agent Plugin"
    ),
    self_reported: str | None = typer.Option(
        None, "--self-reported", help="External self-reported manifest JSON"
    ),
    check: list[str] | None = typer.Option(
        None, "--check", help="Declared check command run after the harness exits"
    ),
    signer: str = typer.Option("local", "--signer", help="local | sigstore | none"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Wrap an external harness (observed_hook) or self-reported manifest (self_reported)."""
    from machina.receipts.github import GateError
    from machina.receipts.wrapper import (
        SUPPORTED_HARNESSES,
        _load_self_reported,
        wrap_self_reported_manifest,
    )
    from machina.receipts.wrapper import (
        wrap_command as _wrap_command,
    )

    if harness not in SUPPORTED_HARNESSES:
        output.error(f"harness must be one of {', '.join(SUPPORTED_HARNESSES)}")
        raise typer.Exit(1)
    extra = [arg for arg in (ctx.args or []) if arg != "--"]
    command = [arg for arg in extra]
    try:
        if command:
            result = _wrap_command(
                command,
                harness=harness,
                task=task,
                repo=repo,
                out_dir=out,
                hooks_file=hooks_file,
                self_reported_file=self_reported,
                checks=check or [],
                signer=signer,
                stream=not json_output,
            )
        elif self_reported:
            manifest = _load_self_reported(self_reported)
            result = wrap_self_reported_manifest(
                manifest,
                harness=harness,
                task=task,
                repo=repo,
                out_dir=out,
                signer=signer,
            )
        else:
            output.error("wrap requires a command after `--` or --self-reported FILE")
            raise typer.Exit(1)
    except (GateError, ValueError, OSError) as error:
        output.error(str(error)[:400])
        raise typer.Exit(1) from None
    except Exception as error:
        output.error(str(error)[:400])
        raise typer.Exit(1) from None
    summary = {key: value for key, value in result.items() if key != "receipt"}
    if json_output:
        typer.echo(json.dumps(summary, indent=2, sort_keys=True))
        return
    output.success(
        f"Wrapped receipt {result.get('receiptId')} ({result.get('provenanceLevel')}); exit={result.get('exitCode')}"
    )
    if out:
        console.print(f"  bundle: {escape(str(Path(out).expanduser()))}")


__all__ = ["app"]
