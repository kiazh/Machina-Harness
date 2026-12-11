"""Provider-specific request options that are not portable across routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from machina.core.provider.reasoning import _resolve_effort


def effective_thinking(provider: Any, thinking: bool | None) -> bool | None:
    """Drop the OpenCode Go/DeepSeek thinking toggle on routes that reject it."""
    if not provider.supports_thinking_toggle:
        return None
    return getattr(provider, "_default_thinking", None) if thinking is None else thinking


def effort_payload(
    provider: Any,
    reasoning_effort: str | None,
    model: str,
) -> dict[str, Any]:
    """Send the top-level effort field only to routes that accept it."""
    spec = provider.spec
    effort = _resolve_effort(reasoning_effort, provider._default_effort, provider=spec.name)
    if not effort:
        return {}
    if spec.reasoning == "openai" or (
        spec.name == "opencode-go" and model.startswith("muse-ember-")
    ):
        return {"reasoning_effort": effort}
    return {}


def session_headers(provider_name: str, session_id: UUID | None) -> dict[str, str]:
    """Forward the conversation id so OpenCode Go can route stably."""
    if provider_name == "opencode-go" and session_id is not None:
        return {"x-opencode-session": str(session_id)}
    return {}


__all__ = ["effective_thinking", "effort_payload", "session_headers"]
