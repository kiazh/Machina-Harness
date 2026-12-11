"""OAuth browser certification against a loopback fake issuer.

Real Chromium (Playwright) clicks the fixture consent page; Machina's
OAuthCoordinator performs discovery, PKCE, exchange, encrypted persistence,
refresh, revocation, and 401 reauthorization through its real code paths.
Browser tests skip cleanly when Playwright/Chromium is unavailable.
Fixture-level protocol tests (metadata, PKCE/state/redirect errors) need
no browser. Loopback and throwaway fixture credentials only.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import urllib.parse
import uuid
from pathlib import Path

import httpx
import pytest
from mcp_browser_fixtures import OAuthBrowserFixture, consent_params_from_page

_SECRET_ENV = "OAUTH_BROWSER_FIXTURE_SECRET"
_CLIENT_ID = "browser-conf-client"
_CALLBACK_PATH = "/oauth/callback"


def _free_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return candidate.getsockname()[1]


def _pkce() -> tuple[str, str]:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    return verifier, challenge


def _screenshot_dir(tmp_path: Path) -> Path:
    override = os.environ.get("MACHINA_OAUTH_SCREENSHOT_DIR", "")
    target = Path(override) if override else tmp_path / "screenshots"
    target.mkdir(parents=True, exist_ok=True)
    return target


async def _authorize_params(fixture: OAuthBrowserFixture, client_id: str) -> dict[str, str]:
    verifier, challenge = _pkce()
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": fixture._preregistered_redirects[client_id][0],
        "resource": fixture.endpoint,
        "scope": "read write",
        "state": "state-browser-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }


async def _issue_code(client: httpx.AsyncClient, fixture, params) -> str:
    response = await client.post(
        f"{fixture.issuer}/authorize/consent",
        data={**params, "decision": "approve"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(response.headers["location"]).query))
    return query["code"]


# ── fixture protocol (no browser) ───────────────────────────────────────


def test_fixture_metadata_and_consent_validation() -> None:
    async def _run() -> None:
        fixture = OAuthBrowserFixture()
        redirect = "http://127.0.0.1:54321/oauth/callback"
        fixture.preregister(_CLIENT_ID, redirect_uri=redirect, secret="fixture-secret")
        await fixture.start()
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                prm = await client.get(f"{fixture.base}/.well-known/oauth-protected-resource/mcp")
                assert prm.status_code == 200
                body = prm.json()
                assert body["resource"] == fixture.endpoint
                assert body["authorization_servers"] == [fixture.issuer]

                meta = await client.get(f"{fixture.base}/auth/.well-known/openid-configuration")
                assert meta.status_code == 200
                meta_body = meta.json()
                assert meta_body["issuer"] == fixture.issuer
                assert meta_body["code_challenge_methods_supported"] == ["S256"]
                assert "client_secret_post" in meta_body["token_endpoint_auth_methods_supported"]
                assert "client_secret_basic" in meta_body["token_endpoint_auth_methods_supported"]
                assert meta_body["revocation_endpoint"].endswith("/revoke")

                params = await _authorize_params(fixture, _CLIENT_ID)
                page = await client.get(f"{fixture.issuer}/authorize", params=params)
                assert page.status_code == 200
                assert "Authorize fixture access" in page.text
                assert consent_params_from_page(page.text)["state"] == "state-browser-1"

                # Wrong redirect_uri: refused outright, never redirected to.
                bad = dict(params, redirect_uri="http://127.0.0.1:9/evil")
                refused = await client.get(
                    f"{fixture.issuer}/authorize", params=bad, follow_redirects=False
                )
                assert refused.status_code == 400
                assert refused.json()["error"] == "invalid_redirect_uri"

                # plain PKCE is rejected (S256 only).
                plain = dict(params, code_challenge_method="plain")
                refused = await client.get(
                    f"{fixture.issuer}/authorize", params=plain, follow_redirects=False
                )
                assert refused.status_code == 400
                assert refused.json()["error"] == "invalid_request"
        finally:
            await fixture.stop()

    asyncio.run(_run())


def test_fixture_token_errors_and_both_client_auth_methods() -> None:
    async def _run() -> None:
        fixture = OAuthBrowserFixture()
        redirect = "http://127.0.0.1:54322/oauth/callback"
        fixture.preregister(_CLIENT_ID, redirect_uri=redirect, secret="fixture-secret")
        await fixture.start()
        try:
            verifier, _ = _pkce()
            params = await _authorize_params(fixture, _CLIENT_ID)
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                # Wrong verifier (post auth) -> invalid_grant, code consumed.
                code = await _issue_code(client, fixture, params)
                rejected = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect,
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "code_verifier": "wrong-verifier-wrong-verifier-wrong-12",
                        "resource": fixture.endpoint,
                    },
                )
                assert rejected.status_code == 400
                assert rejected.json()["error"] == "invalid_grant"
                assert fixture.last_token_auth["authorization_code"] == "client_secret_post"

                # Reuse of the consumed code -> invalid_grant (single-use).
                reused = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect,
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "code_verifier": verifier,
                        "resource": fixture.endpoint,
                    },
                )
                assert reused.json()["error"] == "invalid_grant"

                # Wrong redirect at exchange -> invalid_grant.
                code = await _issue_code(client, fixture, params)
                rejected = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": "http://127.0.0.1:1/other",
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "code_verifier": verifier,
                        "resource": fixture.endpoint,
                    },
                )
                assert rejected.json()["error"] == "invalid_grant"

                # Expired code -> invalid_grant.
                code = await _issue_code(client, fixture, params)
                fixture.expire_all_codes()
                rejected = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect,
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "code_verifier": verifier,
                        "resource": fixture.endpoint,
                    },
                )
                assert rejected.json()["error"] == "invalid_grant"

                # Wrong secret (basic) -> invalid_client.
                code = await _issue_code(client, fixture, params)
                rejected = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect,
                        "code_verifier": verifier,
                        "resource": fixture.endpoint,
                    },
                    auth=(_CLIENT_ID, "not-the-secret"),
                )
                assert rejected.status_code == 401
                assert rejected.json()["error"] == "invalid_client"

                # Correct basic exchange, then post refresh with rotation.
                code = await _issue_code(client, fixture, params)
                exchanged = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect,
                        "code_verifier": verifier,
                        "resource": fixture.endpoint,
                    },
                    auth=(_CLIENT_ID, "fixture-secret"),
                )
                assert exchanged.status_code == 200
                assert fixture.last_token_auth["authorization_code"] == "client_secret_basic"
                tokens = exchanged.json()

                refreshed = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": tokens["refresh_token"],
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "resource": fixture.endpoint,
                    },
                )
                assert refreshed.status_code == 200
                assert fixture.last_token_auth["refresh_token"] == "client_secret_post"

                # Rotated-out refresh token reuse -> invalid_grant.
                reused_refresh = await client.post(
                    f"{fixture.issuer}/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": tokens["refresh_token"],
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                        "resource": fixture.endpoint,
                    },
                )
                assert reused_refresh.json()["error"] == "invalid_grant"

                # Revocation without client auth -> invalid_client; with
                # client_secret_post -> succeeds and kills the access token.
                new_tokens = refreshed.json()
                unauthenticated = await client.post(
                    f"{fixture.issuer}/revoke",
                    data={"token": new_tokens["access_token"]},
                )
                assert unauthenticated.status_code == 401
                revoked = await client.post(
                    f"{fixture.issuer}/revoke",
                    data={
                        "token": new_tokens["access_token"],
                        "client_id": _CLIENT_ID,
                        "client_secret": "fixture-secret",
                    },
                )
                assert revoked.status_code == 200
                assert fixture.last_revoke_auth == "client_secret_post"
        finally:
            await fixture.stop()

    asyncio.run(_run())


# ── Machina coordinator + real browser ──────────────────────────────────


def _browser_executable() -> str | None:
    configured = os.environ.get("MACHINA_TEST_BROWSER_EXECUTABLE", "")
    if configured:
        return configured
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return chrome if Path(chrome).exists() else None


async def _launch_browser():
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        pytest.skip("playwright is not installed; browser certification unavailable")
    manager = async_playwright()
    driver = await manager.start()
    executable = _browser_executable()
    try:
        browser = await driver.chromium.launch(executable_path=executable, headless=True)
    except Exception:
        await driver.stop()
        pytest.skip("Chromium/Chrome is unavailable for browser certification")
    return driver, browser


def _make_stack(tmp_path: Path, fixture: OAuthBrowserFixture, *, method: str, callback_port: int):
    from machina.connectors.oauth import OAuthCoordinator
    from machina.connectors.oauth_store import OAuthCredentialStore
    from machina.connectors.service import ConnectorService
    from machina.connectors.store import ConnectorStore

    store = ConnectorStore(tmp_path / "mcp.json")
    creds = OAuthCredentialStore(tmp_path / "oauth", key_provider=lambda: b"k" * 32)
    coordinator = OAuthCoordinator(credential_store=creds)
    service = ConnectorService(store=store, oauth_coordinator=coordinator)
    return service, coordinator


async def _configure(service, fixture, *, method: str, callback_port: int):
    await service.configure(
        {
            "id": "remote",
            "transport": "streamable_http",
            "endpoint": fixture.endpoint,
            "local_access": True,
            "oauth": {
                "client_mode": "preregistered",
                "client_id": _CLIENT_ID,
                "client_secret_ref": _SECRET_ENV,
                "token_endpoint_auth_method": method,
                "callback_port": callback_port,
                "callback_path": _CALLBACK_PATH,
            },
        }
    )


async def _wait_operation(coordinator, owner, operation_id: str, want: str, timeout: float = 30.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        status = await coordinator.status("remote", owner, operation_id=operation_id)
        state = status["operation"]["state"]
        if state == want or state in ("failed", "cancelled", "expired"):
            return status
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError(f"operation stuck at {state}, wanted {want}")
        await asyncio.sleep(0.1)


async def _browser_login(coordinator, owner, *, approve: bool, shots: Path, tag: str) -> dict:
    """Drive one preview/start/browser-consent cycle; return final status."""
    from machina.connectors.oauth import OAuthOwner  # noqa: F401  (typing aid)

    preview = await coordinator.preview("remote", owner)
    started = await coordinator.start(
        "remote", owner, preview_id=preview["previewId"], digest=preview["digest"]
    )
    operation_id = started["operation"]["operationId"]
    await _wait_operation(coordinator, owner, operation_id, "awaiting_browser")
    auth_url = await coordinator.authorization_url(operation_id, owner)

    playwright, browser = await _launch_browser()
    console_events: list[str] = []
    try:
        page = await browser.new_page()
        page.on("console", lambda msg: console_events.append(msg.type))
        await page.goto(auth_url)
        assert await page.is_visible("#approve")
        await page.screenshot(path=str(shots / f"{tag}-consent.png"))
        await page.click("#approve" if approve else "#deny")
        if approve:
            await page.wait_for_selector("text=Authorization received", timeout=15000)
            assert page.url.startswith("http://127.0.0.1:")
            await page.screenshot(path=str(shots / f"{tag}-callback.png"))
        else:
            await page.wait_for_selector("text=Authorization request invalid", timeout=15000)
            await page.screenshot(path=str(shots / f"{tag}-denied.png"))
    finally:
        await browser.close()
        await playwright.stop()
    assert (shots / f"{tag}-consent.png").exists()
    final = await _wait_operation(coordinator, owner, operation_id, "complete")
    final["_console_events"] = console_events
    final["_operation_id"] = operation_id
    return final


def _run_browser_scenario(tmp_path, monkeypatch, *, method: str, cycles: int = 1):
    async def _run() -> dict:
        from machina.connectors.oauth import OAuthOwner

        fixture = OAuthBrowserFixture()
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}{_CALLBACK_PATH}"
        secret = "browser-fixture-secret"
        monkeypatch.setenv(_SECRET_ENV, secret)
        fixture.preregister(_CLIENT_ID, redirect_uri=callback_uri, secret=secret)
        await fixture.start()
        service, coordinator = _make_stack(
            tmp_path, fixture, method=method, callback_port=callback_port
        )
        shots = _screenshot_dir(tmp_path)
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )
        try:
            await _configure(service, fixture, method=method, callback_port=callback_port)
            final = {}
            for cycle in range(cycles):
                final = await _browser_login(
                    coordinator, owner, approve=True, shots=shots, tag=f"{method}-cycle{cycle}"
                )
                assert final["operation"]["state"] == "complete", final
                status = await coordinator.status("remote", owner)
                assert status["auth"]["state"] == "authorized"
                assert status["auth"]["grantedScopes"] == ["read", "write"]
                blob = json.dumps(status)
                assert "access-" not in blob and "refresh-" not in blob
                assert secret not in blob
                # Encrypted at rest: no fixture token bytes on disk.
                for path in (tmp_path / "oauth").rglob("*"):
                    if path.is_file():
                        raw = path.read_bytes()
                        assert b"access-" not in raw and b"refresh-" not in raw
                assert secret.encode() not in (tmp_path / "mcp.json").read_bytes()
                # Reconnect through the real service and call a tool.
                tools = await service.connect_and_discover("remote")
                assert {t.remote_name for t in tools} == {"echo", "mutate", "whoami"}
                connection = service.manager.connection("remote")
                outcome = await connection.call_tool("echo", {"text": "hello-browser"})
                assert outcome.ok and outcome.text == "hello-browser"
                await service.disconnect("remote")
            return {
                "auth_method": fixture.last_token_auth.get("authorization_code"),
                "exchange": fixture.counters["exchange"],
                "tool_calls": fixture.counters["tool_calls"],
            }
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    return asyncio.run(_run())


def test_browser_login_client_secret_post_repeated(tmp_path, monkeypatch) -> None:
    result = _run_browser_scenario(tmp_path, monkeypatch, method="client_secret_post", cycles=3)
    assert result["auth_method"] == "client_secret_post"
    assert result["exchange"] == 3
    assert result["tool_calls"] == 3


def test_browser_login_client_secret_basic(tmp_path, monkeypatch) -> None:
    result = _run_browser_scenario(tmp_path, monkeypatch, method="client_secret_basic", cycles=1)
    assert result["auth_method"] == "client_secret_basic"
    assert result["exchange"] == 1


def test_browser_denial_cancels_without_persisting(tmp_path, monkeypatch) -> None:
    async def _run() -> None:
        from machina.connectors.oauth import OAuthOwner

        fixture = OAuthBrowserFixture()
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}{_CALLBACK_PATH}"
        monkeypatch.setenv(_SECRET_ENV, "browser-fixture-secret")
        fixture.preregister(_CLIENT_ID, redirect_uri=callback_uri, secret="browser-fixture-secret")
        await fixture.start()
        service, coordinator = _make_stack(
            tmp_path, fixture, method="client_secret_post", callback_port=callback_port
        )
        shots = _screenshot_dir(tmp_path)
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )
        try:
            await _configure(
                service, fixture, method="client_secret_post", callback_port=callback_port
            )
            final = await _browser_login(coordinator, owner, approve=False, shots=shots, tag="deny")
            assert final["operation"]["state"] in ("cancelled", "failed")
            assert fixture.counters["consent_deny"] == 1
            assert fixture.counters["exchange"] == 0
            status = await coordinator.status("remote", owner)
            assert status["auth"]["state"] == "signed_out"
            assert (shots / "deny-denied.png").exists()
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    asyncio.run(_run())


def test_browser_invalid_state_does_not_consume_operation(tmp_path, monkeypatch) -> None:
    async def _run() -> None:
        from machina.connectors.oauth import OAuthOwner

        fixture = OAuthBrowserFixture()
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}{_CALLBACK_PATH}"
        monkeypatch.setenv(_SECRET_ENV, "browser-fixture-secret")
        fixture.preregister(_CLIENT_ID, redirect_uri=callback_uri, secret="browser-fixture-secret")
        await fixture.start()
        service, coordinator = _make_stack(
            tmp_path, fixture, method="client_secret_post", callback_port=callback_port
        )
        shots = _screenshot_dir(tmp_path)
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )
        try:
            await _configure(
                service, fixture, method="client_secret_post", callback_port=callback_port
            )
            preview = await coordinator.preview("remote", owner)
            started = await coordinator.start(
                "remote", owner, preview_id=preview["previewId"], digest=preview["digest"]
            )
            operation_id = started["operation"]["operationId"]
            await _wait_operation(coordinator, owner, operation_id, "awaiting_browser")
            auth_url = await coordinator.authorization_url(operation_id, owner)

            playwright, browser = await _launch_browser()
            try:
                page = await browser.new_page()
                await page.goto(auth_url)
                assert await page.is_visible("#approve")
                # Tamper with the callback state like an intercepted redirect:
                # Machina must refuse it without consuming the real attempt.
                tampered = urllib.parse.urlparse(page.url)
                query = dict(urllib.parse.parse_qsl(tampered.query))
                state = query.get("state", "")
                assert state
                bad_url = (
                    f"{callback_uri}?code=code-forged"
                    f"&state=forged-{state}"
                    f"&iss={urllib.parse.quote(fixture.issuer)}"
                )
                await page.goto(bad_url)
                await page.wait_for_selector("text=Authorization request invalid", timeout=15000)
                await page.screenshot(path=str(shots / "invalid-state.png"))
            finally:
                await browser.close()
                await playwright.stop()

            await asyncio.sleep(0.2)
            assert fixture.counters["exchange"] == 0
            status = await coordinator.status("remote", owner, operation_id=operation_id)
            assert status["operation"]["state"] == "awaiting_browser"
            await coordinator.cancel(owner, operation_id=operation_id)
            assert (shots / "invalid-state.png").exists()
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    asyncio.run(_run())


def test_browser_refresh_and_revoke_and_401_reauthorization(tmp_path, monkeypatch) -> None:
    async def _run() -> None:
        from machina.connectors.oauth import OAuthOwner

        fixture = OAuthBrowserFixture()
        fixture.token_expires_in = 2  # force the refresh path on reconnect
        callback_port = _free_port()
        callback_uri = f"http://127.0.0.1:{callback_port}{_CALLBACK_PATH}"
        monkeypatch.setenv(_SECRET_ENV, "browser-fixture-secret")
        fixture.preregister(_CLIENT_ID, redirect_uri=callback_uri, secret="browser-fixture-secret")
        await fixture.start()
        service, coordinator = _make_stack(
            tmp_path, fixture, method="client_secret_post", callback_port=callback_port
        )
        shots = _screenshot_dir(tmp_path)
        owner = OAuthOwner(
            session_id=f"sess-{uuid.uuid4().hex[:8]}",
            agent_id=f"agent-{uuid.uuid4().hex[:8]}",
        )
        try:
            await _configure(
                service, fixture, method="client_secret_post", callback_port=callback_port
            )
            final = await _browser_login(
                coordinator, owner, approve=True, shots=shots, tag="refresh"
            )
            assert final["operation"]["state"] == "complete"
            assert fixture.last_token_auth["authorization_code"] == "client_secret_post"

            # Let the short-lived access token expire, then reconnect: the
            # coordinator must refresh (client_secret_post) before dispatch.
            await asyncio.sleep(2.5)
            await service.connect_and_discover("remote")
            connection = service.manager.connection("remote")
            outcome = await connection.call_tool("echo", {"text": "after-refresh"})
            assert outcome.ok
            assert fixture.counters["refresh"] >= 1
            assert fixture.last_token_auth["refresh_token"] == "client_secret_post"

            # Server-side revocation of every token: the live connection's
            # next call must fail closed (no replay, no silent success).
            fixture.revoke_all_tokens()
            calls_before = fixture.counters["tool_calls"]
            outcome = await connection.call_tool("mutate", {"payload": "must-not-run"})
            assert not outcome.ok
            assert fixture.counters["mutate_effects"] == 0
            assert fixture.counters["tool_calls"] == calls_before

            # Reauthorization through the browser restores service; the old
            # refresh token is dead, so Machina demands a fresh login.
            await service.disconnect("remote")
            final = await _browser_login(
                coordinator, owner, approve=True, shots=shots, tag="reauth"
            )
            assert final["operation"]["state"] == "complete"
            await service.connect_and_discover("remote")
            connection = service.manager.connection("remote")
            outcome = await connection.call_tool("echo", {"text": "after-reauth"})
            assert outcome.ok and outcome.text == "after-reauth"

            # Forget with remote revocation over client_secret_post.
            identity = coordinator.auth_identity("remote")
            assert identity is not None
            result = await coordinator.forget(
                "remote", owner, expected_generation=identity["generation"], revoke=True
            )
            assert result["remoteRevocation"] == "succeeded", result
            assert not result["partial"]
            assert fixture.last_revoke_auth == "client_secret_post"
            assert fixture.counters["revoke"] >= 1
            status = await coordinator.status("remote", owner)
            assert status["auth"]["state"] == "signed_out"
        finally:
            await coordinator.shutdown()
            await fixture.stop()

    asyncio.run(_run())
