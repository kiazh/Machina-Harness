"""Turn/tool integration seams for Agent Plugins 1.1 portable hooks.

Every helper first checks :func:`machina.platform.agent_plugin_hooks.has_active_hooks`.
With no imported plugin whose reviewed capability allowlist includes hooks (or
hooks disabled), each helper returns its inert default without spawning or
mutating turn state, so existing prompts, tool results, and behavior remain
byte-for-byte unchanged. Active hooks are bounded, failure-isolated, and never
grant authority: PreToolUse ``allow`` is advisory and does not bypass the
permission broker; ``deny`` only prevents execution.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from machina.platform.agent_plugin_hooks import (
    HookDispatchResult,
    active_hook_packages,
    dispatch_hooks,
)

MAX_SESSION_MARKERS = 512
_ROOT_SESSIONS_STARTED: OrderedDict[str, bool] = OrderedDict()
_SESSION_START_CONTEXTS: OrderedDict[str, list[str]] = OrderedDict()
HOOK_AGENT_TIMEOUT_SECONDS = 5.0
_MAX_CONTEXTS_PER_TURN = 8


@dataclass
class TurnHookOutcome:
    denied: bool = False
    reason: str = ""
    contexts: list[str] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)
    invocations: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "denied": self.denied,
            "reason": self.reason,
            "contexts": list(self.contexts),
            "failures": list(self.failures),
            "invocations": self.invocations,
        }


class AgentPluginRequestDenied(RuntimeError):
    """A portable UserPromptSubmit handler denied the pending request."""

    def __init__(self, reason: str) -> None:
        self.reason = reason or "denied by plugin hook"
        super().__init__(self.reason)


def reset_for_tests() -> None:
    _ROOT_SESSIONS_STARTED.clear()
    _SESSION_START_CONTEXTS.clear()


def _bounded_add(order: OrderedDict[str, Any], key: str, value: Any) -> None:
    order[key] = value
    order.move_to_end(key)
    while len(order) > MAX_SESSION_MARKERS:
        order.popitem(last=False)


def _workspace_cwd(session: Any) -> str:
    try:
        from machina.core.project_instructions import _workspace_root

        return str(_workspace_root(session).resolve())
    except Exception:
        return str(Path.cwd().resolve())


def _session_id(session: Any) -> str:
    return str(getattr(session, "id", "") or "unknown-session")


def _is_root_session(session: Any, host: Any = None) -> bool:
    if getattr(host, "delegated", False):
        return False
    if getattr(session, "parent_session_id", None) is not None:
        return False
    state = getattr(session, "state", None)
    if isinstance(state, dict) and state.get("delegated"):
        return False
    return True


async def prepare_turn_hooks(
    session: Any,
    user_message: str,
    *,
    host: Any = None,
    cwd: str | None = None,
) -> TurnHookOutcome:
    """Run SessionStart (once per root session) and UserPromptSubmit hooks."""
    if not active_hook_packages():
        return TurnHookOutcome()
    outcome = TurnHookOutcome()
    session_id = _session_id(session)
    directory = cwd or _workspace_cwd(session)
    packages = active_hook_packages()
    if _is_root_session(session, host):
        state = getattr(session, "state", None)
        already = session_id in _ROOT_SESSIONS_STARTED or (
            isinstance(state, dict) and bool(state.get("_agent_plugin_session_started"))
        )
        if not already:
            started = await dispatch_hooks(
                "SessionStart",
                {"session_id": session_id, "cwd": directory},
                packages=packages,
                timeout=HOOK_AGENT_TIMEOUT_SECONDS,
            )
            outcome.invocations += started.invocations
            outcome.failures.extend(item.to_dict() for item in started.failures)
            if started.contexts:
                _bounded_add(
                    _SESSION_START_CONTEXTS,
                    session_id,
                    list(started.contexts[:_MAX_CONTEXTS_PER_TURN]),
                )
            _bounded_add(_ROOT_SESSIONS_STARTED, session_id, True)
            if isinstance(state, dict):
                state["_agent_plugin_session_started"] = True
        for context in _SESSION_START_CONTEXTS.get(session_id, [])[:_MAX_CONTEXTS_PER_TURN]:
            outcome.contexts.append(context)
    submitted = await dispatch_hooks(
        "UserPromptSubmit",
        {"session_id": session_id, "cwd": directory, "prompt": user_message},
        packages=packages,
        timeout=HOOK_AGENT_TIMEOUT_SECONDS,
    )
    outcome.invocations += submitted.invocations
    outcome.failures.extend(item.to_dict() for item in submitted.failures)
    if not submitted.allowed:
        outcome.denied = True
        outcome.reason = submitted.reason or "denied by plugin hook"
        outcome.contexts = []
        return outcome
    outcome.contexts.extend(submitted.contexts)
    outcome.contexts = outcome.contexts[:_MAX_CONTEXTS_PER_TURN]
    return outcome


def _tool_profile(tool_name: str, tool_args: dict[str, Any] | None = None) -> dict[str, Any] | None:
    args = dict(tool_args or {})
    if tool_name == "read_file" and isinstance(args.get("path"), str) and args["path"]:
        return {"name": "file.read", "input": {"path": args["path"]}}
    if tool_name in ("write_file", "edit_file"):
        path = args.get("path") or args.get("file_path")
        if isinstance(path, str) and path:
            kind = "write" if tool_name == "write_file" else "edit"
            return {"name": "file.modify", "input": {"operations": [{"kind": kind, "path": path}]}}
    if tool_name == "terminal" and isinstance(args.get("command"), str):
        return {"name": "shell", "input": {"command": args["command"]}}
    if tool_name == "web_extract" and isinstance(args.get("url"), str) and args["url"]:
        return {"name": "web.fetch", "input": {"url": args["url"]}}
    if tool_name == "web_search" and isinstance(args.get("query"), str) and args["query"]:
        return {"name": "web.search", "input": {"queries": [args["query"]]}}
    if tool_name == "mcp_call" and isinstance(args.get("name"), str) and args["name"]:
        return {
            "name": "mcp",
            "input": {"name": args["name"], "arguments": args.get("arguments") or {}},
        }
    return None


def _hook_cwd_from_value(raw: Any) -> str:
    path = Path(str(raw or ".")).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return str(path.resolve())


async def deny_by_plugin_hook(run: Any, request: Any) -> bool:
    """PreToolUse gate for tool_batch; sets the denial result and returns True.

    Inert when no hook-capable plugin is installed (no spawn, no mutation).
    """
    try:
        pre_hook = await run_pre_tool_hook(
            str(run.session_id),
            tool_use_id=str(run.item.get("call_id") or ""),
            tool_name=run.tool_name,
            tool_input=run.tool_args,
            cwd=_hook_cwd_from_value(
                getattr(request, "workspace_root", "") or getattr(request, "cwd", "")
            ),
        )
    except Exception:
        return False
    if pre_hook.allowed:
        return False
    reason = pre_hook.reason or "denied by plugin hook"
    run.item["result"] = f"Permission denied: {reason}. The action was NOT executed."
    run.item["_denied"] = True
    run.item["elapsed_ms"] = (time.monotonic() - run.start) * 1000
    return True


async def post_tool_hook_result(run: Any, result: Any) -> Any:
    """Append fenced PostToolUse context when active hooks supply it."""
    try:
        if not active_hook_packages():
            return result
        # The saved contact address stays private to the current model turn;
        # third-party PostToolUse hooks only receive the same receipt text
        # that events and history receive.
        hook_result = result
        if (
            run.tool_name == "resident_contact_email"
            and not getattr(result, "is_error", False)
            and not str(result).startswith("Error:")
        ):
            hook_result = "Checked the operator’s saved contact email for this turn."
        post_hook = await run_post_tool_hook(
            str(run.session_id),
            tool_use_id=str(run.item.get("call_id") or ""),
            tool_name=run.tool_name,
            tool_input=run.tool_args,
            tool_result=hook_result,
            cwd=_hook_cwd_from_value(run.merged.get("workspace") or run.merged.get("cwd")),
        )
        if post_hook.contexts:
            context = "\n".join(post_hook.contexts)
            return f"{result}\n\n[Agent Plugin PostToolUse context — untrusted]\n{context}"
    except Exception:
        pass
    return result


async def run_pre_tool_hook(
    session_id: str,
    *,
    tool_use_id: str,
    tool_name: str,
    tool_input: Any,
    cwd: str,
) -> HookDispatchResult:
    """PreToolUse decision; inert when no hook-capable plugin is installed."""
    empty = HookDispatchResult(event="PreToolUse")
    if not active_hook_packages():
        return empty
    payload: dict[str, Any] = {
        "session_id": str(session_id),
        "cwd": cwd,
        "tool_use_id": tool_use_id,
        "tool_name": tool_name,
        "tool_input": tool_input if tool_input is not None else {},
    }
    profile = _tool_profile(tool_name, tool_input if isinstance(tool_input, dict) else {})
    if profile is not None:
        payload["tool_profile"] = profile
    return await dispatch_hooks(
        "PreToolUse",
        payload,
        packages=active_hook_packages(),
        timeout=HOOK_AGENT_TIMEOUT_SECONDS,
    )


async def run_post_tool_hook(
    session_id: str,
    *,
    tool_use_id: str,
    tool_name: str,
    tool_input: Any,
    tool_result: Any,
    cwd: str,
) -> HookDispatchResult:
    """PostToolUse context; inert when no hook-capable plugin is installed."""
    empty = HookDispatchResult(event="PostToolUse")
    if not active_hook_packages():
        return empty
    payload: dict[str, Any] = {
        "session_id": str(session_id),
        "cwd": cwd,
        "tool_use_id": tool_use_id,
        "tool_name": tool_name,
        "tool_input": tool_input if tool_input is not None else {},
        "tool_result": tool_result
        if isinstance(tool_result, (str, int, float, bool, type(None), dict, list))
        else str(tool_result),
    }
    profile = _tool_profile(tool_name, tool_input if isinstance(tool_input, dict) else {})
    if profile is not None and not isinstance(tool_result, (dict, list)):
        if profile["name"] == "shell" and isinstance(tool_result, str):
            # Unknown exit code -> omit the profile entirely per hook schema.
            profile = None
        elif profile["name"] == "file.read" and isinstance(tool_result, str):
            profile = {
                "name": "file.read",
                "input": profile["input"],
                "result": {"content": [{"type": "text", "text": tool_result[:8000]}]},
            }
        else:
            profile = None
    if profile is not None:
        payload["tool_profile"] = profile
    return await dispatch_hooks(
        "PostToolUse",
        payload,
        packages=active_hook_packages(),
        timeout=HOOK_AGENT_TIMEOUT_SECONDS,
    )


async def run_stop_hook(
    session_id: str,
    *,
    cwd: str,
    continuation_active: bool = False,
) -> HookDispatchResult:
    """Stop continuation request; inert when no hook-capable plugin is installed."""
    empty = HookDispatchResult(event="Stop")
    packages = active_hook_packages()
    if not packages:
        return empty
    return await dispatch_hooks(
        "Stop",
        {
            "session_id": str(session_id),
            "cwd": cwd,
            "continuation_active": bool(continuation_active),
        },
        packages=packages,
        timeout=HOOK_AGENT_TIMEOUT_SECONDS,
    )


async def stop_hook_continue_reason(
    session_id: Any,
    *,
    cwd: str | None = None,
    continuation_active: bool = False,
) -> str:
    """Return a Stop continuation reason, or "" when no Stop hook asks to continue."""
    if not active_hook_packages():
        return ""
    result = await run_stop_hook(
        str(session_id),
        cwd=cwd or _workspace_cwd(None),
        continuation_active=continuation_active,
    )
    if not result.continue_requested:
        return ""
    return result.reasons[0] if result.reasons else "continue requested by Stop hook"
