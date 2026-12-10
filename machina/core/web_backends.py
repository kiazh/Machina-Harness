"""Detect optional web backends without launching or contacting them.

The harness routes ordinary web work through its built-in tools. These
optional backends extend that surface only when the operator has installed or
configured them:

- Lightpanda: a light CDP browser for fast text-only JavaScript fetches.
- Skyvern: a vision-driven browser automation service for complex workflows.

This module only reports availability. It never spawns a process, reads a
credential value, or makes a network call.
"""

from __future__ import annotations

import os
import shutil

__all__ = ["web_backend_status"]


def _lightpanda_binary() -> str | None:
    configured = os.environ.get("MACHINA_LIGHTPANDA_BIN", "").strip()
    if configured:
        return configured if os.path.isfile(configured) else None
    return shutil.which("lightpanda")


def web_backend_status() -> dict[str, object]:
    """Return bounded availability facts for optional web backends."""
    binary = _lightpanda_binary()
    base_url = (
        os.environ.get("SKYVERN_BASE_URL", "").strip()
        or os.environ.get("SKYVERN_API_URL", "").strip()
    )
    skyvern_key = bool(os.environ.get("SKYVERN_API_KEY", "").strip())
    return {
        "lightpanda": {
            "installed": bool(binary),
            "binary": binary,
            "role": "fast text-only JavaScript fetch; fall back to Chromium for visuals or interaction",
        },
        "skyvern": {
            "configured": bool(base_url and skyvern_key),
            "base_url": base_url or None,
            "role": "vision browser fallback for complex multi-step; never for static pages",
        },
    }
