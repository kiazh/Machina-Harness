"""Background consolidation scheduling and its session workflow.

``PostTurn`` keeps the public seams; this module owns the two cohesive pieces
behind them:

- :func:`begin_consolidation` applies the enable switch, the process-wide
  per-session single-flight (LP-14), the capacity bound, and task ownership.
- :func:`consolidate_session` runs one session's forward-watermark
  consolidation, including the legacy ``document_consolidator`` protocol that
  reads and writes the cursor around the call.

Both helpers take the live containers and cursor accessors from ``PostTurn``
so tests that patch ``post_turn.config`` or ``post_turn.consolidation_inflight``
keep observing the same objects.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from machina.core.agent_support import notify_growth
from machina.core.background_tasks import consolidation_inflight
from machina.core.config import config
from machina.core.context import context_manager
from machina.core.session import session_manager
from machina.memory.consolidator import MemoryConsolidator
from machina.observability.diagnostics import record_failure
from machina.observability.instrumentation import log_event

logger = logging.getLogger(__name__)

__all__ = ["begin_consolidation", "consolidate_session"]

_SKIPPED = object()


def _consolidation_enabled() -> bool:
    try:
        return bool(config.get("memory_consolidation_enabled"))
    except Exception as error:
        record_failure("agent._schedule_memory_consolidation", error)
        return False


def begin_consolidation(
    *,
    session_id: uuid.UUID,
    consolidator: MemoryConsolidator | None,
    tasks: set[asyncio.Task],
    consolidate: Callable[[], Awaitable[None]],
    capacity: int,
) -> asyncio.Task | None:
    """Schedule one bounded, single-flight consolidation for *session_id*."""
    if not consolidator or not _consolidation_enabled():
        return None
    key = str(session_id)
    running = consolidation_inflight.get(key)
    if running is not None and not running.done():
        logger.debug("consolidation already running for session, skipping duplicate")
        return None
    if len(consolidation_inflight) >= capacity:
        log_event("memory.consolidation.deferred", session_id=session_id, reason="capacity")
        return None
    task = asyncio.create_task(consolidate())
    consolidation_inflight[key] = task
    if not (isinstance(consolidator, MemoryConsolidator) and consolidator.owns_extraction_provider):
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def _drop(_task: asyncio.Task) -> None:
        if consolidation_inflight.get(key) is _task:
            consolidation_inflight.pop(key, None)

    task.add_done_callback(_drop)
    return task


async def _legacy_consolidate(
    consolidator: MemoryConsolidator,
    session_id: uuid.UUID,
    agent_id: str,
    parse_cursor: Callable[[dict | None], tuple | None],
    persist_cursor: Callable[[dict], Awaitable[None]],
) -> Any:
    """Run the cursor-managed protocol for non-``MemoryConsolidator`` backends."""
    session = await session_manager.get(session_id)
    cursor = (session.state or {}).get("mem_consolidated_up_to") if session else None
    since = parse_cursor(cursor)
    try:
        newest = await context_manager.get_chunks(session_id, limit=1, include_embedding=False)
    except Exception as exc:
        record_failure("agent.consolidation_cursor", exc)
        newest = []
    if since is not None:
        try:
            pending_kwargs: dict = {
                "since_time": since[0],
                "since_id": since[-1],
                "limit": 1,
            }
            if len(since) >= 3 and since[1] is not None:
                pending_kwargs["since_seq"] = since[1]
            pending = await context_manager.get_chunks_since(session_id, **pending_kwargs)
            if not pending:
                logger.debug("consolidation cursor unchanged, skipping")
                return _SKIPPED
        except Exception as error:
            record_failure("agent._consolidate_memories", error)
    elif cursor and newest and str(newest[0].id) == str(cursor.get("id")):
        logger.debug("consolidation cursor unchanged, skipping")
        return _SKIPPED
    result = await consolidator.consolidate_session(
        session_id=session_id,
        agent_id=agent_id,
        since=since,
    )
    checkpoint = getattr(result, "checkpoint", None)
    if checkpoint:
        await persist_cursor(checkpoint)
    return result


async def consolidate_session(
    *,
    consolidator: MemoryConsolidator | None,
    session_id: uuid.UUID,
    agent_id: str,
    read_cursor: Callable[[], Awaitable[tuple | None]],
    persist_cursor: Callable[[dict], Awaitable[None]],
    parse_cursor: Callable[[dict | None], tuple | None],
) -> None:
    """Consolidate new session context into long-term memories."""
    if consolidator is None:
        return
    log_event("memory.consolidation.started", session_id=session_id, agent_id=agent_id)
    try:
        if isinstance(consolidator, MemoryConsolidator):
            result = await consolidator.consolidate_session(
                session_id=session_id,
                agent_id=agent_id,
                cursor_reader=read_cursor,
                checkpoint_writer=persist_cursor,
            )
        else:
            result = await _legacy_consolidate(
                consolidator,
                session_id,
                agent_id,
                parse_cursor,
                persist_cursor,
            )
            if result is _SKIPPED:
                return
        new_memories = result.entries if hasattr(result, "entries") else (result or [])
        log_event(
            "memory.consolidation.finished",
            session_id=session_id,
            agent_id=agent_id,
            memory_count=len(new_memories),
            checkpoint_written=getattr(result, "checkpoint", None) is not None,
        )
        if new_memories:
            logger.info(
                "Consolidated %d new memories for session %s",
                len(new_memories),
                session_id,
            )
            notify_growth(session_id, "consolidation_done", f"{len(new_memories)} new memories")
    except asyncio.CancelledError:
        log_event("memory.consolidation.cancelled", session_id=session_id, agent_id=agent_id)
        raise
    except Exception as exc:
        log_event(
            "memory.consolidation.failed",
            level="warning",
            session_id=session_id,
            agent_id=agent_id,
            error=type(exc).__name__,
        )
