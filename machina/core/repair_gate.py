"""Deterministic completion guard for repository-repair turns.

A repair task that ends without changing the working tree is incomplete. The
model can still answer a task-shaped prompt with an explanation, especially
after a failed or missing edit. This gate gives it one explicit continuation
instead of silently grading an unchanged repository as finished.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from machina.core.config import config

_REPAIR_INTENT_RE = re.compile(
    # "implement" and "issue" are ordinary product/build words; treating them
    # as repair intent made normal implementation prompts enter the lean repair
    # loop (and lose delegation/skills). Require an actual repair symptom.
    # A bare "fix issues" in a build brief is generic quality guidance, not a
    # repair task: require a concrete object or an explicit failure predicate.
    r"\bfix(?:es|ed|ing)?\s+"
    r"(?:(?:the|a|an|this|that|my|our|these|those|all)\s+)?"
    r"(?:\w+[- ]){0,3}"
    r"(?:bugs?|errors?|tests?|regressions?|failures?|crashes?|tracebacks?|"
    r"exceptions?|builds?|lints?|typos?|leaks?|races?)\b"
    r"|\b(?:repair|hotfix|bugfix|broken)\b"
    r"|\b(?:failing|failed)\s+(?:tests?|builds?|checks?|linters?)\b"
    # Require a failure predicate, so a reporting requirement such as "test
    # was passed or failed" does not impose repair budgets or tool restrictions.
    r"|\b(?:tests?|builds?|checks?|linters?)[ \t]+"
    r"(?:(?:is|are|was|were|has|have|been|keep|keeps|still|now|currently|"
    r"repeatedly|intermittently)[ \t]+){0,4}"
    r"(?:fails?|failed|failing|failure)\b",
    re.IGNORECASE,
)
DEFAULT_REPAIR_DEADLINE_SECONDS = 600.0
REPAIR_DEADLINE_TEXT = (
    "Repair deadline reached. The turn stopped before the external task timeout; "
    "the current working-tree changes are ready for verification."
)
VERIFICATION_NUDGE = (
    "The working tree changed, but there is no successful targeted verification "
    "evidence in this turn. Run the narrowest relevant test or direct behavior "
    "check; for HTML/CSS/JS output use web_verify (or browser_verify) and inspect "
    "its exact result. Only then finalize."
)
_VERIFICATION_COMMAND_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|nox|tox|npm\s+(?:run\s+)?test|"
    r"pnpm\s+test|yarn\s+test|cargo\s+test|go\s+test|ruff|mypy|tsc|eslint)\b",
    re.IGNORECASE,
)
_VERIFICATION_SUCCESS_RE = re.compile(
    r"\b(?:[1-9]\d*\s+passed|passed|ok|success|no errors|no issues|"
    r"all tests passed)\b",
    re.IGNORECASE,
)
_DIRECT_CHECK_RE = re.compile(
    r"\bpython(?:3)?\b[\s\S]*(?:\bassert\b|\bcallequal\b|\bcheck\w*\b)",
    re.IGNORECASE,
)
_DIRECT_HEREDOC = re.compile(
    r"^\s*python(?:3)?\s+-\s*<<\s*['\"]?(?P<end>[A-Za-z_]\w*)['\"]?\s*\n"
    r"[\s\S]*\n(?P=end)[ \t]*\n?\Z"
)

REPAIR_NUDGE = (
    "The repository is still unchanged. This is a repair task, so an explanation "
    "alone is not complete. Reproduce the failure, make the smallest source-only "
    "change, run the narrowest relevant test or direct behavior check, and then "
    "report the change and verification."
)


def workspace_is_clean(workspace: str | Path | None = None) -> bool:
    """Return whether the workspace is a clean git checkout.

    Unknown state fails closed: no continuation is sent when the workspace is
    not a working git checkout or git cannot be inspected.
    """
    root = Path(workspace or config.get("workspace_root") or Path.cwd())
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    return not result.stdout.strip()


def is_repair_task(user_message: str) -> bool:
    """Return True when the prompt carries explicit repair intent."""
    return bool(_REPAIR_INTENT_RE.search(user_message))


def repair_deadline_seconds() -> float:
    """Wall-clock ceiling for repair turns; 0 disables the deadline."""
    raw = os.environ.get("MACHINA_REPAIR_DEADLINE_SECONDS")
    if raw is None or not str(raw).strip():
        return DEFAULT_REPAIR_DEADLINE_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_REPAIR_DEADLINE_SECONDS
    return max(0.0, min(value, 86400.0))


def repair_deadline_exceeded(
    started: float,
    user_message: str,
    *,
    now: float | None = None,
) -> bool:
    """Return True when a repair turn has exceeded its configured deadline."""
    deadline = repair_deadline_seconds()
    if deadline <= 0 or not is_repair_task(user_message):
        return False
    return (time.monotonic() if now is None else now) - started >= deadline


def should_nudge_repair(
    user_message: str,
    *,
    workspace: str | Path | None = None,
    nudges: int = 0,
) -> bool:
    """Return True when a repair turn should get one continuation."""
    return nudges < 1 and is_repair_task(user_message) and workspace_is_clean(workspace)


def _tool_command(entry: dict) -> str:
    args = entry.get("args")
    if not isinstance(args, dict):
        return ""
    command = args.get("command")
    return command if isinstance(command, str) else ""


def has_verification_evidence(tool_calls: list[dict] | None) -> bool:
    """Return True only for a successful test, browser, or direct check."""
    for entry in tool_calls or []:
        if not isinstance(entry, dict):
            continue
        tool_name = entry.get("tool")
        if tool_name in {"browser_verify", "web_verify"}:
            if entry.get("outcome") == "failed":
                continue
            result = str(entry.get("result_preview") or entry.get("result") or "")
            if re.search(r'"ok"\s*:\s*true', result, re.I):
                return True
            continue
        if tool_name != "terminal":
            continue
        if entry.get("outcome") == "failed":
            continue
        command = _tool_command(entry)
        is_test = bool(_VERIFICATION_COMMAND_RE.search(command))
        is_direct_check = bool(_DIRECT_CHECK_RE.search(command))
        if not is_test and not is_direct_check:
            continue
        returncode = entry.get("returncode")
        if isinstance(returncode, int):
            if returncode != 0:
                continue
            from machina.core.terminal_evidence import terminal_argv

            # A compound command's status can belong to a later stage, such
            # as the `tail` after a failing test. Require output evidence.
            argv = terminal_argv(command)
            if argv[:2] == ("uv", "run"):
                argv = argv[2:]
            if argv:
                executable = Path(argv[0]).name
                if executable in {"python", "python3"}:
                    if is_direct_check:
                        return True
                    if argv[1:2] == ("-m",):
                        argv = argv[2:]
                runner = (Path(argv[0]).name, *argv[1:3]) if argv else ()
                if any(_VERIFICATION_COMMAND_RE.fullmatch(" ".join(runner[:n])) for n in (1, 2, 3)):
                    if not {"--help", "--version", "--collect-only"}.intersection(argv):
                        return True
            if is_direct_check and _DIRECT_HEREDOC.fullmatch(command):
                return True
            # The final shell stage can print "OK" or "success" regardless
            # of what the verifier did. A test count is stronger evidence.
            if not re.search(r"\b[1-9]\d*\s+passed\b", str(entry.get("result_preview") or "")):
                continue
        result = str(entry.get("result_preview") or "")
        if re.search(r"\b(?:failed|failure|error|errors|no tests ran)\b", result, re.I):
            continue
        if _VERIFICATION_SUCCESS_RE.search(result):
            return True
    return False


def should_nudge_verification(
    user_message: str,
    tool_calls: list[dict] | None,
    *,
    nudges: int = 0,
) -> bool:
    """Return True when a repair or web build lacks successful verification."""
    if nudges >= 1 or has_verification_evidence(tool_calls):
        return False
    if is_repair_task(user_message):
        return True
    try:
        if str(config.get("browser_verification") or "auto").lower() == "off":
            return False
        from machina.core.intent import web_build_request

        return bool(web_build_request(user_message))
    except Exception:
        return False
