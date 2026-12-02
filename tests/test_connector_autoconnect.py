"""Enabled MCP servers reconnect on every runtime launch."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from machina.connectors.models import ConnectionFailed, ConnectionState
from machina.connectors.service import ConnectorService


class _Config:
    def __init__(self, connector_id, transport, *, enabled=True, oauth=None):
        self.id = connector_id
        self.transport = transport
        self.enabled = enabled
        self.oauth = oauth


class _Registry:
    def __init__(self, configs):
        self._configs = configs

    def list(self):
        return list(self._configs)


class _Manager:
    def __init__(self, registry):
        self.registry = registry
        self.connected: set[str] = set()

    def connection(self, connector_id):
        if connector_id in self.connected:
            return SimpleNamespace(state=ConnectionState.CONNECTED)
        return None


def _service(configs, *, authorized=(), failures=()):
    service = object.__new__(ConnectorService)
    service.registry = _Registry(configs)
    service.manager = _Manager(service.registry)
    service.oauth = None
    service._auto_connect_lock = asyncio.Lock()
    calls: list[str] = []

    async def refresh():
        return None

    def auth_identity(connector_id):
        return {"sub": connector_id} if connector_id in authorized else None

    async def connect_and_discover(connector_id, **_kwargs):
        calls.append(connector_id)
        if connector_id in failures:
            raise ConnectionFailed("offline")
        service.manager.connected.add(connector_id)

    service.refresh = refresh
    service.auth_identity = auth_identity
    service.connect_and_discover = connect_and_discover
    return service, calls


@pytest.mark.asyncio
async def test_auto_connect_reconnects_enabled_http_and_stdio_servers() -> None:
    service, calls = _service(
        [
            _Config("airtable", "streamable_http", oauth={"issuer": "https://example.test"}),
            _Config("firecrawl", "stdio"),
            _Config("disabled", "stdio", enabled=False),
        ],
        authorized={"airtable"},
    )

    results = await service.auto_connect_authorized()

    assert calls == ["airtable", "firecrawl"]
    assert results == {"airtable": "connected", "firecrawl": "connected"}


@pytest.mark.asyncio
async def test_auto_connect_leaves_unauthorized_oauth_for_the_mcp_flow() -> None:
    service, calls = _service(
        [_Config("airtable", "streamable_http", oauth={"issuer": "https://example.test"})]
    )

    results = await service.auto_connect_authorized()

    assert calls == []
    assert results == {"airtable": "authorization_required"}


@pytest.mark.asyncio
async def test_auto_connect_reports_unavailable_without_blocking_the_others() -> None:
    service, calls = _service(
        [_Config("broken", "stdio"), _Config("firecrawl", "stdio")],
        failures={"broken"},
    )

    results = await service.auto_connect_authorized()

    assert calls == ["broken", "firecrawl"]
    assert results == {"broken": "unavailable", "firecrawl": "connected"}


@pytest.mark.asyncio
async def test_gateway_and_runtime_startup_hooks_share_one_connect_attempt() -> None:
    service, calls = _service([_Config("firecrawl", "stdio")])

    await asyncio.gather(
        service.auto_connect_authorized(),
        service.auto_connect_authorized(),
        service.auto_connect_authorized(),
    )

    assert calls == ["firecrawl"]
