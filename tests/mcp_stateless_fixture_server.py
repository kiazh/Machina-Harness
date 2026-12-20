"""Reference MCP 2026-07-28 fixture server (stdio + Streamable HTTP).

Run directly for stdio::

    python tests/mcp_stateless_fixture_server.py stdio

or start its ASGI app via the test helpers. Exposes normal tools, an MRTR
tool (returns InputRequiredResult once), a cancellable slow tool, and task
tools wired to Machina's TasksExtension. Nothing here touches the network
beyond loopback when HTTP is explicitly started.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import InputRequiredResult, ListRootsRequest

from machina.mcp_server.stateless import TasksExtension

_NEEDS_INPUT_CALLS = {"count": 0}
_TASK_RUNNER_CALLS = {"count": 0}


async def _task_runner(name: str, arguments: dict[str, Any]) -> str:
    _TASK_RUNNER_CALLS["count"] += 1
    if name == "cancel_task":
        await asyncio.sleep(10)
    else:
        await asyncio.sleep(0.15)
    return f"task-complete:{name}"


def build_fixture_server() -> MCPServer:
    server = MCPServer(
        name="stateless-fixture",
        version="1.26.7",
        instructions="Reference fixture for stateless MCP conformance tests.",
        extensions=[
            TasksExtension(
                runner=_task_runner,
                task_tools=frozenset({"slow_task", "cancel_task"}),
            )
        ],
    )

    @server.tool()
    async def ping() -> str:
        """Health probe."""
        return "pong"

    @server.tool()
    async def echo(text: str) -> str:
        """Echo text back."""
        return text

    @server.tool()
    async def big_text(size: int = 1000) -> str:
        """Return bounded text."""
        return "x" * max(0, min(int(size), 20000))

    @server.tool()
    async def slow(seconds: float = 5.0) -> str:
        """Sleep then return; used for cancellation tests."""
        await asyncio.sleep(max(0.0, min(float(seconds), 30.0)))
        return "slow-done"

    @server.tool()
    async def needs_input(ctx: Context) -> str | InputRequiredResult:
        """First call requests roots via MRTR; retry returns a final answer."""
        _NEEDS_INPUT_CALLS["count"] += 1
        if _NEEDS_INPUT_CALLS["count"] == 1:
            return InputRequiredResult(
                input_requests={"confirm": ListRootsRequest()},
                request_state="needs-input-state",
            )
        return "confirmed"

    @server.tool()
    async def slow_task() -> str:
        """Synchronous result unless the client advertises Tasks."""
        return "sync-slow-task"

    @server.tool()
    async def cancel_task() -> str:
        """Long task used to exercise cooperative cancellation."""
        return "sync-cancel-task"

    return server


def reset_fixture_state() -> None:
    _NEEDS_INPUT_CALLS["count"] = 0
    _TASK_RUNNER_CALLS["count"] = 0


def fixture_http_app():
    return build_fixture_server().streamable_http_app()


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    transport = args[0] if args else "stdio"
    if transport == "stdio":
        build_fixture_server().run(transport="stdio")
        return
    if transport == "streamable-http":
        import uvicorn

        port = int(args[1]) if len(args) > 1 else 8777
        uvicorn.run(fixture_http_app(), host="127.0.0.1", port=port, log_level="warning")
        return
    raise SystemExit(f"unknown transport: {transport}")


if __name__ == "__main__":
    main()
