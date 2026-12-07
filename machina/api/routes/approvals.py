"""Human-approval list/resolve/resume endpoints (moved verbatim from app.py; assembled by create_app)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from machina.api.auth import require_api_key, require_principal
from machina.api.routes.models import PromptRequest, ResolveApprovalRequest, ResumeApprovalRequest
from machina.api.routes.streaming import _stream_session
from machina.core.session import session_manager

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/api/v1/approvals", dependencies=[Depends(require_api_key)])
async def list_approvals(sessionId: uuid.UUID) -> dict[str, Any]:
    """List pending human approvals for a session (poll-based recovery)."""
    from machina.permissions import store as _store

    session = await session_manager.get(sessionId)
    if session is None:
        raise HTTPException(404, "session not found")
    return {"approvals": await _store.list_pending(str(sessionId))}


async def apply_approval_decision(
    request_id: str,
    *,
    session_id: uuid.UUID | str | None,
    verdict: str,
    grant: str,
    principal: str,
) -> dict[str, Any]:
    """Apply one human decision with the shared, exact approval semantics.

    Shared by the operator route and the mobile facade so a phone can never
    get a looser interpretation of approval ownership, verdicts, or grants.
    """
    from machina.permissions import store as _store

    rec = await _store.get_approval(request_id)
    if rec is None:
        raise HTTPException(404, "approval not found")
    # C4: ownership is proven, never assumed. An omitted sessionId used to
    # skip this check, letting any request_id holder resolve another
    # session's approval. Require the caller to name the binding and compare
    # it unconditionally (fail closed when the record has no session).
    if session_id is None:
        raise HTTPException(
            400,
            {
                "type": "approval.ownership_required",
                "message": "sessionId is required to prove approval ownership",
            },
        )
    if str(rec.get("session_id") or "") != str(session_id):
        raise HTTPException(403, "approval does not belong to this session")
    verdict = verdict.lower()
    if verdict not in ("approved", "denied", "cancelled", "expired"):
        raise HTTPException(400, "verdict must be approved|denied|cancelled|expired")
    grant = (grant or "once").lower()
    if grant not in ("once", "session"):
        raise HTTPException(400, "grant must be once|session")

    # Authenticated human principal (never an agent: prefix).
    async def _grant_in_transaction(conn: Any, raw: dict[str, Any]) -> None:
        targets = [t for t in str(raw.get("target", "")).split("|") if t]
        await _store.save_grant(
            {
                "session_id": str(raw.get("session_id") or ""),
                "agent_id": raw.get("agent_id", ""),
                "mode": "ask",
                # Exact reviewed capability set (declared + policy-derived
                # sensitive identities + operation), never the bare operation.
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
        verdict,
        principal=principal,
        **(
            {"authorize": _grant_in_transaction}
            if verdict == "approved" and grant == "session"
            else {}
        ),
    )
    if resolved is None:
        raise HTTPException(409, "approval already consumed or not permitted")
    event = {
        "type": "approval.resolved",
        "requestId": request_id,
        "sessionId": rec.get("session_id"),
        "turnId": rec.get("turn_id") or "",
        "status": verdict,
    }
    # Replay/visibility only: the decision is already durable. A replay write
    # failure must not turn into a failed decision, but F6 says it is never
    # silently swallowed — log it so a replay gap is observable.
    try:
        from machina.core import turn_events

        await turn_events.append(
            str(rec.get("session_id") or session_id),
            str(rec.get("turn_id") or ""),
            "approval.resolved",
            event,
        )
    except turn_events.TurnEventStoreError as error:
        logger.error(
            "approval.resolved replay append failed (%s); decision is durable, replay has a gap",
            type(error).__name__,
        )
    except Exception as error:
        logger.error(
            "approval.resolved replay append failed unexpectedly (%s)",
            type(error).__name__,
        )
    return {
        "approval": {"requestId": request_id, "status": verdict},
        "event": event,
        "continuation": f"/api/v1/approvals/{request_id}/resume" if verdict == "approved" else None,
    }


@router.post("/api/v1/approvals/{request_id}/resolve")
async def resolve_approval(
    request_id: str,
    req: ResolveApprovalRequest,
    principal: str = Depends(require_principal),
) -> dict[str, Any]:
    """Resolve a pending approval. Ownership enforced via stored session binding."""
    return await apply_approval_decision(
        request_id,
        session_id=req.sessionId,
        verdict=req.verdict,
        grant=req.grant,
        principal=principal,
    )


@router.post("/api/v1/approvals/{request_id}/resume", dependencies=[Depends(require_api_key)])
async def resume_approval(request_id: str, req: ResumeApprovalRequest) -> StreamingResponse:
    """Validate an approved continuation and stream it, requiring fresh approval on changes."""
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
    if record.get("expires_at") is not None and not store.approval_live(record):
        # Legacy rows without an expiry still fail closed in claim_execution;
        # only surface the expiry card when a window was actually recorded.
        raise HTTPException(
            409,
            {
                "type": "approval.expired",
                "message": "this approval expired; request a fresh review",
            },
        )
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
    return await _stream_session(
        str(req.sessionId),
        PromptRequest(text="approval continuation", protocolVersion=req.protocolVersion),
        resume=(record, req.toolArgs),
    )
