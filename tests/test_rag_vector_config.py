"""Config contract for the optional RAG vector backend."""

from __future__ import annotations

import pytest

from machina.core.config import DEFAULTS, validate_value
from machina.rag.pipeline import RAGConfig, _default_rag_config


def test_defaults_keep_pgvector() -> None:
    assert DEFAULTS["rag_vector_backend"] == "pgvector"
    assert DEFAULTS["rag_turbovec_path"] == ""
    assert DEFAULTS["rag_turbovec_bit_width"] == 4
    config = RAGConfig()
    assert config.vector_backend == "pgvector"
    assert config.turbovec_bit_width == 4


def test_backend_enum_is_validated() -> None:
    assert validate_value("rag_vector_backend", "TURBOVEC") == "turbovec"
    assert validate_value("rag_vector_backend", " pgvector ") == "pgvector"
    with pytest.raises(ValueError, match="pgvector\\|turbovec"):
        validate_value("rag_vector_backend", "hnsw")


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
    from machina.tools import rag as rag_tools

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
