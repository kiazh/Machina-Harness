"""Age-based retention for operational tables.

The durable transcript and archive are the product's memory and are never
pruned automatically. Operational evidence (audit rows, usage ledger,
expired artifacts) otherwise grows without bound; operators can bound it
with ``*_retention_days``. ``0`` disables a pruner and keeps rows forever.
"""

from __future__ import annotations

from typing import Any

from machina.core.config import config as default_config
from machina.db.lazy import LazyDb
from machina.observability.diagnostics import record_failure

db = LazyDb()

__all__ = ["prune_expired"]

_CONTEXT_BATCH = 1000
_CONTEXT_MAX_BATCHES = 20
_PRESERVED_CONTEXT_TYPES = ("compression_summary", "document")


async def _prune_context_table(table: str, column: str, days: int) -> int:
    """Delete cold transcript/archive rows in bounded batches.

    ``compression_summary`` and ``document`` rows are product/recovery state
    and survive. A legacy archive row without a chunk type is also kept.
    """
    from machina.db.connection import parse_command_count

    deleted = 0
    sql = (
        f"DELETE FROM {table} WHERE id IN ("  # nosec B608 - fixed identifiers
        f"SELECT id FROM {table} "
        f"WHERE {column} IS NOT NULL "
        f"AND {column} < now() - ($1 * interval '1 day') "
        "AND chunk_type IS NOT NULL "
        "AND chunk_type NOT IN ('compression_summary', 'document') "
        f"LIMIT {_CONTEXT_BATCH})"
    )
    for _ in range(_CONTEXT_MAX_BATCHES):
        count = parse_command_count(await db.execute(sql, days))
        deleted += count
        if count < _CONTEXT_BATCH:
            break
    return deleted


async def prune_expired(*, config: Any | None = None) -> dict[str, int]:
    """Delete operational rows older than their configured retention.

    Returns ``{table: deleted_count}``. A missing database is a no-op; each
    pruner fails independently so one bad statement cannot block the others.
    """
    settings = config or default_config
    if not getattr(db, "connected", False):
        return {}
    plan: tuple[tuple[str, str, str], ...] = (
        ("audit_events", "created_at", "audit_retention_days"),
        ("llm_usage", "created_at", "usage_retention_days"),
        ("optimization_shadow_events", "created_at", "optimization_shadow_retention_days"),
        ("tool_artifacts", "expires_at", "artifact_retention_days"),
    )
    removed: dict[str, int] = {}
    for table, column, key in plan:
        try:
            days = int(settings.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if days <= 0:
            continue
        condition = f"{column} IS NOT NULL AND {column} < now() - ($1 * interval '1 day')"
        try:
            from machina.db.connection import parse_command_count

            result = await db.execute(
                f"DELETE FROM {table} WHERE {condition}",  # nosec B608 - fixed identifiers/bound value
                days,
            )
            removed[table] = parse_command_count(result)
        except Exception as error:
            record_failure(f"retention.{table}", error)
    for table, key, column in (
        ("context_chunks", "context_retention_days", "created_at"),
        ("context_archive", "context_archive_retention_days", "archived_at"),
    ):
        try:
            days = int(settings.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if days <= 0:
            continue
        try:
            removed[table] = await _prune_context_table(table, column, days)
        except Exception as error:
            record_failure(f"retention.{table}", error)
    try:
        days = int(settings.get("session_retention_days") or 0)
    except (TypeError, ValueError):
        days = 0
    if days > 0:
        try:
            from machina.core.session import session_manager

            rows = await db.fetch(
                """
                SELECT id FROM sessions
                WHERE claim_owner IS NULL
                  AND last_activity < now() - ($1 * interval '1 day')
                """,
                days,
            )
            deleted = 0
            for row in rows:
                if await session_manager.delete(row["id"]):
                    deleted += 1
            removed["sessions"] = deleted
        except Exception as error:
            record_failure("retention.sessions", error)
    return removed
