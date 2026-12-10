"""Fast, local syntax checks after a file edit.

This is deliberately not a test runner. It catches a broken edit immediately,
without spawning a process or spending model tokens. Project tests remain the
agent's job; this only answers "is the file still parseable?".
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

__all__ = ["check_written_file"]

_MAX_BYTES = 2_000_000
_CHECKED_SUFFIXES = {".py", ".pyi", ".json", ".toml"}


def check_written_file(path: Path) -> str:
    """Return a short failure line for a broken file, or an empty string."""
    suffix = path.suffix.lower()
    if suffix not in _CHECKED_SUFFIXES:
        return ""
    try:
        if path.stat().st_size > _MAX_BYTES:
            return ""
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    try:
        if suffix in {".py", ".pyi"}:
            compile(text, str(path), "exec")
        elif suffix == ".json":
            json.loads(text)
        else:
            tomllib.loads(text)
    except SyntaxError as error:
        line = f" line {error.lineno}" if error.lineno else ""
        return f"Post-edit check failed: SyntaxError{line}: {error.msg}"
    except json.JSONDecodeError as error:
        return (
            "Post-edit check failed: JSONDecodeError "
            f"line {error.lineno} column {error.colno}: {error.msg}"
        )
    except tomllib.TOMLDecodeError as error:
        return f"Post-edit check failed: TOMLDecodeError: {error}"
    return ""
