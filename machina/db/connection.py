"""PostgreSQL connection pool using asyncpg."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

from machina.core.config import config
from machina.core.exceptions import DatabaseError, ValidationError
from machina.core.metrics import metrics
from machina.db.lazy import parse_command_count  # noqa: F401  (single impl; re-export)

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    """Read an integer pool setting with a typed, actionable failure."""
    raw = os.environ.get(name, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError) as error:
        raise ValidationError(f"{name} must be an integer, got {raw!r}") from error


# HELD-55: additive runtime migration for existing databases. schema.sql never
# runs on an already-initialized database, so this must be applied by
# ``initialize_runtime_schema`` too. Keep in sync with the context_chunks
# section of schema.sql. Idempotent (IF NOT EXISTS / SET DEFAULT).
_CONTEXT_EVENT_ORDER_MIGRATION = """
CREATE SEQUENCE IF NOT EXISTS context_chunks_event_seq;
ALTER TABLE context_chunks ADD COLUMN IF NOT EXISTS event_seq BIGINT;
ALTER TABLE context_chunks ALTER COLUMN event_seq
    SET DEFAULT nextval('context_chunks_event_seq');
ALTER SEQUENCE context_chunks_event_seq OWNED BY context_chunks.event_seq;
CREATE INDEX IF NOT EXISTS idx_context_chunks_session_created_event
    ON context_chunks(session_id, created_at DESC, event_seq DESC NULLS LAST, id DESC);
"""

# Preserve an event's cursor position when even an older CLI/gateway archives
# it. Capture on the server before save-before-delete writers remove the live
# row. The guarded backfill runs once; subsequent starts neither scan nor take
# a DDL/write lock on context_archive. Keep in sync with schema.sql.
_CONTEXT_ARCHIVE_EVENT_ORDER_MIGRATION = """
DO $migration$
DECLARE
    order_columns_added BOOLEAN := false;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = 'context_archive'::regclass
          AND attname = 'original_event_seq' AND NOT attisdropped
    ) THEN
        ALTER TABLE context_archive ADD COLUMN original_event_seq BIGINT;
        order_columns_added := true;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = 'context_archive'::regclass
          AND attname = 'original_order_known' AND NOT attisdropped
    ) THEN
        ALTER TABLE context_archive
            ADD COLUMN original_order_known BOOLEAN NOT NULL DEFAULT false;
        order_columns_added := true;
    END IF;
    IF order_columns_added THEN
        UPDATE context_archive a
        SET original_event_seq = c.event_seq,
            original_created_at = c.created_at,
            original_order_known = true
        FROM context_chunks c
        WHERE c.id = a.chunk_id AND c.session_id = a.session_id
          AND NOT a.original_order_known
          AND (a.original_created_at IS NULL
               OR a.original_created_at IS NOT DISTINCT FROM c.created_at)
          AND (a.original_event_seq IS NULL
               OR a.original_event_seq IS NOT DISTINCT FROM c.event_seq);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgrelid = 'context_archive'::regclass
          AND tgname = 'context_archive_preserve_order' AND NOT tgisinternal
    ) THEN
        CREATE OR REPLACE FUNCTION preserve_context_archive_order()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        DECLARE
            source_order RECORD;
        BEGIN
            IF NOT NEW.original_order_known THEN
                SELECT event_seq, created_at INTO source_order
                FROM context_chunks
                WHERE id = NEW.chunk_id AND session_id = NEW.session_id;
                IF FOUND
                   AND (NEW.original_created_at IS NULL
                        OR NEW.original_created_at IS NOT DISTINCT FROM source_order.created_at)
                   AND (NEW.original_event_seq IS NULL
                        OR NEW.original_event_seq IS NOT DISTINCT FROM source_order.event_seq) THEN
                    NEW.original_event_seq := source_order.event_seq;
                    NEW.original_created_at := source_order.created_at;
                    NEW.original_order_known := true;
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$;
        CREATE TRIGGER context_archive_preserve_order
            BEFORE INSERT ON context_archive
            FOR EACH ROW EXECUTE FUNCTION preserve_context_archive_order();
    END IF;
END;
$migration$;
"""

# H08: additive runtime migration for existing databases. schema.sql never
# runs on an already-initialized database, so this must be applied by
# ``initialize_runtime_schema`` too. Keep in sync with the memories section of
# schema.sql. Idempotent (IF NOT EXISTS); MemoryStore's lazy ensure remains as
# defense-in-depth for databases that skip boot migrations.
_MEMORY_EMBEDDING_SPACE_MIGRATION = """
ALTER TABLE memories ADD COLUMN IF NOT EXISTS embedding_space TEXT;
CREATE INDEX IF NOT EXISTS idx_memories_embedding_space ON memories(embedding_space);
"""

# Runtime migrations are idempotent, but re-reading five SQL files and running
# DDL on every CLI launch is measurable on a laptop. The marker is advanced
# only after the whole transaction commits; bump the version whenever the
# migration set changes.
_RUNTIME_SCHEMA_VERSION = "2026-12-30.resident-learning.1"
_RUNTIME_SCHEMA_FILES = (
    "growth_schema.sql",
    "delegation_schema.sql",
    "image_context_schema.sql",
    "soulspec_schema.sql",
    "resident_schema.sql",
    "resident_threads_schema.sql",
    "plan_schema.sql",
    "connector_receipts_schema.sql",
    "steering_schema.sql",
    "remote_schema.sql",
    "work_receipts_schema.sql",
    "private_resident_schema.sql",
    "control_plane_schema.sql",
)
# Migrations are not request-path queries. asyncpg's ``timeout=None`` means
# "use the pool's command_timeout" (30s), and its NO_TIMEOUT sentinel is not
# accepted by query execution in 0.32, so use an explicit long bound.
_MIGRATION_TIMEOUT_SECONDS = 3600.0

_SCHEMA_META_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
_SCHEMA_META_UPSERT = """
INSERT INTO schema_meta (key, value, updated_at)
VALUES ('runtime_schema_version', $1, now())
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
"""
# Migrations that intentionally are not part of the fresh-install DDL. Both
# the fresh and upgrade paths apply them so a marker written by
# ``initialize_schema`` never skips one.
_RUNTIME_MIGRATIONS = (
    "_CONTEXT_EVENT_ORDER_MIGRATION",
    "_CONTEXT_ARCHIVE_EVENT_ORDER_MIGRATION",
    "_MEMORY_EMBEDDING_SPACE_MIGRATION",
    "_MEMORY_GRAPH_MIGRATION",
    "_USAGE_LEDGER_MIGRATION",
    "_TOOL_ARTIFACTS_MIGRATION",
    "_TOOL_ARTIFACT_CHUNKS_MIGRATION",
    "_OPTIMIZATION_MIGRATION",
    "_AUDIT_HOT_INDEXES_MIGRATION",
)


async def _apply_runtime_migrations(conn: Any) -> None:
    for name in _RUNTIME_SCHEMA_FILES:
        with open(os.path.join(os.path.dirname(__file__), name), encoding="utf-8") as f:
            await conn.execute(f.read(), timeout=_MIGRATION_TIMEOUT_SECONDS)
    for name in _RUNTIME_MIGRATIONS:
        await conn.execute(globals()[name], timeout=_MIGRATION_TIMEOUT_SECONDS)
    await conn.execute(_SCHEMA_META_DDL)
    await conn.execute(_SCHEMA_META_UPSERT, _RUNTIME_SCHEMA_VERSION)


async def _runtime_migration_lock(conn: Any) -> None:
    # Schema/index work is not a request-path query. Neither the advisory
    # lock wait nor a large backfill may inherit the pool's 30s command
    # timeout, or a second process would report the database unavailable
    # while the first is still migrating.
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('machina:runtime_migrations', 0))",
        timeout=_MIGRATION_TIMEOUT_SECONDS,
    )


# Temporal/entity graph. Keep in sync with the memory graph section of
# schema.sql; additive and idempotent for existing installations.
_MEMORY_GRAPH_MIGRATION = """
CREATE TABLE IF NOT EXISTS memory_entities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    normalized_name TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'term',
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS memory_entity_mentions (
    memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_entity_mentions_entity
    ON memory_entity_mentions(entity_id, created_at DESC);
CREATE TABLE IF NOT EXISTS memory_edges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    target_entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    weight FLOAT NOT NULL DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_entity_id, target_entity_id, relation, memory_id),
    CHECK (source_entity_id <> target_entity_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_edges_source
    ON memory_edges(source_entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_edges_target
    ON memory_edges(target_entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_edges_memory ON memory_edges(memory_id);
"""

# Token-efficiency ledger + artifact store (2026-10-16). schema.sql never runs
# on an already-initialized database, so existing installations get the same
# additive DDL here. Keep in sync with the llm_usage / tool_artifacts sections
# of schema.sql. Idempotent (IF NOT EXISTS).
_USAGE_LEDGER_MIGRATION = """
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS requested_model TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT 'agent';
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_read_tokens INT CHECK (cache_read_tokens >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_write_tokens INT CHECK (cache_write_tokens >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS usage_basis TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION CHECK (cost_usd >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS price_version TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS accepted BOOLEAN;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_source TEXT;
"""

_TOOL_ARTIFACTS_MIGRATION = """
CREATE TABLE IF NOT EXISTS tool_artifacts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source_version TEXT,
    status TEXT,
    summary TEXT,
    content TEXT NOT NULL,
    content_bytes INT NOT NULL CHECK (content_bytes >= 0),
    token_estimate INT NOT NULL DEFAULT 0,
    complete BOOLEAN,
    upstream_truncated BOOLEAN,
    stored_truncated BOOLEAN,
    record_count INT CHECK (record_count >= 0),
    content_revision TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ,
    access_count INT NOT NULL DEFAULT 0
);
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS complete BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS upstream_truncated BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS stored_truncated BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS record_count INT CHECK (record_count >= 0);
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS content_revision TEXT;
CREATE INDEX IF NOT EXISTS idx_tool_artifacts_session
    ON tool_artifacts(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tool_artifacts_expiry
    ON tool_artifacts(expires_at) WHERE expires_at IS NOT NULL;
"""

# Structural artifact index (2026-12-12). Additive and idempotent; the
# authoritative original stays in tool_artifacts. Existing artifacts are
# backfilled lazily by ArtifactStore.search_page, so the migration itself
# never scans or rewrites retained content.
_TOOL_ARTIFACT_CHUNKS_MIGRATION = """
CREATE TABLE IF NOT EXISTS tool_artifact_chunks (
    id BIGSERIAL PRIMARY KEY,
    artifact_id UUID NOT NULL REFERENCES tool_artifacts(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL CHECK (chunk_index >= 0),
    char_start INT NOT NULL CHECK (char_start >= 0),
    char_end INT NOT NULL CHECK (char_end >= char_start),
    heading_path TEXT NOT NULL DEFAULT '',
    chunk_kind TEXT NOT NULL DEFAULT 'text',
    content TEXT NOT NULL,
    search_text TEXT NOT NULL,
    token_estimate INT NOT NULL DEFAULT 0 CHECK (token_estimate >= 0),
    search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (artifact_id, chunk_index)
);
ALTER TABLE tool_artifact_chunks
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED;
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_fts
    ON tool_artifact_chunks USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_trgm
    ON tool_artifact_chunks USING GIN (content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_artifact
    ON tool_artifact_chunks(artifact_id, chunk_index);
"""

# Optimization cache + shadow telemetry (2026-10-17). Additive and idempotent;
# schema.sql carries the same DDL for new installations. No prompt/response
# bodies are stored in the shadow table; the semantic cache stores response
# text only after secret screening.
_OPTIMIZATION_MIGRATION = """
CREATE TABLE IF NOT EXISTS semantic_cache_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_fingerprint TEXT NOT NULL,
    session_id UUID,
    agent_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    task_class TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    tool_schema_hash TEXT NOT NULL DEFAULT '',
    workspace_root TEXT NOT NULL DEFAULT '',
    embedding_space TEXT NOT NULL,
    embedding vector(1536) NOT NULL,
    response_content TEXT NOT NULL,
    response_model TEXT NOT NULL,
    finish_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_hit_at TIMESTAMPTZ,
    hit_count INT NOT NULL DEFAULT 0 CHECK (hit_count >= 0),
    UNIQUE (scope_fingerprint, request_hash, embedding_space)
);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_scope_expiry
    ON semantic_cache_entries(scope_fingerprint, expires_at);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_session
    ON semantic_cache_entries(session_id);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_embedding
    ON semantic_cache_entries USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_expiry
    ON semantic_cache_entries(expires_at);
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS workspace_root TEXT NOT NULL DEFAULT '';
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS authority_fingerprint TEXT NOT NULL DEFAULT '';
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS input_revision TEXT NOT NULL DEFAULT '';
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_semantic_cache_workspace_created
    ON semantic_cache_entries(workspace_root, created_at ASC, id);
CREATE TABLE IF NOT EXISTS optimization_shadow_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subsystem TEXT NOT NULL,
    mode TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason_codes TEXT[] NOT NULL DEFAULT '{}',
    session_id UUID,
    agent_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    task_class TEXT NOT NULL DEFAULT '',
    request_hash TEXT NOT NULL DEFAULT '',
    tokens_before INT NOT NULL DEFAULT 0 CHECK (tokens_before >= 0),
    tokens_after INT NOT NULL DEFAULT 0 CHECK (tokens_after >= 0),
    similarity DOUBLE PRECISION,
    latency_ms DOUBLE PRECISION,
    estimated_savings_usd DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_optimization_shadow_created
    ON optimization_shadow_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_optimization_shadow_subsystem
    ON optimization_shadow_events(subsystem, created_at DESC);
ALTER TABLE optimization_shadow_events
    ADD COLUMN IF NOT EXISTS estimated_savings_usd DOUBLE PRECISION;
"""

# Audit hot-path indexes (2026-11-29). Additive/idempotent for existing DBs;
# schema.sql/resident_schema.sql carry the same indexes for fresh installs.
_AUDIT_HOT_INDEXES_MIGRATION = """
CREATE INDEX IF NOT EXISTS idx_sessions_title_fts
    ON sessions USING GIN (to_tsvector('english', COALESCE(title, '')));
CREATE INDEX IF NOT EXISTS idx_resident_events_recent
    ON resident_events(created_at DESC, id DESC);
"""


class Database:
    """Manages asyncpg connection pool."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = (
            dsn
            or config.get("database_url")
            or os.environ.get("DATABASE_URL")
            or "postgresql://postgres@127.0.0.1:5432/machina"
        )
        self._pool: asyncpg.Pool | None = None
        # Connect mutex: overlapping first connects must not each build a pool
        # (the loser's pool would leak its connections). asyncio locks bind to
        # the event loop of first use, so the lock is recreated per loop —
        # a Database instance reused across test/dev loops still serializes
        # within each loop.
        self._connect_lock: asyncio.Lock | None = None
        self._connect_lock_loop: asyncio.AbstractEventLoop | None = None

    def _connect_mutex(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._connect_lock is None or self._connect_lock_loop is not loop:
            self._connect_lock = asyncio.Lock()
            self._connect_lock_loop = loop
        return self._connect_lock

    async def connect(self) -> None:
        """Initialize the connection pool with configurable sizes.

        Concurrent first connects are serialized per event loop: the double
        check after acquiring the mutex guarantees exactly one pool is ever
        created and assigned, so no overlapping caller can leak a second
        pool's connections.
        """
        if self._pool is not None:
            return
        async with self._connect_mutex():
            if self._pool is not None:
                return
            if not self.dsn:
                raise ValueError(
                    "Database DSN not configured. Set DATABASE_URL or database_url in config."
                )
            min_size = _env_int("MACHINA_DB_MIN_POOL", 2)
            max_size = _env_int("MACHINA_DB_MAX_POOL", 10)
            command_timeout = _env_int("MACHINA_DB_TIMEOUT", 30)

            self._pool = await asyncpg.create_pool(
                dsn=self.dsn,
                min_size=min_size,
                max_size=max_size,
                command_timeout=command_timeout,
            )

    async def close(self) -> None:
        """Close the pool."""
        if self._pool is None:
            return
        # Detach the closing pool first so cancellation during await cannot
        # leave ``connected`` true for a pool that is going away.
        pool, self._pool = self._pool, None
        await pool.close()

    @property
    def connected(self) -> bool:
        """Whether this Database currently owns a connection pool."""
        return self._pool is not None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise DatabaseError("Database not connected. Call connect() first.")
        return self._pool

    @asynccontextmanager
    async def acquire(self, timeout: float = 10) -> AsyncGenerator[asyncpg.Connection, None]:
        """Acquire a connection from the pool (bounded wait to avoid indefinite block).

        AH-024: compatibility catching is limited to acquisition, never to
        caller execution. A TypeError raised by caller code inside the
        ``async with`` body must propagate unchanged instead of triggering
        the legacy fallback path (which would mask the original error and
        violate single-yield semantics).
        """
        # Fast path: modern asyncpg with timeout kwarg. Only the acquisition
        # itself is inside the TypeError guard.
        try:
            acquire_cm = self.pool.acquire(timeout=timeout)
        except TypeError:
            acquire_cm = None
        if acquire_cm is not None:
            async with acquire_cm as conn:
                yield conn
            return
        # Legacy fallback: older asyncpg without timeout kwarg.
        conn = await asyncio.wait_for(self.pool.acquire(), timeout=timeout)
        try:
            yield conn
        finally:
            await self.pool.release(conn)

    async def execute(self, query: str, *args) -> str:
        """Execute a query."""

        start = time.monotonic()
        try:
            async with self.acquire() as conn:
                result = await conn.execute(query, *args)
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("execute", duration_ms)
            return result
        except Exception:
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("execute", duration_ms, is_error=True)
            raise

    async def executemany(self, query: str, args: list) -> None:
        """Execute *query* once per argument tuple in *args* (single round trip batch)."""

        start = time.monotonic()
        try:
            async with self.acquire() as conn:
                await conn.executemany(query, args)
            metrics.record_db_call("executemany", (time.monotonic() - start) * 1000)
        except Exception:
            metrics.record_db_call("executemany", (time.monotonic() - start) * 1000, is_error=True)
            raise

    async def fetch(self, query: str, *args) -> list[asyncpg.Record]:
        """Fetch rows."""

        start = time.monotonic()
        try:
            async with self.acquire() as conn:
                result = await conn.fetch(query, *args)
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetch", duration_ms)
            return result
        except Exception:
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetch", duration_ms, is_error=True)
            raise

    async def fetchrow(self, query: str, *args) -> asyncpg.Record | None:
        """Fetch a single row."""

        start = time.monotonic()
        try:
            async with self.acquire() as conn:
                result = await conn.fetchrow(query, *args)
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetchrow", duration_ms)
            return result
        except Exception:
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetchrow", duration_ms, is_error=True)
            raise

    async def fetchval(self, query: str, *args):
        """Fetch a single value."""

        start = time.monotonic()
        try:
            async with self.acquire() as conn:
                result = await conn.fetchval(query, *args)
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetchval", duration_ms)
            return result
        except Exception:
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_db_call("fetchval", duration_ms, is_error=True)
            raise

    async def initialize_schema(self, schema_path: str | None = None) -> None:
        """Apply UTF-8 schema/migrations atomically, preserving data on failure."""
        default_schema = schema_path is None
        if schema_path is None:
            schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
        with open(schema_path, encoding="utf-8") as f:
            schema_sql = f.read()
        async with self.acquire() as conn:
            async with conn.transaction():
                await _runtime_migration_lock(conn)
                # Schema/index work is not a request-path query. The pool's
                # 30s command_timeout would abort a large backfill or index
                # build and roll back the whole migration; disable it for the
                # migration transaction only.
                await conn.execute(schema_sql, timeout=_MIGRATION_TIMEOUT_SECONDS)
                if default_schema:
                    await _apply_runtime_migrations(conn)

    async def initialize_runtime_schema(self) -> None:
        """Upgrade required runtime features on an initialized native database."""
        async with self.acquire() as conn, conn.transaction():
            await _runtime_migration_lock(conn)
            await conn.execute(_SCHEMA_META_DDL)
            applied = await conn.fetchval(
                "SELECT value FROM schema_meta WHERE key = 'runtime_schema_version'"
            )
            if applied == _RUNTIME_SCHEMA_VERSION:
                return
            # An existing install may predate columns/tables that only live in
            # schema.sql. Applying the full idempotent schema here is the one
            # source of truth; the runtime files and constants below cover
            # migrations that intentionally are not in the fresh-install DDL.
            schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
            with open(schema_path, encoding="utf-8") as f:
                await conn.execute(f.read(), timeout=_MIGRATION_TIMEOUT_SECONDS)
            await _apply_runtime_migrations(conn)

    # Standalone growth-migration entry point; migration tests apply it, no production caller. Kept (R4-106).
    async def initialize_growth_schema(self) -> None:
        """Apply only the additive growth migration on existing installations."""
        with open(
            os.path.join(os.path.dirname(__file__), "growth_schema.sql"), encoding="utf-8"
        ) as f:
            schema_sql = f.read()
        async with self.acquire() as conn, conn.transaction():
            await conn.execute(schema_sql)

    @classmethod
    def reset(cls) -> None:
        """Reset the global Database singleton to a fresh instance.

        RF2-N9: modules that bound the singleton at import time with
        ``from machina.db.connection import db`` keep the replaced object and
        silently diverge from the new one. Log every known stale holder so an
        operator can see it; those modules must switch to
        ``machina.db.lazy.LazyDb`` (or re-import after reset). audit.py is a
        known holder owned elsewhere; this warning is the visibility seam.
        """
        global db
        previous = db
        stale: list[str] = []
        for name, module in list(sys.modules.items()):
            if name == __name__ or module is None:
                continue
            try:
                if getattr(module, "db", None) is previous:
                    stale.append(name)
            except Exception:
                continue
        if stale:
            logger.warning(
                "Database.reset(): %d module(s) still hold the replaced DB handle: %s",
                len(stale),
                ", ".join(sorted(stale)),
            )
        db = cls()


# Global singleton
db = Database()
