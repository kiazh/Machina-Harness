"""Human-approval list/resolve/resume endpoints (moved verbatim from app.py; assembled by create_app)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from machina.api.auth import AuthContext, require_operator, require_principal
from machina.api.routes.models import PromptRequest, ResolveApprovalRequest, ResumeApprovalRequest
from machina.api.routes.streaming import _stream_session
from machina.core.approval_service import (
    ALREADY_RESOLVED,
    INVALID_GRANT,
    INVALID_VERDICT,
    NOT_FOUND,
    OWNERSHIP_MISMATCH,
    OWNERSHIP_REQUIRED,
    ApprovalError,
    approval_service,
)
from machina.core.session import session_manager

router = APIRouter()
logger = logging.getLogger(__name__)


def _http_approval_error(error: ApprovalError) -> HTTPException:
    """Map a shared approval rejection onto the REST error envelope."""
    if error.code == NOT_FOUND:
        return HTTPException(404, "approval not found")
    if error.code == OWNERSHIP_REQUIRED:
        return HTTPException(
            400,
            {
                "type": "approval.ownership_required",
                "message": error.message,
            },
        )
    if error.code == OWNERSHIP_MISMATCH:
        return HTTPException(403, "approval does not belong to this session")
    if error.code in (INVALID_VERDICT, INVALID_GRANT):
        return HTTPException(400, error.message)
    if error.code == ALREADY_RESOLVED:
        return HTTPException(409, "approval already consumed or not permitted")
    return HTTPException(500, "approval decision failed")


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
    try:
        decision = await approval_service.resolve(
            request_id,
            session_id=session_id,
            verdict=verdict,
            grant=grant,
            principal=principal,
        )
    except ApprovalError as error:
        raise _http_approval_error(error) from None
    # Outbound channel sends additionally record the human resolver on the
    # outbox; without that mark the send stays pending and cannot execute.
    try:
        from machina.resident.channels import service as channel_service

        outbox = await channel_service.record_external_approval_decision(
            request_id, decision.verdict, principal=principal
        )
        if outbox is not None and decision.verdict == "approved":
            decision.record["_outbox_status"] = outbox.get("status")
    except Exception as error:  # pragma: no cover - additive fail-closed
        logger.warning(
            "outbound channel approval attachment failed (%s); outbox remains unsendable",
            type(error).__name__,
        )
    record = decision.record
    event = {
        "type": "approval.resolved",
        "requestId": request_id,
        "sessionId": record.get("session_id"),
        "turnId": record.get("turn_id") or "",
        "status": decision.verdict,
    }
    # Replay/visibility only: the decision is already durable. A replay write
    # failure must not turn into a failed decision, but F6 says it is never
    # silently swallowed — log it so a replay gap is observable.
    try:
        from machina.core import turn_events

        await turn_events.append(
            str(record.get("session_id") or session_id),
            str(record.get("turn_id") or ""),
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
        "approval": {"requestId": request_id, "status": decision.verdict},
        "event": event,
        "continuation": (
            f"/api/v1/approvals/{request_id}/resume" if decision.verdict == "approved" else None
        ),
    }


@router.get("/api/v1/approvals")
async def list_approvals(
    sessionId: uuid.UUID, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    """List pending human approvals for a session (poll-based recovery)."""
    from machina.api.team_guard import require_session_access

    session = await session_manager.get(sessionId)
    if session is None:
        raise HTTPException(404, "session not found")
    await require_session_access(auth, sessionId, "read")
    return {"approvals": await approval_service.list_pending(sessionId)}


@router.post("/api/v1/approvals/{request_id}/resolve")
async def resolve_approval(
    request_id: str,
    req: ResolveApprovalRequest,
    principal: str = Depends(require_principal),
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Resolve a pending approval. Ownership enforced via stored session binding."""
    from machina.api.team_guard import require_session_access
    from machina.permissions import store as approval_store

    record = await approval_store.get_approval(request_id)
    target = record.get("session_id") if record is not None else req.sessionId
    if not target:
        target = req.sessionId
    if not target:
        raise HTTPException(
            400, {"type": "approval.ownership_required", "message": "sessionId is required"}
        )
    try:
        target_uuid = uuid.UUID(str(target))
    except ValueError:
        raise HTTPException(404, "approval not found") from None
    await require_session_access(auth, target_uuid, "approval")
    if record is None:
        raise HTTPException(404, "approval not found")
    effective_principal = auth.principal if isinstance(auth, AuthContext) else principal
    return await apply_approval_decision(
        request_id,
        session_id=req.sessionId,
        verdict=req.verdict,
        grant=req.grant,
        principal=effective_principal,
    )


@router.post("/api/v1/approvals/{request_id}/resume")
async def resume_approval(
    request_id: str,
    req: ResumeApprovalRequest,
    auth: AuthContext = Depends(require_operator),
) -> StreamingResponse:
    """Validate an approved continuation and stream it, requiring fresh approval on changes."""
    from machina.api.team_guard import require_session_access
    from machina.connectors.models import ConnectorError
    from machina.core.approval_resume import matches_approval, resumed_request
    from machina.permissions import store
    from machina.tools.base import registry

    record = await store.get_approval(request_id)
    if record is None:
        raise HTTPException(404, "approval not found")
    await require_session_access(auth, req.sessionId, "write")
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
