"""Benchmark seams: fusion mode and extraction prompt selection."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from machina.memory.consolidator import EXTRACTION_SYSTEM_PROMPT, MemoryConsolidator
from machina.memory.models import MemoryEntry
from machina.memory.retriever import MemoryRetriever


def _entry(content: str) -> MemoryEntry:
    return MemoryEntry(
        id=uuid.uuid5(uuid.NAMESPACE_URL, content),
        session_id=None,
        agent_id="agent",
        content=content,
        category="fact",
        importance=0.5,
        created_at=datetime.now(UTC),
    )


def test_weighted_fusion_preserves_historical_score_scale() -> None:
    retriever = MemoryRetriever(fusion_mode="weighted")
    dense_only = _entry("A different deployment uses SQLite.")
    shared = _entry("The application deploys PostgreSQL on staging.")
    sparse_only = _entry("Staging was rebuilt on Friday.")

    results = retriever._merge_results(
        [(dense_only, 0.99), (shared, 0.32)],
        [(shared, 0.08), (sparse_only, 0.07)],
    )

    assert results[0].memory.id == dense_only.id
    assert results[0].score == pytest.approx(0.693)
    by_id = {result.memory.id: result for result in results}
    assert by_id[shared.id].score == pytest.approx(0.248)
    assert by_id[sparse_only.id].score == pytest.approx(0.021)


def test_retriever_rejects_unknown_fusion_mode() -> None:
    with pytest.raises(ValueError):
        MemoryRetriever(fusion_mode="bogus")


@pytest.mark.asyncio
async def test_consolidator_uses_configured_extraction_prompt(monkeypatch) -> None:
    from machina.core.usage import usage_store

    captured: dict[str, object] = {}

    async def fake_complete(provider, session_id, agent_id, messages, **kwargs):
        captured["messages"] = messages
        return SimpleNamespace(content="[]")

    monkeypatch.setattr(usage_store, "complete_call", fake_complete)
    consolidator = MemoryConsolidator(
        llm_provider=object(),
        extraction_prompt="CUSTOM EXTRACTION PROMPT",
    )

    result = await consolidator._extract_memories("Caroline: hello", None, "agent")

    assert result == []
    assert captured["messages"][0]["content"] == "CUSTOM EXTRACTION PROMPT"


@pytest.mark.asyncio
async def test_text_consolidation_strict_mode_surfaces_extraction_failure(monkeypatch) -> None:
    async def fail(self, *args, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(MemoryConsolidator, "_extract_memories", fail)
    consolidator = MemoryConsolidator(llm_provider=object())

    assert await consolidator.consolidate_from_text("Caroline: hello", None, "agent") == []
    with pytest.raises(RuntimeError, match="provider down"):
        await consolidator.consolidate_from_text(
            "Caroline: hello",
            None,
            "agent",
            strict=True,
        )


@pytest.mark.asyncio
async def test_consolidate_session_reports_extraction_failure_instead_of_empty(monkeypatch) -> None:
    from machina.memory import consolidator as module

    class FakeContext:
        async def get_chunks_since(self, session_id, **kwargs):
            return [
                SimpleNamespace(
                    chunk_type="user_message",
                    payload={"content": "I adopted a puppy.", "speaker": "Caroline"},
                    created_at=None,
                )
            ]

    async def fail(self, *args, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(module, "context_manager", FakeContext())
    monkeypatch.setattr(MemoryConsolidator, "_extract_memories", fail)
    consolidator = MemoryConsolidator(llm_provider=object())
    consolidator.store = SimpleNamespace()

    result = await consolidator.consolidate_session(uuid.uuid4(), "agent")

    assert result.status == "failed"
    assert result.entries == []
    assert result.checkpoint is None


@pytest.mark.asyncio
async def test_dedup_reads_past_the_first_thousand_memories() -> None:
    entries = [_entry(f"fact {index}") for index in range(1001)]
    calls: list[tuple[int, int]] = []

    class FakeStore:
        async def search(self, *, limit: int, offset: int, **kwargs):
            calls.append((limit, offset))
            return entries[offset : offset + limit]

    consolidator = MemoryConsolidator(llm_provider=object())
    consolidator.store = FakeStore()

    loaded = await consolidator._existing_memories("agent")

    assert len(loaded) == 1001
    assert calls == [(1000, 0), (1000, 1000)]


def test_format_conversation_keeps_the_chunk_speaker() -> None:
    from types import SimpleNamespace

    consolidator = MemoryConsolidator(llm_provider=object())
    chunks = [
        SimpleNamespace(
            chunk_type="user_message",
            payload={"content": "I adopted a puppy.", "speaker": "Caroline"},
            created_at=None,
        ),
        SimpleNamespace(
            chunk_type="user_message",
            payload={"content": "I started a new job.", "speaker": "Melanie"},
            created_at=None,
        ),
    ]

    text = consolidator._format_conversation(chunks)

    assert "Caroline: I adopted a puppy." in text
    assert "Melanie: I started a new job." in text


@pytest.mark.asyncio
async def test_consolidator_defaults_to_production_extraction_prompt(monkeypatch) -> None:
    from machina.core.usage import usage_store

    captured: dict[str, object] = {}

    async def fake_complete(provider, session_id, agent_id, messages, **kwargs):
        captured["messages"] = messages
        return SimpleNamespace(content="[]")

    monkeypatch.setattr(usage_store, "complete_call", fake_complete)
    consolidator = MemoryConsolidator(llm_provider=object())

    await consolidator._extract_memories("Caroline: hello", None, "agent")

    assert captured["messages"][0]["content"] == EXTRACTION_SYSTEM_PROMPT
