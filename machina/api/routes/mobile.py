"""Narrow mobile/PWA facade: sessions, detached turns, replay, approvals.

This router is the only HTTP surface a paired device may use. It intentionally
omits generic JSON-RPC, host credentials, providers, secrets, and resident
grant/kill authority. Every route is scope-gated; operator API keys/OIDC keep
their historical full access.

Turn execution is detached from the HTTP client: ``POST /turns`` starts the
shared turn lifecycle in a tracked background task and returns ``202`` with
the turn id and event cursor. The client then reads
``GET /events?after=<cursor>`` (SSE replay + live), so a dropped phone
connection never cancels the work. Approval decisions reuse the operator
route's exact semantics via ``apply_approval_decision``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from machina.api.auth import AuthContext, require_scope
from machina.api.routes.approvals import apply_approval_decision
from machina.api.routes.models import PromptRequest
from machina.api.routes.shared import _redact_value
from machina.api.routes.streaming import _stream_session
from machina.core.context import context_manager
from machina.core.session import session_manager
from machina.core.turn_events import MAX_READ_LIMIT, latest_seq
from machina.core.turn_events import read as read_events
from machina.gateway.serializers import history_from_chunks, session_to_dict

router = APIRouter()
logger = logging.getLogger(__name__)

EVENT_POLL_SECONDS = 1.0
EVENT_HEARTBEAT_SECONDS = 15.0
MAX_REPLAY_EVENTS = 5_000
#: Strong references for detached turn tasks even if the runtime registry is
#: unavailable (never let the event loop garbage-collect live work).
_DETACHED_TURNS: set[asyncio.Task] = set()


# ─── models ────────────────────────────────────────────────────────────────


class MobileTurnRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20_000)


class MobileResidentPromptRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20_000)


class MobileResolveApprovalRequest(BaseModel):
    requestId: str = Field(..., min_length=1, max_length=64)
    # Optional at the schema level so the shared helper can return the same
    # typed ``approval.ownership_required`` 400 as the operator route.
    sessionId: uuid.UUID | None = None
    verdict: str = Field(..., min_length=1, max_length=16)
    grant: str = Field(default="once", min_length=1, max_length=16)


class MobileResumeApprovalRequest(BaseModel):
    sessionId: uuid.UUID
    turnId: str = Field(..., min_length=1, max_length=100)
    toolArgs: dict[str, Any] = Field(default_factory=dict)


# ─── helpers ───────────────────────────────────────────────────────────────


def _mobile_session(session: Any, resident_id: str | None) -> dict[str, Any]:
    data = _redact_value(session_to_dict(session))
    data["kind"] = "resident" if resident_id and str(session.id) == resident_id else "harness"
    data["agent"] = session.agent_id
    data["executionMode"] = session.execution_mode
    return data


def _frame_payload(chunk: Any) -> dict[str, Any] | None:
    text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


async def _close_iterator(iterator: Any) -> None:
    aclose = getattr(iterator, "aclose", None)
    if callable(aclose):
        with suppress(Exception):
            await aclose()


async def _drain(iterator: Any) -> None:
    """Consume a detached turn stream; its lifecycle persists the events."""
    try:
        async for _chunk in iterator:
            pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("detached mobile turn failed")
    finally:
        await _close_iterator(iterator)


async def _start_detached(
    session_id: uuid.UUID,
    req: PromptRequest,
    *,
    resume: tuple[dict, dict] | None = None,
) -> tuple[str, int]:
    """Start a turn independent of the request and return ``(turn_id, cursor)``."""
    response = await _stream_session(str(session_id), req, resume=resume, persist=True)
    iterator = response.body_iterator
    try:
        first = await anext(iterator)  # type: ignore[arg-type]
        started = _frame_payload(first)
        turn_id = str((started or {}).get("turnId") or "")
        if not turn_id:
            raise HTTPException(500, "turn stream did not report a turn id")
        cursor = await latest_seq(session_id)
    except HTTPException:
        await _close_iterator(iterator)
        raise
    except StopAsyncIteration:
        await _close_iterator(iterator)
        raise HTTPException(500, "turn stream ended before it started") from None
    except BaseException:
        await _close_iterator(iterator)
        raise
    task = asyncio.create_task(_drain(iterator), name=f"mobile-turn-{turn_id}")
    _DETACHED_TURNS.add(task)
    task.add_done_callback(_DETACHED_TURNS.discard)
    try:
        from machina.core.runtime import runtime_services

        runtime_services.track(task)
    except Exception:
        logger.warning("detached turn could not join the runtime registry")
    return turn_id, cursor


# One SSE stream per device (plus one reconnect grace) keeps a phone from
# exhausting server connections while still allowing foreground/background tabs.
_stream_lock = asyncio.Lock()
_stream_counts: dict[str, int] = {}


def _stream_key(auth: AuthContext) -> str:
    return auth.device_id or f"principal:{auth.principal}"


def _stream_cap() -> int:
    try:
        return max(1, int(os.environ.get("MACHINA_MOBILE_MAX_STREAMS", "2")))
    except (TypeError, ValueError):
        return 2


async def _claim_stream(key: str) -> bool:
    async with _stream_lock:
        if _stream_counts.get(key, 0) >= _stream_cap():
            return False
        _stream_counts[key] = _stream_counts.get(key, 0) + 1
        return True


async def _release_stream(key: str) -> None:
    async with _stream_lock:
        remaining = _stream_counts.get(key, 0) - 1
        if remaining > 0:
            _stream_counts[key] = remaining
        else:
            _stream_counts.pop(key, None)


def _uuid_or_400(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None


async def _session_or_404(session_id: uuid.UUID) -> Any:
    session = await session_manager.get(session_id)
    if session is None:
        raise HTTPException(404, "session not found")
    return session


# ─── sessions ──────────────────────────────────────────────────────────────


@router.get("/api/v1/mobile/sessions")
async def mobile_sessions(
    limit: int = Query(20, ge=1, le=100),
    _auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Recent sessions plus Maki, so the phone always has its companion."""
    sessions = await session_manager.list_sessions(limit=limit)
    resident_id: str | None = None
    resident = None
    try:
        from machina.resident import runtime as resident_runtime

        _profile, resident = await resident_runtime.ensure_session()
        resident_id = str(resident.id)
    except Exception as error:
        logger.warning("mobile session list could not load Maki (%s)", type(error).__name__)
    ordered = []
    if resident is not None:
        ordered.append(resident)
    ordered.extend(session for session in sessions if session.id != getattr(resident, "id", None))
    return {
        "sessions": [_mobile_session(session, resident_id) for session in ordered],
        "residentSessionId": resident_id,
    }


@router.get("/api/v1/mobile/sessions/{session_id}/history")
async def mobile_history(
    session_id: str,
    limit: int = Query(200, ge=1, le=500),
    _auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Transcript snapshot plus the event cursor that follows it."""
    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    chunks = await context_manager.get_chunks(sid, limit=limit, include_embedding=False)
    history = _redact_value(history_from_chunks(chunks))
    resident_id = None
    try:
        from machina.resident.store import get_profile

        profile = await get_profile()
        if profile and profile.get("session_id"):
            resident_id = str(profile["session_id"])
    except Exception:
        pass
    return {
        "session": _mobile_session(session, resident_id),
        "history": history,
        "cursor": await latest_seq(sid),
    }


@router.post("/api/v1/mobile/sessions/{session_id}/turns", status_code=202)
async def mobile_turn(
    session_id: str,
    req: MobileTurnRequest,
    _auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Start a detached turn; the HTTP client may disconnect immediately."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    turn_id, cursor = await _start_detached(
        sid,
        PromptRequest(text=req.text, protocolVersion=1, eventFormat="native"),
    )
    return {"sessionId": str(sid), "turnId": turn_id, "cursor": cursor}


# ─── event replay ──────────────────────────────────────────────────────────


@router.get("/api/v1/mobile/sessions/{session_id}/events")
async def mobile_events(
    session_id: str,
    after: int = Query(0, ge=0),
    follow: bool = Query(True),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    auth: AuthContext = Depends(require_scope("events")),
) -> StreamingResponse:
    """SSE replay from ``after`` (or Last-Event-ID), then live polling."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    if after == 0 and last_event_id:
        try:
            after = max(0, int(last_event_id))
        except ValueError:
            pass
    key = _stream_key(auth)
    if not await _claim_stream(key):
        raise HTTPException(
            429,
            "too many event streams for this device",
            headers={"Retry-After": "5"},
        )

    async def event_stream() -> AsyncGenerator[str, None]:
        cursor = after
        last_heartbeat = asyncio.get_running_loop().time()
        try:
            yield "retry: 2000\n\n"
            replayed = 0
            while replayed < MAX_REPLAY_EVENTS:
                rows = await read_events(sid, after=cursor, limit=MAX_READ_LIMIT)
                if not rows:
                    break
                for event in rows:
                    cursor = int(event["seq"])
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                replayed += len(rows)
                if len(rows) < MAX_READ_LIMIT:
                    break
            if not follow:
                return
            while True:
                rows = await read_events(sid, after=cursor, limit=MAX_READ_LIMIT)
                for event in rows:
                    cursor = int(event["seq"])
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                now = asyncio.get_running_loop().time()
                if now - last_heartbeat >= EVENT_HEARTBEAT_SECONDS:
                    last_heartbeat = now
                    yield ": heartbeat\n\n"
                await asyncio.sleep(EVENT_POLL_SECONDS)
        finally:
            await _release_stream(key)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ─── approvals ─────────────────────────────────────────────────────────────


@router.get("/api/v1/mobile/approvals")
async def mobile_approvals(
    sessionId: uuid.UUID | None = Query(default=None),
    _auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Pending human approvals for one session or the recent mobile set."""
    from machina.permissions import store as approval_store

    if sessionId is not None:
        await _session_or_404(sessionId)
        return {"approvals": await approval_store.list_pending(str(sessionId))}
    sessions = await session_manager.list_sessions(limit=20)
    session_ids: list[str] = []
    try:
        from machina.resident import runtime as resident_runtime

        _profile, resident = await resident_runtime.ensure_session()
        session_ids.append(str(resident.id))
    except Exception:
        pass
    session_ids.extend(
        str(session.id) for session in sessions if str(session.id) not in session_ids
    )
    approvals: list[dict[str, Any]] = []
    for identifier in session_ids[:20]:
        approvals.extend(await approval_store.list_pending(identifier))
    approvals.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"approvals": approvals[:50]}


@router.post("/api/v1/mobile/approvals/{request_id}/resolve")
async def mobile_resolve_approval(
    request_id: str,
    req: MobileResolveApprovalRequest,
    auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Resolve with the shared exact ownership/verdict/grant semantics."""
    result = await apply_approval_decision(
        request_id,
        session_id=req.sessionId,
        verdict=req.verdict,
        grant=req.grant,
        principal=auth.principal,
    )
    if result["approval"]["status"] == "approved":
        result["mobileContinuation"] = f"/api/v1/mobile/approvals/{request_id}/resume"
    return result


@router.post("/api/v1/mobile/approvals/{request_id}/resume", status_code=202)
async def mobile_resume_approval(
    request_id: str,
    req: MobileResumeApprovalRequest,
    _auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Continue one approved exact action as a detached turn."""
    from machina.connectors.models import ConnectorError
    from machina.core.approval_resume import matches_approval, resumed_request
    from machina.permissions import store
    from machina.tools.base import registry

    record = await store.get_approval(request_id)
    if record is None:
        raise HTTPException(404, "approval not found")
    if (
        record.get("session_id") != str(req.sessionId)
        or (record.get("turn_id") or "") != req.turnId
    ):
        raise HTTPException(403, "approval origin does not match")
    if record.get("status") != "approved" or record.get("consumed"):
        raise HTTPException(409, {"type": "approval.unavailable", "status": record.get("status")})
    if not record.get("proposal_complete") or not record["proposal"].get("tool"):
        raise HTTPException(409, "reviewable tool proposal required; request fresh approval")
    tool = registry._tools.get(record["proposal"]["tool"])
    if tool is None:
        raise HTTPException(409, "approved tool no longer available")
    try:
        registry._validate_tool_args(tool, req.toolArgs)
        action = await resumed_request(record, req.toolArgs)
    except ValueError:
        raise HTTPException(400, "invalid continuation arguments") from None
    except ConnectorError:
        raise HTTPException(
            409,
            {
                "type": "approval.continuation_unavailable",
                "message": "connector state or arguments changed; request fresh approval",
            },
        ) from None
    if not matches_approval(action, record):
        fresh = await store.create_approval(action, principal="http")
        raise HTTPException(
            409,
            {
                "type": "needs_approval",
                "requestId": fresh["request_id"],
                "reason": "action changed; fresh approval required",
            },
        )
    turn_id, cursor = await _start_detached(
        req.sessionId,
        PromptRequest(text="approval continuation", protocolVersion=1),
        resume=(record, req.toolArgs),
    )
    return {"sessionId": str(req.sessionId), "turnId": turn_id, "cursor": cursor}


# ─── Maki ──────────────────────────────────────────────────────────────────


@router.get("/api/v1/mobile/resident/status")
async def mobile_resident_status(
    _auth: AuthContext = Depends(require_scope("resident:read")),
) -> dict[str, Any]:
    """Maki availability without grants, memory, or desktop authority."""
    from machina.core.turns import turn_active
    from machina.resident import runtime as resident_runtime
    from machina.resident import store as resident_store

    profile, session = await resident_runtime.ensure_session()
    pending = await resident_store.pending_approvals(session_id=str(session.id))
    return {
        "sessionId": str(session.id),
        "name": profile.get("name"),
        "paused": bool(profile.get("paused")),
        "autonomyMode": profile.get("autonomy_mode"),
        "sharedMemory": bool(profile.get("shared_memory")),
        "executionMode": session.execution_mode,
        "model": session.model,
        "provider": session.provider,
        "pendingApprovals": len(pending),
        "turnRunning": await turn_active(session.id),
    }


@router.post("/api/v1/mobile/resident/prompt", status_code=202)
async def mobile_resident_prompt(
    req: MobileResidentPromptRequest,
    _auth: AuthContext = Depends(require_scope("resident:write")),
) -> dict[str, Any]:
    """Send Maki a turn without exposing resident.grant/kill/setup."""
    from machina.resident import runtime as resident_runtime

    _profile, session = await resident_runtime.ensure_session()
    turn_id, cursor = await _start_detached(
        session.id,
        PromptRequest(text=req.text, protocolVersion=1, eventFormat="native"),
    )
    return {"sessionId": str(session.id), "turnId": turn_id, "cursor": cursor}
