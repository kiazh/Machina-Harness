"""Shared approval list/resolve semantics for every transport.

The HTTP approvals route and the gateway ``approvals.resolve`` method used to
re-implement ownership checks, verdict/grant validation, the session-grant
transaction, and the durable decision independently. This module owns that
common work; transports keep their request/response shapes, principals, and
error envelopes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ALREADY_RESOLVED",
    "INVALID_GRANT",
    "INVALID_VERDICT",
    "NOT_FOUND",
    "OWNERSHIP_MISMATCH",
    "OWNERSHIP_REQUIRED",
    "ApprovalDecision",
    "ApprovalError",
    "ApprovalService",
    "approval_service",
]

# Stable transport-neutral rejection codes. Transports map these to their
# native codes while preserving the user-facing message.
NOT_FOUND = "not_found"
OWNERSHIP_REQUIRED = "ownership_required"
OWNERSHIP_MISMATCH = "ownership_mismatch"
INVALID_VERDICT = "invalid_verdict"
INVALID_GRANT = "invalid_grant"
ALREADY_RESOLVED = "already_resolved"

_VERDICTS = ("approved", "denied", "cancelled", "expired")
_GRANTS = ("once", "session")


class ApprovalError(ValueError):
    """A request rejected by shared approval validation.

    ``code`` identifies the failure for transport mapping; ``message`` is the
    final user-facing text.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ApprovalDecision:
    """The durable outcome plus the record the decision applied to."""

    request_id: str
    verdict: str
    record: dict[str, Any]


class ApprovalService:
    """Own approval listing and resolution: ownership, grant, and decision."""

    async def list_pending(
        self, session_id: str | uuid.UUID, *, include_children: bool = False
    ) -> list[dict[str, Any]]:
        from machina.permissions import store as _store

        return await _store.list_pending(str(session_id), include_children=include_children)

    async def get_owned(
        self,
        request_id: str,
        *,
        session_id: str | uuid.UUID | None,
    ) -> dict[str, Any]:
        """Return one approval card after proving its stored session binding.

        Ownership is proven, never assumed: callers must name the stored
        session binding and it is compared unconditionally (fail closed when
        the record has no session).
        """
        from machina.permissions import store as _store

        record = await _store.get_approval(request_id)
        if record is None:
            raise ApprovalError(NOT_FOUND, "approval not found")
        if session_id is None or not str(session_id).strip():
            raise ApprovalError(
                OWNERSHIP_REQUIRED,
                "sessionId is required to prove approval ownership",
            )
        if str(record.get("session_id") or "") != str(session_id):
            raise ApprovalError(
                OWNERSHIP_MISMATCH,
                "approval does not belong to this session",
            )
        return record

    async def resolve(
        self,
        request_id: str,
        *,
        session_id: str | uuid.UUID | None,
        verdict: str,
        grant: str | None,
        principal: str,
    ) -> ApprovalDecision:
        """Apply one human decision with the shared, exact approval semantics."""
        from machina.permissions import store as _store

        record = await self.get_owned(request_id, session_id=session_id)
        normalized_verdict = str(verdict or "").lower()
        if normalized_verdict not in _VERDICTS:
            raise ApprovalError(
                INVALID_VERDICT,
                "verdict must be approved|denied|cancelled|expired",
            )
        normalized_grant = str(grant or "once").lower()
        if normalized_grant not in _GRANTS:
            raise ApprovalError(INVALID_GRANT, "grant must be once|session")

        async def _grant_in_transaction(conn: Any, raw: dict[str, Any]) -> None:
            targets = [t for t in str(raw.get("target", "")).split("|") if t]
            await _store.save_grant(
                {
                    "session_id": str(raw.get("session_id") or ""),
                    "agent_id": raw.get("agent_id", ""),
                    "mode": "ask",
                    # Exact reviewed capability set (declared +
                    # policy-derived sensitive identities + operation), never
                    # the bare operation.
                    "capability": _store.grant_capability(raw),
                    "scope_path": targets[0] if targets else None,
                    "scope_type": "file",
                    "grant_kind": "session",
                    "digest": raw.get("digest", ""),
                },
                connection=conn,
                memory_only=conn is None,
            )

        resolved = await _store.resolve_decision(
            request_id,
            normalized_verdict,
            principal=principal,
            **(
                {"authorize": _grant_in_transaction}
                if normalized_verdict == "approved" and normalized_grant == "session"
                else {}
            ),
        )
        if resolved is None:
            raise ApprovalError(
                ALREADY_RESOLVED,
                "approval already consumed or not permitted",
            )
        return ApprovalDecision(
            request_id=request_id,
            verdict=normalized_verdict,
            record=record,
        )


approval_service = ApprovalService()
