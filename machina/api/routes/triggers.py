"""Authenticated event-trigger management and signed webhook ingress.

Management routes are operator-only (API key/OIDC, never device tokens).
Ingress routes authenticate by HMAC signature over the raw request body:
generic webhooks and MCP pushes use ``X-Machina-Timestamp`` +
``X-Machina-Signature-256``; GitHub uses ``X-Hub-Signature-256`` with
``X-GitHub-Event`` and ``X-GitHub-Delivery``.  Secrets live only in the named
environment variable; a missing/rotated secret fails closed.  Deliveries are
bounded, rate-limited per trigger, deduplicated/idempotent, and paused for
operator approval by default before mapping to a durable detached turn.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from machina.api.auth import AuthContext, require_operator
from machina.api.team_guard import (
    require_optional_session_access,
    require_session_access,
    visible_session_ids,
)
from machina.control_plane.triggers import (
    DEFAULT_RATE_LIMIT,
    MAX_PAYLOAD_DEFAULT,
    TriggerError,
    trigger_service,
    triggers_enabled,
)

router = APIRouter()


class TriggerCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., min_length=1, max_length=16)
    sessionId: str = Field(..., min_length=1, max_length=64)
    secretEnv: str = Field(..., min_length=1, max_length=65)
    promptTemplate: str = Field(default="", max_length=5000)
    allowedEvents: list[str] | None = Field(default=None, max_length=32)
    requireApproval: bool = True
    maxPayloadBytes: int = Field(default=MAX_PAYLOAD_DEFAULT, ge=1024, le=1_048_576)
    rateLimitPerMinute: int = Field(default=DEFAULT_RATE_LIMIT, ge=1, le=600)


class TriggerUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    allowedEvents: list[str] | None = Field(default=None, max_length=32)
    promptTemplate: str | None = Field(default=None, max_length=5000)
    requireApproval: bool | None = None
    rateLimitPerMinute: int | None = Field(default=None, ge=1, le=600)
    secretEnv: str | None = Field(default=None, min_length=1, max_length=65)


def _trigger_error(error: TriggerError) -> HTTPException:
    return HTTPException(
        error.http_status,
        {"type": error.code, "message": str(error)},
    )


def _require_enabled() -> None:
    if not triggers_enabled():
        raise HTTPException(
            503, {"type": "trigger.disabled", "message": "event triggers are disabled"}
        )


@router.post("/api/v1/triggers")
async def create_trigger(
    req: TriggerCreateRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    _require_enabled()
    await require_session_access(auth, req.sessionId, "write")
    try:
        trigger = await trigger_service.create(
            name=req.name,
            kind=req.kind,
            session_id=req.sessionId,
            secret_env=req.secretEnv,
            prompt_template=req.promptTemplate,
            allowed_events=req.allowedEvents,
            require_approval=req.requireApproval,
            max_payload_bytes=req.maxPayloadBytes,
            rate_limit_per_minute=req.rateLimitPerMinute,
            actor=auth.principal,
        )
    except TriggerError as error:
        raise _trigger_error(error) from None
    return {"trigger": trigger}


@router.get("/api/v1/triggers")
async def list_triggers(auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    try:
        triggers = await trigger_service.list()
    except TriggerError as error:
        raise _trigger_error(error) from None
    visible = await visible_session_ids(auth)
    if visible is not None:
        allowed = {str(item) for item in visible}
        triggers = [t for t in triggers if str(t.get("sessionId") or "") in allowed]
    return {"triggers": triggers}


async def _trigger_for_access(auth: AuthContext, trigger_id: str, action: str) -> dict[str, Any]:
    trigger = await trigger_service.get(trigger_id)
    if trigger is None:
        raise HTTPException(404, "trigger not found")
    await require_optional_session_access(auth, trigger.get("sessionId"), action)
    return trigger


async def _delivery_for_access(auth: AuthContext, delivery_id: str, action: str) -> dict[str, Any]:
    delivery = await trigger_service.get_delivery(delivery_id)
    if delivery is None:
        raise HTTPException(404, "delivery not found")
    trigger = await trigger_service.get(str(delivery.get("triggerId") or ""))
    await require_optional_session_access(
        auth, trigger.get("sessionId") if trigger else None, action
    )
    return delivery


@router.get("/api/v1/triggers/{trigger_id}")
async def get_trigger(
    trigger_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    trigger = await _trigger_for_access(auth, trigger_id, "read")
    return {"trigger": trigger}


@router.patch("/api/v1/triggers/{trigger_id}")
async def update_trigger(
    trigger_id: str,
    req: TriggerUpdateRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    await _trigger_for_access(auth, trigger_id, "write")
    try:
        trigger = await trigger_service.update(
            trigger_id,
            actor=auth.principal,
            enabled=req.enabled,
            allowed_events=req.allowedEvents,
            prompt_template=req.promptTemplate,
            require_approval=req.requireApproval,
            rate_limit_per_minute=req.rateLimitPerMinute,
            secret_env=req.secretEnv,
            name=req.name,
        )
    except TriggerError as error:
        raise _trigger_error(error) from None
    return {"trigger": trigger}


@router.delete("/api/v1/triggers/{trigger_id}")
async def delete_trigger(
    trigger_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    await _trigger_for_access(auth, trigger_id, "write")
    if not await trigger_service.delete(trigger_id, actor=auth.principal):
        raise HTTPException(404, "trigger not found")
    return {"deleted": True, "id": trigger_id}


@router.get("/api/v1/triggers/{trigger_id}/deliveries")
async def list_trigger_deliveries(
    trigger_id: str,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    await _trigger_for_access(auth, trigger_id, "read")
    return {"deliveries": await trigger_service.list_deliveries(trigger_id)}


@router.get("/api/v1/trigger-deliveries/{delivery_id}")
async def get_trigger_delivery(
    delivery_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    delivery = await _delivery_for_access(auth, delivery_id, "read")
    return {"delivery": delivery}


@router.post("/api/v1/trigger-deliveries/{delivery_id}/approve")
async def approve_trigger_delivery(
    delivery_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    _require_enabled()
    await _delivery_for_access(auth, delivery_id, "write")
    try:
        delivery = await trigger_service.approve(delivery_id, actor=auth.principal)
    except TriggerError as error:
        raise _trigger_error(error) from None
    return {"delivery": delivery}


@router.post("/api/v1/trigger-deliveries/{delivery_id}/reject")
async def reject_trigger_delivery(
    delivery_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    await _delivery_for_access(auth, delivery_id, "write")
    try:
        delivery = await trigger_service.reject(delivery_id, actor=auth.principal)
    except TriggerError as error:
        raise _trigger_error(error) from None
    return {"delivery": delivery}


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes + 1:
                raise HTTPException(
                    413, {"type": "trigger.payload_too_large", "message": "payload too large"}
                )
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes + 1:
            raise HTTPException(
                413, {"type": "trigger.payload_too_large", "message": "payload too large"}
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _ingest(
    trigger_id: str,
    kind: str,
    request: Request,
    *,
    event_type: str,
    signature: str | None,
    timestamp: str | None = None,
    delivery_id: str = "",
) -> JSONResponse:
    _require_enabled()
    trigger = await trigger_service.get(trigger_id)
    if trigger is None or trigger.get("kind") != kind:
        raise HTTPException(404, "trigger not found")
    max_payload = int(trigger.get("maxPayloadBytes") or MAX_PAYLOAD_DEFAULT)
    body = await _read_bounded_body(request, max_payload)
    try:
        result = await trigger_service.deliver(
            trigger_id,
            kind=kind,
            event_type=event_type,
            body=body,
            signature=signature,
            timestamp=timestamp,
            delivery_id=delivery_id,
        )
    except TriggerError as error:
        return JSONResponse(
            status_code=error.http_status,
            content={"status": "rejected", "error": str(error), "code": error.code},
        )
    status = int(result.pop("httpStatus", 202))
    return JSONResponse(status_code=status, content=result)


@router.post("/api/v1/triggers/{trigger_id}/webhook")
async def trigger_webhook(
    trigger_id: str,
    request: Request,
    x_machina_signature_256: str | None = Header(default=None, alias="X-Machina-Signature-256"),
    x_machina_timestamp: str | None = Header(default=None, alias="X-Machina-Timestamp"),
    x_machina_event: str | None = Header(default=None, alias="X-Machina-Event"),
    x_machina_delivery: str | None = Header(default=None, alias="X-Machina-Delivery"),
) -> JSONResponse:
    return await _ingest(
        trigger_id,
        "webhook",
        request,
        event_type=str(x_machina_event or "webhook")[:64],
        signature=x_machina_signature_256,
        timestamp=x_machina_timestamp,
        delivery_id=str(x_machina_delivery or "")[:256],
    )


@router.post("/api/v1/triggers/{trigger_id}/mcp")
async def trigger_mcp_push(
    trigger_id: str,
    request: Request,
    x_machina_signature_256: str | None = Header(default=None, alias="X-Machina-Signature-256"),
    x_machina_timestamp: str | None = Header(default=None, alias="X-Machina-Timestamp"),
    x_machina_event: str | None = Header(default=None, alias="X-Machina-Event"),
    x_machina_delivery: str | None = Header(default=None, alias="X-Machina-Delivery"),
) -> JSONResponse:
    return await _ingest(
        trigger_id,
        "mcp_push",
        request,
        event_type=str(x_machina_event or "mcp_push")[:64],
        signature=x_machina_signature_256,
        timestamp=x_machina_timestamp,
        delivery_id=str(x_machina_delivery or "")[:256],
    )


@router.post("/api/v1/triggers/{trigger_id}/github")
async def trigger_github(
    trigger_id: str,
    request: Request,
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    x_github_event: str | None = Header(default=None, alias="X-GitHub-Event"),
    x_github_delivery: str | None = Header(default=None, alias="X-GitHub-Delivery"),
) -> JSONResponse:
    return await _ingest(
        trigger_id,
        "github",
        request,
        event_type=str(x_github_event or "unknown")[:64],
        signature=x_hub_signature_256,
        delivery_id=str(x_github_delivery or "")[:256],
    )
