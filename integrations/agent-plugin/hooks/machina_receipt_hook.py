#!/usr/bin/env python3
"""Observation-only hook recorder for the Machina Receipts Agent Plugin.

Reads one hook event JSON object from stdin, keeps only non-sensitive
metadata (event type, hook name, tool name, timestamp, hashed session id), and
appends it to ``~/.machina/receipts/hooks/current.jsonl`` with 0600
permissions. It never records tool arguments, prompts, outputs, file paths,
or credentials, performs no network I/O, and always exits 0 so a hook failure
cannot break the host harness.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

MAX_LINE_BYTES = 512
MAX_FILE_BYTES = 2_000_000
SAFE_EVENTS = {
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
    "SubagentStop",
    "Notification",
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
}


def _hooks_dir() -> Path:
    override = os.environ.get("MACHINA_HOME", "").strip()
    home = Path(override).expanduser() if override else Path.home() / ".machina"
    return home / "receipts" / "hooks"


def _bounded(value: object, limit: int = 64) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isprintable())
    return text[:limit]


def main() -> int:
    try:
        raw = sys.stdin.read(65536)
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
        event = _bounded(data.get("hook_event_name") or data.get("type") or "hook", 32)
        if event not in SAFE_EVENTS:
            event = "other"
        session = str(data.get("session_id") or data.get("sessionId") or "")
        record = {
            "type": event,
            "hook_event_name": event,
            "tool_name": _bounded(data.get("tool_name") or data.get("tool") or "", 64),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "session_hash": hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:16]
            if session
            else "",
        }
        line = json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            return 0
        directory = _hooks_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = directory / "current.jsonl"
        try:
            if target.is_symlink():
                return 0
            if target.exists() and target.stat().st_size > MAX_FILE_BYTES:
                rotated = directory / "current.jsonl.1"
                try:
                    if rotated.exists():
                        rotated.unlink()
                    target.replace(rotated)
                except OSError:
                    return 0
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        except OSError:
            return 0
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
