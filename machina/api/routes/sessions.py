"""Session lifecycle, prompt streaming, context, and usage endpoints (moved verbatim from app.py; assembled by create_app)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from machina.api.auth import AuthContext, require_operator
from machina.api.routes.models import CreateSessionRequest, PromptRequest, UpdateSessionRequest
from machina.api.routes.shared import _redact_value, _rpc_http_status
from machina.api.routes.streaming import _stream_session
from machina.api.team_guard import (
    claim_created_session,
    filter_sessions,
    require_session_access,
)
from machina.core.context import context_manager
from machina.core.session import session_manager
from machina.core.session_service import (
    SessionBusyError,
    SessionCreateError,
    SessionCreateSpec,
    SessionUpdateError,
    SessionUpdateSpec,
    session_service,
)
from machina.gateway.errors import RpcError
from machina.gateway.serializers import (
    context_chunk_to_dict,
    history_from_chunks,
    session_to_dict,
)
from machina.memory.redaction import redact_secrets
from machina.observability.diagnostics import record_failure
from machina.services import session_context_view

router = APIRouter()


@router.get("/api/v1/sessions/{session_id}/usage")
async def get_session_usage(
    session_id: uuid.UUID,
    agent: str | None = None,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Get token usage summary for a session, optionally filtered by agent."""
    from machina.core.usage import usage_store

    session = await session_manager.get(session_id)
    if session is None:
        raise HTTPException(404, "session not found")
    await require_session_access(auth, session_id, "read")
    return await usage_store.summary(session_id, agent or session.agent_id)


@router.patch("/api/v1/sessions/{session_id}")
async def update_session(
    session_id: uuid.UUID,
    req: UpdateSessionRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Update session title, goal, or emotion state."""
    if req.title is None and req.goal is None and req.emotion is None:
        raise HTTPException(400, "title, goal, or emotion is required")
    session = await session_manager.get(session_id)
    if session is None:
        raise HTTPException(404, "session not found")
    await require_session_access(auth, session_id, "write")
    try:
        updated = await session_service.update(
            session_id,
            SessionUpdateSpec(
                title=req.title,
                goal=req.goal,
                emotion=req.emotion,
                update_emotion=req.emotion is not None,
            ),
        )
    except SessionBusyError:
        raise HTTPException(409, "stop the running reply before changing this session") from None
    except SessionUpdateError as error:
        raise HTTPException(400, error.message) from None
    return {"session": session_to_dict(updated)}


@router.delete("/api/v1/sessions/{session_id}")
async def delete_session(
    session_id: uuid.UUID, auth: AuthContext = Depends(require_operator)
) -> dict[str, bool]:
    """Delete a session by ID (mutation claim; live turns reject first)."""
    await require_session_access(auth, session_id, "delete")
    try:
        deleted = await session_service.delete(session_id)
    except SessionBusyError:
        raise HTTPException(409, "a turn is already running for this session") from None
    if not deleted:
        raise HTTPException(404, "session not found")
    return {"deleted": True}


@router.post("/api/v1/sessions")
# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.post("/sessions")
async def create_session(
    req: CreateSessionRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """Create a new session."""
    try:
        session = await session_service.create(
            SessionCreateSpec(
                title=req.title,
                agent_id="harness",
                model=req.model,
                provider=req.provider,
                goal=req.goal,
                emotion=req.emotion,
            )
        )
    except SessionCreateError as error:
        raise HTTPException(400, error.message) from None
    try:
        from machina.gateway.features.mode import grant_full_default

        await grant_full_default(session)
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("app.create_app", _boundary_error)
    from machina.platform.plugin_runtime import HOOK_SESSION_START, emit_plugin_hook

    await claim_created_session(auth, session.id)
    emit_plugin_hook(
        HOOK_SESSION_START,
        {
            "sessionId": str(session.id),
            "agentId": session.agent_id,
            "title": session.title or "",
        },
    )
    try:
        from machina.control_plane.hooks import emit_lifecycle_hook

        emit_lifecycle_hook(
            "session.create",
            {
                "sessionId": str(session.id),
                "agentId": session.agent_id,
                "title": session.title or "",
            },
            session_id=str(session.id),
        )
    except Exception:
        pass
    return {"session": session_to_dict(session)}


@router.get("/api/v1/sessions")
# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.get("/sessions")
async def list_sessions(
    limit: int = Query(20, ge=1, le=100), auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """List sessions visible to the calling principal."""
    sessions = await filter_sessions(auth, await session_manager.list_sessions(limit=limit))
    return {"sessions": [session_to_dict(s) for s in sessions]}


@router.get("/api/v1/sessions/{session_id}")
# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """Get a session by ID."""
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    session = await session_manager.get(sid)
    if session is None:
        raise HTTPException(404, "session not found")
    await require_session_access(auth, sid, "read")
    chunks = await context_manager.get_chunks(sid, limit=200, include_embedding=False)
    return {
        "session": session_to_dict(session),
        "history": [_redact_value(h) for h in history_from_chunks(chunks)],
    }


@router.post("/api/v1/sessions/{session_id}/cancel")
async def cancel_session(
    session_id: str, request: Request, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """Cancel the session's active turn through the gateway's prompt cancel seam."""
    # Default single-operator mode (and API-key/notch callers) treats session
    # ids as opaque here and forwards them to the gateway's validated
    # prompt.cancel seam, preserving historical behavior. Team-mode session
    # ACLs still run for OIDC principals and fail closed on invalid ids.
    await require_session_access(auth, session_id, "cancel")
    gateway = getattr(request.app.state, "gateway", None)
    if gateway is None:
        raise HTTPException(503, "RPC gateway not initialized")
    try:
        result = await gateway.call("prompt.cancel", {"sessionId": session_id})
    except RpcError as error:
        status = _rpc_http_status(error.code)
        raise HTTPException(
            status, error.message if status != 500 else "RPC dispatch failed"
        ) from None
    return result if isinstance(result, dict) else {"cancelled": bool(result)}


@router.post("/api/v1/sessions/{session_id}/chat")
@router.post("/api/v1/sessions/{session_id}/prompt")
# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.post("/sessions/{session_id}/prompt")
async def prompt_session(
    session_id: str, req: PromptRequest, auth: AuthContext = Depends(require_operator)
) -> StreamingResponse:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    await require_session_access(auth, sid, "write")
    return await _stream_session(session_id, req)


@router.get("/api/v1/sessions/{session_id}/context")
# legacy alias — preserved per the removal plan in routes/__init__.py; do not remove.
@router.get("/sessions/{session_id}/context")
async def get_context(
    session_id: str,
    limit: int = Query(50, ge=1, le=500),
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    session = await session_manager.get(sid)
    if session is None:
        raise HTTPException(404, "session not found")
    await require_session_access(auth, sid, "read")
    view = await session_context_view(session, limit=limit)
    return {
        "chunks": [context_chunk_to_dict(chunk, include_id=True) for chunk in view.chunks],
        "totalTokens": view.total_tokens,
        "budget": view.budget,
        "goal": redact_secrets(view.goal or "").text,
    }
