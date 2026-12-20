"""Inbound channel webhook endpoint (signed, pairing-gated, receipted).

No device/operator bearer is accepted here: channel transports authenticate
with an HMAC-SHA256 signature over the exact raw body using the channel secret
held in the local encrypted vault. Unknown senders, replay duplicates, scope
violations, operator-only commands, rate/size limits, and budget gates are all
decided inside the channel service; every authenticated action emits a receipt.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from machina.resident.channels import service
from machina.resident.channels.adapters import ChannelDenied, ChannelUnavailable

router = APIRouter()
MAX_INBOUND_BODY_BYTES = 131_072


def _gateway_dispatcher(gateway: Any) -> Any:
    async def dispatch(text: str, *, sender: str = "", channel_id: str = "") -> dict[str, Any]:
        from machina.resident import runtime as resident_runtime

        _profile, session = await resident_runtime.ensure_session()
        submitted = await gateway._prompt_submit(
            {"sessionId": str(session.id), "text": text}, resident_receipt=True
        )
        return {
            "accepted": True,
            "turnId": (submitted or {}).get("turnId"),
            "sessionId": str(session.id),
        }

    return dispatch


@router.post("/api/v1/channels/{channel_id}/inbound")
async def channel_inbound(
    channel_id: str,
    request: Request,
    x_maki_signature: str | None = Header(default=None, alias="X-Maki-Signature"),
) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > MAX_INBOUND_BODY_BYTES:
        raise HTTPException(413, {"reason": "message_too_large"})
    signature = (x_maki_signature or "").strip()
    if not signature or len(signature) > 256:
        raise HTTPException(401, {"reason": "invalid_signature"})
    gateway = getattr(request.app.state, "gateway", None)
    dispatcher = (
        _gateway_dispatcher(gateway)
        if gateway is not None and hasattr(gateway, "_prompt_submit")
        else None
    )
    try:
        return await service.handle_inbound(channel_id, raw, signature, dispatcher=dispatcher)
    except ChannelDenied as error:
        receipt_id = None
        receipt = error.receipt if isinstance(error.receipt, dict) else {}
        payload = receipt.get("payload") if isinstance(receipt.get("payload"), dict) else {}
        receipt_id = payload.get("receiptId")
        raise HTTPException(
            error.status_code,
            {"reason": error.reason, "receiptId": receipt_id},
        ) from None
    except ChannelUnavailable as error:
        raise HTTPException(
            error.status_code, {"reason": error.reason, "failClosed": True}
        ) from None
    except Exception:
        raise HTTPException(
            503, {"reason": "channel_service_unavailable", "failClosed": True}
        ) from None
