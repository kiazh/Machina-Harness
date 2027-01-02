"""Durable task-centric chat threads for Maki.

Every accepted operator prompt mirrors into the resident chat thread and opens
(or continues) a task thread that follows the resulting turn and delegated
workers through to Maki's final reply. Threads are a display projection only:
hooks never gate a turn, a worker, or a reply, and callers isolate failures.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from machina.db.lazy import LazyDb, parse_command_count
from machina.memory.redaction import redact_secrets
from machina.observability.diagnostics import record_failure

db = LazyDb()

DEFAULT_PROFILE_KEY = "default"
MAX_TITLE_CHARS = 84
MAX_PREVIEW_CHARS = 150
MAX_MESSAGE_CHARS = 8_000
MAX_REPLY_CHARS = 32_000
MAX_THREADS = 100
MAX_MESSAGES = 200
MAX_BACKFILL_CHUNKS = 80
MAX_BACKFILL_WORKERS = 24
MAX_FOLDERS = 40
MAX_FOLDER_NAME_CHARS = 60

ACTIVE_WORKER_STATES = frozenset({"queued", "pending", "running"})
FAILED_WORKER_STATES = frozenset({"error", "cancelled", "interrupted"})

# Prompts the agent loop injects into its own context (reflection checkpoints,
# repair nudges, worker reports) are stored as user_message chunks but are not
# operator messages; history derives from real prompts only.
_INTERNAL_PROMPT_PREFIXES = (
    "[internal:",
    "Reflection:",
    "Progress checkpoint:",
    "Build checkpoint:",
    "Repository-wide exploration is requested.",
    "The same terminal edit has run",
    "The run deadline is within",
    "You are close to this turn's budget",
    "This turn's task-run budget",
    "The working tree changed, but there is no successful targeted verification",
    "The repository is still unchanged. This is a repair task",
)


def _is_internal_prompt(content: str) -> bool:
    return content.startswith(_INTERNAL_PROMPT_PREFIXES)


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _redact(text: Any, limit: int) -> str:
    clean = redact_secrets(str(text or "")).text.strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 16].rstrip() + "\n...[truncated]"


def _one_line(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def thread_title(text: str) -> str:
    clean = redact_secrets(str(text or "")).text
    for line in clean.splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            return _one_line(collapsed, MAX_TITLE_CHARS)
    return "New task"


def folder_name(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return "New folder"
    return (
        clean
        if len(clean) <= MAX_FOLDER_NAME_CHARS
        else clean[: MAX_FOLDER_NAME_CHARS - 1].rstrip() + "…"
    )


def _folder_json(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"] or "New folder",
        "position": int(row["position"] or 0),
        "createdAt": _iso(row["created_at"]),
        "updatedAt": _iso(row["updated_at"]),
    }


def _message_id(thread_id: uuid.UUID, key: str) -> uuid.UUID:
    return uuid.uuid5(thread_id, key)


def _metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            value = json.loads(raw)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def _message_json(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "role": row["role"],
        "kind": row["kind"],
        "content": row["content"] or "",
        "status": row["status"] or "",
        "metadata": _metadata(row["metadata"]),
        "createdAt": _iso(row["created_at"]),
    }


async def _is_resident_session(session_id: uuid.UUID) -> bool:
    return bool(
        await db.fetchval(
            "SELECT 1 FROM resident_profile WHERE profile_key=$1 AND session_id=$2",
            DEFAULT_PROFILE_KEY,
            session_id,
        )
    )


async def _insert_message(
    conn: Any,
    thread_id: uuid.UUID,
    *,
    msg_id: uuid.UUID,
    role: str,
    kind: str,
    content: str,
    status: str = "",
    metadata: dict[str, Any] | None = None,
    created_at: Any = None,
    mark_unread: bool = False,
) -> bool:
    inserted = await conn.fetchval(
        """INSERT INTO resident_chat_messages
               (id, thread_id, role, kind, content, status, metadata, created_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, COALESCE($8, now()))
           ON CONFLICT (id) DO NOTHING
           RETURNING id""",
        msg_id,
        thread_id,
        role,
        kind,
        content,
        status,
        json.dumps(metadata or {}),
        created_at,
    )
    if inserted is not None:
        await conn.execute(
            """UPDATE resident_chat_threads
               SET updated_at = GREATEST(updated_at, COALESCE($3, now())),
                   unread = unread OR $2
               WHERE id = $1""",
            thread_id,
            bool(mark_unread),
            created_at,
        )
        return True
    return False


async def _create_resident_thread(connection: Any, session_id: uuid.UUID) -> uuid.UUID | None:
    return await connection.fetchval(
        """INSERT INTO resident_chat_threads
               (resident_session_id, kind, title, prompt, status)
           VALUES ($1, 'resident', 'Maki', '', 'done')
           ON CONFLICT (resident_session_id) WHERE kind = 'resident' DO NOTHING
           RETURNING id""",
        session_id,
    )


async def _backfill(session_id: uuid.UUID, resident_id: uuid.UUID) -> None:
    """One-time import of existing history when the feature first appears."""
    from machina.core.transcript import INTERNAL_WORKER_REPORT_MARKER, decode_payload

    chunks = await db.fetch(
        """SELECT id, chunk_type, payload_msgpack, created_at
           FROM (
               SELECT id, chunk_type, payload_msgpack, created_at, event_seq
               FROM context_chunks
               WHERE session_id=$1 AND chunk_type IN ('user_message', 'assistant_message')
               ORDER BY created_at DESC NULLS LAST, event_seq DESC NULLS LAST, id DESC
               LIMIT $2
           ) recent
           ORDER BY created_at ASC NULLS LAST, event_seq ASC NULLS LAST, id ASC""",
        session_id,
        MAX_BACKFILL_CHUNKS,
    )
    async with db.acquire() as conn, conn.transaction():
        for row in chunks:
            payload = decode_payload(row["payload_msgpack"])
            if not payload:
                continue
            content = str(payload.get("content") or "").strip()
            if not content:
                continue
            if row["chunk_type"] == "user_message":
                if content.startswith(INTERNAL_WORKER_REPORT_MARKER) or _is_internal_prompt(
                    content
                ):
                    continue
                role, kind = "user", "prompt"
                clean = _redact(content, MAX_MESSAGE_CHARS)
                status, meta = "", {}
            else:
                role, kind = "assistant", "message"
                clean = _redact(content, MAX_REPLY_CHARS)
                failed = bool(payload.get("resident_turn_failed"))
                status = "failed" if failed else "complete"
                meta = {"failed": failed} if failed else {}
            await _insert_message(
                conn,
                resident_id,
                msg_id=_message_id(resident_id, f"backfill:{row['id']}"),
                role=role,
                kind=kind,
                content=clean,
                status=status,
                metadata=meta,
                created_at=row["created_at"],
            )
        workers = await conn.fetch(
            """SELECT id, child_session_id, to_agent, task, status, response,
                      created_at, completed_at, resident_work_hidden_at
               FROM agent_messages
               WHERE session_id=$1 AND child_session_id IS NOT NULL
                 AND child_session_id <> session_id AND thread_id IS NULL
                 AND resident_work_hidden_at IS NULL
                 AND ltrim(task) NOT LIKE 'Commitment:%'
               ORDER BY created_at DESC, id DESC LIMIT $2""",
            session_id,
            MAX_BACKFILL_WORKERS,
        )
        for worker in reversed(workers):
            raw_status = str(worker["status"] or "complete")
            if raw_status == "complete":
                stored_status, effective = "done", "complete"
            elif raw_status in FAILED_WORKER_STATES:
                stored_status, effective = "failed", raw_status
            elif raw_status == "waiting_approval":
                stored_status, effective = "waiting", raw_status
            else:
                stored_status = "failed"
                effective = "interrupted"
            task_text = _redact(worker["task"], MAX_MESSAGE_CHARS)
            thread_id = await conn.fetchval(
                """INSERT INTO resident_chat_threads
                       (resident_session_id, kind, title, prompt, status, unread, created_at, updated_at)
                   VALUES ($1, 'task', $2, $3, $4, FALSE, $5::timestamptz,
                           COALESCE($6::timestamptz, $5::timestamptz))
                   RETURNING id""",
                session_id,
                thread_title(worker["task"]),
                task_text,
                stored_status,
                worker["created_at"],
                worker["completed_at"],
            )
            if thread_id is None:
                continue
            await conn.execute(
                "UPDATE agent_messages SET thread_id=$2 WHERE id=$1",
                worker["id"],
                thread_id,
            )
            meta = {
                "agent": worker["to_agent"],
                "workerId": str(worker["child_session_id"] or ""),
                "taskId": str(worker["id"]),
            }
            await _insert_message(
                conn,
                thread_id,
                msg_id=_message_id(thread_id, "worker:started"),
                role="worker",
                kind="worker_started",
                content=task_text,
                status="running",
                metadata=meta,
                created_at=worker["created_at"],
            )
            if raw_status not in ACTIVE_WORKER_STATES:
                await _insert_message(
                    conn,
                    thread_id,
                    msg_id=_message_id(thread_id, "worker:result"),
                    role="worker",
                    kind="worker_result",
                    content=_redact(worker["response"] or "", MAX_MESSAGE_CHARS),
                    status=effective,
                    metadata=meta,
                    created_at=worker["completed_at"] or worker["created_at"],
                )
    _ = resident_id  # caller owns the resident thread id


async def _ensure_resident(session_id: uuid.UUID) -> uuid.UUID:
    existing = await db.fetchval(
        "SELECT id FROM resident_chat_threads WHERE resident_session_id=$1 AND kind='resident'",
        session_id,
    )
    if existing is not None:
        return existing
    created = await _create_resident_thread(db, session_id)
    if created is not None:
        try:
            await _backfill(session_id, created)
        except Exception as error:
            record_failure("resident.threads.backfill", error)
        return created
    return await db.fetchval(
        "SELECT id FROM resident_chat_threads WHERE resident_session_id=$1 AND kind='resident'",
        session_id,
    )


async def record_prompt(
    session_id: uuid.UUID,
    turn_id: str | None,
    text: str,
    *,
    thread_id: str | None = None,
) -> dict[str, str] | None:
    """Mirror one accepted operator prompt into the resident and task chats."""
    if not turn_id or not getattr(db, "connected", False):
        return None
    if not await _is_resident_session(session_id):
        return None
    content = _redact(text, MAX_MESSAGE_CHARS)
    if not content:
        return None
    follow_up: uuid.UUID | None = None
    if thread_id:
        try:
            candidate = uuid.UUID(str(thread_id))
        except (TypeError, ValueError):
            candidate = None
        if candidate is not None:
            owner = await db.fetchval(
                "SELECT resident_session_id FROM resident_chat_threads WHERE id=$1 AND kind='task'",
                candidate,
            )
            if owner == session_id:
                follow_up = candidate
    resident_id = await _ensure_resident(session_id)
    async with db.acquire() as conn, conn.transaction():
        await _insert_message(
            conn,
            resident_id,
            msg_id=_message_id(resident_id, f"user:{turn_id}"),
            role="user",
            kind="prompt",
            content=content,
            metadata={"turnId": turn_id},
        )
        target = follow_up
        if target is None:
            created = await conn.fetchval(
                """INSERT INTO resident_chat_threads
                       (resident_session_id, kind, title, prompt, status, origin_turn_id)
                   VALUES ($1, 'task', $2, $3, 'working', $4)
                   ON CONFLICT (resident_session_id, origin_turn_id)
                       WHERE kind = 'task' AND origin_turn_id IS NOT NULL DO NOTHING
                   RETURNING id""",
                session_id,
                thread_title(text),
                content,
                turn_id,
            )
            if created is not None:
                target = created
            else:
                target = await conn.fetchval(
                    """SELECT id FROM resident_chat_threads
                       WHERE resident_session_id=$1 AND origin_turn_id=$2 AND kind='task'""",
                    session_id,
                    turn_id,
                )
        if target is None:
            return None
        await conn.execute(
            "INSERT INTO resident_chat_turns (thread_id, turn_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            target,
            turn_id,
        )
        await _insert_message(
            conn,
            target,
            msg_id=_message_id(target, f"user:{turn_id}"),
            role="user",
            kind="prompt",
            content=content,
            metadata={"turnId": turn_id},
        )
        await conn.execute(
            "UPDATE resident_chat_threads SET status='working', updated_at=now() WHERE id=$1 AND kind='task'",
            target,
        )
    return {"threadId": str(target), "residentThreadId": str(resident_id)}


async def record_assistant_reply(
    session_id: uuid.UUID,
    turn_id: str | None,
    content: str,
    *,
    failed: bool = False,
) -> None:
    """Attach one persisted terminal reply to the resident and matching task chats."""
    if not turn_id or not getattr(db, "connected", False):
        return
    if not await _is_resident_session(session_id):
        return
    text = _redact(content, MAX_REPLY_CHARS)
    if not text:
        return
    resident_id = await _ensure_resident(session_id)
    async with db.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "SELECT thread_id FROM resident_chat_turns WHERE turn_id=$1", turn_id
        )
        task_ids = {row["thread_id"] for row in rows}
        own = await conn.fetchval(
            """SELECT id FROM resident_chat_threads
               WHERE resident_session_id=$1 AND origin_turn_id=$2 AND kind='task'""",
            session_id,
            turn_id,
        )
        if own is not None:
            task_ids.add(own)
        report_rows = await conn.fetch(
            """SELECT DISTINCT m.thread_id
               FROM agent_messages m
               JOIN resident_chat_threads t ON t.id = m.thread_id
               WHERE m.session_id=$1 AND m.resident_report_turn_id=$2
                 AND m.thread_id IS NOT NULL AND t.resident_session_id=$1""",
            session_id,
            turn_id,
        )
        report_ids = {row["thread_id"] for row in report_rows if row["thread_id"] is not None}
        task_ids |= report_ids
        task_ids.discard(resident_id)
        status = "failed" if failed else "complete"
        meta = {"turnId": turn_id, "failed": bool(failed)}
        await _insert_message(
            conn,
            resident_id,
            msg_id=_message_id(resident_id, f"assistant:{turn_id}"),
            role="assistant",
            kind="message",
            content=text,
            status=status,
            metadata=meta,
            mark_unread=True,
        )
        for thread_id in task_ids:
            is_update = thread_id in report_ids
            inserted = await _insert_message(
                conn,
                thread_id,
                msg_id=_message_id(thread_id, f"assistant:{turn_id}"),
                role="assistant",
                kind="update" if is_update else "reply",
                content=text,
                status=status,
                metadata=meta,
                mark_unread=True,
            )
            if inserted:
                await conn.execute(
                    """UPDATE resident_chat_threads SET status=$2, updated_at=now()
                       WHERE id=$1 AND kind='task'""",
                    thread_id,
                    "failed" if failed else "done",
                )


async def thread_for_parent(parent_session_id: uuid.UUID | None) -> uuid.UUID | None:
    """Resolve the task chat that owns a delegation started by *parent_session_id*."""
    if parent_session_id is None or not getattr(db, "connected", False):
        return None
    parent = await db.fetchrow(
        """SELECT id, parent_session_id, ancestor_session_ids,
                  (claim_kind='turn' AND claim_expires_at > clock_timestamp()
                   AND claim_owner LIKE 'turn:%') AS turn_live,
                  split_part(claim_owner, ':', 2) AS live_turn
           FROM sessions WHERE id=$1""",
        parent_session_id,
    )
    if parent is None:
        return None
    resident = await db.fetchval(
        "SELECT session_id FROM resident_profile WHERE profile_key=$1 AND session_id IS NOT NULL",
        DEFAULT_PROFILE_KEY,
    )
    if resident is None:
        return None
    if parent["id"] == resident:
        if not parent["turn_live"] or not parent["live_turn"]:
            return None
        return await db.fetchval(
            """SELECT t.id FROM resident_chat_threads t
               WHERE t.resident_session_id=$1 AND t.kind='task'
                 AND (t.origin_turn_id=$2 OR EXISTS (
                     SELECT 1 FROM resident_chat_turns r
                     WHERE r.thread_id=t.id AND r.turn_id=$2))
               ORDER BY t.created_at DESC LIMIT 1""",
            resident,
            parent["live_turn"],
        )
    ancestors = parent["ancestor_session_ids"] or []
    if parent["parent_session_id"] == resident or resident in ancestors:
        return await db.fetchval(
            """SELECT m.thread_id FROM agent_messages m
               WHERE m.child_session_id=$1 AND m.thread_id IS NOT NULL
               ORDER BY m.created_at DESC, m.id DESC LIMIT 1""",
            parent_session_id,
        )
    return None


async def record_worker_started(
    thread_id: uuid.UUID | None,
    message_id: uuid.UUID,
    parent_session_id: uuid.UUID | None,
    from_agent: str,
    to_agent: str,
    task: str,
    child_session_id: uuid.UUID | None,
) -> None:
    """Append a worker-start entry to a task chat."""
    _ = parent_session_id
    if thread_id is None or not getattr(db, "connected", False):
        return
    content = _redact(task, MAX_MESSAGE_CHARS)
    async with db.acquire() as conn, conn.transaction():
        await _insert_message(
            conn,
            thread_id,
            msg_id=_message_id(message_id, "worker:started"),
            role="worker",
            kind="worker_started",
            content=content,
            status="running",
            metadata={
                "agent": to_agent,
                "from": from_agent,
                "workerId": str(child_session_id) if child_session_id else "",
                "taskId": str(message_id),
            },
        )
        await conn.execute(
            "UPDATE resident_chat_threads SET status='working', updated_at=now() WHERE id=$1 AND kind='task'",
            thread_id,
        )


async def record_worker_finished(message_id: uuid.UUID, status: str, response: str | None) -> None:
    """Append a worker result entry to its task chat and refresh its status."""
    if not getattr(db, "connected", False):
        return
    row = await db.fetchrow(
        "SELECT thread_id, child_session_id, to_agent FROM agent_messages WHERE id=$1",
        message_id,
    )
    if row is None or row["thread_id"] is None:
        return
    thread_id = row["thread_id"]
    content = _redact(response or "", MAX_MESSAGE_CHARS)
    async with db.acquire() as conn, conn.transaction():
        inserted = await _insert_message(
            conn,
            thread_id,
            msg_id=_message_id(message_id, "worker:result"),
            role="worker",
            kind="worker_result",
            content=content,
            status=status,
            metadata={
                "agent": row["to_agent"],
                "workerId": str(row["child_session_id"]) if row["child_session_id"] else "",
                "taskId": str(message_id),
            },
            mark_unread=True,
        )
        if inserted:
            next_status = (
                "waiting"
                if status == "waiting_approval"
                else (
                    "done"
                    if status == "cancelled"
                    else ("failed" if status in FAILED_WORKER_STATES else "working")
                )
            )
            await conn.execute(
                """UPDATE resident_chat_threads SET status=$2, updated_at=now()
                   WHERE id=$1 AND kind='task' AND status <> 'done'""",
                thread_id,
                next_status,
            )


async def task_thread_owned(session_id: uuid.UUID, thread_id: uuid.UUID) -> bool:
    """Whether *thread_id* is one of Maki's task chats."""
    if not getattr(db, "connected", False):
        return False
    if not await _is_resident_session(session_id):
        return False
    return bool(
        await db.fetchval(
            """SELECT 1 FROM resident_chat_threads
               WHERE id=$1 AND resident_session_id=$2 AND kind='task'""",
            thread_id,
            session_id,
        )
    )


async def record_steering(session_id: uuid.UUID, thread_id: uuid.UUID, text: str) -> bool:
    """Show an operator steering message in the task chat and Maki's home chat."""
    if not getattr(db, "connected", False):
        return False
    if not await _is_resident_session(session_id):
        return False
    content = _redact(text, MAX_MESSAGE_CHARS)
    if not content:
        return False
    if not await task_thread_owned(session_id, thread_id):
        return False
    resident_id = await _ensure_resident(session_id)
    async with db.acquire() as conn, conn.transaction():
        for target in (thread_id, resident_id):
            await _insert_message(
                conn,
                target,
                msg_id=uuid.uuid4(),
                role="user",
                kind="steering",
                content=content,
                metadata={"steering": True},
            )
    return True


async def mark_thread_stopped(session_id: uuid.UUID, thread_id: uuid.UUID) -> bool:
    """Finish a task chat after the operator stopped its workers."""
    if not getattr(db, "connected", False):
        return False
    updated = await db.fetchval(
        """UPDATE resident_chat_threads
           SET status='done', updated_at=now()
           WHERE id=$1 AND resident_session_id=$2 AND kind='task'
           RETURNING id""",
        thread_id,
        session_id,
    )
    return updated is not None


async def _decorate(session_id: uuid.UUID, rows: list[Any]) -> list[dict[str, Any]]:
    if not rows:
        return []
    ids = [row["id"] for row in rows]
    live_turn = await db.fetchval(
        """SELECT split_part(claim_owner, ':', 2) FROM sessions
           WHERE id=$1 AND claim_kind='turn' AND claim_owner LIKE 'turn:%'
             AND claim_expires_at > clock_timestamp()""",
        session_id,
    )
    workers = await db.fetch(
        """SELECT m.thread_id, m.id, m.to_agent, m.status, m.resident_report_turn_id,
                  (m.resident_report_due IS NOT NULL AND m.resident_report_turn_id IS NULL)
                      AS report_pending,
                  (s.claim_expires_at IS NULL OR s.claim_expires_at <= clock_timestamp())
                      AS claim_expired,
                  EXISTS (SELECT 1 FROM permission_approvals p
                          WHERE p.session_id = s.id AND p.status = 'pending')
                      AS pending_approval
           FROM agent_messages m
           LEFT JOIN sessions s ON s.id = m.child_session_id
           WHERE m.thread_id = ANY($1::uuid[])""",
        ids,
    )
    turns = await db.fetch(
        "SELECT thread_id, turn_id FROM resident_chat_turns WHERE thread_id = ANY($1::uuid[])",
        ids,
    )
    turns_by_thread: dict[uuid.UUID, set[str]] = {}
    for row in turns:
        turns_by_thread.setdefault(row["thread_id"], set()).add(row["turn_id"])
    workers_by_thread: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for worker in workers:
        raw = str(worker["status"] or "")
        if raw in ACTIVE_WORKER_STATES:
            if worker["pending_approval"]:
                effective = "waiting_approval"
            elif worker["claim_expired"]:
                effective = "interrupted"
            else:
                effective = raw
        else:
            effective = raw
        workers_by_thread.setdefault(worker["thread_id"], []).append(
            {
                "id": str(worker["id"]),
                "agent": worker["to_agent"] or "",
                "status": raw,
                "effective": effective,
                "reportTurn": worker["resident_report_turn_id"] or "",
                "reportPending": bool(worker["report_pending"]),
            }
        )
    decorated: list[dict[str, Any]] = []
    for row in rows:
        thread_workers = workers_by_thread.get(row["id"], [])
        waiting = any(w["effective"] == "waiting_approval" for w in thread_workers)
        active = [
            w
            for w in thread_workers
            if w["effective"] in ACTIVE_WORKER_STATES or w["effective"] == "waiting_approval"
        ]
        live = live_turn is not None and (
            row["origin_turn_id"] == live_turn
            or live_turn in turns_by_thread.get(row["id"], set())
            or any(w["reportTurn"] == live_turn for w in thread_workers)
        )
        report_pending = any(w["reportPending"] for w in thread_workers)
        stored = str(row["status"] or "working")
        if waiting:
            status = "waiting"
        elif active or live or report_pending:
            status = "working"
        elif stored == "working":
            status = "interrupted"
        else:
            status = stored
        preview = _one_line(
            _redact(row["preview"] or row["prompt"] or "", MAX_PREVIEW_CHARS), MAX_PREVIEW_CHARS
        )
        decorated.append(
            {
                "id": str(row["id"]),
                "kind": row["kind"],
                "title": row["title"] or "New task",
                "prompt": row["prompt"] or "",
                "status": status,
                "unread": bool(row["unread"]),
                "createdAt": _iso(row["created_at"]),
                "updatedAt": _iso(row["updated_at"]),
                "openedAt": _iso(row["opened_at"]),
                "originTurnId": row["origin_turn_id"] or "",
                "folderId": str(row["folder_id"]) if row["folder_id"] else "",
                "workerCount": len(thread_workers),
                "activeWorkers": len(active),
                "agents": sorted({w["agent"] for w in thread_workers if w["agent"]}),
                "preview": preview,
                "lastRole": row["preview_role"] or "",
                "lastMessageAt": _iso(row["last_message_at"]),
            }
        )
    return decorated


_THREAD_COLUMNS = """
    t.id, t.resident_session_id, t.kind, t.title, t.prompt, t.status,
    t.origin_turn_id, t.folder_id, t.unread, t.opened_at, t.created_at, t.updated_at,
    lm.content AS preview, lm.role AS preview_role, lm.created_at AS last_message_at
"""

_LATEST_MESSAGE = """
    LEFT JOIN LATERAL (
        SELECT content, role, created_at FROM resident_chat_messages msg
        WHERE msg.thread_id = t.id ORDER BY msg.seq DESC LIMIT 1
    ) lm ON TRUE
"""


async def list_threads(session_id: uuid.UUID, *, limit: int = 60) -> dict[str, Any]:
    """Return the resident chat plus the task chat history, newest first."""
    if not getattr(db, "connected", False):
        return {"resident": None, "threads": [], "folders": [], "unread": 0, "active": 0}
    if not await _is_resident_session(session_id):
        return {"resident": None, "threads": [], "folders": [], "unread": 0, "active": 0}
    await _ensure_resident(session_id)
    bound = max(1, min(int(limit), MAX_THREADS))
    resident_rows = await db.fetch(
        f"SELECT {_THREAD_COLUMNS} FROM resident_chat_threads t {_LATEST_MESSAGE} "
        "WHERE t.resident_session_id=$1 AND t.kind='resident'",
        session_id,
    )
    task_rows = await db.fetch(
        f"SELECT {_THREAD_COLUMNS} FROM resident_chat_threads t {_LATEST_MESSAGE} "
        "WHERE t.resident_session_id=$1 AND t.kind='task' "
        "ORDER BY t.updated_at DESC, t.id DESC LIMIT $2",
        session_id,
        bound,
    )
    folder_rows = await db.fetch(
        """SELECT id, name, position, created_at, updated_at
           FROM resident_chat_folders
           WHERE resident_session_id=$1
           ORDER BY position ASC, created_at ASC, id ASC""",
        session_id,
    )
    resident = (await _decorate(session_id, list(resident_rows)))[0] if resident_rows else None
    threads = await _decorate(session_id, list(task_rows))
    return {
        "resident": resident,
        "threads": threads,
        "folders": [_folder_json(row) for row in folder_rows],
        "unread": sum(1 for thread in threads if thread["unread"]),
        "active": sum(1 for thread in threads if thread["status"] in {"working", "waiting"}),
    }


async def get_thread(
    session_id: uuid.UUID, thread_id: uuid.UUID, *, limit: int = MAX_MESSAGES
) -> dict[str, Any] | None:
    """Return one thread and its bounded messages in chronological order."""
    if not getattr(db, "connected", False):
        return None
    if not await _is_resident_session(session_id):
        return None
    await _ensure_resident(session_id)
    rows = await db.fetch(
        f"SELECT {_THREAD_COLUMNS} FROM resident_chat_threads t {_LATEST_MESSAGE} "
        "WHERE t.resident_session_id=$1 AND t.id=$2",
        session_id,
        thread_id,
    )
    if not rows:
        return None
    thread = (await _decorate(session_id, list(rows)))[0]
    bound = max(1, min(int(limit), MAX_MESSAGES))
    messages = await db.fetch(
        """SELECT id, role, kind, content, status, metadata, created_at FROM (
               SELECT id, role, kind, content, status, metadata, created_at, seq
               FROM resident_chat_messages WHERE thread_id=$1
               ORDER BY seq DESC LIMIT $2
           ) recent ORDER BY seq ASC""",
        thread_id,
        bound,
    )
    thread["messages"] = [_message_json(row) for row in messages]
    return thread


async def mark_read(session_id: uuid.UUID, thread_id: uuid.UUID) -> bool:
    if not getattr(db, "connected", False):
        return False
    updated = await db.fetchval(
        """UPDATE resident_chat_threads SET unread=FALSE, opened_at=now()
           WHERE id=$1 AND resident_session_id=$2 RETURNING id""",
        thread_id,
        session_id,
    )
    return updated is not None


async def delete_thread(session_id: uuid.UUID, thread_id: uuid.UUID) -> bool:
    """Remove one task chat and its messages; Maki's resident chat stays."""
    return (await delete_threads(session_id, [thread_id])) > 0


async def delete_threads(session_id: uuid.UUID, thread_ids: list[uuid.UUID]) -> int:
    """Remove a batch of task chats atomically; Maki's resident chat stays."""
    if not getattr(db, "connected", False) or not thread_ids:
        return 0
    if not await _is_resident_session(session_id):
        return 0
    unique = list(dict.fromkeys(thread_ids))[:MAX_THREADS]
    async with db.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """SELECT id FROM resident_chat_threads
               WHERE id = ANY($1::uuid[]) AND resident_session_id=$2 AND kind='task'""",
            unique,
            session_id,
        )
        owned = [row["id"] for row in rows]
        if not owned:
            return 0
        await conn.execute(
            "UPDATE agent_messages SET thread_id=NULL WHERE thread_id = ANY($1::uuid[])",
            owned,
        )
        result = await conn.execute(
            """DELETE FROM resident_chat_threads
               WHERE id = ANY($1::uuid[]) AND resident_session_id=$2 AND kind='task'""",
            owned,
            session_id,
        )
    return parse_command_count(result)


async def create_folder(
    session_id: uuid.UUID,
    name: str,
    *,
    thread_id: uuid.UUID | None = None,
    thread_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any] | None:
    """Create a chat folder, optionally moving one or more task chats into it."""
    if not getattr(db, "connected", False):
        return None
    if not await _is_resident_session(session_id):
        return None
    targets: list[uuid.UUID] = []
    if thread_id is not None:
        targets.append(thread_id)
    if thread_ids:
        targets.extend(thread_ids)
    unique_targets = list(dict.fromkeys(targets))[:MAX_THREADS]
    async with db.acquire() as conn, conn.transaction():
        count = await conn.fetchval(
            "SELECT count(*) FROM resident_chat_folders WHERE resident_session_id=$1",
            session_id,
        )
        if int(count or 0) >= MAX_FOLDERS:
            return None
        position = await conn.fetchval(
            """SELECT COALESCE(MAX(position), -1) + 1 FROM resident_chat_folders
               WHERE resident_session_id=$1""",
            session_id,
        )
        row = await conn.fetchrow(
            """INSERT INTO resident_chat_folders (resident_session_id, name, position)
               VALUES ($1, $2, $3)
               RETURNING id, name, position, created_at, updated_at""",
            session_id,
            folder_name(name),
            int(position or 0),
        )
        if unique_targets:
            await conn.execute(
                """UPDATE resident_chat_threads SET folder_id=$3
                   WHERE id = ANY($1::uuid[]) AND resident_session_id=$2 AND kind='task'""",
                unique_targets,
                session_id,
                row["id"],
            )
    return _folder_json(row)


async def rename_folder(
    session_id: uuid.UUID, folder_id: uuid.UUID, name: str
) -> dict[str, Any] | None:
    if not getattr(db, "connected", False):
        return None
    row = await db.fetchrow(
        """UPDATE resident_chat_folders
           SET name=$3, updated_at=now()
           WHERE id=$1 AND resident_session_id=$2
           RETURNING id, name, position, created_at, updated_at""",
        folder_id,
        session_id,
        folder_name(name),
    )
    return _folder_json(row) if row is not None else None


async def reorder_folders(
    session_id: uuid.UUID, folder_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    """Persist an explicit folder order for the sidebar."""
    if not getattr(db, "connected", False):
        return []
    if not await _is_resident_session(session_id):
        return []
    async with db.acquire() as conn, conn.transaction():
        existing_rows = await conn.fetch(
            """SELECT id FROM resident_chat_folders
               WHERE resident_session_id=$1
               ORDER BY position ASC, created_at ASC, id ASC""",
            session_id,
        )
        existing_ids = [row["id"] for row in existing_rows]
        existing_set = set(existing_ids)
        ordered = [fid for fid in dict.fromkeys(folder_ids) if fid in existing_set]
        for fid in existing_ids:
            if fid not in ordered:
                ordered.append(fid)
        for index, fid in enumerate(ordered):
            await conn.execute(
                """UPDATE resident_chat_folders
                   SET position=$3, updated_at=now()
                   WHERE id=$1 AND resident_session_id=$2""",
                fid,
                session_id,
                index,
            )
        rows = await conn.fetch(
            """SELECT id, name, position, created_at, updated_at
               FROM resident_chat_folders
               WHERE resident_session_id=$1
               ORDER BY position ASC, created_at ASC, id ASC""",
            session_id,
        )
    return [_folder_json(row) for row in rows]


async def delete_folder(session_id: uuid.UUID, folder_id: uuid.UUID) -> bool:
    """Delete a folder; its chats stay in history as ungrouped tasks."""
    if not getattr(db, "connected", False):
        return False
    async with db.acquire() as conn, conn.transaction():
        await conn.execute(
            """UPDATE resident_chat_threads SET folder_id=NULL
               WHERE folder_id=$1 AND resident_session_id=$2""",
            folder_id,
            session_id,
        )
        deleted = await conn.fetchval(
            "DELETE FROM resident_chat_folders WHERE id=$1 AND resident_session_id=$2 RETURNING id",
            folder_id,
            session_id,
        )
    return deleted is not None


async def move_thread(
    session_id: uuid.UUID, thread_id: uuid.UUID, folder_id: uuid.UUID | None
) -> dict[str, Any] | None:
    """Place a task chat in a folder, or ungroup it when folder_id is None."""
    result = await move_threads(session_id, [thread_id], folder_id)
    if result is None or not result["threadIds"]:
        return None
    return {"threadId": str(thread_id), "folderId": result["folderId"]}


async def move_threads(
    session_id: uuid.UUID, thread_ids: list[uuid.UUID], folder_id: uuid.UUID | None
) -> dict[str, Any] | None:
    """Atomically place one or more task chats in a folder, or ungroup them."""
    if not getattr(db, "connected", False) or not thread_ids:
        return None
    if not await _is_resident_session(session_id):
        return None
    unique = list(dict.fromkeys(thread_ids))[:MAX_THREADS]
    async with db.acquire() as conn, conn.transaction():
        if folder_id is not None:
            owned_folder = await conn.fetchval(
                "SELECT 1 FROM resident_chat_folders WHERE id=$1 AND resident_session_id=$2",
                folder_id,
                session_id,
            )
            if owned_folder is None:
                return None
        rows = await conn.fetch(
            """UPDATE resident_chat_threads SET folder_id=$3
               WHERE id = ANY($1::uuid[]) AND resident_session_id=$2 AND kind='task'
               RETURNING id""",
            unique,
            session_id,
            folder_id,
        )
    moved_ids = [str(row["id"]) for row in rows]
    return {
        "threadIds": moved_ids,
        "moved": len(moved_ids),
        "folderId": str(folder_id) if folder_id else "",
    }


async def clear_session(session_id: uuid.UUID) -> int:
    """Remove all thread history for a resident session (chat clear)."""
    if not getattr(db, "connected", False):
        return 0
    async with db.acquire() as conn, conn.transaction():
        await conn.execute(
            """UPDATE agent_messages SET thread_id=NULL
               WHERE thread_id IN (
                   SELECT id FROM resident_chat_threads WHERE resident_session_id=$1
               )""",
            session_id,
        )
        result = await conn.execute(
            "DELETE FROM resident_chat_threads WHERE resident_session_id=$1",
            session_id,
        )
        await conn.execute(
            "DELETE FROM resident_chat_folders WHERE resident_session_id=$1",
            session_id,
        )
    return parse_command_count(result)
