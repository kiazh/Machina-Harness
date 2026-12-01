"""Connector refactor invariants: one inventory parse, one config resolution."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from machina.connectors import management
from machina.connectors.store import ConnectorStore


def _fields(connector_id: str = "demo") -> dict[str, Any]:
    return {
        "id": connector_id,
        "display_name": "Demo",
        "transport": "streamable_http",
        "endpoint": "https://example.com/mcp",
    }


def test_configure_and_remove_parse_the_inventory_once(tmp_path, monkeypatch) -> None:
    store = ConnectorStore(tmp_path / "mcp.json")
    store.configure(_fields())
    calls = 0
    original = store._load_with_revisions

    def counting_load():
        nonlocal calls
        calls += 1
        return original()

    # A second read through the public `load()` would previously re-parse the
    # same file inside configure/remove; make that path fail loudly.
    def forbidden_load():
        raise AssertionError("configure/remove must reuse the single parse")

    monkeypatch.setattr(store, "_load_with_revisions", counting_load)
    monkeypatch.setattr(store, "load", forbidden_load)

    updated = store.configure({**_fields(), "display_name": "Renamed"})
    assert updated.revision == 2
    assert calls == 1

    assert store.remove("demo") is True
    assert calls == 2


def test_revisions_stay_monotonic_across_remove_and_readd(tmp_path) -> None:
    from machina.connectors.store import ConnectorRevisionChanged

    store = ConnectorStore(tmp_path / "mcp.json")
    assert store.configure(_fields()).revision == 1
    assert store.configure(_fields()).revision == 2
    assert store.remove("demo") is True
    assert store.configure(_fields()).revision == 3
    # A stale revision from before the removal must still be rejected.
    with pytest.raises(ConnectorRevisionChanged):
        store.remove("demo", expected_revision=1)


def test_expected_revision_is_still_enforced(tmp_path) -> None:
    from machina.connectors.store import ConnectorRevisionChanged

    store = ConnectorStore(tmp_path / "mcp.json")
    store.configure(_fields())
    with pytest.raises(ConnectorRevisionChanged):
        store.configure(_fields(), expected_revision=99)


@dataclass
class _FakeRegistry:
    config: Any = None

    def get(self, connector_id: str):
        return None


@dataclass
class _FakeService:
    registry: Any = field(default_factory=_FakeRegistry)
    _configuration_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def _refresh_locked(self) -> None:
        return None

    async def _configure_locked(self, fields, expected_revision=None):
        raise RuntimeError("stop after normalization")


@pytest.mark.asyncio
async def test_add_and_connect_normalizes_arguments_once(monkeypatch) -> None:
    calls: list[dict] = []
    original = management._normalize_connect

    def counting_normalize(args):
        calls.append(args)
        return original(args)

    monkeypatch.setattr(management, "_normalize_connect", counting_normalize)
    monkeypatch.setattr(
        management,
        "_approved_request",
        lambda *_args, **_kwargs: {"mode": "ask", "digest": "d"},
    )
    service = _FakeService()

    with pytest.raises(RuntimeError, match="stop after normalization"):
        await management.add_and_connect(
            service,  # type: ignore[arg-type]
            {"url": "https://example.com/mcp", "name": "demo"},
            agent_id="harness",
            session_id="00000000-0000-0000-0000-000000000001",
        )

    assert len(calls) == 1


def test_connect_spec_equals_normalized_spec(monkeypatch) -> None:
    fields, config, executable = management._normalize_connect(
        {"url": "https://example.com/mcp", "name": "demo"}
    )
    assert management.connect_spec(
        {"url": "https://example.com/mcp", "name": "demo"}
    ) == management._connect_spec(config, executable)
    assert json.loads(management._connect_spec(config, executable)["content"])["id"] == "demo"


class _FailingStream:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def __aenter__(self):
        raise self._error

    async def __aexit__(self, *_exc) -> bool:
        return False


class _FailingClient:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def stream(self, *_args, **_kwargs) -> _FailingStream:
        return _FailingStream(self._error)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.ConnectError("refused"), "oauth request failed: ConnectError"),
        (httpx.ReadTimeout("slow"), "oauth request timed out"),
    ],
)
async def test_oauth_transport_errors_keep_the_timeout_label_honest(error, expected) -> None:
    from machina.connectors.oauth_network import OAuthNetworkClient, OAuthNetworkError

    client = OAuthNetworkClient()
    client._client = _FailingClient(error)
    deadline = asyncio.get_running_loop().time() + 5.0

    with pytest.raises(OAuthNetworkError, match=expected):
        await client._request_bounded(
            "GET",
            "https://example.com/token",
            max_bytes=1024,
            deadline=deadline,
            headers={},
        )
