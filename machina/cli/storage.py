"""Storage accounting and optional dense-vector compaction."""

from __future__ import annotations

import json

import typer

from machina.cli import output
from machina.cli.common import EXIT_FAILED, _db_connected, _run

app = typer.Typer(help="Inspect storage growth and compact dense vectors.")


@app.command("report")
def report(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Show table/index sizes, vector bytes, retention, and recommendations."""

    async def run():
        async with _db_connected():
            from machina.core.storage import storage_report

            return await storage_report()

    payload = _run(run())
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    if payload.get("database") != "connected":
        output.error("Database is unavailable; start Machina and retry.")
        raise typer.Exit(EXIT_FAILED)
    typer.echo(f"Dense vectors: {payload['embedding_size']}")
    typer.echo(f"Disk free: {payload['disk_free']}")
    backend = payload.get("backend") or {}
    typer.echo(
        "Backend: "
        f"{backend.get('configured_backend')} -> {backend.get('resolved_backend')} "
        f"({backend.get('reason')})"
    )
    for row in payload.get("tables", []):
        if row["total_bytes"]:
            typer.echo(
                f"  {row['table']:<24} {row['total']:>10}  "
                f"rows={row['live_rows']:,} dead={row['dead_rows']:,}"
            )
    for note in payload.get("recommendations", []):
        typer.echo(f"! {note}")


@app.command("prune")
def prune(
    yes: bool = typer.Option(False, "--yes", help="Confirm deleting rows outside retention"),
) -> None:
    """Run configured audit/usage/artifact/session/context retention now."""
    if not yes:
        output.error("Refusing to prune without --yes; inspect `machina storage report` first.")
        raise typer.Exit(EXIT_FAILED)

    async def run():
        async with _db_connected():
            from machina.core.storage import prune_storage

            return await prune_storage()

    typer.echo(json.dumps(_run(run()), indent=2, sort_keys=True))


@app.command("compact")
def compact(
    model: str = typer.Option("", "--model", help="Embedding model id (default: infer)"),
    dimension: int = typer.Option(1536, "--dimension", help="Embedding dimension"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Measure without changing data"),
    vacuum: bool = typer.Option(False, "--vacuum", help="VACUUM FULL after nulling vectors"),
    persist: bool = typer.Option(
        True, "--persist/--no-persist", help="Save compact storage as the default after success"
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm the destructive compaction"),
) -> None:
    """Build turbovec, then null PostgreSQL float32 vectors and drop their indexes."""
    if not dry_run and not yes:
        output.error("Refusing to compact without --yes (use --dry-run first).")
        raise typer.Exit(EXIT_FAILED)

    async def run():
        async with _db_connected():
            from machina.core.storage import compact_vectors

            return await compact_vectors(
                model=model,
                dimension=dimension,
                dry_run=dry_run,
                vacuum=vacuum,
                persist_config=persist,
            )

    payload = _run(run())
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    if not payload.get("ok"):
        raise typer.Exit(EXIT_FAILED)


@app.command("rebuild")
def rebuild(
    model: str = typer.Option("", "--model", help="Embedding model id (default: config)"),
    dimension: int = typer.Option(1536, "--dimension", help="Embedding dimension"),
) -> None:
    """Re-embed canonical document text into a lost or compact turbovec cache."""

    async def run():
        async with _db_connected():
            from machina.core.storage import rebuild_vectors

            return await rebuild_vectors(model=model, dimension=dimension)

    payload = _run(run())
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    if not payload.get("ok"):
        raise typer.Exit(EXIT_FAILED)
