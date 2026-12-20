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

from machina.api.auth import AuthContext, require_api_key, require_rpc_auth
from machina.api.routes.models import RpcRequest
from machina.api.routes.shared import _redact_value, _rpc_http_status
from machina.gateway.errors import RpcError
from machina.gateway.local_transport import allow_notch_local
from machina.platform.contract import resolve_operation
from machina.resident.token import is_notch_token

logger = logging.getLogger(__name__)

router = APIRouter()

_OIDC_ALLOW_HOST_ENV = "MACHINA_OIDC_ALLOW_HOST"
# Control-plane mutations that must not be reachable through the shared HTTP
# gateway even with the operator API key. The TUI/stdio channel keeps them.
_REMOTE_CONTROL_PLANE_METHODS = frozenset(
    {
        "agents.delete",
        "agents.save",
        "auth.chatgpt.importCodex",
        "auth.chatgpt.login",
        "auth.chatgpt.logout",
        "auth.copilot.importGh",
        "auth.copilot.login",
        "auth.copilot.logout",
        "auth.grok.login",
        "auth.grok.logout",
        "auth.hermes.setup",
        "auth.hermes.start",
        "auth.hermes.stop",
        "auth.kiro.fallback",
        "auth.kiro.setup",
        "auth.kiro.start",
        "auth.kiro.stop",
        "auth.opencode.login",
        "auth.opencode.logout",
        "config.set",
        "interop.disable",
        "interop.enable",
        "interop.run",
        "mcp.configure",
        "mcp.connect",
        "mcp.disconnect",
        "mcp.oauth.cancel",
        "mcp.oauth.forget",
        "mcp.oauth.open",
        "mcp.oauth.start",
        "mcp.remove",
        "mode.revoke",
        "mode.set",
        "nowplaying.command",
        "providers.add",
        "providers.remove",
        "runtime.reload",
        "runtime.restart",
        "runtime.selectWorkspace",
        "secrets.set",
        "skills.curator",
        "skills.delete",
        "skills.learn",
        "skills.marketplace.install",
        "workspace.open",
    }
)
_REMOTE_CONTROL_PLANE_PREFIXES = ("host.", "secrets.")
_HTTP_TURN_METHODS = frozenset({"prompt.submit", "prompt.cancel"})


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


def reject_http_turn_methods(method: str) -> None:
    """Refuse turn execution on the generic RPC bridge, including aliases.

    Canonical operations resolve before this check, so `session.prompt` cannot
    slip past the transport rule that reserves turns for the prompt stream.
    """
    resolved = resolve_operation(method)
    if resolved in _HTTP_TURN_METHODS:
        raise HTTPException(400, "use the session prompt stream for turns")
    if resolved == "shutdown":
        raise HTTPException(400, "use the session prompt stream for turns")
    if resolved == "initialize":
        # The embedded gateway is already initialized by the HTTP lifespan.
        # Re-running the stdio handshake would mutate shared model/provider/
        # protocol state and the process-global config for every caller.
        raise HTTPException(400, "the HTTP gateway is initialized at startup")


def reject_remote_control_plane(gw: Any, method: str, *, allow_oidc_host: bool = False) -> None:
    """Refuse host/control-plane mutation on the shared HTTP RPC bridge.

    ``allow_oidc_host`` is set only for an OIDC identity when the operator
    explicitly opted into ``MACHINA_OIDC_ALLOW_HOST``. The shared API key never
    gets host mutation over HTTP, and secrets/config/workspace remain local
    even for that opt-in.
    """
    if bool(getattr(gw, "_local_only", True)):
        return
    host_allowed = allow_oidc_host and method.startswith("host.")
    if not host_allowed and (
        method in _REMOTE_CONTROL_PLANE_METHODS or method.startswith(_REMOTE_CONTROL_PLANE_PREFIXES)
    ):
        raise HTTPException(
            403,
            "control-plane methods are available only on the local terminal channel",
        )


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
    method = resolve_operation(req.method)
    reject_http_turn_methods(method)
    auth_context = auth if isinstance(auth, AuthContext) else None
    if auth_context is not None:
        reject_oidc_host(auth_context, method)
    gw = getattr(request.app.state, "gateway", None)
    if gw is None:
        raise HTTPException(503, "RPC gateway not initialized")
    notch = is_notch_token(request.headers.get("x-machina-notch"))
    notch_only = (
        notch
        and not (request.headers.get("authorization") or request.headers.get("x-api-key"))
        and (auth_context is None or auth_context.method == "notch")
    )
    if not notch_only:
        reject_remote_control_plane(
            gw,
            method,
            allow_oidc_host=(
                auth_context is not None and auth_context.method == "oidc" and oidc_host_allowed()
            ),
        )
    from machina.gateway.context import reset_rpc_actor, set_rpc_actor

    actor_token = set_rpc_actor(
        {
            "principal": "notch"
            if notch_only
            else (auth_context.principal if auth_context else "http"),
            "method": "notch"
            if notch_only
            else (auth_context.method if auth_context else "api_key"),
        }
    )
    try:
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
    finally:
        reset_rpc_actor(actor_token)
