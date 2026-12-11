"""Provider-specific thinking-toggle gating."""

from __future__ import annotations

from typing import Any


def effective_thinking(provider: Any, thinking: bool | None) -> bool | None:
    """Drop the OpenCode Go/DeepSeek thinking toggle on routes that reject it."""
    if not provider.supports_thinking_toggle:
        return None
    return getattr(provider, "_default_thinking", None) if thinking is None else thinking


__all__ = ["effective_thinking"]
