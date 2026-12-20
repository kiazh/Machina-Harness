"""Web Push subscription endpoints for the paired mobile facade.

All routes require the narrow ``push`` device scope (operators hold every
mobile scope).  A device token can only create/list/delete subscriptions bound
to its own device; an operator API key is bound to the operator principal.
Subscription endpoints are validated as HTTPS URLs with uncompressed P-256
keys; VAPID keys come from the environment and sending fails closed when they
are absent (see :mod:`machina.control_plane.push`).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from machina.api.auth import AuthContext, require_scope

router = APIRouter()
logger = logging.getLogger(__name__)


class PushSubscriptionRequest(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=2048)
    keys: dict[str, str] = Field(default_factory=dict)
    # Flat alias accepted for clients that don't nest Web Push's `keys` object.
    p256dh: str | None = Field(default=None, max_length=256)
    auth: str | None = Field(default=None, max_length=128)


def _push_error(error: Exception) -> HTTPException:
    status = int(getattr(error, "http_status", 400) or 400)
    code = str(getattr(error, "code", "push.error"))
    return HTTPException(status, {"type": code, "message": str(error)})


def _device_scope_id(auth: AuthContext) -> str | None:
    return auth.device_id if auth.is_device else None


@router.get("/api/v1/mobile/push/vapid")
async def push_vapid(
    _auth: AuthContext = Depends(require_scope("push")),
) -> dict[str, Any]:
    """VAPID public key for browser subscription (never the private key)."""
    from machina.control_plane.push import push_service

    return await push_service.vapid_public_key()


@router.get("/api/v1/mobile/push/subscriptions")
async def push_subscriptions(
    auth: AuthContext = Depends(require_scope("push")),
) -> dict[str, Any]:
    from machina.control_plane.push import PushError, push_service

    try:
        rows = await push_service.list_subscriptions(
            principal=auth.principal, device_id=_device_scope_id(auth)
        )
    except PushError as error:
        raise _push_error(error) from None
    return {"subscriptions": rows}


@router.post("/api/v1/mobile/push/subscriptions")
async def push_subscribe(
    req: PushSubscriptionRequest,
    user_agent: str | None = Header(default=None, alias="User-Agent"),
    auth: AuthContext = Depends(require_scope("push")),
) -> dict[str, Any]:
    from machina.control_plane.push import PushError, push_service

    p256dh = str(req.keys.get("p256dh") or req.p256dh or "")
    auth_secret = str(req.keys.get("auth") or req.auth or "")
    try:
        row = await push_service.subscribe(
            principal=auth.principal,
            device_id=_device_scope_id(auth),
            endpoint=req.endpoint,
            p256dh=p256dh,
            auth=auth_secret,
            user_agent=str(user_agent or ""),
        )
    except PushError as error:
        raise _push_error(error) from None
    return {"subscription": row}


@router.delete("/api/v1/mobile/push/subscriptions/{subscription_id}")
async def push_unsubscribe(
    subscription_id: str,
    auth: AuthContext = Depends(require_scope("push")),
) -> dict[str, Any]:
    from machina.control_plane.push import PushError, push_service

    try:
        deleted = await push_service.delete_subscription(
            subscription_id,
            principal=auth.principal,
            device_id=_device_scope_id(auth),
        )
    except PushError as error:
        raise _push_error(error) from None
    if not deleted:
        raise HTTPException(404, "subscription not found")
    return {"deleted": True, "revoked": True, "id": subscription_id}


@router.post("/api/v1/mobile/push/test")
async def push_test(
    auth: AuthContext = Depends(require_scope("push")),
) -> dict[str, Any]:
    """Queue a generic test notification for the caller's subscriptions."""
    from machina.control_plane.push import push_service

    queued = await push_service.enqueue(
        "test",
        principal=auth.principal,
        device_id=_device_scope_id(auth),
        status="test",
    )
    if queued:

        async def flush() -> None:
            try:
                await push_service.send_pending(limit=10)
            except Exception as error:  # pragma: no cover - delivery is best effort
                logger.warning("push test flush failed (%s)", type(error).__name__)

        task = asyncio.create_task(flush(), name="push-test-flush")
        try:
            from machina.core.runtime import runtime_services

            runtime_services.track(task)
        except Exception:
            pass
    return {"queued": queued}


def _unused_uuid() -> uuid.UUID:  # keep import available for typing extensions
    return uuid.uuid4()
