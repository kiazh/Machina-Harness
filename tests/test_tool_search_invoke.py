"""Tool Search keeps deferred schemas out of the cached tool prefix."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

from machina.core.models import LLMResponse
from machina.core.tool_batch import ToolBatchExecutor
from machina.core.tool_projection import (
    active_tool_definitions,
    currently_visible_tool_names,
    deferred_tool_names,
    reset_dynamic_tool_state,
    set_dynamic_allowed_tools,
)
from machina.tools.base import registry
from machina.tools.tool_loader import tool_search


def _executor(allowed_tools: list[str] | None = None) -> ToolBatchExecutor:
    return ToolBatchExecutor(SimpleNamespace(agent_id="test-agent", allowed_tools=allowed_tools))


def test_tool_search_returns_schema_without_widening_the_surface() -> None:
    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(None)
    before = {tool.name for tool in active_tool_definitions(registry.get_tool_definitions())}
    result = tool_search("browser page", limit=5)
    assert "web_browse" in result
    assert "arguments:" in result
    assert "web_browse" in deferred_tool_names()
    after = {tool.name for tool in active_tool_definitions(registry.get_tool_definitions())}
    assert after == before
    assert "web_browse" not in currently_visible_tool_names(set(registry.visible_tools))


def test_tool_invoke_expands_to_a_searched_tool() -> None:
    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(None)
    tool_search("browser page", limit=5)
    response = LLMResponse(
        content="",
        model="test",
        tool_calls=[
            {
                "id": "call-1",
                "function": {
                    "name": "tool_invoke",
                    "arguments": json.dumps(
                        {"name": "web_browse", "arguments": {"url": "https://example.com"}}
                    ),
                },
            }
        ],
    )
    planned = _executor()._plan_batch(response, uuid.uuid4(), {"tool_invoke", "tool_search"})
    assert len(planned) == 1
    assert planned[0]["name"] == "web_browse"
    assert planned[0]["args"] == {"url": "https://example.com"}
    assert planned[0]["result"] is None


def test_tool_invoke_requires_prior_search() -> None:
    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(None)
    response = LLMResponse(
        content="",
        model="test",
        tool_calls=[
            {
                "id": "call-1",
                "function": {
                    "name": "tool_invoke",
                    "arguments": json.dumps({"name": "web_browse", "arguments": {}}),
                },
            }
        ],
    )
    planned = _executor()._plan_batch(response, uuid.uuid4(), {"tool_invoke", "tool_search"})
    assert planned[0]["name"] is None
    assert "tool_search" in planned[0]["result"]


def test_tool_search_respects_agent_allowlist() -> None:
    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(["read_file"])
    result = tool_search("browser page", limit=5)
    assert "Not available to this agent" in result
    assert "web_browse" not in deferred_tool_names()


def test_tool_search_marks_already_visible_core_tools_as_direct_calls() -> None:
    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(None)
    result = tool_search("terminal shell execute command", limit=5)
    assert "Already available; call directly" in result
    assert "terminal" in result.splitlines()[0]
    assert "tool_invoke" not in result
    assert "terminal" not in deferred_tool_names()
