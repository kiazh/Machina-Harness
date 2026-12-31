"""Turn evidence collection: resident context, memory/growth, RAG, archive.

Each collector preserves the exact retrieval order and boundary handling of the
inline ``ContextPreparer.prepare`` code: optional failures are reported and
preserve the primary turn, growth decisions live on the shared RSI context
vars, and digest retrieval falls back to plain memory retrieval only when no
digest was produced.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from machina.core.config import config
from machina.core.context import context_manager
from machina.core.models import ContextChunk
from machina.core.rsi_context import growth_episode as _growth_episode
from machina.core.rsi_context import rsi_choice as _rsi_choice
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

__all__ = [
    "MemoryEvidence",
    "ResidentEvidence",
    "collect_archive_evidence",
    "collect_memory_evidence",
    "collect_rag_context",
    "collect_resident_evidence",
]


@dataclass(frozen=True)
class ResidentEvidence:
    """Resident persona/screen evidence and the image-reuse decision."""

    context: str
    screen: str
    fast_greeting: bool
    can_reuse_images: bool


@dataclass
class MemoryEvidence:
    """Long-term memory chunks plus the growth decision that shaped them."""

    chunks: list[tuple] = field(default_factory=list)
    growth_notes: Any = None
    growth_state: str = "skipped"
    retrieve_memory: bool = True


_GREETINGS = {
    "hi",
    "hey",
    "hello",
    "hi maki",
    "hey maki",
    "hello maki",
    "hi, maki",
    "hey, maki",
    "hello, maki",
}


def _is_greeting(user_message: str, images: list[dict[str, str]], screen: str) -> bool:
    return (
        not images and not screen and user_message.strip().casefold().rstrip("!.? ") in _GREETINGS
    )


async def collect_resident_evidence(
    host: Any,
    session: Any,
    user_message: str,
    images: list[dict[str, str]],
) -> ResidentEvidence:
    """Read the resident persona block and the screen-text evidence."""
    from machina.resident.desktop import worker_turn
    from machina.resident.runtime import screen_text_evidence

    resident_context = ""
    screen_evidence = screen_text_evidence(session.id)
    greeting = False
    worker = worker_turn.get()
    can_reuse_images = worker is None or worker[0] != session.id
    if not host.delegated:
        try:
            from machina.resident.store import resident_context_block

            greeting = _is_greeting(user_message, images, screen_evidence)
            resident_context = await resident_context_block(str(session.id), greeting=greeting)
            can_reuse_images = can_reuse_images and not resident_context
        except Exception as error:
            can_reuse_images = False
            record_failure("agent.resident.persona", error)
    return ResidentEvidence(
        context=resident_context,
        screen=screen_evidence,
        fast_greeting=bool(resident_context and greeting),
        can_reuse_images=can_reuse_images,
    )


def _memory_enabled() -> bool:
    try:
        return bool(config.get("memory_enabled"))
    except Exception as error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("agent._prepare_context", error)
        return True


async def _growth_evidence(
    host: Any,
    session: Any,
    session_id: uuid.UUID,
    user_message: str,
    evidence: MemoryEvidence,
) -> None:
    growth_state = "unavailable"
    try:
        from machina.core.execution_context import workspace_from_state
        from machina.memory.growth import growth_store
        from machina.memory.rsi import enabled, task_domain

        workspace_key = None
        if enabled() and task_domain(user_message) == "coding":
            try:
                workspace = workspace_from_state(session.state)
                sandbox = config.get("terminal_sandbox")
                workspace_key = hashlib.sha256(
                    f"{session.execution_mode}\0{sandbox}\0{workspace}".encode()
                ).hexdigest()
            except (OSError, ValueError, RuntimeError) as exc:
                record_failure("agent.rsi.workspace", exc)

        decision = await asyncio.wait_for(
            growth_store.begin(
                host.agent_id,
                session_id,
                user_message,
                session.context_budget,
                workspace_key=workspace_key,
            ),
            2,
        )
        growth_notes = decision.get("notes")
        if growth_notes is None:
            growth_notes = (await asyncio.wait_for(growth_store.get(host.agent_id), 2))["notes"]
        _growth_episode.set(decision["id"])
        _rsi_choice.set(decision.get("rsi", {}))
        growth_state = "active"
        evidence.retrieve_memory = decision["action"] == "retrieve"
    except Exception as exc:
        record_failure("agent.growth.prepare", exc)
        growth_notes = None
    evidence.growth_notes = growth_notes
    evidence.growth_state = growth_state


async def _retrieve_memories(
    host: Any,
    session: Any,
    session_id: uuid.UUID,
    user_message: str,
    retrieved_chunks: list[tuple],
    *,
    audit: Any,
) -> None:
    try:
        from machina.memory.embeddings import embed_query

        query_embedding = await embed_query(user_message)
        digest = None
        digest_enabled = False
        try:
            digest_enabled = bool(config.get("memory_digest_enabled"))
        except Exception as error:
            record_failure("agent.memory_digest.config", error)
        retrieve_digest = getattr(host.memory_retriever, "retrieve_digest", None)
        if digest_enabled and callable(retrieve_digest):
            try:
                digest = await retrieve_digest(
                    query=user_message,
                    agent_id=host.agent_id,
                    session_id=session_id,
                    emotion=None if host.delegated else session.state.get("emotion"),
                    persona_enabled=False if host.delegated else None,
                    query_embedding=query_embedding,
                    max_items=max(1, int(config.get("memory_digest_max_facts"))),
                    max_chars=max(200, int(config.get("memory_digest_max_chars"))),
                    candidate_limit=max(1, int(config.get("memory_digest_candidates"))),
                    adaptive_dates=bool(config.get("memory_digest_adaptive_dates")),
                )
            except Exception as exc:
                record_failure("agent.memory_digest", exc)
                digest = None

        if digest is not None:
            if digest.selected:
                chunk = ContextChunk(
                    id=uuid.uuid4(),
                    session_id=session_id,
                    agent_id=host.agent_id,
                    chunk_type="memory",
                    payload={
                        "content": digest.text,
                        "importance": max(item.memory.importance for item in digest.selected),
                        "category": "digest",
                        "persona_interpretation": None,
                    },
                    token_count=_token_count(digest.text),
                )
                retrieved_chunks.append((chunk, max(item.score for item in digest.selected)))
                audit(
                    "memory_digest",
                    session_id=str(session_id),
                    candidates=len(digest.selected) + digest.omitted,
                    selected=len(digest.selected),
                    omitted=digest.omitted,
                    chars=digest.char_count,
                )
        else:
            retrieved_memories = await host.memory_retriever.retrieve(
                query=user_message,
                agent_id=host.agent_id,
                session_id=session_id,
                emotion=None if host.delegated else session.state.get("emotion"),
                persona_enabled=False if host.delegated else None,
                query_embedding=query_embedding,
            )
            for retrieved in retrieved_memories:
                memory = retrieved.memory
                chunk = ContextChunk(
                    id=memory.id,
                    session_id=session_id,
                    agent_id=host.agent_id,
                    chunk_type="memory",
                    payload={
                        "content": memory.content,
                        "importance": memory.importance,
                        "category": memory.category,
                        "persona_interpretation": (
                            None if host.delegated else retrieved.persona_interpretation
                        ),
                    },
                    token_count=_token_count(memory.content),
                )
                retrieved_chunks.append((chunk, retrieved.score))
    except Exception as exc:
        logger.warning("Memory retrieval failed: %s", exc)


def _token_count(text: str) -> int:
    from machina.core.assembler import get_token_count

    return get_token_count(text)


async def collect_memory_evidence(
    host: Any,
    session: Any,
    session_id: uuid.UUID,
    user_message: str,
    *,
    include_memory: bool,
    audit: Any,
) -> MemoryEvidence:
    """Run the optional growth decision and memory retrieval."""
    evidence = MemoryEvidence()
    memory_enabled = _memory_enabled()
    growth_enabled = (
        not host.delegated
        and include_memory
        and memory_enabled
        and config.get("personality_growth_enabled")
    )
    if growth_enabled:
        await _growth_evidence(host, session, session_id, user_message, evidence)
    if include_memory and memory_enabled and evidence.retrieve_memory:
        await _retrieve_memories(
            host,
            session,
            session_id,
            user_message,
            evidence.chunks,
            audit=audit,
        )
    return evidence


async def collect_rag_context(host: Any, session_id: uuid.UUID, query: str) -> list[tuple]:
    """Retrieve RAG context for the query if a RAG pipeline is configured."""
    if host.rag_pipeline is None:
        # Test-observed diagnostic: last RAG retrieval mode (no production reader).
        host._last_rag_mode = "disabled"
        return []
    try:
        results = await asyncio.wait_for(
            host.rag_pipeline.search(query=query, session_id=session_id, top_k=5, rerank=True),
            timeout=15,
        )
        host._last_rag_mode = "ready" if results else "empty-index"
        return [(result.chunk, result.score) for result in results]
    except Exception as exc:
        host._last_rag_mode = "unavailable"
        logger.warning("RAG retrieval failed: %s", exc)
        return []


async def collect_archive_evidence(
    session_id: uuid.UUID,
    user_message: str,
    *,
    boundary_id: str | None = None,
    exclude_texts: list[str] | None = None,
) -> list[tuple]:
    """Retrieve archive evidence matched to the prompt's focused phrases.

    The whole-message query is kept as a fallback. Focused queries only read
    the existing archive path; no journal, chunk, or session state is written.
    Hits already present in the live window are dropped before projection so
    the same evidence is never paid for twice.
    """
    from machina.core.prompt_archive import archive_queries, merge_archive_hits, text_digest

    queries = archive_queries(user_message)
    whole_message = not queries
    if whole_message:
        if not user_message.strip():
            return []
        # Short prompts have no focused phrases; preserve the original
        # whole-message archive lookup and its 5 s bound.
        queries = [user_message]
    try:

        async def search(query: str) -> list[tuple]:
            return await context_manager.search_archive_text(
                session_id, query, boundary_id=boundary_id
            )

        groups = await asyncio.wait_for(
            asyncio.gather(*(search(query) for query in queries), return_exceptions=True),
            timeout=5,
        )
        usable = [group for group in groups if not isinstance(group, BaseException)]
        merged = merge_archive_hits(
            usable,
            excluded_digests={text_digest(text) for text in (exclude_texts or []) if text},
        )
        if merged:
            return merged
        if whole_message:
            return []
        # Focused phrases can under-match on terse prompts; fall back to the
        # whole-message archive lookup, but still apply the same bounded merge
        # and in-window de-duplication as focused hits.
        archive_hits = await asyncio.wait_for(
            context_manager.search_archive_text(
                session_id, user_message, boundary_id=boundary_id
            ),
            timeout=5,
        )
        return merge_archive_hits(
            [archive_hits],
            excluded_digests={text_digest(text) for text in (exclude_texts or []) if text},
        )
    except Exception as exc:
        logger.warning("Archived context retrieval failed: %s", exc)
        return []
