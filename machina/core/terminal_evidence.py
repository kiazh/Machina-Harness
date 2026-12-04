"""Recognize bounded terminal evidence without persisting command arguments."""

from __future__ import annotations

import re
import shlex

PYTEST_FORMS = (
    "pytest",
    "python -m pytest",
    "python3 -m pytest",
    "uv run pytest",
    "uv run python -m pytest",
)
_PYTEST_PREFIXES = tuple((tuple(form.split()), form) for form in PYTEST_FORMS)
_COMPOUND = re.compile(r"[;|&<>`\r\n$\\]")
_PYTEST_SUMMARY = re.compile(r"(?:^|[=,\s])([1-9]\d*) passed\b", re.MULTILINE)
_MISSING_PYTEST = re.compile(
    r"no module named ['\"]?pytest\b|(?:pytest|python3?|uv): (?:command )?not found\b|"
    r"command not found: (?:pytest|python3?|uv)\b|failed to spawn: [`'\"]pytest[`'\"]",
    re.IGNORECASE,
)


def terminal_argv(command: str) -> tuple[str, ...]:
    """Recognize a simple command without shell operators or substitutions."""
    if len(command) > 4096 or _COMPOUND.search(command):
        return ()
    try:
        return tuple(shlex.split(command))
    except ValueError:
        return ()


def pytest_form(command: str) -> str | None:
    if "pytest" not in command:
        return None
    argv = terminal_argv(command)
    for prefix, form in _PYTEST_PREFIXES:
        if argv[: len(prefix)] == prefix:
            return form
    return None


def pytest_evidence(args: dict, result: str, returncode: int | None) -> dict[str, str] | None:
    """Record a fixed runner form and outcome for a test in the workspace root."""
    if args.get("workdir", ".") not in {"", "."} or args.get("background"):
        return None
    form = pytest_form(str(args.get("command") or ""))
    if form is None or "\n[output truncated]" in result:
        return None
    if returncode == 0 and _PYTEST_SUMMARY.search(result[-2000:]):
        return {"form": form, "outcome": "passed"}
    if returncode is None:
        executable = form.split()[0]
        if result == f"Error: Command '{executable}' not found on PATH":
            return {"form": form, "outcome": "unavailable"}
    elif returncode != 0 and _MISSING_PYTEST.search(result[:2000]):
        return {"form": form, "outcome": "unavailable"}
    return None
