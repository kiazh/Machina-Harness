"""CLI for Machina Context OS (standalone, local-first; no database/provider needed).

Commands cover configure/pair/serve, status/doctor, inspect/export/delete, and
Agent Plugins validation/installation. Token plaintext is written only to the
requested 0600 token file and is never printed or stored in config.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer

from machina.cli.common import EXIT_FAILED

app = typer.Typer(
    help="Portable Context OS: reversible context engine, stateless MCP server, and Agent Plugin."
)
plugin_app = typer.Typer(help="Validate and install the bundled Agent Plugins package.")
app.add_typer(plugin_app, name="plugin")

_EXIT_USAGE = 2


def _echo_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))


def _fail(message: str, code: int = EXIT_FAILED) -> None:
    typer.echo(f"error: {message}")
    raise typer.Exit(code)


def _valid_name(value: str, label: str) -> str:
    from machina.context_os.engine import valid_scope_name

    if not valid_scope_name(value):
        _fail(
            f"{label} must match {label} identifier rules (1-64 chars, letters/digits/._-)",
            _EXIT_USAGE,
        )
    return value


def _open_store(path: str, *, create: bool = True):
    from machina.context_os.store import ContextOSStore

    return ContextOSStore(path, create=create)


def _store_exists(path: str) -> bool:
    return Path(path).expanduser().is_file()


def _cfg(store: str | None, project: str | None, session: str | None) -> dict[str, Any]:
    from machina.context_os.config import resolve_config

    return resolve_config(store=store, project=project, session=session)


# ── configure / pair ─────────────────────────────────────────────────────────


@app.command("configure")
def configure(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    project: str = typer.Option("local", "--project", help="Default local project scope"),
    session: str = typer.Option("default", "--session", help="Default local session scope"),
    transport: str = typer.Option("stdio", "--transport", help="stdio or http"),
    host: str = typer.Option("127.0.0.1", "--host", help="HTTP bind host (loopback by default)"),
    port: int = typer.Option(8765, "--port", help="HTTP port"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Write non-secret Context OS defaults to the local config file (0600)."""
    from machina.context_os.config import save_config
    from machina.context_os.server import validate_host

    _valid_name(project, "project")
    _valid_name(session, "session")
    if transport not in ("stdio", "http"):
        _fail("transport must be stdio or http", _EXIT_USAGE)
    if not (0 <= port <= 65535):
        _fail("port must be between 0 and 65535", _EXIT_USAGE)
    try:
        bind_host = validate_host(host)
    except ValueError as error:
        _fail(str(error), _EXIT_USAGE)
    if store is not None and not str(store).strip():
        _fail("store path must not be empty", _EXIT_USAGE)
    from machina.context_os.config import normalize_store_path

    stored_path = (
        str(normalize_store_path(store).expanduser().resolve(strict=False)) if store else ""
    )
    values = {
        "store": stored_path,
        "project": project,
        "session": session,
        "transport": transport,
        "host": bind_host,
        "port": port,
    }
    try:
        path = save_config(values)
    except OSError as error:
        _fail(f"could not write config: {error}")
    payload = {
        "configured": True,
        "config_file": str(path),
        "config_file_mode": "0600",
        "secrets_stored": False,
        **values,
    }
    if json_output:
        _echo_json(payload)
    else:
        typer.echo(f"Configured Context OS at {path} (non-secret; mode 0600).")
        typer.echo(
            f"store={values['store'] or '(default)'} project={project} session={session} "
            f"transport={transport} host={bind_host} port={port}"
        )


@app.command("pair")
def pair(
    project: str | None = typer.Option(None, "--project", help="Project this token is pinned to"),
    session: str | None = typer.Option(None, "--session", help="Session this token is pinned to"),
    all_sessions: bool = typer.Option(
        False, "--all-sessions", help="Allow any session within the project"
    ),
    label: str = typer.Option(
        "local", "--label", help="Human label for this token (metadata only)"
    ),
    read_only: bool = typer.Option(False, "--read-only", help="Mint a read-only token"),
    token_file: str | None = typer.Option(
        None, "--token-file", help="0600 file to receive the bearer token"
    ),
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Mint a scoped HTTP bearer token (hash in store, plaintext only in a 0600 file)."""
    from machina.context_os.config import config_dir, write_private_file
    from machina.context_os.constants import ROLE_RO, ROLE_RW
    from machina.context_os.store import StoreError

    cfg = _cfg(store, project, session)
    effective_project = _valid_name(str(cfg["project"]), "project")
    effective_session = _valid_name(str(cfg["session"]), "session")
    if len(label) > 80:
        _fail("label must be at most 80 characters", _EXIT_USAGE)
    if token_file is not None and not token_file.strip():
        _fail("token_file must not be empty", _EXIT_USAGE)
    target_token_file = (
        Path(token_file).expanduser()
        if token_file
        else config_dir() / f"token-{effective_project}-{effective_session}"
    )
    if target_token_file.resolve().is_dir():
        _fail("token_file must be a file path, not a directory", _EXIT_USAGE)
    try:
        store_obj = _open_store(str(cfg["store_path"]))
    except StoreError as error:
        _fail(f"{error.code}: {error.message}")
    try:
        record = store_obj.create_token(
            project=effective_project,
            session=effective_session,
            all_sessions=all_sessions,
            label=label,
            role=ROLE_RO if read_only else ROLE_RW,
        )
        try:
            write_private_file(target_token_file, record["token"] + "\n", mode=0o600)
        except OSError as error:
            store_obj.revoke_token(record["token_id"])
            _fail(f"could not write token file: {error}")
    except StoreError as error:
        _fail(f"{error.code}: {error.message}")
    payload = {key: value for key, value in record.items() if key != "token"}
    payload["token_file"] = str(target_token_file)
    payload["token_file_mode"] = "0600"
    payload["token_printed"] = False
    if json_output:
        _echo_json(payload)
    else:
        typer.echo(
            f"Paired token {record['token_id']} for project={effective_project} "
            f"session={effective_session} all_sessions={str(all_sessions).lower()} role={record['role']}."
        )
        typer.echo(
            f"Bearer token written to {target_token_file} (mode 0600). The token value is not printed."
        )
        typer.echo(
            "Start HTTP: machina context-os serve --transport http --store <store> --token-file <same file>"
        )


# ── serve ────────────────────────────────────────────────────────────────────


@app.command("serve")
def serve(
    transport: str | None = typer.Option(
        None, "--transport", help="stdio or http (default: config/stdio)"
    ),
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    project: str | None = typer.Option(None, "--project", help="Default local project scope"),
    session: str | None = typer.Option(None, "--session", help="Default local session scope"),
    host: str | None = typer.Option(None, "--host", help="HTTP bind host"),
    port: int | None = typer.Option(None, "--port", help="HTTP port"),
    port_file: str | None = typer.Option(
        None, "--port-file", help="Write the bound port to this file"
    ),
    token_file: str | None = typer.Option(
        None, "--token-file", help="0600 bearer token file (HTTP mode)"
    ),
    config: str | None = typer.Option(None, "--config", help="Path to config.json"),
    request_timeout: float = typer.Option(
        15.0, "--request-timeout", help="Per-request timeout seconds"
    ),
    rate_limit: int = typer.Option(240, "--rate-limit", help="HTTP requests per token per window"),
    rate_window: float = typer.Option(60.0, "--rate-window", help="HTTP rate-limit window seconds"),
    max_concurrency: int = typer.Option(32, "--max-concurrency", help="Max concurrent requests"),
    allow_non_loopback: bool = typer.Option(
        False, "--allow-non-loopback", help="Explicitly allow a non-loopback HTTP bind"
    ),
) -> None:
    """Serve Context OS over MCP (stateless 2026-07-28 + legacy clients) on stdio or HTTP."""
    from machina.context_os.server import main as server_main

    argv: list[str] = []
    if transport:
        argv += ["--transport", transport]
    if store:
        argv += ["--store", store]
    if project:
        argv += ["--project", project]
    if session:
        argv += ["--session", session]
    if host:
        argv += ["--host", host]
    if port is not None:
        argv += ["--port", str(port)]
    if port_file:
        argv += ["--port-file", port_file]
    if token_file:
        argv += ["--token-file", token_file]
    if config:
        argv += ["--config", config]
    argv += [
        "--request-timeout",
        str(request_timeout),
        "--rate-limit",
        str(rate_limit),
        "--rate-window",
        str(rate_window),
        "--max-concurrency",
        str(max_concurrency),
    ]
    if allow_non_loopback:
        argv.append("--allow-non-loopback")
    code = server_main(argv)
    if code:
        raise typer.Exit(code)


# ── status / doctor ──────────────────────────────────────────────────────────


def _store_status_payload(path: str) -> dict[str, Any]:
    from machina.context_os.constants import STORE_SCHEMA_VERSION
    from machina.context_os.store import ContextOSStore, StoreError

    payload: dict[str, Any] = {
        "ok": False,
        "store": str(Path(path).expanduser()),
        "exists": _store_exists(path),
        "schema_version": None,
        "size_bytes": 0,
        "scopes": [],
        "tokens": 0,
        "error": "",
    }
    if not payload["exists"]:
        payload["error"] = "store_not_initialized"
        return payload
    try:
        store_obj = ContextOSStore(path)
        info = store_obj.inspect(recent_limit=0)
        payload.update(
            {
                "ok": True,
                "schema_version": STORE_SCHEMA_VERSION,
                "size_bytes": info["size_bytes"],
                "scopes": [
                    {
                        "project": scope["project"],
                        "session": scope["session"],
                        "counts": scope["counts"],
                    }
                    for scope in info["scopes"]
                ],
                "tokens": len([token for token in info["tokens"] if not token["revoked"]]),
            }
        )
    except StoreError as error:
        payload["error"] = error.code
        payload["message"] = error.message
    except Exception as error:  # noqa: BLE001
        payload["error"] = "store_error"
        payload["message"] = type(error).__name__
    return payload


@app.command("status")
def status(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Show Context OS config summary, store health, scopes, and counts (no secrets)."""
    from machina.context_os.config import config_path, file_mode_ok

    cfg = _cfg(store, None, None)
    store_payload = _store_status_payload(str(cfg["store_path"]))
    cpath = config_path()
    payload = {
        "product": "machina-context-os",
        "config_file": str(cpath),
        "config_present": cpath.is_file(),
        "config_mode_ok": file_mode_ok(cpath) if cpath.is_file() else True,
        "default_transport": cfg.get("transport"),
        "default_host": cfg.get("host"),
        "default_port": cfg.get("port"),
        "default_project": cfg.get("project"),
        "default_session": cfg.get("session"),
        "store_status": store_payload,
    }
    if json_output:
        _echo_json(payload)
        return
    status_obj = store_payload
    typer.echo(f"Context OS status: {'ok' if status_obj['ok'] else 'unhealthy'}")
    typer.echo(f"config: {cpath} ({'present' if payload['config_present'] else 'defaults'})")
    typer.echo(
        f"store: {status_obj['store']} ({'exists' if status_obj['exists'] else 'not initialized'})"
    )
    if status_obj["ok"]:
        typer.echo(
            f"schema={status_obj['schema_version']} scopes={len(status_obj['scopes'])} "
            f"active_tokens={status_obj['tokens']} bytes={status_obj['size_bytes']}"
        )
        for scope in status_obj["scopes"]:
            counts = scope["counts"]
            typer.echo(
                f"  {scope['project']}/{scope['session']}: artifacts={counts['artifacts']} "
                f"chunks={counts['chunks']} compressions={counts['compressions']} "
                f"checkpoints={counts['checkpoints']} memories={counts['memories']}"
            )
    else:
        typer.echo(
            f"error: {status_obj.get('error', 'unhealthy')}"
            + (f" — {status_obj.get('message', '')}" if status_obj.get("message") else "")
        )


@app.command("doctor")
def doctor(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    plugin_path: str | None = typer.Option(
        None, "--plugin", help="Additional Agent Plugin directory to validate"
    ),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Check Python, store integrity/permissions, bundled plugins, and local config."""
    from machina.context_os.config import config_path, file_mode_ok
    from machina.context_os.plugin_package import bundled_plugin_path, validate_plugin
    from machina.context_os.store import ContextOSStore, StoreCorruptError, StoreError

    cfg = _cfg(store, None, None)
    path = str(cfg["store_path"])
    checks: list[dict[str, Any]] = []
    py_ok = sys.version_info >= (3, 11)
    checks.append(
        {
            "name": "python_version",
            "ok": py_ok,
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}",
            "hint": "" if py_ok else "Python 3.11+ is required",
        }
    )
    cpath = config_path()
    if cpath.is_file():
        mode_ok = file_mode_ok(cpath)
        checks.append(
            {
                "name": "config_permissions",
                "ok": mode_ok,
                "detail": str(cpath),
                "hint": "" if mode_ok else "chmod 600 the context-os config file",
            }
        )
    else:
        checks.append(
            {
                "name": "config_permissions",
                "ok": True,
                "detail": "not configured (defaults)",
                "hint": "",
            }
        )
    exists = _store_exists(path)
    checks.append(
        {
            "name": "store_file",
            "ok": exists,
            "detail": str(path),
            "hint": ""
            if exists
            else "run `machina context-os pair` or `serve` to initialize the local store",
        }
    )
    if exists:
        try:
            store_obj = ContextOSStore(path, create=False)
            report = store_obj.doctor()
            for item in report["checks"]:
                checks.append(
                    {
                        "name": f"store_{item['name']}",
                        "ok": bool(item["ok"]),
                        "detail": str(item.get("detail", "")),
                        "hint": ""
                        if item["ok"]
                        else "restore a known-good store backup or re-export from another copy",
                    }
                )
            info = store_obj.inspect(recent_limit=0)
            for token in info["tokens"]:
                pass  # token metadata only; never inspect or print secret material
        except StoreCorruptError as error:
            checks.append(
                {
                    "name": "store_integrity_check",
                    "ok": False,
                    "detail": f"store_corrupt: {error.message}",
                    "hint": "the store file is corrupted; restore a backup; do not delete without exporting first",
                }
            )
        except StoreError as error:
            checks.append(
                {
                    "name": "store_open",
                    "ok": False,
                    "detail": f"{error.code}: {error.message}",
                    "hint": "verify the store path and file permissions",
                }
            )
        except Exception as error:  # noqa: BLE001
            checks.append(
                {
                    "name": "store_open",
                    "ok": False,
                    "detail": type(error).__name__,
                    "hint": "delete/restore via backup; report the failure type",
                }
            )
    for version, relative in (("1.1.0", "agent_plugins/v1_1_0"), ("1.0.0", "agent_plugins/v1_0_0")):
        validation = validate_plugin(bundled_plugin_path(version))
        checks.append(
            {
                "name": f"bundled_plugin_{version}",
                "ok": bool(validation["ok"]),
                "detail": f"{relative} name={validation.get('name', '')}",
                "hint": "" if validation["ok"] else "; ".join(validation.get("errors", [])[:3]),
            }
        )
    if plugin_path:
        validation = validate_plugin(plugin_path)
        checks.append(
            {
                "name": "plugin_validation",
                "ok": bool(validation["ok"]),
                "detail": str(Path(plugin_path).expanduser()),
                "hint": "" if validation["ok"] else "; ".join(validation.get("errors", [])[:5]),
            }
        )
    ok = all(check["ok"] for check in checks)
    payload = {"ok": ok, "checks": checks}
    if json_output:
        _echo_json(payload)
    else:
        typer.echo(f"Context OS doctor: {'ok' if ok else 'problems found'}")
        for check in checks:
            marker = "ok" if check["ok"] else "FAIL"
            line = f"  [{marker}] {check['name']}: {check['detail']}"
            if not check["ok"] and check.get("hint"):
                line += f" — {check['hint']}"
            typer.echo(line)
    if not ok:
        raise typer.Exit(EXIT_FAILED)


# ── inspect / export / delete ────────────────────────────────────────────────


@app.command("inspect")
def inspect_data(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    project: str | None = typer.Option(None, "--project", help="Filter project"),
    session: str | None = typer.Option(None, "--session", help="Filter session (requires project)"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Inspect local scopes and metadata (ids, counts, kinds, timestamps; no secrets)."""
    from machina.context_os.store import StoreError

    if session is not None and project is None:
        _fail("--session requires --project", _EXIT_USAGE)
    cfg = _cfg(store, project, session)
    path = str(cfg["store_path"])
    if project is not None:
        _valid_name(project, "project")
    if session is not None:
        _valid_name(session, "session")
    if not _store_exists(path):
        payload = {"store": path, "exists": False, "scopes": [], "tokens": [], "size_bytes": 0}
        if json_output:
            _echo_json(payload)
        else:
            typer.echo(f"Store not initialized: {path}")
        return
    try:
        store_obj = _open_store(path, create=False)
        info = store_obj.inspect(project=project, session=session)
    except StoreError as error:
        _fail(f"{error.code}: {error.message}")
    payload = {"exists": True, **info}
    if json_output:
        _echo_json(payload)
        return
    typer.echo(
        f"Store: {info['store']} ({info['size_bytes']} bytes, schema {info['schema_version']})"
    )
    if not info["scopes"]:
        typer.echo("No scopes stored.")
    for scope in info["scopes"]:
        counts = scope["counts"]
        typer.echo(
            f"{scope['project']}/{scope['session']}: artifacts={counts['artifacts']} "
            f"chunks={counts['chunks']} compressions={counts['compressions']} "
            f"checkpoints={counts['checkpoints']} memories={counts['memories']}"
        )
    active_tokens = [token for token in info["tokens"] if not token["revoked"]]
    typer.echo(f"Tokens: {len(active_tokens)} active / {len(info['tokens'])} total")


@app.command("export")
def export_data(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    project: str | None = typer.Option(None, "--project", help="Export only this project"),
    session: str | None = typer.Option(
        None, "--session", help="Export only this session (requires project)"
    ),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Write JSON export atomically to this 0600 file"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print JSON to stdout (when no --output)"
    ),
) -> None:
    """Export local Context OS data as JSON (token hashes are never exported)."""
    from machina.context_os.config import write_private_file
    from machina.context_os.store import StoreError

    if session is not None and project is None:
        _fail("--session requires --project", _EXIT_USAGE)
    if project is not None:
        _valid_name(project, "project")
    if session is not None:
        _valid_name(session, "session")
    cfg = _cfg(store, None, None)
    path = str(cfg["store_path"])
    if not _store_exists(path):
        _fail("store is not initialized; nothing to export")
    try:
        store_obj = _open_store(path, create=False)
        data = store_obj.export_data(project=project, session=session)
    except StoreError as error:
        _fail(f"{error.code}: {error.message}")
    serialized = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if output:
        try:
            target = write_private_file(output, serialized, mode=0o600)
        except OSError as error:
            _fail(f"could not write export: {error}")
        summary = {
            "exported": True,
            "output": str(target),
            "output_mode": "0600",
            "scopes": len(data["scopes"]),
            "bytes": len(serialized.encode("utf-8")),
            "filters": data["filters"],
        }
        if json_output:
            _echo_json(summary)
        else:
            typer.echo(
                f"Exported {len(data['scopes'])} scope(s) to {target} ({summary['bytes']} bytes, mode 0600)."
            )
        return
    typer.echo(serialized, nl=False)


@app.command("delete")
def delete_data(
    store: str | None = typer.Option(None, "--store", help="Local store file or directory"),
    project: str | None = typer.Option(None, "--project", help="Delete all scopes in this project"),
    session: str | None = typer.Option(
        None, "--session", help="Delete one session (requires --project)"
    ),
    all_data: bool = typer.Option(
        False, "--all", help="Delete all local Context OS data (including tokens)"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm the destructive deletion"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Delete one scope, a project, or all data transactionally (requires --yes)."""
    from machina.context_os.store import StoreError

    if all_data and (project is not None or session is not None):
        _fail("--all cannot be combined with --project/--session", _EXIT_USAGE)
    if not all_data and project is None:
        _fail("provide --project (optionally with --session) or --all", _EXIT_USAGE)
    if session is not None and project is None:
        _fail("--session requires --project", _EXIT_USAGE)
    if not yes:
        _fail("destructive operation requires --yes", _EXIT_USAGE)
    if project is not None:
        _valid_name(project, "project")
    if session is not None:
        _valid_name(session, "session")
    cfg = _cfg(store, None, None)
    path = str(cfg["store_path"])
    if not _store_exists(path):
        payload = {"ok": True, "deleted": False, "reason": "store_not_initialized", "removed": {}}
        if json_output:
            _echo_json(payload)
        else:
            typer.echo("Store not initialized; nothing to delete.")
        return
    try:
        store_obj = _open_store(path, create=False)
        result = store_obj.delete(project=project, session=session, all_data=all_data)
    except StoreError as error:
        _fail(f"{error.code}: {error.message}")
    except ValueError as error:
        _fail(str(error), _EXIT_USAGE)
    payload = {"ok": True, "deleted": True, **result}
    if json_output:
        _echo_json(payload)
    else:
        total = sum(int(value) for value in result["removed"].values())
        typer.echo(f"Deleted {total} row(s) across {len(result['removed'])} tables.")
        if total == 0:
            typer.echo("No matching rows were present.")


# ── Agent Plugin commands ────────────────────────────────────────────────────


def _normalize_plugin_version(version: str) -> str:
    mapping = {"1.1": "1.1.0", "1.0": "1.0.0"}
    normalized = mapping.get(version.strip(), version.strip())
    if normalized not in ("1.1.0", "1.0.0"):
        _fail("version must be 1.1.0/1.1 or 1.0.0/1.0", _EXIT_USAGE)
    return normalized


@plugin_app.command("path")
def plugin_path(
    version: str = typer.Option(
        "1.1.0", "--version", help="Agent Plugins version (1.1.0 or 1.0.0)"
    ),
) -> None:
    """Print the bundled Agent Plugin package path."""
    from machina.context_os.plugin_package import bundled_plugin_path

    resolved = _normalize_plugin_version(version)
    typer.echo(str(bundled_plugin_path(resolved)))


@plugin_app.command("validate")
def plugin_validate(
    path: str = typer.Argument(..., help="Plugin directory to validate"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Validate an Agent Plugins 1.0.0/1.1.0 package (manifest, skills, MCP, hooks, containment)."""
    from machina.context_os.plugin_package import validate_plugin

    result = validate_plugin(path)
    if json_output:
        _echo_json(result)
    else:
        typer.echo(
            f"Agent Plugin validation: {'ok' if result['ok'] else 'invalid'} "
            f"(spec={result.get('spec_version') or 'unknown'} name={result.get('name') or '-'})"
        )
        typer.echo(
            f"  skills={len(result['skills']['skills'])} "
            f"mcp_servers={len(result['mcp']['servers'])} "
            f"hook_handlers={len(result['hooks']['handlers'])}"
        )
        for message in result.get("errors", []):
            typer.echo(f"  error: {message}")
        for message in result.get("warnings", []):
            typer.echo(f"  warning: {message}")
    if not result["ok"]:
        raise typer.Exit(EXIT_FAILED)


@plugin_app.command("install")
def plugin_install(
    target: str = typer.Option(
        ..., "--target", help="Destination directory for the plugin package"
    ),
    version: str = typer.Option("1.1.0", "--version", help="Bundled version (1.1.0 or 1.0.0)"),
    source: str | None = typer.Option(
        None, "--source", help="Install from this directory instead of the bundled package"
    ),
    force: bool = typer.Option(False, "--force", help="Replace a non-empty target directory"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
    """Copy a validated Agent Plugin package (pure file copy; never executes plugin/repo code)."""
    from machina.context_os.plugin_package import install_plugin

    resolved_version = _normalize_plugin_version(version)
    result = install_plugin(
        target,
        version=resolved_version,
        source=source,
        force=force,
    )
    summary = {key: value for key, value in result.items() if key != "validation"}
    if json_output:
        _echo_json({**summary, "ok": bool(result["ok"])})
    elif result["ok"]:
        typer.echo(
            f"Installed Agent Plugin {result.get('name', '')} ({result.get('version', '')}) "
            f"to {result.get('target', '')} (validated after copy; no code executed)."
        )
    else:
        typer.echo(
            f"Agent Plugin install failed at {result.get('stage', 'unknown')}: {result.get('error', 'validation failed')}"
        )
        for message in result.get("validation", {}).get("errors", [])[:8]:
            typer.echo(f"  error: {message}")
    if not result["ok"]:
        raise typer.Exit(EXIT_FAILED)


__all__ = ["app", "plugin_app"]
