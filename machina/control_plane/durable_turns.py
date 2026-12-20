"""Durable, claim-backed detached turns for HTTP/mobile and trigger runs.

A detached turn is a row in ``detached_turns`` created *before* any task runs:

* ``submit_turn`` validates the request, deduplicates by ``(session, idempotency
  key)`` under a session advisory lock, rejects a busy session, bounds the
  queue, and inserts a ``queued`` row.
* ``start_row`` atomically claims a ``queued`` row with an owner token and
  owning ``claim_instance`` (TTL renewed while running), spawns the execution
  task, and waits for the first stream frame so the HTTP response can return
  ``{turnId, cursor}`` exactly like the previous in-process runner.
* ``_execute_detached`` drives the shared :func:`_stream_session` lifecycle
  (which owns the session row claim, approval pauses, cancellation, and the
  persisted event stream) and finalizes the row, trigger delivery, push
  notifications, and audit trail.
* ``cancel_turn`` cancels a queued row directly or the live task for a running
  row; the stream records exactly one cancelled terminal.
* ``reconcile_detached_turns`` runs at startup: rows owned by a dead instance
  or an expired claim become ``interrupted`` with exactly one aborted terminal,
  pending approvals bound to that turn are cancelled, trigger deliveries are
  closed as ``interrupted``, and *queued* rows are left intact so the runner
  executes them after the restart.
* A background runner started by the API lifespan claims queued rows left by a
  crash and executes them in bounded concurrency.

Honest limits: cancellation and timeouts are best effort; a crash can leave an
external effect uncertain (reported as interrupted, never replayed).  A live
turn owned by another process cannot be cancelled from this process; only the
process holding its in-memory task can cancel it, otherwise cancellation is
refused rather than pretending success.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import logging
import re
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

from machina.core.instances import INSTANCE_ID, dead_instance_ids
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

STATUSES = ("queued", "running", "completed", "failed", "cancelled", "interrupted")
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})
ACTIVE_STATUSES = frozenset({"queued", "running"})
MAX_QUEUED_TURNS = 200
MAX_TEXT_CHARS = 20_000
MAX_IDEMPOTENCY_CHARS = 128
CLAIM_TTL_SECONDS = 360
CLAIM_RENEW_SECONDS = 30
MAX_CONCURRENT_DETACHED = 4
RUNNER_POLL_SECONDS = 1.0
FIRST_FRAME_TIMEOUT_SECONDS = 60.0
_TURN_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class DurableTurnError(ValueError):
    """A durable detached turn operation was refused."""

    def __init__(self, message: str, *, http_status: int = 400, code: str = "turn.error"):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


# ─── Pure kernels (Lean-modeled) ────────────────────────────────────────────


def is_terminal(status: str) -> bool:
    return str(status) in TERMINAL_STATUSES


def can_claim_row(
    status: str,
    *,
    claim_expired: bool,
    holder_dead: bool,
    holder_is_self: bool,
) -> bool:
    """Whether a worker may claim a detached-turn row."""
    if status == "queued":
        return True
    if status != "running":
        return False
    if holder_is_self:
        return False
    return bool(claim_expired or holder_dead)


def recovery_action(
    status: str,
    *,
    claim_expired: bool,
    holder_dead: bool,
    holder_is_self: bool,
) -> str:
    """What startup reconciliation does with one non-terminal row."""
    if status == "queued":
        return "keep_queued"
    if status == "running":
        if holder_is_self:
            return "noop"
        if claim_expired or holder_dead:
            return "mark_interrupted"
        return "noop"
    if status in TERMINAL_STATUSES:
        return "noop"
    return "mark_interrupted"


def idempotent_submit_result(
    existing: dict[str, Any] | None, *, idempotency_key: str | None
) -> tuple[bool, str]:
    """Return ``(is_duplicate, existing_turn_id)`` for a duplicate submit."""
    if idempotency_key and existing is not None:
        return True, str(existing.get("id") or "")
    return False, ""


def can_cancel_status(status: str) -> bool:
    return str(status) in ACTIVE_STATUSES


def row_status_for_terminal(done_status: str, reason: str = "") -> str:
    """Map a persisted stream terminal ``done.status`` to a row status."""
    lowered = str(reason or "").lower()
    if done_status == "completed":
        return "completed"
    if done_status == "cancelled":
        return "cancelled"
    if "restart" in lowered or "interrupted" in lowered:
        return "interrupted"
    return "failed"


def normalize_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > MAX_IDEMPOTENCY_CHARS or not _IDEMPOTENCY_RE.fullmatch(text):
        raise DurableTurnError(
            "Idempotency-Key must be 1-128 characters of [A-Za-z0-9_.:-]",
            http_status=400,
            code="turn.invalid_idempotency_key",
        )
    return text


def validate_submit_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise DurableTurnError("text must be a non-empty string", code="turn.empty_text")
    if len(text) > MAX_TEXT_CHARS:
        raise DurableTurnError(
            f"text must be at most {MAX_TEXT_CHARS} characters", code="turn.text_too_long"
        )
    return text


# ─── Per-event-loop runtime state ───────────────────────────────────────────


@dataclass
class _LoopState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    ready: dict[str, asyncio.Future[tuple[str, int]]] = field(default_factory=dict)
    runner: asyncio.Task[Any] | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    stopping: bool = False
    semaphore: asyncio.Semaphore | None = None


_states: WeakKeyDictionary[Any, _LoopState] = WeakKeyDictionary()
_states_guard = threading.Lock()
#: Test hook: strong references to tasks created here so tests can join them.
_TRACKED_TASKS: set[asyncio.Task[Any]] = set()


def _state() -> _LoopState:
    loop = asyncio.get_running_loop()
    with _states_guard:
        state = _states.get(loop)
        if state is None:
            state = _LoopState()
            _states[loop] = state
        return state


def active_task(turn_id: str) -> asyncio.Task[Any] | None:
    try:
        return _state().active_tasks.get(str(turn_id))
    except RuntimeError:
        return None


def active_turn_ids() -> list[str]:
    try:
        return list(_state().active_tasks)
    except RuntimeError:
        return []


# ─── Row helpers ────────────────────────────────────────────────────────────


def _decode_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return value


def turn_public(row: Any) -> dict[str, Any]:
    def get(name: str, default: Any = None) -> Any:
        try:
            value = row[name]
        except Exception:
            return default
        return default if value is None else value

    authority = _decode_json(get("authority", {}), {})
    result = _decode_json(get("result", {}), {})
    created = get("created_at")
    started = get("started_at")
    completed = get("completed_at")
    return {
        "turnId": str(get("id", "")),
        "sessionId": str(get("session_id", "")) if get("session_id") else None,
        "principal": str(get("principal", "")),
        "deviceId": str(get("device_id")) if get("device_id") else None,
        "status": str(get("status", "queued")),
        "reason": str(get("reason", "")),
        "result": result if isinstance(result, dict) else {},
        "authority": authority if isinstance(authority, dict) else {},
        "idempotencyKey": str(get("idempotency_key", "")) or None,
        "cancelRequested": bool(get("cancel_requested", False)),
        "createdAt": created.isoformat() if hasattr(created, "isoformat") else created,
        "startedAt": started.isoformat() if hasattr(started, "isoformat") else started,
        "completedAt": completed.isoformat() if hasattr(completed, "isoformat") else completed,
    }


def _normalize_resume(resume: Any) -> dict[str, Any] | None:
    if resume is None:
        return None
    if isinstance(resume, dict):
        request_id = str(resume.get("request_id") or resume.get("requestId") or "").strip()
        if not request_id:
            return None
        args = resume.get("tool_args")
        if args is None:
            args = resume.get("toolArgs")
        if not isinstance(args, dict):
            args = {}
        return {"request_id": request_id[:128], "tool_args": args}
    if isinstance(resume, tuple) and len(resume) == 2:
        record, tool_args = resume
        request_id = ""
        if isinstance(record, dict):
            request_id = str(record.get("request_id") or "")
        if not request_id:
            return None
        return {
            "request_id": request_id[:128],
            "tool_args": tool_args if isinstance(tool_args, dict) else {},
        }
    return None


async def _audit(action: str, **fields: Any) -> None:
    try:
        from machina.core.provider import audit_log

        audit_log(action, **fields)
    except Exception as error:
        record_failure("durable_turns.audit", error)


# ─── Submit / claim / start ─────────────────────────────────────────────────


async def submit_turn(
    session_id: str | uuid.UUID,
    text: str,
    *,
    principal: str = "",
    device_id: str | None = None,
    authority: dict[str, Any] | None = None,
    resume: Any = None,
    protocol_version: int = 1,
    event_format: str = "native",
    idempotency_key: str | None = None,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Persist a queued detached turn, deduplicating by idempotency key."""
    if not db.connected:
        raise DurableTurnError(
            "database is not connected", http_status=503, code="turn.db_unavailable"
        )
    clean_text = validate_submit_text(text)
    key = normalize_idempotency_key(idempotency_key)
    try:
        sid = session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        raise DurableTurnError("invalid session ID", code="turn.invalid_session") from None
    if turn_id is not None and not _TURN_ID_RE.fullmatch(str(turn_id)):
        raise DurableTurnError("turnId must be 12 lowercase hex characters", code="turn.invalid_id")
    try:
        version = int(protocol_version)
        if version not in (1, 2):
            raise ValueError
    except (TypeError, ValueError):
        raise DurableTurnError(
            "protocolVersion must be 1 or 2", code="turn.invalid_protocol"
        ) from None
    fmt = str(event_format or "native")
    if fmt not in ("native", "cloudevents"):
        raise DurableTurnError(
            "eventFormat must be native or cloudevents", code="turn.invalid_format"
        )
    clean_authority = dict(authority) if isinstance(authority, dict) else {}
    try:
        authority_json = json.dumps(clean_authority)
    except (TypeError, ValueError, RecursionError):
        raise DurableTurnError(
            "authority must be JSON-serializable", code="turn.invalid_authority"
        ) from None
    if len(authority_json) > 4096:
        raise DurableTurnError("authority is too large", code="turn.invalid_authority")
    resume_payload = _normalize_resume(resume)
    resume_json = json.dumps(resume_payload) if resume_payload else None
    device_uuid: uuid.UUID | None = None
    if device_id:
        with contextlib.suppress(ValueError):
            device_uuid = uuid.UUID(str(device_id))
    new_id = str(turn_id) if turn_id else uuid.uuid4().hex[:12]
    duplicate_row: Any = None
    async with db.acquire() as conn, conn.transaction():
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('machina:detached_turn:' || $1))", str(sid)
        )
        session = await conn.fetchrow(
            """SELECT id, claim_owner, claim_expires_at, clock_timestamp() AS db_now
               FROM sessions WHERE id = $1""",
            sid,
        )
        if session is None:
            raise DurableTurnError(
                "session not found", http_status=404, code="turn.session_missing"
            )
        if key:
            duplicate_row = await conn.fetchrow(
                """SELECT * FROM detached_turns
                   WHERE session_id = $1 AND idempotency_key = $2""",
                sid,
                key,
            )
        if duplicate_row is None:
            active = await conn.fetchrow(
                """SELECT id, status FROM detached_turns
                   WHERE session_id = $1 AND status IN ('queued', 'running')
                   ORDER BY created_at DESC LIMIT 1""",
                sid,
            )
            if active is not None:
                raise DurableTurnError(
                    "a turn is already queued or running for this session",
                    http_status=409,
                    code="turn.busy",
                )
            live_claim = bool(
                session["claim_owner"]
                and (
                    session["claim_expires_at"] is None
                    or session["claim_expires_at"] > session["db_now"]
                )
            )
            if live_claim:
                raise DurableTurnError(
                    "a turn is already running for this session",
                    http_status=409,
                    code="turn.busy",
                )
            queued_count = int(
                await conn.fetchval("SELECT count(*) FROM detached_turns WHERE status = 'queued'")
                or 0
            )
            if queued_count >= MAX_QUEUED_TURNS:
                raise DurableTurnError(
                    "durable turn queue is full; retry later",
                    http_status=429,
                    code="turn.queue_full",
                )
            collision = await conn.fetchrow("SELECT id FROM detached_turns WHERE id = $1", new_id)
            if collision is not None:
                new_id = uuid.uuid4().hex[:12]
            row = await conn.fetchrow(
                """
                INSERT INTO detached_turns
                    (id, session_id, principal, device_id, authority, text, resume,
                     protocol_version, event_format, idempotency_key, status)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7::jsonb, $8, $9, $10, 'queued')
                RETURNING *
                """,
                new_id,
                sid,
                str(principal or "")[:200],
                device_uuid,
                authority_json,
                clean_text,
                resume_json,
                version,
                fmt,
                key,
            )
    from machina.core.turn_events import latest_seq

    if duplicate_row is not None:
        view = turn_public(duplicate_row)
        view["duplicate"] = True
        view["cursor"] = await latest_seq(sid)
        return view
    view = turn_public(row)
    view["duplicate"] = False
    view["cursor"] = await latest_seq(sid)
    return view


async def get_turn(turn_id: str) -> dict[str, Any] | None:
    if not db.connected:
        return None
    try:
        row = await db.fetchrow("SELECT * FROM detached_turns WHERE id = $1", str(turn_id))
    except Exception as error:
        record_failure("durable_turns.get", error)
        return None
    return turn_public(row) if row else None


async def list_turns(
    session_id: str | uuid.UUID | None = None, *, limit: int = 50
) -> list[dict[str, Any]]:
    if not db.connected:
        return []
    bounded = max(1, min(int(limit), 200))
    try:
        if session_id is not None:
            rows = await db.fetch(
                """SELECT * FROM detached_turns WHERE session_id = $1
                   ORDER BY created_at DESC LIMIT $2""",
                uuid.UUID(str(session_id)),
                bounded,
            )
        else:
            rows = await db.fetch(
                "SELECT * FROM detached_turns ORDER BY created_at DESC LIMIT $1", bounded
            )
    except Exception as error:
        record_failure("durable_turns.list", error)
        return []
    return [turn_public(row) for row in rows]


async def _claim_specific(row_id: str) -> dict[str, Any] | None:
    token = f"detached:{row_id}:{uuid.uuid4().hex}"
    try:
        row = await db.fetchrow(
            """
            UPDATE detached_turns
            SET status = 'running', claim_owner = $2, claim_instance = $3,
                claim_expires_at = clock_timestamp() + ($4 * interval '1 second'),
                started_at = COALESCE(started_at, now()), updated_at = now()
            WHERE id = $1 AND status = 'queued'
            RETURNING *
            """,
            str(row_id),
            token,
            INSTANCE_ID,
            CLAIM_TTL_SECONDS,
        )
    except Exception as error:
        record_failure("durable_turns.claim", error)
        return None
    if row is None:
        return None
    view = turn_public(row)
    view["_claim_owner"] = token
    view["_raw"] = dict(row)
    return view


async def _claim_next_queued() -> dict[str, Any] | None:
    token = f"detached:{uuid.uuid4().hex}"
    try:
        async with db.acquire() as conn, conn.transaction():
            candidate = await conn.fetchrow(
                """SELECT id FROM detached_turns WHERE status = 'queued'
                   ORDER BY created_at ASC FOR UPDATE SKIP LOCKED LIMIT 1"""
            )
            if candidate is None:
                return None
            row = await conn.fetchrow(
                """
                UPDATE detached_turns
                SET status = 'running', claim_owner = $2, claim_instance = $3,
                    claim_expires_at = clock_timestamp() + ($4 * interval '1 second'),
                    started_at = COALESCE(started_at, now()), updated_at = now()
                WHERE id = $1 AND status = 'queued'
                RETURNING *
                """,
                candidate["id"],
                f"{token}:{candidate['id']}",
                INSTANCE_ID,
                CLAIM_TTL_SECONDS,
            )
    except Exception as error:
        record_failure("durable_turns.claim_next", error)
        return None
    if row is None:
        return None
    view = turn_public(row)
    view["_claim_owner"] = f"{token}:{candidate['id']}"
    view["_raw"] = dict(row)
    return view


async def _renew_claim_loop(row_id: str, owner_token: str) -> None:
    while True:
        await asyncio.sleep(min(CLAIM_RENEW_SECONDS, CLAIM_TTL_SECONDS / 3))
        try:
            result = await db.execute(
                """UPDATE detached_turns
                   SET claim_expires_at = clock_timestamp() + ($3 * interval '1 second'),
                       updated_at = now()
                   WHERE id = $1 AND claim_owner = $2 AND status = 'running'""",
                str(row_id),
                owner_token,
                CLAIM_TTL_SECONDS,
            )
            if not (result.endswith("1") if isinstance(result, str) else bool(result)):
                return
        except asyncio.CancelledError:
            raise
        except Exception as error:
            record_failure("durable_turns.renew", error)


def _sse_payload(chunk: Any) -> dict[str, Any] | None:
    text = chunk.decode("utf-8", "replace") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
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


def _saw_done_marker(chunk: Any) -> bool:
    text = chunk.decode("utf-8", "replace") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
    return any(line.strip() == "data: [DONE]" for line in text.splitlines())


async def _resolve_resume(resume_payload: Any) -> tuple[dict, dict] | None:
    if not resume_payload:
        return None
    if isinstance(resume_payload, str):
        try:
            resume_payload = json.loads(resume_payload)
        except ValueError:
            return None
    if not isinstance(resume_payload, dict):
        return None
    request_id = str(resume_payload.get("request_id") or "")
    tool_args = resume_payload.get("tool_args")
    if not request_id or not isinstance(tool_args, dict):
        return None
    from machina.permissions import store as permission_store

    record = await permission_store.get_approval(request_id)
    if record is None:
        raise DurableTurnError(
            "approval record for continuation is unavailable",
            http_status=409,
            code="turn.approval_missing",
        )
    return record, tool_args


async def _stream_callable():
    from machina.api.routes import mobile as mobile_routes

    return mobile_routes._stream_session


async def _close_iterator(iterator: Any) -> None:
    aclose = getattr(iterator, "aclose", None)
    if callable(aclose):
        with contextlib.suppress(Exception):
            await asyncio.wait_for(aclose(), timeout=5.0)


async def _append_terminal_if_missing(
    session_id: uuid.UUID, turn_id: str, status: str, reason: str
) -> bool:
    """Append exactly one terminal event for *turn_id* when none exists."""
    if not db.connected:
        return False
    from machina.core import turn_events

    payload = {
        "type": "done",
        "status": status,
        "reason": reason,
        "content": "",
        "tokens": 0,
        "iterations": 0,
        "toolCalls": 0,
    }
    try:
        async with db.acquire() as conn, conn.transaction():
            locked = await conn.fetchval(
                "SELECT id FROM sessions WHERE id = $1 FOR UPDATE", session_id
            )
            if locked is None:
                return False
            existing = await conn.fetchval(
                "SELECT 1 FROM turn_events WHERE session_id = $1 AND turn_id = $2 AND type = 'done' LIMIT 1",
                session_id,
                str(turn_id)[:64],
            )
            if existing:
                return False
            await turn_events._append_on(conn, session_id, str(turn_id), "done", payload)
            return True
    except asyncio.CancelledError:
        raise
    except Exception as error:
        record_failure("durable_turns.append_terminal", error)
        return False


async def _update_row_terminal(
    row_id: str,
    session_id: uuid.UUID,
    *,
    status: str,
    reason: str,
    result: dict[str, Any],
    owner_token: str | None = None,
    require_owner: bool = True,
) -> bool:
    try:
        if require_owner and owner_token is not None:
            row = await db.fetchrow(
                """UPDATE detached_turns
                   SET status = $2, reason = $3, result = $4::jsonb,
                       claim_owner = NULL, claim_instance = NULL, claim_expires_at = NULL,
                       completed_at = now(), updated_at = now()
                   WHERE id = $1 AND claim_owner = $5 AND status = 'running'
                   RETURNING *""",
                str(row_id),
                status,
                str(reason)[:300],
                json.dumps(result),
                owner_token,
            )
        else:
            row = await db.fetchrow(
                """UPDATE detached_turns
                   SET status = $2, reason = $3, result = $4::jsonb,
                       claim_owner = NULL, claim_instance = NULL, claim_expires_at = NULL,
                       completed_at = now(), updated_at = now()
                   WHERE id = $1 AND status IN ('queued', 'running')
                   RETURNING *""",
                str(row_id),
                status,
                str(reason)[:300],
                json.dumps(result),
            )
        del session_id
        return row is not None
    except Exception as error:
        record_failure("durable_turns.finalize_row", error)
        return False


async def _after_terminal(turn_id: str, session_id: str, status: str, reason: str = "") -> None:
    """Fan out terminal state to trigger deliveries, push, and audit."""
    try:
        from machina.control_plane.triggers import trigger_service

        await trigger_service.mark_delivery_for_turn(turn_id, status, detail=reason)
    except Exception as error:
        record_failure("durable_turns.trigger_callback", error)
    try:
        from machina.control_plane.push import notify_turn_terminal

        await notify_turn_terminal(turn_id, session_id, status, reason)
    except Exception as error:
        record_failure("durable_turns.push_terminal", error)
    await _audit(
        "detached_turn.terminal",
        turn_id=str(turn_id)[:64],
        session_id=str(session_id)[:64],
        status=status,
        reason=str(reason)[:160],
    )


async def _execute_detached(row: dict[str, Any], owner_token: str) -> None:
    """Drive one claimed row through the shared stream lifecycle."""
    state = _state()
    row_id = str(row["turnId"])
    session_id = str(row["sessionId"])
    sid = uuid.UUID(session_id)
    ready = state.ready.get(row_id)
    saw_done_marker = False
    terminal: dict[str, Any] = {}
    approval_ids: list[str] = []
    frame_turn_id = row_id
    error_text = ""
    final_status = "failed"
    final_reason = ""
    result: dict[str, Any] = {}
    renewal: asyncio.Task[Any] | None = None
    iterator: Any = None
    cancelled = False
    try:
        from machina.api.routes.models import PromptRequest

        resume_pair = await _resolve_resume(row.get("_raw", {}).get("resume"))
        req = PromptRequest(
            text=str(row.get("_raw", {}).get("text") or ""),
            protocolVersion=int(row.get("_raw", {}).get("protocol_version") or 1),
            eventFormat=str(row.get("_raw", {}).get("event_format") or "native"),
        )
        authority = row.get("authority") or {}
        if not isinstance(authority, dict):
            authority = {}
        stream_fn = await _stream_callable()
        kwargs: dict[str, Any] = {
            "resume": resume_pair,
            "persist": True,
            "authority": authority,
        }
        try:
            params = inspect.signature(stream_fn).parameters
            accepts_turn_id = "turn_id" in params
        except (TypeError, ValueError):
            accepts_turn_id = False
        if accepts_turn_id:
            kwargs["turn_id"] = row_id
        response = await stream_fn(session_id, req, **kwargs)
        iterator = getattr(response, "body_iterator", None)
        if iterator is None:
            raise DurableTurnError("turn stream has no body iterator", http_status=500)
        renewal = asyncio.create_task(
            _renew_claim_loop(row_id, owner_token), name=f"detached-renew-{row_id[:8]}"
        )
        _TRACKED_TASKS.add(renewal)
        renewal.add_done_callback(_TRACKED_TASKS.discard)
        from machina.core.turn_events import latest_seq

        first = True
        async for chunk in iterator:
            if _saw_done_marker(chunk):
                saw_done_marker = True
            payload = _sse_payload(chunk)
            if payload is None:
                continue
            kind = str(payload.get("type") or "")
            if first:
                first = False
                frame_turn_id = str(payload.get("turnId") or row_id)[:64] or row_id
                cursor = await latest_seq(sid)
                if ready is not None and not ready.done():
                    ready.set_result((frame_turn_id, cursor))
            if kind == "done":
                terminal = payload
            elif kind == "needs_approval":
                request_id = str(
                    payload.get("requestId")
                    or payload.get("content")
                    or (payload.get("toolArgs") or {}).get("requestId")
                    or ""
                )
                if request_id and request_id not in approval_ids:
                    approval_ids.append(request_id)
        if not first and ready is not None and not ready.done():
            cursor = await latest_seq(sid)
            ready.set_result((frame_turn_id, cursor))
        if terminal:
            done_status = str(terminal.get("status") or "completed")
            reason = str(terminal.get("reason") or "")
            final_status = row_status_for_terminal(done_status, reason)
            final_reason = reason
            result = {
                "terminalStatus": done_status,
                "tokens": int(terminal.get("tokens") or 0),
                "iterations": int(terminal.get("iterations") or 0),
                "toolCalls": int(terminal.get("toolCalls") or 0),
                "needsApproval": approval_ids[:20],
                "reason": reason[:300],
            }
        else:
            # A stream that ends cleanly without a terminal frame (legacy test
            # transports) is recorded without inventing tokens/approvals.
            final_status = "completed" if (saw_done_marker or not error_text) else "failed"
            final_reason = ""
            result = {"terminalStatus": "completed" if final_status == "completed" else "failed"}
            await _append_terminal_if_missing(
                sid, frame_turn_id, "completed" if final_status == "completed" else "failed", ""
            )
    except asyncio.CancelledError:
        cancelled = True
        await _close_iterator(iterator)
        iterator = None
        final_status = "cancelled"
        final_reason = "cancelled by operator"
        result = {"terminalStatus": "cancelled", "reason": final_reason}
        if not ready.done():
            ready.set_exception(
                DurableTurnError(final_reason, http_status=409, code="turn.cancelled")
            )
            ready.exception()  # mark observed; the caller may already be gone
        with contextlib.suppress(Exception):
            await asyncio.shield(
                _append_terminal_if_missing(sid, frame_turn_id, "cancelled", final_reason)
            )
        with contextlib.suppress(Exception):
            async with db.acquire() as conn:
                await conn.execute(
                    """UPDATE permission_approvals SET status = 'cancelled', resolved_at = now()
                       WHERE turn_id = $1 AND status = 'pending'""",
                    frame_turn_id,
                )
    except BaseException as error:
        error_text = type(error).__name__
        detail = str(error)
        if hasattr(error, "status_code"):
            http_status = int(getattr(error, "status_code") or 409)
            detail = str(getattr(error, "detail", detail))
        else:
            http_status = 500
        final_status = "failed"
        final_reason = str(detail)[:300] or error_text
        if not ready.done():
            if hasattr(error, "status_code"):
                ready.set_exception(error)  # propagate HTTPException to caller
            else:
                ready.set_exception(
                    DurableTurnError("detached turn failed to start", http_status=http_status)
                )
            with contextlib.suppress(Exception):
                ready.exception()
        await _close_iterator(iterator)
        iterator = None
        with contextlib.suppress(Exception):
            await asyncio.shield(
                _append_terminal_if_missing(sid, frame_turn_id, "failed", final_reason)
            )
    finally:
        if renewal is not None and not renewal.done():
            renewal.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await renewal
        if iterator is not None:
            await _close_iterator(iterator)
        result.setdefault("status", final_status)
        if final_reason:
            result.setdefault("reason", final_reason[:300])
        # Persist after a normal/error path; cancellation cleanup is shielded.
        try:
            if cancelled:
                await asyncio.shield(
                    _finalize_row_and_callbacks(
                        row_id, sid, final_status, final_reason, result, owner_token
                    )
                )
            else:
                await _finalize_row_and_callbacks(
                    row_id, sid, final_status, final_reason, result, owner_token
                )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    _finalize_row_and_callbacks(
                        row_id, sid, final_status, final_reason, result, owner_token
                    )
                )
        finally:
            if state.active_tasks.get(row_id) is asyncio.current_task():
                state.active_tasks.pop(row_id, None)
            fut = state.ready.get(row_id)
            if fut is not None and not fut.done():
                fut.set_result((frame_turn_id, 0))
            state.ready.pop(row_id, None)
        if cancelled:
            raise asyncio.CancelledError()


async def _finalize_row_and_callbacks(
    row_id: str,
    sid: uuid.UUID,
    status: str,
    reason: str,
    result: dict[str, Any],
    owner_token: str,
) -> None:
    await _update_row_terminal(
        row_id,
        sid,
        status=status,
        reason=reason,
        result=result,
        owner_token=owner_token,
        require_owner=True,
    )
    await _after_terminal(row_id, str(sid), status, reason)


async def start_row(
    row_id: str,
) -> tuple[asyncio.Task[Any] | None, asyncio.Future[tuple[str, int]]]:
    """Claim and start a queued row; returns its task and first-frame future."""
    state = _state()
    claimed = await _claim_specific(row_id)
    if claimed is None:
        # Already claimed by the background runner or finished.
        row = await get_turn(row_id)
        if row is None:
            raise DurableTurnError("turn not found", http_status=404, code="turn.not_found")
        ready = state.ready.get(str(row_id))
        if ready is None:
            ready = asyncio.get_running_loop().create_future()
            from machina.core.turn_events import latest_seq

            ready.set_result((str(row_id), await latest_seq(row["sessionId"])))
        return state.active_tasks.get(str(row_id)), ready
    ready: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()
    ready.add_done_callback(
        lambda future: future.exception() if future.done() and not future.cancelled() else None
    )
    state.ready[str(row_id)] = ready
    owner_token = str(claimed["_claim_owner"])
    task = asyncio.create_task(
        _execute_detached(claimed, owner_token), name=f"detached-turn-{str(row_id)[:8]}"
    )
    state.active_tasks[str(row_id)] = task
    _TRACKED_TASKS.add(task)
    task.add_done_callback(_TRACKED_TASKS.discard)
    try:
        from machina.core.runtime import runtime_services

        runtime_services.track(task)
    except Exception:
        pass
    return task, ready


# ─── Cancellation ───────────────────────────────────────────────────────────


async def cancel_turn(
    session_id: str | uuid.UUID,
    *,
    turn_id: str | None = None,
    reason: str = "cancelled by operator",
) -> dict[str, Any]:
    """Cancel a queued or locally-running detached turn for one session."""
    if not db.connected:
        raise DurableTurnError(
            "database is not connected", http_status=503, code="turn.db_unavailable"
        )
    try:
        sid = session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        raise DurableTurnError("invalid session ID", code="turn.invalid_session") from None
    if turn_id is not None:
        row = await db.fetchrow(
            "SELECT * FROM detached_turns WHERE id = $1 AND session_id = $2",
            str(turn_id),
            sid,
        )
    else:
        row = await db.fetchrow(
            """SELECT * FROM detached_turns
               WHERE session_id = $1 AND status IN ('queued', 'running')
               ORDER BY created_at DESC LIMIT 1""",
            sid,
        )
    if row is None:
        if turn_id is not None:
            existing = await db.fetchrow(
                "SELECT * FROM detached_turns WHERE id = $1 AND session_id = $2",
                str(turn_id),
                sid,
            )
            if existing is not None and is_terminal(str(existing["status"])):
                raise DurableTurnError(
                    "turn already finished", http_status=409, code="turn.already_finished"
                )
        raise DurableTurnError("turn not found", http_status=404, code="turn.not_found")
    current = str(row["status"])
    if not can_cancel_status(current):
        raise DurableTurnError(
            "turn already finished", http_status=409, code="turn.already_finished"
        )
    row_id = str(row["id"])
    if current == "queued":
        updated = await db.fetchrow(
            """UPDATE detached_turns
               SET status = 'cancelled', reason = $2, cancel_requested = TRUE,
                   completed_at = now(), updated_at = now()
               WHERE id = $1 AND status = 'queued'
               RETURNING *""",
            row_id,
            str(reason)[:300],
        )
        if updated is not None:
            await _append_terminal_if_missing(sid, row_id, "cancelled", reason)
            await _after_terminal(row_id, str(sid), "cancelled", reason)
            return turn_public(updated)
        row = await db.fetchrow("SELECT * FROM detached_turns WHERE id = $1", row_id)
        current = str(row["status"]) if row is not None else "running"
        if row is None or is_terminal(current):
            raise DurableTurnError(
                "turn already finished", http_status=409, code="turn.already_finished"
            )
    # Running: only the process that owns the in-memory task can cancel it.
    task = active_task(row_id)
    if task is None or task.done():
        raise DurableTurnError(
            "turn is running in another process and cannot be cancelled here",
            http_status=409,
            code="turn.cancel_unavailable",
        )
    with contextlib.suppress(Exception):
        await db.execute(
            "UPDATE detached_turns SET cancel_requested = TRUE, updated_at = now() WHERE id = $1",
            row_id,
        )
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await asyncio.wait_for(asyncio.shield(task), timeout=15.0)
    fresh = await get_turn(row_id)
    if fresh is None:
        raise DurableTurnError("turn not found", http_status=404, code="turn.not_found")
    if fresh["status"] == "running":
        raise DurableTurnError(
            "turn cancellation did not complete in time",
            http_status=409,
            code="turn.cancel_pending",
        )
    return fresh


# ─── Startup reconciliation ─────────────────────────────────────────────────


async def reconcile_detached_turns(*, limit: int = 200) -> dict[str, Any]:
    """Honestly close rows orphaned by a dead process; keep queued rows."""
    summary = {
        "interrupted": 0,
        "keptQueued": 0,
        "terminalsAppended": 0,
        "approvalsCancelled": 0,
        "turnIds": [],
    }
    if not db.connected:
        return summary
    try:
        dead = set(await dead_instance_ids(db))
    except Exception as error:
        record_failure("durable_turns.dead_instances", error)
        dead = set()
    try:
        rows = await db.fetch(
            """
            SELECT id, session_id, status, claim_instance, claim_owner, claim_expires_at,
                   (claim_expires_at IS NOT NULL AND claim_expires_at <= clock_timestamp())
                       AS expired
            FROM detached_turns
            WHERE status IN ('queued', 'running')
            ORDER BY created_at ASC
            LIMIT $1
            """,
            max(1, int(limit)),
        )
    except Exception as error:
        record_failure("durable_turns.reconcile_scan", error)
        return summary
    for row in rows:
        row_id = str(row["id"])
        status = str(row["status"])
        instance = str(row["claim_instance"] or "")
        action = recovery_action(
            status,
            claim_expired=bool(row["expired"]),
            holder_dead=bool(instance and instance in dead),
            holder_is_self=bool(instance and instance == INSTANCE_ID),
        )
        if status == "queued":
            summary["keptQueued"] += 1
            continue
        if action != "mark_interrupted":
            continue
        sid = row["session_id"]
        try:
            async with db.acquire() as conn, conn.transaction():
                updated = await conn.fetchrow(
                    """UPDATE detached_turns
                       SET status = 'interrupted',
                           reason = 'turn interrupted by server restart',
                           cancel_requested = FALSE,
                           claim_owner = NULL, claim_instance = NULL, claim_expires_at = NULL,
                           completed_at = now(), updated_at = now(),
                           result = COALESCE(result, '{}'::jsonb) || '{"terminalStatus":"aborted"}'::jsonb
                       WHERE id = $1 AND status = 'running'
                         AND claim_owner = $2
                       RETURNING *""",
                    row_id,
                    row["claim_owner"],
                )
                if updated is None:
                    continue
                from machina.core import turn_events

                await conn.execute("SELECT id FROM sessions WHERE id = $1 FOR UPDATE", sid)
                existing_done = await conn.fetchval(
                    """SELECT 1 FROM turn_events
                       WHERE session_id = $1 AND turn_id = $2 AND type = 'done' LIMIT 1""",
                    sid,
                    row_id,
                )
                if not existing_done:
                    await turn_events._append_on(
                        conn, sid, row_id, "done", turn_events._interrupted_terminal()
                    )
                    summary["terminalsAppended"] += 1
                cancelled = await conn.fetch(
                    """UPDATE permission_approvals SET status = 'cancelled', resolved_at = now()
                       WHERE turn_id = $1 AND status = 'pending' RETURNING request_id""",
                    row_id,
                )
                summary["approvalsCancelled"] += len(cancelled)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            record_failure("durable_turns.reconcile_row", error)
            continue
        summary["interrupted"] += 1
        summary["turnIds"].append(row_id)
        await _after_terminal(row_id, str(sid), "interrupted", "turn interrupted by server restart")
    return summary


# ─── Background runner ──────────────────────────────────────────────────────


async def _runner_loop() -> None:
    state = _state()
    while not state.stopping:
        try:
            state.wake.clear()
            while len(state.active_tasks) >= MAX_CONCURRENT_DETACHED:
                await asyncio.sleep(0.05)
            claimed = await _claim_next_queued()
            if claimed is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(state.wake.wait(), timeout=RUNNER_POLL_SECONDS)
                continue
            row_id = str(claimed["turnId"])
            ready: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()
            ready.add_done_callback(
                lambda future: (
                    future.exception() if future.done() and not future.cancelled() else None
                )
            )
            state.ready[row_id] = ready
            owner_token = str(claimed["_claim_owner"])
            task = asyncio.create_task(
                _execute_detached(claimed, owner_token), name=f"detached-runner-{row_id[:8]}"
            )
            state.active_tasks[row_id] = task
            _TRACKED_TASKS.add(task)
            task.add_done_callback(_TRACKED_TASKS.discard)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            record_failure("durable_turns.runner", error)
            await asyncio.sleep(RUNNER_POLL_SECONDS)


async def start_background_runner() -> None:
    """Start the queue runner (API lifespan calls after reconciliation)."""
    state = _state()
    if state.runner is None or state.runner.done():
        state.stopping = False
        state.runner = asyncio.create_task(_runner_loop(), name="detached-turn-runner")
        _TRACKED_TASKS.add(state.runner)
        state.runner.add_done_callback(_TRACKED_TASKS.discard)
    state.wake.set()


async def shutdown_detached_runner(*, timeout: float = 5.0) -> None:
    """Stop the background runner and cancel active turns on shutdown."""
    try:
        state = _state()
    except RuntimeError:
        return
    state.stopping = True
    state.wake.set()
    tasks = [task for task in state.active_tasks.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
    if state.runner is not None and not state.runner.done():
        state.runner.cancel()
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(
                asyncio.gather(state.runner, return_exceptions=True), timeout=2.0
            )
    state.runner = None


async def drain_queued(*, max_turns: int = 20, timeout: float = 30.0) -> int:
    """Test/CLI helper: execute queued rows now and wait for them to finish."""
    processed = 0
    for _ in range(max(1, int(max_turns))):
        claimed = await _claim_next_queued()
        if claimed is None:
            break
        row_id = str(claimed["turnId"])
        ready: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()
        ready.add_done_callback(
            lambda future: future.exception() if future.done() and not future.cancelled() else None
        )
        state = _state()
        state.ready[row_id] = ready
        owner_token = str(claimed["_claim_owner"])
        task = asyncio.create_task(
            _execute_detached(claimed, owner_token), name=f"detached-drain-{row_id[:8]}"
        )
        state.active_tasks[row_id] = task
        _TRACKED_TASKS.add(task)
        task.add_done_callback(_TRACKED_TASKS.discard)
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=timeout)
        processed += 1
    return processed


def reset_runtime_state_for_tests() -> None:
    """Drop per-loop tasks/futures between isolated tests (never called in prod)."""
    try:
        state = _state()
    except RuntimeError:
        return
    for task in list(state.active_tasks.values()):
        if not task.done():
            task.cancel()
    state.active_tasks.clear()
    state.ready.clear()
    state.runner = None
    state.stopping = False


def turn_event_context() -> contextvars.Context:
    return contextvars.copy_context()
