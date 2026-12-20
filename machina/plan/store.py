"""Durable plan index and task execution links.

The change folder owns the prose. These rows give the harness stable IDs,
approval state, and the link from a planned task to the resident goal that
executes it. No file content is duplicated here beyond the title/summary and
the task text the planner explicitly supplied.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from machina.db.connection import db
from machina.resident import store as resident_store


def workspace_key(workspace: str | Any) -> str:
    return str(Path(workspace).expanduser().resolve())


def _uuid_or_none(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _row(row: Any) -> dict[str, Any]:
    result = {key: _jsonable(row[key]) for key in row.keys()}
    for field in ("acceptance", "depends_on"):
        value = result.get(field)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                parsed = []
            result[field] = parsed if isinstance(parsed, list) else []
    return result


async def ensure_change(
    workspace: str,
    change_id: str,
    title: str,
    summary: str,
    *,
    created_by: str = "",
    session_id: str | uuid.UUID | None = None,
) -> dict[str, Any]:
    row = await db.fetchrow(
        """
        INSERT INTO plan_changes
            (workspace_root, change_id, title, summary, created_by, session_id)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (workspace_root, change_id) DO UPDATE
        SET title = EXCLUDED.title,
            summary = EXCLUDED.summary,
            session_id = COALESCE(plan_changes.session_id, EXCLUDED.session_id),
            updated_at = CASE
                WHEN plan_changes.title IS DISTINCT FROM EXCLUDED.title
                  OR plan_changes.summary IS DISTINCT FROM EXCLUDED.summary
                THEN now()
                ELSE plan_changes.updated_at
            END
        RETURNING *
        """,
        workspace_key(workspace),
        change_id,
        title,
        summary,
        created_by,
        _uuid_or_none(session_id),
    )
    if row is None:  # pragma: no cover
        raise ValueError("plan change write failed")
    return _row(row)


async def sync_tasks(change_uuid: str | uuid.UUID, items: list[dict[str, Any]]) -> None:
    for item in items:
        status = "done" if item.get("completed") else "pending"
        await db.execute(
            """
            INSERT INTO plan_tasks
                (change_id, task_key, title, detail, acceptance, status, position,
                 depends_on, agent, verify_command)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8::jsonb, $9, $10)
            ON CONFLICT (change_id, task_key) DO UPDATE
            SET title = EXCLUDED.title,
                detail = EXCLUDED.detail,
                acceptance = EXCLUDED.acceptance,
                depends_on = EXCLUDED.depends_on,
                agent = EXCLUDED.agent,
                verify_command = EXCLUDED.verify_command,
                position = EXCLUDED.position,
                updated_at = now(),
                status = CASE
                    WHEN plan_tasks.goal_id IS NOT NULL THEN plan_tasks.status
                    WHEN EXCLUDED.status = 'done' AND plan_tasks.status <> 'done' THEN 'done'
                    ELSE plan_tasks.status
                END
            """,
            uuid.UUID(str(change_uuid)),
            item["key"],
            item["title"],
            item.get("detail") or "",
            json.dumps(item.get("acceptance") or []),
            status,
            int(item.get("position") or 0),
            json.dumps(item.get("depends_on") or []),
            item.get("agent") or "harness",
            item.get("verify") or "",
        )
    keys = [item["key"] for item in items]
    await db.execute(
        """
        UPDATE plan_tasks SET status = 'cancelled', updated_at = now()
        WHERE change_id = $1
          AND goal_id IS NULL
          AND status NOT IN ('done', 'cancelled')
          AND NOT (task_key = ANY($2::text[]))
        """,
        uuid.UUID(str(change_uuid)),
        keys,
    )


_CHANGE_COUNTS = """
    LEFT JOIN LATERAL (
        SELECT count(*) FILTER (WHERE status <> 'cancelled')::int AS task_count,
               count(*) FILTER (WHERE status = 'done')::int AS done_count,
               count(*) FILTER (WHERE status = 'running')::int AS running_count
        FROM plan_tasks WHERE change_id = c.id
    ) counts ON TRUE
"""


async def list_changes(
    workspace: str | None,
    *,
    session_id: str | uuid.UUID | None = None,
    include_archived: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    rows = await db.fetch(
        f"""
        SELECT c.*, coalesce(counts.task_count, 0) AS task_count,
               coalesce(counts.done_count, 0) AS done_count,
               coalesce(counts.running_count, 0) AS running_count
        FROM plan_changes c
        {_CHANGE_COUNTS}
        WHERE ($1::text IS NULL OR c.workspace_root = $1)
          AND ($2::uuid IS NULL OR c.session_id = $2)
          AND ($3 OR c.status <> 'archived')
        ORDER BY c.updated_at DESC
        LIMIT $4
        """,
        workspace_key(workspace) if workspace else None,
        _uuid_or_none(session_id),
        include_archived,
        max(1, min(int(limit), 200)),
    )
    return [_row(row) for row in rows]


async def find_change(
    change_id: str, *, session_id: str | uuid.UUID | None = None
) -> dict[str, Any] | None:
    row = await db.fetchrow(
        f"""
        SELECT c.*, coalesce(counts.task_count, 0) AS task_count,
               coalesce(counts.done_count, 0) AS done_count,
               coalesce(counts.running_count, 0) AS running_count
        FROM plan_changes c
        {_CHANGE_COUNTS}
        WHERE c.change_id = $1
          AND ($2::uuid IS NULL OR c.session_id = $2)
        ORDER BY c.updated_at DESC
        LIMIT 1
        """,
        change_id,
        _uuid_or_none(session_id),
    )
    return _row(row) if row else None


async def get_change(workspace: str, change_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        f"""
        SELECT c.*, coalesce(counts.task_count, 0) AS task_count,
               coalesce(counts.done_count, 0) AS done_count,
               coalesce(counts.running_count, 0) AS running_count
        FROM plan_changes c
        {_CHANGE_COUNTS}
        WHERE c.workspace_root = $1 AND c.change_id = $2
        """,
        workspace_key(workspace),
        change_id,
    )
    return _row(row) if row else None


async def list_tasks(change_uuid: str | uuid.UUID) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT t.*, g.status AS goal_status,
               g.heartbeat_worker_id::text AS worker_session_id,
               worker.status AS worker_status,
               left(worker.response, 1500) AS worker_response
        FROM plan_tasks t
        LEFT JOIN resident_goals g ON g.id = t.goal_id
        LEFT JOIN sessions s ON s.id = g.heartbeat_worker_id
        LEFT JOIN LATERAL (
            SELECT m.status, m.response
            FROM agent_messages m
            WHERE m.child_session_id = g.heartbeat_worker_id
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT 1
        ) worker ON TRUE
        WHERE t.change_id = $1
        ORDER BY t.position, t.created_at
        """,
        uuid.UUID(str(change_uuid)),
    )
    tasks = [_row(row) for row in rows]
    by_key = {task["task_key"]: task for task in tasks}
    for task in tasks:
        blocked = [
            by_key[key]["title"]
            for key in task.get("depends_on") or []
            if key in by_key and by_key[key]["status"] != "done"
        ]
        task["blocked_by"] = blocked
        task["dependencies_done"] = not blocked
    return tasks


async def reopen(change_uuid: str | uuid.UUID) -> dict[str, Any] | None:
    row = await db.fetchrow(
        """
        UPDATE plan_changes
        SET status = 'draft', approved_at = NULL, updated_at = now()
        WHERE id = $1 AND status IN ('approved', 'active', 'done')
        RETURNING *
        """,
        uuid.UUID(str(change_uuid)),
    )
    return _row(row) if row else None


async def approve(change_uuid: str | uuid.UUID) -> dict[str, Any] | None:
    row = await db.fetchrow(
        """
        UPDATE plan_changes
        SET status = 'approved', approved_at = coalesce(approved_at, now()), updated_at = now()
        WHERE id = $1 AND status IN ('draft', 'approved')
        RETURNING *
        """,
        uuid.UUID(str(change_uuid)),
    )
    return _row(row) if row else None


async def start_task(task_uuid: str | uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(str(task_uuid))
    async with db.acquire() as conn, conn.transaction():
        task = await conn.fetchrow(
            """
            SELECT t.*, c.status AS change_status, c.change_id AS change_key,
                   c.title AS change_title
            FROM plan_tasks t JOIN plan_changes c ON c.id = t.change_id
            WHERE t.id = $1
            FOR UPDATE OF t
            """,
            uid,
        )
        if task is None:
            raise ValueError("plan task not found")
        if task["change_status"] not in ("approved", "active", "done"):
            raise ValueError("approve the plan before starting a task")
        if task["status"] in ("done", "cancelled"):
            raise ValueError("this task is already closed")
        paused = await conn.fetchval(
            "SELECT paused FROM resident_profile WHERE profile_key = 'default'"
        )
        if paused:
            raise ValueError("resume Maki before starting a plan task")
        depends_on = task["depends_on"] or []
        if isinstance(depends_on, str):
            try:
                depends_on = json.loads(depends_on)
            except (TypeError, ValueError):
                depends_on = []
        if depends_on:
            rows = await conn.fetch(
                "SELECT title, status FROM plan_tasks "
                "WHERE change_id = $1 AND task_key = ANY($2::text[])",
                task["change_id"],
                depends_on,
            )
            blocked = [row["title"] for row in rows if row["status"] != "done"]
            if blocked:
                raise ValueError("blocked by: " + ", ".join(blocked))
        if task["goal_id"] is not None:
            goal = await conn.fetchrow(
                "SELECT id::text AS id, status FROM resident_goals WHERE id = $1",
                task["goal_id"],
            )
            return _row(goal) if goal else {"id": str(task["goal_id"]), "status": "missing"}

        acceptance = task["acceptance"] or []
        if isinstance(acceptance, str):
            try:
                acceptance = json.loads(acceptance)
            except (TypeError, ValueError):
                acceptance = []
        if not isinstance(acceptance, list):
            acceptance = []
        detail = (
            f"OpenSpec change: `{task['change_key']}`\n"
            f"Task: {task['title']}\n"
            + (
                "Acceptance:\n" + "\n".join(f"- {item}" for item in acceptance) + "\n"
                if acceptance
                else ""
            )
            + (f"\n{task['detail']}\n" if task["detail"] else "")
            + (
                f"\nBefore reporting complete, run: {task['verify_command']}\n"
                if task["verify_command"]
                else ""
            )
            + "Work only on this task in the current workspace. Return the change you made, "
            "the verification you ran, and any remaining gap."
        )
        await conn.execute(
            "UPDATE resident_profile SET heartbeat_enabled = TRUE, updated_at = now() "
            "WHERE profile_key = 'default' AND NOT heartbeat_enabled"
        )
        goal = await conn.fetchrow(
            """
            INSERT INTO resident_goals
                (title, detail, budget, heartbeat_requested, plan_task_id, worker_agent)
            VALUES ($1, $2, '{}'::jsonb, TRUE, $3, $4)
            RETURNING id::text AS id, title, detail, status, created_at, updated_at
            """,
            task["title"],
            detail,
            uid,
            task["agent"] or "harness",
        )
        if goal is None:  # pragma: no cover
            raise ValueError("goal write failed")
        await conn.execute(
            "UPDATE plan_tasks SET status = 'running', goal_id = $2, updated_at = now() "
            "WHERE id = $1",
            uid,
            goal["id"],
        )
        await conn.execute(
            "UPDATE plan_changes SET status = 'active', updated_at = now() WHERE id = $1",
            task["change_id"],
        )
        return _row(goal)


async def _cancel_goal(goal_id: Any) -> bool:
    if goal_id is None:
        return False
    try:
        return await resident_store.set_goal_status(str(goal_id), "cancelled")
    except Exception:
        return False


async def cancel_task(task_uuid: str | uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(str(task_uuid))
    async with db.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT t.*, c.change_id AS change_key FROM plan_tasks t "
            "JOIN plan_changes c ON c.id=t.change_id WHERE t.id=$1 FOR UPDATE OF t",
            uid,
        )
        if row is None:
            raise ValueError("plan task not found")
        if row["status"] == "done":
            raise ValueError("a completed task cannot be cancelled")
        if row["status"] == "cancelled":
            return {"taskId": str(uid), "status": "cancelled", "goalId": None}
        await conn.execute(
            "UPDATE plan_tasks SET status='cancelled', updated_at=now() WHERE id=$1",
            uid,
        )
        goal_id = row["goal_id"]
    cancelled_worker = await _cancel_goal(goal_id)
    return {
        "taskId": str(uid),
        "status": "cancelled",
        "goalId": str(goal_id) if goal_id else None,
        "cancelledWorker": cancelled_worker,
    }


async def retry_task(task_uuid: str | uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(str(task_uuid))
    async with db.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT * FROM plan_tasks WHERE id=$1 FOR UPDATE",
            uid,
        )
        if row is None:
            raise ValueError("plan task not found")
        if row["status"] == "done":
            raise ValueError("a completed task cannot be retried")
        goal_id = row["goal_id"]
        await conn.execute(
            "UPDATE plan_tasks SET status='pending', goal_id=NULL, evidence='', "
            "updated_at=now() WHERE id=$1",
            uid,
        )
    await _cancel_goal(goal_id)
    return {"taskId": str(uid), "status": "pending"}


async def change_info_for_task(task_uuid: str | uuid.UUID) -> dict[str, str]:
    row = await db.fetchrow(
        "SELECT c.change_id, c.workspace_root, c.id::text AS change_uuid "
        "FROM plan_tasks t JOIN plan_changes c ON c.id=t.change_id WHERE t.id=$1",
        uuid.UUID(str(task_uuid)),
    )
    if row is None:
        raise ValueError("plan task not found")
    return {
        "change_id": row["change_id"],
        "workspace_root": row["workspace_root"],
        "change_uuid": row["change_uuid"],
    }


async def change_id_for_task(task_uuid: str | uuid.UUID) -> str:
    return (await change_info_for_task(task_uuid))["change_id"]


async def finish_task(task_uuid: str | uuid.UUID, *, evidence: str = "") -> dict[str, Any]:
    uid = uuid.UUID(str(task_uuid))
    async with db.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            UPDATE plan_tasks
            SET status = 'done', evidence = $2, updated_at = now()
            WHERE id = $1 AND status IN ('pending', 'running', 'review', 'blocked')
            RETURNING change_id, title
            """,
            uid,
            evidence.strip()[:2_000],
        )
        if row is None:
            raise ValueError("plan task is not open")
        change_id = row["change_id"]
        remaining = await conn.fetchval(
            "SELECT count(*) FROM plan_tasks WHERE change_id = $1 "
            "AND status NOT IN ('done', 'cancelled')",
            change_id,
        )
        if not remaining:
            await conn.execute(
                "UPDATE plan_changes SET status = 'done', updated_at = now() WHERE id = $1",
                change_id,
            )
        return {
            "changeId": str(change_id),
            "title": row["title"],
            "remaining": int(remaining or 0),
        }


async def append_task_evidence(task_uuid: str | uuid.UUID, evidence: str) -> bool:
    """Append bounded ship/worktree evidence to an open plan task.

    Keeps the existing evidence text and appends the new line separated by a
    newline, bounded to the 2,000-character evidence contract. A task that is
    already closed is left untouched (returns False).
    """
    text = " ".join(str(evidence or "").replace("\x00", "").split()).strip()[:900]
    if not text:
        return False
    try:
        uid = uuid.UUID(str(task_uuid))
    except (TypeError, ValueError):
        return False
    result = await db.execute(
        """
        UPDATE plan_tasks
        SET evidence = CASE
                WHEN evidence IS NULL OR evidence = '' THEN $2
                ELSE right(evidence || E'\n' || $2, 2000)
            END,
            updated_at = now()
        WHERE id = $1 AND status NOT IN ('done', 'cancelled')
        """,
        uid,
        text,
    )
    return result.endswith("1") if isinstance(result, str) else bool(result)


async def attach_pr_url(
    change_id: str | uuid.UUID, url: str, workspace: str | Path | None = None
) -> bool:
    """Record a shipped PR URL on the OpenSpec change row (bounded URL)."""
    clean = str(url or "").strip()
    if not clean or len(clean) > 500 or not clean.startswith("https://"):
        return False
    try:
        uid = uuid.UUID(str(change_id))
    except (TypeError, ValueError):
        uid = None
    if uid is not None:
        result = await db.execute(
            "UPDATE plan_changes SET pr_url = $2, updated_at = now() WHERE id = $1",
            uid,
            clean,
        )
        return result.endswith("1") if isinstance(result, str) else bool(result)
    if workspace is not None:
        result = await db.execute(
            """UPDATE plan_changes SET pr_url = $3, updated_at = now()
               WHERE workspace_root = $1 AND change_id = $2""",
            workspace_key(workspace),
            str(change_id),
            clean,
        )
        return result.endswith("1") if isinstance(result, str) else bool(result)
    return False


async def set_issue_url(task_uuid: str | uuid.UUID, url: str) -> None:
    await db.execute(
        "UPDATE plan_tasks SET issue_url=$2, updated_at=now() WHERE id=$1",
        uuid.UUID(str(task_uuid)),
        url,
    )


async def set_pr_url(change_uuid: str | uuid.UUID, url: str) -> None:
    await db.execute(
        "UPDATE plan_changes SET pr_url=$2, updated_at=now() WHERE id=$1",
        uuid.UUID(str(change_uuid)),
        url,
    )


async def clear_changes(workspace: str | None = None, *, scope: str = "finished") -> int:
    if scope not in ("finished", "all"):
        raise ValueError("clear scope must be finished or all")
    where = "($1::text IS NULL OR c.workspace_root = $1)"
    if scope == "all":
        running = await db.fetchval(
            "SELECT count(*) FROM plan_tasks t JOIN plan_changes c ON c.id=t.change_id "
            "WHERE ($1::text IS NULL OR c.workspace_root=$1) AND t.status='running'",
            workspace_key(workspace) if workspace else None,
        )
        if running:
            raise ValueError("stop running tasks before clearing all plans")
    else:
        where += (
            " AND (c.status IN ('done','archived') OR ("
            "EXISTS (SELECT 1 FROM plan_tasks t WHERE t.change_id=c.id) AND "
            "NOT EXISTS (SELECT 1 FROM plan_tasks t WHERE t.change_id=c.id "
            "AND t.status <> 'done')))"
        )
    deleted = await db.fetchval(
        f"WITH removed AS (DELETE FROM plan_changes c WHERE {where} RETURNING 1) "
        "SELECT count(*) FROM removed",
        workspace_key(workspace) if workspace else None,
    )
    return int(deleted or 0)


async def mark_archived(change_uuid: str | uuid.UUID) -> None:
    await db.execute(
        "UPDATE plan_changes SET status = 'archived', archived_at = now(), updated_at = now() "
        "WHERE id = $1",
        uuid.UUID(str(change_uuid)),
    )


async def worker_finished(child_session_id: str | uuid.UUID, status: str) -> int:
    """Move a running plan task to review/blocked when its worker settles."""
    terminal = "review" if status == "complete" else "blocked"
    changed = await db.fetchval(
        """
        WITH updated AS (
            UPDATE plan_tasks t
            SET status = $2, updated_at = now()
            FROM resident_goals g
            WHERE t.goal_id = g.id
              AND g.heartbeat_worker_id = $1
              AND t.status = 'running'
            RETURNING 1
        )
        SELECT count(*) FROM updated
        """,
        uuid.UUID(str(child_session_id)),
        terminal,
    )
    return int(changed or 0)
