"""Live ACP **client** orchestration for external agents (OpenCode, Claude
Code, Codex, Hermes, Antigravity, or fixture ACP servers).

Machina has always shipped an ACP *server* adapter (``machina acp``) so
editors can drive Machina.  This module adds the opposite direction: Machina
as an ACP client can discover installed external agents, spawn them over stdio
with fixed argv (never a shell), run the ACP initialize/new-session/prompt/
cancel lifecycle, stream session updates into bounded backpressure-aware
queues, and bridge the external agent's ``session/request_permission`` prompts
through Machina's durable approval store and policy.

**External authority separation (honest boundary).** An external ACP agent is
a separate process under its own runtime and credentials.  It runs with the
operator's OS privileges (or its own sandbox), and Machina cannot sandbox,
rewind, or prove the absence of side effects inside it.  Machina passes a
scrubbed environment (no Machina/provider secrets), never edits the other
harness's auth files, and treats every update as untrusted external content.
The permission bridge is a governed *control signal* plus durable audit record:
Machina decides whether to answer an offered ``allow`` option based on its
policy (read-only auto-allow when enabled; mutating/execute/network actions
create a digest-bound Machina approval row and wait for a human decision until
timeout).  A hostile agent can ignore the answer and act within its own
authority; users should run untrusted agents with their own sandbox.

Capabilities advertised to external agents are deliberately minimal: no
client filesystem, terminal, or elicitation capabilities, so tool execution
remains entirely on the external agent's side.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from acp import PROTOCOL_VERSION, RequestError, default_environment, spawn_agent_process
from acp.interfaces import Client
from acp.schema import (
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    Implementation,
    PermissionOption,
    RequestPermissionResponse,
    TextContentBlock,
)

from machina import __version__ as machina_version
from machina.core.config import config
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 20_000
MAX_UPDATE_CHARS = 16_000
MAX_EVENTS_RETAINED = 500
DEFAULT_UPDATE_QUEUE = 128
DEFAULT_CONNECT_TIMEOUT = 15.0
DEFAULT_INIT_TIMEOUT = 20.0
DEFAULT_PROMPT_TIMEOUT = 600.0
DEFAULT_CANCEL_GRACE = 2.0
DEFAULT_PERMISSION_TIMEOUT = 120.0
DEFAULT_TEARDOWN_TIMEOUT = 2.0
PERMISSION_POLL_SECONDS = 0.1
KNOWN_ACP_AGENTS = (
    ("machina", ("machina", "acp"), "machina"),
    ("opencode", ("opencode", "acp"), "opencode"),
    ("claude-code", ("claude-code-acp",), "anthropic"),
    ("codex", ("codex-acp",), "openai"),
    ("hermes", ("hermes", "acp"), "hermes"),
    ("antigravity", ("agy", "acp"), "google"),
)
_DENY_CATEGORIES = frozenset({"other"})
_SAFE_ENV_KEYS = (
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "TERM",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TEMP",
    "TMP",
)
_EXTERNAL_SECRET_MARKERS = (
    "API_KEY",
    "API_TOKEN",
    "ACCESS_TOKEN",
    "SECRET",
    "PASSWORD",
    "DATABASE_URL",
    "MACHINA_",
    "OPENAI_",
    "ANTHROPIC_",
    "OPENROUTER_",
    "GITHUB_TOKEN",
    "GH_TOKEN",
)


class AcpClientError(ValueError):
    """An ACP client operation was refused or failed."""

    def __init__(self, message: str, *, http_status: int = 400, code: str = "acp.error"):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


# ─── Pure kernels ───────────────────────────────────────────────────────────


def classify_acp_tool(kind: str | None, name: str | None = None, title: str | None = None) -> str:
    """Classify an external ACP tool request into a policy category."""
    normalized = str(kind or "").strip().lower()
    if normalized in ("read", "search"):
        return "read"
    if normalized in ("edit", "delete", "move"):
        return "write"
    if normalized == "execute":
        return "execute"
    if normalized == "fetch":
        return "network"
    if normalized in ("think", "switch_mode"):
        return "read"
    label = f"{name or ''} {title or ''}".lower()
    if any(
        token in label for token in ("read", "list", "search", "grep", "glob", "view", "inspect")
    ):
        return "read"
    if any(
        token in label for token in ("write", "edit", "patch", "delete", "remove", "move", "rename")
    ):
        return "write"
    if any(token in label for token in ("bash", "shell", "exec", "terminal", "command", "run")):
        return "execute"
    if any(token in label for token in ("fetch", "http", "web", "browser", "curl", "download")):
        return "network"
    return "other"


def permission_policy_action(mode: str, category: str, *, allow_read: bool = True) -> str:
    """Decide how the bridge answers a permission request: allow/ask/deny.

    ``mode=ask`` (default) auto-allows only read/search when ``allow_read``;
    every mutating, executing, network, or unknown action requires a durable
    human approval.  ``deny`` refuses everything; ``allow`` is an explicit
    opt-in that auto-allows (documented as reducing Machina's control value).
    """
    normalized = str(mode or "ask").lower()
    if normalized == "deny":
        return "deny"
    if normalized == "allow":
        return "allow"
    if normalized != "ask":
        normalized = "ask"
    if category == "read" and allow_read:
        return "allow"
    if category in _DENY_CATEGORIES:
        return "ask"
    return "ask"


def choose_permission_outcome(options: list[dict[str, str]], verdict: str) -> dict[str, str]:
    """Select an offered option for a verdict; returns ``{"kind": ...}``.

    Returns ``{"kind": "selected", "optionId": ...}`` when an option matches,
    or ``{"kind": "cancelled"}`` when the agent offered no acceptable option.
    """

    def find(kinds: tuple[str, ...]) -> str | None:
        for option in options:
            if option.get("kind") in kinds and option.get("optionId"):
                return str(option["optionId"])
        return None

    allow_once = find(("allow_once",))
    allow_always = find(("allow_always",))
    reject_any = find(("reject_once", "reject_always"))
    if verdict in ("approved", "allow", "allow_once"):
        if allow_once:
            return {"kind": "selected", "optionId": allow_once}
        if allow_always:
            return {"kind": "selected", "optionId": allow_always}
        return {"kind": "cancelled"}
    if verdict in ("approved_always", "allow_always", "session"):
        if allow_always:
            return {"kind": "selected", "optionId": allow_always}
        if allow_once:
            return {"kind": "selected", "optionId": allow_once}
        return {"kind": "cancelled"}
    if reject_any:
        return {"kind": "selected", "optionId": reject_any}
    return {"kind": "cancelled"}


def normalize_permission_options(options: Any) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for option in options or []:
        if isinstance(option, dict):
            option_id = str(option.get("optionId") or option.get("option_id") or "")
            kind = str(option.get("kind") or "")
            name = str(option.get("name") or "")
        else:
            option_id = str(
                getattr(option, "option_id", None) or getattr(option, "optionId", "") or ""
            )
            kind = str(getattr(option, "kind", "") or "")
            name = str(getattr(option, "name", "") or "")
        if option_id and len(option_id) <= 200:
            result.append({"optionId": option_id, "kind": kind[:32], "name": name[:120]})
    return result[:16]


def scrubbed_acp_env(
    base: dict[str, str] | None = None, extra: dict[str, str] | None = None
) -> dict[str, str]:
    """Minimal environment for external agents; never forwards Machina secrets."""
    source = os.environ if base is None else base
    env: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        if key in source and source[key]:
            env[key] = source[key]
    for key, value in (extra or {}).items():
        if not value or key in env:
            continue
        upper = key.upper()
        if any(marker in upper for marker in _EXTERNAL_SECRET_MARKERS):
            continue
        env[key] = value
    # Inherit ACP's platform defaults too (PATHEXT/SystemRoot on Windows).
    for key, value in default_environment().items():
        env.setdefault(key, value)
    return env


def validate_command(command: Any) -> list[str]:
    if (
        not isinstance(command, (list, tuple))
        or not command
        or len(command) > 64
        or any(not isinstance(part, str) or not part or len(part) > 1000 for part in command)
        or any("\x00" in part or "\n" in part for part in command)
    ):
        raise AcpClientError("command must be a non-empty argv list of strings")
    return [str(part) for part in command]


def _map_update_value(update: Any, spec_name: str) -> dict[str, Any]:
    """Map one ACP session update object/dict to a bounded client event."""
    if isinstance(update, dict):
        kind = str(update.get("sessionUpdate") or update.get("session_update") or "update")
        data = update
    else:
        kind = str(getattr(update, "session_update", None) or "update")
        data = {}
        for field_name in (
            "content",
            "tool_call_id",
            "title",
            "name",
            "kind",
            "status",
            "raw_input",
            "raw_output",
            "entries",
            "used",
            "size",
            "severity",
            "description",
        ):
            value = getattr(update, field_name, None)
            if value is not None:
                data[field_name] = value
    event: dict[str, Any] = {
        "type": "update",
        "sessionUpdate": kind[:64],
        "external": True,
        "untrusted": True,
        "source": spec_name,
    }
    if kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
        content = data.get("content")
        text = ""
        if isinstance(content, dict):
            text = str(content.get("text") or "")
        elif content is not None:
            text = str(getattr(content, "text", "") or "")
        event["type"] = "thought" if kind == "agent_thought_chunk" else "text"
        event["content"] = text[:MAX_UPDATE_CHARS]
        if len(text) > MAX_UPDATE_CHARS:
            event["truncated"] = True
    elif kind in ("tool_call", "tool_call_update"):
        event["type"] = "tool_call" if kind == "tool_call" else "tool_update"
        event["toolCallId"] = str(data.get("tool_call_id") or data.get("toolCallId") or "")[:200]
        event["title"] = str(data.get("title") or "")[:300]
        event["kind"] = str(data.get("kind") or "")[:32]
        event["toolStatus"] = str(data.get("status") or "")[:32]
        if data.get("name"):
            event["name"] = str(data.get("name"))[:120]
        raw_input = data.get("raw_input")
        if raw_input is not None:
            with contextlib.suppress(TypeError, ValueError):
                encoded = json.dumps(raw_input, default=str)
                event["rawInputPreview"] = encoded[:2000]
    elif kind in ("plan", "plan_update", "agent_plan_update"):
        event["type"] = "plan"
        entries = data.get("entries") if isinstance(data, dict) else None
        if isinstance(entries, list):
            event["entries"] = [
                {
                    "content": str(
                        (
                            entry.get("content")
                            if isinstance(entry, dict)
                            else getattr(entry, "content", "")
                        )
                        or ""
                    )[:500],
                    "status": str(
                        (
                            entry.get("status")
                            if isinstance(entry, dict)
                            else getattr(entry, "status", "")
                        )
                        or ""
                    )[:32],
                }
                for entry in entries[:50]
            ]
    elif kind in ("usage_update", "usage"):
        event["type"] = "usage"
        for key in ("used", "size"):
            value = data.get(key)
            if isinstance(value, int):
                event[key] = value
    elif kind in ("session_update_notice",):
        event["type"] = "notice"
        event["severity"] = str(data.get("severity") or "")[:16]
        event["description"] = str(data.get("description") or "")[:500]
    return event


class BoundedUpdateStream:
    """Bounded, drop-oldest async update queue with explicit loss accounting.

    ``push`` never awaits, so the ACP transport reader is never blocked by a
    slow consumer (no deadlock between session updates and the prompt
    response).  When full, the oldest queued update is dropped and counted;
    the final event discloses ``backpressureDropped``.
    """

    _SENTINEL = object()

    def __init__(self, maxsize: int = DEFAULT_UPDATE_QUEUE) -> None:
        self.maxsize = max(1, int(maxsize))
        self._queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=self.maxsize)
        self.dropped = 0
        self.pushed = 0
        self.closed = False

    def qsize(self) -> int:
        return self._queue.qsize()

    def push(self, item: Any) -> str:
        if self.closed:
            return "closed"
        self.pushed += 1
        if self._queue.full():
            try:
                self._queue.get_nowait()
                with contextlib.suppress(ValueError):
                    self._queue.task_done()
                self.dropped += 1
                outcome = "drop_oldest"
            except asyncio.QueueEmpty:  # pragma: no cover - defensive
                outcome = "append"
        else:
            outcome = "append"
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(item)
        return outcome

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        # Ensure the sentinel fits even when the queue is full.
        while self._queue.full():
            try:
                self._queue.get_nowait()
                with contextlib.suppress(ValueError):
                    self._queue.task_done()
                self.dropped += 1
            except asyncio.QueueEmpty:  # pragma: no cover
                break
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(self._SENTINEL)

    async def get(self) -> Any:
        item = await self._queue.get()
        with contextlib.suppress(ValueError):
            self._queue.task_done()
        if item is self._SENTINEL:
            raise StopAsyncIteration
        return item

    def __aiter__(self) -> BoundedUpdateStream:
        return self

    async def __anext__(self) -> Any:
        try:
            return await self.get()
        except StopAsyncIteration:
            raise StopAsyncIteration from None


# ─── Discovery ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AcpAgentSpec:
    name: str
    command: tuple[str, ...]
    vendor: str = "external"
    configured: bool = False
    description: str = ""


def configured_agent_specs(configured: Any = None) -> list[AcpAgentSpec]:
    raw = config.get("acp_agents") if configured is None else configured
    specs: list[AcpAgentSpec] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if (
            not name
            or name in seen
            or len(name) > 32
            or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for ch in name)
            or not name[0].isalnum()
        ):
            continue
        try:
            command = validate_command(item.get("command"))
        except AcpClientError:
            continue
        seen.add(name)
        specs.append(
            AcpAgentSpec(name=name, command=tuple(command), vendor="configured", configured=True)
        )
    return specs


def discover_acp_agents(
    *,
    configured: Any = None,
    which: Callable[[str], str | None] = shutil.which,
) -> list[dict[str, Any]]:
    """List configured and well-known ACP agents with local availability."""
    specs = configured_agent_specs(configured)
    names = {spec.name for spec in specs}
    for name, command, vendor in KNOWN_ACP_AGENTS:
        if name in names:
            continue
        specs.append(
            AcpAgentSpec(
                name=name,
                command=tuple(command),
                vendor=vendor,
                configured=False,
                description="Machina ACP server" if name == "machina" else "",
            )
        )
    result: list[dict[str, Any]] = []
    for spec in specs:
        executable = spec.command[0]
        found_path = (
            executable
            if os.path.isabs(executable) and os.path.exists(executable)
            else which(executable)
        )
        result.append(
            {
                "name": spec.name,
                "command": list(spec.command),
                "vendor": spec.vendor,
                "configured": spec.configured,
                "found": bool(found_path),
                "installedPath": found_path if found_path else None,
                "description": spec.description,
            }
        )
    return result


def resolve_agent_spec(
    name: str, *, which: Callable[[str], str | None] = shutil.which
) -> AcpAgentSpec:
    clean = str(name or "").strip().lower()
    if not clean or len(clean) > 48:
        raise AcpClientError("agent name is required", code="acp.agent_required")
    for spec in configured_agent_specs():
        if spec.name == clean:
            return spec
    for known_name, command, vendor in KNOWN_ACP_AGENTS:
        if known_name == clean:
            return AcpAgentSpec(name=known_name, command=tuple(command), vendor=vendor)
    raise AcpClientError("unknown ACP agent", http_status=404, code="acp.agent_unknown")


# ─── Permission bridge ──────────────────────────────────────────────────────


@dataclass
class AcpPermissionBridge:
    """Bridge ACP ``session.request_permission`` into Machina's approval store.

    ``handler`` (tests/embedding) may answer directly with a verdict string or
    boolean; otherwise the bridge creates a durable approval row when the DB is
    connected and polls it until an operator resolves it or ``timeout`` fires.
    Timeouts always cancel the pending approval row (no orphan cards).
    """

    mode: str = "ask"
    allow_read: bool = True
    timeout: float = DEFAULT_PERMISSION_TIMEOUT
    session_id: str | None = None
    turn_id: str = "acp-external"
    principal: str = "acp_client"
    cwd: str = ""
    handler: Callable[[dict[str, Any], Any, list[dict[str, str]]], Awaitable[Any] | Any] | None = (
        None
    )
    audit_hook: Callable[[str, dict[str, Any]], None] | None = None

    def _audit(self, action: str, **fields: Any) -> None:
        if self.audit_hook is not None:
            with contextlib.suppress(Exception):
                self.audit_hook(action, fields)
        with contextlib.suppress(Exception):
            from machina.core.provider import audit_log

            audit_log(action, **fields)

    def _describe(self, session_id: str, tool_call: Any) -> dict[str, Any]:
        if isinstance(tool_call, dict):
            tool_call_id = str(tool_call.get("toolCallId") or tool_call.get("tool_call_id") or "")
            title = str(tool_call.get("title") or "")
            name = str(tool_call.get("name") or tool_call.get("title") or "")
            kind = str(tool_call.get("kind") or "")
            raw_input = tool_call.get("rawInput") or tool_call.get("raw_input")
        else:
            tool_call_id = str(
                getattr(tool_call, "tool_call_id", None)
                or getattr(tool_call, "toolCallId", "")
                or ""
            )
            title = str(getattr(tool_call, "title", "") or "")
            name = str(getattr(tool_call, "name", "") or title)
            kind = str(getattr(tool_call, "kind", "") or "")
            raw_input = getattr(tool_call, "raw_input", None) or getattr(
                tool_call, "rawInput", None
            )
        category = classify_acp_tool(kind, name, title)
        try:
            raw_preview = json.dumps(raw_input, default=str)[:2000] if raw_input is not None else ""
        except (TypeError, ValueError):
            raw_preview = ""
        return {
            "sessionId": str(session_id)[:128],
            "toolCallId": tool_call_id[:200],
            "title": title[:300],
            "name": name[:160],
            "kind": kind[:32],
            "category": category,
            "rawInputPreview": raw_preview,
        }

    async def resolve(
        self, session_id: str, tool_call: Any, options: Any
    ) -> RequestPermissionResponse:
        normalized = normalize_permission_options(options)
        described = self._describe(session_id, tool_call)
        action = permission_policy_action(
            self.mode, described["category"], allow_read=self.allow_read
        )
        if action == "allow":
            choice = choose_permission_outcome(normalized, "approved")
            self._audit(
                "acp_client.permission_auto_allowed",
                agent_session=str(session_id)[:64],
                category=described["category"],
                tool=described["name"],
            )
            return _permission_response(choice)
        if action == "deny":
            choice = choose_permission_outcome(normalized, "denied")
            self._audit(
                "acp_client.permission_denied",
                agent_session=str(session_id)[:64],
                category=described["category"],
                reason="policy",
            )
            return _permission_response(choice)
        # ask: durable Machina approval row bound to this external action.
        from machina.permissions import store as permission_store
        from machina.permissions.policy import build_request

        request_id = uuid.uuid4().hex
        try:
            request = build_request(
                operation="acp.external.request",
                tool="acp_client",
                targets=[
                    f"{described['category']}:{described['name'] or described['title']}"[:300]
                ],
                cwd=self.cwd or os.getcwd(),
                workspace=self.cwd or os.getcwd(),
                agent_id="acp-client",
                session_id=str(self.session_id or ""),
                turn_id=str(self.turn_id or "acp-external")[:64],
                mode="ask",
                content=described["rawInputPreview"],
                capabilities=["acp_external_permission"],
            )
            request.request_id = request_id
            record = await permission_store.create_approval(request, self.principal)
        except Exception as error:
            record_failure("acp_client.permission_record", error)
            self._audit("acp_client.permission_error", error=type(error).__name__)
            return _permission_response(choose_permission_outcome(normalized, "denied"))
        verdict = "expired"
        try:
            if self.handler is not None:
                raw = self.handler(record, tool_call, normalized)
                if asyncio.iscoroutine(raw) or hasattr(raw, "__await__"):
                    raw = await asyncio.wait_for(raw, timeout=max(0.1, float(self.timeout)))
                verdict = _normalize_verdict(raw)
                if verdict in ("approved", "approved_always"):
                    current = await permission_store.get_approval(request_id)
                    if current is not None and current.get("status") == "pending":
                        await permission_store.resolve_decision(
                            request_id, "approved", principal=self.principal
                        )
                elif verdict in ("denied", "cancelled", "expired"):
                    current = await permission_store.get_approval(request_id)
                    if current is not None and current.get("status") == "pending":
                        await permission_store.resolve_decision(
                            request_id, verdict, principal=self.principal
                        )
            else:
                deadline = asyncio.get_running_loop().time() + max(0.05, float(self.timeout))
                while True:
                    current = await permission_store.get_approval(request_id)
                    if current is None:
                        verdict = "expired"
                        break
                    status = str(current.get("status") or "pending")
                    if status in ("approved", "denied", "cancelled", "expired"):
                        verdict = (
                            "approved_always"
                            if (
                                status == "approved"
                                and str(current.get("grant") or "") == "session"
                            )
                            else status
                        )
                        break
                    if status not in ("pending",):
                        verdict = "expired"
                        break
                    if asyncio.get_running_loop().time() >= deadline:
                        verdict = "expired"
                        break
                    await asyncio.sleep(PERMISSION_POLL_SECONDS)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    permission_store.resolve_decision(
                        request_id, "cancelled", principal=self.principal
                    )
                )
            raise
        except TimeoutError:
            verdict = "expired"
        except Exception as error:
            record_failure("acp_client.permission_wait", error)
            verdict = "cancelled"
        if verdict in ("expired", "cancelled"):
            with contextlib.suppress(Exception):
                current = await permission_store.get_approval(request_id)
                if current is not None and current.get("status") == "pending":
                    await permission_store.resolve_decision(
                        request_id, "cancelled", principal=self.principal
                    )
        self._audit(
            "acp_client.permission_decision",
            request_id=request_id,
            verdict=verdict,
            category=described["category"],
            tool=described["name"],
            agent_session=str(session_id)[:64],
            durable=bool(getattr(permission_store, "durable_available", lambda: True)()),
        )
        choice = choose_permission_outcome(normalized, verdict)
        return _permission_response(choice)


def _normalize_verdict(raw: Any) -> str:
    if raw is True:
        return "approved"
    if raw is False or raw is None:
        return "denied"
    text = str(raw).strip().lower()
    if text in ("approved", "allow", "allow_once", "allowonce", "yes", "true"):
        return "approved"
    if text in ("approved_always", "allow_always", "allowalways", "session"):
        return "approved_always"
    if text in ("cancelled", "canceled", "timeout"):
        return "cancelled"
    if text in ("expired",):
        return "expired"
    return "denied"


def _permission_response(choice: dict[str, str]) -> RequestPermissionResponse:
    if choice.get("kind") == "selected" and choice.get("optionId"):
        return RequestPermissionResponse(outcome=AllowedOutcome(optionId=str(choice["optionId"])))
    return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))


# ─── Live ACP client session ────────────────────────────────────────────────


@dataclass
class _ActivePrompt:
    session_id: str
    stream: BoundedUpdateStream
    task: asyncio.Task[Any] | None = None
    started: float = field(default_factory=time.monotonic)


class ExternalAcpSession(Client):
    """One live external ACP agent process driven as an ACP client."""

    def __init__(
        self,
        spec: AcpAgentSpec,
        *,
        cwd: str | Path,
        bridge: AcpPermissionBridge | None = None,
        update_queue_size: int = DEFAULT_UPDATE_QUEUE,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        init_timeout: float = DEFAULT_INIT_TIMEOUT,
        prompt_timeout: float = DEFAULT_PROMPT_TIMEOUT,
        cancel_grace: float = DEFAULT_CANCEL_GRACE,
        teardown_timeout: float = DEFAULT_TEARDOWN_TIMEOUT,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.spec = spec
        self.cwd = Path(str(cwd)).expanduser().resolve()
        if not self.cwd.is_dir():
            raise AcpClientError("cwd must be an existing directory", code="acp.invalid_cwd")
        self.bridge = bridge or AcpPermissionBridge(cwd=str(self.cwd))
        self.update_queue_size = max(1, min(int(update_queue_size), 4096))
        self.connect_timeout = connect_timeout
        self.init_timeout = init_timeout
        self.prompt_timeout = prompt_timeout
        self.cancel_grace = cancel_grace
        self.teardown_timeout = teardown_timeout
        self._which = which
        self.manager_id = ""
        self.acp_session_id = ""
        self._cm: Any | None = None
        self._conn: Any | None = None
        self._process: Any | None = None
        self._sessions: set[str] = set()
        self._active: dict[str, _ActivePrompt] = {}
        self._state = "new"
        self._lock = asyncio.Lock()
        self.init_response: Any | None = None
        self.pending_steer: str | None = None
        self.history: list[dict[str, Any]] = []
        self.prompt_state: dict[str, Any] = {
            "running": False,
            "sessionId": None,
            "startedAt": None,
            "finishedAt": None,
            "stopReason": None,
            "timedOut": False,
            "error": "",
            "backpressureDropped": 0,
            "text": "",
            "pendingSteer": False,
        }
        self.stats = {
            "updatesReceived": 0,
            "updatesDropped": 0,
            "permissionRequests": 0,
            "prompts": 0,
            "cancels": 0,
        }

    @property
    def state(self) -> str:
        return self._state

    @property
    def process_id(self) -> int | None:
        return getattr(self._process, "pid", None) if self._process is not None else None

    def process_alive(self) -> bool:
        if self._process is None:
            return False
        code = getattr(self._process, "returncode", None)
        return code is None

    def _resolve_command(self) -> list[str]:
        command = validate_command(list(self.spec.command))
        executable = command[0]
        if os.path.isabs(executable):
            if not os.path.exists(executable):
                raise AcpClientError(
                    "ACP agent executable is not installed",
                    http_status=404,
                    code="acp.agent_not_found",
                )
            return command
        resolved = self._which(executable)
        if not resolved:
            raise AcpClientError(
                f"ACP agent executable {executable!r} was not found on PATH",
                http_status=404,
                code="acp.agent_not_found",
            )
        return [resolved, *command[1:]]

    async def start(self) -> ExternalAcpSession:
        if self._state not in ("new", "closed"):
            raise AcpClientError(
                "session is already started", http_status=409, code="acp.already_started"
            )
        async with self._lock:
            if self._state not in ("new", "closed"):
                raise AcpClientError(
                    "session is already started", http_status=409, code="acp.already_started"
                )
            self._state = "starting"
            command = self._resolve_command()
            env = scrubbed_acp_env()
            try:
                self._cm = spawn_agent_process(
                    self,
                    command[0],
                    *command[1:],
                    env=env,
                    cwd=str(self.cwd),
                    transport_kwargs={
                        "stderr": subprocess.DEVNULL,
                        "shutdown_timeout": max(0.2, min(self.teardown_timeout, 10.0)),
                    },
                )
                try:
                    self._conn, self._process = await asyncio.wait_for(
                        self._cm.__aenter__(), timeout=max(0.5, self.connect_timeout)
                    )
                except TimeoutError:
                    raise AcpClientError(
                        "timed out spawning ACP agent process",
                        http_status=504,
                        code="acp.connect_timeout",
                    ) from None
                self._state = "connected"
                await self._initialize()
                self._state = "ready"
                return self
            except BaseException:
                self._state = "failed"
                await self._teardown()
                raise

    async def _initialize(self) -> None:
        if self._conn is None:
            raise AcpClientError("ACP connection is not established", code="acp.not_connected")
        capabilities = ClientCapabilities(
            fs={"readTextFile": False, "writeTextFile": False},
            terminal=False,
        )
        info = Implementation(name="machina", title="Machina", version=machina_version)
        try:
            response = await asyncio.wait_for(
                self._conn.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_capabilities=capabilities,
                    client_info=info,
                ),
                timeout=max(0.5, self.init_timeout),
            )
        except TimeoutError:
            raise AcpClientError(
                "ACP initialize timed out", http_status=504, code="acp.init_timeout"
            ) from None
        except RequestError as error:
            raise AcpClientError(
                f"ACP initialize rejected: {getattr(error, 'message', str(error))[:200]}",
                http_status=502,
                code="acp.init_failed",
            ) from None
        self.init_response = response

    async def new_session(
        self, cwd: str | Path | None = None, *, timeout: float | None = None
    ) -> str:
        if self._state != "ready" or self._conn is None:
            raise AcpClientError("ACP session is not ready", http_status=409, code="acp.not_ready")
        target = Path(str(cwd)).expanduser().resolve() if cwd is not None else self.cwd
        if not target.is_dir():
            raise AcpClientError("cwd must be an existing directory", code="acp.invalid_cwd")
        try:
            response = await asyncio.wait_for(
                self._conn.new_session(cwd=str(target), mcp_servers=[]),
                timeout=timeout if timeout is not None else self.init_timeout,
            )
        except TimeoutError:
            raise AcpClientError(
                "ACP new session timed out", http_status=504, code="acp.new_session_timeout"
            ) from None
        except RequestError as error:
            raise AcpClientError(
                f"ACP new session failed: {getattr(error, 'message', str(error))[:200]}",
                http_status=502,
                code="acp.new_session_failed",
            ) from None
        session_id = str(getattr(response, "session_id", None) or "")
        if not session_id:
            raise AcpClientError(
                "ACP agent returned no session id", http_status=502, code="acp.invalid_response"
            )
        self._sessions.add(session_id)
        return session_id

    async def load_session(self, session_id: str, *, cwd: str | Path | None = None) -> None:
        if self._state != "ready" or self._conn is None:
            raise AcpClientError("ACP session is not ready", http_status=409, code="acp.not_ready")
        target = Path(str(cwd)).expanduser().resolve() if cwd is not None else self.cwd
        try:
            await asyncio.wait_for(
                self._conn.load_session(
                    cwd=str(target), session_id=str(session_id), mcp_servers=[]
                ),
                timeout=self.init_timeout,
            )
        except TimeoutError:
            raise AcpClientError(
                "ACP load session timed out", http_status=504, code="acp.load_timeout"
            ) from None
        except RequestError as error:
            raise AcpClientError(
                f"ACP load session failed: {getattr(error, 'message', str(error))[:200]}",
                http_status=502,
                code="acp.load_failed",
            ) from None
        self._sessions.add(str(session_id))

    async def set_mode(self, session_id: str, mode_id: str) -> None:
        if self._state != "ready" or self._conn is None:
            raise AcpClientError("ACP session is not ready", http_status=409, code="acp.not_ready")
        try:
            await asyncio.wait_for(
                self._conn.set_session_mode(session_id=str(session_id), mode_id=str(mode_id)),
                timeout=self.init_timeout,
            )
        except RequestError as error:
            raise AcpClientError(
                f"ACP set mode failed: {getattr(error, 'message', str(error))[:200]}",
                http_status=502,
                code="acp.set_mode_failed",
            ) from None

    # ── Client callbacks (invoked by the ACP connection reader) ──────────
    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        del kwargs
        self.stats["updatesReceived"] += 1
        active = self._active.get(str(session_id))
        if active is None:
            return
        event = _map_update_value(update, self.spec.name)
        event["sessionId"] = str(session_id)
        before = active.stream.dropped
        active.stream.push(event)
        if active.stream.dropped != before:
            self.stats["updatesDropped"] += active.stream.dropped - before

    async def request_permission(
        self,
        session_id: str,
        tool_call: Any,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        del kwargs
        self.stats["permissionRequests"] += 1
        try:
            return await self.bridge.resolve(str(session_id), tool_call, options)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Fail closed: an internal bridge error never auto-allows.
            record_failure("acp_client.request_permission", error)
            return _permission_response(
                choose_permission_outcome(normalize_permission_options(options), "denied")
            )

    async def read_text_file(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RequestError(-32601, "Machina ACP client does not provide filesystem access")

    async def write_text_file(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RequestError(-32601, "Machina ACP client does not provide filesystem access")

    async def create_terminal(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RequestError(-32601, "Machina ACP client does not provide terminal access")

    async def _prompt_task(
        self,
        session_id: str,
        text: str,
        stream: BoundedUpdateStream,
        timeout: float,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "type": "done",
            "sessionId": session_id,
            "stopReason": "failed",
            "external": True,
            "untrusted": True,
            "timedOut": False,
            "backpressureDropped": 0,
        }
        assert self._conn is not None
        try:
            response = await asyncio.wait_for(
                self._conn.prompt(session_id, [TextContentBlock(text=text)]),
                timeout=max(0.05, float(timeout)),
            )
            result["stopReason"] = str(getattr(response, "stop_reason", None) or "end_turn")
        except TimeoutError:
            result["timedOut"] = True
            result["stopReason"] = "cancelled"
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    self._conn.cancel(session_id), timeout=max(0.2, min(self.cancel_grace, 2.0))
                )
            await asyncio.sleep(min(0.05, self.cancel_grace))
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._conn.cancel(session_id), timeout=1.0)
            result["stopReason"] = "cancelled"
            result["backpressureDropped"] = stream.dropped
            stream.push(result)
            stream.close()
            raise
        except RequestError as error:
            result["stopReason"] = "refusal"
            stream.push(
                {
                    "type": "error",
                    "error": f"ACP prompt failed: {getattr(error, 'message', str(error))[:300]}",
                    "external": True,
                    "untrusted": True,
                }
            )
        except Exception as error:
            result["stopReason"] = "failed"
            stream.push(
                {
                    "type": "error",
                    "error": f"ACP prompt failed: {type(error).__name__}",
                    "external": True,
                    "untrusted": True,
                }
            )
        finally:
            result["backpressureDropped"] = stream.dropped
            result["queuedAtClose"] = stream.qsize()
        stream.push(result)
        stream.close()
        if self._active.get(session_id) is not None and self._active[session_id].stream is stream:
            self._active.pop(session_id, None)
        return result

    async def prompt_stream(
        self,
        session_id: str,
        text: str,
        *,
        timeout: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield bounded update events for one prompt, ending with one ``done``."""
        if self._state != "ready" or self._conn is None:
            raise AcpClientError("ACP session is not ready", http_status=409, code="acp.not_ready")
        clean_text = str(text or "").strip()
        if not clean_text:
            raise AcpClientError("prompt text is required", code="acp.empty_prompt")
        if len(clean_text) > MAX_PROMPT_CHARS:
            raise AcpClientError("prompt text is too long", code="acp.prompt_too_long")
        if str(session_id) not in self._sessions:
            raise AcpClientError(
                "ACP session not found", http_status=404, code="acp.session_not_found"
            )
        if str(session_id) in self._active:
            raise AcpClientError(
                "an ACP prompt is already running for this session",
                http_status=409,
                code="acp.prompt_busy",
            )
        effective_timeout = float(timeout if timeout is not None else self.prompt_timeout)
        stream = BoundedUpdateStream(self.update_queue_size)
        active = _ActivePrompt(session_id=str(session_id), stream=stream)
        self._active[str(session_id)] = active
        self.stats["prompts"] += 1
        import time as _time

        self.prompt_state = {
            "running": True,
            "sessionId": str(session_id),
            "startedAt": _time.time(),
            "finishedAt": None,
            "stopReason": None,
            "timedOut": False,
            "error": "",
            "backpressureDropped": 0,
            "text": "",
            "pendingSteer": bool(self.pending_steer),
        }
        task = asyncio.create_task(
            self._prompt_task(str(session_id), clean_text, stream, effective_timeout),
            name=f"acp-prompt-{str(session_id)[:8]}",
        )
        active.task = task
        text_parts: list[str] = []
        try:
            async for event in stream:
                if event.get("type") != "done":
                    self.history.append(dict(event))
                    if len(self.history) > 200:
                        del self.history[:-200]
                if event.get("type") == "text":
                    text_parts.append(str(event.get("content") or ""))
                    self.prompt_state["text"] = "".join(text_parts)[:MAX_UPDATE_CHARS]
                elif event.get("type") == "done":
                    self.prompt_state["running"] = False
                    self.prompt_state["finishedAt"] = _time.time()
                    self.prompt_state["stopReason"] = str(event.get("stopReason") or "failed")
                    self.prompt_state["timedOut"] = bool(event.get("timedOut"))
                    self.prompt_state["backpressureDropped"] = int(
                        event.get("backpressureDropped") or stream.dropped or 0
                    )
                    self.history.append(dict(event))
                    if len(self.history) > 200:
                        del self.history[:-200]
                elif event.get("type") == "error":
                    self.prompt_state["error"] = str(event.get("error") or "prompt failed")[:300]
                yield event
        finally:
            if not task.done():
                # Consumer disconnected/cancelled: cancel the agent turn.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._conn.cancel(str(session_id)), timeout=1.0)
                task.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(
                        asyncio.gather(task, return_exceptions=True), timeout=2.0
                    )
            else:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.gather(task, return_exceptions=True)
            if self._active.get(str(session_id)) is active:
                self._active.pop(str(session_id), None)
            if self.prompt_state.get("running"):
                self.prompt_state["running"] = False
                self.prompt_state["finishedAt"] = _time.time()

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        timeout: float | None = None,
        max_events: int = MAX_EVENTS_RETAINED,
    ) -> dict[str, Any]:
        """Collect a bounded stream into one result (convenience for RPC)."""
        events: list[dict[str, Any]] = []
        text_parts: list[str] = []
        done: dict[str, Any] = {}
        truncated = False
        async for event in self.prompt_stream(session_id, text, timeout=timeout):
            if event.get("type") == "done":
                done = event
                continue
            if len(events) < max(1, int(max_events)):
                events.append(event)
            else:
                truncated = True
            if event.get("type") == "text":
                text_parts.append(str(event.get("content") or ""))
        return {
            "sessionId": str(session_id),
            "stopReason": str(done.get("stopReason") or "failed"),
            "timedOut": bool(done.get("timedOut")),
            "text": "".join(text_parts)[:MAX_UPDATE_CHARS],
            "events": events,
            "eventsTruncated": truncated,
            "backpressureDropped": int(done.get("backpressureDropped") or 0),
            "external": True,
            "untrusted": True,
            "source": self.spec.name,
        }

    async def cancel(self, session_id: str, *, grace: float | None = None) -> dict[str, Any]:
        """Send ACP ``session/cancel`` and wait briefly for the active prompt task."""
        return await self._cancel_impl(session_id, grace=grace)

    async def _cancel_impl(self, session_id: str, *, grace: float | None = None) -> dict[str, Any]:
        if self._state != "ready" or self._conn is None:
            raise AcpClientError("ACP session is not ready", http_status=409, code="acp.not_ready")
        self.stats["cancels"] += 1
        try:
            await asyncio.wait_for(
                self._conn.cancel(str(session_id)),
                timeout=max(0.2, min(2.0, grace or self.cancel_grace)),
            )
        except TimeoutError:
            raise AcpClientError(
                "ACP cancel timed out", http_status=504, code="acp.cancel_timeout"
            ) from None
        active = self._active.get(str(session_id))
        if active is not None and active.task is not None and not active.task.done():
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(
                    asyncio.gather(active.task, return_exceptions=True),
                    timeout=max(0.2, grace or self.cancel_grace),
                )
        return {"sessionId": str(session_id), "cancelled": True}

    def info(self) -> dict[str, Any]:
        info = self.init_response
        agent_info = getattr(info, "agent_info", None) if info is not None else None
        return {
            "id": self.manager_id,
            "agent": self.spec.name,
            "vendor": self.spec.vendor,
            "command": list(self.spec.command),
            "cwd": str(self.cwd),
            "state": self._state,
            "processId": self.process_id,
            "processAlive": self.process_alive(),
            "protocolVersion": getattr(info, "protocol_version", None)
            if info is not None
            else None,
            "agentInfo": {
                "name": getattr(agent_info, "name", None),
                "version": getattr(agent_info, "version", None),
            }
            if agent_info is not None
            else None,
            "acpSessionId": self.acp_session_id or None,
            "sessions": sorted(self._sessions),
            "activePrompt": sorted(self._active),
            "stats": dict(self.stats),
            "historyLength": len(self.history),
            "promptState": dict(self.prompt_state),
            "machinaSessionId": self.bridge.session_id,
            "turnId": self.bridge.turn_id,
            "permissionMode": self.bridge.mode,
            "externalAuthority": True,
        }

    async def _teardown(self) -> None:
        cm, self._cm = self._cm, None
        self._conn = None
        process, self._process = self._process, None
        for active in list(self._active.values()):
            active.stream.close()
            if active.task is not None and not active.task.done():
                active.task.cancel()
        if cm is not None:
            try:
                await asyncio.wait_for(
                    cm.__aexit__(None, None, None), timeout=max(0.5, self.teardown_timeout + 3.0)
                )
            except BaseException as error:
                record_failure("acp_client.teardown", error)
                if process is not None and getattr(process, "returncode", None) is None:
                    with contextlib.suppress(Exception):
                        if os.name != "nt" and getattr(process, "pid", None):
                            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        else:
                            process.kill()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(process.wait(), timeout=2.0)
        self._active.clear()

    async def close(self) -> dict[str, Any]:
        if self._state == "closed":
            return self.info()
        if self._conn is not None:
            for session_id in list(self._active):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._conn.cancel(session_id), timeout=0.5)
        self._state = "closed"
        await self._teardown()
        self._sessions.clear()
        return self.info()


# ─── Session manager (used by RPC/CLI) ──────────────────────────────────────


class AcpClientManager:
    """Registry of live external ACP sessions with bounded lifecycle controls."""

    MAX_SESSIONS = 8

    def __init__(self) -> None:
        self._sessions: dict[str, ExternalAcpSession] = {}
        self._prompt_tasks: dict[str, asyncio.Task[Any]] = {}

    async def connect(
        self,
        agent: str,
        *,
        cwd: str | Path,
        bridge: AcpPermissionBridge | None = None,
        prompt_timeout: float | None = None,
        queue_size: int = DEFAULT_UPDATE_QUEUE,
    ) -> dict[str, Any]:
        if len(self._sessions) >= self.MAX_SESSIONS:
            raise AcpClientError(
                "too many live ACP sessions; close one first",
                http_status=429,
                code="acp.too_many_sessions",
            )
        spec = resolve_agent_spec(agent)
        session_id = "acp_" + uuid.uuid4().hex[:16]
        resolved_cwd = Path(cwd).expanduser().resolve()
        active_bridge = bridge or AcpPermissionBridge(cwd=str(resolved_cwd))
        if not active_bridge.cwd:
            active_bridge.cwd = str(resolved_cwd)
        active_bridge.turn_id = f"acp:{session_id}"
        session = ExternalAcpSession(
            spec,
            cwd=resolved_cwd,
            bridge=active_bridge,
            update_queue_size=queue_size,
            prompt_timeout=prompt_timeout if prompt_timeout is not None else DEFAULT_PROMPT_TIMEOUT,
        )
        session.manager_id = session_id
        try:
            await session.start()
            acp_session_id = await session.new_session()
            session.acp_session_id = acp_session_id
        except BaseException:
            with contextlib.suppress(Exception):
                await session.close()
            raise
        self._sessions[session_id] = session
        return session.info()

    def list_sessions(self) -> list[dict[str, Any]]:
        return [{**session.info(), "id": key} for key, session in self._sessions.items()]

    def get(self, session_id: str) -> ExternalAcpSession:
        session = self._sessions.get(str(session_id))
        if session is None:
            raise AcpClientError(
                "ACP session not found", http_status=404, code="acp.session_not_found"
            )
        return session

    async def _target_session(self, session: ExternalAcpSession, acp_session_id: str | None) -> str:
        target = acp_session_id or (session._sessions and sorted(session._sessions)[0]) or ""
        if not target:
            target = await session.new_session()
        return target

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        acp_session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        session = self.get(session_id)
        target = await self._target_session(session, acp_session_id)
        return await session.prompt(target, text, timeout=timeout)

    async def start_prompt(
        self,
        session_id: str,
        text: str,
        *,
        acp_session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Start a background prompt; updates stream into bounded history."""
        session = self.get(session_id)
        target = await self._target_session(session, acp_session_id)
        if session.prompt_state.get("running"):
            raise AcpClientError(
                "an ACP prompt is already running for this session",
                http_status=409,
                code="acp.prompt_busy",
            )
        task_key = f"{session_id}:{target}"
        existing = self._prompt_tasks.get(task_key)
        if existing is not None and not existing.done():
            raise AcpClientError(
                "an ACP prompt is already running for this session",
                http_status=409,
                code="acp.prompt_busy",
            )

        async def runner() -> dict[str, Any]:
            next_text = text
            try:
                while True:
                    result = await session.prompt(target, next_text, timeout=timeout)
                    pending = session.pending_steer
                    session.pending_steer = None
                    session.prompt_state["pendingSteer"] = False
                    if not pending or session.state != "ready":
                        return result
                    next_text = pending
            except Exception as error:  # recorded on state for the panel
                session.prompt_state["running"] = False
                session.prompt_state["error"] = f"{type(error).__name__}: {error}"[:300]
                return {}

        task = asyncio.create_task(runner(), name=f"acp-bg-{session_id[-6:]}")
        self._prompt_tasks[task_key] = task
        task.add_done_callback(lambda _t: self._prompt_tasks.pop(task_key, None))
        return {
            "started": True,
            "sessionId": session_id,
            "acpSessionId": target,
            "external": True,
            "untrusted": True,
        }

    async def steer_prompt(
        self,
        session_id: str,
        text: str,
        *,
        acp_session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Prompt when idle or queue the text as a steer for the next turn boundary."""
        session = self.get(session_id)
        clean = str(text or "").strip()
        if not clean:
            raise AcpClientError("prompt text is required", code="acp.empty_prompt")
        if len(clean) > MAX_PROMPT_CHARS:
            raise AcpClientError("prompt text is too long", code="acp.prompt_too_long")
        target = await self._target_session(session, acp_session_id)
        task_key = f"{session_id}:{target}"
        existing = self._prompt_tasks.get(task_key)
        busy = bool(
            session.prompt_state.get("running") or (existing is not None and not existing.done())
        )
        if busy:
            session.pending_steer = clean
            session.prompt_state["pendingSteer"] = True
            return {
                "started": False,
                "queued": True,
                "sessionId": session_id,
                "acpSessionId": target,
                "external": True,
                "untrusted": True,
            }
        result = await self.start_prompt(session_id, clean, acp_session_id=target, timeout=timeout)
        return {**result, "queued": False}

    async def status(self, session_id: str) -> dict[str, Any]:
        """Live session info + streamed history/state + broker-bound approvals."""
        session = self.get(session_id)
        pending: list[dict[str, Any]] = []
        if session.bridge.session_id:
            try:
                from machina.permissions import store as permission_store
                from machina.protocol import approval_fields

                rows = await permission_store.list_pending(str(session.bridge.session_id))
                turn_id = str(session.bridge.turn_id or "")
                for row in rows[:20]:
                    if turn_id and str(row.get("turn_id") or "") != turn_id:
                        continue
                    request_id = str(row.get("request_id") or "")
                    raw = await permission_store.get_approval(request_id) if request_id else None
                    if raw is None:
                        continue
                    fields = approval_fields(raw)
                    pending.append(
                        {
                            **fields,
                            "requestId": request_id,
                            "sessionId": str(raw.get("session_id") or ""),
                            "turnId": str(raw.get("turn_id") or ""),
                            "digest": str(raw.get("digest") or ""),
                            "proposalComplete": bool(
                                raw.get("proposal_complete")
                                or (raw.get("proposal") or {}).get("tool")
                            ),
                            "agentId": str(raw.get("agent_id") or ""),
                            "principal": str(raw.get("principal") or ""),
                            "external": True,
                        }
                    )
            except Exception as error:
                record_failure("acp_client.pending_approvals", error)
        return {
            "session": session.info(),
            "promptState": dict(session.prompt_state),
            "history": list(session.history[-100:]),
            "pendingApprovals": pending[:20],
        }

    async def cancel(self, session_id: str, *, acp_session_id: str | None = None) -> dict[str, Any]:
        session = self.get(session_id)
        target = acp_session_id or (session._sessions and sorted(session._sessions)[0]) or ""
        if not target:
            raise AcpClientError(
                "ACP session has no agent session id", http_status=404, code="acp.session_not_found"
            )
        return await session.cancel(target)

    async def close(self, session_id: str) -> dict[str, Any]:
        session = self._sessions.pop(str(session_id), None)
        if session is None:
            raise AcpClientError(
                "ACP session not found", http_status=404, code="acp.session_not_found"
            )
        for key in [k for k in self._prompt_tasks if k.startswith(f"{session_id}:")]:
            task = self._prompt_tasks.pop(key, None)
            if task is not None and not task.done():
                task.cancel()
        return await session.close()

    async def close_all(self) -> int:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for task in list(self._prompt_tasks.values()):
            if not task.done():
                task.cancel()
        self._prompt_tasks.clear()
        for session in sessions:
            with contextlib.suppress(Exception):
                await session.close()
        return len(sessions)


acp_client_manager = AcpClientManager()
