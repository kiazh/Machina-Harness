"""Focused regression tests for the gateway/resident hot-path refactor.

These are unit tests: no database is required. They pin the batching and
single-read behavior that removes the approval N+1 and the duplicate
initiative aggregate.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.gateway.features import resident as feature
from machina.resident import initiative, store

SID = uuid.uuid4()
WORKER = uuid.uuid4()
NOW = datetime.now(UTC)
CONNECTOR_TARGET = "mcp:demo@aaaaaaaaaaaaaaaaaaaaaaaa"


class _FakeDb:
    def __init__(self, rows=None) -> None:
        self.rows = rows or []
        self.calls: list[tuple] = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self.rows


def _approval_row(request_id: str, *, session_id: uuid.UUID = WORKER, direct: bool = True):
    return {
        "request_id": request_id,
        "session_id": session_id,
        "turn_id": "turn-1",
        "agent_id": "harness",
        "operation": "tool.mcp_call",
        "target": CONNECTOR_TARGET,
        "digest": "digest",
        "status": "pending",
        "created_at": NOW,
        "proposal": json.dumps({"tool": "mcp_call"}),
        "direct": direct,
    }


@pytest.mark.asyncio
async def test_pending_approvals_for_sessions_issues_one_deduplicated_query(monkeypatch):
    fake = _FakeDb([_approval_row("req-1")])
    monkeypatch.setattr(store, "db", fake)

    rows = await store.pending_approvals_for_sessions(
        [str(SID), str(SID), "not-a-uuid", str(WORKER)]
    )

    assert len(fake.calls) == 1
    assert fake.calls[0][1][0] == [SID, WORKER]
    assert rows[0]["proposal_complete"] is True
    assert rows[0]["proposal"] == {"tool": "mcp_call"}


@pytest.mark.asyncio
async def test_pending_approval_count_reads_only_the_count(monkeypatch):
    class _CountDb:
        connected = True

        def __init__(self) -> None:
            self.calls = []

        async def fetchval(self, sql, *args):
            self.calls.append((sql, args))
            return 3

    fake = _CountDb()
    monkeypatch.setattr(store, "db", fake)

    assert await store.pending_approval_count(session_id=str(SID)) == 3
    assert len(fake.calls) == 1
    assert "count(*)" in fake.calls[0][0]


@pytest.mark.asyncio
async def test_core_memory_count_does_not_materialize_rows(monkeypatch):
    class _CountDb:
        def __init__(self) -> None:
            self.calls = []

        async def fetchval(self, sql, *args):
            self.calls.append((sql, args))
            return 5

    fake = _CountDb()
    monkeypatch.setattr(store, "db", fake)

    assert await store.core_memory_count() == 5
    assert len(fake.calls) == 1
    assert "resident_core_memory" in fake.calls[0][0]


@pytest.mark.asyncio
async def test_revoke_active_grants_is_one_statement(monkeypatch):
    class _CountDb:
        def __init__(self) -> None:
            self.calls = []

        async def fetchval(self, sql, *args):
            self.calls.append(sql)
            return 4

    fake = _CountDb()
    monkeypatch.setattr(store, "db", fake)

    assert await store.revoke_active_grants() == 4
    assert len(fake.calls) == 1
    assert "UPDATE resident_grants" in fake.calls[0]


@pytest.mark.asyncio
async def test_family_pending_approvals_fetches_the_family_in_one_query(monkeypatch):
    fake = _FakeDb([_approval_row("worker-1")])
    monkeypatch.setattr(store, "db", fake)
    monkeypatch.setattr(
        store,
        "pending_approvals",
        AsyncMock(return_value=[_approval_row("coordinator-1", session_id=SID)]),
    )

    rows = await store.family_pending_approvals(str(SID))

    assert len(fake.calls) == 1
    assert [row["request_id"] for row in rows] == ["coordinator-1", "worker-1"]
    assert rows[1]["can_remember_connector"] is True


@pytest.mark.asyncio
async def test_family_pending_approvals_skips_remember_for_indirect_workers(monkeypatch):
    fake = _FakeDb([_approval_row("worker-1", direct=False)])
    monkeypatch.setattr(store, "db", fake)
    monkeypatch.setattr(store, "pending_approvals", AsyncMock(return_value=[]))

    rows = await store.family_pending_approvals(str(SID))

    assert rows[0]["can_remember_connector"] is False


@pytest.mark.asyncio
async def test_resident_status_gathers_reads_and_does_not_repeat_initiative(monkeypatch):
    client = SimpleNamespace(
        require_db=lambda: None,
        provider="deepseek",
        model="deepseek-chat",
        calls=[],
        event_payload=lambda *a, **k: {},
        _write=lambda frame: None,
    )
    profile_status = AsyncMock(
        return_value={"sessionId": str(SID), "provider": None, "model": None}
    )
    life_payload = {
        "presence": {"state": "awake"},
        "initiative": {"pending": []},
        "self": {"version": 1},
    }
    life_status = AsyncMock(return_value=life_payload)
    turn_active = AsyncMock(return_value=True)
    worker_history = AsyncMock(return_value=[{"id": "w"}])
    handoffs = AsyncMock(return_value=[{"sessionId": "h"}])
    desktop_pending = AsyncMock(return_value=[])
    deliver_ready = AsyncMock(return_value=None)
    initiative_status = AsyncMock(return_value={"pending": []})

    monkeypatch.setattr(feature.resident_runtime, "profile_status", profile_status)
    monkeypatch.setattr("machina.resident.life.status", life_status)
    monkeypatch.setattr("machina.resident.desktop.pending", desktop_pending)
    monkeypatch.setattr("machina.resident.project_handoffs.recent", handoffs)
    monkeypatch.setattr(feature.resident_store, "worker_history", worker_history)
    monkeypatch.setattr("machina.core.turns.turn_active", turn_active)
    monkeypatch.setattr("machina.resident.initiative.deliver_ready", deliver_ready)
    monkeypatch.setattr("machina.resident.initiative.status", initiative_status)
    monkeypatch.setattr("machina.db.connection.db", SimpleNamespace(connected=True))

    payload = await feature.resident_status(client, {})

    assert payload["life"] == life_payload
    assert payload["presence"] == {"state": "awake"}
    assert payload["self"] == {"version": 1}
    assert payload["turnRunning"] is True
    assert payload["workers"] == [{"id": "w"}]
    assert payload["handoffs"] == [{"sessionId": "h"}]
    assert "desktopActions" not in payload
    assert life_status.await_count == 1
    assert initiative_status.await_count == 0
    assert desktop_pending.await_count == 0
    assert worker_history.await_count == 1


@pytest.mark.asyncio
async def test_resident_wake_wakes_the_future_and_notifies_the_ui():
    loop_future = asyncio.get_running_loop().create_future()
    written: list[dict] = []
    gateway = SimpleNamespace(
        _pending_approvals={"req-1": (loop_future, "turn-1", str(SID))},
        _write=written.append,
        event_payload=lambda event, session, turn, **fields: {
            "type": event,
            "sessionId": session,
            "turnId": turn,
            **fields,
        },
    )

    feature._wake_awaiting_turn(
        gateway,
        "req-1",
        "approved",
        {"session_id": str(SID), "turn_id": "turn-1"},
    )

    assert loop_future.result() == "approved"
    assert "req-1" not in gateway._pending_approvals
    assert written == [
        {
            "jsonrpc": "2.0",
            "method": "event",
            "params": {
                "type": "approval.resolved",
                "sessionId": str(SID),
                "turnId": "turn-1",
                "requestId": "req-1",
                "status": "approved",
            },
        }
    ]


class _InitiativeTarget:
    connected = True

    def __init__(self, rows) -> None:
        self.rows = rows
        self.fetch_calls = 0
        self.fetchrow_calls = 0
        self.fetchval_calls = 0

    async def fetch(self, sql, *args):
        self.fetch_calls += 1
        return self.rows

    async def fetchrow(self, sql, *args):
        self.fetchrow_calls += 1
        return {
            "recent": 0,
            "last_shared": NOW,
            "pending_shared": 0,
        }

    async def fetchval(self, sql, *args):
        self.fetchval_calls += 1
        return NOW


@pytest.mark.asyncio
async def test_initiative_status_reuses_the_situation_aggregate():
    item = {
        "id": str(uuid.uuid4()),
        "kind": "discovery",
        "payload": json.dumps(
            {
                "schema": initiative.SCHEMA_VERSION,
                "decision": "share_now",
                "reason": "recorded",
                "kind": "discovery",
                "summary": "A finding",
                "reference": "personal-run:1",
                "evidence": {"runId": "1"},
            }
        ),
        "status": "queued",
        "created_at": NOW,
        "claimed_at": None,
    }
    target = _InitiativeTarget([item])

    result = await initiative.status(database=target)

    assert target.fetch_calls == 1
    assert target.fetchrow_calls == 1
    assert target.fetchval_calls == 0
    assert result["lastSharedAt"] == NOW.isoformat()
    assert result["pending"][0]["state"] in {"ready", "deferred"}


@pytest.mark.asyncio
async def test_initiative_status_reads_last_shared_when_nothing_is_pending():
    target = _InitiativeTarget([])

    result = await initiative.status(database=target)

    assert target.fetch_calls == 1
    assert target.fetchrow_calls == 0
    assert target.fetchval_calls == 1
    assert result["lastSharedAt"] == NOW.isoformat()


@pytest.mark.asyncio
async def test_situation_without_a_database_has_no_last_shared():
    situation = await initiative.load_situation(
        SimpleNamespace(connected=False),
        now=NOW,
        quiet_hours=False,
    )

    assert situation.last_shared is None
