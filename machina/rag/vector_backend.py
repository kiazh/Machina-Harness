"""Deterministic dense-vector backend selection.

PostgreSQL remains canonical. This module only chooses which implementation
generates dense candidates:

- ``pgvector``: in-database HNSW/index scan (multi-writer, recall-friendly).
- ``turbovec``: local 2/4-bit TurboQuant cache (smaller, faster, lossy).

``rag_vector_backend=auto`` is intentionally policy-driven, not query-time
random: a local single-writer profile prefers the compact cache when the
optional dependency is present; a server profile keeps pgvector. Explicit
values always win. Compact storage requires turbovec; otherwise the pipeline
falls back to PostgreSQL storage rather than silently writing NULL vectors
with no dense index.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "VectorBackendDecision",
    "resolve_vector_backend",
    "resolve_vector_storage",
    "vector_backend_status",
]


@dataclass(frozen=True)
class VectorBackendDecision:
    backend: str
    reason: str
    configured: str
    profile: str
    storage: str
    available: bool


def _turbovec_available() -> bool:
    try:
        from machina.rag.turbovec_index import turbovec_available

        return bool(turbovec_available())
    except Exception:
        return False


def resolve_vector_backend(
    *,
    configured: str = "auto",
    profile: str = "local",
    storage: str = "postgres",
    available: bool | None = None,
    embeddings_enabled: bool = True,
) -> VectorBackendDecision:
    """Resolve the dense backend from config and runtime availability."""
    configured = (configured or "auto").strip().lower()
    profile = (profile or "local").strip().lower()
    storage = (storage or "postgres").strip().lower()
    installed = _turbovec_available() if available is None else bool(available)

    if configured == "pgvector":
        return VectorBackendDecision(
            "pgvector", "explicit pgvector", configured, profile, storage, installed
        )
    if configured == "turbovec":
        if installed:
            return VectorBackendDecision(
                "turbovec", "explicit turbovec", configured, profile, storage, installed
            )
        return VectorBackendDecision(
            "pgvector",
            "explicit turbovec unavailable; pgvector fallback",
            configured,
            profile,
            storage,
            installed,
        )
    if configured != "auto":
        return VectorBackendDecision(
            "pgvector",
            f"unknown backend {configured!r}; pgvector fallback",
            configured,
            profile,
            storage,
            installed,
        )
    if not embeddings_enabled:
        return VectorBackendDecision(
            "pgvector", "dense retrieval disabled", configured, profile, storage, installed
        )
    if storage == "compact":
        if installed:
            return VectorBackendDecision(
                "turbovec",
                "compact storage requires turbovec",
                configured,
                profile,
                storage,
                installed,
            )
        return VectorBackendDecision(
            "pgvector",
            "compact storage requested but turbovec unavailable",
            configured,
            profile,
            storage,
            installed,
        )
    if profile == "server":
        return VectorBackendDecision(
            "pgvector",
            "server profile keeps canonical pgvector",
            configured,
            profile,
            storage,
            installed,
        )
    if installed:
        return VectorBackendDecision(
            "turbovec",
            "local profile prefers the compact cache",
            configured,
            profile,
            storage,
            installed,
        )
    return VectorBackendDecision(
        "pgvector", "turbovec unavailable", configured, profile, storage, installed
    )


def resolve_vector_storage(
    *,
    storage: str = "postgres",
    backend: str = "pgvector",
) -> tuple[str, str | None]:
    """Return ``(effective_storage, fallback_reason)``.

    Compact storage is only valid when turbovec is the resolved backend.
    """
    storage = (storage or "postgres").strip().lower()
    if storage != "compact":
        return "postgres", None
    if backend == "turbovec":
        return "compact", None
    return "postgres", "compact storage requires turbovec; PostgreSQL storage kept"


def _embeddings_enabled(config) -> bool:
    try:
        from machina.rag.embedder import resolve_embedding_settings

        return resolve_embedding_settings().kind != "none"
    except Exception:
        return str(config.get("embedding_backend") or "off").lower() != "off"


def vector_backend_status(*, config=None) -> dict[str, object]:
    """Resolved backend/storage facts for the storage report and self-model."""
    if config is None:
        from machina.core.config import config as config

    configured = str(config.get("rag_vector_backend") or "auto")
    profile = str(config.get("rag_vector_profile") or "local")
    storage_config = str(config.get("rag_vector_storage") or "postgres")
    embeddings_enabled = _embeddings_enabled(config)
    decision = resolve_vector_backend(
        configured=configured,
        profile=profile,
        storage=storage_config,
        embeddings_enabled=embeddings_enabled,
    )
    storage, fallback = resolve_vector_storage(storage=storage_config, backend=decision.backend)
    available = _turbovec_available()
    return {
        "configured_backend": configured,
        "resolved_backend": decision.backend,
        "reason": decision.reason,
        "profile": profile,
        "configured_storage": storage_config,
        "resolved_storage": storage,
        "storage_fallback": fallback,
        "turbovec_available": available,
        "turbovec_path": str(config.get("rag_turbovec_path") or ""),
        "bit_width": int(config.get("rag_turbovec_bit_width") or 4),
        "embeddings_enabled": embeddings_enabled,
    }
