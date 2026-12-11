"""Stdio MCP fixture server (launched by Machina as a subprocess)."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

server = MCPServer(name="stdio-fixture")


@server.tool()
async def ping() -> str:
    """Health probe."""
    return "pong"


@server.tool()
async def upper(text: str) -> str:
    """Uppercase the input text."""
    return text.upper()


@server.tool()
async def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


if __name__ == "__main__":
    server.run(transport="stdio")
