"""Claude Code CLI login detection — no subscription tokens handled by Machina.

Machina's ``claude-code`` provider delegates model calls to the user's
installed, unmodified Claude Code CLI, signed in through ``claude auth login``.
Machina never reads, stores, or refreshes Claude.ai OAuth credentials; this
module only reads the CLI's public ``auth status --json`` fields
(``loggedIn``, ``authMethod``, ``apiProvider``) and launches the vendor's own
sign-in/logout commands when asked.

The CLI path is resolved from ``MACHINA_CLAUDE_PATH`` first, then ``PATH``.
Every subprocess call is bounded; no token value is ever logged or returned.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

BINARY_ENV = "MACHINA_CLAUDE_PATH"
LOGIN_COMMAND = "claude auth login"
LOGOUT_COMMAND = "claude auth logout"
INSTALL_URL = "https://code.claude.com/docs/en/setup"
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _no_window_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def find_binary() -> str | None:
    """Resolve the installed Claude Code executable without running it."""
    override = os.environ.get(BINARY_ENV, "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        resolved = shutil.which(override)
        if resolved:
            return resolved
        return None
    return shutil.which("claude")


def _capture(args: list[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _version(binary: str) -> str | None:
    result = _capture([binary, "--version"], timeout=5.0)
    if result is None or result.returncode != 0:
        return None
    match = _VERSION_RE.search(result.stdout or "")
    return match.group(0) if match else None


def _parse_status_json(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for candidate in (raw, raw[raw.find("{") : raw.rfind("}") + 1] if "{" in raw else ""):
        if not candidate:
            continue
        try:
            payload = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def status(binary: str | None = None) -> dict[str, Any]:
    """Public Claude Code login status (never credentials)."""
    path = binary or find_binary()
    report: dict[str, Any] = {
        "installed": bool(path),
        "signed_in": False,
        "version": None,
        "auth_method": None,
        "api_provider": None,
        "binary": path,
        "login_command": LOGIN_COMMAND,
        "login_hint": "",
        "error": None,
    }
    if not path:
        report["login_hint"] = (
            f"Claude Code is not installed. Install it from {INSTALL_URL}, "
            f"then run `{LOGIN_COMMAND}`."
        )
        return report
    report["version"] = _version(path)
    result = _capture([path, "auth", "status", "--json"], timeout=15.0)
    if result is None:
        report["error"] = "Claude Code status check could not run"
        return report
    payload = _parse_status_json(result.stdout or "")
    if payload is None:
        # ``claude auth status`` exits 1 while signed out but still prints the
        # public JSON status; only a missing/unparseable payload is an error.
        report["error"] = (
            f"Claude Code status check failed (exit {result.returncode})"
            if result.returncode != 0
            else "Claude Code status output was not JSON"
        )
        return report
    report["signed_in"] = bool(payload.get("loggedIn"))
    raw_method = payload.get("authMethod")
    raw_provider = payload.get("apiProvider")
    report["auth_method"] = str(raw_method) if isinstance(raw_method, str) and raw_method else None
    report["api_provider"] = (
        str(raw_provider) if isinstance(raw_provider, str) and raw_provider else None
    )
    if not report["signed_in"]:
        report["login_hint"] = (
            f"Run `{LOGIN_COMMAND}` in a terminal, then retry `/login claude status`."
        )
    return report


def login_interactive() -> tuple[bool, str]:
    """Run Claude Code's own sign-in command in this terminal, then verify."""
    path = find_binary()
    if not path:
        return False, f"Claude Code is not installed. Install it from {INSTALL_URL}."
    try:
        subprocess.run([path, "auth", "login"], check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"Could not run Claude Code sign-in ({type(error).__name__})."
    report = status(path)
    if report["signed_in"]:
        version = f" v{report['version']}" if report.get("version") else ""
        return True, f"Signed in to Claude Code{version}."
    return False, (
        f"Claude Code sign-in did not complete. Run `{LOGIN_COMMAND}` in a terminal and try again."
    )


def logout() -> tuple[bool, str]:
    """Log out the installed Claude Code CLI when it is signed in."""
    report = status()
    if not report["installed"] or not report["binary"]:
        return False, "Claude Code is not installed."
    if not report["signed_in"]:
        return False, "Claude Code is already signed out."
    result = _capture([report["binary"], "auth", "logout"], timeout=20.0)
    if result is None:
        return False, "Claude Code sign-out could not run."
    after = status(report["binary"])
    if not after["signed_in"]:
        return True, "Signed out of Claude Code."
    return False, "Claude Code sign-out did not complete."


def _command_text(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def _write_login_script(directory: Path, argv: list[str]) -> Path:
    if os.name == "nt":
        script = directory / "login.cmd"
        script.write_text(
            "@echo off\r\n"
            f"{_command_text(argv)}\r\n"
            "echo.\r\n"
            "echo You can close this window after sign-in completes.\r\n",
            encoding="utf-8",
        )
        return script
    script = directory / "login.command"
    script.write_text(
        "#!/bin/sh\n"
        f"{_command_text(argv)}\n"
        "printf '\\nYou can close this window after sign-in completes.\\n'\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return script


def open_login_terminal(binary: str | None = None) -> tuple[bool, str]:
    """Open a visible terminal running Claude Code's own sign-in command.

    Sign-in is interactive by Claude Code's design, so this is the one human
    handoff; the gateway opens it instead of asking the user to copy a command.
    """
    path = binary or find_binary()
    if not path:
        return False, f"Claude Code is not installed. Install it from {INSTALL_URL}."
    argv = [path, "auth", "login"]
    directory = Path(tempfile.mkdtemp(prefix="machina-claude-login-"))
    try:
        script = _write_login_script(directory, argv)
    except OSError as error:
        return False, f"Could not prepare the sign-in window ({type(error).__name__})."
    try:
        if sys.platform == "darwin":
            opened = subprocess.run(
                ["open", "-a", "Terminal", str(script)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
                check=False,
            )
            if opened.returncode != 0:
                return False, "Could not open Terminal."
            return True, (
                f"A terminal window is opening for `{LOGIN_COMMAND}`. "
                "Complete sign-in there, then wait here."
            )
        if os.name == "nt":
            if script.suffix.lower() == ".cmd":
                subprocess.Popen(  # noqa: S604 - fixed platform launcher
                    ["cmd", "/c", "start", "", str(script)],
                    creationflags=_no_window_flags(),
                )
                return True, (
                    f"A terminal window is opening for `{LOGIN_COMMAND}`. "
                    "Complete sign-in there, then wait here."
                )
            return False, f"Run `{LOGIN_COMMAND}` in a terminal."
        for terminal in (
            ["x-terminal-emulator", "-e"],
            ["gnome-terminal", "--"],
            ["konsole", "-e"],
            ["xterm", "-e"],
        ):
            exe = shutil.which(terminal[0])
            if not exe:
                continue
            subprocess.Popen(  # noqa: S603 - fixed terminal candidates
                [exe, *terminal[1:], str(script)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, (
                f"A terminal window is opening for `{LOGIN_COMMAND}`. "
                "Complete sign-in there, then wait here."
            )
        return False, f"Run `{LOGIN_COMMAND}` in a terminal."
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"Could not open a sign-in window ({type(error).__name__})."
