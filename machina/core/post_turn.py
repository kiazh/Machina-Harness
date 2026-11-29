"""Post-turn maintenance: memory consolidation, cursor, and learning review.

These tasks are deliberately off the critical path: the turn terminal is
already decided when they run. The module owns the watermarked cursor and the
process-wide single-flight registry so repeated turns stay idempotent.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from machina.core.agent_support import notify_growth
from machina.core.background_tasks import (
    consolidation_inflight,
    pending_learning_reviews,
)
from machina.core.config import config
from machina.core.models import AgentResponse
from machina.core.post_turn_tasks import begin_consolidation, consolidate_session
from machina.core.provider import LLMProvider
from machina.core.session import session_manager
from machina.memory.consolidator import MemoryConsolidator
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

MAX_PENDING_LEARNING_REVIEWS = 16
MAX_PENDING_CONSOLIDATIONS = 16

__all__ = ["PostTurn", "MAX_PENDING_LEARNING_REVIEWS", "consolidation_inflight"]


class PostTurn:
    """Bound to one agent identity and its task sets."""

    def __init__(
        self,
        *,
        agent_id: str,
        consolidator: MemoryConsolidator | None,
        provider: LLMProvider,
        delegated: bool,
        consolidation_tasks: set[asyncio.Task],
        learning_tasks: set[asyncio.Task],
    ) -> None:
        self.agent_id = agent_id
        self.memory_consolidator = consolidator
        self.provider = provider
        self.delegated = delegated
        self._consolidation_tasks = consolidation_tasks
        self._learning_tasks = learning_tasks

    def schedule_consolidation(self, session_id: uuid.UUID) -> None:
        """Schedule memory consolidation as a bounded background task.

        Bounded and shared: one consolidation per SESSION across all agent
        instances (LP-14); skipped when memory or consolidation is disabled.
        The watermark cursor keeps repeated runs idempotent.
        """
        begin_consolidation(
            session_id=session_id,
            consolidator=self.memory_consolidator,
            tasks=self._consolidation_tasks,
            consolidate=lambda: self.consolidate(session_id),
            capacity=MAX_PENDING_CONSOLIDATIONS,
        )

    def parse_cursor(self, cursor: dict | None) -> tuple | None:
        """Parse a stored ``mem_consolidated_up_to`` dict into a cursor tuple."""
        if not (cursor and cursor.get("id")):
            return None
        try:
            since_time = cursor.get("at")
            if isinstance(since_time, str):
                text = since_time[:-1] + "+00:00" if since_time.endswith("Z") else since_time
                since_time = datetime.fromisoformat(text)
                if since_time.tzinfo is None:
                    since_time = since_time.replace(tzinfo=UTC)
            since_id = uuid.UUID(str(cursor["id"]))
            since_seq = cursor.get("seq")
            if since_seq is None:
                return (since_time, since_id)
            return (since_time, int(since_seq), since_id)
        except Exception as exc:
            record_failure("agent.consolidation_cursor", exc)
            return None

    async def read_cursor(self, session_id: uuid.UUID) -> tuple | None:
        """Resolve the durable watermark, preferring a fresh session read."""
        getter = getattr(session_manager, "get_fresh", None) or session_manager.get
        session = await getter(session_id)
        cursor = (session.state or {}).get("mem_consolidated_up_to") if session else None
        return self.parse_cursor(cursor)

    async def persist_cursor(self, session_id: uuid.UUID, checkpoint: dict) -> None:
        """Durably advance the watermark from a fully-processed checkpoint."""
        try:
            stored_cursor: dict = {
                "id": str(checkpoint["id"]),
                "at": checkpoint["at"],
            }
            if checkpoint.get("seq") is not None:
                stored_cursor["seq"] = int(checkpoint["seq"])
            await session_manager.update_state_fields(
                session_id,
                {"mem_consolidated_up_to": stored_cursor},
            )
        except Exception as exc:
            logger.debug("consolidation cursor persist failed: %s", exc)

    async def consolidate(self, session_id: uuid.UUID) -> None:
        """Consolidate new session context into long-term memories."""
        await consolidate_session(
            consolidator=self.memory_consolidator,
            session_id=session_id,
            agent_id=self.agent_id,
            read_cursor=lambda: self.read_cursor(session_id),
            persist_cursor=lambda checkpoint: self.persist_cursor(session_id, checkpoint),
            parse_cursor=self.parse_cursor,
        )

    def schedule_learning_review(
        self, session_id: uuid.UUID, user_message: str, response: AgentResponse
    ) -> None:
        """Review successful turns in the background when explicitly enabled."""
        if self.delegated:
            return
        if not config.get("learning_review_enabled"):
            return
        if len(pending_learning_reviews) >= MAX_PENDING_LEARNING_REVIEWS:
            logger.warning("Skipping learning review: process-wide review limit reached")
            return
        task = asyncio.create_task(self.review_learning(session_id, user_message, response))
        self._learning_tasks.add(task)
        pending_learning_reviews.add(task)
        task.add_done_callback(self._learning_tasks.discard)
        task.add_done_callback(pending_learning_reviews.discard)

    async def review_learning(
        self, session_id: uuid.UUID, user_message: str, response: AgentResponse
    ) -> None:
        from machina.skills.learning import learning_reviewer

        try:
            staged = await learning_reviewer.review_turn(
                session_id,
                self.agent_id,
                user_message,
                response.content,
                self.provider,
                tool_calls=response.tool_calls,
            )
            if staged:
                if staged.get("autoApplied") and staged.get("status") == "approved":
                    notify_growth(
                        session_id, "review_done", f"applied learned skill {staged.get('name')}"
                    )
                else:
                    notify_growth(session_id, "review_done", "suggested a learning skill")
        except Exception as exc:
            logger.warning("Learning review failed for session %s: %s", session_id, exc)
