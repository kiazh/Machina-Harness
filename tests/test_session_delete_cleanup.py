"""Deleting a chat reclaims session-scoped rows that have no FK cascade."""

from __future__ import annotations

import uuid

import pytest

from machina.core import session as session_module
from machina.core.session import session_manager


class _Transaction:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *_args):
        return False


class _Conn:
    def __init__(self, ids: list[uuid.UUID]) -> None:
        self.ids = ids
        self.calls: list[tuple[str, tuple]] = []

    async def fetchval(self, _sql: str, *_args):
        return 1

    async def fetch(self, _sql: str, *_args):
        return [{"id": session_id} for session_id in self.ids]

    async def execute(self, sql: str, *args):
        self.calls.append((sql, args))
        return "DELETE 1"

    def transaction(self):
        return _Transaction()


class _Acquire:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *_args):
        return False


class _Db:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def acquire(self):
        return _Acquire(self.conn)


@pytest.mark.asyncio
async def test_delete_reclaims_descendants_and_non_fk_tables(monkeypatch) -> None:
    root = uuid.uuid4()
    child = uuid.uuid4()
    conn = _Conn([root, child])
    monkeypatch.setattr(session_module, "db", _Db(conn))

    assert await session_manager.delete(root) is True

    sql = [statement for statement, _args in conn.calls]
    for table in (
        "optimization_shadow_events",
        "semantic_cache_entries",
        "pending_memories",
        "delegation_peer_messages",
        "delegation_team_events",
        "agent_messages",
        "context_archive",
        "sessions",
    ):
        assert any(table in statement for statement in sql), table
    assert not any("llm_usage" in statement for statement in sql)
    assert not any("memory_provenance" in statement for statement in sql)
    assert not any("child_session_id" in statement for statement in sql)
    assert not any("rsi_" in statement for statement in sql)
    assert not any("growth_" in statement for statement in sql)

    assert conn.calls[-1][0].startswith("DELETE FROM sessions")
    assert conn.calls[-1][1][0] == [root]
