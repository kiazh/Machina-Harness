"""Regression tests for 2026-11-29 DB audit P1 schema fixes.

Covers:
- schema drift columns present after init/runtime migration
- hot-path indexes present
- initialize_runtime_schema() is idempotent (second boot no-op)
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio


async def _columns(db, table: str) -> set[str]:
    rows = await db.fetch(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = $1
        """,
        table,
    )
    return {r["column_name"] for r in rows}


async def _indexes(db, table: str) -> set[str]:
    rows = await db.fetch(
        """
        SELECT indexname
        FROM pg_indexes
        WHERE schemaname = current_schema() AND tablename = $1
        """,
        table,
    )
    return {r["indexname"] for r in rows}


async def _runtime_version(db) -> str | None:
    return await db.fetchval("SELECT value FROM schema_meta WHERE key = 'runtime_schema_version'")


async def test_audit_drift_columns_and_indexes(disposable_postgres):
    db = disposable_postgres

    archive = await _columns(db, "context_archive")
    assert "original_event_seq" in archive
    assert "original_order_known" in archive

    shadow = await _columns(db, "optimization_shadow_events")
    assert "estimated_savings_usd" in shadow

    cache = await _columns(db, "semantic_cache_entries")
    assert "authority_fingerprint" in cache
    assert "input_revision" in cache
    assert "mode" in cache

    session_indexes = await _indexes(db, "sessions")
    assert "idx_sessions_title_fts" in session_indexes

    resident_indexes = await _indexes(db, "resident_events")
    assert "idx_resident_events_recent" in resident_indexes

    cache_indexes = await _indexes(db, "semantic_cache_entries")
    assert "idx_semantic_cache_workspace_created" in cache_indexes
    usage_indexes = await _indexes(db, "llm_usage")
    assert "idx_llm_usage_status_created" in usage_indexes
    assert "idx_llm_usage_reserved_created" in usage_indexes
    archive_indexes = await _indexes(db, "context_archive")
    assert "idx_context_archive_session_chunk" in archive_indexes


async def test_initialize_runtime_schema_second_boot_is_noop(disposable_postgres):
    db = disposable_postgres

    v1 = await _runtime_version(db)
    assert v1 is not None

    # Second boot should be a no-op: same version, no error, schema intact.
    await db.initialize_runtime_schema()
    v2 = await _runtime_version(db)
    assert v2 == v1

    # A third call also no-ops (idempotent across repeated boots).
    await db.initialize_runtime_schema()
    v3 = await _runtime_version(db)
    assert v3 == v1

    # Columns/indexes still present after repeated no-op boots.
    cache = await _columns(db, "semantic_cache_entries")
    assert {"authority_fingerprint", "input_revision", "mode"}.issubset(cache)
    assert "idx_semantic_cache_workspace_created" in await _indexes(db, "semantic_cache_entries")
    assert "idx_sessions_title_fts" in await _indexes(db, "sessions")
    assert "idx_resident_events_recent" in await _indexes(db, "resident_events")


async def test_runtime_schema_restores_fresh_only_columns_and_tables(disposable_postgres):
    """An existing install must receive columns/tables that live only in schema.sql."""
    db = disposable_postgres

    await db.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS is_fork")
    await db.execute("DROP TABLE IF EXISTS learning_reviews CASCADE")
    await db.execute("DELETE FROM schema_meta WHERE key = 'runtime_schema_version'")

    await db.initialize_runtime_schema()

    assert "is_fork" in await _columns(db, "sessions")
    assert await db.fetchval("SELECT to_regclass('learning_reviews')") is not None


async def test_runtime_schema_upgrades_old_db_without_drift_columns(disposable_postgres):
    """Simulate an old DB missing drift columns, then run runtime upgrade."""
    db = disposable_postgres

    # Drop the columns to simulate pre-fix schema (test DB is disposable).
    await db.execute(
        "ALTER TABLE semantic_cache_entries DROP COLUMN IF EXISTS authority_fingerprint"
    )
    await db.execute("ALTER TABLE semantic_cache_entries DROP COLUMN IF EXISTS input_revision")
    await db.execute("ALTER TABLE semantic_cache_entries DROP COLUMN IF EXISTS mode")
    await db.execute(
        "ALTER TABLE optimization_shadow_events DROP COLUMN IF EXISTS estimated_savings_usd"
    )
    await db.execute("DROP INDEX IF EXISTS idx_sessions_title_fts")
    await db.execute("DROP INDEX IF EXISTS idx_resident_events_recent")
    await db.execute("DROP INDEX IF EXISTS idx_semantic_cache_workspace_created")

    # Force runtime migration to run by clearing the version marker.
    await db.execute("DELETE FROM schema_meta WHERE key = 'runtime_schema_version'")
    await db.initialize_runtime_schema()

    cache = await _columns(db, "semantic_cache_entries")
    assert {"authority_fingerprint", "input_revision", "mode"}.issubset(cache)
    shadow = await _columns(db, "optimization_shadow_events")
    assert "estimated_savings_usd" in shadow
    assert "idx_sessions_title_fts" in await _indexes(db, "sessions")
    assert "idx_resident_events_recent" in await _indexes(db, "resident_events")
    assert "idx_semantic_cache_workspace_created" in await _indexes(db, "semantic_cache_entries")


async def test_runtime_schema_adds_plan_task_goal_id_on_existing_database(disposable_postgres):
    """Old installs predate plan_tasks.goal_id; migration must add it before indexing."""
    db = disposable_postgres

    await db.execute("DROP INDEX IF EXISTS idx_plan_tasks_goal")
    await db.execute("ALTER TABLE plan_tasks DROP COLUMN IF EXISTS goal_id")
    await db.execute("DELETE FROM schema_meta WHERE key = 'runtime_schema_version'")

    await db.initialize_runtime_schema()

    assert "goal_id" in await _columns(db, "plan_tasks")
    assert "idx_plan_tasks_goal" in await _indexes(db, "plan_tasks")
