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


async def _run_detached(
    session_id: uuid.UUID,
    iterator: Any,
    ready: asyncio.Future[tuple[str, int]],
) -> None:
    """Own the entire generator lifecycle in one task/context.

    Running the first ``anext`` here (not in the request task) keeps the turn
    scope, resume ContextVar, and cleanup in one context, so a phone response
    finishing early can never leak or strand turn state.
    """
    try:
        first = await anext(iterator)  # type: ignore[arg-type]
        started = _frame_payload(first)
        turn_id = str((started or {}).get("turnId") or "")
        if not turn_id:
            raise HTTPException(500, "turn stream did not report a turn id")
        cursor = await latest_seq(session_id)
        if not ready.done():
            ready.set_result((turn_id, cursor))
        async for _chunk in iterator:
            pass
    except asyncio.CancelledError as error:
        if not ready.done():
            ready.set_exception(error)
        raise
    except BaseException as error:
        if not ready.done():
            ready.set_exception(error)
        else:
            logger.exception("detached mobile turn failed")
    finally:
        await _close_iterator(iterator)


async def _start_detached(
    session_id: uuid.UUID,
    req: PromptRequest,
    *,
    resume: tuple[dict, dict] | None = None,
    authority: dict[str, Any] | None = None,
) -> tuple[str, int]:
    """Start a turn independent of the request and return ``(turn_id, cursor)``."""
    response = await _stream_session(
        str(session_id), req, resume=resume, persist=True, authority=authority
    )
    iterator = response.body_iterator
    ready: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()

    def _consume_result(future: asyncio.Future[tuple[str, int]]) -> None:
        # Mark a failure as observed even if the request task was cancelled
        # before awaiting it (no "exception never retrieved" noise).
        if future.done() and not future.cancelled():
            future.exception()

    ready.add_done_callback(_consume_result)
    task = asyncio.create_task(_run_detached(session_id, iterator, ready), name="mobile-turn")
    _DETACHED_TURNS.add(task)
    task.add_done_callback(_DETACHED_TURNS.discard)
    try:
        from machina.core.runtime import runtime_services

        runtime_services.track(task)
    except Exception:
        logger.warning("detached turn could not join the runtime registry")
    try:
        turn_id, cursor = await ready
    except BaseException:
        # Rejected before acceptance (client disconnect, claim error, no turn
        # id): never leave a turn running that the client never learned about.
        if not task.done():
            task.cancel()
        raise
    return turn_id, cursor


# One SSE stream per device (plus one reconnect grace) keeps a phone from
# exhausting server connections while still allowing foreground/background tabs.
# All mutations happen on the event loop with no await between check and
# increment, so a plain dict is atomic here (and a disconnect cannot strand a
# half-acquired async lock).
_stream_counts: dict[str, int] = {}


def _stream_key(auth: AuthContext) -> str:
    return auth.device_id or f"principal:{auth.principal}"


def _stream_cap() -> int:
    try:
        return max(1, int(os.environ.get("MACHINA_MOBILE_MAX_STREAMS", "2")))
    except (TypeError, ValueError):
        return 2


def _claim_stream(key: str) -> bool:
    if _stream_counts.get(key, 0) >= _stream_cap():
        return False
    _stream_counts[key] = _stream_counts.get(key, 0) + 1
    return True


def _release_stream(key: str) -> None:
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


async def _resident_session_id() -> str | None:
    """Maki's current session id without creating a resident (F1)."""
    try:
        from machina.resident.store import get_profile

        profile = await get_profile()
    except Exception as error:
        logger.warning("could not load resident profile (%s)", type(error).__name__)
        return None
    if profile and profile.get("session_id"):
        return str(profile["session_id"])
    return None


def _device_authority(auth: AuthContext) -> dict[str, Any] | None:
    """A paired device can never raise the session above ``ask`` (F2).

    Execution-time authority is intersected with session/agent authority by
    ``merge_authority`` + ``check_mode_cap``; this overlay only ever narrows.
    Approval resume is intentionally not capped here (one digest-bound exact
    action, revalidated). Operators are not devices and keep existing authority.
    """
    if auth.is_device:
        return {"max_mode": "ask"}
    return None


async def _history_snapshot(sid: uuid.UUID, *, limit: int) -> tuple[list[Any], int]:
    """Read transcript + event cursor atomically (F3).

    One ``REPEATABLE READ`` transaction on one connection reads ``MAX(seq)``
    from ``turn_events`` and the newest ``context_chunks`` at the same snapshot
    boundary, decoded via ``context_manager._row_to_chunk``. No event appended
    between two reads can be skipped, and no chunk written between them can
    slip past the cursor.
    """
    from machina.db.connection import db

    if not db.connected:
        # No DB: no replay cursor exists; transcript read is the snapshot.
        chunks = await context_manager.get_chunks(sid, limit=limit, include_embedding=False)
        return chunks, 0
    async with db.acquire() as connection:
        async with connection.transaction(isolation="repeatable_read"):
            cursor = int(
                await connection.fetchval(
                    "SELECT COALESCE(MAX(seq), 0) FROM turn_events WHERE session_id = $1",
                    sid,
                )
                or 0
            )
            rows = await connection.fetch(
                """SELECT id, session_id, agent_id, chunk_type, payload_msgpack,
                          token_count, NULL::vector AS embedding, created_at,
                          accessed_at, document_source
                   FROM context_chunks
                   WHERE session_id = $1
                   ORDER BY created_at DESC, event_seq DESC NULLS LAST, id DESC
                   LIMIT $2""",
                sid,
                max(1, int(limit)),
            )
    chunks = [context_manager._row_to_chunk(row) for row in rows]
    return chunks, cursor


def _prompt_text(value: str) -> str:
    text = value.strip()
    if not text:
        raise HTTPException(400, "text must be a non-empty string")
    return text


async def _session_or_404(session_id: uuid.UUID) -> Any:
    # Fresh read: turn admission must see the current bridged/native state.
    session = await session_manager.get_fresh(session_id)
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
    chunks, cursor = await _history_snapshot(sid, limit=limit)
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
        # Cursor and transcript are read from one repeatable-read snapshot
        # (F3): no event between them can be skipped. Clients replay
        # ``GET /events?after=cursor`` and dedupe by seq.
        "cursor": cursor,
    }


@router.post("/api/v1/mobile/sessions/{session_id}/turns", status_code=202)
async def mobile_turn(
    session_id: str,
    req: MobileTurnRequest,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Start a detached turn; the HTTP client may disconnect immediately."""
    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    if isinstance(getattr(session, "state", None), dict) and session.state.get("harness_platform"):
        # Bridged child chats forward prompts to an external Harness. Running
        # a native agent here would silently diverge from that project.
        raise HTTPException(
            409,
            "this session is bridged from an external Harness; open it there",
        )
    # F1: prompting Maki is `resident:write`, not a side effect of `chat`.
    resident_id = await _resident_session_id()
    if resident_id is not None and str(sid) == resident_id:
        if "resident:write" not in auth.scopes:
            raise HTTPException(
                403,
                "prompting Maki requires the resident:write scope; "
                "use POST /api/v1/mobile/resident/prompt",
            )
    # F2: a paired device can never inherit a full-mode session's
    # no-approval host authority. Reject full-mode sessions outright for a
    # generic device turn; operators are unaffected.
    if auth.is_device and str(getattr(session, "execution_mode", "ask") or "ask").lower() == "full":
        raise HTTPException(
            403,
            "a paired device cannot drive a full-mode session; "
            "the session must not grant no-approval host authority",
        )
    turn_id, cursor = await _start_detached(
        sid,
        PromptRequest(text=_prompt_text(req.text), protocolVersion=1, eventFormat="native"),
        authority=_device_authority(auth),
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
    # F4: cursor is max(query, valid Last-Event-ID); a malformed header is a
    # 400, never silently treated as after=0. A browser reconnect to the same
    # URL plus Last-Event-ID cannot replay already-seen events.
    if last_event_id:
        try:
            header_cursor = int(last_event_id)
        except ValueError:
            raise HTTPException(400, "malformed Last-Event-ID header") from None
        if header_cursor < 0:
            raise HTTPException(400, "malformed Last-Event-ID header")
        after = max(after, header_cursor)
    key = _stream_key(auth)
    # F7: pre-check cap WITHOUT incrementing; the slot is claimed only when
    # the generator actually starts (and released in its finally). An
    # unstarted response cannot leak a slot.
    if _stream_counts.get(key, 0) >= _stream_cap():
        raise HTTPException(
            429,
            "too many event streams for this device",
            headers={"Retry-After": "5"},
        )

    async def event_stream() -> AsyncGenerator[str, None]:
        if not _claim_stream(key):
            return
        cursor = after
        last_heartbeat = asyncio.get_running_loop().time()
        last_revocation_check = last_heartbeat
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
                if auth.device_id and now - last_revocation_check >= 15.0:
                    # A revoked phone must not keep an already-open stream.
                    last_revocation_check = now
                    from machina.api.device_tokens import device_active

                    if not await device_active(auth.device_id):
                        return
                if now - last_heartbeat >= EVENT_HEARTBEAT_SECONDS:
                    last_heartbeat = now
                    yield ": heartbeat\n\n"
                await asyncio.sleep(EVENT_POLL_SECONDS)
        finally:
            _release_stream(key)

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
    from machina.resident import store as resident_store

    if sessionId is not None:
        await _session_or_404(sessionId)
        return {"approvals": await approval_store.list_pending(str(sessionId))}
    sessions = await session_manager.list_sessions(limit=20)
    session_ids: list[str] = []
    approvals: list[dict[str, Any]] = []
    try:
        from machina.resident import runtime as resident_runtime

        _profile, resident = await resident_runtime.ensure_session()
        resident_id = str(resident.id)
        session_ids.append(resident_id)
        # Maki's delegated workers are part of the companion surface even when
        # they fall outside the recent-session page.
        approvals.extend(await resident_store.family_pending_approvals(resident_id))
    except Exception as error:
        logger.warning("mobile approval list could not load Maki (%s)", type(error).__name__)
    session_ids.extend(
        str(session.id) for session in sessions if str(session.id) not in session_ids
    )
    # One grouped query for every recent session instead of one per session.
    approvals.extend(await resident_store.pending_approvals_for_sessions(session_ids))
    unique: dict[str, dict[str, Any]] = {}
    for item in approvals:
        unique.setdefault(str(item.get("request_id") or ""), item)
    ordered = sorted(
        unique.values(), key=lambda item: str(item.get("created_at") or ""), reverse=True
    )
    return {"approvals": ordered[:50]}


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
    # Include delegated workers, matching the desktop resident status count.
    pending = await resident_store.family_pending_approvals(str(session.id))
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
    auth: AuthContext = Depends(require_scope("resident:write")),
) -> dict[str, Any]:
    """Send Maki a turn without exposing resident.grant/kill/setup."""
    from machina.resident import runtime as resident_runtime

    _profile, session = await resident_runtime.ensure_session()
    turn_id, cursor = await _start_detached(
        session.id,
        PromptRequest(text=_prompt_text(req.text), protocolVersion=1, eventFormat="native"),
        # F2: a paired device cannot lift Maki above ask-mode; one digest-
        # bound approval is still required for sensitive actions. Capped
        # without widening session/agent authority. Resident prompt already
        # requires resident:write.
        authority=_device_authority(auth),
    )
    return {"sessionId": str(session.id), "turnId": turn_id, "cursor": cursor}
