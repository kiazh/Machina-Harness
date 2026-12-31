"""Common helpers for gateway feature handlers."""

from __future__ import annotations

import os
import uuid
from typing import Any

from machina.core.config import DEFAULTS, SECRET_KEYS, config
from machina.gateway.errors import INVALID_PARAMS, UNAUTHORIZED, RpcError
from machina.gateway.local_transport import notch_local

MEMORY_CATEGORIES = ("preference", "decision", "fact", "event", "transient")


def _oidc_host_opt_in() -> bool:
    return os.environ.get("MACHINA_OIDC_ALLOW_HOST", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _require_local_transport(gw: Any, method: str) -> None:
    """Refuse a local-only capability on the shared HTTP gateway.

    The API key authenticates the HTTP surface, but it is not the human at
    the terminal: host browser credentials and external-harness execution
    must not be reachable through ``POST /rpc``. The stdio transport (the
    TUI's own channel) remains allowed. An OIDC principal may reach host
    methods only when the operator explicitly opted in with
    ``MACHINA_OIDC_ALLOW_HOST=1`` (remote-setup deployments), matching the
    RPC route's own gate.
    """
    if bool(getattr(gw, "_local_only", True)) or notch_local():
        return
    if method.startswith("host.") and _oidc_host_opt_in():
        from machina.gateway.context import rpc_actor_override

        actor = rpc_actor_override()
        if actor and actor.get("method") == "oidc":
            return
    raise RpcError(
        UNAUTHORIZED,
        f"{method} is available only on the local terminal channel",
    )


def notify_approval_resolved(
    gw: Any,
    request_id: str,
    verdict: str,
    *,
    session_id: str = "",
    turn_id: str = "",
    wake_label: str = "approval.wake",
    notify_label: str = "approval.notify",
) -> None:
    """Wake this process's waiting turn and emit one ``approval.resolved`` event.

    Approval decisions arrive through more than one transport (the generic
    ``approvals.resolve`` and the resident/notch surface). Both must wake the
    in-process future *and* notify the UI identically; this is the single
    implementation they share.
    """
    from machina.observability.diagnostics import record_failure

    try:
        entry = gw._pending_approvals.pop(request_id, None)
        future = entry[0] if isinstance(entry, tuple) else entry
        if future is not None and not future.done():
            future.set_result(verdict)
    except Exception as error:  # optional fallback, never masks the decision
        record_failure(wake_label, error)
    try:
        gw._write(
            {
                "jsonrpc": "2.0",
                "method": "event",
                "params": gw.event_payload(
                    "approval.resolved",
                    str(session_id),
                    str(turn_id),
                    requestId=request_id,
                    status=verdict,
                ),
            }
        )
    except Exception as error:
        record_failure(notify_label, error)


def _str(params: dict[str, Any], key: str, *, required: bool = True, max_len: int = 10_000) -> str:
    value = params.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise RpcError(INVALID_PARAMS, f"{key} is required")
        return ""
    if not isinstance(value, str):
        raise RpcError(INVALID_PARAMS, f"{key} must be a string")
    value = value.strip()
    if len(value) > max_len:
        raise RpcError(INVALID_PARAMS, f"{key} is too long (max {max_len} characters)")
    return value


def _int(params: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    value = params.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise RpcError(INVALID_PARAMS, f"{key} must be an integer between {lo} and {hi}")
    return value


def _bool(params: dict[str, Any], key: str, *, default: bool = False) -> bool:
    """Strict boolean parse.

    N3: ``bool("false")`` is True, so truthiness coercion silently inverted
    an explicit JSON string. Only real booleans (JSON true/false) and the
    canonical string forms are accepted; anything else fails closed.
    """
    value = params.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    raise RpcError(INVALID_PARAMS, f"{key} must be a boolean")


def _uuid(params: dict[str, Any], key: str) -> uuid.UUID:
    """Parse a UUID param, accepting canonical, braced, and URN forms."""
    try:
        return uuid.UUID(str(params.get(key)).strip())
    except (ValueError, TypeError):
        raise RpcError(INVALID_PARAMS, f"{key} must be a UUID") from None


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _memory(
    m: Any, score: float | None = None, persona_interpretation: str | None = None
) -> dict[str, Any]:
    data = {
        "id": str(m.id),
        "content": m.content,
        "category": m.category,
        "importance": round(float(m.importance), 3),
        "accessCount": m.access_count,
        "createdAt": _iso(m.created_at),
        "sessionId": str(m.session_id) if m.session_id else None,
    }
    if score is not None:
        data["score"] = round(float(score), 4)
    if persona_interpretation is not None:
        data["personaInterpretation"] = persona_interpretation
    return data


def _pending(p: Any) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "content": p.content,
        "category": p.category,
        "importance": round(float(p.importance), 3),
        "redactions": list(p.redactions),
        "status": str(p.status),
        "createdAt": _iso(p.created_at),
    }


def _skill(s: Any, content: bool = False) -> dict[str, Any]:
    data = {
        "name": s.name,
        "description": s.description,
        "triggers": list(s.triggers),
        "version": s.version,
        "sourceType": s.source_type,
        "usageCount": s.usage_count,
        "enabled": s.enabled,
    }
    if content:
        data["content"] = s.content
    return data


def _profile(p: Any) -> dict[str, Any]:
    return {
        "userId": p.user_id,
        "displayName": p.display_name,
        "preferences": p.preferences,
        "interactionCount": p.interaction_count,
        "topTopics": [{"topic": t, "count": c} for t, c in p.get_top_topics()],
        "updatedAt": _iso(p.updated_at),
    }


def _config_snapshot() -> dict[str, Any]:
    return {
        key: (bool(config.get(key)) if key in SECRET_KEYS else config.get(key)) for key in DEFAULTS
    }


def coerce_config_value(key: str, value: Any) -> Any:
    """Validate *value* via the shared typed contract; raise RpcError if invalid.

    AH-AUDIT-042: transport APIs enforce the same type + domain bounds as
    Config.set (no divergent lenient contract). Nothing is mutated here —
    callers persist only after this returns.
    """
    from machina.core.config import validate_value

    try:
        return validate_value(key, value)
    except ValueError as e:
        raise RpcError(INVALID_PARAMS, str(e)) from None
