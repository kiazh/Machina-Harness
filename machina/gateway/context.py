"""Request-scoped operator identity for gateway feature handlers.

Stdio gateway calls come from the local operator channel (principal ``http`` /
method ``api_key`` unless ``MACHINA_OPERATOR_PRINCIPAL`` overrides).  HTTP
``/rpc`` sets :data:`rpc_auth_var` around dispatch from the authenticated
credential so team/control-plane handlers never trust a caller-supplied actor
field.
"""

from __future__ import annotations

import os
from contextvars import ContextVar
from typing import Any

_rpc_auth_var: ContextVar[dict[str, str] | None] = ContextVar("machina_rpc_auth", default=None)


def current_rpc_actor() -> dict[str, str]:
    value = _rpc_auth_var.get()
    if value:
        return dict(value)
    return {
        "principal": os.environ.get("MACHINA_OPERATOR_PRINCIPAL", "http").strip() or "http",
        "method": "api_key",
    }


def rpc_actor_override() -> dict[str, str] | None:
    """The explicitly authenticated HTTP/stdio actor, or None for legacy defaults."""
    value = _rpc_auth_var.get()
    return dict(value) if value else None


def set_rpc_actor(actor: dict[str, Any] | None):
    if actor is None:
        return _rpc_auth_var.set(None)
    return _rpc_auth_var.set(
        {
            "principal": str(actor.get("principal") or "http"),
            "method": str(actor.get("method") or "api_key"),
        }
    )


def reset_rpc_actor(token: Any) -> None:
    try:
        _rpc_auth_var.reset(token)
    except ValueError:
        pass
