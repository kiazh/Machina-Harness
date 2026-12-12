"""Storage accounting and optional dense-vector compaction.

PostgreSQL is canonical. This module measures what actually grows, and it can
move float32 dense vectors out of PostgreSQL into the local turbovec cache
(``rag_vector_storage=compact``). Text, metadata, ACLs, retention, FTS, and
transactions never leave PostgreSQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from machina.core.config import config
from machina.db.connection import db
from machina.rag.vector_backend import vector_backend_status

__all__ = ["compact_vectors", "prune_storage", "rebuild_vectors", "storage_report"]

_TABLES = (
    "context_chunks",
    "context_archive",
    "tool_artifacts",
    "tool_artifact_chunks",
    "memories",
    "audit_events",
    "llm_usage",
    "semantic_cache_entries",
)
_EMBEDDING_INDEXES = ("idx_context_chunks_embedding", "idx_context_archive_embedding")
_BATCH = 1000
_MAX_BATCHES = 100_000


def _pretty_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _decode_model(payload: bytes | None) -> str:
    if not payload:
        return ""
    try:
        import msgpack

        data = msgpack.unpackb(payload, raw=False)
        metadata = data.get("metadata") or {}
        return str(metadata.get("embedding_model") or "")
    except Exception:
        return ""


async def _table_rows() -> list[dict[str, Any]]:
    rows = await db.fetch(
        """SELECT c.relname,
                  pg_total_relation_size(c.oid) AS total_bytes,
                  pg_relation_size(c.oid) AS heap_bytes,
                  pg_indexes_size(c.oid) AS index_bytes,
                  COALESCE(s.n_live_tup, 0) AS live_rows,
                  COALESCE(s.n_dead_tup, 0) AS dead_rows
           FROM pg_class c
           LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
           WHERE c.relname = ANY($1::text[])""",
        list(_TABLES),
    )
    by_name = {row["relname"]: dict(row) for row in rows}
    return [
        {
            "table": name,
            "total_bytes": int(by_name.get(name, {}).get("total_bytes") or 0),
            "total": _pretty_bytes(int(by_name.get(name, {}).get("total_bytes") or 0)),
            "heap_bytes": int(by_name.get(name, {}).get("heap_bytes") or 0),
            "index_bytes": int(by_name.get(name, {}).get("index_bytes") or 0),
            "live_rows": int(by_name.get(name, {}).get("live_rows") or 0),
            "dead_rows": int(by_name.get(name, {}).get("dead_rows") or 0),
        }
        for name in _TABLES
    ]


async def _vector_stats(table: str) -> dict[str, Any]:
    row = await db.fetchrow(
        f"""SELECT count(*) AS rows,
                   count(embedding) AS embedded,
                   COALESCE(sum(pg_column_size(embedding)), 0) AS embedding_bytes,
                   COALESCE(sum(pg_column_size(payload_msgpack)), 0) AS payload_bytes
            FROM {table}"""  # nosec B608 - fixed table name from the caller
    )
    if row is None:
        return {"rows": 0, "embedded": 0, "embedding_bytes": 0, "payload_bytes": 0}
    return {
        "rows": int(row["rows"] or 0),
        "embedded": int(row["embedded"] or 0),
        "embedding_bytes": int(row["embedding_bytes"] or 0),
        "payload_bytes": int(row["payload_bytes"] or 0),
    }


async def _index_stats() -> list[dict[str, Any]]:
    rows = await db.fetch(
        """SELECT indexname, pg_relation_size(indexname::regclass) AS bytes
           FROM pg_indexes
           WHERE indexname = ANY($1::text[])""",
        list(_EMBEDDING_INDEXES),
    )
    return [
        {
            "index": row["indexname"],
            "bytes": int(row["bytes"] or 0),
            "size": _pretty_bytes(int(row["bytes"] or 0)),
        }
        for row in rows
    ]


async def storage_report() -> dict[str, Any]:
    """Measure tables, dense-vector storage, retention, and backend policy."""
    if not getattr(db, "connected", False):
        return {"database": "unavailable", "backend": vector_backend_status()}
    tables = await _table_rows()
    chunks = await _vector_stats("context_chunks")
    archive = await _vector_stats("context_archive")
    indexes = await _index_stats()
    home = Path(str(config.get("machina_home") or "~")).expanduser()
    try:
        disk = shutil.disk_usage(home)
        disk_free = int(disk.free)
    except Exception:
        disk_free = 0
    settings = {
        "rag_vector_backend": config.get("rag_vector_backend"),
        "rag_vector_profile": config.get("rag_vector_profile"),
        "rag_vector_storage": config.get("rag_vector_storage"),
        "embedding_backend": config.get("embedding_backend"),
        "context_retention_days": int(config.get("context_retention_days") or 0),
        "context_archive_retention_days": int(config.get("context_archive_retention_days") or 0),
        "artifact_retention_days": int(config.get("artifact_retention_days") or 0),
        "session_retention_days": int(config.get("session_retention_days") or 0),
    }
    recommendations: list[str] = []
    total_embedding_bytes = chunks["embedding_bytes"] + archive["embedding_bytes"]
    if total_embedding_bytes > 512 * 1024 * 1024 and settings["rag_vector_storage"] != "compact":
        recommendations.append(
            "Dense vectors exceed 512 MB: set rag_vector_storage=compact and run "
            "`machina storage compact --model <embedding-model>`."
        )
    if chunks["rows"] > 100_000 and settings["context_retention_days"] == 0:
        recommendations.append(
            "Context has >100k rows and context_retention_days=0: set a retention "
            "window or archive cold sessions."
        )
    dead = sum(row["dead_rows"] for row in tables)
    if dead:
        recommendations.append(f"{dead:,} dead tuples: run VACUUM (or storage compact --vacuum).")
    if disk_free and disk_free < 5 * 1024**3:
        recommendations.append("Less than 5 GB free on the Machina home volume.")
    return {
        "database": "connected",
        "tables": tables,
        "context_chunks": chunks,
        "context_archive": archive,
        "embedding_indexes": indexes,
        "embedding_bytes": total_embedding_bytes,
        "embedding_size": _pretty_bytes(total_embedding_bytes),
        "disk_free_bytes": disk_free,
        "disk_free": _pretty_bytes(disk_free) if disk_free else "unknown",
        "settings": settings,
        "backend": vector_backend_status(),
        "recommendations": recommendations,
    }


async def prune_storage() -> dict[str, int]:
    """Run the configured operational + context/archive retention sweep."""
    from machina.core.retention import prune_expired

    return await prune_expired()


async def _document_embedded_count() -> int:
    row = await db.fetchrow(
        "SELECT count(*) AS n FROM context_chunks "
        "WHERE chunk_type = 'document' AND embedding IS NOT NULL"
    )
    return int(row["n"] if row else 0)


async def _null_document_embeddings() -> int:
    total = 0
    sql = (
        "UPDATE context_chunks SET embedding = NULL "
        "WHERE id IN (SELECT id FROM context_chunks "
        "WHERE chunk_type = 'document' AND embedding IS NOT NULL "
        f"LIMIT {_BATCH})"
    )
    for _ in range(_MAX_BATCHES):
        from machina.db.connection import parse_command_count

        count = parse_command_count(await db.execute(sql))
        total += count
        if count < _BATCH:
            break
    return total


async def _first_embedding_model() -> str:
    row = await db.fetchrow(
        """SELECT payload_msgpack FROM context_chunks
           WHERE chunk_type = 'document' AND embedding IS NOT NULL
           LIMIT 1"""
    )
    return _decode_model(row["payload_msgpack"] if row else None)


async def compact_vectors(
    *,
    model: str = "",
    dimension: int = 1536,
    dry_run: bool = False,
    vacuum: bool = False,
    persist_config: bool = False,
) -> dict[str, Any]:
    """Build turbovec from existing vectors, then drop the pgvector copies."""
    from machina.rag.turbovec_index import build_turbovec_backend

    if not getattr(db, "connected", False):
        return {"ok": False, "error": "database unavailable"}
    before = await storage_report()
    document_embedded = await _document_embedded_count()
    if document_embedded == 0:
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "model": model,
            "rebuilt": 0,
            "nulled": {"context_chunks": 0},
            "note": "no document float32 vectors are stored; nothing to compact",
            "before": before,
        }
    embedding_model = (
        model or await _first_embedding_model() or str(config.get("embedding_model") or "")
    )
    if not embedding_model:
        return {"ok": False, "error": "embedding model is unknown; pass --model"}
    backend = build_turbovec_backend(
        str(config.get("rag_turbovec_path") or ""),
        bit_width=int(config.get("rag_turbovec_bit_width") or 4),
        compact=True,
    )
    if backend is None:
        return {"ok": False, "error": "turbovec is unavailable; install the rag-turbovec extra"}
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "model": embedding_model,
            "before": before,
            "would_rebuild": document_embedded,
            "would_null": document_embedded,
        }
    rebuilt = await backend.rebuild_from_db(
        db, embedding_model=embedding_model, dimension=dimension
    )
    if rebuilt < document_embedded:
        backend.store.close()
        return {
            "ok": False,
            "error": (
                f"indexed {rebuilt} of {document_embedded} document vectors; "
                "refusing to null PostgreSQL data"
            ),
            "rebuilt": rebuilt,
            "before": before,
        }
    chunks_nulled = await _null_document_embeddings()
    # Context archive vectors are retained: turbovec indexes current document
    # chunks only, so nulling archive vectors would lose context-recall dense
    # candidates with no rebuild source in this command.
    other = await db.fetchrow(
        "SELECT count(*) AS n FROM context_chunks "
        "WHERE chunk_type <> 'document' AND embedding IS NOT NULL"
    )
    if int(other["n"] if other else 0) == 0:
        try:
            await db.execute("DROP INDEX IF EXISTS idx_context_chunks_embedding")
        except Exception:
            pass
    vacuumed = False
    if vacuum:
        try:
            await db.execute("VACUUM (FULL, ANALYZE) context_chunks")
            vacuumed = True
        except Exception as error:
            return {
                "ok": False,
                "error": f"vacuum failed: {type(error).__name__}",
                "rebuilt": rebuilt,
                "nulled": {"context_chunks": chunks_nulled},
            }
    config_error = None
    if persist_config:
        try:
            config.set("rag_vector_storage", "compact", persist=True)
            config.set("rag_vector_backend", "auto", persist=True)
        except Exception as error:
            config_error = type(error).__name__
    after = await storage_report()
    backend.store.close()
    return {
        "ok": True,
        "model": embedding_model,
        "rebuilt": rebuilt,
        "nulled": {"context_chunks": chunks_nulled},
        "vacuumed": vacuumed,
        "persisted": persist_config and config_error is None,
        "config_error": config_error,
        "before": before,
        "after": after,
        "next": "rag_vector_storage=compact keeps new writes compact",
    }


async def rebuild_vectors(*, model: str = "", dimension: int = 1536) -> dict[str, Any]:
    """Re-embed canonical document text into a lost/compact turbovec cache."""
    from machina.rag.embedder import build_embedder
    from machina.rag.turbovec_index import build_turbovec_backend

    if not getattr(db, "connected", False):
        return {"ok": False, "error": "database unavailable"}
    backend = build_turbovec_backend(
        str(config.get("rag_turbovec_path") or ""),
        bit_width=int(config.get("rag_turbovec_bit_width") or 4),
        compact=True,
    )
    if backend is None:
        return {"ok": False, "error": "turbovec is unavailable; install the rag-turbovec extra"}
    embedder = build_embedder()
    if embedder is None:
        return {"ok": False, "error": "no embedding backend is configured"}
    try:
        count = await backend.rebuild_from_text(
            db,
            embedder=embedder,
            embedding_model=model or str(config.get("embedding_model") or "unknown"),
            dimension=dimension,
        )
        return {"ok": True, "reembedded": count, "metadata": backend.metadata()}
    finally:
        close = getattr(embedder, "close", None)
        if callable(close):
            await close()
        backend.store.close()


def report_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, default=str)
