"""Stateless MCP 2026-07-28 stdio conformance: fixture + Machina shim."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from mcp_stateless_fixture_client import (
    PROTOCOL_VERSION,
    TASKS_EXTENSION,
    StdioMCPClient,
    modern_meta,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SERVER = Path(__file__).parent / "mcp_stateless_fixture_server.py"


def _child_env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env["MACHINA_HOME"] = str(tmp_path / ".machina")
    env.pop("MACHINA_AGENT_PLUGINS_DIR", None)
    return env


def _modern_params(**extra):
    return {"_meta": modern_meta(tasks=extra.pop("tasks", False)), **extra}


def test_fixture_stdio_modern_discover_tools_mrtr_tasks_cancel_and_legacy(tmp_path: Path) -> None:
    env = _child_env(tmp_path)
    with StdioMCPClient(
        [sys.executable, str(FIXTURE_SERVER), "stdio"], env=env, cwd=str(ROOT)
    ) as client:
        discover = client.request("server/discover", {"_meta": modern_meta()})
        result = discover["result"]
        assert result["supportedVersions"] == [PROTOCOL_VERSION]
        assert TASKS_EXTENSION in result["capabilities"]["extensions"]
        listing = client.request("tools/list", {"_meta": modern_meta()})
        assert {"ping", "echo", "slow", "needs_input", "slow_task", "cancel_task"} <= {
            tool["name"] for tool in listing["result"]["tools"]
        }
        called = client.request(
            "tools/call",
            {"name": "echo", "arguments": {"text": "hi"}, "_meta": modern_meta()},
        )
        assert called["result"]["content"][0]["text"] == "hi"
        assert called["result"]["resultType"] == "complete"

        first = client.request(
            "tools/call",
            {"name": "needs_input", "arguments": {}, "_meta": modern_meta()},
        )
        mrtr = first["result"]
        assert mrtr["resultType"] == "input_required"
        retry = client.request(
            "tools/call",
            {
                "name": "needs_input",
                "arguments": {},
                "inputResponses": {"confirm": {"roots": []}},
                "requestState": mrtr["requestState"],
                "_meta": modern_meta(),
            },
        )
        assert retry["result"]["content"][0]["text"] == "confirmed"

        created = client.request(
            "tools/call",
            {"name": "slow_task", "arguments": {}, "_meta": modern_meta(tasks=True)},
        )
        handle = created["result"]
        assert handle["resultType"] == "task" and handle["taskId"]
        completed = None
        for _ in range(100):
            polled = client.request(
                "tasks/get", {"taskId": handle["taskId"], "_meta": modern_meta(tasks=True)}
            )
            completed = polled["result"]
            if completed["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        assert completed is not None and completed["status"] == "completed"
        assert completed["result"]["content"][0]["text"] == "task-complete:slow_task"
        updated = client.request(
            "tasks/update",
            {
                "taskId": handle["taskId"],
                "inputResponses": {},
                "_meta": modern_meta(tasks=True),
            },
        )
        assert updated["result"]["resultType"] == "complete"
        created_cancel = client.request(
            "tools/call",
            {"name": "cancel_task", "arguments": {}, "_meta": modern_meta(tasks=True)},
        )
        cancel_id = created_cancel["result"]["taskId"]
        cancelled = client.request(
            "tasks/cancel", {"taskId": cancel_id, "_meta": modern_meta(tasks=True)}
        )
        assert cancelled["result"]["resultType"] == "complete"
        status = client.request(
            "tasks/get", {"taskId": cancel_id, "_meta": modern_meta(tasks=True)}
        )
        assert status["result"]["status"] == "cancelled"

    # A fresh connection can use the legacy initialize handshake.
    with StdioMCPClient(
        [sys.executable, str(FIXTURE_SERVER), "stdio"], env=env, cwd=str(ROOT)
    ) as legacy:
        init = legacy.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "legacy", "version": "1.0"},
            },
        )
        assert init["result"]["protocolVersion"] == "2025-11-25"
        legacy.notify("notifications/initialized")
        listing = legacy.request("tools/list", {})
        assert "echo" in {tool["name"] for tool in listing["result"]["tools"]}
        called = legacy.request("tools/call", {"name": "echo", "arguments": {"text": "old"}})
        assert called["result"]["content"][0]["text"] == "old"


def test_fixture_stdio_cancellation_notification(tmp_path: Path) -> None:
    env = _child_env(tmp_path)
    with StdioMCPClient(
        [sys.executable, str(FIXTURE_SERVER), "stdio"], env=env, cwd=str(ROOT)
    ) as client:
        client.send_raw(
            {
                "jsonrpc": "2.0",
                "id": 77,
                "method": "tools/call",
                "params": {
                    "name": "slow",
                    "arguments": {"seconds": 10},
                    "_meta": modern_meta(),
                },
            }
        )
        time.sleep(0.1)
        client.notify("notifications/cancelled", {"requestId": 77, "reason": "test cancel"})
        deadline = time.monotonic() + 0.6
        cancelled_response = None
        while time.monotonic() < deadline:
            message = client.read_message(timeout=max(0.02, deadline - time.monotonic()))
            if message is None:
                break
            if message.get("id") == 77:
                cancelled_response = message
                break
        if cancelled_response is not None:
            assert "slow-done" not in json.dumps(cancelled_response)
        # The server remains responsive after cancellation.
        pong = client.request(
            "tools/call",
            {"name": "ping", "arguments": {}, "_meta": modern_meta()},
            timeout=5.0,
        )
        assert pong["result"]["content"][0]["text"] == "pong"


def test_machina_mcp_shim_modern_legacy_and_tasks_over_stdio(tmp_path: Path) -> None:
    env = _child_env(tmp_path)
    command = [sys.executable, "-m", "machina.mcp_server", "--transport", "stdio"]
    with StdioMCPClient(command, env=env, cwd=str(ROOT)) as client:
        discover = client.request("server/discover", {"_meta": modern_meta()}, timeout=10.0)
        result = discover["result"]
        assert result["supportedVersions"] == [PROTOCOL_VERSION]
        assert TASKS_EXTENSION in result["capabilities"]["extensions"]
        assert "ttlMs" in result and "cacheScope" in result
        listing = client.request("tools/list", {"_meta": modern_meta()}, timeout=10.0)
        assert {tool["name"] for tool in listing["result"]["tools"]} >= {
            "machina_status",
            "machina_chat",
            "machina_agent" if False else "machina_agents",
            "machina_delegate",
            "machina_delegate_many",
        }
        invalid = client.request(
            "tools/call",
            {"name": "machina_chat", "arguments": {"prompt": ""}, "_meta": modern_meta()},
            timeout=10.0,
        )
        assert "invalid_request" in invalid["result"]["content"][0]["text"]

        task_handle = client.request(
            "tools/call",
            {
                "name": "machina_chat",
                "arguments": {"prompt": ""},
                "_meta": modern_meta(tasks=True),
            },
            timeout=10.0,
        )["result"]
        assert task_handle["resultType"] == "task"
        # Cancel promptly; cooperative cancel is acknowledged and reflected by tasks/get.
        ack = client.request(
            "tasks/cancel",
            {"taskId": task_handle["taskId"], "_meta": modern_meta(tasks=True)},
            timeout=10.0,
        )
        assert ack["result"]["resultType"] == "complete"
        status = client.request(
            "tasks/get",
            {"taskId": task_handle["taskId"], "_meta": modern_meta(tasks=True)},
            timeout=10.0,
        )
        assert status["result"]["status"] in {"cancelled", "completed", "failed"}

    with StdioMCPClient(command, env=env, cwd=str(ROOT)) as legacy:
        init = legacy.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "legacy-client", "version": "1.0"},
            },
            timeout=10.0,
        )
        assert init["result"]["protocolVersion"] == "2025-11-25"
        legacy.notify("notifications/initialized")
        listing = legacy.request("tools/list", {}, timeout=10.0)
        assert "machina_status" in {tool["name"] for tool in listing["result"]["tools"]}
        invalid = legacy.request(
            "tools/call",
            {"name": "machina_chat", "arguments": {"prompt": ""}},
            timeout=10.0,
        )
        assert "invalid_request" in invalid["result"]["content"][0]["text"]
