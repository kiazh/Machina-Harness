"""Edits and explicit adds stay recallable: embeddings, graph, and lessons."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from machina.memory.attention import attention_score
from machina.memory.lessons import (
    capture_repeated_failure_lessons,
    failed_tool_calls,
    lesson_key,
    lesson_note,
)
from machina.memory.models import MemoryEntry

_VECTOR = [0.01] * 1536


@pytest.mark.asyncio
async def test_store_update_reembeds_and_reindexes_graph(disposable_postgres, monkeypatch):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    embedded: list[list[str]] = []

    async def fake_embed_texts(texts):
        embedded.append(list(texts))
        return [list(_VECTOR) for _ in texts]

    monkeypatch.setattr("machina.memory.embeddings.embed_texts", fake_embed_texts)
    from machina.memory.store import memory_store

    entry = await memory_store.add(
        session_id=None,
        agent_id="harness",
        content="Use `PostgreSQL` for durable state.",
        category="fact",
        importance=0.5,
    )
    assert embedded == [["Use `PostgreSQL` for durable state."]]
    assert entry.embedding is not None
    old_entities = {
        row["normalized_name"]
        for row in await disposable_postgres.fetch(
            "SELECT e.normalized_name FROM memory_entity_mentions m "
            "JOIN memory_entities e ON e.id = m.entity_id WHERE m.memory_id = $1",
            entry.id,
        )
    }
    assert "postgresql" in old_entities

    updated = await memory_store.update(
        entry.id,
        content="Use `Redis` for cache state.",
        category="decision",
        importance=0.8,
    )
    assert updated is not None
    assert updated.content == "Use `Redis` for cache state."
    assert updated.category == "decision"
    assert updated.importance == pytest.approx(0.8)
    assert updated.embedding is not None
    assert embedded[-1] == ["Use `Redis` for cache state."]
    new_entities = {
        row["normalized_name"]
        for row in await disposable_postgres.fetch(
            "SELECT e.normalized_name FROM memory_entity_mentions m "
            "JOIN memory_entities e ON e.id = m.entity_id WHERE m.memory_id = $1",
            entry.id,
        )
    }
    assert "redis" in new_entities
    assert "postgresql" not in new_entities

    # Metadata-only edits do not spend an embedding call.
    calls = len(embedded)
    again = await memory_store.update(entry.id, category="preference")
    assert again is not None and again.category == "preference"
    assert len(embedded) == calls

    # Secret redaction still applies to edits.
    redacted = await memory_store.update(
        entry.id, content="token sk-abcdefghijklmnopqrstuvwxyz123456"
    )
    assert redacted is not None and "sk-" not in redacted.content

    assert await memory_store.update(uuid.uuid4(), content="missing") is None


@pytest.mark.asyncio
async def test_memory_update_rpc_edits_and_checks_owner(disposable_postgres, monkeypatch):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    from machina.gateway.errors import RpcError
    from machina.gateway.features.memory import memory_update
    from machina.memory.store import memory_store

    async def fake_embed_texts(texts):
        return [list(_VECTOR) for _ in texts]

    monkeypatch.setattr("machina.memory.embeddings.embed_texts", fake_embed_texts)
    entry = await memory_store.add(
        session_id=None, agent_id="harness", content="Old fact", category="fact"
    )

    class Gateway:
        def require_db(self):
            return None

        async def get_session(self, params):
            if params.get("sessionId") == "foreign":
                return SimpleNamespace(agent_id="other")
            return SimpleNamespace(agent_id="harness")

    gateway = Gateway()
    result = await memory_update(
        gateway,
        {"sessionId": "mine", "id": str(entry.id), "content": "New fact", "importance": 0.9},
    )
    assert result["memory"]["content"] == "New fact"
    assert result["memory"]["importance"] == pytest.approx(0.9)
    with pytest.raises(RpcError):
        await memory_update(gateway, {"sessionId": "foreign", "id": str(entry.id), "content": "x"})


@pytest.mark.asyncio
async def test_repeated_tool_failure_becomes_one_compact_lesson(disposable_postgres, monkeypatch):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    from machina.memory.growth import growth_store

    response = SimpleNamespace(
        tool_calls=[
            {
                "tool": "terminal",
                "outcome": "failed",
                "result_preview": "Error: mkdir: /workspace/sandbox: permission denied",
            },
            {
                "tool": "terminal",
                "outcome": "failed",
                "result_preview": "Error: mkdir: /workspace/sandbox: permission denied",
            },
            {"tool": "remember", "outcome": "failed", "result_preview": "Error: no"},
        ]
    )
    written = await capture_repeated_failure_lessons("harness", domain="coding", response=response)
    assert written == ["lesson:avoid.terminal.coding"]
    notes = (await growth_store.get("harness"))["notes"]
    note = notes["lesson:avoid.terminal.coding"]
    assert "terminal" in note and "coding" in note
    assert "permission denied" in note
    assert len(note) <= 320
    # Same failure again does not churn another revision/note.
    assert (
        await capture_repeated_failure_lessons("harness", domain="coding", response=response) == []
    )


def test_failed_tool_call_extraction_ignores_pauses_and_redacts():
    response = SimpleNamespace(
        tool_calls=[
            {
                "tool": "terminal",
                "outcome": "failed",
                "result_preview": "Error: boom sk-abcdefghijklmnopqrstuvwxyz123456",
            },
            {
                "tool": "file_write",
                "outcome": "paused",
                "result_preview": "Approval required: write",
            },
            {"tool": "recall", "outcome": "failed", "result_preview": "Error: skip"},
        ]
    )
    failures = failed_tool_calls(response)
    assert [tool for tool, _ in failures] == ["terminal"]
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in failures[0][1]
    assert lesson_key("terminal", "coding") == "avoid.terminal.coding"
    assert len(lesson_key("x" * 80, "y" * 80)) <= 64
    assert "Last error:" in lesson_note("terminal", "coding", "permission denied")


def test_temporal_attention_prefers_recent_and_reinforced_memories():
    now = datetime.now(UTC)
    base = dict(
        id=uuid.uuid4(),
        session_id=None,
        agent_id="harness",
        content="fact",
        category="fact",
        importance=0.6,
    )
    recent = MemoryEntry(**base, created_at=now, last_accessed=now, access_count=4)
    stale = MemoryEntry(
        **base,
        created_at=now - timedelta(days=90),
        last_accessed=now - timedelta(days=90),
        access_count=0,
    )
    assert attention_score(recent, now=now) > attention_score(stale, now=now)
    assert 0.0 <= attention_score(stale, now=now) <= 1.1
