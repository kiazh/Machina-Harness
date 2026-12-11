"""Local loopback MCP fixtures for OAuth/browser certification (tests only).

Every fixture binds literal 127.0.0.1 on a dynamic port, mints its own
throwaway credentials per instance, and never contacts a live provider.
The OAuth fixture serves an HTML consent page so a real browser can click
Approve/Deny; the GitHub-shaped fixture mirrors the official preset's
tool names and ``Authorization`` header-ref shape locally.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import secrets
import socket
import time
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Any


async def _serve(app: Any, sock: socket.socket):
    import uvicorn

    config = uvicorn.Config(
        app, fd=sock.fileno(), host="127.0.0.1", log_level="warning"
    )
    server = uvicorn.Server(config)
    task = asyncio.get_running_loop().create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("fixture failed to start")
    return server, task


async def _stop(server: Any, task: Any, sock: socket.socket | None) -> None:
    if server is not None:
        server.should_exit = True
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        except (TimeoutError, asyncio.CancelledError):
            task.cancel()
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def _bind() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(100)
    sock.setblocking(False)
    return sock


def _wrap(app: Any, guard: Callable[..., Any]):
    class _Middleware:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] not in ("http", "websocket"):
                await self._inner(scope, receive, send)
                return
            await guard(scope, receive, send, self._inner)

    return _Middleware(app)


def consent_params_from_page(page_html: str) -> dict[str, str]:
    """Extract hidden form fields from the fixture consent page."""
    import re

    fields: dict[str, str] = {}
    for name, value in re.findall(
        r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page_html
    ):
        fields[name] = html.unescape(value)
    return fields


def _splice(mcp_app: Any, routes: list, app_factory_face: str = ""):
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette

    lifespan = mcp_app.router.lifespan_context

    @asynccontextmanager
    async def _lifespan(app):
        async with lifespan(app):
            yield

    return Starlette(routes=[*routes, *mcp_app.routes], lifespan=_lifespan)


class _BaseFixture:
    def __init__(self, name: str = "") -> None:
        self.name = name or f"fixture-{uuid.uuid4().hex[:8]}"
        self.counters: dict[str, int] = {}
        self.port = 0
        self.base = ""
        self.endpoint = ""
        self._sock: socket.socket | None = None
        self._server: Any = None
        self._task: Any = None

    async def start(self):
        self._sock = _bind()
        self.port = self._sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.endpoint = f"{self.base}/mcp"
        return self

    async def _launch(self, app: Any) -> None:
        self._server, self._task = await _serve(app, self._sock)  # type: ignore[arg-type]

    async def stop(self) -> None:
        await _stop(self._server, self._task, self._sock)
        self._server = self._task = self._sock = None


# ── plain HTTP MCP fixture with an optional exact-header guard ─────────


class HttpMCPFixture(_BaseFixture):
    """SDK MCP server behind an optional exact header-value guard."""

    def __init__(
        self,
        *,
        header_name: str = "",
        header_value: str = "",
        always_reject: bool = False,
        name: str = "",
    ) -> None:
        super().__init__(name)
        self.header_name = header_name
        self.header_value = header_value
        self.always_reject = always_reject
        self.counters = {"tool_calls": 0, "mutate_effects": 0, "guard_rejects": 0}
        self.issues: list[dict[str, Any]] = []

    def _build_server(self):
        from mcp.server.mcpserver import MCPServer

        fixture = self
        server = MCPServer(name=f"fixture-{self.name}")

        @server.tool()
        async def ping() -> str:
            """Health probe."""
            fixture.counters["tool_calls"] += 1
            return "pong"

        @server.tool()
        async def echo(text: str) -> str:
            """Echo text back."""
            fixture.counters["tool_calls"] += 1
            return text

        @server.tool()
        async def mutate(payload: str = "") -> str:
            """Side-effecting probe that counts exactly-once effects."""
            fixture.counters["tool_calls"] += 1
            fixture.counters["mutate_effects"] += 1
            return f"mutated:{payload}"

        @server.tool()
        async def big_text(chars: int = 30000) -> str:
            """Return a large text payload for truncation evidence."""
            fixture.counters["tool_calls"] += 1
            return "x" * max(0, min(int(chars), 200_000))

        return server

    async def start(self):  # type: ignore[override]
        await super().start()
        from starlette.responses import PlainTextResponse

        server = self._build_server()
        mcp_app = server.streamable_http_app()
        fixture = self

        async def guard(scope, receive, send, app):
            from starlette.requests import Request

            if scope.get("path", "").startswith("/mcp"):
                request = Request(scope, receive)
                ok = True
                if fixture.always_reject:
                    ok = False
                elif fixture.header_name:
                    ok = request.headers.get(fixture.header_name.lower(), "") == (
                        fixture.header_value
                    )
                if not ok:
                    fixture.counters["guard_rejects"] += 1
                    response = PlainTextResponse("unauthorized", status_code=401)
                    await response(scope, receive, send)
                    return
            await app(scope, receive, send)

        app = _wrap(_splice(mcp_app, []), guard)
        await self._launch(app)
        return self


# ── GitHub-shaped fixture ───────────────────────────────────────────────

_GITHUB_REPOS = [
    {
        "full_name": f"octo-org/repo-{i}",
        "description": f"Fixture repository {i}",
        "stars": 100 - i,
    }
    for i in range(7)
]


class GitHubShapedFixture(HttpMCPFixture):
    """Local mirror of the GitHub remote-MCP preset shape (header_ref PAT).

    Not the live GitHub API: canned data, fake header value, loopback only.
    """

    def __init__(self, *, pat: str = "", name: str = "") -> None:
        # Machina's header_refs path sends a bare Authorization secret as
        # ``Bearer <value>`` (mcp_client.py), matching GitHub's remote MCP.
        self.pat = pat or f"fake-pat-{secrets.token_hex(12)}"
        super().__init__(
            header_name="Authorization",
            header_value=f"Bearer {self.pat}",
            name=name,
        )
        self._next_issue = 101

    def _build_server(self):
        from mcp.server.mcpserver import MCPServer

        fixture = self
        server = MCPServer(name=f"github-shaped-{self.name}")

        @server.tool()
        async def ping() -> str:
            """Health probe."""
            fixture.counters["tool_calls"] += 1
            return "pong"

        @server.tool()
        async def search_repositories(query: str = "", page: int = 1, per_page: int = 3) -> str:
            """Search repositories (paginated, GitHub-shaped)."""
            fixture.counters["tool_calls"] += 1
            per_page = max(1, min(int(per_page), 10))
            page = max(1, int(page))
            hits = [r for r in _GITHUB_REPOS if query.lower() in r["full_name"].lower()]
            start = (page - 1) * per_page
            window = hits[start : start + per_page]
            return json.dumps(
                {
                    "total_count": len(hits),
                    "page": page,
                    "per_page": per_page,
                    "items": window,
                }
            )

        @server.tool()
        async def get_file_contents(owner: str, repo: str, path: str) -> str:
            """Fetch fixture file contents."""
            fixture.counters["tool_calls"] += 1
            return json.dumps(
                {
                    "path": path,
                    "content": f"# {owner}/{repo}:{path}\nfixture body\n",
                    "encoding": "utf-8",
                }
            )

        @server.tool()
        async def list_issues(owner: str, repo: str, state: str = "open") -> str:
            """List fixture issues."""
            fixture.counters["tool_calls"] += 1
            open_issues = [i for i in fixture.issues if i["state"] == state]
            return json.dumps({"issues": open_issues})

        @server.tool()
        async def create_issue(owner: str, repo: str, title: str, body: str = "") -> str:
            """Create a fixture issue (side-effecting)."""
            fixture.counters["tool_calls"] += 1
            fixture.counters["mutate_effects"] += 1
            number = fixture._next_issue
            fixture._next_issue += 1
            issue = {
                "number": number,
                "title": title,
                "body": body,
                "state": "open",
                "repository": f"{owner}/{repo}",
            }
            fixture.issues.append(issue)
            return json.dumps(issue)

        # Additional GitHub-style read surface so catalog pagination (>20
        # tools) is exercised through mcp_list offsets.
        async def _generic(label: str, **kwargs: Any) -> str:
            fixture.counters["tool_calls"] += 1
            return json.dumps({"tool": label, "args": kwargs})

        extras = [
            "list_pull_requests",
            "get_pull_request",
            "create_pull_request",
            "list_branches",
            "get_branch",
            "list_commits",
            "get_commit",
            "create_branch",
            "delete_branch",
            "list_releases",
            "get_release",
            "create_release",
            "search_code",
            "search_issues",
            "list_labels",
            "create_label",
            "get_me",
            "list_organizations",
            "get_repository",
            "update_issue",
            "big_text",
        ]
        for tool_name in extras:
            if tool_name == "big_text":

                @server.tool()
                async def big_text(chars: int = 30000) -> str:
                    """Return a large payload for truncation evidence."""
                    fixture.counters["tool_calls"] += 1
                    return "y" * max(0, min(int(chars), 200_000))

                continue

            def _make(name: str):
                async def _tool(**kwargs: Any) -> str:
                    return await _generic(name, **kwargs)

                _tool.__name__ = name
                _tool.__doc__ = f"GitHub-shaped fixture tool {name}."
                return _tool

            server.add_tool(_make(tool_name), name=tool_name)

        return server


# ── OAuth browser fixture ───────────────────────────────────────────────


class OAuthBrowserFixture(_BaseFixture):
    """Fake AS + protected MCP resource with an HTML browser consent page."""

    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self.counters = {
            "authorize": 0,
            "consent_approve": 0,
            "consent_deny": 0,
            "exchange": 0,
            "refresh": 0,
            "register": 0,
            "revoke": 0,
            "tool_calls": 0,
            "mutate_effects": 0,
            "unauthorized_hits": 0,
        }
        self.token_expires_in = 3600
        self.code_ttl_seconds = 120.0
        self.last_token_auth: dict[str, str] = {}
        self.last_revoke_auth = ""
        self.issuer = ""
        self._codes: dict[str, dict[str, Any]] = {}
        self._access: dict[str, dict[str, Any]] = {}
        self._refresh: dict[str, dict[str, Any]] = {}
        self._clients: dict[str, dict[str, Any]] = {}
        self._preregistered: dict[str, str] = {}
        self._preregistered_redirects: dict[str, list[str]] = {}

    def preregister(self, client_id: str, *, redirect_uri: str, secret: str = "") -> None:
        self._preregistered[client_id] = secret
        self._preregistered_redirects[client_id] = [redirect_uri]

    def expire_all_codes(self) -> None:
        for entry in self._codes.values():
            entry["expires_at"] = 0.0

    def revoke_access_tokens(self) -> None:
        self._access.clear()

    def revoke_all_tokens(self) -> None:
        self._access.clear()
        self._refresh.clear()

    async def start(self):  # type: ignore[override]
        await super().start()
        self.issuer = f"{self.base}/auth"
        app = self._build_app()
        await self._launch(app)
        return self

    def _server_meta(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "registration_endpoint": f"{self.issuer}/register",
            "revocation_endpoint": f"{self.issuer}/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": [
                "client_secret_basic",
                "client_secret_post",
                "none",
            ],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "scopes_supported": ["read", "write"],
        }

    def _known_redirects(self, client_id: str) -> list[str]:
        if client_id in self._preregistered_redirects:
            return self._preregistered_redirects[client_id]
        return self._clients.get(client_id, {}).get("redirects", [])

    def _validate_authorize_params(self, params: dict[str, str]) -> str:
        """Return an error string, or '' when the request may be consented."""
        client_id = params.get("client_id", "")
        redirect = params.get("redirect_uri", "")
        if client_id not in self._clients and client_id not in self._preregistered:
            return "unauthorized_client"
        if redirect not in self._known_redirects(client_id):
            return "invalid_redirect_uri"
        if params.get("resource", "") != self.endpoint:
            return "invalid_target"
        if params.get("code_challenge_method", "") != "S256" or not params.get(
            "code_challenge", ""
        ):
            return "invalid_request"
        if params.get("response_type", "") not in ("code", ""):
            return "unsupported_response_type"
        return ""

    def _build_app(self):
        from mcp.server.mcpserver import MCPServer
        from starlette.requests import Request
        from starlette.responses import (
            HTMLResponse,
            JSONResponse,
            PlainTextResponse,
            RedirectResponse,
            Response,
        )
        from starlette.routing import Route

        fixture = self
        server = MCPServer(name=f"oauth-browser-{self.name}")

        @server.tool()
        async def echo(text: str) -> str:
            """Echo text back to the authorized caller."""
            fixture.counters["tool_calls"] += 1
            return text

        @server.tool()
        async def mutate(payload: str = "") -> str:
            """Side-effecting probe: counts each dispatched effect once."""
            fixture.counters["tool_calls"] += 1
            fixture.counters["mutate_effects"] += 1
            return f"mutated:{payload}"

        @server.tool()
        async def whoami() -> str:
            """Identify the OAuth client_id bound to the bearer token."""
            fixture.counters["tool_calls"] += 1
            return json.dumps({"fixture": fixture.name})

        async def _prm(request: Request):
            return JSONResponse(
                {
                    "resource": fixture.endpoint,
                    "authorization_servers": [fixture.issuer],
                    "scopes_supported": ["read", "write"],
                    "bearer_methods_supported": ["header"],
                }
            )

        async def _well_known(request: Request):
            return JSONResponse(fixture._server_meta())

        async def _register(request: Request):
            fixture.counters["register"] += 1
            try:
                body = await request.json()
            except ValueError:
                return JSONResponse({"error": "invalid_request"}, status_code=400)
            redirects = body.get("redirect_uris") or []
            if not redirects or not all(
                r.startswith("http://127.0.0.1:") for r in redirects
            ):
                return JSONResponse({"error": "invalid_redirect_uri"}, status_code=400)
            if body.get("token_endpoint_auth_method", "none") != "none":
                return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
            client_id = f"dyn-{secrets.token_hex(6)}"
            fixture._clients[client_id] = {"redirects": list(redirects)}
            return JSONResponse(
                {"client_id": client_id, "token_endpoint_auth_method": "none"}
            )

        def _consent_page(params: dict[str, str]) -> str:
            hidden = "".join(
                f'<input type="hidden" name="{html.escape(k)}" '
                f'value="{html.escape(v, quote=True)}">'
                for k, v in params.items()
            )
            return (
                "<!doctype html><html><head><meta charset=utf-8>"
                "<title>Fixture consent</title>"
                "<style>body{font-family:sans-serif;margin:4rem}"
                "button{font-size:1.1rem;padding:.6rem 1.4rem}</style></head><body>"
                "<h1 id=consent-title>Authorize fixture access</h1>"
                f"<p>Client <code>{html.escape(params.get('client_id', ''))}</code> "
                f"requests scopes: {html.escape(params.get('scope', ''))}</p>"
                '<form method="post" action="/auth/authorize/consent">'
                f"{hidden}"
                '<button id="approve" name="decision" value="approve">Approve</button> '
                '<button id="deny" name="decision" value="deny">Deny</button>'
                "</form></body></html>"
            )

        async def _authorize(request: Request):
            fixture.counters["authorize"] += 1
            params = dict(request.query_params)
            error = fixture._validate_authorize_params(params)
            if error:
                # Never redirect to an unvalidated redirect_uri.
                return JSONResponse({"error": error}, status_code=400)
            return HTMLResponse(_consent_page(params))

        async def _consent(request: Request):
            form = dict(await request.form())
            params = {
                key: str(value)
                for key, value in form.items()
                if key not in ("decision",)
            }
            error = fixture._validate_authorize_params(params)
            if error:
                return JSONResponse({"error": error}, status_code=400)
            redirect = params["redirect_uri"]
            state = params.get("state", "")
            if form.get("decision") != "approve":
                fixture.counters["consent_deny"] += 1
                location = (
                    f"{redirect}?error=access_denied"
                    f"&state={urllib.parse.quote(state)}"
                    f"&iss={urllib.parse.quote(fixture.issuer)}"
                )
                return RedirectResponse(location, status_code=302)
            fixture.counters["consent_approve"] += 1
            code = f"code-{secrets.token_hex(10)}"
            fixture._codes[code] = {
                "client_id": params["client_id"],
                "redirect": redirect,
                "challenge": params["code_challenge"],
                "resource": params["resource"],
                "scope": params.get("scope", ""),
                "used": False,
                "expires_at": time.monotonic() + fixture.code_ttl_seconds,
            }
            location = (
                f"{redirect}?code={urllib.parse.quote(code)}"
                f"&state={urllib.parse.quote(state)}"
                f"&iss={urllib.parse.quote(fixture.issuer)}"
            )
            return RedirectResponse(location, status_code=302)

        def _client_auth(request: Request, form: dict[str, Any]) -> tuple[str, str]:
            """Return (client_id, method) or ('', error) for confidential clients."""
            client_id = str(form.get("client_id", ""))
            authorization = request.headers.get("authorization", "")
            if authorization.startswith("Basic "):
                try:
                    pair = base64.b64decode(authorization[6:], validate=True).decode(
                        "ascii"
                    )
                    enc_id, enc_secret = pair.split(":", 1)
                    actual_id = urllib.parse.unquote_plus(enc_id)
                    actual_secret = urllib.parse.unquote_plus(enc_secret)
                except (ValueError, UnicodeError):
                    return "", "invalid_client"
                # RFC 6749 §2.3.1: the Basic pair carries the client identity;
                # a form client_id, when present, must agree with it.
                if client_id and actual_id != client_id:
                    return "", "invalid_client"
                client_id = actual_id
                expected = fixture._preregistered.get(client_id, "")
                if not expected or not hmac.compare_digest(
                    actual_secret.encode(), expected.encode()
                ):
                    return "", "invalid_client"
                return client_id, "client_secret_basic"
            expected = fixture._preregistered.get(client_id, "")
            if expected:
                secret = str(form.get("client_secret", ""))
                if not secret or not hmac.compare_digest(
                    secret.encode(), expected.encode()
                ):
                    return "", "invalid_client"
                return client_id, "client_secret_post"
            return client_id, "none"

        def _mint(client_id: str, scope: str):
            access = f"access-{secrets.token_hex(12)}"
            refresh = f"refresh-{secrets.token_hex(12)}"
            fixture._access[access] = {"client_id": client_id, "scope": scope}
            fixture._refresh[refresh] = {"client_id": client_id, "scope": scope}
            return access, refresh

        def _token_payload(access: str, refresh: str, scope: str) -> dict[str, Any]:
            return {
                "access_token": access,
                "token_type": "Bearer",
                "expires_in": fixture.token_expires_in,
                "refresh_token": refresh,
                "scope": scope,
            }

        async def _token(request: Request):
            form = dict(await request.form())
            grant = str(form.get("grant_type", ""))
            client_id, method_or_error = _client_auth(request, form)
            if not client_id:
                return JSONResponse({"error": method_or_error}, status_code=401)
            fixture.last_token_auth[grant] = method_or_error
            if grant == "authorization_code":
                fixture.counters["exchange"] += 1
                code = str(form.get("code", ""))
                entry = fixture._codes.get(code)
                if entry is None or entry["used"]:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                entry["used"] = True
                if time.monotonic() > entry["expires_at"]:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                verifier = str(form.get("code_verifier", ""))
                digest = hashlib.sha256(verifier.encode()).digest()
                expect = base64.urlsafe_b64encode(digest).decode().rstrip("=")
                if not hmac.compare_digest(expect, entry["challenge"]):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                if (
                    form.get("redirect_uri", "") != entry["redirect"]
                    or client_id != entry["client_id"]
                    or form.get("resource", "") != entry["resource"]
                ):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                access, refresh = _mint(entry["client_id"], entry["scope"])
                return JSONResponse(
                    _token_payload(access, refresh, entry["scope"])
                )
            if grant == "refresh_token":
                fixture.counters["refresh"] += 1
                old = str(form.get("refresh_token", ""))
                entry = fixture._refresh.get(old)
                if entry is None:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                # Rotation: the presented refresh token is single-use.
                del fixture._refresh[old]
                if entry["client_id"] != client_id:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                access, refresh = _mint(entry["client_id"], entry["scope"])
                return JSONResponse(
                    _token_payload(access, refresh, entry["scope"])
                )
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

        async def _revoke(request: Request):
            fixture.counters["revoke"] += 1
            form = dict(await request.form())
            client_id, method_or_error = _client_auth(request, form)
            if not client_id:
                return JSONResponse({"error": method_or_error}, status_code=401)
            fixture.last_revoke_auth = method_or_error
            token = str(form.get("token", ""))
            fixture._access.pop(token, None)
            fixture._refresh.pop(token, None)
            return Response(status_code=200)

        async def guard(scope, receive, send, app):
            from starlette.requests import Request as _Req

            if scope.get("path", "").startswith("/mcp"):
                request = _Req(scope, receive)
                authorization = request.headers.get("authorization", "")
                token = (
                    authorization[7:] if authorization.startswith("Bearer ") else ""
                )
                if token not in fixture._access:
                    fixture.counters["unauthorized_hits"] += 1
                    response = PlainTextResponse("unauthorized", status_code=401)
                    metadata_url = (
                        f"{fixture.base}/.well-known/oauth-protected-resource/mcp"
                    )
                    response.headers["WWW-Authenticate"] = (
                        f'Bearer resource_metadata="{metadata_url}", '
                        'scope="read write"'
                    )
                    await response(scope, receive, send)
                    return
            await app(scope, receive, send)

        routes = [
            Route("/.well-known/oauth-protected-resource/mcp", _prm),
            Route("/.well-known/oauth-protected-resource", _prm),
            Route("/.well-known/oauth-authorization-server/auth", _well_known),
            Route("/.well-known/openid-configuration/auth", _well_known),
            Route("/auth/.well-known/openid-configuration", _well_known),
            Route("/auth/register", _register, methods=["POST"]),
            Route("/auth/authorize", _authorize, methods=["GET"]),
            Route("/auth/authorize/consent", _consent, methods=["POST"]),
            Route("/auth/token", _token, methods=["POST"]),
            Route("/auth/revoke", _revoke, methods=["POST"]),
        ]
        app = _wrap(_splice(server.streamable_http_app(), routes), guard)
        return app
