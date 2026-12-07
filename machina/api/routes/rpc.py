"""Generic JSON-RPC dispatch endpoint.

The handler reads the shared embedded ``Gateway`` from ``request.app.state``
and calls its typed ``Gateway.call`` seam. The route owns the HTTP envelope
(auth, response shape, error mapping) only; it never parses or synthesizes
JSON-RPC frames.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from machina.api.auth import AuthContext, require_rpc_auth
from machina.api.routes.models import RpcRequest
from machina.api.routes.shared import _redact_value, _rpc_http_status
from machina.gateway.errors import RpcError

logger = logging.getLogger(__name__)

router = APIRouter()

_OIDC_ALLOW_HOST_ENV = "MACHINA_OIDC_ALLOW_HOST"


def oidc_host_allowed() -> bool:
    """Explicit opt-in for host mutation from an OIDC-authenticated HTTP client."""
    return os.environ.get(_OIDC_ALLOW_HOST_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def reject_oidc_host(auth: AuthContext, method: str) -> None:
    """Keep host setup/key mutation off the OIDC surface.

    The local API key remains the operator credential for host work. An OIDC
    identity may use chat/session/approval methods, but it must not install an
    SSH key, enable SSH/Tailscale, or open host URLs unless the operator
    explicitly opts in for a remote-setup deployment.
    """
    if auth.method == "oidc" and method.startswith("host.") and not oidc_host_allowed():
        raise HTTPException(
            403,
            "host methods require the local operator API key; "
            f"set {_OIDC_ALLOW_HOST_ENV}=1 only for an explicitly remote setup",
        )


@router.post("/rpc")
async def rpc_dispatch(
    req: RpcRequest,
    request: Request,
    auth: AuthContext = Depends(require_rpc_auth),
) -> dict[str, Any]:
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
    reject_oidc_host(auth, req.method)
    gw = getattr(request.app.state, "gateway", None)
    if gw is None:
        raise HTTPException(503, "RPC gateway not initialized")
    try:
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
