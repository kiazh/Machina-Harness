"""``machina auth`` — sign in to subscription providers for their LLM providers.

Three providers are covered, each with ``login|status|logout``:

* ``chatgpt`` — the Codex CLI's public OAuth client (top-level ``login`` /
  ``status`` / ``logout`` remain as aliases for this one).
* ``copilot`` — GitHub's device flow (or a read-only ``gh auth token`` import)
  for a Copilot seat.
* ``grok`` — xAI's device flow for SuperGrok / X Premium+ subscriptions.
* ``cc`` — Claude Code CLI login: delegates to the installed Claude Code
  binary (`claude auth login`); Machina never reads or stores its token.
* ``hermes`` — one-click install/sign-in for the Hermes local proxy
  (``status|setup|start|stop``); the OAuth consent itself belongs to Hermes.

Every login listener binds loopback only and never logs a request line (the
one-time code and state travel in the query string); the state check uses
``hmac.compare_digest``. No token value is printed on any path. ``logout``
only ever removes Machina's own token store — the reference CLIs' credential
files (``~/.codex/auth.json``, the gh keyring) are never touched.

The Claude Code (Claude Pro/Max) and gemini-cli (Gemini Code Assist) OAuth
flows were removed 2026-10-14: both vendors' terms declare third-party reuse
of their subscription tokens not permitted. Their API-key providers
(``anthropic``, ``google``) are unaffected.
"""

from __future__ import annotations

import hmac
import json
import socketserver
import webbrowser
from contextlib import suppress
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread
from typing import Any
from urllib.parse import parse_qs, urlparse

import typer
from rich.markup import escape

from machina.cli import output
from machina.cli.output import console
from machina.security import (
    chatgpt_auth,
    claude_code_auth,
    copilot_auth,
    grok_auth,
    opencode_go_auth,
)

app = typer.Typer(
    name="auth",
    help="Sign in to subscription LLM providers (chatgpt, copilot, grok, opencode, cc).",
    no_args_is_help=True,
)

EXIT_OK = 0
EXIT_FAILED = 1
DEFAULT_TIMEOUT_SECONDS = 180.0
DEFAULT_DEVICE_TIMEOUT_SECONDS = 300.0


class _LoopbackHTTPServer(HTTPServer):
    """HTTPServer without the startup reverse-DNS lookup.

    ``HTTPServer.server_bind`` calls ``socket.getfqdn(host)``, which can stall
    for a long time on networks with a hanging resolver — a sign-in must not
    wait on DNS. The server name is cosmetic here.
    """

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class _CallbackServer:
    """One-shot loopback listener for the OAuth callback.

    The authorization code and state travel only in the browser's request
    line, so the handler never logs requests. Only a callback with the
    expected state can settle the flow; invalid requests leave it pending
    (a state mismatch is remembered so the timeout can report it instead of
    claiming no callback arrived).
    """

    def __init__(self, redirect_uri: str, state: str) -> None:
        parsed = urlparse(redirect_uri)
        host = parsed.hostname or "127.0.0.1"
        # Loopback only: the callback carries the one-time authorization code.
        self.host = "127.0.0.1" if host == "localhost" else host
        self.port = parsed.port or chatgpt_auth.CALLBACK_PORT
        self.path = parsed.path or chatgpt_auth.CALLBACK_PATH
        self._authority = parsed.netloc.lower()
        self.done = Event()
        self.code: str | None = None
        self.error: str | None = None
        self.rejected_state = False
        self._state = str(state)
        self._http: HTTPServer | None = None
        self._thread: Thread | None = None

    def start(self) -> None:
        """Bind and serve; raises OSError when the port is unavailable."""
        self._http = _LoopbackHTTPServer((self.host, self.port), self._handler())
        self._thread = Thread(
            target=self._http.serve_forever, name="machina-auth-callback", daemon=True
        )
        self._thread.start()

    def wait(self, timeout: float) -> bool:
        """True when the flow settled before *timeout* elapsed."""
        return self.done.wait(timeout)

    def stop(self) -> None:
        http, self._http = self._http, None
        if http is None:
            return
        with suppress(Exception):
            http.shutdown()
        with suppress(Exception):
            http.server_close()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        flow = self

        class _Handler(BaseHTTPRequestHandler):
            # Bound request reads so a stalled client cannot hang the server.
            timeout = 10

            def do_GET(self) -> None:  # http.server API
                flow._handle(self)

            def log_message(self, *args: Any) -> None:
                pass  # never log the request line: it carries code + state

        return _Handler

    def _handle(self, request: BaseHTTPRequestHandler) -> None:
        """Settle sign-in only after validating the callback path, host, and OAuth state."""
        parsed = urlparse(request.path)
        if parsed.path != self.path:
            self._respond(request, 404, "Not found.")
            return
        hosts = [host.lower() for host in request.headers.get_all("Host", [])]
        if parsed.netloc or hosts != [self._authority]:
            self._respond(request, 400, "Invalid callback host.")
            return
        query = parse_qs(parsed.query)
        state = (query.get("state") or [""])[0]
        if not hmac.compare_digest(state.encode("utf-8"), self._state.encode("utf-8")):
            # Never settle on an unauthenticated callback (F11/F24): a local
            # prefetcher or stale tab must not be able to abort the flow.
            self.rejected_state = True
            self._respond(request, 400, "Sign-in state did not match.")
            return
        error = (query.get("error") or [""])[0]
        if error:
            self.error = "oauth_error"
            self._respond(request, 200, "Sign-in was not completed. You can close this tab.")
            self.done.set()
            return
        code = (query.get("code") or [""])[0]
        if not code:
            self._respond(request, 400, "Missing authorization code.")
            return
        self.code = code
        self._respond(request, 200, "Signed in to ChatGPT. You can close this tab.")
        self.done.set()

    @staticmethod
    def _respond(request: BaseHTTPRequestHandler, status: int, message: str) -> None:
        body = (
            "<!doctype html><html><body style='font-family: system-ui; margin: 4rem auto; "
            f"max-width: 32rem;'><p>{message}</p></body></html>"
        ).encode()
        with suppress(BrokenPipeError, ConnectionResetError):
            request.send_response(status)
            request.send_header("Content-Type", "text/html; charset=utf-8")
            request.send_header("Content-Length", str(len(body)))
            request.end_headers()
            request.wfile.write(body)


def _expiry_text(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "unknown"
    return datetime.fromtimestamp(float(value), UTC).strftime("%Y-%m-%d %H:%M UTC")


def _print_signed_in(tokens: dict[str, Any]) -> None:
    account = tokens.get("account_id") or "unknown account"
    output.success(f"Signed in to ChatGPT ({account}).")
    output.status_line("Access token expires", _expiry_text(tokens.get("expires_at")))
    output.muted(f"Tokens live in {chatgpt_auth.auth_path()}; the chatgpt provider uses them.")


def _print_status(report: dict[str, Any]) -> None:
    console.print("[bold]ChatGPT account[/bold]")
    if not report.get("signed_in"):
        output.status_line("Status", "not signed in", "warning")
        console.print("  Sign in with [bold]machina auth login[/bold], or import the Codex CLI's")
        console.print("  credentials with [bold]machina auth login --import-codex[/bold].")
        return
    source = report.get("source")
    if source == "codex":
        detail = "signed in via Codex CLI credentials (imported on first use)"
    else:
        detail = "signed in (Machina token store)"
    if report.get("expired"):
        detail += " — access token expired, refreshes on the next call"
    output.status_line("Status", detail, "success")
    output.status_line("Account", str(report.get("account_id") or "unknown"))
    output.status_line("Expires", _expiry_text(report.get("expires_at")))
    output.status_line("Last refresh", str(report.get("last_refresh") or "—"))


def _import_codex() -> int:
    """Non-interactive ``--import-codex`` path; returns an exit code."""
    try:
        tokens = chatgpt_auth.import_from_codex()
    except OSError as error:  # never expected; keep the command honest
        output.error(f"Import failed: {error}")
        return EXIT_FAILED
    if tokens is None:
        current = chatgpt_auth.status()
        if current.get("signed_in") and current.get("source") == "machina":
            output.error(
                "Machina already has its own ChatGPT tokens; the import was refused.",
                "Run `machina auth logout` first to replace them from the Codex CLI.",
            )
            return EXIT_FAILED
        output.error(
            "No Codex CLI credentials found (~/.codex/auth.json).",
            "Run `codex login` first, or `machina auth login` to sign in here.",
        )
        return EXIT_FAILED
    _print_signed_in(tokens)
    return EXIT_OK


@app.command()
def login(
    no_browser: bool = typer.Option(
        False, "--no-browser", help="Print the URL instead of opening a browser"
    ),
    timeout: float = typer.Option(
        DEFAULT_TIMEOUT_SECONDS, "--timeout", help="Seconds to wait for the browser callback"
    ),
    import_codex: bool = typer.Option(
        False, "--import-codex", help="Copy ~/.codex/auth.json tokens (non-interactive)"
    ),
) -> None:
    """Sign in with your ChatGPT account (browser PKCE flow)."""
    if import_codex:
        raise typer.Exit(_import_codex())
    if timeout <= 0:
        raise typer.BadParameter("--timeout must be a positive number of seconds")

    request = chatgpt_auth.login_url()
    # Capture the store's authentication generation: a logout in this or
    # another process bumps it, and the exchange then refuses to publish
    # (R3-2) instead of resurrecting revoked credentials.
    generation = chatgpt_auth.credential_generation()
    console.print("[bold]Open this URL in your browser to sign in with ChatGPT:[/bold]")
    console.print(request.url, markup=False, highlight=False)

    server = _CallbackServer(request.redirect_uri, request.state)
    try:
        server.start()
    except OSError as error:
        output.error(
            f"Could not listen on {server.host}:{server.port} for the sign-in callback ({error}).",
            "Close whatever holds that port (another login?), then retry.",
        )
        raise typer.Exit(EXIT_FAILED) from None

    if not no_browser:
        with suppress(Exception):
            if not webbrowser.open(request.url):
                output.muted("Could not open a browser automatically; use the URL above.")
    output.muted(
        f"Waiting for the callback on {escape(server.host)}:{server.port} (up to {timeout:g}s)..."
    )
    try:
        settled = server.wait(timeout)
    finally:
        server.stop()

    if not settled:
        if server.rejected_state:
            output.error(
                f"Sign-in timed out after {timeout:g}s: a callback arrived but its sign-in "
                "state did not match, and no matching callback followed.",
                "Run `machina auth login` again and use the URL printed this time.",
            )
        else:
            output.error(
                f"Sign-in timed out after {timeout:g}s without a browser callback.",
                "Run `machina auth login` again.",
            )
        raise typer.Exit(EXIT_FAILED)
    if server.error:
        output.error(f"Sign-in was not completed ({server.error}).")
        raise typer.Exit(EXIT_FAILED)
    assert server.code  # a settled flow without error always carries a code
    try:
        tokens = chatgpt_auth.exchange_code(
            server.code,
            code_verifier=request.code_verifier,
            redirect_uri=request.redirect_uri,
            generation=generation,
        )
    except chatgpt_auth.ChatGPTAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    _print_signed_in(tokens)


@app.command()
def status(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show ChatGPT sign-in status; exit 0 when signed in, 1 otherwise."""
    report = chatgpt_auth.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        _print_status(report)
    raise typer.Exit(EXIT_OK if report.get("signed_in") else EXIT_FAILED)


@app.command()
def logout() -> None:
    """Remove Machina's ChatGPT token store (never ~/.codex/auth.json).

    Removal bumps the store's authentication generation (durably, next to the
    store) before the unlink, so a login exchange or refresh already in
    flight in this or another process can never recreate the store.
    """
    path = chatgpt_auth.auth_path()
    try:
        removed = chatgpt_auth.logout(path=path)
    except OSError as error:
        output.error(f"Could not remove the Machina ChatGPT token store ({error}).")
        raise typer.Exit(EXIT_FAILED) from None
    if removed:
        output.success(f"Signed out of ChatGPT (removed {path}).")
    else:
        console.print("[yellow]Already signed out (no Machina ChatGPT token store).[/yellow]")
    if chatgpt_auth.status().get("source") == "codex":
        output.muted(
            "Codex CLI credentials (~/.codex/auth.json) were left untouched and will be "
            "imported on the next call."
        )


# ─── chatgpt sub-app (aliases for the top-level commands above) ─────────────

chatgpt_app = typer.Typer(
    name="chatgpt",
    help="Sign in to your ChatGPT account for the chatgpt provider.",
    no_args_is_help=True,
)
chatgpt_app.command("login")(login)
chatgpt_app.command("status")(status)
chatgpt_app.command("logout")(logout)
app.add_typer(chatgpt_app, name="chatgpt")


# ─── grok (xAI subscription, device flow) ───────────────────────────────────


def _print_grok_status(report: dict[str, Any]) -> None:
    console.print("[bold]xAI Grok subscription[/bold]")
    if not report.get("signed_in"):
        output.status_line("Status", "not signed in", "warning")
        console.print("  Sign in with [bold]machina auth grok login[/bold].")
        return
    detail = "signed in (Machina token store)"
    if report.get("expired"):
        detail += " — access token expired, refreshes on the next call"
    output.status_line("Status", detail, "success")
    output.status_line("Account", str(report.get("account_id") or "unknown"))
    output.status_line("Expires", _expiry_text(report.get("expires_at")))
    output.muted(f"Tokens live in {grok_auth.auth_path()}; the grok provider uses them.")


@app.command("grok-login", hidden=True)
def grok_login(
    no_browser: bool = typer.Option(False, "--no-browser"),
    timeout: float = typer.Option(300.0, "--timeout"),
) -> None:
    """Sign in with a SuperGrok / X Premium+ subscription (device flow)."""
    try:
        device = grok_auth.start_device_login()
    except grok_auth.GrokAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    url = str(device.get("verification_uri_complete") or device["verification_uri"])
    code = str(device["user_code"])
    console.print("[bold]Open this URL and approve the Grok sign-in:[/bold]")
    console.print(url, markup=False, highlight=False)
    output.status_line("Code", code)
    if not no_browser:
        with suppress(Exception):
            webbrowser.open(url)
    output.muted(f"Waiting for approval (up to {timeout:g}s)...")
    try:
        tokens = grok_auth.poll_device_login(device, timeout=timeout)
    except grok_auth.GrokAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    output.success(f"Signed in to Grok ({tokens.get('account_id') or 'xAI account'}).")
    output.status_line("Expires", _expiry_text(tokens.get("expires_at")))


@app.command("grok-status", hidden=True)
def grok_status(json_output: bool = typer.Option(False, "--json")) -> None:
    report = grok_auth.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        _print_grok_status(report)
    raise typer.Exit(EXIT_OK if report.get("signed_in") else EXIT_FAILED)


@app.command("grok-logout", hidden=True)
def grok_logout() -> None:
    removed = grok_auth.logout()
    if removed:
        output.success("Signed out of Grok.")
    else:
        console.print("[yellow]Already signed out of Grok.[/yellow]")


grok_app = typer.Typer(name="grok", help="Sign in to a Grok subscription.", no_args_is_help=True)
grok_app.command("login")(grok_login)
grok_app.command("status")(grok_status)
grok_app.command("logout")(grok_logout)
app.add_typer(grok_app, name="grok")


# ─── OpenCode Go subscription (device flow) ──────────────────────────────────


def _print_opencode_go_status(report: dict[str, Any]) -> None:
    console.print("[bold]OpenCode Go subscription[/bold]")
    if not report.get("signed_in"):
        output.status_line("Status", "not signed in", "warning")
        console.print("  Sign in with [bold]machina auth opencode login[/bold].")
        return
    detail = "signed in (Machina token store)"
    if report.get("expired"):
        detail += " — access token expired, refreshes on the next call"
    output.status_line("Status", detail, "success")
    output.status_line("Email", str(report.get("email") or "unknown"))
    output.status_line(
        "Organization", str(report.get("org_name") or report.get("org_id") or "unknown")
    )
    output.status_line("Account", str(report.get("account_id") or "unknown"))
    output.status_line("Expires", _expiry_text(report.get("expires_at")))
    output.muted(
        f"Tokens live in {report.get('storage_path')}; the opencode-go provider uses them."
    )


opencode_app = typer.Typer(
    name="opencode", help="Sign in to an OpenCode Go subscription.", no_args_is_help=True
)
app.add_typer(opencode_app, name="opencode")


@opencode_app.command("login")
def opencode_login(
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open the verification URL"),
    timeout: float = typer.Option(
        DEFAULT_DEVICE_TIMEOUT_SECONDS, "--timeout", help="Seconds to wait for device approval"
    ),
) -> None:
    """Sign in to OpenCode Go with a device code."""
    if timeout <= 0:
        raise typer.BadParameter("--timeout must be a positive number of seconds")

    def choose_org(orgs: list[dict[str, Any]]) -> dict[str, Any]:
        console.print("Choose an OpenCode organization:")
        for index, org in enumerate(orgs, start=1):
            label = org.get("name") or org.get("org_id") or org.get("id") or "Organization"
            console.print(f"  {index}. {escape(str(label))}")
        while True:
            answer = typer.prompt("Organization number", default="1")
            try:
                selected = int(answer)
            except ValueError:
                selected = 0
            if 1 <= selected <= len(orgs):
                return orgs[selected - 1]
            console.print(f"[yellow]Enter a number from 1 to {len(orgs)}.[/yellow]")

    try:
        tokens = opencode_go_auth.login(
            timeout=timeout,
            output=lambda message: console.print(message, markup=False, highlight=False),
            select_org=choose_org,
            open_browser=not no_browser,
        )
    except opencode_go_auth.OpenCodeGoAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    output.success(f"Signed in to OpenCode Go ({tokens.get('org_name') or tokens.get('org_id')}).")
    output.status_line("Expires", _expiry_text(tokens.get("expires_at")))
    output.muted(f"Tokens live in {opencode_go_auth.auth_path()}.")


@opencode_app.command("status")
def opencode_status(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show OpenCode Go sign-in status; exit 0 when signed in, 1 otherwise."""
    report = opencode_go_auth.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        _print_opencode_go_status(report)
    raise typer.Exit(EXIT_OK if report.get("signed_in") else EXIT_FAILED)


@opencode_app.command("logout")
def opencode_logout() -> None:
    """Remove Machina's OpenCode Go token store."""
    try:
        removed = opencode_go_auth.logout()
    except OSError as error:
        output.error(f"Could not remove the Machina OpenCode Go token store ({error}).")
        raise typer.Exit(EXIT_FAILED) from None
    if removed:
        output.success(f"Signed out of OpenCode Go (removed {opencode_go_auth.auth_path()}).")
    else:
        console.print("[yellow]Already signed out of OpenCode Go.[/yellow]")


# ─── cc (Claude Code CLI login) ─────────────────────────────────────────────


cc_app = typer.Typer(
    name="cc",
    help="Claude Code login through the installed Claude Code CLI.",
    no_args_is_help=True,
)
app.add_typer(cc_app, name="cc")


@cc_app.command("login")
def cc_login() -> None:
    """Run Claude Code's own sign-in flow in this terminal, then verify."""
    ok, message = claude_code_auth.login_interactive()
    if ok:
        output.success(message)
    else:
        output.error(message)
    raise typer.Exit(EXIT_OK if ok else EXIT_FAILED)


@cc_app.command("status")
def cc_status(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show Claude Code sign-in status; exit 0 when signed in, 1 otherwise."""
    report = claude_code_auth.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        console.print("[bold]Claude Code[/bold]")
        if not report.get("installed"):
            output.status_line("Status", "not installed", "warning")
            output.muted(f"Install it from {claude_code_auth.INSTALL_URL}.")
            raise typer.Exit(EXIT_FAILED)
        version = report.get("version") or "unknown version"
        if report.get("signed_in"):
            output.status_line("Status", "signed in", "success")
            output.status_line("Version", str(version))
            output.status_line("Auth method", str(report.get("auth_method") or "unknown"))
            output.status_line("API provider", str(report.get("api_provider") or "unknown"))
        else:
            output.status_line("Status", "not signed in", "warning")
            output.muted(f"Run `{claude_code_auth.LOGIN_COMMAND}` in a terminal.")
    raise typer.Exit(EXIT_OK if report.get("signed_in") else EXIT_FAILED)


@cc_app.command("logout")
def cc_logout() -> None:
    """Run Claude Code's own logout command when signed in."""
    removed, message = claude_code_auth.logout()
    if removed:
        output.success(message)
    else:
        console.print(f"[yellow]{escape(message)}[/yellow]")


# ─── copilot ─────────────────────────────────────────────────────────────────


def _print_copilot_signed_in(tokens: dict[str, Any]) -> None:
    account = tokens.get("account") or "unknown account"
    family = tokens.get("token_family") or "unknown"
    output.success(f"Signed in to GitHub Copilot ({account}, {family} token).")
    output.muted(f"Tokens live in {copilot_auth.auth_path()}; the copilot provider uses them.")


def _print_copilot_status(report: dict[str, Any]) -> None:
    console.print("[bold]GitHub Copilot[/bold]")
    if not report.get("signed_in"):
        output.status_line("Status", "not signed in", "warning")
        console.print("  Sign in with [bold]machina auth copilot login[/bold] (device flow), or")
        console.print(
            "  import the gh CLI token with [bold]machina auth copilot login --import-gh[/bold]."
        )
        return
    source = report.get("source")
    if source == "gh":
        detail = "signed in via the gh CLI credential (imported on first use)"
    else:
        detail = "signed in (Machina token store)"
    output.status_line("Status", detail, "success")
    output.status_line("Account", str(report.get("account") or "unknown"))
    output.status_line("Token family", str(report.get("token_family") or "unknown"))
    output.status_line("Last refresh", str(report.get("last_refresh") or "—"))


def _import_gh() -> int:
    """Non-interactive ``--import-gh`` path; returns an exit code."""
    try:
        tokens = copilot_auth.import_from_gh_cli(fetch_login=True)
    except copilot_auth.CopilotAuthError as error:
        output.error(str(error))
        return EXIT_FAILED
    except OSError as error:  # never expected; keep the command honest
        output.error(f"Import failed: {error}")
        return EXIT_FAILED
    if tokens is None:
        current = copilot_auth.status(probe_gh=False)
        if current.get("signed_in") and current.get("source") == "machina":
            output.error(
                "Machina already has its own Copilot token; the import was refused.",
                "Run `machina auth copilot logout` first to replace it from gh.",
            )
            return EXIT_FAILED
        output.error(
            "No gh CLI credential found (or `gh auth token` returned nothing).",
            "Run `gh auth login` first, or `machina auth copilot login` for the device flow.",
        )
        return EXIT_FAILED
    _print_copilot_signed_in(tokens)
    return EXIT_OK


copilot_app = typer.Typer(
    name="copilot",
    help="Sign in to your GitHub Copilot seat for the copilot provider.",
    no_args_is_help=True,
)
app.add_typer(copilot_app, name="copilot")


@copilot_app.command("login")
def copilot_login(
    import_gh: bool = typer.Option(
        False, "--import-gh", help="Copy the token `gh auth token` holds (non-interactive)"
    ),
    timeout: float = typer.Option(
        DEFAULT_DEVICE_TIMEOUT_SECONDS,
        "--timeout",
        help="Seconds to wait for the device authorization",
    ),
) -> None:
    """Sign in with GitHub's device flow (no browser listener needed)."""
    if import_gh:
        raise typer.Exit(_import_gh())
    if timeout <= 0:
        raise typer.BadParameter("--timeout must be a positive number of seconds")

    # Capture the store's authentication generation BEFORE the flow starts: a
    # logout while the user authorizes bumps it, and the completion below then
    # refuses to recreate the store.
    generation = copilot_auth.credential_generation()
    try:
        payload = copilot_auth.device_flow_start()
    except copilot_auth.CopilotAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    verification_uri = str(payload.get("verification_uri") or "https://github.com/login/device")
    user_code = str(payload.get("user_code") or "")
    console.print("[bold]Authorize Machina for GitHub Copilot:[/bold]")
    console.print(f"  1. Open {verification_uri}", markup=False, highlight=False)
    console.print(f"  2. Enter the code: [bold]{escape(user_code)}[/bold]")
    output.muted(f"Waiting for authorization (up to {timeout:g}s)...")
    try:
        token = copilot_auth.device_flow_poll(
            str(payload.get("device_code") or ""),
            interval=float(payload.get("interval") or copilot_auth.DEVICE_POLL_INTERVAL),
            timeout=timeout,
        )
        account = copilot_auth.fetch_account(token)
        tokens = copilot_auth.publish_device_token(token, account=account, generation=generation)
    except copilot_auth.CopilotAuthError as error:
        output.error(str(error))
        raise typer.Exit(EXIT_FAILED) from None
    _print_copilot_signed_in(tokens)


@copilot_app.command("status")
def copilot_status(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show Copilot sign-in status; exit 0 when signed in, 1 otherwise."""
    report = copilot_auth.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        _print_copilot_status(report)
    raise typer.Exit(EXIT_OK if report.get("signed_in") else EXIT_FAILED)


hermes_app = typer.Typer(
    name="hermes",
    help="Set up and manage the Hermes local OpenAI proxy.",
    no_args_is_help=True,
)
app.add_typer(hermes_app, name="hermes")


@hermes_app.command("status")
def hermes_status(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """Show Hermes installation, upstream sign-in, and proxy state."""
    from machina.core import hermes_proxy

    report = hermes_proxy.status()
    if json_output:
        typer.echo(json.dumps(report, sort_keys=True))
    else:
        console.print(
            f"Hermes: {'installed' if report['installed'] else 'not installed'}"
            f" · proxy {'running' if report['running'] else 'stopped'}"
            f" · port {report['port']}"
        )
        if report.get("readyProviders"):
            console.print(f"  Signed-in upstreams: {', '.join(report['readyProviders'])}")
        if report.get("error"):
            console.print(f"  [yellow]{escape(str(report['error']))}[/yellow]")
        if not report["running"]:
            console.print("  Set it up with [bold]machina auth hermes setup[/bold].")
    raise typer.Exit(EXIT_OK if report["running"] else EXIT_FAILED)


@hermes_app.command("setup")
def hermes_setup(
    provider: str = typer.Option("auto", "--provider", help="Upstream to sign in: auto|nous|xai"),
    no_window: bool = typer.Option(
        False, "--no-window", help="Do not open the sign-in terminal window"
    ),
) -> None:
    """Install Hermes if needed, sign in, and start the proxy (one action)."""
    from machina.core import hermes_proxy

    selected = (provider or "auto").strip().lower()
    if selected not in {"auto", "nous", "xai"}:
        output.error("--provider must be auto|nous|xai")
        raise typer.Exit(EXIT_FAILED)
    if not no_window and not hermes_proxy.installed():
        console.print("Installing the official Hermes CLI — this can take a few minutes.")
    ok, message = hermes_proxy.setup(
        selected,
        # None lets setup use the current terminal when it has a TTY, and
        # otherwise open the sign-in window; --no-window never opens one.
        interactive=None if not no_window else False,
        open_window=not no_window,
    )
    # Setup can be accepted while an install/OAuth handoff is still running.
    # Only claim success after the proxy's health check actually passes.
    if hermes_proxy.reaches():
        output.success(message)
        raise typer.Exit(EXIT_OK)
    if ok:
        console.print(message)
        output.muted("Setup is in progress; check `machina auth hermes status`.")
        raise typer.Exit(EXIT_OK)
    output.error(message)
    raise typer.Exit(EXIT_FAILED)


@hermes_app.command("start")
def hermes_start() -> None:
    """Start the Hermes proxy when the CLI and an upstream login are ready."""
    from machina.core import hermes_proxy

    ok, message = hermes_proxy.start(wait=True)
    (output.success if ok else output.error)(message)
    raise typer.Exit(EXIT_OK if ok else EXIT_FAILED)


@hermes_app.command("stop")
def hermes_stop() -> None:
    """Stop only a Hermes proxy that Machina started."""
    from machina.core import hermes_proxy

    stopped, message = hermes_proxy.stop()
    if stopped:
        output.success(message)
    else:
        console.print(f"[yellow]{escape(message)}[/yellow]")
    raise typer.Exit(EXIT_OK if stopped else EXIT_FAILED)


@copilot_app.command("logout")
def copilot_logout() -> None:
    """Remove Machina's Copilot token store (never gh's credential store).

    Removal bumps the store's authentication generation before the unlink, so
    a device flow completing afterwards writes nothing. The gh CLI credential
    itself is untouched and is re-imported on the next call.
    """
    path = copilot_auth.auth_path()
    try:
        removed = copilot_auth.logout(path=path)
    except OSError as error:
        output.error(f"Could not remove the Machina Copilot token store ({error}).")
        raise typer.Exit(EXIT_FAILED) from None
    if removed:
        output.success(f"Signed out of GitHub Copilot (removed {path}).")
    else:
        console.print("[yellow]Already signed out (no Machina Copilot token store).[/yellow]")
    if copilot_auth.status().get("source") == "gh":
        output.muted(
            "The gh CLI credential was left untouched and will be imported on the next call."
        )
