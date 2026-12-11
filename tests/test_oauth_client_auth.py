"""Client authentication modes for pre-registered OAuth servers.

Google Workspace and other confidential clients expect
``client_secret_post``. The token and refresh requests must carry the secret in
the form body, never in logs or browser metadata.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from machina.connectors.oauth_models import OAuthConfigError, OAuthSettings
from machina.connectors.oauth_network import OAuthNetworkClient


def test_oauth_settings_accept_client_secret_post_only_with_a_secret_ref() -> None:
    settings = OAuthSettings.from_dict(
        {
            "client_mode": "preregistered",
            "client_id": "client-id",
            "client_secret_ref": "MCP_OAUTH_CLIENT_SECRET",
            "token_endpoint_auth_method": "client_secret_post",
        }
    )
    assert settings is not None
    assert settings.token_endpoint_auth_method == "client_secret_post"

    with pytest.raises(OAuthConfigError, match="client_secret_post requires preregistered"):
        OAuthSettings.from_dict(
            {
                "client_mode": "preregistered",
                "client_id": "client-id",
                "token_endpoint_auth_method": "client_secret_post",
            }
        )


class _Transport:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.auth: tuple[str, str] | None = None
        self.headers: dict[str, str] = {}

    async def post(self, _url, *, data, headers, auth, timeout, max_bytes):
        self.data = dict(data)
        self.auth = auth
        self.headers = dict(headers)
        body = json.dumps(
            {
                "access_token": "access-token",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read",
                "refresh_token": "refresh-token",
            }
        ).encode()
        return 200, {}, body


def _client(method: str):
    network = OAuthNetworkClient(transport=_Transport(), local_access=True)

    async def validate(*_args, **_kwargs):
        return None

    network._validate_url = validate  # type: ignore[method-assign]
    return network, network._transport


def test_exchange_code_posts_the_secret_for_client_secret_post(monkeypatch) -> None:
    network, transport = _client("client_secret_post")
    monkeypatch.setattr(
        "machina.security.secrets.get_secret",
        lambda name: "client-secret" if name == "MCP_OAUTH_CLIENT_SECRET" else "",
    )
    snapshot = SimpleNamespace(
        token_endpoint="https://issuer.example/token",
        redirect_uri="http://127.0.0.1:53682/oauth/callback",
        resource="https://mcp.example.com/mcp",
        requested_scopes=("read",),
    )
    client = SimpleNamespace(
        client_id="client-id",
        token_endpoint_auth_method="client_secret_post",
        client_secret_ref="MCP_OAUTH_CLIENT_SECRET",
    )

    async def run():
        return await network.exchange_code(
            snapshot,
            client,
            "auth-code",
            "verifier",
            deadline=asyncio.get_running_loop().time() + 5,
        )

    token = asyncio.run(run())

    assert token.access_token == "access-token"
    assert transport.auth is None
    assert "Authorization" not in transport.headers
    assert transport.data["client_id"] == "client-id"
    assert transport.data["client_secret"] == "client-secret"


def test_exchange_code_uses_basic_auth_without_a_form_secret(monkeypatch) -> None:
    network, transport = _client("client_secret_basic")
    monkeypatch.setattr(
        "machina.security.secrets.get_secret",
        lambda _name: "client-secret",
    )
    snapshot = SimpleNamespace(
        token_endpoint="https://issuer.example/token",
        redirect_uri="http://127.0.0.1:53682/oauth/callback",
        resource="https://mcp.example.com/mcp",
        requested_scopes=("read",),
    )
    client = SimpleNamespace(
        client_id="client-id",
        token_endpoint_auth_method="client_secret_basic",
        client_secret_ref="MCP_OAUTH_CLIENT_SECRET",
    )

    async def run():
        return await network.exchange_code(
            snapshot,
            client,
            "auth-code",
            "verifier",
            deadline=asyncio.get_running_loop().time() + 5,
        )

    asyncio.run(run())

    assert transport.auth is None
    assert transport.headers["Authorization"].startswith("Basic ")
    assert "client_secret" not in transport.data


def test_refresh_uses_client_secret_post(monkeypatch) -> None:
    network, transport = _client("client_secret_post")
    monkeypatch.setattr(
        "machina.security.secrets.get_secret",
        lambda _name: "client-secret",
    )
    record = SimpleNamespace(
        refresh_token="refresh-token",
        client_id="client-id",
        client_secret_ref="MCP_OAUTH_CLIENT_SECRET",
        resource="https://mcp.example.com/mcp",
        token_endpoint="https://issuer.example/token",
        token_endpoint_auth_method="client_secret_post",
        approved_scopes=("read",),
        granted_scopes=("read",),
    )

    async def run():
        return await network.refresh_token(record, deadline=asyncio.get_running_loop().time() + 5)

    token = asyncio.run(run())

    assert token.access_token == "access-token"
    assert transport.auth is None
    assert transport.data["client_secret"] == "client-secret"


def test_revoke_uses_client_id_with_client_secret_post(monkeypatch) -> None:
    """Regression: revocation must carry client_id in the form body.

    RFC 6749 §2.3.1 client_secret_post authenticates with body parameters;
    a revocation carrying only ``client_secret`` (no client_id) cannot be
    attributed to a client and providers reject it (RFC 7009 §2.1).
    """
    network, transport = _client("client_secret_post")
    monkeypatch.setattr(
        "machina.security.secrets.get_secret",
        lambda _name: "client-secret",
    )
    record = SimpleNamespace(
        refresh_token="refresh-token",
        access_token="access-token",
        client_id="client-id",
        client_secret_ref="MCP_OAUTH_CLIENT_SECRET",
        resource="https://mcp.example.com/mcp",
        token_endpoint="https://issuer.example/token",
        revocation_endpoint="https://issuer.example/revoke",
        token_endpoint_auth_method="client_secret_post",
        approved_scopes=("read",),
        granted_scopes=("read",),
    )

    # The fake transport answers JSON; revocation posts expect no JSON body,
    # so answer with the transport's shape and assert on the request data.
    async def run():
        return await network.revoke_token(record, deadline=asyncio.get_running_loop().time() + 5)

    result = asyncio.run(run())

    assert result == "succeeded"
    assert transport.data["client_id"] == "client-id"
    assert transport.data["client_secret"] == "client-secret"
    assert transport.data["token"] == "refresh-token"
    assert "Authorization" not in transport.headers


def test_revoke_basic_omits_body_client_id(monkeypatch) -> None:
    """Basic revocation identifies the client in the Authorization header
    only; the form body carries just the token (RFC 6749 §2.3.1: one
    authentication method per request)."""
    network, transport = _client("client_secret_basic")
    monkeypatch.setattr(
        "machina.security.secrets.get_secret",
        lambda _name: "client-secret",
    )
    record = SimpleNamespace(
        refresh_token="refresh-token",
        access_token="access-token",
        client_id="client-id",
        client_secret_ref="MCP_OAUTH_CLIENT_SECRET",
        resource="https://mcp.example.com/mcp",
        token_endpoint="https://issuer.example/token",
        revocation_endpoint="https://issuer.example/revoke",
        token_endpoint_auth_method="client_secret_basic",
        approved_scopes=("read",),
        granted_scopes=("read",),
    )

    async def run():
        return await network.revoke_token(record, deadline=asyncio.get_running_loop().time() + 5)

    result = asyncio.run(run())

    assert result == "succeeded"
    assert "client_id" not in transport.data
    assert "client_secret" not in transport.data
    assert transport.data["token"] == "refresh-token"
    assert transport.headers["Authorization"].startswith("Basic ")
