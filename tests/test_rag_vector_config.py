"""Config contract for the optional RAG vector backend."""

from __future__ import annotations

import pytest

from machina.core.config import DEFAULTS, validate_value
from machina.rag.pipeline import RAGConfig, _default_rag_config


def test_defaults_use_dynamic_backend_policy() -> None:
    assert DEFAULTS["rag_vector_backend"] == "auto"
    assert DEFAULTS["rag_vector_profile"] == "local"
    assert DEFAULTS["rag_vector_storage"] == "postgres"
    assert DEFAULTS["rag_turbovec_path"] == ""
    assert DEFAULTS["rag_turbovec_bit_width"] == 4
    config = RAGConfig()
    assert config.vector_backend == "auto"
    assert config.vector_profile == "local"
    assert config.vector_storage == "postgres"
    assert config.turbovec_bit_width == 4


def test_backend_enum_is_validated() -> None:
    assert validate_value("rag_vector_backend", "TURBOVEC") == "turbovec"
    assert validate_value("rag_vector_backend", " pgvector ") == "pgvector"
    assert validate_value("rag_vector_backend", "auto") == "auto"
    assert validate_value("rag_vector_profile", "SERVER") == "server"
    assert validate_value("rag_vector_storage", "compact") == "compact"
    with pytest.raises(ValueError, match="auto\\|pgvector\\|turbovec"):
        validate_value("rag_vector_backend", "hnsw")


def test_auto_backend_policy_is_deterministic() -> None:
    from machina.rag.vector_backend import resolve_vector_backend, resolve_vector_storage

    local = resolve_vector_backend(
        configured="auto", profile="local", available=True, embeddings_enabled=True
    )
    assert local.backend == "turbovec"
    server = resolve_vector_backend(
        configured="auto", profile="server", available=True, embeddings_enabled=True
    )
    assert server.backend == "pgvector"
    missing = resolve_vector_backend(
        configured="auto", profile="local", available=False, embeddings_enabled=True
    )
    assert missing.backend == "pgvector"
    compact = resolve_vector_backend(
        configured="auto", profile="server", storage="compact", available=True
    )
    assert compact.backend == "turbovec"
    assert resolve_vector_storage(storage="compact", backend="turbovec") == ("compact", None)
    assert resolve_vector_storage(storage="compact", backend="pgvector")[0] == "postgres"


def test_bit_width_validation() -> None:
    assert validate_value("rag_turbovec_bit_width", "2") == 2
    assert validate_value("rag_turbovec_bit_width", 4) == 4
    with pytest.raises(ValueError, match="2 or 4"):
        validate_value("rag_turbovec_bit_width", 3)


def test_default_rag_config_reads_process_settings(monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_RAG_VECTOR_BACKEND", "turbovec")
    monkeypatch.setenv("MACHINA_RAG_TURBOVEC_PATH", "/tmp/machina-turbovec-test")
    monkeypatch.setenv("MACHINA_RAG_TURBOVEC_BIT_WIDTH", "2")
    config = _default_rag_config()
    assert config.vector_backend == "turbovec"
    assert config.turbovec_path == "/tmp/machina-turbovec-test"
    assert config.turbovec_bit_width == 2


def test_pipeline_identity_includes_backend(monkeypatch) -> None:
    from machina.rag import vector_backend
    from machina.tools import rag as rag_tools

    monkeypatch.setattr(vector_backend, "_turbovec_available", lambda: True)
    monkeypatch.setenv("MACHINA_RAG_VECTOR_BACKEND", "turbovec")
    monkeypatch.setenv("MACHINA_RAG_TURBOVEC_BIT_WIDTH", "2")
    identity = rag_tools._current_vector_backend_identity()
    assert identity[0] == "turbovec"
    assert identity[2] == 2


def test_build_backend_degrades_when_extra_missing(monkeypatch) -> None:
    from machina.rag import turbovec_index

    monkeypatch.setattr(turbovec_index, "turbovec_available", lambda: False)
    assert turbovec_index.build_turbovec_backend() is None


def test_index_path_defaults_under_machina_home(monkeypatch, tmp_path) -> None:
    from machina.rag.turbovec_index import resolve_index_path

    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    assert resolve_index_path() == tmp_path / "rag" / "turbovec"
    assert resolve_index_path(str(tmp_path / "custom")) == tmp_path / "custom"
