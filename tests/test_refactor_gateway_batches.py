"""Focused regression tests for batched writes and bounded mobile reads."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.api.auth import AuthContext
from machina.api.routes import a2a, mobile
from machina.resident import batches


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _FakeConnection:
    def __init__(self, item_rows: int) -> None:
        self.item_rows = item_rows
        self.fetch_calls: list[tuple] = []
        self.execute_calls: list[tuple] = []

    def transaction(self) -> _Transaction:
        return _Transaction()

    async def fetchrow(self, sql, *args):
        return {
            "id": str(uuid.uuid4()),
            "goal": args[0],
            "plan": None,
            "status": "queued",
            "total": args[1],
            "done": 0,
            "failed": 0,
            "grant_id": args[2],
            "created_at": None,
            "updated_at": None,
        }

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return [None] * self.item_rows

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        return "UPDATE 1"


class _Acquire:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> _FakeConnection:
        return self.connection

    async def __aexit__(self, *_exc) -> bool:
        return False


class _FakeDb:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    def acquire(self) -> _Acquire:
        return _Acquire(self.connection)


@pytest.mark.asyncio
async def test_create_batch_inserts_items_in_one_statement(monkeypatch):
    connection = _FakeConnection(item_rows=3)
    monkeypatch.setattr(batches, "db", _FakeDb(connection))

    batch = await batches.create_batch(
        "deliver",
        [{"message": "one"}, {"message": "two"}, {"message": "two"}],
        key_prefix="p-",
    )

    assert batch["total"] == 3
    assert len(connection.fetch_calls) == 1
    sql, args = connection.fetch_calls[0]
    assert "unnest" in sql
    assert len(args[1]) == 3
    assert len(args[2]) == 3
    assert args[2][0].startswith("p-")


@pytest.mark.asyncio
async def test_create_batch_bounds_item_count(monkeypatch):
    connection = _FakeConnection(item_rows=0)
    monkeypatch.setattr(batches, "db", _FakeDb(connection))

    with pytest.raises(ValueError, match="limited to"):
        await batches.create_batch("deliver", [{} for _ in range(batches.MAX_BATCH_ITEMS + 1)])
    assert connection.fetch_calls == []


@pytest.mark.asyncio
async def test_create_batch_bounds_item_payload(monkeypatch):
    connection = _FakeConnection(item_rows=0)
    monkeypatch.setattr(batches, "db", _FakeDb(connection))

    with pytest.raises(ValueError, match="at most"):
        await batches.create_batch("deliver", [{"blob": "x" * batches.MAX_BATCH_ITEM_BYTES}])
    assert connection.fetch_calls == []


@pytest.mark.asyncio
async def test_mobile_approvals_uses_one_batched_read(monkeypatch):
    resident_id = uuid.uuid4()
    recent = [SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4())]
    session_list = AsyncMock(return_value=recent)
    ensure_session = AsyncMock(return_value=({}, SimpleNamespace(id=resident_id)))
    family = AsyncMock(return_value=[{"request_id": "family", "created_at": "2026-01-01"}])
    batched = AsyncMock(return_value=[{"request_id": "batched", "created_at": "2026-01-02"}])

    monkeypatch.setattr(mobile.session_manager, "list_sessions", session_list)
    monkeypatch.setattr("machina.resident.runtime.ensure_session", ensure_session)
    monkeypatch.setattr("machina.resident.store.family_pending_approvals", family)
    monkeypatch.setattr("machina.resident.store.pending_approvals_for_sessions", batched)

    operator = AuthContext(principal="operator", scopes=frozenset(), method="api_key")
    result = await mobile.mobile_approvals(None, auth=operator)

    assert [item["request_id"] for item in result["approvals"]] == ["batched", "family"]
    batched.assert_awaited_once()
    requested = batched.await_args.args[0]
    assert requested == [str(resident_id), *[str(session.id) for session in recent]]


def test_a2a_blocking_poll_is_not_a_subsecond_hammer():
    assert a2a._A2A_POLL_SECONDS >= 1.0
