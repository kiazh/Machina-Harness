"""Memory endpoints (canonical and legacy session-scoped read) (moved verbatim from app.py; assembled by create_app)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from machina.api.auth import AuthContext, require_operator
from machina.api.routes.models import CreateMemoryRequest, CreatePersonaMemoryRequest
from machina.api.team_guard import (
    require_optional_session_access,
    require_session_access,
    visible_session_ids,
)
from machina.core.session import session_manager
from machina.memory.approval import PendingMemory

router = APIRouter()


@router.post("/api/v1/memory")
async def create_memory(
    req: CreateMemoryRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """Create a new memory entry in the store.

    H07: when the approval gate queues the write, the response carries the
    pending identity instead of a stored-shaped memory. Direct writes keep
    the ``memory`` payload.
    """
    from machina.memory.store import memory_store

    if req.category not in {"preference", "decision", "fact", "event", "transient"}:
        raise HTTPException(400, "invalid memory category")
    agent_id = req.agent
    await require_optional_session_access(auth, req.sessionId, "write")
    if req.sessionId is not None:
        session = await session_manager.get(req.sessionId)
        if session is None:
            raise HTTPException(404, "session not found")
        # Memory ownership follows the session, exactly as the gateway path
        # does. An explicit non-default agent may not relabel a session's
        # memory (which would inject rows into another agent's retrieval).
        if req.agent not in ("harness", session.agent_id):
            raise HTTPException(403, "agent does not own this session")
        agent_id = session.agent_id
    result = await memory_store.add(
        session_id=req.sessionId,
        agent_id=agent_id,
        content=req.content,
        category=req.category,
        importance=req.importance,
        explicitly_important=True,
    )
    if isinstance(result, PendingMemory):
        return {
            "status": "pending",
            "pendingId": str(result.id),
            "content": result.content,
            "category": result.category,
        }
    return {
        "status": "stored",
        "memory": {"id": str(result.id), "content": result.content, "category": result.category},
    }


@router.post("/api/v1/persona-memory")
async def create_persona_memory(
    req: CreatePersonaMemoryRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """Create a persona-specific interpretation of an existing fact."""
    from machina.memory.persona import persona_memory_store
    from machina.memory.store import memory_store

    fact = await memory_store.get(req.factId)
    if fact is None or fact.quarantined:
        raise HTTPException(404, "fact not found")
    await require_optional_session_access(auth, fact.session_id, "write")
    entry = await persona_memory_store.add_persona(
        fact_id=req.factId,
        persona_id=req.personaId,
        interpretation=req.interpretation,
        emotional_valence=req.emotionalValence,
        emotional_arousal=req.emotionalArousal,
        confidence=req.confidence,
    )
    return {"personaMemory": {"id": str(entry.id), "factId": str(entry.fact_id)}}


@router.get("/api/v1/memory/search")
async def search_memory(
    query: str = Query(..., min_length=1, max_length=2000),
    limit: int = Query(5, ge=1, le=50),
    agent: str | None = None,
    category: str | None = None,
    emotion: str | None = None,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Search memories by hybrid semantic + keyword similarity.

    Reports the retrieval mode actually used: ``dense+sparse`` when a query
    embedding was prepared, ``keyword-only`` when no embedder is available.
    """
    from machina.memory.persona import EmotionTopology
    from machina.memory.retriever import MemoryRetrievalError, MemoryRetriever

    if emotion and emotion not in EmotionTopology.EMOTION_PROFILES:
        raise HTTPException(400, "unknown emotion")

    # H05: explicit searches prepare the dense query embedding like ordinary
    # agent preparation; None (no embedder) keeps retrieval keyword-only.
    query_embedding = await MemoryRetriever.prepare_query_embedding(query)
    try:
        results = await MemoryRetriever(top_k=limit).retrieve(
            query,
            agent_id=agent,
            category=category,
            emotion=emotion,
            query_embedding=query_embedding,
        )
    except MemoryRetrievalError as exc:
        # H06: a total retrieval outage is an error, not "no memories".
        raise HTTPException(503, f"memory retrieval unavailable: {exc}") from None
    visible = await visible_session_ids(auth)
    if visible is not None:
        allowed = {str(item) for item in visible}
        results = [
            item
            for item in results
            if item.memory.session_id is not None and str(item.memory.session_id) in allowed
        ]
    return {
        "memories": [
            {
                "id": str(item.memory.id),
                "content": item.memory.content,
                "category": item.memory.category,
                "score": item.score,
                "personaInterpretation": item.persona_interpretation,
            }
            for item in results
        ],
        "mode": "dense+sparse" if query_embedding is not None else "keyword-only",
    }


# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.get("/sessions/{session_id}/memory")
async def get_memory(
    session_id: str,
    limit: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    await require_session_access(auth, sid, "read")
    session = await session_manager.get(sid)
    if session is None:
        raise HTTPException(404, "session not found")
    from machina.gateway.features._common import _memory
    from machina.memory.store import memory_store

    memories, total = await asyncio.gather(
        memory_store.search(session_id=sid, limit=limit),
        memory_store.count(session_id=sid),
    )
    return {
        "memories": [_memory(m) for m in memories],
        "total": total,
    }
