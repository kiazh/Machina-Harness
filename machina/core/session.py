"""Session manager — create, resume, and track agent sessions."""

from __future__ import annotations

import asyncio
import copy
import importlib
import json
import logging
import uuid

import asyncpg
import msgpack
from cachetools import TTLCache

from machina.core.exceptions import MachinaError
from machina.core.models import Session
from machina.db.connection import db, parse_command_count
from machina.observability.instrumentation import instrumented, log_event

__all__ = [
    "CorruptSessionStateError",
    "Session",
    "SessionManager",
    "session_manager",
]

logger = logging.getLogger(__name__)

_SELECT_SESSION_BY_ID = """
    SELECT id, title, agent_id, status, state_msgpack, goal, model, provider,
           context_budget, execution_mode, parent_session_id, is_fork,
           delegation_authority, created_at, last_activity
    FROM sessions WHERE id = $1
"""


def _ancestor_count(session: Session, parent_session_id: uuid.UUID | None = None) -> int:
    """Known ancestor count for a session (best effort; never queries)."""
    ancestors = getattr(session, "ancestor_session_ids", None)
    if isinstance(ancestors, (list, tuple)):
        return len(ancestors)
    parent = getattr(session, "parent_session_id", None) or parent_session_id
    return 1 if parent else 0


class CorruptSessionStateError(MachinaError, RuntimeError):
    """Session state could not be decoded, so a partial update was refused.

    F-29: merging new fields into ``{}`` and writing the row back would erase
    every other key in ``sessions.state`` (notably ``mem_consolidated_up_to``).
    The row is left untouched instead; an operator can inspect the original
    blob and repair or clear it explicitly.
    """


class SessionManager:
    """Manages agent sessions in PostgreSQL with a 60-second LRU cache."""

    def __init__(self) -> None:
        # TTLCache: max 128 sessions, 60-second TTL
        self._cache: TTLCache = TTLCache(maxsize=128, ttl=60)
        self._cache_lock = asyncio.Lock()

    async def _cache_get(self, session_id: uuid.UUID) -> Session | None:
        async with self._cache_lock:
            cached = self._cache.get(session_id)
            return copy.deepcopy(cached) if cached is not None else None

    async def _cache_put(self, session: Session) -> None:
        async with self._cache_lock:
            # The cache owns its snapshot, including nested session state.
            self._cache[session.id] = copy.deepcopy(session)

    async def _cache_invalidate(self, session_id: uuid.UUID) -> None:
        async with self._cache_lock:
            self._cache.pop(session_id, None)

    @staticmethod
    def generate_title(message: str, max_length: int = 60) -> str:
        """Generate a concise title from the first message."""
        first_line = message.strip().split("\n")[0].strip()
        if len(first_line) > max_length:
            return first_line[: max_length - 3] + "..."
        return first_line or "Untitled"

    @instrumented("session", "create")
    async def create(
        self,
        title: str | None = None,
        agent_id: str = "harness",
        state: dict | None = None,
        goal: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        context_budget: int = 8000,
        execution_mode: str | None = None,
        parent_session_id: uuid.UUID | None = None,
        delegation_authority: dict | None = None,
        *,
        connection: asyncpg.Connection | None = None,
    ) -> Session:
        """Create a new session."""
        # Auto-generate title from goal if not provided
        if title is None and goal:
            title = self.generate_title(goal)

        from machina.core.session_mode import MODES, get_global_default

        initial_mode = execution_mode if execution_mode is not None else get_global_default()
        if initial_mode not in MODES:
            raise ValueError("mode must be ask|workspace|sandbox|full")
        initial_state = dict(state or {})
        if parent_session_id and "desktop_workspace_root" not in initial_state:
            parent = await self.get_fresh(parent_session_id)
            if parent and isinstance(parent.state.get("desktop_workspace_root"), str):
                initial_state["desktop_workspace_root"] = parent.state["desktop_workspace_root"]
        state_msgpack = msgpack.packb(initial_state, use_bin_type=True)
        row = await (connection if connection is not None else db).fetchrow(
            """
            INSERT INTO sessions (title, agent_id, state_msgpack, status, goal, model, provider, context_budget, execution_mode, parent_session_id, delegation_authority, ancestor_session_ids, ancestor_agent_ids)
            VALUES ($1, $2, $3, 'active', $4, $5, $6, $7, $8, $9, $10,
                COALESCE((SELECT ARRAY[id] || ancestor_session_ids FROM sessions WHERE id = $9), '{}'),
                COALESCE((SELECT ARRAY[agent_id] || ancestor_agent_ids FROM sessions WHERE id = $9), '{}'))
            RETURNING id, title, agent_id, status, state_msgpack, goal, model, provider, context_budget, execution_mode, parent_session_id, delegation_authority, created_at, last_activity
            """,
            title,
            agent_id,
            state_msgpack,
            goal,
            model,
            provider,
            context_budget,
            initial_mode,
            parent_session_id,
            json.dumps(delegation_authority or {}),
        )
        session = self._row_to_session(row)
        if connection is None:
            await self._cache_put(session)
        log_event(
            "session.create",
            session_id=str(session.id),
            agent_id=session.agent_id,
            model=session.model,
            provider=session.provider,
            mode=session.execution_mode,
            parent_session_id=str(parent_session_id) if parent_session_id else None,
            ancestor_count=_ancestor_count(session, parent_session_id),
        )
        return session

    async def _fetch_and_cache(self, session_id: uuid.UUID) -> Session | None:
        """Read one session row and refresh the cache (miss path)."""
        row = await db.fetchrow(_SELECT_SESSION_BY_ID, session_id)
        if row is None:
            return None
        session = self._row_to_session(row)
        await self._cache_put(session)
        return session

    async def get(self, session_id: uuid.UUID) -> Session | None:
        """Get a session by ID (cached for 60 seconds).

        AH-AUDIT-019: the cached object is never shared mutably — hits
        return a copy, so callers cannot mutate the authority source.
        Execution-critical reads must use get_fresh() instead.
        """
        cached = await self._cache_get(session_id)
        if cached is not None:
            return cached
        return await self._fetch_and_cache(session_id)

    async def get_fresh(self, session_id: uuid.UUID) -> Session | None:
        """Bypass the cache for execution-critical reads (AH-AUDIT-019).

        Session execution, resume, provider/model resolution, and state
        updates must observe current durable state, not a up-to-60s-old
        cache entry written by another worker. The fresh row refreshes the
        cache for presentational readers.
        """
        return await self._fetch_and_cache(session_id)

    async def get_last_active(self) -> Session | None:
        """Get the most recently active session."""
        row = await db.fetchrow(
            """
            SELECT id, title, agent_id, status, state_msgpack, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, created_at, last_activity
            FROM sessions
            WHERE status = 'active'
            ORDER BY last_activity DESC
            LIMIT 1
            """,
        )
        if row is None:
            return None
        session = self._row_to_session(row)
        await self._cache_put(session)
        return session

    # Raw session-state writer; production uses update_state_fields, session tests drive this. Kept (R4-106).
    async def update_state(self, session_id: uuid.UUID, state: dict) -> None:
        """Update session state (LangGraph checkpoint, etc.)."""
        state_msgpack = msgpack.packb(state, use_bin_type=True)
        await db.execute(
            """
            UPDATE sessions
            SET state_msgpack = $2, last_activity = now()
            WHERE id = $1
            """,
            session_id,
            state_msgpack,
        )
        await self._cache_invalidate(session_id)

    async def update_state_fields(
        self, session_id: uuid.UUID, fields: dict, *, claim_token: str | None = None
    ) -> dict:
        """Transactionally merge *fields* into session state (AH-AUDIT-018).

        The row is locked (SELECT ... FOR UPDATE) so concurrent writers
        updating independent fields serialize instead of clobbering each
        other — emotion, watermark, and compaction-state writes all survive.
        Unrelated existing keys are preserved. A blob that cannot be decoded
        as a mapping fails closed (F-29): the row is not written, because
        merging into ``{}`` would erase every other key (including
        ``mem_consolidated_up_to``). Returns the merged state. Never relies on
        a cached snapshot for the write.
        """
        if not isinstance(fields, dict):
            raise ValueError("fields must be a dict")
        async with db.acquire() as conn:
            async with conn.transaction():
                if claim_token is not None:
                    from machina.core.exceptions import StaleOwnershipError
                    from machina.core.turns import lock_live_turn

                    if not await lock_live_turn(conn, session_id, claim_token):
                        raise StaleOwnershipError("turn ownership expired before saving state")
                row = await conn.fetchrow(
                    "SELECT state_msgpack FROM sessions WHERE id = $1 FOR UPDATE",
                    session_id,
                )
                if row is None:
                    raise ValueError(f"Session {session_id} not found")
                current: dict = {}
                raw = row.get("state_msgpack") if hasattr(row, "get") else row["state_msgpack"]
                if raw:
                    try:
                        unpacked = msgpack.unpackb(raw, raw=False)
                    except Exception as error:
                        # Fail closed: the row (and its watermark/ancestry
                        # metadata) stays exactly as stored. An operator can
                        # inspect and repair it explicitly.
                        raise CorruptSessionStateError(
                            f"Session {session_id} has an undecodable state blob "
                            f"({type(error).__name__}: {error}); refusing to overwrite it"
                        ) from error
                    if not isinstance(unpacked, dict):
                        raise CorruptSessionStateError(
                            f"Session {session_id} state is not a mapping "
                            f"({type(unpacked).__name__}); refusing to overwrite it"
                        )
                    current = unpacked
                merged = {**current, **fields}
                await conn.execute(
                    "UPDATE sessions SET state_msgpack = $2, last_activity = now() WHERE id = $1",
                    session_id,
                    msgpack.packb(merged, use_bin_type=True),
                )
        await self._cache_invalidate(session_id)
        return merged

    async def update_activity(self, session_id: uuid.UUID) -> None:
        """Touch last_activity timestamp."""
        await db.execute(
            "UPDATE sessions SET last_activity = now() WHERE id = $1",
            session_id,
        )
        # Invalidate so readers never see stale last_activity for up to 60s.
        await self._cache_invalidate(session_id)

    async def set_goal(self, session_id: uuid.UUID, goal: str) -> None:
        """Update session goal."""
        await db.execute(
            "UPDATE sessions SET goal = $2, last_activity = now() WHERE id = $1",
            session_id,
            goal,
        )
        await self._cache_invalidate(session_id)

    async def set_title(self, session_id: uuid.UUID, title: str) -> None:
        """Rename a session."""
        await db.execute(
            "UPDATE sessions SET title = $2 WHERE id = $1",
            session_id,
            title,
        )
        await self._cache_invalidate(session_id)

    async def set_model(
        self,
        session_id: uuid.UUID,
        model: str | None = None,
        provider: str | None = None,
    ) -> None:
        """Re-pin a session's model and/or provider.

        Sessions pin model/provider at creation and the agent factory prefers
        the pinned values over live defaults — so switching the default alone
        never affects an existing session. Call this when the user explicitly
        switches the model for the current session.
        """
        if model is None and provider is None:
            raise ValueError("model or provider is required")
        if model is not None:
            model = model.strip()
            if not model or len(model) > 200:
                raise ValueError("invalid model")
        if provider is not None:
            provider = provider.strip().lower()
            if not provider or len(provider) > 32:
                raise ValueError("invalid provider")
        if model is not None and provider is not None:
            await db.execute(
                "UPDATE sessions SET model = $2, provider = $3, last_activity = now() WHERE id = $1",
                session_id,
                model,
                provider,
            )
        elif model is not None:
            await db.execute(
                "UPDATE sessions SET model = $2, last_activity = now() WHERE id = $1",
                session_id,
                model,
            )
        else:
            await db.execute(
                "UPDATE sessions SET provider = $2, last_activity = now() WHERE id = $1",
                session_id,
                provider,
            )
        await self._cache_invalidate(session_id)

    async def clear_model(self, session_id: uuid.UUID) -> None:
        """Return the session to the Harness provider and model defaults."""
        await db.execute(
            "UPDATE sessions SET model = NULL, provider = NULL, last_activity = now() WHERE id = $1",
            session_id,
        )
        await self._cache_invalidate(session_id)

    async def set_execution_mode(self, session_id: uuid.UUID, mode: str) -> None:
        """Update a session's durable execution mode (authority-critical)."""
        from machina.core.session_mode import MODES, set_session_mode

        normalized = str(mode or "").strip().lower()
        if normalized not in MODES:
            raise ValueError("mode must be ask|workspace|sandbox|full")
        await db.execute(
            "UPDATE sessions SET execution_mode = $2, last_activity = now() WHERE id = $1",
            session_id,
            normalized,
        )
        await self._cache_invalidate(session_id)
        set_session_mode(str(session_id), normalized)

    async def set_delegation_authority(self, session_id: uuid.UUID, authority: dict) -> None:
        """Persist the effective caps used to build a delegated child agent."""
        await db.execute(
            "UPDATE sessions SET delegation_authority = $2 WHERE id = $1",
            session_id,
            json.dumps(authority or {}),
        )
        await self._cache_invalidate(session_id)

    async def archive(self, session_id: uuid.UUID, *, claim_token: str | None = None) -> None:
        """Archive a session."""
        if claim_token is None:
            await db.execute("UPDATE sessions SET status = 'archived' WHERE id = $1", session_id)
        else:
            await db.execute(
                """UPDATE sessions SET status='archived'
                   WHERE id=$1 AND claim_owner=$2 AND claim_expires_at > clock_timestamp()""",
                session_id,
                claim_token,
            )
        await self._cache_invalidate(session_id)

    async def activate(self, session_id: uuid.UUID) -> None:
        """Reactivate an archived session for a resumed delegated follow-up."""
        await db.execute(
            "UPDATE sessions SET status = 'active', last_activity = now() WHERE id = $1",
            session_id,
        )
        await self._cache_invalidate(session_id)

    async def delete(self, session_id: uuid.UUID, *, claim_token: str | None = None) -> bool:
        """Permanently delete a session, its descendants, and their context.

        PostgreSQL cascades cover most session tables, but usage, optimization,
        delegation, and pending-memory rows have no session FK. They are deleted
        explicitly so deleting a chat actually reclaims storage. Memory facts
        and RSI/growth evidence stay: the user asked to keep lessons learned.
        """
        async with db.acquire() as conn:
            async with conn.transaction():
                if claim_token is not None and not await conn.fetchval(
                    """
                    SELECT 1 FROM sessions
                    WHERE id = $1 AND claim_owner = $2 AND claim_expires_at > now()
                    FOR UPDATE
                    """,
                    session_id,
                    claim_token,
                ):
                    return False
                # Child sessions are independent resumable runs. They keep
                # their own transcript and budgets when a parent is deleted
                # (sessions.parent_session_id becomes null); only the requested
                # session's rows are removed here. Usage rows stay: they carry
                # ancestor budget accounting even after the session row is
                # gone, and the age-based usage pruner bounds them.
                ids = [session_id]
                await conn.execute(
                    "DELETE FROM optimization_shadow_events WHERE session_id = ANY($1::uuid[])",
                    ids,
                )
                await conn.execute(
                    "DELETE FROM semantic_cache_entries WHERE session_id = ANY($1::uuid[])",
                    ids,
                )
                await conn.execute(
                    "DELETE FROM pending_memories WHERE session_id = ANY($1::uuid[])", ids
                )
                await conn.execute(
                    """
                    DELETE FROM delegation_peer_messages
                    WHERE sender_session_id = ANY($1::uuid[]) OR recipient_session_id = ANY($1::uuid[])
                    """,
                    ids,
                )
                # Team events are append-only audit of a delegation tree. A
                # child deletion keeps them (the test fixture and operators use
                # them after the chat is gone); deleting the root clears the tree.
                await conn.execute(
                    "DELETE FROM delegation_team_events WHERE root_session_id = ANY($1::uuid[])",
                    ids,
                )
                # The parent's delegation ledger is history, not the child
                # chat: keep the task/result row when a finished child is
                # deleted. Parent deletion is covered by the sessions cascade.
                await conn.execute(
                    "DELETE FROM agent_messages WHERE session_id = ANY($1::uuid[])", ids
                )
                await conn.execute(
                    "DELETE FROM context_archive WHERE session_id = ANY($1::uuid[])", ids
                )
                # Jobs are ON DELETE SET NULL by schema; an orphaned enabled
                # job would be claimed and fail forever ("job has no session").
                await conn.execute("DELETE FROM jobs WHERE session_id = ANY($1::uuid[])", ids)
                result = await conn.execute("DELETE FROM sessions WHERE id = ANY($1::uuid[])", ids)
        await self._cache_invalidate(session_id)

        # Session deletion is also a semantic-cache invalidation boundary:
        # cached answers must not outlive the conversation they were scoped to.
        try:
            cache_module = importlib.import_module("machina.core.optimization.semantic_cache")
            await cache_module.SemanticCache().invalidate(session_id=session_id)
        except Exception:
            # Cache cleanup is additive; the durable delete above already
            # succeeded and must not be reported as failed.
            pass

        return parse_command_count(result) > 0

    async def search(self, query: str, limit: int = 20) -> list[Session]:
        """Full-text search over session titles."""
        rows = await db.fetch(
            """
            SELECT id, title, agent_id, status, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, created_at, last_activity
            FROM sessions
            WHERE to_tsvector('english', COALESCE(title, '')) @@ plainto_tsquery('english', $1)
            ORDER BY ts_rank(to_tsvector('english', COALESCE(title, '')), plainto_tsquery('english', $1)) DESC, last_activity DESC
            LIMIT $2
            """,
            query,
            limit,
        )
        return [self._row_to_session(r) for r in rows]

    @instrumented("session", "fork")
    async def fork(self, session_id: uuid.UUID, title: str | None = None) -> Session:
        """Fork a session — create a new session with copied state and context.

        Read the source state and both context tables from a single snapshot.
        Commit the new session only after all copies succeed.
        """
        async with db.acquire() as conn:
            # A chunk evicted between copy statements must appear just once,
            # in the table where the transaction's snapshot first saw it.
            async with conn.transaction(isolation="repeatable_read"):
                source_row = await conn.fetchrow(_SELECT_SESSION_BY_ID, session_id)
                if source_row is None:
                    raise ValueError(f"Session {session_id} not found")
                source = self._row_to_session(source_row)
                fork_title = title or f"Fork of {source.title or 'untitled'}"
                # Copied live chunks get new IDs, so source cursors would
                # corrupt the fork's consolidation and compaction bookkeeping.
                fork_state = dict(source.state or {})
                for key in (
                    "mem_consolidated_up_to",
                    "stagnation_stop",
                    "last_auto_compact_tokens",
                    "compaction_boundary_msg_id",
                    "compaction_summary",
                ):
                    fork_state.pop(key, None)
                state_msgpack = msgpack.packb(fork_state, use_bin_type=True)
                row = await conn.fetchrow(
                    """
                    INSERT INTO sessions (title, agent_id, state_msgpack, status, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, ancestor_session_ids, ancestor_agent_ids)
                    VALUES ($1, $2, $3, 'active', $4, $5, $6, $7, $8, $9, TRUE, $10,
                        COALESCE((SELECT ARRAY[id] || ancestor_session_ids FROM sessions WHERE id = $11), '{}'),
                        COALESCE((SELECT ARRAY[agent_id] || ancestor_agent_ids FROM sessions WHERE id = $11), '{}'))
                    RETURNING id, title, agent_id, status, state_msgpack, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, created_at, last_activity
                    """,
                    fork_title,
                    source.agent_id,
                    state_msgpack,
                    source.goal,
                    source.model,
                    source.provider,
                    source.context_budget,
                    "ask",  # Forks never inherit another session's live authority.
                    # Fork child semantics match create(): the source session is
                    # the fork's parent and therefore one of its ancestors, so
                    # artifact ACLs retain access to the source's artifacts.
                    source.id,
                    json.dumps(source.delegation_authority),
                    source.id,
                )
                new_session = self._row_to_session(row)

                # Copy context chunks, keeping their timestamps: a single INSERT ... SELECT
                # would otherwise stamp every copy with the same now(), scrambling order.
                # HELD-55: event_seq is copied verbatim too, so the fork keeps the
                # created_at-tied batch order instead of re-deriving ordinals by
                # insertion (= row read) order.
                await conn.execute(
                    """
                    INSERT INTO context_chunks (session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source, created_at, accessed_at, event_seq)
                    SELECT $2, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source, created_at, accessed_at, event_seq
                    FROM context_chunks
                    WHERE session_id = $1
                    """,
                    session_id,
                    new_session.id,
                )
                # The fork must retain evicted/compacted history too: archive
                # rows are the transcript source after context eviction, and
                # dropping them silently loses pre-compaction messages.
                await conn.execute(
                    """
                    INSERT INTO context_archive (
                        session_id, chunk_id, payload_msgpack, embedding,
                        archived_at, archive_reason, resurrection_count,
                        last_resurrected, agent_id, chunk_type, token_count,
                        original_created_at, search_text, original_event_seq,
                        original_order_known
                    )
                    SELECT $2, chunk_id, payload_msgpack, embedding,
                           archived_at, archive_reason, resurrection_count,
                           last_resurrected, agent_id, chunk_type, token_count,
                           original_created_at, search_text, original_event_seq,
                           original_order_known
                    FROM context_archive
                    WHERE session_id = $1
                    """,
                    session_id,
                    new_session.id,
                )
                # Existing installations may not have applied the image-cache
                # migration yet. Ordinary context must still be forkable.
                if await conn.fetchval("SELECT to_regclass('session_image_context')") is not None:
                    await conn.execute(
                        """
                        INSERT INTO session_image_context (session_id, agent_id, images_msgpack)
                        SELECT $2, agent_id, images_msgpack
                        FROM session_image_context
                        WHERE session_id = $1
                        """,
                        session_id,
                        new_session.id,
                    )
        await self._cache_put(new_session)
        log_event(
            "session.fork",
            session_id=str(new_session.id),
            source_session_id=str(session_id),
            agent_id=new_session.agent_id,
            model=new_session.model,
            provider=new_session.provider,
            ancestor_count=_ancestor_count(new_session, session_id),
        )
        return new_session

    async def list_sessions(
        self, status: str | None = None, limit: int = 20, offset: int = 0
    ) -> list[Session]:
        """List sessions (column projection: exclude state_msgpack for efficiency)."""
        if status:
            rows = await db.fetch(
                """
                SELECT id, title, agent_id, status, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, created_at, last_activity
                FROM sessions
                WHERE status = $1
                ORDER BY last_activity DESC, id DESC
                LIMIT $2 OFFSET $3
                """,
                status,
                limit,
                offset,
            )
        else:
            rows = await db.fetch(
                """
                SELECT id, title, agent_id, status, goal, model, provider, context_budget, execution_mode, parent_session_id, is_fork, delegation_authority, created_at, last_activity
                FROM sessions
                ORDER BY last_activity DESC, id DESC
                LIMIT $1 OFFSET $2
                """,
                limit,
                offset,
            )
        return [self._row_to_session(r) for r in rows]

    async def list_family(self, root_id: uuid.UUID, limit: int = 2000) -> list[Session]:
        """Read a root and its direct delegated children in one indexed query."""
        rows = await db.fetch(
            """
            SELECT id, title, agent_id, status, goal, model, provider, context_budget,
                   execution_mode, parent_session_id, is_fork, delegation_authority,
                   created_at, last_activity
            FROM sessions
            WHERE id = $1 OR (parent_session_id = $1 AND is_fork IS NOT TRUE)
            ORDER BY CASE WHEN id = $1 THEN 0 ELSE 1 END, created_at, id
            LIMIT $2
            """,
            root_id,
            limit + 1,
        )
        if len(rows) > limit:
            raise ValueError("too many delegated sessions to list")
        return [self._row_to_session(row) for row in rows]

    async def list_tree(self, root_id: uuid.UUID, limit: int = 2000) -> list[Session]:
        """Read a root and all delegated descendants for a complete export."""
        rows = await db.fetch(
            """
            WITH RECURSIVE family AS (
                SELECT id, 0 AS depth FROM sessions WHERE id = $1
                UNION ALL
                SELECT child.id, family.depth + 1
                FROM sessions child JOIN family ON child.parent_session_id = family.id
                WHERE family.depth < 10 AND child.is_fork IS NOT TRUE
            )
            SELECT s.id, s.title, s.agent_id, s.status, s.goal, s.model, s.provider,
                   s.context_budget, s.execution_mode, s.parent_session_id, s.is_fork,
                   s.delegation_authority, s.created_at, s.last_activity
            FROM family JOIN sessions s ON s.id = family.id
            ORDER BY family.depth, s.created_at, s.id
            LIMIT $2
            """,
            root_id,
            limit + 1,
        )
        if len(rows) > limit:
            raise ValueError("too many delegated sessions to export")
        return [self._row_to_session(row) for row in rows]

    def _row_to_session(self, row: asyncpg.Record) -> Session:
        state = {}
        state_msgpack = row.get("state_msgpack")
        if state_msgpack:
            state = msgpack.unpackb(state_msgpack, raw=False)
        return Session(
            id=row["id"],
            title=row["title"],
            agent_id=row["agent_id"],
            status=row["status"],
            state=state,
            goal=row["goal"],
            model=row["model"],
            provider=row["provider"],
            context_budget=row["context_budget"],
            execution_mode=row.get("execution_mode", "ask"),
            parent_session_id=row.get("parent_session_id"),
            is_fork=bool(row.get("is_fork", False)),
            delegation_authority=(
                json.loads(row["delegation_authority"])
                if isinstance(row.get("delegation_authority"), str)
                else row.get("delegation_authority") or {}
            ),
            created_at=row["created_at"],
            last_activity=row["last_activity"],
        )

    @classmethod
    def reset(cls) -> None:
        """Reset the global SessionManager singleton to a fresh instance."""
        global session_manager
        session_manager = cls()


session_manager = SessionManager()
