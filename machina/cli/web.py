"""``machina web``: one-command hosted web app for desktop and phone.

Serves the bundled browser client and the HTTP API on loopback, pairs the
local browser through a one-time scoped device code (never by embedding the
operator API key), and prints a separate short-lived code for a phone or
another browser reached through a private tunnel such as Tailscale.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx
import typer
from rich.markup import escape

from machina.api.device_tokens import normalize_scopes
from machina.cli import output
from machina.core.sandbox_mode import SandboxReadiness, current_sandbox_readiness

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_MODE = "ask"
VALID_MODES = ("ask", "workspace", "sandbox", "full")
PAIRING_TTL_SECONDS = 300
#: Scopes minted by ``machina web`` pairing codes. ``sandbox`` is opt-in and
#: still fails closed server-side when no isolated backend is ready.
WEB_PAIRING_SCOPES: tuple[str, ...] = normalize_scopes(
    ("chat", "approve", "resident:read", "resident:write", "events", "sandbox")
)


class WebCommandError(RuntimeError):
    """A hosting failure with an operator-safe message."""


def web_url(port: int) -> str:
    return f"http://{HOST}:{port}"


def pair_url(base_url: str, code: str) -> str:
    """Put the one-time code in the URL fragment (never sent to the server)."""
    return f"{base_url.rstrip('/')}/#pair={code}"


def _configured_api_key() -> str:
    from machina.security.secrets import get_secret

    try:
        value = get_secret("MACHINA_API_KEY")
    except Exception:
        value = None
    if value and str(value).strip():
        return str(value).strip()
    return os.environ.get("MACHINA_API_KEY", "").strip()


def probe_health(base_url: str, *, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/health", timeout=timeout, trust_env=False)
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    if response.status_code != 200:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    # Never treat an arbitrary local service that merely answers /health with
    # {"status":"ok"} as Machina: mint_pairing_code_http would hand it the
    # operator API key. Require the Machina service marker (or our version
    # marker on older servers that predate the service field).
    if not isinstance(body, dict) or body.get("status") != "ok":
        return None
    return body if body.get("service") == "machina" else None


def mint_pairing_code_http(
    base_url: str,
    *,
    api_key: str,
    label: str,
    scopes: tuple[str, ...] = WEB_PAIRING_SCOPES,
) -> str:
    """Mint one pairing code on an already-running server via operator auth."""
    if not api_key:
        raise WebCommandError(
            "A Machina server is already running here, but MACHINA_API_KEY is not "
            "configured, so a pairing code cannot be minted. Sign in with an operator "
            "key in the web app, or restart the server with `machina web`."
        )
    try:
        response = httpx.post(
            f"{base_url.rstrip('/')}/api/v1/devices/pairing-codes",
            headers={"X-API-Key": api_key, "Accept": "application/json"},
            json={"label": label, "scopes": list(scopes)},
            timeout=10.0,
            trust_env=False,
        )
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise WebCommandError(
            f"Could not reach the running server: {type(error).__name__}"
        ) from None
    if response.status_code == 401:
        raise WebCommandError("The configured MACHINA_API_KEY was rejected by the running server.")
    if response.status_code != 200:
        detail = response.text[:200].strip()
        raise WebCommandError(
            f"Pairing code request failed (HTTP {response.status_code})"
            + (f": {detail}" if detail else "")
        )
    try:
        code = str(response.json().get("code") or "")
    except ValueError:
        code = ""
    if not code:
        raise WebCommandError("The running server did not return a pairing code.")
    return code


def fetch_running_meta(
    base_url: str, *, api_key: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    """Read the running server's actual workspace/modes/sandbox for an honest banner."""
    if not api_key:
        return None
    try:
        response = httpx.get(
            f"{base_url.rstrip('/')}/api/v1/mobile/meta",
            headers={"X-API-Key": api_key, "Accept": "application/json"},
            timeout=timeout,
            trust_env=False,
        )
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    if response.status_code != 200:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _readiness_from_meta(meta: dict[str, Any] | None) -> SandboxReadiness | None:
    if not meta or not isinstance(meta.get("sandbox"), dict):
        return None
    sandbox = meta["sandbox"]
    try:
        return SandboxReadiness(
            ready=bool(sandbox.get("ready")),
            backend=str(sandbox.get("backend") or "disabled"),
            state=str(sandbox.get("state") or "unavailable"),
            reason=str(sandbox.get("reason") or ""),
            isolation=str(sandbox.get("isolation") or "none"),
        )
    except Exception:
        return None


async def _mint_local_codes() -> tuple[str, str]:
    from machina.api.routes.devices import pairing_registry

    local_code, _local = await pairing_registry.issue(
        label="This browser", scopes=WEB_PAIRING_SCOPES, operator="http"
    )
    remote_code, _remote = await pairing_registry.issue(
        label="Phone or other browser", scopes=WEB_PAIRING_SCOPES, operator="http"
    )
    return local_code, remote_code


def _open_later(base_url: str, target: str, *, timeout: float = 20.0) -> None:
    """Open *target* in the local browser once the server answers /health."""

    def _worker() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if probe_health(base_url, timeout=0.5) is not None:
                try:
                    webbrowser.open(target)
                except Exception:
                    pass
                return
            time.sleep(0.25)

    threading.Thread(target=_worker, name="machina-web-open", daemon=True).start()


def print_hosting_info(
    *,
    base_url: str,
    workspace: Path,
    mode: str,
    readiness: SandboxReadiness,
    local_code: str | None,
    remote_code: str | None,
    already_running: bool = False,
) -> None:
    """Render the operator-facing URL, sandbox status, and pairing guidance."""
    if already_running:
        output.success("Machina web is already running.")
    else:
        output.success("Machina web is starting.")
    output.status_line("URL", base_url)
    output.status_line("Workspace", str(workspace))
    output.status_line("Default mode", mode)
    if readiness.ready:
        output.status_line(
            "Sandbox", f"ready ({readiness.backend}/{readiness.isolation})", "success"
        )
    else:
        output.status_line("Sandbox", f"unavailable - {readiness.reason}", "error")
    if local_code:
        output.muted("Open on this computer (single-use link, expires in 5 minutes):")
        output.console.print(f"  {escape(pair_url(base_url, local_code))}", markup=False)
    if remote_code:
        output.muted("Pair a phone or another browser (single-use code, expires in 5 minutes):")
        output.status_line("Pairing code", remote_code)
        output.muted("Expose this loopback server privately from the host, for example:")
        output.console.print(f"  tailscale serve --bg {base_url.rsplit(':', 1)[-1]}", markup=False)
        output.muted(
            "Then open the HTTPS URL on the phone and enter the pairing code. "
            "Never expose the port publicly without TLS or an identity-aware proxy."
        )
    if not local_code and not remote_code:
        output.muted(
            "Pairing is off. Open the URL and sign in with an operator API key, "
            "or run `machina web` again for a one-time code."
        )
    output.muted("Press Ctrl+C to stop. Run `machina host` for the SSH/tmux terminal mirror.")


def web(
    workspace: str = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace folder exposed to hosted sessions (default: current directory).",
    ),
    port: int = typer.Option(
        DEFAULT_PORT,
        "--port",
        "-p",
        help="Loopback port for the web app and API.",
    ),
    mode: str = typer.Option(
        DEFAULT_MODE,
        "--mode",
        "-m",
        help="Default execution mode for new sessions: ask|workspace|sandbox|full.",
    ),
    open_browser: bool = typer.Option(
        True,
        "--open/--no-open",
        help="Open the paired web app in the local browser once the server is ready.",
    ),
    pair: bool = typer.Option(
        True,
        "--pair/--no-pair",
        help="Mint one-time pairing codes for this browser and a phone.",
    ),
) -> None:
    """Serve the hosted web app and API on loopback with one-command pairing."""
    directory = Path(workspace).expanduser().resolve() if workspace else Path.cwd().resolve()
    if not directory.is_dir():
        output.error(f"Workspace is not a directory: {directory}")
        raise typer.Exit(1)
    if not 1 <= port <= 65535:
        output.error("port must be between 1 and 65535.")
        raise typer.Exit(1)
    selected_mode = mode.strip().lower()
    if selected_mode not in VALID_MODES:
        output.error(f"mode must be one of: {', '.join(VALID_MODES)}.")
        raise typer.Exit(1)

    base_url = web_url(port)
    existing_health = probe_health(base_url)
    readiness: SandboxReadiness = asyncio.run(current_sandbox_readiness(probe_if_missing=True))
    if existing_health is not None:
        local_code = remote_code = None
        api_key = _configured_api_key()
        if pair:
            try:
                local_code = mint_pairing_code_http(
                    base_url,
                    api_key=api_key,
                    label="This browser",
                    scopes=WEB_PAIRING_SCOPES,
                )
                remote_code = mint_pairing_code_http(
                    base_url,
                    api_key=api_key,
                    label="Phone or other browser",
                    scopes=WEB_PAIRING_SCOPES,
                )
            except WebCommandError as error:
                output.error(str(error))
                raise typer.Exit(1) from None
        running_meta = fetch_running_meta(base_url, api_key=api_key)
        shown_readiness = _readiness_from_meta(running_meta) or readiness
        shown_mode = selected_mode
        shown_workspace = directory
        if running_meta:
            modes = running_meta.get("modes")
            if isinstance(modes, dict) and modes.get("default"):
                shown_mode = str(modes["default"])
            workspace_info = running_meta.get("workspace")
            root = workspace_info.get("root") if isinstance(workspace_info, dict) else ""
            if isinstance(root, str) and root.strip():
                shown_workspace = Path(root)
        print_hosting_info(
            base_url=base_url,
            workspace=shown_workspace,
            mode=shown_mode,
            readiness=shown_readiness,
            local_code=local_code,
            remote_code=remote_code,
            already_running=True,
        )
        if open_browser:
            _open_later(
                base_url,
                pair_url(base_url, local_code) if local_code else base_url,
                timeout=2.0,
            )
        return

    if selected_mode == "sandbox" and not readiness.ready:
        output.error(
            f"Sandbox mode is unavailable: {readiness.reason}",
            "Configure an isolated terminal backend (docker, gvisor, kata, firecracker, "
            "or wasm) and make sure it is reachable, then run `machina web --mode sandbox` again.",
        )
        raise typer.Exit(1)

    # The server process inherits these: the web command's workspace and default
    # mode are explicit choices, not whatever ~/.machina/config.yaml last stored.
    os.environ["MACHINA_WORKSPACE_ROOT"] = str(directory)
    os.environ["MACHINA_EXECUTION_MODE"] = selected_mode

    try:
        from machina.api.app import create_app

        create_app()
    except Exception as error:
        output.error(f"Failed to initialize Machina web: {error}")
        raise typer.Exit(1) from None

    local_code = remote_code = None
    if pair:
        try:
            local_code, remote_code = asyncio.run(_mint_local_codes())
        except Exception as error:
            output.error(f"Could not create pairing codes: {error}")
            raise typer.Exit(1) from None

    print_hosting_info(
        base_url=base_url,
        workspace=directory,
        mode=selected_mode,
        readiness=readiness,
        local_code=local_code,
        remote_code=remote_code,
    )
    if open_browser:
        _open_later(base_url, pair_url(base_url, local_code) if local_code else base_url)

    import uvicorn

    from machina.db.lifecycle import acquire as acquire_db_lease
    from machina.db.lifecycle import release as release_db_lease

    db_lease = acquire_db_lease("serve")
    try:
        uvicorn.run(
            "machina.api.app:create_app",
            host=HOST,
            port=port,
            factory=True,
        )
    except KeyboardInterrupt:
        output.console.print("\n[dim]Machina web stopped.[/dim]")
    finally:
        release_db_lease(db_lease)
