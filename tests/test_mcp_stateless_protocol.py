"""Stateless MCP 2026-07-28 conformance: pure rules, HTTP/stdio, client, tasks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp_browser_fixtures import _bind, _serve, _stop
from mcp_stateless_fixture_client import (
    PROTOCOL_VERSION,
    TASKS_EXTENSION,
    call_tool,
    discover,
    list_tools,
    modern_headers,
    modern_meta,
    parse_http_body,
    poll_task,
    tasks_request,
)

from machina.connectors import stateless

FIXTURE_SERVER = Path(__file__).parent / "mcp_stateless_fixture_server.py"


# ---------------------------------------------------------------------------
# Pure rules (also cross-checked by Lean / golden fixtures)
# ---------------------------------------------------------------------------


def test_protocol_version_negotiation_and_discover_action() -> None:
    assert stateless.negotiate_protocol_version(["2026-07-28", "2025-11-25"]) == "2026-07-28"
    assert stateless.negotiate_protocol_version(["2025-11-25"]) == "2025-11-25"
    assert stateless.negotiate_protocol_version(["1999-01-01"]) is None
    assert stateless.is_modern_protocol_version("2026-07-28")
    assert stateless.is_legacy_protocol_version("2025-11-25")
    assert not stateless.is_modern_protocol_version("2025-11-25")
    assert (
        stateless.discover_probe_action(success=True, supported_versions=["2026-07-28"]) == "modern"
    )
    assert (
        stateless.discover_probe_action(success=True, supported_versions=["2025-11-25"])
        == "legacy_fallback"
    )
    assert (
        stateless.discover_probe_action(
            success=False,
            error_code=-32022,
            error_supported=["2026-07-28"],
        )
        == "retry_supported"
    )
    assert (
        stateless.discover_probe_action(
            success=False,
            error_code=-32022,
            error_supported=["2099-01-01"],
        )
        == "modern_incompatible"
    )
    assert stateless.discover_probe_action(success=False, error_code=-32601) == "legacy_fallback"
    assert stateless.classify_result_type(None) == "unknown"
    assert stateless.classify_result_type({}) == "complete"
    assert stateless.classify_result_type({"resultType": "input_required"}) == "input_required"
    assert stateless.classify_result_type({"resultType": "task"}) == "task"
    assert stateless.classify_result_type({"resultType": "weird"}) == "unknown"


def test_request_meta_and_headers_encoding_contract() -> None:
    meta = modern_meta(tasks=True)
    assert stateless.validate_request_meta(meta, PROTOCOL_VERSION)
    assert not stateless.validate_request_meta(meta, "2025-11-25")
    assert not stateless.validate_request_meta({}, PROTOCOL_VERSION)
    bad_meta = dict(meta)
    bad_meta["io.modelcontextprotocol/protocolVersion"] = "2025-11-25"
    assert not stateless.validate_request_meta(bad_meta, PROTOCOL_VERSION)
    assert stateless.required_http_headers("tools/call", {"name": "search"}) == {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": "search",
    }
    assert stateless.required_http_headers("tools/list", {}) == {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    assert (
        stateless.required_http_headers("resources/read", {"uri": "file:///a b"})["Mcp-Name"]
        == "file:///a b"
    )
    assert stateless.required_http_headers("resources/read", {"uri": " file:///a "})[
        "Mcp-Name"
    ].startswith("=?base64?")

    cases = {
        "us-west1": "us-west1",
        "Hello, 世界": "=?base64?SGVsbG8sIOS4lueVjA==?=",
        " padded ": "=?base64?IHBhZGRlZCA=?=",
        "line1\nline2": "=?base64?bGluZTEKbGluZTI=?=",
        "=?base64?literal?=": "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?=",
    }
    for plain, encoded in cases.items():
        assert stateless.encode_header_value(plain) == encoded
        assert stateless.decode_header_value(encoded) == plain
    assert stateless.decode_header_value("=?base64?not base64?=") is None
    assert stateless.encode_header_value(True) == "true"
    assert stateless.encode_header_value(42) == "42"


def test_x_mcp_header_annotation_and_request_header_validation() -> None:
    schema = {
        "type": "object",
        "properties": {
            "region": {"type": "string", "x-mcp-header": "Region"},
            "query": {"type": "string"},
            "nested": {
                "type": "object",
                "properties": {"count": {"type": "integer", "x-mcp-header": "Count"}},
            },
        },
        "required": ["region", "query"],
    }
    assert stateless._static_x_mcp_headers_ok(schema)
    headers = stateless.x_mcp_header_values(
        schema, {"region": "us-west1", "query": "q", "nested": {"count": 3}}
    )
    assert headers == {"Mcp-Param-Region": "us-west1", "Mcp-Param-Count": "3"}
    bad_schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {"type": "string", "x-mcp-header": "Item"},
            }
        },
    }
    assert not stateless._static_x_mcp_headers_ok(bad_schema)
    duplicate_schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string", "x-mcp-header": "X"},
            "b": {"type": "string", "x-mcp-header": "x"},
        },
    }
    assert not stateless._static_x_mcp_headers_ok(duplicate_schema)
    number_schema = {
        "type": "object",
        "properties": {"n": {"type": "number", "x-mcp-header": "N"}},
    }
    assert not stateless._static_x_mcp_headers_ok(number_schema)

    meta = modern_meta()
    params = {"name": "echo", "arguments": {"region": "us-west1", "query": "hi"}, "_meta": meta}
    good = {
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "echo",
        "Mcp-Param-Region": "us-west1",
    }
    assert stateless.validate_http_request_headers(
        good,
        method="tools/call",
        params=params,
        protocol_version=PROTOCOL_VERSION,
        schema_for_tool=schema,
    )["ok"]
    checks = [
        ({**good, "Mcp-Method": "tools/list"}, -32020),
        ({k: v for k, v in good.items() if k != "Mcp-Name"}, -32020),
        ({**good, "Mcp-Name": "other"}, -32020),
        ({**good, "Mcp-Param-Region": "eu-west1"}, -32020),
        ({k: v for k, v in good.items() if k != "Mcp-Param-Region"}, -32020),
        ({k: v for k, v in good.items() if k != "MCP-Protocol-Version"}, -32020),
    ]
    for headers, code in checks:
        result = stateless.validate_http_request_headers(
            headers,
            method="tools/call",
            params=params,
            protocol_version=PROTOCOL_VERSION,
            schema_for_tool=schema,
        )
        assert result["ok"] is False and result["code"] == code, (headers, result)
    mismatch = stateless.validate_http_request_headers(
        good,
        method="tools/call",
        params={
            **params,
            "_meta": {**meta, "io.modelcontextprotocol/protocolVersion": "2025-11-25"},
        },
        protocol_version=PROTOCOL_VERSION,
    )
    assert not mismatch["ok"] and mismatch["code"] == -32020
    encoded_params = {"name": "名前", "arguments": {}, "_meta": meta}
    encoded = {
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": stateless.encode_header_value("名前"),
    }
    assert stateless.validate_http_request_headers(
        encoded, method="tools/call", params=encoded_params, protocol_version=PROTOCOL_VERSION
    )["ok"]
    unsupported = stateless.validate_http_request_headers(
        {**good, "MCP-Protocol-Version": "2099-01-01"},
        method="tools/call",
        params=params,
        protocol_version="2099-01-01",
    )
    assert unsupported["code"] == -32022


def test_mrtr_retry_and_task_predicates() -> None:
    original = {"name": "tool", "arguments": {"x": 1}}
    result = {
        "resultType": "input_required",
        "inputRequests": {"a": {"method": "roots/list"}, "b": {"method": "roots/list"}},
        "requestState": "opaque-state",
    }
    retried = stateless.mrtr_retry_params(
        original,
        result,
        {"a": {"roots": []}, "b": {"roots": []}, "extra": {"ignored": True}},
    )
    assert retried == {
        "name": "tool",
        "arguments": {"x": 1},
        "inputResponses": {"a": {"roots": []}, "b": {"roots": []}},
        "requestState": "opaque-state",
    }
    assert original == {"name": "tool", "arguments": {"x": 1}}
    assert stateless.mrtr_retry_params(original, result, {}) is None
    assert stateless.mrtr_retry_params(original, {"resultType": "complete"}, {}) is None
    assert stateless.mrtr_retry_params(original, {"resultType": "input_required"}, {}) is None
    assert stateless.mrtr_retry_params(
        original,
        {"resultType": "input_required", "requestState": "s"},
        None,
    ) == {"name": "tool", "arguments": {"x": 1}, "requestState": "s"}

    assert stateless.task_status_valid("working") and not stateless.task_status_valid("bogus")
    assert stateless.task_is_terminal("completed") and not stateless.task_is_terminal("working")
    assert stateless.task_transition_allowed("working", "completed")
    assert stateless.task_transition_allowed("completed", "completed")
    assert not stateless.task_transition_allowed("completed", "working")
    assert not stateless.task_transition_allowed("cancelled", "completed")
    assert not stateless.task_transition_allowed("failed", "working")
    assert stateless.task_poll_decision("working", 0) == "continue"
    assert stateless.task_poll_decision("working", 120) == "exhausted"
    assert stateless.task_poll_decision("completed", 0) == "terminal"
    assert stateless.task_poll_decision("cancelled", 0) == "terminal"
    assert stateless.task_poll_decision("input_required", 0) == "cancel_required"
    assert stateless.task_poll_interval_ms(None) == stateless.DEFAULT_TASK_POLL_INTERVAL_MS
    assert stateless.task_poll_interval_ms(1) == stateless.MIN_TASK_POLL_INTERVAL_MS
    assert stateless.task_poll_interval_ms(99999999) == stateless.MAX_TASK_POLL_INTERVAL_MS
    snapshot = stateless.task_wire_status(
        {
            "taskId": "task_1",
            "status": "working",
            "createdAt": "t0",
            "lastUpdatedAt": "t0",
            "ttlMs": 1000,
            "pollIntervalMs": 5,
        }
    )
    assert snapshot is not None and snapshot["pollIntervalMs"] == 10
    assert stateless.task_wire_status({"taskId": "task_1", "status": "bogus"}) is None
    assert stateless.tasks_capability_declared({"extensions": {TASKS_EXTENSION: {}}})
    assert not stateless.tasks_capability_declared({"extensions": {}})


# ---------------------------------------------------------------------------
# HTTP fixture server: discover/tools/errors/MRTR/tasks/cancel/headers
# ---------------------------------------------------------------------------


async def _launch(app: Any):
    sock = _bind()
    port = sock.getsockname()[1]
    server, task = await _serve(app, sock)
    return server, task, sock, port


async def _shutdown(server: Any, task: Any, sock: Any) -> None:
    await _stop(server, task, sock)


@pytest.mark.asyncio
async def test_fixture_http_stateless_discover_tools_mrtr_tasks_and_cancel() -> None:
    import mcp_stateless_fixture_server as fixture_server

    fixture_server.reset_fixture_state()
    server, task, sock, port = await _launch(fixture_server.fixture_http_app())
    url = f"http://127.0.0.1:{port}/mcp"

    def _run_sync_checks() -> None:
        with httpx.Client(timeout=10.0) as client:
            # Stateless discover without initialize: no session header is minted.
            response, payload = discover(client, url)
            assert response.status_code == 200 and payload is not None
            result = payload["result"]
            assert result["resultType"] == "complete"
            assert result["supportedVersions"] == [PROTOCOL_VERSION]
            assert TASKS_EXTENSION in result["capabilities"]["extensions"]
            assert "ttlMs" in result and "cacheScope" in result
            assert "mcp-session-id" not in {k.lower() for k in response.headers}

            # tools/list is directly usable and cacheable.
            response, payload = list_tools(client, url)
            assert response.status_code == 200
            listing = payload["result"]
            names = {tool["name"] for tool in listing["tools"]}
            assert {"ping", "echo", "slow", "needs_input", "slow_task", "cancel_task"} <= names
            assert "ttlMs" in listing and "cacheScope" in listing
            assert "mcp-session-id" not in {k.lower() for k in response.headers}

            # Normal tool call also works statelessly.
            _response, payload = call_tool(client, url, "echo", {"text": "hi"})
            assert payload["result"]["content"][0]["text"] == "hi"
            assert payload["result"]["resultType"] == "complete"

            # Invalid arguments are a non-fatal tool error result, not a crash.
            _response, payload = call_tool(client, url, "echo", {"wrong": 1})
            assert payload.get("result", {}).get("isError") is True or "error" in payload

            # MRTR: first call returns input_required; retry echoes requestState
            # and inputResponses and reaches the final result.
            _response, first = call_tool(client, url, "needs_input", {})
            mrtr = first["result"]
            assert mrtr["resultType"] == "input_required"
            assert "confirm" in mrtr["inputRequests"]
            assert isinstance(mrtr["requestState"], str) and mrtr["requestState"]
            response, final = call_tool(
                client,
                url,
                "needs_input",
                {},
                request_id=4,
                input_responses={"confirm": {"roots": []}},
                request_state=mrtr["requestState"],
            )
            assert response.status_code == 200
            assert final["result"]["content"][0]["text"] == "confirmed"

            # Tasks: server returns a flat resultType task handle and polls complete.
            response, created = call_tool(client, url, "slow_task", {}, tasks=True)
            handle = created["result"]
            assert handle["resultType"] == "task"
            assert stateless.task_status_snapshot(handle)
            completed = poll_task(client, url, handle["taskId"])
            assert completed["status"] == "completed"
            assert completed["result"]["content"][0]["text"] == "task-complete:slow_task"
            # tasks/update acknowledges unknown/already-satisfied keys.
            response, ack = tasks_request(
                client, url, "tasks/update", handle["taskId"], input_responses={}
            )
            assert response.status_code == 200 and ack["result"]["resultType"] == "complete"

            # Cooperative tasks/cancel acknowledges and tasks/get reports cancelled.
            _response, created_cancel = call_tool(
                client, url, "cancel_task", {}, request_id=6, tasks=True
            )
            cancel_id = created_cancel["result"]["taskId"]
            response, ack = tasks_request(client, url, "tasks/cancel", cancel_id, request_id=7)
            assert response.status_code == 200 and ack["result"]["resultType"] == "complete"
            _response, polled = tasks_request(client, url, "tasks/get", cancel_id, request_id=8)
            assert polled["result"]["status"] == "cancelled"

    try:
        await asyncio.to_thread(_run_sync_checks)
    finally:
        await _shutdown(server, task, sock)


@pytest.mark.asyncio
async def test_machina_server_http_stateless_headers_errors_and_legacy() -> None:
    from machina.mcp_server import build_server

    app = build_server().streamable_http_app()
    server, task, sock, port = await _launch(app)
    url = f"http://127.0.0.1:{port}/mcp"

    def _run_sync_checks() -> None:
        with httpx.Client(timeout=10.0) as client:
            # Modern discover/tools without initialize.
            response, payload = discover(client, url)
            assert response.status_code == 200
            assert payload["result"]["supportedVersions"] == [PROTOCOL_VERSION]
            assert TASKS_EXTENSION in payload["result"]["capabilities"]["extensions"]
            assert "mcp-session-id" not in {k.lower() for k in response.headers}
            response, payload = list_tools(client, url)
            assert response.status_code == 200
            assert {tool["name"] for tool in payload["result"]["tools"]} >= {
                "machina_status",
                "machina_chat",
                "machina_delegate",
            }

            # Header validation: missing Mcp-Method, wrong Mcp-Name, version mismatch.
            body = {
                "jsonrpc": "2.0",
                "id": 40,
                "method": "tools/list",
                "params": {"_meta": modern_meta()},
            }
            response = client.post(
                url,
                json=body,
                headers=modern_headers("tools/list", include_method=False),
            )
            assert response.status_code == 400
            assert parse_http_body(response)["error"]["code"] == -32020

            body_call = {
                "jsonrpc": "2.0",
                "id": 41,
                "method": "tools/call",
                "params": {
                    "name": "machina_status",
                    "arguments": {},
                    "_meta": modern_meta(),
                },
            }
            response = client.post(
                url,
                json=body_call,
                headers=modern_headers("tools/call", name="other-tool"),
            )
            assert response.status_code == 400
            assert parse_http_body(response)["error"]["code"] == -32020

            mismatched_meta = {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/list",
                "params": {
                    "_meta": {
                        **modern_meta(),
                        "io.modelcontextprotocol/protocolVersion": "2025-11-25",
                    }
                },
            }
            response = client.post(url, json=mismatched_meta, headers=modern_headers("tools/list"))
            assert response.status_code == 400
            assert parse_http_body(response)["error"]["code"] == -32020

            unsupported_meta = {
                "jsonrpc": "2.0",
                "id": 43,
                "method": "server/discover",
                "params": {
                    "_meta": {
                        **modern_meta(version="2099-01-01"),
                        "io.modelcontextprotocol/protocolVersion": "2099-01-01",
                    }
                },
            }
            response = client.post(
                url,
                json=unsupported_meta,
                headers={
                    **modern_headers("server/discover", version="2099-01-01"),
                },
            )
            assert response.status_code == 400
            assert parse_http_body(response)["error"]["code"] == -32022

            # Legacy initialize handshake still supported over Streamable HTTP.
            legacy_headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": "2025-11-25",
            }
            init_body = {
                "jsonrpc": "2.0",
                "id": 50,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "legacy-raw", "version": "1.0"},
                },
            }
            response = client.post(url, json=init_body, headers=legacy_headers)
            assert response.status_code == 200
            init_payload = parse_http_body(response)
            assert init_payload["result"]["protocolVersion"] == "2025-11-25"
            session_id = response.headers.get("mcp-session-id")
            if session_id:
                legacy_headers = {**legacy_headers, "Mcp-Session-Id": session_id}
            notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            notify_response = client.post(url, json=notification, headers=legacy_headers)
            assert notify_response.status_code in (200, 202)
            list_response = client.post(
                url,
                json={"jsonrpc": "2.0", "id": 51, "method": "tools/list", "params": {}},
                headers=legacy_headers,
            )
            assert list_response.status_code == 200
            list_payload = parse_http_body(list_response)
            assert {tool["name"] for tool in list_payload["result"]["tools"]} >= {
                "machina_status",
                "machina_chat",
            }

    try:
        await asyncio.to_thread(_run_sync_checks)
    finally:
        await _shutdown(server, task, sock)


# ---------------------------------------------------------------------------
# Machina connector client: modern/tasks/MRTR + legacy fallback
# ---------------------------------------------------------------------------


def _connector_config(endpoint: str, **overrides):
    from machina.connectors.models import ConnectorConfig

    values = {
        "id": "stateless-fixture",
        "display_name": "Stateless fixture",
        "kind": "mcp",
        "transport": "streamable_http",
        "endpoint": endpoint,
        "local_access": True,
        "trust": "trusted_read",
        "tool_allowlist": [
            "ping",
            "echo",
            "slow",
            "needs_input",
            "slow_task",
            "cancel_task",
        ],
        "connect_timeout": 5.0,
        "discovery_timeout": 5.0,
        "call_timeout": 8.0,
    }
    values.update(overrides)
    return ConnectorConfig(**values)


@pytest.mark.asyncio
async def test_connector_modern_negotiation_tasks_and_mrtr_refusal() -> None:
    import mcp_stateless_fixture_server as fixture_server

    from machina.connectors.mcp_client import MCPConnection

    fixture_server.reset_fixture_state()
    server, task, sock, port = await _launch(fixture_server.fixture_http_app())
    endpoint = f"http://127.0.0.1:{port}/mcp"
    try:
        connection = MCPConnection(_connector_config(endpoint))
        await connection.connect()
        try:
            assert connection.protocol_version == PROTOCOL_VERSION
            assert connection.server_name == "stateless-fixture"
            tools, truncated = await connection.list_tools()
            assert not truncated
            assert {"ping", "echo", "slow_task"} <= {tool.remote_name for tool in tools}
            outcome = await connection.call_tool("ping", {})
            assert outcome.ok and outcome.text == "pong"
            # Tasks extension claim: the connector polls tasks/get to completion.
            task_outcome = await connection.call_tool("slow_task", {})
            assert task_outcome.ok, task_outcome
            assert "task-complete:slow_task" in task_outcome.text
            # MRTR refusal: the connector has no callbacks and never auto-retries.
            mrtr_calls_before = fixture_server._NEEDS_INPUT_CALLS["count"]
            mrtr_outcome = await connection.call_tool("needs_input", {})
            assert not mrtr_outcome.ok
            assert "MRTR" in (mrtr_outcome.error or "")
            assert fixture_server._NEEDS_INPUT_CALLS["count"] == mrtr_calls_before + 1
        finally:
            await connection.disconnect()
    finally:
        await _shutdown(server, task, sock)


def _legacy_app():
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def mcp_endpoint(request):
        payload = await request.json()
        method = payload.get("method")
        request_id = payload.get("id")
        if "id" not in payload:
            return Response(status_code=202)
        if method == "initialize":
            result = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "legacy-fixture", "version": "0.1.0"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "echo",
                        "description": "legacy echo",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text"],
                        },
                    }
                ]
            }
        elif method == "tools/call":
            arguments = (payload.get("params") or {}).get("arguments") or {}
            result = {
                "content": [{"type": "text", "text": f"legacy-echo:{arguments.get('text', '')}"}],
                "isError": False,
            }
        else:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})

    return Starlette(routes=[Route("/mcp", mcp_endpoint, methods=["POST"])])


@pytest.mark.asyncio
async def test_connector_auto_falls_back_to_legacy_and_version_pin_rejects(
    monkeypatch,
) -> None:
    from machina.connectors.mcp_client import MCPConnection
    from machina.connectors.models import ConnectionFailed

    server, task, sock, port = await _launch(_legacy_app())
    endpoint = f"http://127.0.0.1:{port}/mcp"
    try:
        monkeypatch.setenv("MACHINA_MCP_PROTOCOL_MODE", "auto")
        connection = MCPConnection(_connector_config(endpoint))
        await connection.connect()
        try:
            assert connection.protocol_version == "2025-11-25"
            assert connection.server_name == "legacy-fixture"
            tools, _ = await connection.list_tools()
            assert [tool.remote_name for tool in tools] == ["echo"]
            outcome = await connection.call_tool("echo", {"text": "hello"})
            assert outcome.ok and outcome.text == "legacy-echo:hello"
        finally:
            await connection.disconnect()

        monkeypatch.setenv("MACHINA_MCP_PROTOCOL_MODE", "2026-07-28")
        pinned = MCPConnection(_connector_config(endpoint))
        with pytest.raises(ConnectionFailed):
            await pinned.connect()
    finally:
        await _shutdown(server, task, sock)
