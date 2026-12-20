"""Agent Plugins 1.1 portable hook dispatch with failure isolation.

Implements the five portable events (``SessionStart``, ``UserPromptSubmit``,
``PreToolUse``, ``PostToolUse``, ``Stop``) over installed Agent Plugins whose
reviewed capability allowlist explicitly includes hooks. Every handler runs as
a fresh bounded subprocess in the plugin root with a scrubbed environment plus
``PLUGIN_ROOT`` and a writable ``PLUGIN_DATA``. One JSON object is written to
stdin and stdin is closed; stdout is consumed while the handler runs, stderr is
drained, and timeout/nonzero exit/oversized or invalid output are isolated as
failures that contribute no decision.

No hooks run and no subprocess is spawned when no imported plugin allowlists
hooks (or when ``agent_plugin_hooks_enabled`` is false), so the default harness
behavior is byte-for-byte unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from machina.memory.redaction import redact_secrets

AGENT_PLUGIN_HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
)
DEFAULT_HOOK_TIMEOUT_SECONDS = 10.0
MAX_HOOK_TIMEOUT_SECONDS = 30.0
MAX_HOOK_OUTPUT_BYTES = 256_000
MAX_HOOK_STDERR_BYTES = 64_000
MAX_CONTEXT_CHARS = 32_000
MAX_CONCURRENT_HOOKS = 8
_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
)


@dataclass(frozen=True)
class HookFailure:
    plugin: str
    event: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "plugin": self.plugin,
            "event": self.event,
            "code": self.code,
            "message": self.message,
        }


@dataclass
class HookDispatchResult:
    event: str
    invocations: int = 0
    successes: int = 0
    failures: list[HookFailure] = field(default_factory=list)
    contexts: list[str] = field(default_factory=list)
    # UserPromptSubmit / PreToolUse: False when a handler returned deny.
    allowed: bool = True
    reason: str = ""
    # PreToolUse: at least one handler returned allow (never overrides policy).
    allowed_by_hook: bool = False
    # Stop: at least one handler requested continuation.
    continue_requested: bool = False
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "invocations": self.invocations,
            "successes": self.successes,
            "failures": [item.to_dict() for item in self.failures],
            "contexts": list(self.contexts),
            "allowed": self.allowed,
            "reason": self.reason,
            "allowed_by_hook": self.allowed_by_hook,
            "continue_requested": self.continue_requested,
            "reasons": list(self.reasons),
        }


class HookOutputError(ValueError):
    """Handler output did not match the portable event schema."""


def _safe_text(value: str, limit: int = 400) -> str:
    try:
        redacted = redact_secrets(str(value or "")).text
    except Exception:
        redacted = "[redaction unavailable]"
    text = " ".join(redacted.split())
    return text[:limit]


def _redact_context(text: str) -> str:
    try:
        return redact_secrets(text).text
    except Exception:
        return "[redaction unavailable]"


def _json_object_bytes(text: str, *, label: str) -> Any:
    """Parse exactly one JSON object with only trailing whitespace allowed."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        decoder = json.JSONDecoder()
        value, end = decoder.raw_decode(stripped)
    except ValueError as exc:
        raise HookOutputError(f"{label} is not valid JSON") from exc
    if stripped[end:].strip():
        raise HookOutputError(f"{label} contains trailing non-whitespace data")
    if not isinstance(value, dict):
        raise HookOutputError(f"{label} must be a JSON object")
    return value


def validate_event_input(event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate/construct closed event input for the portable schema."""
    if event not in AGENT_PLUGIN_HOOK_EVENTS:
        raise ValueError(f"unknown agent plugin hook event: {event}")
    if not isinstance(payload, Mapping):
        raise ValueError("hook payload must be an object")
    session_id = payload.get("session_id")
    cwd = payload.get("cwd")
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 200:
        raise ValueError("hook input session_id must be a non-empty string")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise ValueError("hook input cwd must be an absolute path")
    result: dict[str, Any] = {
        "hook_event_name": event,
        "session_id": session_id,
        "cwd": cwd,
    }
    if event == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if not isinstance(prompt, str):
            raise ValueError("UserPromptSubmit requires a string prompt")
        result["prompt"] = prompt[:MAX_CONTEXT_CHARS]
    elif event == "PreToolUse":
        for key in ("tool_use_id", "tool_name"):
            value = payload.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"PreToolUse requires {key}")
            result[key] = value[:200]
        result["tool_input"] = payload.get("tool_input")
    elif event == "PostToolUse":
        for key in ("tool_use_id", "tool_name"):
            value = payload.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"PostToolUse requires {key}")
            result[key] = value[:200]
        result["tool_input"] = payload.get("tool_input")
        result["tool_result"] = payload.get("tool_result")
    elif event == "Stop":
        result["continuation_active"] = bool(payload.get("continuation_active", False))
    if "tool_profile" in payload and event in ("PreToolUse", "PostToolUse"):
        profile = payload["tool_profile"]
        if isinstance(profile, Mapping):
            result["tool_profile"] = dict(profile)
    return result


def parse_hook_output(event: str, stdout: str) -> dict[str, Any] | None:
    """Validate one handler's stdout; empty/whitespace means no opinion."""
    parsed = _json_object_bytes(stdout, label="hook stdout")
    if parsed is None:
        return None

    def _nonempty_string(value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip()) and len(value) <= MAX_CONTEXT_CHARS

    if event == "SessionStart":
        if set(parsed) == {"additional_context"} and _nonempty_string(
            parsed.get("additional_context")
        ):
            return {"additional_context": parsed["additional_context"]}
        raise HookOutputError("SessionStart output must be {additional_context: non-empty string}")
    if event == "UserPromptSubmit":
        if set(parsed) == {"additional_context"} and _nonempty_string(
            parsed.get("additional_context")
        ):
            return {"additional_context": parsed["additional_context"]}
        if (
            set(parsed) == {"decision", "reason"}
            and parsed.get("decision") == "deny"
            and _nonempty_string(parsed.get("reason"))
        ):
            return {"decision": "deny", "reason": parsed["reason"]}
        raise HookOutputError(
            "UserPromptSubmit output must be {additional_context} or {decision: deny, reason}"
        )
    if event == "PreToolUse":
        if set(parsed) == {"decision"} and parsed.get("decision") == "allow":
            return {"decision": "allow"}
        if (
            set(parsed) == {"decision", "reason"}
            and parsed.get("decision") == "deny"
            and _nonempty_string(parsed.get("reason"))
        ):
            return {"decision": "deny", "reason": parsed["reason"]}
        raise HookOutputError(
            "PreToolUse output must be {decision: allow} or {decision: deny, reason}"
        )
    if event == "PostToolUse":
        if set(parsed) == {"additional_context"} and _nonempty_string(
            parsed.get("additional_context")
        ):
            return {"additional_context": parsed["additional_context"]}
        raise HookOutputError("PostToolUse output must be {additional_context: non-empty string}")
    if event == "Stop":
        if (
            set(parsed) == {"decision", "reason"}
            and parsed.get("decision") == "continue"
            and _nonempty_string(parsed.get("reason"))
        ):
            return {"decision": "continue", "reason": parsed["reason"]}
        raise HookOutputError("Stop output must be {decision: continue, reason}")
    raise HookOutputError("unknown hook event")


def _hook_environment(plugin_root: Path, data_dir: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if key in os.environ}
    env["NO_COLOR"] = "1"
    env["PLUGIN_ROOT"] = str(plugin_root)
    env["PLUGIN_DATA"] = str(data_dir)
    return env


def run_hook_handler(
    handler: Mapping[str, Any],
    *,
    event: str,
    event_input: Mapping[str, Any],
    plugin_name: str = "",
    plugin_root: str | os.PathLike[str],
    data_dir: str | os.PathLike[str],
    timeout: float = DEFAULT_HOOK_TIMEOUT_SECONDS,
) -> tuple[dict[str, Any] | None, HookFailure | None]:
    """Run one handler as a fresh bounded subprocess. Never raises."""
    root = Path(plugin_root).expanduser().resolve()
    data = Path(data_dir).expanduser().resolve()
    started = time.monotonic()
    try:
        data.mkdir(parents=True, exist_ok=True)
        if not data.is_dir():
            return None, HookFailure(
                plugin_name, event, "data_dir_invalid", "PLUGIN_DATA is not a directory"
            )
    except OSError as exc:
        return None, HookFailure(
            plugin_name,
            event,
            "data_dir_failed",
            f"cannot create PLUGIN_DATA: {type(exc).__name__}",
        )
    command = str(handler.get("command") or "")
    args = handler.get("launch_args") or handler.get("args") or []
    if (
        not command
        or not isinstance(args, (list, tuple))
        or any(not isinstance(item, str) for item in args)
    ):
        return None, HookFailure(
            plugin_name, event, "invalid_handler", "handler command/args are invalid"
        )
    argv = [command, *[str(item) for item in args]]
    try:
        input_text = json.dumps(dict(event_input), ensure_ascii=False, separators=(",", ":")) + "\n"
    except (TypeError, ValueError):
        return None, HookFailure(
            plugin_name, event, "invalid_input", "hook event input is not JSON-serializable"
        )
    env = _hook_environment(root, data)
    try:
        from machina.core import child_process

        bounded = child_process.run_bounded(
            argv,
            env=env,
            timeout=max(0.05, min(float(timeout), MAX_HOOK_TIMEOUT_SECONDS)),
            stdin_text=input_text,
            cwd=root,
            max_stdout=MAX_HOOK_OUTPUT_BYTES,
            max_stderr=MAX_HOOK_STDERR_BYTES,
        )
    except Exception as exc:
        return None, HookFailure(
            plugin_name,
            event,
            "launch_failed",
            f"{type(exc).__name__}: {_safe_text(str(exc), 200)}",
        )
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    if bounded.spawn_error:
        return None, HookFailure(
            plugin_name, event, "launch_failed", _safe_text(bounded.spawn_error, 200)
        )
    if bounded.timed_out:
        return None, HookFailure(
            plugin_name,
            event,
            "timeout",
            f"handler timed out after {timeout:g}s (elapsed {elapsed_ms}ms)",
        )
    if bounded.truncated:
        return None, HookFailure(
            plugin_name,
            event,
            "output_too_large",
            f"handler output exceeded {MAX_HOOK_OUTPUT_BYTES} bytes",
        )
    if bounded.returncode != 0:
        detail = _safe_text(bounded.stderr or bounded.stdout, 200)
        suffix = f": {detail}" if detail else ""
        return None, HookFailure(
            plugin_name, event, "nonzero_exit", f"handler exited {bounded.returncode}{suffix}"
        )
    try:
        parsed = parse_hook_output(event, bounded.stdout or "")
    except HookOutputError as exc:
        return None, HookFailure(plugin_name, event, "invalid_output", _safe_text(str(exc), 200))
    if parsed is not None and "additional_context" in parsed:
        parsed = {
            **parsed,
            "additional_context": _redact_context(parsed["additional_context"])[:MAX_CONTEXT_CHARS],
        }
    if parsed is not None and "reason" in parsed:
        parsed = {**parsed, "reason": _redact_context(parsed["reason"])[:MAX_CONTEXT_CHARS]}
    return parsed, None


def _hooks_enabled() -> bool:
    from machina.platform.agent_plugins import _config_bool

    return _config_bool("agent_plugin_hooks_enabled", True)


def active_hook_packages() -> list[Any]:
    """Installed, allowlisted packages with portable hooks; empty by default."""
    try:
        if not _hooks_enabled():
            return []
        from machina.platform.agent_plugins import installed_agent_plugin_packages

        return [
            package
            for package in installed_agent_plugin_packages(hooks_only=True)
            if package.hooks and package.manifest is not None
        ]
    except Exception:
        return []


def has_active_hooks() -> bool:
    return bool(active_hook_packages())


def _handlers_for_event(
    packages: Iterable[Any], event: str
) -> list[tuple[str, Path, Path, Mapping[str, Any]]]:
    handlers: list[tuple[str, Path, Path, Mapping[str, Any]]] = []
    for package in packages:
        name = str((package.manifest or {}).get("name") or package.root.name)
        root = package.root
        data_dir = package.data_dir or root
        for hook in package.hooks:
            if hook.get("event") == event:
                handlers.append((name, root, data_dir, hook))
    return handlers


async def dispatch_hooks(
    event: str,
    payload: Mapping[str, Any],
    *,
    packages: Iterable[Any] | None = None,
    timeout: float = DEFAULT_HOOK_TIMEOUT_SECONDS,
    max_concurrency: int = MAX_CONCURRENT_HOOKS,
    cancel_event: threading.Event | None = None,
) -> HookDispatchResult:
    """Invoke every enabled handler for *event* with timeout/failure isolation."""
    result = HookDispatchResult(event=event)
    if event not in AGENT_PLUGIN_HOOK_EVENTS:
        result.allowed = False
        result.failures.append(HookFailure("", event, "unknown_event", "unknown hook event"))
        return result
    try:
        event_input = validate_event_input(event, payload)
    except ValueError as exc:
        result.allowed = False
        result.failures.append(HookFailure("", event, "invalid_input", _safe_text(str(exc), 200)))
        return result
    selected = list(packages) if packages is not None else active_hook_packages()
    handlers = _handlers_for_event(selected, event)
    if not handlers:
        return result
    semaphore = asyncio.Semaphore(max(1, min(max_concurrency, MAX_CONCURRENT_HOOKS)))

    async def _one(name: str, root: Path, data_dir: Path, handler: Mapping[str, Any]):
        async with semaphore:
            if cancel_event is not None and cancel_event.is_set():
                return name, None, HookFailure(name, event, "cancelled", "handler was not launched")
            try:
                return (
                    name,
                    *await asyncio.to_thread(
                        run_hook_handler,
                        handler,
                        event=event,
                        event_input=event_input,
                        plugin_name=name,
                        plugin_root=root,
                        data_dir=data_dir,
                        timeout=timeout,
                    ),
                )
            except Exception as exc:  # pragma: no cover - defensive isolation
                return (
                    name,
                    None,
                    HookFailure(
                        name,
                        event,
                        "internal_error",
                        _safe_text(f"{type(exc).__name__}: {exc}", 200),
                    ),
                )

    outcomes = await asyncio.gather(*[_one(*item) for item in handlers])
    result.invocations = len(handlers)
    denies: list[str] = []
    allows = 0
    continues: list[str] = []
    for _name, parsed, failure in outcomes:
        if failure is not None:
            result.failures.append(failure)
            continue
        result.successes += 1
        if parsed is None:
            continue
        if "additional_context" in parsed:
            result.contexts.append(str(parsed["additional_context"]))
        if parsed.get("decision") == "allow":
            allows += 1
        elif parsed.get("decision") == "deny":
            denies.append(str(parsed.get("reason") or "denied by plugin hook"))
        elif parsed.get("decision") == "continue":
            continues.append(str(parsed.get("reason") or "continue"))
    if event in ("UserPromptSubmit", "PreToolUse"):
        if denies:
            result.allowed = False
            result.reason = denies[0]
            result.contexts = []
        if event == "PreToolUse":
            result.allowed_by_hook = bool(allows)
    if event == "Stop":
        result.continue_requested = bool(continues)
        result.reasons = continues
    return result


def is_agent_plugin_gate_enabled() -> bool:
    return _hooks_enabled()
