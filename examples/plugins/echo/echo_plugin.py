#!/usr/bin/env python3
"""Minimal Machina plugin: line-delimited JSON-RPC over stdin/stdout.

The host sends initialize, tools/call, and shutdown. This plugin declares only
the `tools` capability in its manifest; it never receives Machina credentials
or environment secrets.
"""

from __future__ import annotations

import json
import sys

TOOLS = [
    {
        "name": "echo",
        "description": "Return the supplied text unchanged.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
    }
]


def send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def result(request_id: object, value: dict) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": value})


def error(request_id: object, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": message}})


def main() -> int:
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            result(request_id, {"tools": TOOLS, "capabilities": ["tools"]})
        elif method == "tools/call":
            if params.get("name") != "echo":
                error(request_id, f"unknown tool: {params.get('name')!r}")
                continue
            arguments = params.get("arguments") or {}
            result(request_id, {"content": str(arguments.get("text", ""))})
        elif method == "shutdown":
            return 0
        elif request_id is not None:
            error(request_id, f"unknown method: {method!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
