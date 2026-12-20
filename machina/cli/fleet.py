"""Local-first control fleet CLI: fleet status, worktrees, ship flow, triggers."""

from __future__ import annotations

import json
import os
from typing import Any

import typer
from rich.table import Table

from machina.cli import output
from machina.cli.common import _db_connected, _run
from machina.cli.output import console
from machina.db.connection import db

app = typer.Typer(help="Control fleet: external agents, worktrees, ship, and triggers.")


def _principal() -> str:
    return os.environ.get("MACHINA_OPERATOR_PRINCIPAL", "http").strip() or "http"


def _emit(data: Any, json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps(data, indent=2, sort_keys=True, default=str))
    else:
        console.print_json(json.dumps(data, default=str))


@app.command("status")
def status_command(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show discovered external agents, live ACP sessions, worktrees, triggers, team."""

    async def run():
        from machina.gateway.features.control_plane import fleet_overview

        async with _db_connected():
            await db.initialize_runtime_schema()
            return await fleet_overview(None, {})  # type: ignore[arg-type]

    payload = _run(run())
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    counts = payload.get("counts") or {}
    console.print(
        f"Fleet: {counts.get('connectedAgents', 0)} connected · "
        f"{counts.get('liveAcpSessions', 0)} live ACP · "
        f"{counts.get('pendingApprovals', 0)} pending approvals · "
        f"{counts.get('activeWorktrees', 0)} active / "
        f"{counts.get('retainedWorktrees', 0)} retained worktrees · "
        f"{counts.get('pendingDeliveries', 0)} pending triggers"
    )
    table = Table(title="External harnesses")
    table.add_column("Agent")
    table.add_column("Vendor")
    table.add_column("Installed")
    table.add_column("Connected")
    for row in payload.get("agents") or []:
        table.add_row(
            str(row.get("name")),
            str(row.get("vendor") or ""),
            "yes" if row.get("found") else "no",
            "yes" if row.get("connected") else "no",
        )
    console.print(table)
    for source in payload.get("sources") or []:
        if not source.get("ok"):
            typer.echo(f"source {source.get('name')} unavailable: {source.get('error')}", err=True)


@app.command("worktrees")
def worktrees_command(
    repo_root: str | None = typer.Option(None, "--repo-root", help="Filter by repository root"),
    limit: int = typer.Option(50, "--limit", min=1, max=200),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List worktree-isolated workers with branch, changes, ahead/behind."""

    async def run():
        from machina.gateway.features.control_plane import _worktree_rows, worktrees_list

        async with _db_connected():
            await db.initialize_runtime_schema()
            if repo_root:
                result = await worktrees_list(None, {"repoRoot": repo_root, "limit": limit})  # type: ignore[arg-type]
                return result["worktrees"]
            return await _worktree_rows(limit=limit)

    rows = _run(run())
    if json_output:
        typer.echo(json.dumps(rows, indent=2, sort_keys=True, default=str))
        return
    if not rows:
        output.muted(
            "No worktrees recorded. Delegation in a git repository isolates workers automatically."
        )
        return
    table = Table(title=f"Worktrees ({len(rows)})")
    for column in ("Worker", "Branch", "Status", "Dirty", "Ahead", "Behind", "Files"):
        table.add_column(column)
    for row in rows:
        table.add_row(
            str(row.get("sessionId") or ""),
            str(row.get("branch") or ""),
            str(row.get("status") or ""),
            "yes" if row.get("dirty") else "no",
            str(row.get("aheadCommits") or 0),
            str(row.get("behindCommits") or 0),
            str(len(row.get("changedFiles") or [])),
        )
    console.print(table)


def _parse_checks(raw: list[str]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for index, item in enumerate(raw or []):
        try:
            parsed = json.loads(item)
        except ValueError:
            raise typer.BadParameter(f"--check must be a JSON argv list, got {item!r}") from None
        if isinstance(parsed, dict):
            checks.append(parsed)
        elif isinstance(parsed, list):
            checks.append({"name": f"check-{index + 1}", "argv": parsed})
        else:
            raise typer.BadParameter("--check must be a JSON argv list or {name, argv} object")
    return checks


@app.command("ship-plan")
def ship_plan_command(
    worktree: str | None = typer.Option(None, "--worktree", help="Worktree id to ship"),
    workspace: str | None = typer.Option(None, "--workspace", help="Workspace path to ship"),
    title: str = typer.Option("", "--title"),
    body: str = typer.Option("", "--body"),
    base: str | None = typer.Option(None, "--base"),
    check: list[str] = typer.Option([], "--check", help="JSON argv list for a check command"),
    commit: bool = typer.Option(True, "--commit/--no-commit"),
    push: bool = typer.Option(False, "--push/--no-push"),
    pr: bool = typer.Option(False, "--pr/--no-pr"),
    draft: bool = typer.Option(True, "--draft/--no-draft"),
    repo: str | None = typer.Option(None, "--repo"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Create a read-only ship plan (diff, rules review, digest); executes nothing."""

    async def run():
        from machina.gateway.features.control_plane import ship_plan

        async with _db_connected():
            await db.initialize_runtime_schema()
            return await ship_plan(
                None,  # type: ignore[arg-type]
                {
                    "worktreeId": worktree,
                    "workspace": workspace,
                    "title": title,
                    "body": body,
                    "baseBranch": base,
                    "checks": _parse_checks(check),
                    "commit": commit,
                    "push": push,
                    "pr": pr,
                    "draft": draft,
                    "repo": repo,
                },
            )

    result = _run(run())
    _emit(result, json_output)


@app.command("ship-execute")
def ship_execute_command(
    ship_id: str = typer.Argument(..., help="Ship run id from ship-plan"),
    digest: str = typer.Option(..., "--digest", help="Exact plan digest"),
    confirm: bool = typer.Option(False, "--confirm", help="Explicit confirmation"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Execute a planned ship after explicit confirmation and digest match."""

    async def run():
        from machina.gateway.features.control_plane import ship_execute

        async with _db_connected():
            await db.initialize_runtime_schema()
            return await ship_execute(
                None,  # type: ignore[arg-type]
                {"shipId": ship_id, "digest": digest, "confirm": confirm},
            )

    result = _run(run())
    _emit(result, json_output)


@app.command("ship-list")
def ship_list_command(
    session: str | None = typer.Option(None, "--session"),
    limit: int = typer.Option(20, "--limit", min=1, max=100),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List recent ship runs."""

    async def run():
        from machina.gateway.features.control_plane import ship_list

        async with _db_connected():
            await db.initialize_runtime_schema()
            return await ship_list(None, {"sessionId": session, "limit": limit})  # type: ignore[arg-type]

    _emit(_run(run()), json_output)


@app.command("ship-abort")
def ship_abort_command(
    ship_id: str = typer.Argument(...),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Abort a planned ship run before execution."""

    async def run():
        from machina.gateway.features.control_plane import ship_abort

        async with _db_connected():
            await db.initialize_runtime_schema()
            return await ship_abort(None, {"shipId": ship_id})  # type: ignore[arg-type]

    _emit(_run(run()), json_output)


@app.command("acp-discover")
def acp_discover_command(
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List configured and well-known external ACP agents with availability."""

    async def run():
        from machina.gateway.features.control_plane import acp_discover

        return await acp_discover(None, {})  # type: ignore[arg-type]

    payload = _run(run())
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    table = Table(title="ACP agents")
    for column in ("Name", "Vendor", "Configured", "Found", "Path"):
        table.add_column(column)
    for row in payload.get("agents") or []:
        table.add_row(
            str(row.get("name")),
            str(row.get("vendor") or ""),
            "yes" if row.get("configured") else "no",
            "yes" if row.get("found") else "no",
            str(row.get("installedPath") or ""),
        )
    console.print(table)


@app.command("triggers")
def triggers_command(
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List event triggers and recent deliveries."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.triggers import trigger_service

            rows = await trigger_service.list()
            for row in rows:
                row["deliveries"] = await trigger_service.list_deliveries(row["id"], limit=10)
            return {"triggers": rows}

    payload = _run(run())
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    table = Table(title="Event triggers")
    for column in ("Id", "Name", "Kind", "Enabled", "Approval", "Session"):
        table.add_column(column)
    for row in payload.get("triggers") or []:
        table.add_row(
            str(row.get("id")),
            str(row.get("name")),
            str(row.get("kind")),
            "yes" if row.get("enabled") else "paused",
            "required" if row.get("requireApproval") else "auto",
            str(row.get("sessionId") or ""),
        )
    console.print(table)


@app.command("trigger-set")
def trigger_set_command(
    trigger_id: str = typer.Argument(...),
    enabled: bool = typer.Option(True, "--enabled/--paused", help="Pause or resume the trigger"),
) -> None:
    """Pause or resume an event trigger."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.gateway.features.control_plane import triggers_update

            return await triggers_update(None, {"triggerId": trigger_id, "enabled": enabled})  # type: ignore[arg-type]

    _emit(_run(run()), False)


@app.command("trigger-approve")
def trigger_approve_command(
    delivery_id: str = typer.Argument(...),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Approve a pending trigger delivery (maps to a durable ask-capped turn)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.gateway.features.control_plane import triggers_approve

            return await triggers_approve(None, {"deliveryId": delivery_id})  # type: ignore[arg-type]

    _emit(_run(run()), json_output)


@app.command("trigger-reject")
def trigger_reject_command(
    delivery_id: str = typer.Argument(...),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Reject a pending trigger delivery."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.gateway.features.control_plane import triggers_reject

            return await triggers_reject(None, {"deliveryId": delivery_id})  # type: ignore[arg-type]

    _emit(_run(run()), json_output)
