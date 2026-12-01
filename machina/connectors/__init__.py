"""MCP connector layer (host/client side).

Connectors let the harness use tools from user-configured MCP servers
through the existing execution, permission, accounting, and lifecycle
boundaries: durable configuration, runtime lifecycle, bounded discovery,
policy classification, OAuth authorization, the agent tools
(``mcp_connect``/``mcp_call``), and the human management surfaces.
"""

from __future__ import annotations
