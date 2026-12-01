"""Regression coverage for tool-batch completion vs. recording order.

Phase C yields completions as they finish; Phase D must still record actions,
chunks, and provider replies in the original tool-call order. The regression
below makes the later provider call finish first and pins that distinction: a
recorder that followed completion order would produce ``second, first``.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from machina.core import tool_batch as batch_module
from machina.core.models import LLMResponse
from machina.core.prompt import append_tool_messages
from machina.core.tool_results import ToolResultRecorder


class _Host:
    """Minimal host wired to the real recorder; pending_chunks avoids DB IO."""

    def __init__(self, allowed_tools: list[str] | None = None) -> None:
        self.agent_id = "harness"
        self.allowed_tools = allowed_tools
        self.delegated = False
        self.dynamic_tools = False
        self.recorder = ToolResultRecorder(self)
        self.appended: list[tuple[str, str]] = []

    def _append_tool_messages(self, messages, response, tc, content) -> None:
        self.appended.append((str(tc.get("id", "")), content))
        append_tool_messages(messages, response, tc, content)

    async def _ensure_artifact_view(self, item, session_id):
        return await self.recorder.ensure_artifact_view(item, session_id)

    async def _record_tool_action(self, item, session_id, pending_chunks, tool_calls_made):
        await self.recorder.record_action(item, session_id, pending_chunks, tool_calls_made)

    async def _retire_tool_approval(self, item, outcome):
        await self.recorder.retire_approval(item, outcome)

    async def _finalize_completed_tools(
        self, pending, session_id, pending_chunks=None, tool_calls_made=None
    ):
        await self.recorder.finalize_completed(
            pending, session_id, pending_chunks, tool_calls_made or []
        )

    def _tool_entry(self, item):
        return self.recorder.tool_entry(item)


def _call(name: str, arguments: str, call_id: str) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


async def _run(host, response):
    session_id = uuid.uuid4()
    messages: list[dict] = []
    made: list[dict] = []
    pending: list[dict] = []
    events = [
        event
        async for event in batch_module.ToolBatchExecutor(host).execute_stream(
            response, messages, made, session_id, pending
        )
    ]
    return events, messages, made, pending


@pytest.mark.asyncio
async def test_recording_follows_provider_order_when_completions_reverse(monkeypatch):
    all_started = asyncio.Barrier(2)
    second_done = asyncio.Event()

    async def execute(_name, **args):
        path = args["path"]
        await all_started.wait()
        if path == "first":
            # Provider call #1 outlives provider call #2.
            await second_done.wait()
        else:
            second_done.set()
        return f"read {path}"

    monkeypatch.setattr(batch_module.registry, "execute", AsyncMock(side_effect=execute))
    host = _Host()
    response = LLMResponse(
        model="fixture",
        content="",
        tool_calls=[
            _call("read_file", '{"path":"first"}', "first"),
            _call("read_file", '{"path":"second"}', "second"),
        ],
    )

    events, messages, made, pending = await _run(host, response)

    completions = [event.tool_call_id for event in events if event.type == "tool_result"]
    assert completions == ["second", "first"], "completions should arrive as-ready"

    # If Phase D recorded in completion order these would be second, first.
    assert [entry["args"]["path"] for entry in made] == ["first", "second"]
    assert [chunk["payload"]["args"]["path"] for chunk in pending] == ["first", "second"]
    assert [call_id for call_id, _ in host.appended] == ["first", "second"]
    tool_replies = [message for message in messages if message["role"] == "tool"]
    assert [message["tool_call_id"] for message in tool_replies] == ["first", "second"]
