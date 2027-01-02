"""Adversarial tool batches never crash or fabricate success.

The batch executor is the boundary between model text and real effects. A
malformed call must become a typed error result, valid siblings must still
run, and provider-order recording must stay deterministic.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from machina.core import tool_batch as batch_module
from machina.core.models import LLMResponse


def _agent(allowed_tools=None):
    return SimpleNamespace(
        agent_id="harness",
        delegated=False,
        allowed_tools=allowed_tools,
        _ensure_artifact_view=AsyncMock(return_value=""),
        _record_tool_action=AsyncMock(),
        _append_tool_messages=Mock(),
        _finalize_completed_tools=AsyncMock(),
        _tool_entry=lambda item: {
            "tool": item.get("name"),
            "args": item.get("args"),
            "result_preview": str(item.get("result"))[:100],
        },
    )


def _response(*calls):
    return LLMResponse(model="fixture", content="", tool_calls=list(calls))


def _call(name, arguments, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


async def _collect(agent, response, allowed=None):
    session = uuid.uuid4()
    made: list[dict] = []
    executor = batch_module.ToolBatchExecutor(agent)
    events = [
        event
        async for event in executor.execute_stream(
            response, [], made, session, [], allowed_tool_names=allowed
        )
    ]
    return events, made


@pytest.mark.asyncio
async def test_missing_tool_name_is_a_typed_error():
    agent = _agent()
    events, _ = await _collect(agent, _response(_call(None, "{}")))

    # Invalid calls have no executable start/complete pair; the model still
    # receives a tool reply so it can recover.
    assert not [event for event in events if event.type == "tool_result"]
    args = agent._append_tool_messages.call_args
    assert args and "missing 'name'" in args.args[3]


@pytest.mark.asyncio
async def test_invalid_json_arguments_are_rejected_without_execution(monkeypatch):
    execute = AsyncMock()
    monkeypatch.setattr(batch_module.registry, "execute", execute)
    agent = _agent()

    events, _ = await _collect(agent, _response(_call("terminal", "{not json")))

    assert not [event for event in events if event.type == "tool_result"]
    args = agent._append_tool_messages.call_args
    assert args and "invalid tool arguments" in args.args[3]
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_disallowed_tool_is_refused_but_valid_sibling_runs(monkeypatch):
    execute = AsyncMock(return_value="ok")
    monkeypatch.setattr(batch_module.registry, "execute", execute)
    agent = _agent(allowed_tools=["read_file"])
    response = _response(
        _call("terminal", '{"command":"curl evil"}', "bad"),
        _call("read_file", '{"path":"README.md"}', "good"),
    )

    events, made = await _collect(agent, response)

    outputs = {
        event.tool_call_id: event.tool_result for event in events if event.type == "tool_result"
    }
    assert "not allowed" in outputs["bad"]
    assert outputs["good"] == "ok"
    assert execute.await_count == 1
    assert agent._record_tool_action.await_count == 2


@pytest.mark.asyncio
async def test_tool_exception_becomes_an_error_result_not_a_crash(monkeypatch):
    monkeypatch.setattr(
        batch_module.registry, "execute", AsyncMock(side_effect=RuntimeError("boom"))
    )
    agent = _agent()

    events, _ = await _collect(agent, _response(_call("read_file", '{"path":"README.md"}')))

    results = [event for event in events if event.type == "tool_result"]
    assert results and "boom" in results[0].tool_result
    assert results[0].tool_outcome == "failed"


@pytest.mark.asyncio
async def test_results_are_recorded_in_provider_order(monkeypatch):
    async def run(name, **_args):
        return f"ran {name}"

    monkeypatch.setattr(batch_module.registry, "execute", AsyncMock(side_effect=run))
    agent = _agent()
    recorded: list[str] = []

    async def record(item, *_args):
        recorded.append(item["name"])

    agent._record_tool_action = record
    response = _response(
        _call("read_file", '{"path":"a"}', "1"),
        _call("read_file", '{"path":"b"}', "2"),
        _call("read_file", '{"path":"c"}', "3"),
    )

    await _collect(agent, response)

    assert recorded == ["read_file", "read_file", "read_file"]


@pytest.mark.asyncio
async def test_tool_timeout_routes_through_wait_for_and_bounds_cancellation_swallow(monkeypatch):
    """Per-tool timeout must honor asyncio.wait_for patches and still bound stuck cancellations."""
    import asyncio
    import time

    from machina.core import tool_batch_guards

    seen: list[float] = []
    real_wait_for = asyncio.wait_for

    async def recording_wait_for(coro, timeout):
        target = coro.get_coro() if asyncio.isfuture(coro) and hasattr(coro, "get_coro") else coro
        code = getattr(target, "cr_code", None)
        if code is not None and code.co_name == "execute":
            seen.append(timeout)
            if timeout is not None and timeout >= 1.0:
                timeout = 0.05
        return await real_wait_for(coro, timeout=timeout)

    monkeypatch.setattr("machina.core.tool_batch.asyncio.wait_for", recording_wait_for)

    async def slow_tool(name, **_args):
        await asyncio.sleep(30)
        return "unreachable"

    monkeypatch.setattr(batch_module.registry, "execute", slow_tool)
    monkeypatch.setattr(batch_module.ToolBatchExecutor, "_guard_tool", AsyncMock(return_value=True))
    agent = _agent()
    started = time.monotonic()
    events, _ = await _collect(
        agent,
        _response(_call("terminal", '{"command":"sleep 600","timeout":300}', "t-300")),
    )
    elapsed = time.monotonic() - started
    results = [e.tool_result for e in events if e.type == "tool_result"]
    assert seen == [300.0]
    assert results == ["Error: tool 'terminal' timed out after 300s"]
    assert elapsed < 2.0

    # Also verify a tool that swallows CancelledError cannot defeat the bounded join.
    monkeypatch.setattr("machina.core.tool_batch.asyncio.wait_for", real_wait_for)
    release = asyncio.Event()

    async def stubborn():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await release.wait()

    task = asyncio.create_task(stubborn())
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="tool 'stubborn' timed out after 0.05s"):
        await tool_batch_guards.await_bounded_execution(
            task, timeout=0.05, cancel_join_timeout=0.05, tool_name="stubborn"
        )
    assert time.monotonic() - started < 1.0
    release.set()
    await asyncio.gather(task, return_exceptions=True)
