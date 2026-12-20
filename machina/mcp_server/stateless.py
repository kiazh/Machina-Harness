"""Stateless MCP 2026-07-28 Tasks extension for the Machina stdio/HTTP shim.

Implements ``io.modelcontextprotocol/tasks`` per the 2026-07-28 extension
schema: flat ``resultType: "task"`` handles with camelCase task fields,
polling via ``tasks/get``, ``tasks/update`` input acknowledgement, and
cooperative ``tasks/cancel``. Tasks live in a bounded in-process registry (the
task id is the handle); no transport session or ``initialize`` handshake is
required. Legacy clients (2026-07-28 era absent) continue to call the same
tools synchronously with unchanged results.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CancelTaskRequestParams,
    GetTaskRequestParams,
    RequestParams,
)
from pydantic import ConfigDict, Field

from machina.connectors.stateless import (
    DEFAULT_TASK_POLL_INTERVAL_MS,
    MCP_PROTOCOL_VERSION,
    MODERN_PROTOCOL_VERSIONS,
    TASKS_EXTENSION_ID,
    task_poll_interval_ms,
    task_status_valid,
    task_transition_allowed,
    tasks_capability_declared,
)
from machina.memory.redaction import redact_secrets

MAX_TASKS = 128
DEFAULT_TASK_TTL_MS = 10 * 60 * 1000
TASK_CAPABLE_TOOLS = frozenset({"machina_chat", "machina_delegate", "machina_delegate_many"})
INVALID_PARAMS_CODE = -32602
INTERNAL_ERROR_CODE = -32603


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _now_ms() -> int:
    return int(time.monotonic() * 1000)


def _redact_message(value: Any, limit: int = 400) -> str:
    try:
        text = redact_secrets(str(value or "")).text
    except Exception:
        text = "[redaction unavailable]"
    return " ".join(text.split())[:limit]


class UpdateTaskRequestParams(RequestParams):
    """2026-07-28 ``tasks/update`` params (taskId + inputResponses)."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    task_id: str = Field(alias="taskId")
    input_responses: dict[str, Any] = Field(default_factory=dict, alias="inputResponses")


@dataclass
class TaskRecord:
    task_id: str
    status: str = "working"
    status_message: str = ""
    created_at: str = field(default_factory=_now_iso)
    last_updated_at: str = field(default_factory=_now_iso)
    created_ms: int = field(default_factory=_now_ms)
    ttl_ms: int = DEFAULT_TASK_TTL_MS
    poll_interval_ms: int = DEFAULT_TASK_POLL_INTERVAL_MS
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    input_requests: dict[str, Any] | None = None
    hook: asyncio.Task[Any] | None = field(default=None, repr=False)
    cancel_requested: bool = False

    def base_wire(self) -> dict[str, Any]:
        return {
            "taskId": self.task_id,
            "status": self.status,
            "statusMessage": self.status_message or None,
            "createdAt": self.created_at,
            "lastUpdatedAt": self.last_updated_at,
            "ttlMs": self.ttl_ms,
            "pollIntervalMs": self.poll_interval_ms,
        }


class TaskRegistry:
    """Bounded in-process task store with TTL pruning and immutable terminals."""

    def __init__(
        self,
        *,
        max_tasks: int = MAX_TASKS,
        ttl_ms: int = DEFAULT_TASK_TTL_MS,
        poll_interval_ms: int = DEFAULT_TASK_POLL_INTERVAL_MS,
    ) -> None:
        self.max_tasks = max(1, int(max_tasks))
        self.ttl_ms = max(1, int(ttl_ms))
        self.poll_interval_ms = task_poll_interval_ms(poll_interval_ms)
        self._tasks: dict[str, TaskRecord] = {}

    def _prune(self) -> None:
        now = _now_ms()
        expired = [
            task_id
            for task_id, record in self._tasks.items()
            if record.ttl_ms is not None and now - record.created_ms >= record.ttl_ms
        ]
        for task_id in expired:
            record = self._tasks.pop(task_id, None)
            if record is not None and record.hook is not None and not record.hook.done():
                record.hook.cancel()
        while len(self._tasks) >= self.max_tasks:
            oldest = min(self._tasks, key=lambda key: self._tasks[key].created_ms)
            record = self._tasks.pop(oldest, None)
            if record is not None and record.hook is not None and not record.hook.done():
                record.hook.cancel()

    def create(self, *, ttl_ms: int | None = None) -> TaskRecord:
        self._prune()
        task_id = "task_" + uuid.uuid4().hex
        record = TaskRecord(
            task_id=task_id,
            ttl_ms=max(1, int(ttl_ms)) if ttl_ms is not None else self.ttl_ms,
            poll_interval_ms=self.poll_interval_ms,
        )
        self._tasks[task_id] = record
        return record

    def get_record(self, task_id: str) -> TaskRecord | None:
        self._prune()
        return self._tasks.get(str(task_id or ""))

    def complete(self, task_id: str, call_result: dict[str, Any]) -> TaskRecord | None:
        record = self.get_record(task_id)
        if record is None:
            return None
        if task_transition_allowed(record.status, "completed"):
            record.status = "completed"
            record.status_message = ""
            record.result = call_result
            record.last_updated_at = _now_iso()
        return record

    def fail(self, task_id: str, *, code: int, message: str) -> TaskRecord | None:
        record = self.get_record(task_id)
        if record is None:
            return None
        if task_transition_allowed(record.status, "failed"):
            record.status = "failed"
            record.status_message = "task failed"
            record.error = {"code": int(code), "message": _redact_message(message)}
            record.last_updated_at = _now_iso()
        return record

    def cancel(self, task_id: str) -> TaskRecord | None:
        record = self.get_record(task_id)
        if record is None:
            return None
        if task_transition_allowed(record.status, "cancelled"):
            record.status = "cancelled"
            record.status_message = "cancelled by client"
            record.cancel_requested = True
            record.last_updated_at = _now_iso()
            if record.hook is not None and not record.hook.done():
                record.hook.cancel()
        return record

    def update(self, task_id: str, input_responses: Mapping[str, Any] | None = None) -> bool:
        """Acknowledge client input. Unknown/satisfied keys are ignored per spec."""
        record = self.get_record(task_id)
        if record is None:
            return False
        if record.status == "input_required" and isinstance(input_responses, Mapping):
            # No current tool requests input; accepted shapes are acknowledged.
            outstanding = set(record.input_requests or {})
            if not outstanding or outstanding.issubset(set(input_responses)):
                record.input_requests = None
                record.status = "working"
                record.last_updated_at = _now_iso()
        return True

    def wire_result(self, task_id: str) -> dict[str, Any] | None:
        record = self.get_record(task_id)
        if record is None:
            return None
        payload = {"resultType": "complete", **record.base_wire()}
        if record.status == "input_required" and record.input_requests:
            payload["inputRequests"] = record.input_requests
        if record.status == "completed" and record.result is not None:
            payload["result"] = record.result
        if record.status == "failed" and record.error is not None:
            payload["error"] = record.error
        return payload

    def reset_for_tests(self) -> None:
        for record in self._tasks.values():
            if record.hook is not None and not record.hook.done():
                record.hook.cancel()
        self._tasks.clear()


def _client_capability_map(ctx: Any) -> dict[str, Any] | None:
    session = getattr(ctx, "session", None)
    caps = getattr(session, "client_capabilities", None)
    if caps is None:
        return None
    if isinstance(caps, Mapping):
        return dict(caps)
    try:
        return caps.model_dump(by_alias=True, exclude_none=True)
    except Exception:
        return None


ToolRunner = Callable[[str, dict[str, Any]], Awaitable[str]]


class TasksExtension(Extension):
    """MCP Tasks extension (2026-07-28) for Machina's long-running tools."""

    identifier = TASKS_EXTENSION_ID

    def __init__(
        self,
        *,
        runner: ToolRunner | None = None,
        registry: TaskRegistry | None = None,
        task_tools: frozenset[str] = TASK_CAPABLE_TOOLS,
    ) -> None:
        self.runner = runner
        self.registry = registry or TaskRegistry()
        self.task_tools = task_tools

    def settings(self) -> dict[str, Any]:
        return {}

    def methods(self) -> list[MethodBinding]:
        async def _get(ctx: Any, params: GetTaskRequestParams) -> dict[str, Any]:
            result = self.registry.wire_result(params.task_id)
            if result is None:
                raise MCPError(code=INVALID_PARAMS_CODE, message="unknown task")
            return result

        async def _cancel(ctx: Any, params: CancelTaskRequestParams) -> dict[str, Any]:
            self.registry.cancel(params.task_id)
            # Spec: cooperative ack is an empty Result with resultType complete.
            return {"resultType": "complete"}

        async def _update(ctx: Any, params: UpdateTaskRequestParams) -> dict[str, Any]:
            self.registry.update(params.task_id, params.input_responses)
            return {"resultType": "complete"}

        return [
            MethodBinding(
                method="tasks/get",
                params_type=GetTaskRequestParams,
                handler=_get,
                protocol_versions=frozenset({MCP_PROTOCOL_VERSION}),
            ),
            MethodBinding(
                method="tasks/update",
                params_type=UpdateTaskRequestParams,
                handler=_update,
                protocol_versions=frozenset({MCP_PROTOCOL_VERSION}),
            ),
            MethodBinding(
                method="tasks/cancel",
                params_type=CancelTaskRequestParams,
                handler=_cancel,
                protocol_versions=frozenset({MCP_PROTOCOL_VERSION}),
            ),
        ]

    async def _run_task(self, record: TaskRecord, name: str, arguments: dict[str, Any]) -> None:
        assert self.runner is not None
        try:
            text = await self.runner(name, arguments)
            if record.cancel_requested:
                return
            if not isinstance(text, str):
                text = str(text)
            self.registry.complete(
                record.task_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                    "resultType": "complete",
                },
            )
        except asyncio.CancelledError:
            if not record.cancel_requested and self.registry.get_record(record.task_id) is not None:
                # Task cancelled by registry (TTL/purge/request) — preserve cancelled.
                record.status = "cancelled"
                record.status_message = "cancelled"
                record.last_updated_at = _now_iso()
            return
        except MCPError as exc:
            self.registry.fail(record.task_id, code=exc.code, message=str(exc))
        except Exception as exc:
            self.registry.fail(
                record.task_id,
                code=INTERNAL_ERROR_CODE,
                message=f"{type(exc).__name__}: {exc}",
            )

    async def intercept_tool_call(self, params: Any, ctx: Any, call_next: Any) -> Any:
        if (
            self.runner is None
            or getattr(params, "name", None) not in self.task_tools
            or getattr(ctx, "protocol_version", "") not in MODERN_PROTOCOL_VERSIONS
            or not tasks_capability_declared(_client_capability_map(ctx))
        ):
            return await call_next(ctx)
        arguments = getattr(params, "arguments", None) or {}
        if not isinstance(arguments, Mapping):
            return await call_next(ctx)
        ttl = getattr(getattr(params, "task", None), "ttl", None)
        record = self.registry.create(ttl_ms=ttl)
        record.status_message = "accepted"
        record.hook = asyncio.create_task(
            self._run_task(record, str(params.name), dict(arguments)),
            name=f"mcp-task:{record.task_id}",
        )
        with contextlib.suppress(Exception):
            record.last_updated_at = _now_iso()
        return {"resultType": "task", **record.base_wire()}


def task_status_snapshot(payload: Mapping[str, Any] | None) -> bool:
    """Test helper: flat task wire shape has a valid status and camelCase id."""
    return bool(
        isinstance(payload, Mapping)
        and task_status_valid(payload.get("status"))
        and isinstance(payload.get("taskId"), str)
    )
