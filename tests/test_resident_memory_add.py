from __future__ import annotations

import uuid

import pytest

from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import _common
from machina.gateway.features import resident as feature
from machina.resident import store


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        pass


class _FakeDB:
    def __init__(self, row: dict | None) -> None:
        self.row = row
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def fetchrow(self, sql: str, *args: object) -> dict | None:
        self.calls.append((sql, args))
        return self.row


def _row(**overrides: object) -> dict:
    row = {
        "key": "operator-note",
        "value": "Remember the quiet cafe",
        "category": "fact",
        "confidence": 1.0,
        "source": "operator",
        "pinned": False,
        "updated_at": "2026-11-30T18:00:00Z",
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_add_core_memory_is_create_only_and_operator_authored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeDB(_row())
    monkeypatch.setattr(store, "db", fake)

    entry = await store.add_core_memory("Remember the quiet cafe", key="operator-note")
    assert entry["key"] == "operator-note"
    sql, args = fake.calls[-1]
    assert "ON CONFLICT (key) DO NOTHING" in sql
    assert args[0] == "operator-note"
    assert args[3] == "operator"
    assert args[4] is False

    fake.row = None
    with pytest.raises(store.ResidentError, match="already exists"):
        await store.add_core_memory("Another value", key="operator-note")


@pytest.mark.asyncio
async def test_add_core_memory_validates_content_and_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeDB(_row())
    monkeypatch.setattr(store, "db", fake)

    with pytest.raises(store.ResidentError):
        await store.add_core_memory("   ")
    with pytest.raises(store.ResidentError):
        await store.add_core_memory("value", category="agent-self-grant")
    assert fake.calls == []


@pytest.mark.asyncio
async def test_memory_add_rpc_is_local_only(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, object]] = []

    async def fake_add(value: str, **kwargs: object) -> dict:
        calls.append((value, kwargs))
        return _row(value=value, key=str(kwargs.get("key") or "generated-key"))

    monkeypatch.setattr(store, "add_core_memory", fake_add)
    monkeypatch.setattr(_common, "notch_local", lambda: False)

    class RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_memory_add(RemoteGateway(), {"value": "x"})
    assert calls == []

    result = await feature.resident_memory_add(
        _Gateway(), {"value": "x", "category": "preference", "pinned": True}
    )
    assert result["entry"]["value"] == "x"
    assert calls[0][0] == "x"
    assert calls[0][1]["source"] == "operator"
    assert features.METHODS["resident.memory.add"] is feature.resident_memory_add


@pytest.mark.asyncio
async def test_add_core_memory_round_trips_on_disposable_database(
    disposable_postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "db", disposable_postgres)
    key = f"qa-memory-{uuid.uuid4().hex[:8]}"
    entry = await store.add_core_memory("Disposable operator memory", key=key, pinned=True)
    assert entry["source"] == "operator"
    assert entry["pinned"] is True
    with pytest.raises(store.ResidentError):
        await store.add_core_memory("must not overwrite", key=key)
    assert await store.forget_core_memory(key) is True
