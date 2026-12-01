"""Generic JSON-RPC dispatch endpoint.

The handler reads the shared embedded ``Gateway`` from ``request.app.state``
and calls its typed ``Gateway.call`` seam. The route owns the HTTP envelope
(auth, response shape, error mapping) only; it never parses or synthesizes
JSON-RPC frames.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from machina.api.auth import require_api_key, require_rpc_auth
from machina.api.routes.models import RpcRequest
from machina.api.routes.shared import _redact_value, _rpc_http_status
from machina.gateway.errors import RpcError
from machina.gateway.local_transport import allow_notch_local
from machina.resident.token import is_notch_token

logger = logging.getLogger(__name__)

router = APIRouter()

_NOTCH_SESSION_READS = frozenset({"session.history", "approvals.list"})
_NOTCH_RESIDENT_APPROVALS = frozenset({"resident.approval.list", "resident.approval.resolve"})


async def _authorize_notch_question_answer(req: RpcRequest) -> None:
    from machina.core.questions import question_broker
    from machina.resident.store import get_profile

    profile = await get_profile()
    session, request_id = req.params.get("sessionId"), req.params.get("requestId")
    if not (
        profile
        and not profile["paused"]
        and isinstance(session, str)
        and isinstance(request_id, str)
        and question_broker.can_answer(profile["session_id"], session, request_id)
    ):
        raise HTTPException(403, "this question is unavailable to Maki")


async def _authorize_notch_session_read(req: RpcRequest, request: Request) -> None:
    if req.method in _NOTCH_SESSION_READS:
        from machina.resident.store import get_profile, is_owned_worker

        profile = await get_profile()
        target = req.params.get("sessionId")
        if profile and profile.get("session_id") and isinstance(target, str):
            owner = str(profile["session_id"])
            if target == owner or (
                req.method == "session.history"
                and await is_owned_worker(owner, target, include_descendants=True)
            ):
                return
    # Sending both headers is supported, but the API credential must grant any
    # access beyond resident RPCs and the resident session's read-only views.
    if request.headers.get("authorization") or request.headers.get("x-api-key"):
        await require_api_key(
            request.headers.get("authorization"), request.headers.get("x-api-key")
        )
        return
    raise HTTPException(403, "notch credentials are scoped to the resident")


@router.post("/rpc", dependencies=[Depends(require_rpc_auth)])
async def rpc_dispatch(req: RpcRequest, request: Request) -> dict[str, Any]:
    """Generic JSON-RPC dispatch to any gateway feature method.

    NOTE: the gateway is shared across HTTP requests. ``session.create``
    and ``config.set`` mutate that shared state (model/provider writes are
    serialized by ``Gateway._config_lock``); prefer the REST session
    endpoints when per-request isolation matters.
    """
    if req.method in {"prompt.submit", "prompt.cancel", "shutdown"}:
        raise HTTPException(400, "use the session prompt stream for turns")
    if req.method == "initialize":
        # The embedded gateway is already initialized by the HTTP lifespan.
        # Re-running the stdio handshake would mutate shared model/provider/
        # protocol state and the process-global config for every caller.
        raise HTTPException(400, "the HTTP gateway is initialized at startup")
    gw = getattr(request.app.state, "gateway", None)
    if gw is None:
        raise HTTPException(503, "RPC gateway not initialized")
    try:
        notch = is_notch_token(request.headers.get("x-machina-notch"))
        if notch and (
            req.method.startswith("resident.")
            or req.method.startswith("nowplaying.")
            or req.method.startswith("plan.")
            or req.method.startswith("mcp.")
        ):
            params = req.params
            if req.method in _NOTCH_RESIDENT_APPROVALS:
                from machina.resident.runtime import ensure_session
                from machina.resident.store import is_owned_worker

                gw.require_db()
                _, session = await ensure_session()
                session_id = str(session.id)
                requested = params.get("sessionId", session_id)
                if requested != session_id:
                    if (
                        req.method != "resident.approval.resolve"
                        or not isinstance(requested, str)
                        or not await is_owned_worker(
                            session_id, requested, include_descendants=True
                        )
                    ):
                        raise HTTPException(403, "notch credentials are scoped to the resident")
                params = {**params, "sessionId": requested}
            with allow_notch_local():
                result = await gw.call(req.method, params)
        else:
            if notch:
                if req.method == "question.answer":
                    await _authorize_notch_question_answer(req)
                else:
                    await _authorize_notch_session_read(req, request)
            result = await gw.call(req.method, req.params)
        # AH-002: REST context previews are redacted, so the generic RPC
        # bridge must apply the same policy — otherwise context.get
        # previews and session.export markdown leak raw transcript
        # secrets through /rpc.
        return {"result": _redact_value(result)}
    except RpcError as e:
        status = _rpc_http_status(e.code)
        raise HTTPException(status, e.message if status != 500 else "RPC dispatch failed") from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("RPC dispatch failed for method %s", req.method)
        raise HTTPException(500, "internal error") from None
