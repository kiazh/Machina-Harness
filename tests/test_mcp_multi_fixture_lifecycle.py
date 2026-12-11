"""Durable multi-server MCP lifecycle certification (loopback only).

Exercises Machina's real ConnectorService configure -> connect -> list ->
describe -> call -> disconnect/remove paths across five local fixtures:
GitHub-shaped (header-ref PAT), OAuth (fake issuer, httpx-driven consent;
the browser-clicked variant lives in test_oauth_browser_certification.py),
API-key header, public no-auth, stdio, plus a broken server that must fail
closed. The GitHub fixture is simulated locally — no live GitHub API or
real PAT is involved.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from mcp_browser_fixtures import (
    GitHubShapedFixture,
    HttpMCPFixture,
    OAuthBrowserFixture,
    consent_params_from_page,
)

TESTS_DIR = Path(__file__).parent
STDIO_SERVER = TESTS_DIR / "mcp_stdio_fixture_server.py"
SESSION_ID = "session-milestone3"


def _owner():
    from machina.connectors.oauth import OAuthOwner

    return OAuthOwner(
        session_id=f"sess-{uuid.uuid4().hex[:8]}",
        agent_id=f"agent-{uuid.uuid4().hex[:8]}",
    )


def _service(tmp_path: Path, coordinator=None):
    from machina.connectors.service import ConnectorService
    from machina.connectors.store import ConnectorStore

    return ConnectorService(
        store=ConnectorStore(tmp_path / "mcp.json"), oauth_coordinator=coordinator
    )


def _free_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return candidate.getsockname()[1]


async def _agent_mcp_call(mcp_tools, service, name: str, arguments: dict) -> str:
    """Call tools.mcp.mcp_call with the reviewed execution snapshot set."""
    from machina.connectors.execution import call_spec
    from machina.permissions.broker import _execution_context
    from machina.permissions.policy import build_request

    request = build_request(
        **call_spec(service, {"name": name, "arguments": arguments}, agent_id="harness"),
        tool="mcp_call",
        mode="ask",
        session_id=SESSION_ID,
        agent_id="harness",
    )
    token = _execution_context.set(
        {
            "session_id": SESSION_ID,
            "mode": "ask",
            "backend": "host",
            "digest": request.digest,
        }
    )
    try:
        return await mcp_tools.mcp_call(name=name, arguments=arguments)
    finally:
        _execution_context.reset(token)


async def _execute(service, name: str, arguments: dict):
    """Dispatch through execution.execute_call with a reviewed snapshot."""
    from machina.connectors.execution import call_spec, execute_call
    from machina.permissions.broker import _execution_context
    from machina.permissions.policy import build_request

    request = build_request(
        **call_spec(service, {"name": name, "arguments": arguments}, agent_id="harness"),
        tool="mcp_call",
        mode="ask",
        session_id=SESSION_ID,
        agent_id="harness",
    )
    token = _execution_context.set(
        {
            "session_id": SESSION_ID,
            "mode": "ask",
            "backend": "host",
            "digest": request.digest,
        }
    )
    try:
        return await execute_call(
            service, name, arguments, session_id=SESSION_ID, agent_id="harness"
        )
    finally:
        _execution_context.reset(token)


def _github_fields(endpoint: str) -> dict:
    return {
        "id": "github",
        "display_name": "GitHub",
        "transport": "streamable_http",
        "endpoint": endpoint,
        "local_access": True,
        "header_refs": {"Authorization": "GITHUB_MCP_PAT"},
        "trust": "trusted_read",
        "tool_allowlist": ["search_repositories", "list_issues", "get_file_contents", "ping"],
        "result_limit": 2048,
    }


def test_github_lifecycle_three_cycles(monkeypatch, tmp_path, caplog) -> None:
    pat = "fake-pat-milestone3"
    monkeypatch.setenv("GITHUB_MCP_PAT", pat)

    async def _run() -> None:
        from machina.connectors.models import ConnectorToolError
        from machina.tools import mcp as mcp_tools

        fixture = GitHubShapedFixture(pat=pat)
        await fixture.start()
        service = _service(tmp_path)
        holder: dict = {}

        async def _scope():
            return "harness", SESSION_ID

        monkeypatch.setattr(mcp_tools, "_service", lambda: holder["service"])
        monkeypatch.setattr(mcp_tools, "active_agent_scope", _scope)
        holder["service"] = service

        try:
            await service.configure(_github_fields(fixture.endpoint))
            mcp_json_path = tmp_path / "mcp.json"
            raw_config = mcp_json_path.read_text()
            assert pat not in raw_config
            assert "GITHUB_MCP_PAT" in raw_config  # named reference only

            for cycle in range(3):
                tools = await service.connect_and_discover("github")
                assert len(tools) == 26, [t.remote_name for t in tools]
                listing = await service.tools_list("github")
                assert len(listing["tools"]) == 26
                assert listing["truncated"] is False
                described = await service.tools_describe("github__search_repositories")
                assert described["verdict"] == "trusted_read"
                assert set(described["schema"]["properties"]) >= {"query", "page", "per_page"}

                # Agent-facing catalog paging: 26 tools, page size 20.
                servers_page = json.loads(await mcp_tools.mcp_list())
                github_entry = [s for s in servers_page["servers"] if s["id"] == "github"]
                assert github_entry and github_entry[0]["tool_count"] == 26
                tools_page2 = json.loads(await mcp_tools.mcp_list(connector="github", offset=20))
                assert len(tools_page2["tools"]) == 6
                assert tools_page2["next_offset"] is None
                described2 = json.loads(await mcp_tools.mcp_describe("github__list_issues"))
                assert described2["name"] == "github__list_issues"

                connection = service.manager.connection("github")
                # Pagination over the (simulated) repository index via the
                # agent mcp_call path (trusted_read dispatch).
                seen: list[str] = []
                for page in (1, 2, 3):
                    result = json.loads(
                        await _agent_mcp_call(
                            mcp_tools,
                            service,
                            "github__search_repositories",
                            {"query": "repo-", "page": page, "per_page": 3},
                        )
                    )
                    assert result["ok"], result
                    payload = json.loads(result["text"])
                    assert payload["total_count"] == 7
                    seen.extend(item["full_name"] for item in payload["items"])
                assert len(seen) == 7 and len(set(seen)) == 7

                # Truncation: the 30k payload is bounded by result_limit.
                big = await connection.call_tool("big_text", {"chars": 30000})
                assert big.ok and big.truncated
                assert len(big.text) < 4096

                # Direct (human-path) side effect succeeds exactly once.
                created = await connection.call_tool(
                    "create_issue",
                    {"owner": "octo-org", "repo": "repo-1", "title": f"cycle-{cycle}"},
                )
                assert created.ok
                assert len(fixture.issues) == cycle + 1
                assert pat not in created.text

                if cycle == 0:
                    # The same side effect through the agent path is stopped
                    # by the approval gate before dispatch.
                    with pytest.raises(ConnectorToolError):
                        await _execute(
                            service,
                            "github__create_issue",
                            {"owner": "octo-org", "repo": "repo-1", "title": "blocked"},
                        )
                    assert len(fixture.issues) == 1
                    # PAT redaction across every public surface.
                    public = json.dumps(await service.list())
                    assert pat not in public
                    assert pat not in json.dumps(service.manager.status("github"))
                    assert pat not in caplog.text
                    assert pat not in mcp_json_path.read_text()

                disconnected = await service.disconnect("github")
                assert disconnected["disconnected"] is True

            assert await service.remove("github") is True
            assert service.registry.get("github") is None
            assert service.registry.lookup("github__ping") is None
        finally:
            await fixture.stop()

    asyncio.run(_run())


def test_multi_server_inventory_isolation_and_failures(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("GITHUB_MCP_PAT", "fake-pat-milestone3")
    monkeypatch.setenv("FIXTURE_API_KEY", "fake-api-key-milestone3")

    async def _run() -> None:
        from machina.connectors.models import ConnectionFailed
        from machina.connectors.store import ConnectorRevisionChanged

        github = GitHubShapedFixture(pat="fake-pat-milestone3")
        apikey = HttpMCPFixture(header_name="X-Api-Key", header_value="fake-api-key-milestone3")
        public = HttpMCPFixture()
        broken = HttpMCPFixture(always_reject=True)
        for fixture in (github, apikey, public, broken):
            await fixture.start()
        service = _service(tmp_path)
        try:
            await service.configure(_github_fields(github.endpoint))
            await service.configure(
                {
                    "id": "apikey",
                    "transport": "streamable_http",
                    "endpoint": apikey.endpoint,
                    "local_access": True,
                    "header_refs": {"X-Api-Key": "FIXTURE_API_KEY"},
                }
            )
            await service.configure(
                {
                    "id": "public",
                    "transport": "streamable_http",
                    "endpoint": public.endpoint,
                    "local_access": True,
                }
            )
            await service.configure(
                {
                    "id": "stdiofix",
                    "transport": "stdio",
                    "command": sys.executable,
                    "argv": [str(STDIO_SERVER)],
                    "trust": "trusted_read",
                    "tool_allowlist": ["upper", "add"],
                }
            )
            await service.configure(
                {
                    "id": "broken",
                    "transport": "streamable_http",
                    "endpoint": broken.endpoint,
                    "local_access": True,
                    "max_retries": 0,
                }
            )

            # Duplicate configure bumps the revision; inventory stays single.
            bumped = await service.configure(_github_fields(github.endpoint))
            assert bumped["revision"] >= 2
            ids = [entry["id"] for entry in await service.list()]
            assert sorted(ids) == ["apikey", "broken", "github", "public", "stdiofix"]
            assert ids.count("github") == 1
            with pytest.raises(ConnectorRevisionChanged):
                service.store.configure(_github_fields(github.endpoint), expected_revision=999)

            # Connect the four healthy servers; call each twice.
            for connector_id in ("github", "apikey", "public", "stdiofix"):
                tools = await service.connect_and_discover(connector_id)
                assert tools, connector_id
                connection = service.manager.connection(connector_id)
                if connector_id == "github":
                    first = await connection.call_tool("ping", {})
                    second = await connection.call_tool("ping", {})
                    assert first.ok and second.ok
                elif connector_id == "apikey":
                    first = await connection.call_tool("ping", {})
                    second = await connection.call_tool("echo", {"text": "key-ok"})
                    assert first.ok and second.text == "key-ok"
                elif connector_id == "public":
                    first = await connection.call_tool("ping", {})
                    second = await connection.call_tool("echo", {"text": "public-ok"})
                    assert first.ok and second.text == "public-ok"
                else:
                    first = await connection.call_tool("upper", {"text": "stdio"})
                    second = await connection.call_tool("add", {"a": 2, "b": 3})
                    assert first.text == "STDIO"
                    assert json.loads(second.text) == 5

            # Namespace isolation: same remote tool, different connectors.
            assert service.registry.lookup("github__ping") is not None
            assert service.registry.lookup("public__ping") is not None
            assert (
                service.registry.lookup("github__ping").connector_id
                != service.registry.lookup("public__ping").connector_id
            )

            # Broken server fails closed with failed-connect compensation:
            # no live (CONNECTED) connection and no catalog.
            from machina.connectors.models import ConnectionState

            with pytest.raises(ConnectionFailed):
                await service.connect_and_discover("broken")
            broken_conn = service.manager.connection("broken")
            assert broken_conn is None or broken_conn.state != ConnectionState.CONNECTED
            assert service.registry.tools_for("broken") == []
            assert service.manager.status("broken")["state"] != "connected"

            # Wrong PAT also fails closed, then the right secret recovers.
            monkeypatch.setenv("GITHUB_MCP_PAT", "wrong-pat-value")
            await service.disconnect("github")
            with pytest.raises(ConnectionFailed):
                await service.connect_and_discover("github")
            failed_conn = service.manager.connection("github")
            assert failed_conn is None or failed_conn.state != ConnectionState.CONNECTED
            monkeypatch.setenv("GITHUB_MCP_PAT", "fake-pat-milestone3")
            await service.connect_and_discover("github")
            assert service.manager.connection("github") is not None

            # Removing one server leaves the rest of the inventory intact.
            assert await service.remove("public") is True
            remaining = [entry["id"] for entry in await service.list()]
            assert "public" not in remaining
            assert {"github", "apikey", "stdiofix", "broken"} <= set(remaining)
            assert service.registry.lookup("public__ping") is None
            outcome = await service.manager.connection("github").call_tool("ping", {})
            assert outcome.ok
        finally:
            for fixture in (github, apikey, public, broken):
                await fixture.stop()

    asyncio.run(_run())


def test_oauth_server_lifecycle_through_service(monkeypatch, tmp_path) -> None:
    secret_env = "OAUTH_MILESTONE3_SECRET"

    async def _run() -> None:
        from machina.connectors.oauth import OAuthCoordinator, OAuthOwner
        from machina.connectors.oauth_store import OAuthCredentialStore
        from machina.connectors.service import ConnectorService
        from machina.connectors.store import ConnectorStore

        fixture = OAuthBrowserFixture()
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}/oauth/callback"
        monkeypatch.setenv(secret_env, "milestone3-secret")
        fixture.preregister(
            "milestone3-client", redirect_uri=callback_uri, secret="milestone3-secret"
        )
        await fixture.start()
        coordinator = OAuthCoordinator(
            credential_store=OAuthCredentialStore(
                tmp_path / "oauth", key_provider=lambda: b"k" * 32
            )
        )
        service = ConnectorService(
            store=ConnectorStore(tmp_path / "mcp.json"), oauth_coordinator=coordinator
        )
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )

        async def _wait(op_id: str, want: str) -> dict:
            deadline = asyncio.get_running_loop().time() + 30
            while True:
                status = await coordinator.status("remote-oauth", owner, operation_id=op_id)
                state = status["operation"]["state"]
                if state == want or state in ("failed", "cancelled", "expired"):
                    return status
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError(state)
                await asyncio.sleep(0.1)

        async def _httpx_login() -> dict:
            preview = await coordinator.preview("remote-oauth", owner)
            started = await coordinator.start(
                "remote-oauth",
                owner,
                preview_id=preview["previewId"],
                digest=preview["digest"],
            )
            op_id = started["operation"]["operationId"]
            await _wait(op_id, "awaiting_browser")
            auth_url = await coordinator.authorization_url(op_id, owner)
            parsed = urlsplit(auth_url)
            issuer = f"{parsed.scheme}://{parsed.netloc}{parsed.path.removesuffix('/authorize')}"
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                page = await client.get(auth_url)
                assert page.status_code == 200
                fields = consent_params_from_page(page.text)
                assert fields["client_id"] == "milestone3-client"
                consent = await client.post(
                    f"{issuer}/authorize/consent",
                    data={**fields, "decision": "approve"},
                    follow_redirects=False,
                )
                assert consent.status_code == 302
                delivered = await client.get(consent.headers["location"])
                assert delivered.status_code == 200
            return await _wait(op_id, "complete")

        try:
            await service.configure(
                {
                    "id": "remote-oauth",
                    "transport": "streamable_http",
                    "endpoint": fixture.endpoint,
                    "local_access": True,
                    "oauth": {
                        "client_mode": "preregistered",
                        "client_id": "milestone3-client",
                        "client_secret_ref": secret_env,
                        "token_endpoint_auth_method": "client_secret_post",
                        "callback_port": callback_port,
                        "callback_path": "/oauth/callback",
                    },
                }
            )
            final = await _httpx_login()
            assert final["operation"]["state"] == "complete"
            assert fixture.last_token_auth["authorization_code"] == "client_secret_post"

            tools = await service.connect_and_discover("remote-oauth")
            assert {t.remote_name for t in tools} == {"echo", "mutate", "whoami"}
            connection = service.manager.connection("remote-oauth")
            outcome = await connection.call_tool("echo", {"text": "oauth-lifecycle"})
            assert outcome.ok and outcome.text == "oauth-lifecycle"
            await service.disconnect("remote-oauth")

            # Authorized servers reconnect without a new browser flow.
            results = await service.auto_connect_authorized()
            assert results.get("remote-oauth") == "connected"
            connection = service.manager.connection("remote-oauth")
            outcome = await connection.call_tool("echo", {"text": "reconnected"})
            assert outcome.ok and outcome.text == "reconnected"

            # Forget + remote revocation (post) closes the lifecycle.
            identity = coordinator.auth_identity("remote-oauth")
            assert identity is not None
            result = await coordinator.forget(
                "remote-oauth",
                owner,
                expected_generation=identity["generation"],
                revoke=True,
            )
            assert result["remoteRevocation"] == "succeeded"
            assert fixture.last_revoke_auth == "client_secret_post"
            from machina.connectors.models import AuthRequired, ConnectionFailed

            with pytest.raises((AuthRequired, ConnectionFailed)):
                await service.connect_and_discover("remote-oauth")
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    asyncio.run(_run())


def test_oauth_preview_digest_changes_with_revision(monkeypatch, tmp_path) -> None:
    async def _run() -> None:
        from machina.connectors.oauth import OAuthCoordinator, OAuthOwner
        from machina.connectors.oauth_store import OAuthCredentialStore
        from machina.connectors.service import ConnectorService
        from machina.connectors.store import ConnectorStore

        fixture = OAuthBrowserFixture()
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}/oauth/callback"
        monkeypatch.setenv("OAUTH_MILESTONE3_DIGEST_SECRET", "digest-secret")
        fixture.preregister("digest-client", redirect_uri=callback_uri, secret="digest-secret")
        await fixture.start()
        coordinator = OAuthCoordinator(
            credential_store=OAuthCredentialStore(
                tmp_path / "oauth", key_provider=lambda: b"k" * 32
            )
        )
        service = ConnectorService(
            store=ConnectorStore(tmp_path / "mcp.json"), oauth_coordinator=coordinator
        )
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )
        fields = {
            "id": "remote-oauth",
            "transport": "streamable_http",
            "endpoint": fixture.endpoint,
            "local_access": True,
            "oauth": {
                "client_mode": "preregistered",
                "client_id": "digest-client",
                "client_secret_ref": "OAUTH_MILESTONE3_DIGEST_SECRET",
                "token_endpoint_auth_method": "client_secret_basic",
                "callback_port": callback_port,
                "callback_path": "/oauth/callback",
            },
        }
        try:
            await service.configure(fields)
            first = await coordinator.preview("remote-oauth", owner)
            await service.configure({**fields, "display_name": "Renamed"})
            second = await coordinator.preview("remote-oauth", owner)
            assert second["review"]["revision"] > first["review"]["revision"]
            assert second["digest"] != first["digest"]
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    asyncio.run(_run())
