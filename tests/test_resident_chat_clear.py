from __future__ import annotations

import uuid
from types import SimpleNamespace

import msgpack
import pytest

from machina.core import turns
from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import _common
from machina.gateway.features import resident as feature
from machina.resident import store

SID = uuid.UUID("10000000-0000-0000-0000-000000000001")


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        pass


class _FakeDB:
    def __init__(self, result: int) -> None:
        self.result = result
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def fetchval(self, sql: str, *args: object) -> int:
        self.calls.append((sql, args))
        return self.result


@pytest.mark.asyncio
async def test_clear_chat_deletes_only_conversation_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeDB(5)
    monkeypatch.setattr(store, "db", fake)

    assert await store.clear_chat(SID) == 5

    sql, args = fake.calls[-1]
    assert "DELETE FROM context_archive" in sql
    assert "DELETE FROM context_chunks" in sql
    assert "chunk_type = ANY" in sql
    assert args[0] == SID
    assert set(args[1]) == {"user_message", "assistant_message", "tool_call"}  # type: ignore[arg-type]
    assert "memory" not in sql
    assert "resident_goals" not in sql


@pytest.mark.asyncio
async def test_chat_clear_rpc_is_confirmed_and_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[uuid.UUID] = []

    async def fake_session():
        return {"session_id": str(SID)}, SimpleNamespace(id=SID)

    async def fake_clear(session_id: uuid.UUID) -> int:
        calls.append(session_id)
        return 6

    async def idle(_session_id: uuid.UUID) -> bool:
        return False

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    monkeypatch.setattr(store, "clear_chat", fake_clear)
    monkeypatch.setattr(turns, "turn_active", idle)
    monkeypatch.setattr(_common, "notch_local", lambda: False)

    for params in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
        with pytest.raises(RpcError):
            await feature.resident_chat_clear(_Gateway(), params)
    assert calls == []

    with pytest.raises(RpcError):
        await feature.resident_chat_clear(
            _Gateway(), {"confirm": True, "sessionId": str(uuid.uuid4())}
        )
    assert calls == []

    class RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_chat_clear(RemoteGateway(), {"confirm": True})
    assert calls == []

    assert await feature.resident_chat_clear(
        _Gateway(), {"confirm": True, "sessionId": str(SID)}
    ) == {"cleared": 6}
    assert calls == [SID]
    assert features.METHODS["resident.chat.clear"] is feature.resident_chat_clear


@pytest.mark.asyncio
async def test_chat_clear_refuses_a_running_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_session():
        return {"session_id": str(SID)}, SimpleNamespace(id=SID)

    async def running(_session_id: uuid.UUID) -> bool:
        return True

    async def fail(_session_id: uuid.UUID) -> int:
        raise AssertionError("must not clear while a turn is running")

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    monkeypatch.setattr(turns, "turn_active", running)
    monkeypatch.setattr(store, "clear_chat", fail)

    with pytest.raises(RpcError):
        await feature.resident_chat_clear(_Gateway(), {"confirm": True})


@pytest.mark.asyncio
async def test_clear_chat_round_trips_on_disposable_database(
    disposable_postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    payload = msgpack.packb({"content": "qa"}, use_bin_type=True)
    kinds = ("user_message", "assistant_message", "tool_call", "memory")
    ids = []
    for kind in kinds:
        ids.append(
            await disposable_postgres.fetchval(
                "INSERT INTO context_chunks (session_id, agent_id, chunk_type, payload_msgpack) "
                "VALUES ($1, 'harness', $2, $3) RETURNING id",
                session,
                kind,
                payload,
            )
        )
    await disposable_postgres.execute(
        "INSERT INTO context_archive (session_id, chunk_id, payload_msgpack, chunk_type) "
        "VALUES ($1, $2, $3, 'assistant_message')",
        session,
        ids[1],
        payload,
    )

    assert await store.clear_chat(session) == 4

    remaining = await disposable_postgres.fetch(
        "SELECT chunk_type FROM context_chunks WHERE session_id = $1", session
    )
    assert [row["chunk_type"] for row in remaining] == ["memory"]
    archived = await disposable_postgres.fetchval(
        "SELECT count(*) FROM context_archive WHERE session_id = $1", session
    )
    assert archived == 0
