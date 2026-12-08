#!/usr/bin/env python3
"""Minimal Machina plugin using the Python SDK.

The host sends initialize, tools/call, and shutdown. This plugin declares only
the `tools` capability in its manifest; it never receives Machina credentials
or environment secrets.
"""

from __future__ import annotations

from machina.plugin_sdk import Plugin, main

plugin = Plugin()


@plugin.tool(
    "echo",
    "Return the supplied text unchanged.",
    {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
)
def echo(text: str) -> str:
    return text


if __name__ == "__main__":
    raise SystemExit(main(plugin))
