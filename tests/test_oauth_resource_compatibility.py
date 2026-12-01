"""Compatibility checks for protected-resource metadata on real MCP servers.

RFC 9728 asks the advertised resource to equal the URL the client uses.
Airtable, Notion, Linear and Neon advertise the origin for a path endpoint.
The discovery layer accepts that exact-origin form, but nothing broader.
"""

from __future__ import annotations

import pytest

from machina.api.routes.shared import _rpc_http_status
from machina.connectors.models import ConnectionFailed
from machina.connectors.oauth_network import resource_origin_compatible
from machina.gateway.errors import OPERATION_FAILED, RpcError


def test_origin_only_resource_matches_endpoint_under_it() -> None:
    assert resource_origin_compatible("https://mcp.airtable.com/mcp", "https://mcp.airtable.com")
    assert resource_origin_compatible("https://mcp.notion.com/mcp", "https://mcp.notion.com")
    assert resource_origin_compatible("https://mcp.linear.app/mcp", "https://mcp.linear.app/")


def test_resource_must_match_scheme_host_and_port() -> None:
    assert not resource_origin_compatible("https://mcp.airtable.com/mcp", "http://mcp.airtable.com")
    assert not resource_origin_compatible(
        "https://mcp.airtable.com/mcp", "https://mcp.airtable.com:8443"
    )
    assert not resource_origin_compatible(
        "https://mcp.airtable.com/mcp", "https://evil.example.com"
    )


def test_resource_must_not_add_a_path_or_query() -> None:
    assert not resource_origin_compatible(
        "https://mcp.airtable.com/mcp", "https://mcp.airtable.com/mcp/v1"
    )
    assert not resource_origin_compatible(
        "https://mcp.airtable.com/mcp", "https://mcp.airtable.com?scope=all"
    )


def test_operation_failed_reaches_http_callers_with_its_message() -> None:
    assert _rpc_http_status(OPERATION_FAILED) == 422


@pytest.mark.asyncio
async def test_mcp_connect_surfaces_the_oauth_next_step(monkeypatch) -> None:
    from machina.gateway.features import connectors

    async def fail(*_args, **_kwargs):
        raise ConnectionFailed("oauth authorization is required; authorize via /mcp")

    class Session:
        id = "session-1"
        agent_id = "harness"

    class Runtime:
        def get_connector_service(self):
            return object()

    class Gateway:
        runtime = Runtime()

        async def get_session(self, _params):
            return Session()

    monkeypatch.setattr("machina.connectors.execution.connect_authorized", fail)

    with pytest.raises(RpcError) as caught:
        await connectors.mcp_connect(
            Gateway(),
            {"id": "airtable", "sessionId": "session-1", "digest": "digest"},
        )

    assert caught.value.code == OPERATION_FAILED
    assert caught.value.message == "oauth authorization is required; authorize via /mcp"
