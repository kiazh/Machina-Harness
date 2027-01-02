"""Cohesive guards for tool-batch completions.

Extracted from :mod:`machina.core.tool_batch` so the four-phase orchestrator
stays small. These helpers preserve the batch contract: every announced call
gets one typed result, observe-only tracing failures cannot drop a call, and
exceptional teardown is bounded and strongly referenced.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import nullcontext
from typing import Any

from machina.control_plane.hooks import emit_tool_hook
from machina.core.agent_support import tool_outcome as _tool_outcome
from machina.core.background_tasks import TURN_JOIN_TIMEOUT_SECONDS, await_joined
from machina.core.exceptions import DelegationAccountingError
from machina.core.metrics import metrics
from machina.core.models import StreamEvent
from machina.core.tool_events import approval_pause_events
from machina.core.tool_outcomes import mask_turn_contact, note_skill_read
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

__all__ = [
    "await_bounded_execution",
    "completion_events",
    "ensure_typed_result",
    "finalize_tool_item",
    "join_finish_batch",
    "normalize_completion_failure",
    "run_one_guarded",
    "save_tool_result",
]


def normalize_completion_failure(
    item: dict[str, Any],
    error: Exception,
    *,
    started: float | None = None,
    boundary: str = "agent.tool_completion",
    log_exception: bool = True,
) -> None:
    """Turn a wrapper/post-processing failure into one typed tool result."""
    tool_name = str(item.get("name") or "tool")
    if isinstance(error, asyncio.TimeoutError):
        detail = f"tool '{tool_name}' timed out"
    else:
        detail = str(error) or type(error).__name__
    item["result"] = f"Error: {detail}"
    item["_failed"] = True
    item["_completion_failed"] = True
    if "elapsed_ms" not in item:
        item["elapsed_ms"] = (
            max(0.0, (time.monotonic() - started) * 1000) if started is not None else 0.0
        )
    if log_exception:
        logger.exception("Tool completion failed for '%s'", tool_name)
    else:
        logger.warning("Tool returned no textual result for '%s'", tool_name)
    record_failure(boundary, error)


def ensure_typed_result(item: dict[str, Any], *, started: float | None = None) -> bool:
    """Normalize a missing/non-string result before Phase C emits it."""
    if isinstance(item.get("result"), str):
        return False
    tool_name = str(item.get("name") or "tool")
    normalize_completion_failure(
        item,
        TypeError(f"tool '{tool_name}' returned no textual result"),
        started=started,
        boundary="agent.tool_result_missing",
        log_exception=False,
    )
    return True


async def run_one_guarded(
    executor: Any,
    item: dict[str, Any],
    session_id: Any,
    slots: asyncio.Semaphore,
    s3trace: Any,
) -> dict[str, Any]:
    """Run one call under its slot, trace context, and typed-failure guard."""
    async with slots:
        started = time.monotonic()
        try:
            with s3trace.trace_tool_call(item) if s3trace else nullcontext() as _trace:
                await executor._run_one(item, session_id)
                # A missing/None result is a contract violation; normalize it
                # before the event and durable record, and only once.
                ensure_typed_result(item, started=started)
                if _trace is not None:
                    _trace.finish(_tool_outcome(item))
        except DelegationAccountingError:
            # Unknown child spend is fatal for the turn, not recoverable.
            raise
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            # P1-08: trace-context enter/finish and post-processing failures
            # must never drop a tool call.
            normalize_completion_failure(
                item,
                error if isinstance(error, Exception) else RuntimeError(str(error)),
                started=started,
            )
    return item


def completion_events(item: dict[str, Any], s3trace: Any) -> Iterator[StreamEvent]:
    """Shape one typed completion event plus any typed pause events."""
    tool_name = item["name"]
    result_str = item["result"]
    if item.get("_denied"):
        # Denied calls are emitted exactly once by Phase D in provider order
        # (with metrics and result hooks), including denials added mid-batch
        # by plugin PreToolUse hooks.
        return
    if not isinstance(result_str, str):
        # Defensive: normalization happens in run_one_guarded, but never let a
        # missing result crash Phase C or reach Phase D.
        ensure_typed_result(item)
        result_str = item["result"]
    if "elapsed_ms" in item:
        metrics.record_latency(f"tool.{tool_name}", item["elapsed_ms"])
        metrics.increment_counter(f"tool.{tool_name}.calls")
        if result_str.startswith("Error:"):
            metrics.record_error(f"tool.{tool_name}")
    yield StreamEvent(
        type="tool_result",
        tool_name=tool_name,
        tool_result=result_str,
        tool_call_id=item["call_id"],
        tool_outcome=_tool_outcome(item),
    )
    pauses = item.get("_needs_approvals") or [item.get("_needs_approval")]
    # AH-AUDIT-030: typed pause beside the result so consumers need not wait
    # for the terminal response to learn that a human card is pending.
    yield from approval_pause_events(
        pauses, tool_name=tool_name, call_id=item["call_id"], trace=s3trace
    )


async def join_finish_batch(
    tasks: list[asyncio.Task], finalize: Callable[[], Awaitable[None]]
) -> None:
    """Join an exceptional batch exit within a bounded, observed quarantine."""

    async def finish_batch() -> None:
        await asyncio.gather(*tasks, return_exceptions=True)
        await finalize()

    await await_joined(
        finish_batch(), timeout=TURN_JOIN_TIMEOUT_SECONDS, label="tool_batch.finish_batch"
    )


def save_tool_result(run: Any, completed: Any) -> None:
    """Save one raw tool result onto its mutable run state."""
    run.item["result"] = str(completed)
    returncode = getattr(completed, "returncode", None)
    if type(returncode) is int:
        run.item["returncode"] = returncode
    run.item["_failed"] = bool(getattr(completed, "is_error", False)) or str(completed).startswith(
        "Error:"
    )
    run.item["elapsed_ms"] = (time.monotonic() - run.start) * 1000
    run.item["_delegation_status"] = getattr(completed, "delegation_status", "")
    if getattr(completed, "outcome_unknown", False):
        run.item["_outcome_unknown"] = True
    from machina.tools.agents import DelegationToolResult

    if isinstance(completed, DelegationToolResult):
        run.item["_needs_approvals"] = completed.needs_approval
        run.item["_delegated_tokens"] = completed.tokens_used


def _consume_late_task(task: asyncio.Task[Any]) -> None:
    try:
        task.exception()
    except BaseException:
        pass


async def await_bounded_execution(
    execution: asyncio.Task[Any],
    *,
    timeout: float,
    cancel_join_timeout: float,
    tool_name: str,
) -> Any:
    """Await a tool execution via wait_for with a bounded cancellation join.

    Routing through ``asyncio.wait_for(execution, timeout)`` preserves the
    per-tool timeout contract observed by callers and time-compressed tests,
    while the outer ``asyncio.wait`` deadline prevents a tool that swallows
    ``CancelledError`` from defeating the timeout indefinitely.
    """

    async def _run_wait() -> Any:
        return await asyncio.wait_for(execution, timeout=timeout)

    wait_task = asyncio.create_task(_run_wait())
    try:
        done, _pending = await asyncio.wait({wait_task}, timeout=timeout + cancel_join_timeout)
        if wait_task not in done:
            execution.cancel()
            wait_task.cancel()
            if not execution.done():
                execution.add_done_callback(_consume_late_task)
            wait_task.add_done_callback(_consume_late_task)
            raise TimeoutError(f"tool '{tool_name}' timed out after {timeout:g}s")
        try:
            return wait_task.result()
        except TimeoutError as exc:
            raise TimeoutError(f"tool '{tool_name}' timed out after {timeout:g}s") from exc
    except asyncio.CancelledError:
        wait_task.cancel()
        wait_task.add_done_callback(_consume_late_task)
        raise


def finalize_tool_item(
    item: dict[str, Any],
    *,
    session_id: Any,
    tool_name: str,
    tool_args: dict[str, Any],
    result: Any,
    start: float,
) -> None:
    """Record completion flags, timing, masking, and tool.after hook."""
    item["_failed"] = bool(getattr(result, "is_error", False)) or str(result).startswith("Error:")
    if isinstance(_exit_code := getattr(result, "returncode", None), int):
        item["_exit_code"] = _exit_code
    note_skill_read(tool_name, result, tool_args, failed=item["_failed"])
    item["result"] = str(result)
    mask_turn_contact(item, tool_name)
    item["elapsed_ms"] = (time.monotonic() - start) * 1000
    emit_tool_hook(
        "tool.after",
        session_id,
        tool_name,
        result=item["result"],
        elapsed_ms=int(item["elapsed_ms"]),
    )
