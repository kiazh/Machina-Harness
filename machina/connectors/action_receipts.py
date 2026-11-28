"""One durable dispatch receipt per intended external action in a session family."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace

from asyncpg import Record

from machina.connectors.models import CallOutcome, ConnectorToolError
from machina.observability.instrumentation import log_event


def validate_key(key: str | None) -> None:
    if key is not None and (
        not isinstance(key, str)
        or not 1 <= len(key) <= 180
        or not key.isprintable()
        or key != key.strip()
    ):
        raise ConnectorToolError("A receipt key must be 1–180 printable characters.")


async def _find_receipt(session_id: uuid.UUID, key: str) -> Record | None:
    from machina.db.connection import db

    validate_key(key)
    if key is None or not db.connected:
        raise ConnectorToolError("A receipt key and durable storage are required.")
    return await db.fetchrow(
        """SELECT r.id, r.digest, r.status
           FROM sessions s JOIN connector_action_receipts r
             ON r.session_id=COALESCE(s.ancestor_session_ids[array_upper(s.ancestor_session_ids,1)],s.id)
           WHERE s.id=$1 AND r.key_hash=$2""",
        session_id,
        hashlib.sha256(key.encode()).hexdigest(),
    )


async def receipt_status(session_id: uuid.UUID, key: str) -> dict:
    """Read operational evidence for a previous action in the caller's family."""
    row = await _find_receipt(session_id, key)
    if row is None:
        return {"status": "missing"}
    status = row["status"]
    return {
        "receipt_id": str(row["id"]),
        "status": status,
        "verify_in_service": status in {"dispatching", "unknown", "acknowledged"},
    }


async def previous_receipt(session_id: uuid.UUID, key: str, digest: str) -> CallOutcome | None:
    """Recover the receipt for this exact action without contacting its destination."""
    receipt = await _find_receipt(session_id, key)
    return _matching_receipt(receipt, digest) if receipt is not None else None


def _matching_receipt(receipt: Record | None, digest: str) -> CallOutcome:
    if receipt is None or receipt["digest"] != digest:
        raise ConnectorToolError("That receipt key is bound to a different approved action.")
    return _recorded(receipt["id"], receipt["status"])


async def dispatch_once(
    session_id: str, key: str, digest: str, operation: Callable[[], Awaitable[CallOutcome]]
) -> CallOutcome:
    from machina.db.connection import db

    validate_key(key)
    if not db.connected:
        raise ConnectorToolError("Durable action receipts are unavailable. The call was not sent.")
    session = uuid.UUID(session_id)
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    async with db.acquire() as conn, conn.transaction():
        root = await conn.fetchval(
            "SELECT COALESCE(ancestor_session_ids[array_upper(ancestor_session_ids,1)],id) "
            "FROM sessions WHERE id=$1",
            session,
        )
        if root is None:
            raise ConnectorToolError("The action's session is unavailable. The call was not sent.")
        receipt_id = await conn.fetchval(
            """
            INSERT INTO connector_action_receipts(session_id,key_hash,digest,status)
            VALUES ($1,$2,$3,'dispatching') ON CONFLICT(session_id,key_hash) DO NOTHING
            RETURNING id
            """,
            root,
            key_hash,
            digest,
        )
        if receipt_id is None:
            original = await conn.fetchrow(
                "SELECT id,digest,status FROM connector_action_receipts "
                "WHERE session_id=$1 AND key_hash=$2",
                root,
                key_hash,
            )
            return _matching_receipt(original, digest)

    log_event("connector.action.dispatching", session_id=root, receipt_id=receipt_id)
    outcome = await operation()
    if outcome.outcome_unknown:
        status = "unknown"
    elif outcome.ok:
        status = "confirmed" if outcome.confirmed else "acknowledged"
    else:
        status = "rejected"
    await db.execute(
        "UPDATE connector_action_receipts SET status=$2,finished_at=now() WHERE id=$1",
        receipt_id,
        status,
    )
    log_event("connector.action.finished", session_id=root, receipt_id=receipt_id, outcome=status)
    return replace(outcome, receipt_id=str(receipt_id))


def _recorded(receipt_id: uuid.UUID, status: str) -> CallOutcome:
    unknown = status in {"dispatching", "unknown"}
    if status == "confirmed":
        return CallOutcome(ok=True, receipt_id=str(receipt_id), replayed=True, confirmed=True)
    if status == "acknowledged":
        return CallOutcome(
            ok=True,
            text="The connector already acknowledged this action. Check service history for its result.",
            receipt_id=str(receipt_id),
            replayed=True,
        )
    return CallOutcome(
        ok=False,
        error=(
            "The earlier result is uncertain. Check service history before submitting again."
            if unknown
            else "The earlier connector call was rejected."
        ),
        outcome_unknown=unknown,
        receipt_id=str(receipt_id),
        replayed=True,
    )
