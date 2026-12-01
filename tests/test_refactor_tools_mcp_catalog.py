"""MCP catalog tools refresh the durable inventory once per call."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from machina.tools import mcp as mcp_tools


async def _scope():
    return "harness", uuid.uuid4()


def _config(owner: str = "") -> SimpleNamespace:
    return SimpleNamespace(owner=owner, enabled=True)


@pytest.mark.asyncio
async def test_mcp_list_without_connector_does_not_double_refresh(monkeypatch) -> None:
    calls = {"list": 0}

    class _Registry:
        def tools_for(self, _connector_id):
            return []

    class _Service:
        registry = _Registry()

        async def refresh(self):
            raise AssertionError("service.list() already refreshes the inventory")

        async def list(self):
            calls["list"] += 1
            return []

    monkeypatch.setattr(mcp_tools, "_service", lambda: _Service())
    monkeypatch.setattr(mcp_tools, "active_agent_scope", _scope)

    payload = json.loads(await mcp_tools.mcp_list())

    assert payload["servers"] == []
    assert calls["list"] == 1


@pytest.mark.asyncio
async def test_mcp_list_with_connector_refreshes_once(monkeypatch) -> None:
    calls = {"refresh": 0}

    class _Registry:
        def tools_for(self, _connector_id):
            return [
                SimpleNamespace(name="demo__tool", description="d"),
            ]

    class _Service:
        registry = _Registry()

        async def refresh(self):
            calls["refresh"] += 1

        def _config(self, _connector_id):
            return _config()

        def _live_connection(self, _connector_id):
            return object()

    monkeypatch.setattr(mcp_tools, "_service", lambda: _Service())
    monkeypatch.setattr(mcp_tools, "active_agent_scope", _scope)

    payload = json.loads(await mcp_tools.mcp_list("demo"))

    assert payload["tools"] == [{"name": "demo__tool", "description": "d"}]
    assert calls["refresh"] == 1


@pytest.mark.asyncio
async def test_mcp_describe_refreshes_once_and_reuses_the_inventory(monkeypatch) -> None:
    calls = {"refresh": 0, "describe": 0}

    class _Registry:
        def lookup(self, name):
            return SimpleNamespace(connector_id="demo", name=name, remote_name="tool")

    class _Service:
        registry = _Registry()

        async def refresh(self):
            calls["refresh"] += 1

        def _config(self, _connector_id):
            return _config()

        async def tools_describe(self, name, *, refresh=True):
            assert refresh is False, "inventory was refreshed by the caller"
            calls["describe"] += 1
            return {"name": name}

    monkeypatch.setattr(mcp_tools, "_service", lambda: _Service())
    monkeypatch.setattr(mcp_tools, "active_agent_scope", _scope)

    payload = json.loads(await mcp_tools.mcp_describe("demo__tool"))

    assert payload == {"untrusted_catalog": True, "name": "demo__tool"}
    assert calls == {"refresh": 1, "describe": 1}
