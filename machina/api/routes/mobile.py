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

from machina.api import turn_control
from machina.api.auth import AuthContext, require_scope
from machina.api.routes.approvals import apply_approval_decision
from machina.api.routes.models import PromptRequest
from machina.api.routes.shared import _redact_value
from machina.api.routes.streaming import (  # noqa: F401 - durable turns/tests patch this seam
    _stream_session,
)
from machina.core import turn_events
from machina.core.context import context_manager
from machina.core.hosted_workspace import normalize_hosted_workspace
from machina.core.sandbox_mode import SandboxReadiness, current_sandbox_readiness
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


class MobileCreateSessionRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    executionMode: str | None = Field(default=None, max_length=20)
    workspace: str | None = Field(default=None, max_length=500)


class MobileUpdateSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class MobileModeRequest(BaseModel):
    mode: str = Field(..., min_length=1, max_length=20)


class MobileCancelRequest(BaseModel):
    turnId: str | None = Field(default=None, max_length=64)


class MobileSteerRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20_000)


# ─── helpers ───────────────────────────────────────────────────────────────


def _empty_activity() -> dict[str, Any]:
    return {
        "running": False,
        "activeTurnId": None,
        "pendingApprovals": 0,
        "lastEventSeq": 0,
        "queuedSteering": 0,
    }


def _mobile_session(
    session: Any,
    resident_id: str | None,
    activity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = _redact_value(session_to_dict(session))
    data["kind"] = "resident" if resident_id and str(session.id) == resident_id else "harness"
    data["agent"] = session.agent_id
    data["executionMode"] = session.execution_mode
    data.update(activity or _empty_activity())
    return data


async def _activity_map(sessions: list[Any]) -> dict[str, dict[str, Any]]:
    """Bounded per-session status for multi-session clients (one query each)."""
    ids = [session.id for session in sessions]
    active = turn_control.active_snapshot()
    result: dict[str, dict[str, Any]] = {}
    for session in sessions:
        entry = _empty_activity()
        snap = active.get(str(session.id))
        if snap:
            entry["activeTurnId"] = snap.get("turnId")
        result[str(session.id)] = entry
    if not ids:
        return result
    from machina.db.connection import db as _db

    if not _db.connected:
        for entry in result.values():
            entry["running"] = bool(entry["activeTurnId"])
        return result
    try:
        claim_rows = await _db.fetch(
            """SELECT id, claim_owner FROM sessions
               WHERE id = ANY($1::uuid[]) AND claim_kind = 'turn'
                 AND claim_owner IS NOT NULL
                 AND (claim_expires_at IS NULL OR claim_expires_at > now())""",
            ids,
        )
        for row in claim_rows:
            entry = result.get(str(row["id"]))
            if entry is None:
                continue
            entry["running"] = True
            parts = str(row["claim_owner"] or "").split(":")
            if len(parts) >= 3 and parts[0] == "turn" and parts[1]:
                entry["activeTurnId"] = entry["activeTurnId"] or parts[1]
    except Exception as error:
        logger.warning("mobile activity could not read turn claims (%s)", type(error).__name__)
    for key, sql in (
        (
            "pendingApprovals",
            """SELECT session_id, count(*) AS n FROM permission_approvals
             WHERE session_id = ANY($1::uuid[]) AND status = 'pending' GROUP BY session_id""",
        ),
        (
            "lastEventSeq",
            """SELECT session_id, COALESCE(MAX(seq), 0) AS n FROM turn_events
             WHERE session_id = ANY($1::uuid[]) GROUP BY session_id""",
        ),
        (
            "queuedSteering",
            """SELECT session_id, count(*) AS n FROM session_steering
             WHERE session_id = ANY($1::uuid[]) GROUP BY session_id""",
        ),
    ):
        try:
            rows = await _db.fetch(sql, ids)
        except Exception as error:
            logger.debug("mobile activity query %s unavailable (%s)", key, type(error).__name__)
            continue
        for row in rows:
            entry = result.get(str(row["session_id"]))
            if entry is not None:
                entry[key] = int(row["n"] or 0)
    return result


def _validated_mode(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if value not in {"ask", "workspace", "sandbox", "full"}:
        raise HTTPException(400, "mode must be ask|workspace|sandbox|full")
    return value


def _check_mode_request(auth: AuthContext, mode: str, *, current: str | None = None) -> None:
    """Device tokens may only use ask or explicitly-scoped sandbox sessions."""
    if not auth.is_device:
        return
    if current == "full":
        raise HTTPException(403, "a paired device cannot change a full-mode session")
    if mode == "full":
        raise HTTPException(403, "a paired device cannot enable full-mode host authority")
    if mode == "workspace":
        raise HTTPException(403, "paired devices can use ask or sandbox sessions")
    if mode == "sandbox" and "sandbox" not in auth.scopes:
        raise HTTPException(403, "driving a sandbox session requires the sandbox scope")


def _sandbox_unavailable(readiness: SandboxReadiness) -> HTTPException:
    return HTTPException(
        409,
        {
            "type": "sandbox.unavailable",
            "message": readiness.reason or "sandbox isolation is unavailable",
            "reason": readiness.reason,
            "backend": readiness.backend,
            "state": readiness.state,
            "isolation": readiness.isolation,
        },
    )


async def _require_sandbox_ready() -> SandboxReadiness:
    readiness = await current_sandbox_readiness()
    if not readiness.ready:
        raise _sandbox_unavailable(readiness)
    return readiness


async def _apply_session_mode(session: Any, mode: str) -> Any:
    """Activate a session-local mode under the shared mutation claim."""
    from machina.core.session_mode import activate_durable_mode, set_session_mode
    from machina.core.turns import mutation_scope
    from machina.db.connection import db as _db

    async with mutation_scope(session.id) as token:
        if token is None:
            raise HTTPException(409, "stop the running reply before changing this session")
        if _db.connected:
            try:
                await activate_durable_mode(str(session.id), session.agent_id, mode)
            except ValueError as error:
                raise HTTPException(400, str(error)) from None
        else:
            set_session_mode(str(session.id), mode)
            if mode == "full":
                from machina.permissions import store as _store

                await _store.save_grant(
                    {
                        "session_id": str(session.id),
                        "agent_id": session.agent_id,
                        "mode": "full",
                        "capability": "session",
                        "scope_path": None,
                        "scope_type": "file",
                        "grant_kind": "session",
                        "digest": "full-mode-session",
                    }
                )
        updated = await session_manager.get_fresh(session.id)
    if updated is None:
        raise HTTPException(404, "session not found")
    return updated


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


def _durable_http_error(error: Any) -> HTTPException:
    status = int(getattr(error, "http_status", 400) or 400)
    code = str(getattr(error, "code", "turn.error"))
    detail = str(error)
    if status == 404:
        return HTTPException(404, detail)
    return HTTPException(status, {"type": code, "message": detail})


async def _start_detached(
    session_id: uuid.UUID,
    req: PromptRequest,
    *,
    resume: tuple[dict, dict] | None = None,
    authority: dict[str, Any] | None = None,
    principal: str = "",
    device_id: str | None = None,
    idempotency_key: str | None = None,
) -> tuple[str, int]:
    """Submit a durable, claim-backed turn and return ``(turn_id, cursor)``.

    The row is persisted before any task starts; the execution task drains the
    shared ``_stream_session`` lifecycle (which owns the session claim,
    approval pauses, cancellation, and replay events).  Duplicate submissions
    with the same ``Idempotency-Key`` return the original turn id and never
    enqueue a second run.
    """
    from machina.control_plane import durable_turns

    try:
        submitted = await durable_turns.submit_turn(
            session_id,
            req.text,
            principal=principal,
            device_id=device_id,
            authority=authority,
            resume=resume,
            protocol_version=req.protocolVersion,
            event_format=req.eventFormat,
            idempotency_key=idempotency_key,
        )
    except durable_turns.DurableTurnError as error:
        raise _durable_http_error(error) from None
    row_id = str(submitted["turnId"])
    duplicate = bool(submitted.get("duplicate"))
    if duplicate and submitted.get("status") in durable_turns.TERMINAL_STATUSES:
        return row_id, int(submitted.get("cursor") or 0)
    if duplicate and submitted.get("status") == "running":
        # Already executing under this process; report its id and current cursor.
        from machina.core.turn_events import latest_seq

        return row_id, await latest_seq(session_id)
    try:
        task, ready = await durable_turns.start_row(row_id)
    except durable_turns.DurableTurnError as error:
        raise _durable_http_error(error) from None
    if task is not None:
        _DETACHED_TURNS.add(task)
        task.add_done_callback(_DETACHED_TURNS.discard)
        try:
            from machina.core.runtime import runtime_services

            runtime_services.track(task)
        except Exception:
            logger.warning("detached turn could not join the runtime registry")
    if duplicate and submitted.get("status") == "queued":
        # A concurrent duplicate may have started this queued row; wait for its
        # first frame when we own the start, otherwise fall back to the cursor.
        try:
            turn_id, cursor = await asyncio.wait_for(asyncio.shield(ready), timeout=10.0)
            return turn_id, cursor
        except Exception:
            from machina.core.turn_events import latest_seq

            return row_id, await latest_seq(session_id)
    try:
        turn_id, cursor = await ready
    except BaseException:
        if task is not None and not task.done():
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


def _auth_method(auth: AuthContext) -> str:
    if auth.method == "api_key":
        return "api_key"
    if auth.method == "notch":
        return "notch"
    return "oidc"


async def _require_session_access(auth: AuthContext, session_id: uuid.UUID, action: str) -> None:
    """Team-mode per-principal session isolation (single-operator is a no-op)."""
    try:
        from machina.control_plane import team as team_pure
        from machina.control_plane.team_store import team_store

        access = await team_store.session_access(
            session_id, principal=auth.principal, method=_auth_method(auth)
        )
    except Exception as error:
        logger.warning("mobile session access check failed (%s)", type(error).__name__)
        raise HTTPException(404, "session not found") from None
    if not team_pure.access_satisfies(access, action):
        raise HTTPException(404, "session not found")


async def _visible_sessions(auth: AuthContext, limit: int) -> list[Any]:
    from machina.control_plane.team_store import team_store

    sessions = await session_manager.list_sessions(limit=limit)
    try:
        visible = await team_store.visible_session_ids(auth.principal, _auth_method(auth))
    except Exception:
        visible = None
    if visible is None:
        return sessions
    return [session for session in sessions if session.id in visible]


# ─── sessions ──────────────────────────────────────────────────────────────


@router.get("/api/v1/mobile/sessions")
async def mobile_sessions(
    limit: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Recent sessions plus Maki, so the phone always has its companion."""
    sessions = await _visible_sessions(auth, limit)
    resident_id: str | None = None
    resident = None
    try:
        from machina.resident import runtime as resident_runtime

        _profile, resident = await resident_runtime.ensure_session()
        resident_id = str(resident.id)
    except Exception as error:
        logger.warning("mobile session list could not load Maki (%s)", type(error).__name__)
    from machina.control_plane import team as team_pure
    from machina.control_plane.team_store import team_store

    try:
        access = await team_store.session_access(
            resident.id, principal=auth.principal, method=_auth_method(auth)
        )
    except Exception:
        access = "manage" if auth.method == "api_key" else "none"
    ordered = []
    if resident is not None and team_pure.access_satisfies(access, "read"):
        ordered.append(resident)
    ordered.extend(session for session in sessions if session.id != getattr(resident, "id", None))
    activity = await _activity_map(ordered)
    return {
        "sessions": [
            _mobile_session(session, resident_id, activity.get(str(session.id)))
            for session in ordered
        ],
        "residentSessionId": resident_id,
    }


@router.get("/api/v1/mobile/sessions/{session_id}/history")
async def mobile_history(
    session_id: str,
    limit: int = Query(200, ge=1, le=500),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Transcript snapshot plus the event cursor that follows it."""
    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    await _require_session_access(auth, sid, "read")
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
    activity = await _activity_map([session])
    return {
        "session": _mobile_session(session, resident_id, activity.get(str(session.id))),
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
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Start a durable detached turn; the HTTP client may disconnect immediately."""
    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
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
    effective_mode = str(getattr(session, "execution_mode", "ask") or "ask").lower()
    if auth.is_device and effective_mode == "full":
        raise HTTPException(
            403,
            "a paired device cannot drive a full-mode session; "
            "the session must not grant no-approval host authority",
        )
    authority = _device_authority(auth)
    if effective_mode == "sandbox":
        # Fail closed for every caller: a sandbox session may only run while
        # an isolated backend is actually available. Never downgrade to host.
        if auth.is_device:
            if "sandbox" not in auth.scopes:
                raise HTTPException(403, "driving a sandbox session requires the sandbox scope")
            authority = {"max_mode": "sandbox", "terminal_backend": "sandbox"}
        await _require_sandbox_ready()
    turn_id, cursor = await _start_detached(
        sid,
        PromptRequest(text=_prompt_text(req.text), protocolVersion=1, eventFormat="native"),
        authority=authority,
        principal=auth.principal,
        device_id=auth.device_id,
        idempotency_key=idempotency_key,
    )
    return {"sessionId": str(sid), "turnId": turn_id, "cursor": cursor}


@router.get("/api/v1/mobile/sessions/{session_id}/turns")
async def mobile_turns(
    session_id: str,
    limit: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Durable detached-turn status for this session (newest first)."""
    from machina.control_plane import durable_turns

    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "read")
    rows = await durable_turns.list_turns(sid, limit=limit)
    public = [{key: value for key, value in row.items() if key != "authority"} for row in rows]
    return {"sessionId": str(sid), "turns": public}


@router.get("/api/v1/mobile/turns/{turn_id}")
async def mobile_turn_status(
    turn_id: str,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """One durable detached-turn status (session-scoped access enforced)."""
    from machina.control_plane import durable_turns

    row = await durable_turns.get_turn(turn_id)
    if row is None or not row.get("sessionId"):
        raise HTTPException(404, "turn not found")
    sid = uuid.UUID(str(row["sessionId"]))
    await _require_session_access(auth, sid, "read")
    return {"turn": {key: value for key, value in row.items() if key != "authority"}}


@router.post("/api/v1/mobile/sessions/{session_id}/turns/{turn_id}/cancel")
async def mobile_cancel_turn(
    session_id: str,
    turn_id: str,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Cancel one queued/running durable turn owned by this session."""
    from machina.control_plane import durable_turns

    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    explicit = None if turn_id in ("current", "latest") else turn_id[:64]
    try:
        row = await durable_turns.cancel_turn(
            sid, turn_id=explicit, reason="cancelled by mobile client"
        )
    except durable_turns.DurableTurnError as error:
        raise _durable_http_error(error) from None
    return {"sessionId": str(sid), "turn": row}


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
    await _require_session_access(auth, sid, "read")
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
    auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Pending human approvals for one session or the recent mobile set."""
    from machina.permissions import store as approval_store
    from machina.resident import store as resident_store

    if sessionId is not None:
        await _session_or_404(sessionId)
        await _require_session_access(auth, sessionId, "read")
        return {"approvals": await approval_store.list_pending(str(sessionId))}
    sessions = await _visible_sessions(auth, 20)
    session_ids: list[str] = []
    approvals: list[dict[str, Any]] = []
    try:
        from machina.resident import runtime as resident_runtime

        _profile, resident = await resident_runtime.ensure_session()
        resident_id = str(resident.id)
        access = await _mobile_access_or_none(auth, resident.id)
        if access is not None:
            session_ids.append(resident_id)
            # Maki's delegated workers are part of the companion surface even
            # when they fall outside the recent-session page.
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


async def _mobile_access_or_none(auth: AuthContext, session_id: uuid.UUID) -> str | None:
    try:
        from machina.control_plane import team as team_pure
        from machina.control_plane.team_store import team_store

        access = await team_store.session_access(
            session_id, principal=auth.principal, method=_auth_method(auth)
        )
    except Exception:
        return None
    return access if team_pure.access_satisfies(access, "read") else None


@router.post("/api/v1/mobile/approvals/{request_id}/resolve")
async def mobile_resolve_approval(
    request_id: str,
    req: MobileResolveApprovalRequest,
    auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Resolve with the shared exact ownership/verdict/grant semantics."""
    from machina.control_plane import team as team_pure
    from machina.control_plane.team_store import team_store
    from machina.permissions import store as approval_store

    record = await approval_store.get_approval(request_id)
    if record is not None and record.get("session_id"):
        try:
            approval_sid = uuid.UUID(str(record["session_id"]))
        except ValueError:
            raise HTTPException(404, "approval not found") from None
        access = await team_store.session_access(
            approval_sid, principal=auth.principal, method=_auth_method(auth)
        )
        if not team_pure.access_satisfies(access, "approval"):
            raise HTTPException(404, "approval not found")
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
    auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Continue one approved exact action as a detached turn."""
    from machina.connectors.models import ConnectorError
    from machina.core.approval_resume import matches_approval, resumed_request
    from machina.permissions import store
    from machina.tools.base import registry

    record = await store.get_approval(request_id)
    if record is None:
        raise HTTPException(404, "approval not found")
    await _require_session_access(auth, req.sessionId, "write")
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
        principal=auth.principal,
        device_id=auth.device_id,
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
    from machina.resident import budgets

    budget = await budgets.snapshot_or_unavailable()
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
        "budget": budget,
    }


@router.post("/api/v1/mobile/resident/prompt", status_code=202)
async def mobile_resident_prompt(
    req: MobileResidentPromptRequest,
    auth: AuthContext = Depends(require_scope("resident:write")),
) -> dict[str, Any]:
    """Send Maki a turn without exposing resident.grant/kill/setup."""
    from machina.resident import runtime as resident_runtime

    _profile, session = await resident_runtime.ensure_session()
    from machina.control_plane import team as team_pure
    from machina.control_plane.team_store import team_store

    access = await team_store.session_access(
        session.id, principal=auth.principal, method=_auth_method(auth)
    )
    if not team_pure.access_satisfies(access, "write"):
        raise HTTPException(403, "you do not have access to this resident session")
    turn_id, cursor = await _start_detached(
        session.id,
        PromptRequest(text=_prompt_text(req.text), protocolVersion=1, eventFormat="native"),
        # F2: a paired device cannot lift Maki above ask-mode; one digest-
        # bound approval is still required for sensitive actions. Capped
        # without widening session/agent authority. Resident prompt already
        # requires resident:write.
        authority=_device_authority(auth),
        principal=auth.principal,
        device_id=auth.device_id,
    )
    return {"sessionId": str(session.id), "turnId": turn_id, "cursor": cursor}


# ─── Private resident surface: receipts, voice ───────────────────────────────


@router.get("/api/v1/mobile/resident/receipts")
async def mobile_resident_receipts(
    limit: int = Query(20, ge=1, le=50),
    afterSeq: int = Query(0, ge=0),
    kind: str | None = Query(default=None, max_length=40),
    _auth: AuthContext = Depends(require_scope("resident:read")),
) -> dict[str, Any]:
    """Redacted resident receipt summaries for paired devices (read-only)."""
    from machina.resident import receipts

    if kind is not None and kind not in receipts.RECEIPT_KINDS:
        raise HTTPException(400, "unknown receipt kind")
    rows = await receipts.list_receipts(kind=kind, limit=limit, after_seq=afterSeq, summaries=True)
    total = await receipts.count_receipts()
    return {
        "receipts": rows,
        "count": total,
        "redactedByDefault": True,
        "exportVia": "machina resident receipts export",
    }


@router.get("/api/v1/mobile/resident/voice")
async def mobile_resident_voice(
    _auth: AuthContext = Depends(require_scope("resident:read")),
) -> dict[str, Any]:
    """Local voice capabilities/preferences (no audio is captured or stored)."""
    from machina.resident import voice

    return await voice.status()


@router.get("/api/v1/mobile/resident/voice/preferences")
async def mobile_resident_voice_preferences_alias(
    _auth: AuthContext = Depends(require_scope("resident:read")),
) -> dict[str, Any]:
    from machina.resident import voice

    return await voice.status()


# ─── Governed channel outbox: explicit approval then explicit send ───────────


def _mobile_channel_error(error: BaseException) -> HTTPException:
    from machina.resident.channels.adapters import ChannelDenied, ChannelUnavailable

    if isinstance(error, ChannelDenied):
        receipt = error.receipt if isinstance(error.receipt, dict) else {}
        payload = receipt.get("payload") if isinstance(receipt.get("payload"), dict) else {}
        return HTTPException(
            error.status_code,
            {"reason": error.reason, "receiptId": payload.get("receiptId")},
        )
    if isinstance(error, ChannelUnavailable):
        return HTTPException(error.status_code, {"reason": error.reason, "failClosed": True})
    return HTTPException(503, {"reason": "channel_service_unavailable", "failClosed": True})


@router.get("/api/v1/mobile/resident/outbox")
async def mobile_resident_outbox(
    _auth: AuthContext = Depends(require_scope("resident:read")),
) -> dict[str, Any]:
    """Redacted outbound channel rows and explicit approval/send state.

    Stale in-flight rows are reconciled to ``unknown`` (never resent) first.
    Bodies, recipient addresses, and credentials are never returned.
    """
    from machina.resident.channels import service

    try:
        return await service.list_outbox_status()
    except Exception as error:
        logger.warning("mobile outbox list failed (%s)", type(error).__name__)
        raise _mobile_channel_error(error) from None


@router.post("/api/v1/mobile/resident/outbox/{outbox_id}/execute")
async def mobile_resident_outbox_execute(
    outbox_id: str,
    _auth: AuthContext = Depends(require_scope("approve")),
) -> dict[str, Any]:
    """Explicitly send one already human-approved outbound row through the governed path.

    Requires the ``approve`` device scope. The server still verifies the
    recorded human approval, exact digest, live approval TTL, single-claim,
    budget/cooldown/pause/vault gates, configured transport, and receipts.
    Unknown outcomes are returned as ``status=unknown`` and never retried.
    """
    from machina.resident.channels import service

    try:
        return await service.execute_outbound(outbox_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    except Exception as error:
        raise _mobile_channel_error(error) from None


# ─── hosting meta / multi-session controls ─────────────────────────────────

_ALL_MODES = ("ask", "workspace", "sandbox", "full")


@router.get("/api/v1/mobile/meta")
async def mobile_meta(auth: AuthContext = Depends(require_scope("chat"))) -> dict[str, Any]:
    """Capabilities and safe settings for the hosted web/mobile client.

    Read-only. Never returns secrets, provider keys, MCP environment maps, or
    host-control authority. A paired device sees only the modes its scopes
    actually allow; sandbox readiness is reported honestly so the client can
    disable the option instead of pretending.
    """
    from machina import __version__
    from machina.core.config import config
    from machina.core.execution_context import configured_workspace

    readiness = await current_sandbox_readiness()
    configured_default = str(config.get("execution_mode") or "ask").lower()
    if auth.is_device:
        allowed = ["ask"] + (["sandbox"] if "sandbox" in auth.scopes else [])
        default = configured_default if configured_default in allowed else "ask"
    else:
        allowed = list(_ALL_MODES)
        default = configured_default if configured_default in _ALL_MODES else "ask"
    device: dict[str, Any] | None = None
    if auth.device_id:
        from machina.api.device_tokens import DeviceStoreUnavailable, get_device

        try:
            device = await get_device(auth.device_id)
        except DeviceStoreUnavailable as error:
            logger.warning("mobile meta could not load device (%s)", type(error).__name__)
    mcp: list[dict[str, Any]] = []
    try:
        from machina.core.runtime import runtime_services

        listed = await runtime_services.get_connector_service().list()
        for item in listed[:50]:
            mcp.append(
                {
                    "id": item.get("id"),
                    "displayName": item.get("display_name") or item.get("id"),
                    "kind": item.get("kind"),
                    "enabled": bool(item.get("enabled")),
                    "transport": item.get("transport"),
                    "state": item.get("state") or "disconnected",
                    "serverName": item.get("server_name") or "",
                    "error": item.get("error") or "",
                }
            )
        mcp = _redact_value(mcp)
    except Exception as error:
        logger.warning("mobile meta could not list MCP connectors (%s)", type(error).__name__)
    try:
        root = str(configured_workspace())
    except Exception:
        root = ""
    return {
        "version": __version__,
        "principal": None if auth.is_device else auth.principal,
        "authMethod": auth.method,
        "operator": not auth.is_device,
        "scopes": sorted(auth.scopes),
        "device": device,
        "modes": {"allowed": allowed, "default": default},
        "sandbox": readiness.as_dict(),
        "workspace": {"root": root},
        "model": {
            "provider": str(config.get("provider") or ""),
            "model": str(config.get("model") or ""),
        },
        "mcp": mcp,
    }


@router.post("/api/v1/mobile/sessions", status_code=201)
async def mobile_create_session(
    req: MobileCreateSessionRequest,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Create a session with an explicit, server-validated execution mode."""
    from machina.core.session_service import (
        SessionCreateError,
        SessionCreateSpec,
        session_service,
    )

    mode = _validated_mode(req.executionMode or "ask")
    _check_mode_request(auth, mode)
    readiness: SandboxReadiness | None = None
    if mode == "sandbox":
        readiness = await _require_sandbox_ready()
    try:
        workspace_pin = normalize_hosted_workspace(req.workspace, allow_absolute=not auth.is_device)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    title = req.title.strip()[:200] if isinstance(req.title, str) and req.title.strip() else None
    try:
        session = await session_service.create(
            SessionCreateSpec(title=title, desktop_workspace_root=workspace_pin)
        )
    except SessionCreateError as error:
        raise HTTPException(400, error.message) from None
    try:
        session = await _apply_session_mode(session, mode)
    except HTTPException:
        # Do not leave a half-created session in an unintended inherited mode.
        try:
            await session_service.delete(session.id)
        except Exception:
            pass
        raise
    except Exception:
        try:
            await session_service.delete(session.id)
        except Exception:
            pass
        raise HTTPException(500, "could not activate the requested execution mode") from None
    resident_id = await _resident_session_id()
    activity = await _activity_map([session])
    return {
        "session": _mobile_session(session, resident_id, activity.get(str(session.id))),
        "sandbox": readiness.as_dict() if readiness is not None else None,
    }


@router.patch("/api/v1/mobile/sessions/{session_id}")
async def mobile_update_session(
    session_id: str,
    req: MobileUpdateSessionRequest,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Rename a session (rejected while a turn owns it)."""
    from machina.core.session_service import (
        SessionBusyError,
        SessionUpdateError,
        SessionUpdateSpec,
        session_service,
    )

    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    title = req.title.strip()
    if not title:
        raise HTTPException(400, "title must not be blank")
    try:
        updated = await session_service.update(sid, SessionUpdateSpec(title=title))
    except SessionBusyError:
        raise HTTPException(409, "stop the running reply before renaming this session") from None
    except SessionUpdateError as error:
        raise HTTPException(400, error.message) from None
    if updated is None:
        raise HTTPException(404, "session not found")
    activity = await _activity_map([updated])
    return {
        "session": _mobile_session(
            updated, await _resident_session_id(), activity.get(str(updated.id))
        )
    }


@router.post("/api/v1/mobile/sessions/{session_id}/mode")
async def mobile_set_mode(
    session_id: str,
    req: MobileModeRequest,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Switch one session's execution mode with server-side sandbox checks."""
    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    mode = _validated_mode(req.mode)
    current = str(getattr(session, "execution_mode", "ask") or "ask").lower()
    resident_id = await _resident_session_id()
    if resident_id is not None and str(sid) == resident_id:
        raise HTTPException(403, "Maki's execution mode is managed on the host")
    _check_mode_request(auth, mode, current=current)
    readiness: SandboxReadiness | None = None
    if mode == "sandbox":
        readiness = await _require_sandbox_ready()
    updated = await _apply_session_mode(session, mode)
    activity = await _activity_map([updated])
    return {
        "session": _mobile_session(updated, resident_id, activity.get(str(updated.id))),
        "mode": mode,
        "sandbox": readiness.as_dict() if readiness is not None else None,
    }


@router.post("/api/v1/mobile/sessions/{session_id}/cancel")
async def mobile_cancel_active_turn(
    session_id: str,
    req: MobileCancelRequest | None = None,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Stop the active turn for one session (bounded cleanup + cancelled terminal)."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    turn_id = req.turnId if req is not None else None
    result = await turn_control.request_cancel(sid, turn_id=turn_id)
    return {"sessionId": str(sid), **result}


@router.post("/api/v1/mobile/sessions/{session_id}/steer")
async def mobile_steer_turn(
    session_id: str,
    req: MobileSteerRequest,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Queue steering for the active turn; the engine applies it at a safe boundary."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    resident_id = await _resident_session_id()
    if resident_id is not None and str(sid) == resident_id and "resident:write" not in auth.scopes:
        raise HTTPException(403, "steering Maki requires the resident:write scope")
    from machina.core.steering import clean_text

    try:
        text = clean_text(req.text)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    control = turn_control.get_active(sid)
    if control is None:
        raise HTTPException(409, "no active turn to steer")
    from machina.db.connection import db as _db

    identifier: str | None = None
    if _db.connected:
        from machina.core.steering_store import enqueue

        async with control.inbox.mutation:
            saved = await enqueue(sid, control.owner_token, text)
            if saved is None:
                raise HTTPException(409, "the active turn is no longer accepting steering")
            identifier, items = saved
            control.inbox.durable = True
            control.inbox.owner_token = control.owner_token
            control.inbox.items = items
            control.inbox.notify()
    else:
        try:
            identifier = control.inbox.add(text).id
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
    items = control.inbox.snapshot()
    event = {
        "type": "steering.queued",
        "sessionId": str(sid),
        "turnId": control.turn_id,
        "id": identifier,
        "items": items,
    }
    try:
        await turn_events.append(sid, control.turn_id, "steering.queued", event)
    except Exception as error:
        logger.warning("steering.queued replay append failed (%s)", type(error).__name__)
    return {"queued": True, "id": identifier, "items": items}


@router.get("/api/v1/mobile/sessions/{session_id}/steering")
async def mobile_steering(
    session_id: str,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Queued steering messages for a session (active turn or retained rows)."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "read")
    control = turn_control.get_active(sid)
    from machina.db.connection import db as _db

    if _db.connected:
        from machina.core.steering_store import queued

        try:
            items = await queued(sid)
        except Exception as error:
            logger.warning("steering read failed (%s)", type(error).__name__)
            items = []
        if control is not None and control.inbox is not None:
            control.inbox.durable = True
            control.inbox.items = items
        return {
            "items": [
                item.view(retained=control is None or item.turn_owner != control.owner_token)
                for item in items
            ]
        }
    if control is None:
        return {"items": []}
    return {"items": control.inbox.snapshot()}


@router.delete("/api/v1/mobile/sessions/{session_id}/steering/{item_id}")
async def mobile_steering_remove(
    session_id: str,
    item_id: str,
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Withdraw one queued steering message before the engine delivers it."""
    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "write")
    if not item_id or len(item_id) > 64:
        raise HTTPException(400, "invalid steering item id")
    control = turn_control.get_active(sid)
    from contextlib import nullcontext

    from machina.db.connection import db as _db

    if _db.connected:
        from machina.core.steering_store import change, queued

        async with control.inbox.mutation if control is not None else nullcontext():
            removed = await change(sid, item_id, None)
            try:
                items = await queued(sid)
            except Exception:
                items = []
            if control is not None and control.inbox is not None:
                control.inbox.durable = True
                control.inbox.items = items
                control.inbox.notify()
        return {
            "removed": bool(removed),
            "items": [
                item.view(retained=control is None or item.turn_owner != control.owner_token)
                for item in items
            ],
        }
    if control is None:
        return {"removed": False, "items": []}
    removed = control.inbox.remove(item_id)
    return {"removed": bool(removed), "items": control.inbox.snapshot()}


@router.get("/api/v1/mobile/sessions/{session_id}/context")
async def mobile_context(
    session_id: str,
    limit: int = Query(100, ge=1, le=200),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Redacted session context view (chunks, token totals, budget, goal)."""
    from machina.gateway.serializers import context_chunk_to_dict
    from machina.memory.redaction import redact_secrets
    from machina.services import session_context_view

    sid = _uuid_or_400(session_id)
    session = await _session_or_404(sid)
    await _require_session_access(auth, sid, "read")
    view = await session_context_view(session, limit=limit)
    activity = await _activity_map([session])
    return {
        "session": _mobile_session(session, await _resident_session_id(), activity.get(str(sid))),
        "chunks": [
            _redact_value(context_chunk_to_dict(chunk, include_id=True)) for chunk in view.chunks
        ],
        "totalTokens": view.total_tokens,
        "budget": view.budget,
        "goal": redact_secrets(view.goal or "").text,
    }


@router.get("/api/v1/mobile/sessions/{session_id}/artifacts")
async def mobile_artifacts(
    session_id: str,
    limit: int = Query(50, ge=1, le=100),
    auth: AuthContext = Depends(require_scope("chat")),
) -> dict[str, Any]:
    """Session-scoped artifact metadata (never artifact content)."""
    from machina.core.artifacts import ArtifactError, artifact_store

    sid = _uuid_or_400(session_id)
    await _session_or_404(sid)
    await _require_session_access(auth, sid, "read")
    try:
        rows = await artifact_store.list(session_id=sid, limit=limit)
    except ArtifactError as error:
        raise HTTPException(503, str(error)) from None
    return {"artifacts": _redact_value(rows)}
