"""Inspect opt-in entry-point plugins."""

from __future__ import annotations

import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from machina.cli import output
from machina.cli.output import console
from machina.platform.agent_plugins import (
    export_agent_plugin,
    install_agent_plugin,
    list_installed_agent_plugins,
    remove_agent_plugin,
    validate_agent_plugin,
)
from machina.platform.apm import (
    export_apm_bundle,
    import_apm,
    validate_apm_lockfile,
    validate_apm_manifest,
    validate_apm_policy,
    validate_apm_project,
)
from machina.plugins.loader import ENTRY_POINT_GROUP
from machina.plugins.registry import plugin_registry

app = typer.Typer(help="Inspect opt-in Machina plugins.")


def _catalog() -> list[dict[str, object]]:
    available = {
        entry.name: getattr(entry, "value", "") for entry in entry_points(group=ENTRY_POINT_GROUP)
    }
    loaded = set(plugin_registry.list())
    return [
        {
            "name": name,
            "entry": available.get(name, ""),
            "loaded": name in loaded,
        }
        for name in sorted(set(available) | loaded)
    ]


@app.command("list")
def list_plugins(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """List installed entry points and plugins loaded in this process."""
    rows = _catalog()
    if json_output:
        typer.echo(json.dumps(rows, indent=2, sort_keys=True))
        return
    if not rows:
        console.print("[yellow]No plugins installed or loaded.[/yellow]")
        return
    table = Table(title=f"Machina plugins ({len(rows)})")
    table.add_column("Name")
    table.add_column("Entry point")
    table.add_column("Loaded")
    for row in rows:
        table.add_row(
            str(row["name"]),
            str(row["entry"]),
            "yes" if row["loaded"] else "no",
        )
    console.print(table)


@app.command("loaded")
def loaded_plugins(
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List plugins loaded in the current process."""
    rows = [row for row in _catalog() if row["loaded"]]
    if json_output:
        typer.echo(json.dumps(rows, indent=2, sort_keys=True))
    elif not rows:
        console.print("[yellow]No plugins loaded in this process.[/yellow]")
    else:
        for row in rows:
            output.status_line(str(row["name"]), str(row["entry"]))


def _emit_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _detect_validation_format(path: Path) -> str:
    if path.is_file():
        name = path.name
        if name == "apm.yml":
            return "apm-manifest"
        if name == "apm.lock.yaml":
            return "apm-lockfile"
        if name == "apm-policy.yml":
            return "apm-policy"
        return "agent-plugin"
    if (path / "plugin.json").is_file():
        return "agent-plugin"
    if any((path / name).is_file() for name in ("apm.yml", "apm.lock.yaml", "apm-policy.yml")):
        return "apm-project"
    return "agent-plugin"


def _validate_path(path: Path, fmt: str) -> dict[str, Any]:
    if fmt == "agent-plugin":
        return validate_agent_plugin(path).to_dict()
    if fmt == "apm-manifest":
        return validate_apm_manifest(path)
    if fmt == "apm-lockfile":
        return validate_apm_lockfile(path, verify_files=path.parent)
    if fmt == "apm-policy":
        return validate_apm_policy(path)
    if fmt == "apm-project":
        return validate_apm_project(path)
    raise typer.BadParameter(f"unknown format {fmt!r}")


@app.command("validate")
def validate_command(
    path: str = typer.Argument(..., help="Agent Plugin directory or APM manifest/lock/policy path"),
    format_name: str = typer.Option(
        "auto",
        "--format",
        help="auto|agent-plugin|apm-manifest|apm-lockfile|apm-policy|apm-project",
    ),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Validate an Agent Plugins 1.0/1.1 package or APM YAML without executing code."""
    target = Path(path).expanduser()
    fmt = (format_name or "auto").strip().lower()
    if fmt == "auto":
        fmt = _detect_validation_format(target)
    elif fmt in ("apm", "apm-project") and target.is_dir():
        fmt = "apm-project"
    elif fmt == "agent":
        fmt = "agent-plugin"
    try:
        report = _validate_path(target, fmt)
    except typer.BadParameter as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    if json_output:
        _emit_json(report)
    else:
        valid = bool(report.get("valid"))
        style = "green" if valid else "red"
        console.print(f"[{style}]{'VALID' if valid else 'INVALID'}[/{style}] {fmt}: {target}")
        for error in report.get("errors", []):
            console.print(f"  [red]error[/red] {error.get('code')}: {error.get('message')}")
        for warning in report.get("warnings", []):
            console.print(
                f"  [yellow]warning[/yellow] {warning.get('code')}: {warning.get('message')}"
            )
    raise typer.Exit(0 if report.get("valid") else 1)


@app.command("import")
def import_command(
    path: str = typer.Argument(..., help="Agent Plugin directory or APM project/bundle"),
    format_name: str = typer.Option("auto", "--format", help="auto|agent-plugin|apm"),
    allow_mcp: list[str] = typer.Option(
        [],
        "--allow-mcp",
        help="Review and allow one validated MCP server name (repeatable; '*' allows all)",
    ),
    allow_hooks: bool = typer.Option(
        False,
        "--allow-hooks",
        help="Review and allow the package's portable hooks component",
    ),
    replace: bool = typer.Option(False, "--replace", help="Replace an existing managed plugin"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Import a validated package into Machina-managed storage (no execution)."""
    target = Path(path).expanduser()
    fmt = (format_name or "auto").strip().lower()
    if fmt == "auto":
        if target.is_file() or (
            (target / "plugin.json").is_file() and not (target / "apm.yml").is_file()
        ):
            fmt = "agent-plugin"
        elif (target / "plugin.json").is_file():
            fmt = "apm"
        elif any(
            (target / name).is_file() for name in ("apm.yml", "apm.lock.yaml", "apm-policy.yml")
        ):
            fmt = "apm"
        else:
            fmt = "agent-plugin"
    if fmt in ("agent", "agent-plugin", "agent-plugins"):
        report = install_agent_plugin(
            target,
            allow_mcp=allow_mcp,
            allow_hooks=allow_hooks,
            replace=replace,
        )
    elif fmt == "apm":
        report = import_apm(target, allow_mcp=allow_mcp, allow_hooks=allow_hooks, replace=replace)
    else:
        console.print(f"[red]Unknown format {format_name!r}[/red]")
        raise typer.Exit(2)
    ok = bool(report.get("ok"))
    if json_output:
        _emit_json(report)
    else:
        style = "green" if ok else "red"
        console.print(
            f"[{style}]{report.get('action', 'ok' if ok else 'rejected')}[/{style}] {target}"
        )
        plugin = report.get("plugin")
        if isinstance(plugin, dict):
            allowlist = plugin.get("allowlist", {})
            console.print(
                f"  plugin: {plugin.get('name')} v{plugin.get('version') or '?'} "
                f"mcp={allowlist.get('mcp', [])} hooks={allowlist.get('hooks', False)}"
            )
        if report.get("record_path"):
            console.print(f"  record: {report['record_path']}")
        for error in report.get("errors", []):
            if isinstance(error, dict):
                console.print(f"  [red]error[/red] {error.get('code')}: {error.get('message')}")
        if report.get("error"):
            console.print(f"  [red]error[/red] {report['error']}")
    raise typer.Exit(0 if ok else 1)


@app.command("installed")
def installed_command(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """List Agent Plugins imported into Machina-managed storage."""
    rows = list_installed_agent_plugins()
    if json_output:
        _emit_json(rows)
        return
    if not rows:
        console.print("[yellow]No Agent Plugins installed.[/yellow]")
        return
    table = Table(title=f"Agent Plugins ({len(rows)})")
    table.add_column("Name")
    table.add_column("Schema")
    table.add_column("Version")
    table.add_column("MCP")
    table.add_column("Hooks")
    table.add_column("Present")
    for row in rows:
        allowlist = row.get("allowlist") or {}
        table.add_row(
            str(row.get("name")),
            str(row.get("schema_version") or ""),
            str(row.get("version") or ""),
            ",".join(allowlist.get("mcp", [])) or "—",
            "yes" if allowlist.get("hooks") else "no",
            "yes" if row.get("present") else "no",
        )
    console.print(table)


@app.command("remove")
def remove_command(
    name: str = typer.Argument(..., help="Installed Agent Plugin name"),
    purge_data: bool = typer.Option(False, "--purge-data", help="Also delete PLUGIN_DATA"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Remove an imported Agent Plugin from Machina-managed storage."""
    report = remove_agent_plugin(name, purge_data=purge_data)
    if json_output:
        _emit_json(report)
    elif report.get("ok"):
        console.print(f"[green]Removed[/green] {name}")
    else:
        console.print(f"[red]{report.get('error', 'remove failed')}[/red]")
    raise typer.Exit(0 if report.get("ok") else 1)


@app.command("export")
def export_command(
    source: str = typer.Argument(..., help="Installed Agent Plugin name or package directory"),
    destination: str = typer.Argument(
        ..., help="Destination directory (must not exist unless --replace)"
    ),
    apm_bundle: bool = typer.Option(
        False, "--apm", help="Also write apm.yml and apm.lock.yaml (APM bundle)"
    ),
    replace: bool = typer.Option(
        False, "--replace", help="Replace an existing destination directory"
    ),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Export an Agent Plugin to a standalone directory (optionally APM-wrapped)."""
    if apm_bundle:
        report = export_apm_bundle(source, destination, replace=replace)
    else:
        report = export_agent_plugin(source, destination, replace=replace)
    if json_output:
        _emit_json(report)
    elif report.get("ok"):
        console.print(
            f"[green]Exported[/green] {report.get('name', source)} -> {report.get('destination', destination)}"
        )
    else:
        console.print(f"[red]{report.get('error', 'export failed')}[/red]")
    raise typer.Exit(0 if report.get("ok") else 1)


@app.command("apm-import")
def apm_import_command(
    path: str = typer.Argument(..., help="APM project directory or bundle"),
    allow_mcp: list[str] = typer.Option([], "--allow-mcp"),
    allow_hooks: bool = typer.Option(False, "--allow-hooks"),
    replace: bool = typer.Option(False, "--replace"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Validate an APM project/bundle and import its Agent Plugin (no fetching)."""
    report = import_apm(path, allow_mcp=allow_mcp, allow_hooks=allow_hooks, replace=replace)
    if json_output:
        _emit_json(report)
    else:
        style = "green" if report.get("ok") else "red"
        console.print(
            f"[{style}]{report.get('action', 'ok' if report.get('ok') else 'rejected')}[/{style}] {path}"
        )
        if report.get("record_path"):
            console.print(f"  record: {report['record_path']}")
        if report.get("error"):
            console.print(f"  [red]error[/red] {report['error']}")
    raise typer.Exit(0 if report.get("ok") else 1)


@app.command("apm-export")
def apm_export_command(
    source: str = typer.Argument(..., help="Installed Agent Plugin name or directory"),
    destination: str = typer.Argument(..., help="Destination APM bundle directory"),
    replace: bool = typer.Option(False, "--replace"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Export an Agent Plugin as an APM bundle (apm.yml + lockfile v4)."""
    report = export_apm_bundle(source, destination, replace=replace)
    if json_output:
        _emit_json(report)
    elif report.get("ok"):
        console.print(
            f"[green]Exported APM bundle[/green] {report.get('name', source)} -> {destination}"
        )
    else:
        console.print(f"[red]{report.get('error', 'export failed')}[/red]")
    raise typer.Exit(0 if report.get("ok") else 1)
