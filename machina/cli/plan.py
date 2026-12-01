"""Inspect and maintain the durable OpenSpec plan graph."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.table import Table

from machina.cli import output
from machina.cli.common import _db_connected, _run
from machina.cli.output import console
from machina.db.connection import db
from machina.plan import service

app = typer.Typer(help="Inspect and maintain OpenSpec plans.")


def _workspace(value: str | None) -> str:
    return str(Path(value).expanduser().resolve()) if value else str(service.workspace())


@app.command("list")
def list_command(
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace root"),
    include_archived: bool = typer.Option(False, "--archived", help="Include archived plans"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """List indexed plans and task progress."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            return await service.list_changes(
                workspace_root=_workspace(workspace), include_archived=include_archived
            )

    rows = _run(run())
    if json_output:
        typer.echo(json.dumps(rows, indent=2, sort_keys=True))
        return
    if not rows:
        output.muted("No plans found.")
        return
    table = Table(title=f"Plans ({len(rows)})")
    table.add_column("Change")
    table.add_column("Status")
    table.add_column("Tasks", justify="right")
    table.add_column("Title")
    for row in rows:
        table.add_row(
            str(row.get("change_id") or ""),
            str(row.get("status") or ""),
            f"{row.get('done_count', 0)}/{row.get('task_count', 0)}",
            str(row.get("title") or ""),
        )
    console.print(table)


@app.command("archive-completed")
def archive_completed_command(
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace root"),
    apply: bool = typer.Option(False, "--apply", help="Actually archive the completed plans"),
) -> None:
    """Archive plans whose every task is done, applying delta specs to baseline."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            changes = await service.list_changes(workspace_root=_workspace(workspace))
            completed = [
                change
                for change in changes
                if change["task_count"] > 0
                and change["done_count"] == change["task_count"]
                and change["status"] != "archived"
            ]
            if not apply:
                for change in completed:
                    console.print(
                        f"[bold]{change['change_id']}[/bold]  "
                        f"{change['done_count']}/{change['task_count']}  {change['title']}"
                    )
                output.muted(
                    f"{len(completed)} completed plan(s). Re-run with --apply to archive them."
                )
                return []
            archived = []
            for change in completed:
                try:
                    detail = await service.detail(change["change_id"], change["workspace_root"])
                    if detail["status"] == "draft":
                        await service.approve(change["change_id"], change["workspace_root"])
                    result = await service.archive(
                        change["change_id"],
                        confirm=True,
                        workspace_root=change["workspace_root"],
                    )
                    archived.append(result)
                    console.print(
                        f"[green]Archived[/green] {change['change_id']} → {result['path']}"
                    )
                except ValueError as error:
                    console.print(
                        f"[yellow]Skipped[/yellow] {change['change_id']}: {error}",
                        markup=True,
                    )
            return archived

    _run(run())
