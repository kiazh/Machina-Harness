"""Claude Code CLI sign-in status and handoff (no tokens cross Machina).

The user's installed ``claude`` CLI owns the login (``claude auth login``).
Machina only reads its public status fields, opens the vendor's sign-in
terminal window when asked, and can launch the vendor's logout command when
the user explicitly signs out.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from machina.gateway.features._common import _bool
from machina.security import claude_code_auth

if TYPE_CHECKING:
    from machina.gateway.server import Gateway


def _status_view() -> dict[str, Any]:
    report = claude_code_auth.status()
    return {
        "installed": bool(report.get("installed")),
        "signedIn": bool(report.get("signed_in")),
        "source": "claude-code",
        "version": report.get("version"),
        "authMethod": report.get("auth_method"),
        "apiProvider": report.get("api_provider"),
        "loginHint": report.get("login_hint") or None,
        "command": report.get("login_command") or claude_code_auth.LOGIN_COMMAND,
        "error": report.get("error"),
    }


async def auth_claude_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    return {"status": await asyncio.to_thread(_status_view)}


async def auth_claude_login(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Open the vendor's sign-in handoff; the UI waits for status to flip."""
    report = await asyncio.to_thread(_status_view)
    command = claude_code_auth.LOGIN_COMMAND
    if report["signedIn"]:
        return {
            "started": False,
            "message": "Claude Code is already signed in.",
            "command": command,
            "status": report,
        }
    if not report["installed"]:
        return {
            "started": False,
            "message": (
                "Claude Code is not installed. Install it from "
                f"{claude_code_auth.INSTALL_URL}, then run `{command}`."
            ),
            "command": command,
            "status": report,
        }
    if _bool(params, "no_window"):
        return {
            "started": False,
            "message": f"Run `{command}` in a terminal, then wait for sign-in to finish.",
            "command": command,
            "status": report,
        }
    ok, message = await asyncio.to_thread(claude_code_auth.open_login_terminal)
    if not ok:
        message = f"{message} Run `{command}` in a terminal, then wait for sign-in to finish."
    return {
        "started": bool(ok),
        "message": message,
        "command": command,
        "status": report,
    }


async def auth_claude_logout(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    removed, message = await asyncio.to_thread(claude_code_auth.logout)
    return {
        "removed": bool(removed),
        "message": message,
        "status": await asyncio.to_thread(_status_view),
    }
