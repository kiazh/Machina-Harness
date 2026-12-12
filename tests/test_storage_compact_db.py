"""Compact storage end-to-end against a disposable PostgreSQL schema."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from machina.core import storage
from machina.rag.loaders import Document
from machina.rag.pipeline import RAGConfig, RAGPipeline
from machina.rag.turbovec_index import turbovec_available


class _Embedder:
    model_name = "fake-embed"

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[1.0 + (index % 3) / 10.0] * 1536 for index, _text in enumerate(texts)]

    async def embed(self, text: str) -> list[float]:
        return (await self.embed_batch([text]))[0]

    async def close(self) -> None:
        return None


def _config(**overrides):
    values = {
        "vector_backend": "turbovec",
        "vector_profile": "local",
        "vector_storage": "compact",
        "turbovec_path": "",
        "enable_reranking": False,
        "chunk_size": 160,
        "chunk_overlap": 20,
    }
    values.update(overrides)
    return RAGConfig(**values)


@pytest.mark.asyncio
async def test_compact_index_keeps_vectors_out_of_postgres_and_search_works(
    disposable_postgres, monkeypatch, tmp_path
) -> None:
    import machina.rag.pipeline as pipeline_module

    db = disposable_postgres
    monkeypatch.setattr(pipeline_module, "db", db)
    sid = uuid.uuid4()
    await db.execute("INSERT INTO sessions (id, agent_id) VALUES ($1, $2)", sid, "harness")
    path = tmp_path / "turbovec"
    pipeline = RAGPipeline(embedder=_Embedder(), config=_config(turbovec_path=str(path)))
    if not turbovec_available():
        assert pipeline._vector_storage == "postgres"
        return
    await pipeline.index_document(
        Document(content="alpha beta gamma " * 40, source="compact-doc"), sid, agent_id="harness"
    )
    rows = await db.fetch(
        "SELECT count(*) AS total, count(embedding) AS embedded FROM context_chunks WHERE session_id = $1",
        sid,
    )
    assert rows[0]["total"] > 0
    assert rows[0]["embedded"] == 0, "compact mode must not store float32 vectors"
    assert (path / "manifest.sqlite").exists() or path.exists()
    results = await pipeline.search("alpha", sid, top_k=3, rerank=False)
    assert results, "turbovec should serve compact candidates"


@pytest.mark.asyncio
async def test_compact_search_bootstraps_from_text_when_cache_is_empty(
    disposable_postgres, monkeypatch, tmp_path
) -> None:
    import machina.rag.pipeline as pipeline_module

    db = disposable_postgres
    monkeypatch.setattr(pipeline_module, "db", db)
    sid = uuid.uuid4()
    await db.execute("INSERT INTO sessions (id, agent_id) VALUES ($1, $2)", sid, "harness")
    source = RAGPipeline(
        embedder=_Embedder(),
        config=_config(vector_backend="pgvector", vector_storage="postgres"),
    )
    await source.index_document(
        Document(content="lambda mu nu " * 40, source="bootstrap-doc"),
        sid,
        agent_id="harness",
    )
    compact = RAGPipeline(
        embedder=_Embedder(),
        config=_config(turbovec_path=str(tmp_path / "empty-cache"), vector_storage="compact"),
    )
    if not turbovec_available():
        assert compact._vector_storage == "postgres"
        return
    results = await compact.search("lambda", sid, top_k=3, rerank=False)
    assert results, "compact search should bootstrap the empty cache from canonical text"


@pytest.mark.asyncio
async def test_compact_vectors_rebuilds_then_nulls_postgres(
    disposable_postgres, monkeypatch, tmp_path
) -> None:
    import machina.rag.pipeline as pipeline_module

    db = disposable_postgres
    monkeypatch.setattr(pipeline_module, "db", db)
    monkeypatch.setattr(storage, "db", db)
    real_get = storage.config.get

    def fake_get(key=None, default=None):
        if key == "rag_turbovec_path":
            return str(tmp_path / "turbovec")
        if key == "rag_turbovec_bit_width":
            return 4
        if key == "embedding_model":
            return "fake-embed"
        if key == "machina_home":
            return str(tmp_path)
        value = real_get(key, default) if default is not None else real_get(key)
        return value

    monkeypatch.setattr(storage.config, "get", fake_get)
    sid = uuid.uuid4()
    await db.execute("INSERT INTO sessions (id, agent_id) VALUES ($1, $2)", sid, "harness")
    pipeline = RAGPipeline(
        embedder=_Embedder(),
        config=_config(vector_backend="pgvector", vector_storage="postgres"),
    )
    await pipeline.index_document(
        Document(content="delta epsilon zeta " * 40, source="postgres-doc"),
        sid,
        agent_id="harness",
    )
    before = await db.fetch(
        "SELECT count(*) AS embedded FROM context_chunks WHERE session_id = $1 AND embedding IS NOT NULL",
        sid,
    )
    assert before[0]["embedded"] > 0
    if not turbovec_available():
        result = await storage.compact_vectors(model="fake-embed")
        assert result["ok"] is False and "turbovec" in result["error"]
        return
    result = await storage.compact_vectors(model="fake-embed")
    assert result["ok"], result
    assert result["rebuilt"] >= 1
    after = await db.fetch(
        "SELECT count(*) AS embedded FROM context_chunks WHERE session_id = $1 AND embedding IS NOT NULL",
        sid,
    )
    assert after[0]["embedded"] == 0
    assert json.loads(storage.report_json(result["after"]))["database"] == "connected"


@pytest.mark.asyncio
async def test_rebuild_from_text_recovers_a_deleted_compact_cache(
    disposable_postgres, monkeypatch, tmp_path
) -> None:
    import machina.rag.embedder as embedder_module
    import machina.rag.pipeline as pipeline_module

    db = disposable_postgres
    monkeypatch.setattr(pipeline_module, "db", db)
    monkeypatch.setattr(storage, "db", db)
    monkeypatch.setattr(embedder_module, "build_embedder", lambda: _Embedder())
    real_get = storage.config.get

    def fake_get(key=None, default=None):
        if key == "rag_turbovec_path":
            return str(tmp_path / "turbovec")
        if key == "rag_turbovec_bit_width":
            return 4
        if key == "embedding_model":
            return "fake-embed"
        if key == "machina_home":
            return str(tmp_path)
        value = real_get(key, default) if default is not None else real_get(key)
        return value

    monkeypatch.setattr(storage.config, "get", fake_get)
    sid = uuid.uuid4()
    await db.execute("INSERT INTO sessions (id, agent_id) VALUES ($1, $2)", sid, "harness")
    pipeline = RAGPipeline(
        embedder=_Embedder(), config=_config(turbovec_path=str(tmp_path / "turbovec"))
    )
    await pipeline.index_document(
        Document(content="theta iota kappa " * 40, source="rebuild-doc"), sid, agent_id="harness"
    )
    path = tmp_path / "turbovec"
    for child in sorted(path.glob("*"), reverse=True):
        child.unlink()
    if not turbovec_available():
        result = await storage.rebuild_vectors(model="fake-embed")
        assert result["ok"] is False and "turbovec" in result["error"]
        return
    result = await storage.rebuild_vectors(model="fake-embed")
    assert result["ok"], result
    assert result["reembedded"] >= 1
    assert Path(path).exists()
