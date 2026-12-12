"""Dynamic vector backend selection and storage helpers."""

from __future__ import annotations

import msgpack

from machina.core.storage import _decode_model, _pretty_bytes
from machina.rag.pipeline import RAGConfig, RAGPipeline


def _pipeline(monkeypatch, *, profile="local", storage="postgres", backend="auto", built=None):
    import machina.rag.turbovec_index as turbovec
    from machina.rag import vector_backend

    monkeypatch.setattr(vector_backend, "_turbovec_available", lambda: True)
    monkeypatch.setattr(turbovec, "build_turbovec_backend", lambda *args, **kwargs: built)
    return RAGPipeline(
        embedder=object(),
        config=RAGConfig(
            vector_backend=backend,
            vector_profile=profile,
            vector_storage=storage,
            enable_reranking=False,
        ),
    )


def test_local_auto_selects_turbovec(monkeypatch) -> None:
    sentinel = object()
    pipeline = _pipeline(monkeypatch, built=sentinel)
    assert pipeline._resolved_vector_backend == "turbovec"
    assert pipeline._vector_backend is sentinel
    assert pipeline._vector_storage == "postgres"


def test_server_auto_stays_pgvector(monkeypatch) -> None:
    pipeline = _pipeline(monkeypatch, profile="server", built=object())
    assert pipeline._resolved_vector_backend == "pgvector"
    assert pipeline._vector_backend is None


def test_compact_selects_turbovec_and_disables_pgvector_fallback(monkeypatch) -> None:
    sentinel = object()
    pipeline = _pipeline(monkeypatch, storage="compact", built=sentinel)
    assert pipeline._resolved_vector_backend == "turbovec"
    assert pipeline._vector_storage == "compact"
    assert pipeline._search._dense_fallback is False


def test_compact_without_turbovec_falls_back_to_postgres(monkeypatch) -> None:
    pipeline = _pipeline(monkeypatch, storage="compact", built=None)
    assert pipeline._resolved_vector_backend == "pgvector"
    assert pipeline._vector_storage == "postgres"
    assert pipeline._search._dense_fallback is True


def test_storage_helpers() -> None:
    assert _pretty_bytes(0) == "0.0 B"
    assert _pretty_bytes(1536).endswith("KB")
    assert _pretty_bytes(3 * 1024**3) == "3.0 GB"
    payload = msgpack.packb(
        {"text": "x", "metadata": {"embedding_model": "local-model"}}, use_bin_type=True
    )
    assert _decode_model(payload) == "local-model"
    assert _decode_model(None) == ""
    assert _decode_model(b"not-msgpack") == ""
