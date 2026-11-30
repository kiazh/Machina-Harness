"""Research tools are deep enough to reach a real comparison."""

from __future__ import annotations

import inspect

from machina.tools.base import registry
from machina.tools.web_research import web_research


def _tool(name: str):
    return next(tool for tool in registry.get_tool_definitions() if tool.name == name)


def test_web_research_indexes_up_to_eight_pages_and_defaults_to_five() -> None:
    limit = _tool("web_research").parameters["properties"]["limit"]
    assert limit["maximum"] == 8
    assert limit["default"] == 5
    assert inspect.signature(web_research).parameters["limit"].default == 5
    description = _tool("web_research").description
    assert "eight pages" in description
    assert "static HTTP" in description
    assert "web_browse" in description


def test_web_search_returns_up_to_twenty_leads() -> None:
    limit = _tool("web_search").parameters["properties"]["limit"]
    assert limit["maximum"] == 20
    assert limit["default"] == 5
    description = _tool("web_search").description
    assert "leads, not evidence" in description
    assert "open the actual pages" in description
