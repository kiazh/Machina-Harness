"""RAG integration: turbovec dense branch, RRF fusion, pgvector fallback."""

from __future__ import annotations

import hashlib
import math
import uuid
from pathlib import Path

import pytest

from machina.core.models import ContextChunk
from machina.core.serialization import payload_to_msgpack
from machina.rag.search import HybridSearch


def _chunk(session_id: uuid.UUID, text: str, *, chunk_type: str = "document") -> ContextChunk:
    chunk_id = uuid.uuid4()
    return ContextChunk(
        id=chunk_id,
        session_id=session_id,
        agent_id="harness",
        chunk_type=chunk_type,
        payload={"text": text, "metadata": {"source": "test"}, "source": "test"},
        token_count=len(text.split()),
    )


def _row(chunk: ContextChunk, *, score_key: str, score: float) -> dict:
    return {
        "id": chunk.id,
        "session_id": chunk.session_id,
        "agent_id": chunk.agent_id,
        "chunk_type": chunk.chunk_type,
        "payload_msgpack": payload_to_msgpack(chunk.payload),
        "token_count": chunk.token_count,
        "created_at": chunk.created_at,
        "accessed_at": None,
        "embedding": None,
        score_key: score,
    }


class _FakeDB:
    def __init__(self, dense: list[dict], sparse: list[dict]) -> None:
        self.dense = dense
        self.sparse = sparse

    async def fetch(self, sql: str, *args):
        if "1 - (embedding <=>" in sql:
            return self.dense
        if "ts_rank" in sql:
            return self.sparse
        raise AssertionError(f"unexpected SQL: {sql[:80]}")


class _Backend:
    name = "turbovec"

    def __init__(self, rows: list[tuple[ContextChunk, float]] | None = None, error=None):
        self.rows = rows or []
        self.error = error

    async def search(self, *_args, **_kwargs):
        if self.error is not None:
            raise self.error
        return self.rows


@pytest.mark.asyncio
async def test_dense_backend_failure_falls_back_to_pgvector(monkeypatch) -> None:
    session = uuid.uuid4()
    dense_chunk = _chunk(session, "vector evidence")
    sparse_chunk = _chunk(session, "keyword evidence")
    db = _FakeDB(
        [_row(dense_chunk, score_key="similarity", score=0.9)],
        [_row(sparse_chunk, score_key="rank", score=0.5)],
    )
    search = HybridSearch(dense_backend=_Backend(error=RuntimeError("index corrupt")))

    results = await search.search(
        session, [0.1] * 4, "evidence", db, top_k=5, concurrent=True, embedding_model="m"
    )

    ids = {result.chunk.id for result in results}
    assert dense_chunk.id in ids
    assert sparse_chunk.id in ids
    assert not results[0].retrieval_degraded


@pytest.mark.asyncio
async def test_rrf_fuses_turbovec_and_fts_rankings() -> None:
    session = uuid.uuid4()
    a = _chunk(session, "alpha")
    b = _chunk(session, "beta")
    c = _chunk(session, "gamma")
    db = _FakeDB(
        [_row(a, score_key="similarity", score=0.9), _row(b, score_key="similarity", score=0.8)],
        [_row(b, score_key="rank", score=0.7), _row(c, score_key="rank", score=0.6)],
    )
    backend = _Backend(rows=[(a, 0.9), (b, 0.8)])
    search = HybridSearch(dense_backend=backend, dense_weight=1.0, keyword_weight=1.0)

    results = await search.search(session, [0.1] * 4, "beta", db, top_k=5)

    assert [result.chunk.id for result in results] == [b.id, a.id, c.id]
    assert results[0].dense_score and results[0].sparse_score


@pytest.mark.asyncio
async def test_empty_backend_scope_is_empty_not_an_error() -> None:
    session = uuid.uuid4()
    db = _FakeDB([], [])
    search = HybridSearch(dense_backend=_Backend(rows=[]))
    assert await search.search(session, [0.1] * 4, "nothing", db, top_k=5) == []


@pytest.mark.asyncio
async def test_index_failure_never_fails_the_postgres_path() -> None:
    from machina.rag.pipeline import RAGConfig, RAGPipeline

    class FailingBackend:
        name = "turbovec"

        async def index_chunks(self, *_args, **_kwargs):
            raise RuntimeError("cache write failed")

        async def remove_source(self, **_kwargs):
            raise RuntimeError("cache write failed")

    rag = RAGPipeline(config=RAGConfig(enable_embeddings=False))
    rag._vector_backend = FailingBackend()
    # The helper swallows/audits cache failures: the canonical insert already
    # committed and callers must never see an index error.
    await rag._update_vector_index(
        [], session_id=uuid.uuid4(), document_source="doc.md", embedding_model="m"
    )


def test_pipeline_defaults_to_pgvector() -> None:
    from machina.rag.pipeline import RAGConfig, RAGPipeline

    rag = RAGPipeline(config=RAGConfig(enable_embeddings=False))
    assert rag._vector_backend is None
    assert rag._search._dense_backend is None


# ── Real PostgreSQL end-to-end (skipped without the disposable harness) ─────


class _HashEmbedder:
    """Deterministic local embedding: signed feature hashing over tokens."""

    model_name = "hash-test-1536"

    def __init__(self, dimension: int = 1536) -> None:
        self.dimension = dimension

    def _embed_sync(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = text.lower().split()
        for token in tokens:
            digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm:
            vector = [value / norm for value in vector]
        return vector

    async def embed(self, text: str) -> list[float]:
        return self._embed_sync(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_sync(text) for text in texts]


@pytest.mark.asyncio
async def test_turbovec_end_to_end_and_canonical_delete(
    disposable_postgres, monkeypatch, tmp_path: Path
) -> None:
    pytest.importorskip("turbovec")
    from machina.rag import pipeline
    from machina.rag.loaders import Document

    database = disposable_postgres
    monkeypatch.setattr(pipeline, "db", database)
    from machina.core import session

    monkeypatch.setattr(session, "db", database)
    current = await session.session_manager.create()

    index_path = tmp_path / "tv"
    config = pipeline.RAGConfig(
        chunk_size=80,
        chunk_overlap=0,
        top_k=4,
        retrieval_top_k=20,
        enable_embeddings=True,
        enable_reranking=False,
        vector_backend="turbovec",
        turbovec_path=str(index_path),
        turbovec_bit_width=4,
    )
    rag = pipeline.RAGPipeline(embedder=_HashEmbedder(), config=config)
    alpha = Document(
        source="alpha.md",
        doc_type="markdown",
        content="# Alpha\n\nZephyrlatch telemetry confirms the orbital daemon heartbeat is stable. "
        * 4,
    )
    beta = Document(
        source="beta.md",
        doc_type="markdown",
        content="# Beta\n\nMarigold protocol documentation covers the ledger reconciliation steps. "
        * 4,
    )
    alpha_chunks = await rag.index_document(alpha, current.id)
    beta_chunks = await rag.index_document(beta, current.id)
    assert rag._vector_backend is not None
    assert rag._vector_backend.metadata()["chunk_count"] == str(
        len(alpha_chunks) + len(beta_chunks)
    )

    hits = await rag.search("zephyrlatch orbital heartbeat", current.id, top_k=4, rerank=False)
    assert hits
    assert any("Zephyrlatch" in hit.chunk.payload["text"] for hit in hits[:2])
    assert all(hit.retrieval_mode == "hybrid" for hit in hits)

    # Canonical delete wins over a stale index entry: the search allowlist is
    # derived from PostgreSQL, and the stale id is never returned.
    await database.execute(
        "DELETE FROM context_chunks WHERE session_id = $1 AND document_source = $2",
        current.id,
        "alpha.md",
    )
    rag._invalidate_search_cache(current.id)
    after = await rag.search("zephyrlatch orbital heartbeat", current.id, top_k=4, rerank=False)
    assert all(
        "Zephyrlatch" not in hit.chunk.payload["text"]
        for hit in after
    )

    # Truncating the cache forces the pgvector fallback instead of emptiness.
    rag._vector_backend.store.close()
    (index_path / "index.tvim").write_bytes(b"corrupt")
    fresh = pipeline.RAGPipeline(embedder=_HashEmbedder(), config=config)
    fallback = await fresh.search("marigold ledger reconciliation", current.id, top_k=4, rerank=False)
    assert fallback
    assert any("Marigold" in hit.chunk.payload["text"] for hit in fallback)


@pytest.mark.asyncio
async def test_branch_comparison_fts_pgvector_turbovec(
    disposable_postgres, monkeypatch, tmp_path: Path
) -> None:
    pytest.importorskip("turbovec")
    from machina.rag import pipeline
    from machina.rag.loaders import Document

    database = disposable_postgres
    monkeypatch.setattr(pipeline, "db", database)
    from machina.core import session

    monkeypatch.setattr(session, "db", database)
    current = await session.session_manager.create()
    embedder = _HashEmbedder()
    common = dict(
        chunk_size=90,
        chunk_overlap=0,
        top_k=4,
        retrieval_top_k=20,
        enable_embeddings=True,
        enable_reranking=False,
    )
    turbo = pipeline.RAGPipeline(
        embedder=embedder,
        config=pipeline.RAGConfig(
            **common,
            vector_backend="turbovec",
            turbovec_path=str(tmp_path / "tv"),
        ),
    )
    await turbo.index_document(
        Document(
            source="z.md",
            doc_type="text",
            content="Zephyrlatch orbital daemon heartbeat telemetry remains stable. " * 8,
        ),
        current.id,
    )
    pgvec = pipeline.RAGPipeline(
        embedder=embedder, config=pipeline.RAGConfig(**common, vector_backend="pgvector")
    )

    fts = await turbo._search.search_text(current.id, "zephyrlatch", database, top_k=4)
    assert any("Zephyrlatch" in hit.chunk.payload["text"] for hit in fts)

    query = "zephyrlatch orbital heartbeat telemetry"
    embedding = await embedder.embed(query)
    dense_pg = await pgvec._search.search_dense(
        current.id, embedding, database, top_k=4, embedding_model=embedder.model_name
    )
    dense_tv = await turbo._search.search_dense(
        current.id, embedding, database, top_k=4, embedding_model=embedder.model_name
    )
    assert dense_pg and dense_tv
    assert "Zephyrlatch" in dense_pg[0].chunk.payload["text"]
    assert "Zephyrlatch" in dense_tv[0].chunk.payload["text"]

    hybrid_tv = await turbo.search(query, current.id, top_k=4, rerank=False)
    hybrid_pg = await pgvec.search(query, current.id, top_k=4, rerank=False)
    assert "Zephyrlatch" in hybrid_tv[0].chunk.payload["text"]
    assert "Zephyrlatch" in hybrid_pg[0].chunk.payload["text"]
    assert hybrid_tv[0].retrieval_mode == "hybrid"


@pytest.mark.asyncio
async def test_turbovec_rebuild_from_postgres(disposable_postgres, monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("turbovec")
    from machina.rag import pipeline
    from machina.rag.loaders import Document

    database = disposable_postgres
    monkeypatch.setattr(pipeline, "db", database)
    from machina.core import session

    monkeypatch.setattr(session, "db", database)
    current = await session.session_manager.create()
    config = pipeline.RAGConfig(
        chunk_size=100,
        chunk_overlap=0,
        enable_embeddings=True,
        enable_reranking=False,
        vector_backend="turbovec",
        turbovec_path=str(tmp_path / "tv"),
    )
    rag = pipeline.RAGPipeline(embedder=_HashEmbedder(), config=config)
    await rag.index_document(
        Document(source="r.md", doc_type="text", content="Rebuild evidence " * 30),
        current.id,
    )
    backend = rag._vector_backend
    assert backend is not None
    backend.store.close()
    (tmp_path / "tv" / "index.tvim").unlink()
    count = await backend.rebuild_from_db(database, embedding_model=_HashEmbedder.model_name)
    assert count > 0
    assert int(backend.metadata()["chunk_count"]) == count
    hits = await rag.search("rebuild evidence", current.id, top_k=4, rerank=False)
    assert hits
