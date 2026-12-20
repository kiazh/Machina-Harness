"""Read and set non-secret harness configuration with validation.

Secrets never enter this surface: they live in ``.env`` and are managed by
``/keys`` or ``machina auth``. ``config_set`` is approval-gated because it can
persist a change to the user's config file.
"""

from __future__ import annotations

import difflib
import json
import os

from machina.tools.base import registry

#: Values longer than this are truncated in read output. The full value stays
#: in config; this keeps one tool response bounded.
_MAX_VALUE_TEXT = 300


def _bounded(value: object) -> object:
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    text = str(value)
    return text if len(text) <= _MAX_VALUE_TEXT else text[:_MAX_VALUE_TEXT] + "…"


def _unknown_key(key: str) -> Exception:
    from machina.core.config import DEFAULTS
    from machina.core.exceptions import ToolError

    suggestion = difflib.get_close_matches(key, sorted(DEFAULTS), n=3, cutoff=0.6)
    hint = f" Did you mean: {', '.join(suggestion)}?" if suggestion else ""
    return ToolError(f"Unknown config key {key!r}.{hint} Use config_get to list keys.")


@registry.register(
    name="config_get",
    description=(
        "Read harness configuration. With key, return that value (secrets report only "
        "whether they are set). With query, return matching key names; with neither, "
        "list every non-secret key name. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "key": {
                "type": "string",
                "description": "Exact config key, e.g. 'temperature' or 'provider'",
            },
            "query": {
                "type": "string",
                "description": "Substring filter for key names when key is omitted",
            },
        },
        "additionalProperties": False,
    },
)
async def config_get(key: str = "", query: str = "") -> str:
    from machina.core.config import DEFAULTS, SECRET_KEYS, config

    name = (key or "").strip().lower()
    if name:
        if name in SECRET_KEYS:
            return json.dumps(
                {"key": name, "secret": True, "set": bool(config.get(name))},
                ensure_ascii=False,
            )
        if name not in DEFAULTS:
            raise _unknown_key(name)
        return json.dumps(
            {
                "key": name,
                "value": _bounded(config.get(name)),
                "default": _bounded(DEFAULTS[name]),
                "secret": False,
            },
            ensure_ascii=False,
        )
    needle = (query or "").strip().lower()
    names = sorted(name for name in DEFAULTS if not needle or needle in name)
    return json.dumps({"keys": names}, ensure_ascii=False)


@registry.register(
    name="config_set",
    description=(
        "Set one non-secret harness setting with validation. Persist defaults true; "
        "the change is approval-gated. Secrets are refused: use /keys or `machina auth`. "
        "Read the current value with config_get first, and never guess a key."
    ),
    parameters={
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "Exact non-secret config key"},
            "value": {
                "type": "string",
                "description": "New value as text; booleans/numbers are coerced and validated",
            },
            "persist": {
                "type": "boolean",
                "default": True,
                "description": "Write to the config file; false keeps it in memory for this process",
            },
        },
        "required": ["key", "value"],
        "additionalProperties": False,
    },
    effects=("fs.write",),
)
async def config_set(key: str, value: str, persist: bool = True) -> str:
    from machina.core.config import DEFAULTS, SECRET_KEYS, config, validate_value
    from machina.core.exceptions import ToolError

    name = (key or "").strip().lower()
    if name in SECRET_KEYS:
        raise ToolError(
            f"{name!r} is a secret and never goes into config. Use /keys or `machina auth`."
        )
    if name not in DEFAULTS:
        raise _unknown_key(name)
    try:
        coerced = validate_value(name, value)
        config.set(name, value, persist=persist)
    except (TypeError, ValueError) as error:
        raise ToolError(str(error)) from None
    # model/provider are shadowed by their environment variables; keep the
    # effective value in sync exactly like the CLI's config-set.
    if persist and name in {"model", "provider"}:
        os.environ[f"MACHINA_{name.upper()}"] = str(coerced)
    return json.dumps(
        {
            "key": name,
            "value": _bounded(config.get(name)),
            "persisted": persist,
        },
        ensure_ascii=False,
    )


@registry.register(
    name="restart_runtime",
    description=(
        "Request a permissions-reviewed, loop-guarded in-place runtime restart. "
        "Use only when a change genuinely requires reloading process state. The "
        "operator approves it through the broker; the terminal UI restarts the "
        "gateway after the current turn and reconnects in place, preserving "
        "sessions, transcript, draft, and queued input. A cooldown and hourly "
        "limit prevent restart loops. Prefer /reload or config_set for ordinary "
        "config, skill, or MCP changes."
    ),
    parameters={
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "Short, human-readable reason the runtime must restart",
                "maxLength": 500,
            }
        },
        "required": ["reason"],
        "additionalProperties": False,
    },
    effects=("exec",),
)
async def restart_runtime(reason: str) -> str:
    """Queue a permissions-reviewed, loop-guarded in-terminal restart request."""
    from machina.core.exceptions import ToolError
    from machina.core.recovery import RestartRequestError, request_runtime_restart
    from machina.permissions.broker import get_current_turn
    from machina.resident.runtime import turn_gateway
    from machina.tools.agents import current_session_id

    gateway = turn_gateway.get()
    if gateway is None or not bool(getattr(gateway, "_local_only", False)):
        raise ToolError(
            "in-place restart is available only from the interactive terminal gateway; "
            "use /restart in the TUI or restart the service process"
        )
    session_id = current_session_id.get()
    if session_id is None:
        raise ToolError("restart_runtime requires an active gateway session")
    task = getattr(gateway, "_turns", {}).get(str(session_id))
    if task is None or task.done():
        raise ToolError(
            "on-demand restart is only available from a top-level interactive turn "
            "(not a delegated worker or background job)"
        )
    text = str(reason or "").strip()
    if not text:
        raise ToolError("reason is required for a runtime restart request")
    if len(text) > 500:
        raise ToolError("reason must be 500 characters or fewer")
    try:
        report = await request_runtime_restart(
            session_id=str(session_id),
            turn_id=get_current_turn(),
            reason=text,
        )
    except RestartRequestError as error:
        raise ToolError(str(error)) from None
    notify = getattr(gateway, "notify_runtime_restart_requested", None)
    if callable(notify):
        notify(report)
    return json.dumps(
        {
            "requested": True,
            "requestId": report.get("requestId"),
            "reason": report.get("reason"),
            "status": report.get("status", "pending"),
            "cooldownSeconds": report.get("cooldownSeconds"),
            "detail": (
                "The terminal UI will restart the gateway/runtime after this turn "
                "finishes and reconnect to the same session."
            ),
        },
        ensure_ascii=False,
    )
