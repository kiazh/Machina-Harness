"""Small stdlib-only SDK for out-of-process Machina plugins.

A Python plugin imports ``Plugin`` and declares tools; the host owns the
JSON-RPC transport, capability checks, environment scrubbing, and approval
boundary. This module deliberately imports nothing from ``machina.core`` so a
plugin process stays lightweight and independent of the database.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any


class PluginError(ValueError):
    """A plugin declaration is malformed."""


class Plugin:
    """Line-delimited JSON-RPC plugin loop with declared tools."""

    def __init__(self) -> None:
        self._tools: dict[str, dict[str, Any]] = {}

    def tool(
        self,
        name: str,
        description: str = "",
        schema: Mapping[str, Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register one tool; the handler returns text or ``{content,isError}``."""
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise PluginError(
                "tool name must start with a lowercase letter and use only a-z, 0-9, or _"
            )

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            if name in self._tools:
                raise PluginError(f"duplicate tool: {name}")
            self._tools[name] = {
                "name": name,
                "description": description,
                "inputSchema": dict(schema or {"type": "object"}),
                "handler": func,
            }
            return func

        return decorator

    def _tool_list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool["name"],
                "description": tool["description"],
                "inputSchema": tool["inputSchema"],
            }
            for tool in self._tools.values()
        ]

    def _send(self, payload: Mapping[str, Any]) -> None:
        sys.stdout.write(json.dumps(dict(payload), ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def _error(self, request_id: object, message: str) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": message[:500]},
            }
        )

    def handle(self, message: Mapping[str, Any]) -> bool:
        """Handle one request; return False when the process should stop."""
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            self._send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": self._tool_list()}})
            return True
        if method == "shutdown":
            return False
        if method != "tools/call":
            if request_id is not None:
                self._error(request_id, f"unknown method: {method!r}")
            return True
        name = params.get("name")
        tool = self._tools.get(str(name or ""))
        if tool is None:
            if request_id is not None:
                self._error(request_id, f"unknown tool: {name!r}")
            return True
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, Mapping):
            self._error(request_id, "arguments must be an object")
            return True
        try:
            value = tool["handler"](**dict(arguments))
        except TypeError as error:
            self._error(request_id, f"invalid arguments: {error}")
            return True
        except Exception as error:  # plugin code must not kill the loop
            self._error(request_id, f"{type(error).__name__}: {error}")
            return True
        if isinstance(value, Mapping):
            result = {
                "content": str(value.get("content") or ""),
                "isError": bool(value.get("isError", False)),
            }
        else:
            result = {"content": str(value)}
        self._send({"jsonrpc": "2.0", "id": request_id, "result": result})
        return True

    def run(self) -> int:
        """Serve stdin until EOF or shutdown; always writes JSON to stdout."""
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, Mapping):
                continue
            if not self.handle(message):
                break
        return 0


def main(plugin: Plugin) -> int:
    """CLI helper: ``raise SystemExit(main(plugin))``."""
    return plugin.run()
