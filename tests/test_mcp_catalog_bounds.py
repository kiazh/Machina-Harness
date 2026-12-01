"""Catalog bounds must not make an otherwise usable MCP server undiscoverable."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from machina.connectors.mcp_client import MCPConnection
from machina.connectors.models import ConnectorConfig


def _tool(name: str, schema: dict) -> SimpleNamespace:
    return SimpleNamespace(name=name, input_schema=schema, description=f"{name} tool")


class _Session:
    def __init__(self, tools: list[SimpleNamespace]) -> None:
        self._tools = tools

    async def list_tools(self, params=None):
        return SimpleNamespace(tools=self._tools, next_cursor=None)


@pytest.mark.asyncio
async def test_oversized_tool_is_omitted_instead_of_failing_the_server() -> None:
    huge = {
        "type": "object",
        "properties": {
            f"field_{index}": {"type": "string", "description": "x" * 100} for index in range(1000)
        },
    }
    small = {
        "type": "object",
        "properties": {"base_id": {"type": "string"}},
        "required": ["base_id"],
    }
    config = ConnectorConfig(
        id="demo",
        display_name="Demo",
        kind="mcp",
        transport="streamable_http",
        endpoint="https://example.com/mcp",
        trust="trusted_read",
    )
    connection = MCPConnection(config)
    connection._session = _Session([_tool("huge", huge), _tool("small", small)])

    tools, truncated = await connection.list_tools()

    assert [tool.remote_name for tool in tools] == ["small"]
    assert truncated is True
