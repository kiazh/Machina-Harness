"""Fenced, one-shot delivery of approved focused-control presses to the local notch."""

from __future__ import annotations

import json
import re
import uuid
from contextvars import ContextVar

from machina.core.exceptions import ToolError

OPERATION = "tool.resident_desktop_press"
OUTCOMES = frozenset({"pressed", "changed", "permission", "unknown"})
worker_turn: ContextVar[tuple[uuid.UUID, str] | None] = ContextVar(
    "resident_desktop_worker_turn", default=None
)

_WORKER = """
    JOIN resident_profile p ON p.session_id=s.parent_session_id AND p.profile_key='default'
    JOIN agent_messages m ON m.session_id=p.session_id AND m.child_session_id=s.id
    JOIN permission_approvals a ON a.session_id=s.id
    WHERE NOT p.paused AND NOT s.is_fork AND m.status='running' AND s.claim_kind='turn'
      AND s.claim_expires_at > clock_timestamp()
      AND a.operation='tool.resident_desktop_press' AND a.status='claimed'
      AND NOT EXISTS (
          SELECT 1 FROM resident_actions r WHERE r.approval_id=a.request_id
          AND r.action='approval.resolve' AND (r.grant_id IS NOT NULL
              OR r.detail->>'authority'='resident_grant')
      )
"""

_PENDING = (
    """
    FROM resident_desktop_actions q JOIN sessions s ON s.id=q.worker_id AND s.claim_owner=q.turn_owner
    """
    + _WORKER
    + """
      AND q.approval_id=a.request_id AND q.claim_token IS NULL AND q.outcome IS NULL
      AND q.expires_at > clock_timestamp()
    """
)


def action_spec(args: dict) -> dict:
    bundle, label = args.get("bundle"), args.get("label")
    if (
        not isinstance(bundle, str)
        or not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", bundle)
        or len(bundle) > 160
    ):
        raise ToolError("Provide the target application's exact macOS bundle identifier")
    if (
        not isinstance(label, str)
        or not label.strip()
        or len(label) > 160
        or not label.isprintable()
    ):
        raise ToolError("Provide the exact visible control label")
    from machina.memory.redaction import redact_secrets

    preview = json.dumps({"app": bundle, "press": label}, ensure_ascii=False)
    if redact_secrets(preview).text != preview:
        raise ToolError("The control label cannot be shown exactly for review")
    return {
        "operation": OPERATION,
        "content": preview,
        "capabilities": ["desktop-focused-control"],
    }


async def enqueue(
    worker: uuid.UUID, owner: str, approval: str, digest: str, bundle: str, label: str
) -> uuid.UUID | None:
    from machina.db.connection import db

    return await db.fetchval(
        """
        INSERT INTO resident_desktop_actions (approval_id,worker_id,turn_owner,bundle,label)
        SELECT a.request_id,s.id,s.claim_owner,$5,$6 FROM sessions s
        """
        + _WORKER
        + """
          AND s.id=$1 AND s.claim_owner=$2 AND a.request_id=$3 AND a.digest=$4
        LIMIT 1 FOR SHARE OF s,p,m,a
        ON CONFLICT (approval_id) DO NOTHING RETURNING id
        """,
        worker,
        owner,
        approval,
        digest,
        bundle,
        label,
    )


async def pending() -> list[dict[str, str]]:
    from machina.db.connection import db

    rows = await db.fetch(
        "SELECT DISTINCT q.id,q.bundle,q.label,q.expires_at "
        + _PENDING
        + " ORDER BY q.expires_at LIMIT 4"
    )
    return [{"id": str(row["id"]), "bundle": row["bundle"], "label": row["label"]} for row in rows]


async def claim(action: uuid.UUID) -> uuid.UUID | None:
    from machina.db.connection import db

    return await db.fetchval(
        "WITH eligible AS (SELECT q.id "
        + _PENDING
        + " AND q.id=$1 LIMIT 1 FOR UPDATE OF q FOR SHARE OF s,p,m,a) "
        "UPDATE resident_desktop_actions q SET claim_token=gen_random_uuid() "
        "FROM eligible WHERE q.id=eligible.id RETURNING q.claim_token",
        action,
    )


async def finish(action: uuid.UUID, token: uuid.UUID, result: str) -> bool:
    from machina.db.connection import db

    if result not in OUTCOMES:
        return False
    return bool(
        await db.fetchval(
            "UPDATE resident_desktop_actions SET outcome=$3 WHERE id=$1 AND claim_token=$2 "
            "AND outcome IS NULL RETURNING TRUE",
            action,
            token,
            result,
        )
    )


async def outcome(action: uuid.UUID) -> str | None:
    from machina.db.connection import db

    return await db.fetchval("SELECT outcome FROM resident_desktop_actions WHERE id=$1", action)


async def cancel(action: uuid.UUID) -> bool:
    """True only when a cancellation prevented a native claim."""
    from machina.db.connection import db

    return bool(
        await db.fetchval(
            "UPDATE resident_desktop_actions SET outcome='cancelled' "
            "WHERE id=$1 AND claim_token IS NULL AND outcome IS NULL RETURNING TRUE",
            action,
        )
    )
