"""Web research: one stored-snapshot query per already-indexed source."""

from __future__ import annotations

import json
import uuid

import msgpack
import pytest

from machina.tools import web_research as research


class _Row(dict):
    pass


class _FakeDb:
    def __init__(self, rows: list[_Row]) -> None:
        self.rows = rows
        self.fetch_calls: list[tuple] = []
        self.fetchval_calls: list[tuple] = []

    async def fetch(self, query: str, *args):
        self.fetch_calls.append((query, args))
        return self.rows

    async def fetchval(self, query: str, *args):
        self.fetchval_calls.append((query, args))
        raise AssertionError("web_research must not issue a separate EXISTS query")


class _FakePipeline:
    def __init__(self) -> None:
        self.indexed: list[tuple] = []

    async def index_document(self, *, source, session_id, agent_id, metadata):
        self.indexed.append((source, metadata))
        return [object()]


@pytest.mark.asyncio
async def test_repeat_research_reads_snapshot_with_a_single_query(monkeypatch) -> None:
    stored_url = "https://example.com/article"
    payload = msgpack.packb(
        {"text": "saved snapshot text", "metadata": {"chunk_index": 0}}, use_bin_type=True
    )
    db = _FakeDb([_Row(payload_msgpack=payload)])
    pipeline = _FakePipeline()

    async def fake_scope():
        return "harness", uuid.uuid4()

    async def fake_search(_query, limit=5):
        return [("Title", "https://example.com/article", "")]

    async def fake_acquire():
        return pipeline

    async def fake_release(_pipeline):
        return None

    monkeypatch.setattr(research, "db", db)
    monkeypatch.setattr(research, "active_agent_scope", fake_scope)
    monkeypatch.setattr(research, "_search_web_results", fake_search)
    monkeypatch.setattr(research, "acquire_rag_pipeline", fake_acquire)
    monkeypatch.setattr(research, "release_rag_pipeline", fake_release)

    result = await research.web_research("question", limit=1)

    assert db.fetch_calls and len(db.fetch_calls) == 1
    assert db.fetchval_calls == []
    assert pipeline.indexed == []
    assert "saved snapshot text" in result
    assert stored_url in result
    assert "already saved in this session" in result


@pytest.mark.asyncio
async def test_new_source_is_fetched_indexed_and_one_query_checked(monkeypatch) -> None:
    db = _FakeDb([])
    pipeline = _FakePipeline()

    async def fake_scope():
        return "harness", uuid.uuid4()

    async def fake_search(_query, limit=5):
        return [("Title", "https://example.com/new", "")]

    async def fake_extract(_url, *, text_limit):
        return "fresh page text"

    async def fake_acquire():
        return pipeline

    async def fake_release(_pipeline):
        return None

    monkeypatch.setattr(research, "db", db)
    monkeypatch.setattr(research, "active_agent_scope", fake_scope)
    monkeypatch.setattr(research, "_search_web_results", fake_search)
    monkeypatch.setattr(research, "extract_url_text", fake_extract)
    monkeypatch.setattr(research, "acquire_rag_pipeline", fake_acquire)
    monkeypatch.setattr(research, "release_rag_pipeline", fake_release)

    result = json.dumps(await research.web_research("question", limit=1))

    assert len(db.fetch_calls) == 1
    assert len(pipeline.indexed) == 1
    assert "fresh page text" in result
