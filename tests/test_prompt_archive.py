"""Prompt-matched archive push: focused queries, dedupe, bounded output."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.core import context_evidence
from machina.core.prompt_archive import archive_queries, merge_archive_hits, text_digest


def _chunk(text: str) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), payload={"content": text}, chunk_type="user_message")


def test_archive_queries_prefers_quotes_identifiers_and_bigrams() -> None:
    prompt = (
        "Please investigate why JOURNEY-7462 drifted; the old note said "
        "'calibration north sensor' was stable."
    )
    queries = archive_queries(prompt, limit=4)
    assert "calibration north sensor" in queries
    assert "JOURNEY-7462" in queries
    assert len(queries) <= 4
    assert all(3 <= len(query) <= 200 for query in queries)


def test_merge_ranks_agreement_and_dedupes() -> None:
    shared = _chunk("juniper calibration north sensor drift")
    single = _chunk("unrelated but matching phrase")
    merged = merge_archive_hits(
        [[(shared, 0.2)], [(shared, 0.2), (single, 0.9)]],
        max_items=4,
        max_chars=10_000,
    )
    assert merged
    assert merged[0][0].id == shared.id


def test_merge_drops_live_window_duplicates_and_bounds_size() -> None:
    duplicate = _chunk("already visible in the recent window")
    old = _chunk("old evidence " * 500)
    merged = merge_archive_hits(
        [[(duplicate, 1.0), (old, 0.5)]],
        excluded_digests={text_digest("already visible in the recent window")},
        max_items=4,
        max_chars=1_000,
    )
    assert [chunk.id for chunk, _score in merged] == [old.id]


@pytest.mark.asyncio
async def test_collect_archive_evidence_uses_focused_queries(monkeypatch) -> None:
    calls: list[str] = []
    shared = _chunk("calibration north sensor stable")
    unrelated = _chunk("other note")

    async def fake_search(session_id, query, top_k=10, boundary_id=None):
        calls.append(query)
        return [(shared if "calibration" in query else unrelated, 0.8)]

    from machina.core import context as context_module

    monkeypatch.setattr(context_module.context_manager, "search_archive_text", fake_search)
    hits = await context_evidence.collect_archive_evidence(
        uuid.uuid4(), "Why did JOURNEY-7462 calibration north sensor drift?"
    )
    assert hits
    assert any("calibration" in query for query in calls)
    assert hits[0][0].id == shared.id


@pytest.mark.asyncio
async def test_collect_archive_evidence_dedupes_live_window(monkeypatch) -> None:
    live = _chunk("calibration north sensor stable")
    old = _chunk("older calibration north sensor evidence")

    async def fake_search(session_id, query, top_k=10, boundary_id=None):
        return [(live, 1.0), (old, 0.5)]

    from machina.core import context as context_module

    monkeypatch.setattr(context_module.context_manager, "search_archive_text", fake_search)
    hits = await context_evidence.collect_archive_evidence(
        uuid.uuid4(),
        "calibration north sensor",
        exclude_texts=["calibration   north sensor stable"],
    )
    assert [chunk.id for chunk, _score in hits] == [old.id]


@pytest.mark.asyncio
async def test_archive_push_never_writes_a_second_journal(monkeypatch) -> None:
    old = _chunk("calibration north sensor evidence")

    async def fake_search(session_id, query, top_k=10, boundary_id=None):
        return [(old, 0.5)]

    def forbidden(*args, **kwargs):
        raise AssertionError("archive evidence must not write context chunks")

    from machina.core import context as context_module

    monkeypatch.setattr(context_module.context_manager, "search_archive_text", fake_search)
    monkeypatch.setattr(context_module.context_manager, "add_chunk", forbidden)
    hits = await context_evidence.collect_archive_evidence(uuid.uuid4(), "calibration north sensor")
    assert hits
