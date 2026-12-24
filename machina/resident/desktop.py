"""Fenced, one-shot delivery of approved focused-control presses to the local notch."""

from __future__ import annotations

import json
import re
import uuid
from contextvars import ContextVar
from urllib.parse import urlsplit

from machina.core.exceptions import ToolError
from machina.resident import platform_support

OPERATION = "tool.resident_desktop_press"
SEQUENCE_OPERATION = "tool.resident_desktop_run"
TOOL_NAMES = ("computer", "resident_desktop_run", "resident_desktop_press")
KEYS = frozenset(
    {
        "cmd+l",
        "cmd+a",
        "cmd+f",
        "cmd+t",
        "cmd+w",
        "return",
        "escape",
        "tab",
        "shift+tab",
        "space",
        "backspace",
        "up",
        "down",
        "left",
        "right",
    }
)
OUTCOMES = frozenset({"pressed", "changed", "permission", "screen-permission", "unknown"})
worker_turn: ContextVar[tuple[uuid.UUID, str] | None] = ContextVar(
    "resident_desktop_worker_turn", default=None
)

_WORKER = """
    JOIN resident_profile p ON p.session_id=s.parent_session_id AND p.profile_key='default'
    JOIN agent_messages m ON m.session_id=p.session_id AND m.child_session_id=s.id
    JOIN permission_approvals a ON a.session_id=s.id
    WHERE NOT p.paused AND NOT s.is_fork AND m.status='running' AND s.claim_kind='turn'
      AND s.claim_expires_at > clock_timestamp()
      AND a.operation IN ('tool.resident_desktop_press','tool.resident_desktop_run')
      AND a.status='claimed'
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

_OWNED_ACTION = (
    """FROM resident_desktop_actions q
       JOIN sessions s ON s.id=q.worker_id AND s.claim_owner=q.turn_owner """
    + _WORKER
    + """ AND q.id=$1 AND q.approval_id=a.request_id
          AND q.expires_at > clock_timestamp() """
)

_OWNED_AFTER_LOCK = (
    """
    WITH owned AS MATERIALIZED (
        SELECT q.claim_token, q.expires_at, s.claim_expires_at
    """
    + _OWNED_ACTION
    + """
        FOR UPDATE OF q FOR SHARE OF s,p,m,a
    )
    SELECT 1 FROM owned WHERE LEAST(expires_at, claim_expires_at) > clock_timestamp()
    """
)


def action_spec(args: dict) -> dict:
    if not (platform_support.is_macos() or platform_support.is_windows()):
        raise ToolError(
            "Focused desktop input is delivered only by the local Maki desktop companion "
            "and is unavailable on this platform"
        )
    bundle, label = args.get("bundle"), args.get("label")
    if platform_support.is_windows():
        valid_bundle = (
            isinstance(bundle, str)
            and len(bundle) <= 160
            and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,159}", bundle))
        )
        bundle_hint = "Provide the target Windows app name or executable (for example mspaint.exe)"
    else:
        valid_bundle = (
            isinstance(bundle, str)
            and len(bundle) <= 160
            and bool(re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", bundle))
        )
        bundle_hint = "Provide the target application's exact macOS bundle identifier"
    if not valid_bundle:
        raise ToolError(bundle_hint)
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


def sequence_spec(args: dict) -> dict:
    from machina.memory.redaction import redact_secrets

    bundle, steps = args.get("bundle"), args.get("steps")
    action_spec({"bundle": bundle, "label": "Desktop input"})
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ToolError("Supply one to eight desktop steps in order")
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ToolError("Every desktop step must be an object")
        action = step.get("action")
        if action == "open" and set(step) == {"action"}:
            continue
        if action == "navigate" and set(step) == {"action", "url"} and _web_url(step["url"]):
            continue
        if (
            action == "key"
            and set(step) == {"action", "key"}
            and isinstance(step["key"], str)
            and step["key"] in KEYS
        ):
            continue
        if action == "type" and set(step) == {"action", "text"}:
            text = step["text"]
            if isinstance(text, str) and 0 < len(text) <= 240 and text.isprintable():
                continue
        if action in ("click", "move") and set(step) == {"action", "x", "y"}:
            if all(type(step[axis]) is int and abs(step[axis]) <= 32_768 for axis in ("x", "y")):
                continue
        if action == "scroll" and set(step) == {"action", "lines"}:
            if type(step["lines"]) is int and 0 < abs(step["lines"]) <= 12:
                continue
        if action == "read" and index == len(steps) - 1 and set(step) <= {"action", "waitMs"}:
            delay = step.get("waitMs", 250)
            if type(delay) is int and 0 <= delay <= 2_500:
                continue
        raise ToolError(
            f"Invalid desktop step {index + 1} ({action or 'missing action'}). "
            "Allowed steps: open; navigate with a public http(s) url; key with a listed "
            "key; type with printable text up to 240 characters; click or move with x,y; "
            "scroll with lines; and read last with waitMs from 0 to 2500."
        )
    content = json.dumps({"app": bundle, "steps": steps}, ensure_ascii=False, sort_keys=True)
    if len(content) > 3500 or redact_secrets(content).text != content:
        raise ToolError("The desktop sequence must be bounded and visible in full for review")
    return {"operation": SEQUENCE_OPERATION, "content": content, "capabilities": ["desktop-input"]}


def _web_url(raw: object) -> bool:
    if (
        not isinstance(raw, str)
        or not raw.startswith(("https://", "http://"))
        or len(raw) > 2_048
        or not raw.isascii()
        or not raw.isprintable()
        or " " in raw
        or "\\" in raw
        or re.search(r"%(?![0-9a-fA-F]{2})", raw)
    ):
        return False
    try:
        url = urlsplit(raw)
        return bool(
            url.hostname and url.username is None and url.password is None and url.port != 0
        )
    except ValueError:
        return False


async def enqueue(
    worker: uuid.UUID,
    owner: str,
    approval: str,
    digest: str,
    bundle: str,
    label: str,
    steps: list[dict] | None = None,
) -> uuid.UUID | None:
    from machina.db.connection import db

    action_id = await db.fetchval(
        """
        WITH eligible AS MATERIALIZED (
            SELECT a.request_id,s.id,s.claim_owner,s.claim_expires_at FROM sessions s
        """
        + _WORKER
        + """
            AND s.id=$1 AND s.claim_owner=$2 AND a.request_id=$3 AND a.digest=$4 AND a.operation=$8
            LIMIT 1 FOR SHARE OF s,p,m,a
        )
        INSERT INTO resident_desktop_actions (approval_id,worker_id,turn_owner,bundle,label,steps)
        SELECT request_id,id,claim_owner,$5,$6,$7::jsonb FROM eligible
        WHERE claim_expires_at > clock_timestamp()
        ON CONFLICT (approval_id) DO NOTHING RETURNING id
        """,
        worker,
        owner,
        approval,
        digest,
        bundle,
        label,
        json.dumps(steps) if steps is not None else None,
        SEQUENCE_OPERATION if steps is not None else OPERATION,
    )
    if action_id is not None:
        try:
            from machina.resident import receipts

            await receipts.emit(
                "desktop",
                "desktop.enqueue",
                subject=bundle,
                session_id=str(worker),
                approval_id=approval,
                approval_digest=digest,
                outcome="queued",
                action_detail={
                    "bundle": bundle,
                    "label": label,
                    "steps": len(steps) if steps is not None else 1,
                },
                payload={
                    "actionId": str(action_id),
                    "bundle": bundle,
                    "label": label,
                    "stepCount": len(steps) if steps is not None else 1,
                    "requiresLocalNotch": True,
                },
                limits_disclosed=[
                    "Desktop input is delivered only to the authenticated local notch, expires in about 40 seconds, is one-shot, and requires the exact approved digest."
                ],
                provenance={"surface": "desktop"},
            )
        except Exception:
            pass
    return action_id


async def pending(approval_id: str | None = None) -> list[dict]:
    from machina.db.connection import db

    rows = await db.fetch(
        "SELECT DISTINCT q.id,q.approval_id,q.bundle,q.label,q.steps,q.expires_at "
        + _PENDING
        + " AND ($1::text IS NULL OR q.approval_id=$1) ORDER BY q.expires_at LIMIT 4",
        approval_id,
    )
    return [
        {
            "id": str(row["id"]),
            "approvalId": row["approval_id"],
            "bundle": row["bundle"],
            "label": row["label"],
            "steps": json.loads(row["steps"]) if isinstance(row["steps"], str) else row["steps"],
        }
        for row in rows
    ]


async def claim(action: uuid.UUID) -> uuid.UUID | None:
    from machina.db.connection import db

    return await db.fetchval(
        "WITH eligible AS MATERIALIZED (SELECT q.id,q.expires_at,s.claim_expires_at "
        + _PENDING
        + " AND q.id=$1 LIMIT 1 FOR UPDATE OF q FOR SHARE OF s,p,m,a) "
        "UPDATE resident_desktop_actions q SET claim_token=gen_random_uuid() "
        "FROM eligible WHERE q.id=eligible.id "
        "AND LEAST(eligible.expires_at,eligible.claim_expires_at) > clock_timestamp() "
        "RETURNING q.claim_token",
        action,
    )


async def finish(
    action: uuid.UUID,
    token: uuid.UUID,
    result: str,
    steps_done: int | None = None,
    observation: str | None = None,
) -> bool:
    from machina.db.connection import db
    from machina.memory.redaction import redact_secrets

    if result not in OUTCOMES:
        return False
    updated = await db.fetchrow(
        """UPDATE resident_desktop_actions SET outcome=$3,steps_done=$4,observation=$5
            WHERE id=$1 AND claim_token=$2 AND outcome IS NULL
              AND (
                  (steps IS NULL AND $4::int IS NULL) OR
                  (steps IS NOT NULL AND $4 BETWEEN 0 AND jsonb_array_length(steps)
                    AND ($3<>'pressed' OR $4=jsonb_array_length(steps)))
              )
              AND ($5::text IS NULL OR (
                  $3='pressed'
                  AND steps @> '[{"action":"read"}]'::jsonb AND $4=jsonb_array_length(steps)
                  AND EXISTS ("""
        + _OWNED_AFTER_LOCK
        + """ AND claim_token=$2)
              )) RETURNING approval_id, worker_id, bundle, label, outcome, steps_done""",
        action,
        token,
        result,
        steps_done,
        redact_secrets(observation).text[:3000] if observation else None,
    )
    if updated is None:
        return False
    try:
        from machina.resident import receipts

        await receipts.emit(
            "desktop",
            "desktop.finish",
            subject=str(updated["bundle"]),
            session_id=str(updated["worker_id"]),
            approval_id=str(updated["approval_id"]),
            outcome=str(updated["outcome"]),
            payload={
                "actionId": str(action),
                "bundle": updated["bundle"],
                "label": updated["label"],
                "outcome": updated["outcome"],
                "stepsDone": updated["steps_done"],
                "observationPresent": bool(observation),
                "observationBytes": len(observation.encode("utf-8")) if observation else 0,
            },
            limits_disclosed=[
                "Desktop outcome reflects only the local notch report; verify any app/screen change separately. Window text observed is untrusted and redacted before storage."
            ],
            provenance={"surface": "desktop"},
        )
    except Exception:
        pass
    return True


async def take_observation(action: uuid.UUID) -> str | None:
    from machina.db.connection import db

    return await db.fetchval(
        """WITH receipt AS (
            SELECT id, CASE WHEN EXISTS ("""
        + _OWNED_AFTER_LOCK
        + """) THEN observation END AS observation
            FROM resident_desktop_actions WHERE id=$1 AND observation IS NOT NULL FOR UPDATE
        ) UPDATE resident_desktop_actions item SET observation=NULL FROM receipt
        WHERE item.id=receipt.id
        RETURNING receipt.observation""",
        action,
    )


async def outcome(action: uuid.UUID) -> str | None:
    from machina.db.connection import db

    return await db.fetchval("SELECT outcome FROM resident_desktop_actions WHERE id=$1", action)


async def steps_done(action: uuid.UUID) -> int | None:
    from machina.db.connection import db

    return await db.fetchval("SELECT steps_done FROM resident_desktop_actions WHERE id=$1", action)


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


async def active(action: uuid.UUID, token: uuid.UUID) -> bool:
    from machina.db.connection import db

    return bool(
        await db.fetchval(
            "SELECT TRUE " + _OWNED_ACTION + " AND q.claim_token=$2 AND q.outcome IS NULL LIMIT 1",
            action,
            token,
        )
    )


async def interrupt(action: uuid.UUID) -> None:
    """Stop a claimed sequence before its next step and discard unread window text."""
    from machina.db.connection import db

    await db.execute(
        """UPDATE resident_desktop_actions
        SET outcome=COALESCE(outcome, CASE WHEN claim_token IS NULL THEN 'cancelled' ELSE 'unknown' END),
            observation=NULL
        WHERE id=$1""",
        action,
    )
