"""Safe lifecycle hooks: allowlisted argv commands with contained failures.

A hook is never a shell string.  Each hook is ``{id, event, command: [argv...],
timeout, enabled}`` validated at config/load time and executed directly with
``create_subprocess_exec`` in a scrubbed environment.  Timeouts kill the whole
process group; output is bounded and redacted; failures/timeouts are recorded
in ``lifecycle_hook_runs`` and never fail the turn, tool, trigger, or ship step
that emitted the event.

Hook execution is additive observability/integration: it grants no authority,
cannot alter tool results, and receives only a bounded JSON payload on stdin.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import time
from typing import Any

from machina.core.config import config
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

HOOK_EVENTS = (
    "turn.start",
    "turn.end",
    "tool.before",
    "tool.after",
    "session.create",
    "trigger.fire",
    "ship.before",
    "ship.after",
)
DEFAULT_TIMEOUT_SECONDS = 5.0
MIN_TIMEOUT_SECONDS = 0.1
MAX_TIMEOUT_SECONDS = 120.0
MAX_HOOKS = 64
MAX_STDOUT_BYTES = 64 * 1024
MAX_STDERR_BYTES = 16 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_ARGV = 64
MAX_ARG_CHARS = 1000
_HOOK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "HOMEDRIVE",
        "HOMEPATH",
    }
)


class HookConfigError(ValueError):
    """A lifecycle hook definition is invalid."""


def validate_hook_specs(value: Any) -> list[dict[str, Any]]:
    """Validate/normalize a bounded hook list; raises ``HookConfigError``."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise HookConfigError("lifecycle_hooks must be a list")
    if len(value) > MAX_HOOKS:
        raise HookConfigError(f"lifecycle_hooks may contain at most {MAX_HOOKS} hooks")
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise HookConfigError("lifecycle hook entries must be mappings")
        hook_id = str(item.get("id") or "").strip()
        if not _HOOK_ID_RE.fullmatch(hook_id) or hook_id in seen:
            raise HookConfigError("hook id must be a unique lowercase slug")
        seen.add(hook_id)
        event = str(item.get("event") or "").strip()
        if event not in HOOK_EVENTS:
            raise HookConfigError("hook event must be one of " + ", ".join(HOOK_EVENTS))
        command = item.get("command")
        if not isinstance(command, (list, tuple)) or not command or len(command) > MAX_ARGV:
            raise HookConfigError("hook command must be a non-empty argv list")
        if any(
            not isinstance(part, str) or not part or len(part) > MAX_ARG_CHARS or "\x00" in part
            for part in command
        ):
            raise HookConfigError("hook command parts must be non-empty bounded strings")
        timeout = item.get("timeout", DEFAULT_TIMEOUT_SECONDS)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise HookConfigError("hook timeout must be numeric")
        if not (MIN_TIMEOUT_SECONDS <= float(timeout) <= MAX_TIMEOUT_SECONDS):
            raise HookConfigError("hook timeout is out of bounds")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise HookConfigError("hook enabled must be a boolean")
        specs.append(
            {
                "id": hook_id,
                "event": event,
                "command": list(command),
                "timeout": float(timeout),
                "enabled": enabled,
            }
        )
    return specs


def scrub_hook_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Allowlisted environment for a hook; credentials never pass through."""
    source = os.environ if base is None else base
    clean = {key: value for key, value in source.items() if key in _ENV_ALLOWLIST}
    clean["MACHINA_HOOK_ISOLATED"] = "1"
    return clean


def encode_hook_payload(event: str, payload: dict[str, Any]) -> bytes:
    """Bound and encode hook stdin JSON; never raises on odd values."""
    body = {"event": event, "payload": payload if isinstance(payload, dict) else {}}
    try:
        encoded = json.dumps(body, default=str, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        encoded = json.dumps({"event": event, "payload": {}})
    data = encoded.encode("utf-8", "replace")
    if len(data) > MAX_PAYLOAD_BYTES:
        data = json.dumps(
            {
                "event": event,
                "payload": {"truncated": True, "preview": encoded[: MAX_PAYLOAD_BYTES // 2]},
            }
        ).encode("utf-8", "replace")
    return data


def matching_hooks(specs: list[dict[str, Any]], event: str) -> list[dict[str, Any]]:
    return [spec for spec in specs if spec.get("enabled", True) and spec.get("event") == event]


def _redact_tail(text: str, limit: int) -> str:
    try:
        from machina.memory.redaction import redact_diagnostic

        cleaned = redact_diagnostic(text or "")
    except Exception:
        cleaned = "..."
    return cleaned[-limit:]


def _kill_tree(process: asyncio.subprocess.Process) -> None:
    try:
        if os.name != "nt" and process.pid:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, OSError):
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        process.kill()


async def run_hook(
    spec: dict[str, Any],
    event: str,
    payload: dict[str, Any],
    *,
    workspace: str | None = None,
    env_base: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute one validated hook with timeout, isolation, and containment."""
    started = time.monotonic()
    result: dict[str, Any] = {
        "hookId": str(spec.get("id") or ""),
        "event": event,
        "status": "failed",
        "exitCode": None,
        "durationMs": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
    }
    argv = list(spec.get("command") or [])
    if not argv:
        result["error"] = "hook has no command"
        return result
    try:
        timeout = float(spec.get("timeout", DEFAULT_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    timeout = max(MIN_TIMEOUT_SECONDS, min(timeout, MAX_TIMEOUT_SECONDS))
    env = scrub_hook_env(env_base)
    env["MACHINA_HOOK_EVENT"] = event
    cwd: str | None = None
    if workspace:
        candidate = os.path.abspath(os.path.expanduser(str(workspace)))
        if os.path.isdir(candidate):
            cwd = candidate
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    process: asyncio.subprocess.Process | None = None
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name != "nt",
            creationflags=creationflags,
        )
        data = encode_hook_payload(event, payload)
        stdout, stderr = await asyncio.wait_for(process.communicate(input=data), timeout=timeout)
        result["exitCode"] = int(process.returncode or 0)
        result["stdout"] = _redact_tail(
            (stdout or b"")[-MAX_STDOUT_BYTES:].decode("utf-8", "replace"), 2000
        )
        result["stderr"] = _redact_tail(
            (stderr or b"")[-MAX_STDERR_BYTES:].decode("utf-8", "replace"), 1000
        )
        result["status"] = "ok" if process.returncode == 0 else "failed"
        if process.returncode != 0:
            result["error"] = f"hook exited {process.returncode}"
    except TimeoutError:
        if process is not None:
            _kill_tree(process)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(process.wait(), timeout=5.0)
        result["status"] = "timeout"
        result["error"] = f"hook timed out after {timeout:g}s"
    except asyncio.CancelledError:
        if process is not None:
            _kill_tree(process)
        raise
    except FileNotFoundError:
        result["status"] = "failed"
        result["error"] = "hook command not found"
    except OSError as error:
        result["status"] = "failed"
        result["error"] = f"hook could not start: {type(error).__name__}"
    result["durationMs"] = int((time.monotonic() - started) * 1000)
    return result


async def run_hooks(
    specs: list[dict[str, Any]],
    event: str,
    payload: dict[str, Any],
    *,
    workspace: str | None = None,
    session_id: str | None = None,
    run_id: str = "",
    env_base: dict[str, str] | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """Run every enabled hook for *event* sequentially; never raises."""
    results: list[dict[str, Any]] = []
    for spec in matching_hooks(specs, event):
        try:
            outcome = await run_hook(spec, event, payload, workspace=workspace, env_base=env_base)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # containment: a hook bug cannot fail a turn
            record_failure("hooks.run", error)
            outcome = {
                "hookId": str(spec.get("id") or ""),
                "event": event,
                "status": "failed",
                "exitCode": None,
                "durationMs": 0,
                "stdout": "",
                "stderr": "",
                "error": "hook execution failed",
            }
        results.append(outcome)
        if persist:
            await _record_hook_run(outcome, session_id=session_id, run_id=run_id)
        if outcome.get("status") != "ok":
            _audit_hook_failure(outcome, session_id=session_id, run_id=run_id)
    return results


async def _record_hook_run(outcome: dict[str, Any], *, session_id: str | None, run_id: str) -> None:
    if not db.connected:
        return
    import uuid

    sid: uuid.UUID | None = None
    if session_id:
        with contextlib.suppress(ValueError):
            sid = uuid.UUID(str(session_id))
    try:
        await db.execute(
            """
            INSERT INTO lifecycle_hook_runs
                (hook_id, event, status, session_id, run_id, exit_code, duration_ms, error)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            str(outcome.get("hookId") or "")[:80],
            str(outcome.get("event") or "")[:64],
            str(outcome.get("status") or "failed")[:16],
            sid,
            str(run_id or "")[:64],
            outcome.get("exitCode"),
            int(outcome.get("durationMs") or 0),
            str(outcome.get("error") or "")[:300],
        )
    except Exception as error:
        record_failure("hooks.record", error)


def _audit_hook_failure(outcome: dict[str, Any], *, session_id: str | None, run_id: str) -> None:
    try:
        from machina.core.provider import audit_log

        audit_log(
            "lifecycle_hook_failed",
            hook_id=str(outcome.get("hookId") or ""),
            event=str(outcome.get("event") or ""),
            status=str(outcome.get("status") or "failed"),
            error=str(outcome.get("error") or "")[:200],
            session_id=str(session_id or "")[:64],
            run_id=str(run_id or "")[:64],
        )
    except Exception as error:
        record_failure("hooks.audit", error)


async def run_configured_hooks(
    event: str,
    payload: dict[str, Any],
    *,
    specs: list[dict[str, Any]] | None = None,
    workspace: str | None = None,
    session_id: str | None = None,
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Load configured hooks, run matches, and contain every failure."""
    if specs is None:
        try:
            raw = config.get("lifecycle_hooks") or []
            specs = validate_hook_specs(raw)
        except Exception as error:
            record_failure("hooks.config", error)
            return []
    if not matching_hooks(specs, event):
        return []
    try:
        return await run_hooks(
            specs,
            event,
            payload,
            workspace=workspace,
            session_id=session_id,
            run_id=run_id,
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        record_failure("hooks.run", error)
        return []


def _tool_arg_keys(tool_args: Any) -> list[str]:
    if not isinstance(tool_args, dict):
        return []
    return sorted(str(key) for key in tool_args.keys())[:20]


def emit_tool_hook(
    event: str,
    session_id: Any,
    tool_name: Any,
    *,
    tool_args: Any = None,
    result: Any = None,
    elapsed_ms: int | None = None,
) -> asyncio.Task | None:
    """Fire-and-forget tool lifecycle hook; caller never needs try/except."""
    payload: dict[str, Any] = {"sessionId": str(session_id), "tool": str(tool_name)}
    if event == "tool.before":
        payload["argKeys"] = _tool_arg_keys(tool_args)
    else:
        failed = bool(getattr(result, "is_error", False)) or (
            isinstance(result, str) and result.startswith("Error:")
        )
        payload["status"] = "failed" if failed else "ok"
        payload["elapsedMs"] = int(elapsed_ms or 0)
    try:
        return emit_lifecycle_hook(event, payload, session_id=str(session_id))
    except Exception:
        return None


def emit_lifecycle_hook(
    event: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    workspace: str | None = None,
) -> asyncio.Task | None:
    """Fire-and-forget hook emission for hot paths; bounded and tracked.

    Returns None immediately when no hook matches *event*, so normal operation
    pays no task overhead.  Hook failures are contained inside the task.
    """
    try:
        raw = config.get("lifecycle_hooks") or []
        if not raw:
            return None
        specs = validate_hook_specs(raw)
        if not matching_hooks(specs, event):
            return None
    except Exception as error:
        record_failure("hooks.config", error)
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    async def runner() -> None:
        try:
            await run_configured_hooks(
                event, payload, specs=specs, workspace=workspace, session_id=session_id
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            record_failure("hooks.emit", error)

    task = loop.create_task(runner(), name=f"lifecycle-hook-{event}")
    try:
        from machina.core.runtime import runtime_services

        runtime_services.track(task)
    except Exception:
        pass
    return task
