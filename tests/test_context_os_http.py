"""Streamable HTTP transport E2E tests for Context OS (auth, headers, limits, errors)."""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import http.client
import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from machina.context_os.constants import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    MAX_BODY_BYTES,
    PROTOCOL_VERSION,
)
from machina.context_os.http_server import create_http_server, origin_allowed
from machina.context_os.protocol import MCPProtocol
from machina.context_os.server import run_http, validate_host
from machina.context_os.store import ContextOSStore
from machina.context_os.tools import ToolDispatcher

ROOT = Path(__file__).resolve().parents[1]
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "http-test", "version": "1.0"},
}


def _modern_body(method: str, params: dict | None = None, request_id: Any = 1) -> dict:
    merged = dict(params or {})
    merged["_meta"] = dict(META)
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": merged}


def _modern_headers(method: str, name: str | None = None) -> dict[str, str]:
    headers = {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": method}
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


def _tcp_request(
    port: int,
    *,
    method: str = "POST",
    path: str = "/mcp",
    body: Any = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
    token: str | None = None,
    content_type: str | None = "application/json",
    content_length: int | None | str = ...,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], bytes]:
    data = (
        raw_body
        if raw_body is not None
        else (json.dumps(body).encode("utf-8") if body is not None else b"")
    )
    hdrs: dict[str, str] = {"Accept": "application/json, text/event-stream"}
    if content_type:
        hdrs["Content-Type"] = content_type
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    if headers:
        hdrs.update(headers)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        for key, value in hdrs.items():
            conn.putheader(key, value)
        if method == "POST":
            if content_length is ...:
                conn.putheader("Content-Length", str(len(data)))
            elif content_length is not None:
                conn.putheader("Content-Length", str(content_length))
            conn.endheaders()
            if content_length is ... or (
                isinstance(content_length, int) and content_length == len(data)
            ):
                if data:
                    conn.send(data)
        else:
            conn.endheaders()
        response = conn.getresponse()
        payload = response.read()
        response_headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, response_headers, payload
    finally:
        conn.close()


@contextlib.contextmanager
def _running_server(
    tmp_path: Path,
    *,
    rate_limit_requests: int = 1000,
    request_timeout: float = 10.0,
    max_concurrency: int = 16,
    protocol: MCPProtocol | None = None,
    store: ContextOSStore | None = None,
    clock=None,
) -> Iterator[dict[str, Any]]:
    store_obj = store or ContextOSStore(tmp_path / "store.sqlite3", clock=clock)
    proto = protocol or MCPProtocol(ToolDispatcher(store_obj))
    server = create_http_server(
        proto,
        store_obj,
        host="127.0.0.1",
        port=0,
        request_timeout=request_timeout,
        rate_limit_requests=rate_limit_requests,
        rate_limit_window=60.0,
        max_concurrency=max_concurrency,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield {
            "port": server.server_address[1],
            "server": server,
            "store": store_obj,
            "protocol": proto,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _json_response(payload: bytes) -> dict:
    return json.loads(payload.decode("utf-8"))


def test_origin_checks_and_local_host_defaults() -> None:
    assert origin_allowed(None)
    assert origin_allowed("http://localhost:3000")
    assert origin_allowed("https://127.0.0.1:8443")
    assert origin_allowed("http://[::1]:8080")
    for bad in (
        "https://evil.example",
        "null",
        "",
        "file:///tmp/x",
        "http://localhost.evil.example",
        "http://user@localhost",
    ):
        assert not origin_allowed(bad), bad
    assert validate_host("localhost") == "127.0.0.1"
    assert validate_host("127.0.0.1") == "127.0.0.1"
    assert validate_host("::1") == "::1"
    with pytest.raises(ValueError):
        validate_host("0.0.0.0")
    assert validate_host("0.0.0.0", allow_non_loopback=True) == "0.0.0.0"


def test_http_auth_failures_and_public_healthz(tmp_path: Path) -> None:
    with _running_server(tmp_path) as env:
        port = env["port"]
        store = env["store"]
        # healthz is public and minimal.
        status, headers, body = _tcp_request(port, method="GET", path="/healthz", content_type=None)
        assert status == 200
        payload = _json_response(body)
        assert payload["status"] == "ok" and payload["server"] == "machina-context-os"
        assert "token" not in json.dumps(payload).lower()
        # Missing / wrong / malformed bearer tokens -> 401 with WWW-Authenticate.
        for token in (None, "wrong-token", "mcos_" + "0" * 43):
            status, headers, body = _tcp_request(
                port,
                body=_modern_body("server/discover"),
                headers=_modern_headers("server/discover"),
                token=token,
            )
            assert status == 401, token
            assert "bearer" in headers.get("www-authenticate", "").lower()
            assert _json_response(body)["error"]["code"] == -31001
        # Revoked token is rejected too.
        tok = store.create_token(project="alpha", session="s1", label="revoke-me")
        assert store.revoke_token(tok["token_id"])
        status, _, _ = _tcp_request(
            port,
            body=_modern_body("server/discover"),
            headers=_modern_headers("server/discover"),
            token=tok["token"],
        )
        assert status == 401
        # Malformed Authorization schemes.
        for header in ("Basic abc", "Bearer", "Bearer " + "x" * 300):
            status, _, _ = _tcp_request(
                port,
                body=_modern_body("server/discover"),
                headers={**_modern_headers("server/discover"), "Authorization": header},
                token=None,
            )
            assert status == 401


def test_http_modern_flow_headers_no_session_and_legacy_client(tmp_path: Path) -> None:
    with _running_server(tmp_path) as env:
        port = env["port"]
        token = env["store"].create_token(project="alpha", session="s1", label="rw")["token"]
        # Modern discover with required headers; no session header is ever returned.
        status, headers, body = _tcp_request(
            port,
            body=_modern_body("server/discover"),
            headers=_modern_headers("server/discover"),
            token=token,
        )
        assert status == 200, body
        assert "mcp-session-id" not in headers
        payload = _json_response(body)
        assert payload["result"]["supportedVersions"] == [PROTOCOL_VERSION]
        assert payload["result"]["ttlMs"] > 0 and payload["result"]["cacheScope"] == "public"
        # tools/list pagination via HTTP.
        status, headers, body = _tcp_request(
            port,
            body=_modern_body("tools/list"),
            headers=_modern_headers("tools/list"),
            token=token,
        )
        assert status == 200
        first = _json_response(body)["result"]
        assert len(first["tools"]) == 5 and first.get("nextCursor")
        assert "mcp-session-id" not in headers
        status, _, body = _tcp_request(
            port,
            body=_modern_body("tools/list", {"cursor": first["nextCursor"]}),
            headers=_modern_headers("tools/list"),
            token=token,
        )
        assert status == 200 and len(_json_response(body)["result"]["tools"]) == 5
        # tools/call with Mcp-Name required; base64 sentinel accepted.
        call = _modern_body(
            "tools/call",
            {
                "name": "context_compress",
                "arguments": {"entries": [{"kind": "user", "content": "http payload"}]},
            },
        )
        status, _, body = _tcp_request(
            port, body=call, headers=_modern_headers("tools/call", "context_compress"), token=token
        )
        assert status == 200, body
        result = _json_response(body)["result"]
        assert not result.get("isError")
        cid = result["structuredContent"]["compression_id"]
        encoded_name = "=?base64?" + base64.b64encode(b"context_decompress").decode() + "?="
        decompress = _modern_body(
            "tools/call", {"name": "context_decompress", "arguments": {"compression_id": cid}}
        )
        status, _, body = _tcp_request(
            port, body=decompress, headers=_modern_headers("tools/call", encoded_name), token=token
        )
        assert status == 200 and not _json_response(body)["result"].get("isError")
        # Legacy initialize client works on the same endpoint with no modern headers.
        legacy_init = {
            "jsonrpc": "2.0",
            "id": "l1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "legacy", "version": "1"},
            },
        }
        status, headers, body = _tcp_request(port, body=legacy_init, token=token)
        assert status == 200 and _json_response(body)["result"]["protocolVersion"] == "2025-03-26"
        assert "mcp-session-id" not in headers
        status, _, body = _tcp_request(
            port,
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            token=token,
        )
        assert status == 200 and len(_json_response(body)["result"]["tools"]) == 5
        # Notifications are accepted with 202 and an empty body.
        status, _, body = _tcp_request(
            port, raw_body=b'{"jsonrpc":"2.0","method":"notifications/initialized"}', token=token
        )
        assert status == 202 and body == b""
        # GET/DELETE/PUT on /mcp are 405; other paths are 404.
        status, headers, body = _tcp_request(port, method="GET", path="/mcp", content_type=None)
        assert status == 405 and "POST" in headers.get("allow", "")
        assert _json_response(body)["error"]["code"] == -32600
        status, headers, _ = _tcp_request(port, method="DELETE", path="/mcp", content_type=None)
        assert status == 405
        status, _, _ = _tcp_request(port, method="PUT", path="/mcp", raw_body=b"{}", token=token)
        assert status == 405
        status, _, _ = _tcp_request(port, method="GET", path="/nope", content_type=None)
        assert status == 404


def test_http_protocol_errors_headers_versions_parse_and_origin(tmp_path: Path) -> None:
    with _running_server(tmp_path) as env:
        port = env["port"]
        token = env["store"].create_token(project="alpha", session="s1", label="rw")["token"]
        body = _modern_body("server/discover")
        # Missing headers -> 400 HeaderMismatch -32020.
        cases = [
            ({}, body, 400, HEADER_MISMATCH),
            (
                {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/list"},
                body,
                400,
                HEADER_MISMATCH,
            ),
            (
                {"MCP-Protocol-Version": "2025-11-25", "Mcp-Method": "server/discover"},
                body,
                400,
                HEADER_MISMATCH,
            ),
            ({"MCP-Protocol-Version": PROTOCOL_VERSION}, body, 400, HEADER_MISMATCH),
            (
                {
                    **{"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "server/discover"},
                    "MCP-Protocol-Version": "bad",
                },
                body,
                400,
                HEADER_MISMATCH,
            ),
        ]
        for headers, req, expected_status, expected_code in cases:
            status, _, payload = _tcp_request(port, body=req, headers=headers, token=token)
            assert status == expected_status, headers
            assert _json_response(payload)["error"]["code"] == expected_code
        # tools/call without Mcp-Name or mismatched Mcp-Name.
        call = _modern_body("tools/call", {"name": "context_search", "arguments": {"query": "x"}})
        for headers in (
            {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/call"},
            {
                "MCP-Protocol-Version": PROTOCOL_VERSION,
                "Mcp-Method": "tools/call",
                "Mcp-Name": "memory_recall",
            },
            {
                "MCP-Protocol-Version": PROTOCOL_VERSION,
                "Mcp-Method": "tools/list",
                "Mcp-Name": "context_search",
            },
        ):
            status, _, payload = _tcp_request(port, body=call, headers=headers, token=token)
            assert status == 400 and _json_response(payload)["error"]["code"] == HEADER_MISMATCH
        # Unsupported protocol version -> -32022 with supported list (headers matching body).
        bad_version = _modern_body("server/discover")
        bad_version["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = "1900-01-01"
        status, _, payload = _tcp_request(
            port,
            body=bad_version,
            headers={"MCP-Protocol-Version": "1900-01-01", "Mcp-Method": "server/discover"},
            token=token,
        )
        assert status == 400
        err = _json_response(payload)["error"]
        assert err["code"] == -32022 and err["data"] == {
            "supported": [PROTOCOL_VERSION],
            "requested": "1900-01-01",
        }
        # Missing clientCapabilities -> -32602 400.
        no_caps = _modern_body("tools/list")
        del no_caps["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
        status, _, payload = _tcp_request(
            port, body=no_caps, headers=_modern_headers("tools/list"), token=token
        )
        assert status == 400 and _json_response(payload)["error"]["code"] == INVALID_PARAMS
        # Header present but body lacks modern meta -> -32602 400.
        status, _, payload = _tcp_request(
            port,
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/list"},
            token=token,
        )
        assert status == 400 and _json_response(payload)["error"]["code"] == INVALID_PARAMS
        # Unknown method -> 404 with JSON-RPC -32601.
        status, _, payload = _tcp_request(
            port,
            body=_modern_body("nope/method"),
            headers=_modern_headers("nope/method"),
            token=token,
        )
        assert status == 404 and _json_response(payload)["error"]["code"] == -32601
        # Unknown tool -> -32602 JSON-RPC error; bad args -> 200 tool isError.
        status, _, payload = _tcp_request(
            port,
            body=_modern_body("tools/call", {"name": "missing_tool", "arguments": {}}),
            headers=_modern_headers("tools/call", "missing_tool"),
            token=token,
        )
        assert status == 400 and _json_response(payload)["error"]["code"] == INVALID_PARAMS
        status, _, payload = _tcp_request(
            port,
            body=_modern_body("tools/call", {"name": "context_search", "arguments": {}}),
            headers=_modern_headers("tools/call", "context_search"),
            token=token,
        )
        assert status == 200 and _json_response(payload)["result"]["isError"] is True
        # Parse error / invalid request envelope.
        status, _, payload = _tcp_request(port, raw_body=b"{bad json", token=token)
        assert status == 400 and _json_response(payload)["error"]["code"] == -32700
        assert _json_response(payload)["id"] is None
        status, _, payload = _tcp_request(
            port, body=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}], token=token
        )
        assert status == 400 and _json_response(payload)["error"]["code"] == -32600
        status, _, payload = _tcp_request(
            port, body={"jsonrpc": "1.0", "id": 1, "method": "ping"}, token=token
        )
        assert status == 400 and _json_response(payload)["error"]["code"] == -32600
        # Origin: allowed loopback passes, non-loopback is 403 before auth work.
        status, _, _ = _tcp_request(
            port,
            body=body,
            headers={**_modern_headers("server/discover"), "Origin": "http://localhost:3000"},
            token=token,
        )
        assert status == 200
        status, _, payload = _tcp_request(
            port,
            body=body,
            headers={**_modern_headers("server/discover"), "Origin": "https://evil.example"},
            token=token,
        )
        assert status == 403 and _json_response(payload)["error"]["code"] == -31003
        # Content-Type and Content-Length checks.
        status, _, _ = _tcp_request(
            port,
            body=body,
            headers=_modern_headers("server/discover"),
            token=token,
            content_type="text/plain",
        )
        assert status == 415
        status, _, _ = _tcp_request(
            port,
            body=body,
            headers=_modern_headers("server/discover"),
            token=token,
            content_length=None,
        )
        assert status == 411
        status, _, payload = _tcp_request(
            port,
            body=body,
            headers=_modern_headers("server/discover"),
            token=token,
            content_length=MAX_BODY_BYTES + 1,
        )
        assert status == 413 and _json_response(payload)["error"]["code"] == -31013
        # Raw socket request without Content-Length is rejected.
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            sock.sendall(
                b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                b"Authorization: Bearer " + token.encode() + b"\r\n\r\n"
            )
            raw = sock.recv(4096)
            assert raw.startswith(b"HTTP/1.1 411") or raw.startswith(b"HTTP/1.0 411")
        finally:
            sock.close()


def test_http_token_scope_isolation_read_only_and_persistence(tmp_path: Path) -> None:
    store = ContextOSStore(tmp_path / "store.sqlite3")
    alpha = store.create_token(project="alpha", session="s1", label="alpha")
    beta = store.create_token(project="beta", session="s1", label="beta")
    read_only = store.create_token(project="alpha", session="s1", label="alpha-ro", role="ro")
    wild = store.create_token(project="alpha", session="s1", label="alpha-all", all_sessions=True)
    with _running_server(tmp_path, store=store) as env:
        port = env["port"]

        def call(token: str, name: str, arguments: dict, request_id: int = 1):
            req = _modern_body("tools/call", {"name": name, "arguments": arguments}, request_id)
            status, _, payload = _tcp_request(
                port, body=req, headers=_modern_headers("tools/call", name), token=token
            )
            assert status == 200, payload
            return _json_response(payload)["result"]

        # Default scope comes from the token; explicit matching scope is accepted.
        stored = call(alpha["token"], "memory_remember", {"content": "alpha only fact"})
        assert not stored.get("isError")
        assert (
            stored["structuredContent"]["project"] == "alpha"
            and stored["structuredContent"]["session"] == "s1"
        )
        # Cross-project and cross-session escape attempts are tool errors with no leakage.
        for args in (
            {"project": "beta", "content": "escape"},
            {"session": "s2", "content": "escape"},
        ):
            res = call(alpha["token"], "memory_remember", args)
            assert (
                res.get("isError") is True
                and res["structuredContent"]["error"]["code"] == "scope_denied"
            )
        # Alpha cannot read beta's data by id, and beta sees no alpha content.
        comp = call(alpha["token"], "context_compress", {"content": "alpha secret payload"})
        assert not comp.get("isError")
        cid = comp["structuredContent"]["compression_id"]
        art = comp["structuredContent"]["artifact_id"]
        assert (
            call(beta["token"], "context_decompress", {"compression_id": cid})["structuredContent"][
                "error"
            ]["code"]
            == "not_found"
        )
        assert (
            call(beta["token"], "artifact_read", {"artifact_id": art})["structuredContent"][
                "error"
            ]["code"]
            == "not_found"
        )
        beta_digest = call(beta["token"], "memory_digest", {"query": "alpha only fact"})
        assert "alpha only fact" not in beta_digest["content"][0]["text"]
        beta_search = call(beta["token"], "context_search", {"query": "alpha"})
        assert beta_search["structuredContent"]["matched"] == 0
        # Read-only token: reads work, writes are rejected.
        ro_read = call(read_only["token"], "memory_digest", {"query": "alpha only fact"})
        assert not ro_read.get("isError")
        for name, args in (
            ("memory_remember", {"content": "nope"}),
            ("context_compress", {"content": "nope"}),
            (
                "context_checkpoint",
                {"objective": "o", "expected_artifact": "a", "next_action": "n"},
            ),
        ):
            denied = call(read_only["token"], name, args)
            assert (
                denied.get("isError") is True
                and denied["structuredContent"]["error"]["code"] == "read_only_token"
            )
        # all_sessions token may write another session inside alpha but not beta.
        assert not call(
            wild["token"], "memory_remember", {"session": "s2", "content": "second session fact"}
        ).get("isError")
        assert (
            call(wild["token"], "memory_remember", {"project": "beta", "content": "nope"}).get(
                "isError"
            )
            is True
        )
    # Restart: a new store instance + server on the same file still recovers data.
    reopened = ContextOSStore(tmp_path / "store.sqlite3")
    with _running_server(tmp_path, store=reopened) as env2:
        port = env2["port"]
        req = _modern_body(
            "tools/call", {"name": "context_decompress", "arguments": {"compression_id": cid}}
        )
        status, _, payload = _tcp_request(
            port,
            body=req,
            headers=_modern_headers("tools/call", "context_decompress"),
            token=alpha["token"],
        )
        assert status == 200 and not _json_response(payload)["result"].get("isError")


def test_http_rate_limit_size_and_concurrency_saturation(tmp_path: Path) -> None:
    with _running_server(tmp_path, rate_limit_requests=3) as env:
        port = env["port"]
        store = env["store"]
        tok_a = store.create_token(project="alpha", session="s1", label="a")["token"]
        tok_b = store.create_token(project="beta", session="s1", label="b")["token"]
        for i in range(3):
            status, _, _ = _tcp_request(
                port,
                body=_modern_body("server/discover", request_id=i),
                headers=_modern_headers("server/discover"),
                token=tok_a,
            )
            assert status == 200
        status, headers, payload = _tcp_request(
            port,
            body=_modern_body("server/discover"),
            headers=_modern_headers("server/discover"),
            token=tok_a,
        )
        assert status == 429 and "retry-after" in headers
        assert _json_response(payload)["error"]["code"] == -31029
        # Another token has its own bucket.
        status, _, _ = _tcp_request(
            port,
            body=_modern_body("server/discover"),
            headers=_modern_headers("server/discover"),
            token=tok_b,
        )
        assert status == 200
        assert env["server"].rate_limiter.check("x", now=100.0) == (True, 0.0)
        # Sliding-window unit check: allows max_requests then reports retry delay.
        limiter = type(env["server"].rate_limiter)(max_requests=2, window_seconds=10.0)
        assert limiter.check("k", now=100.0)[0]
        assert limiter.check("k", now=101.0)[0]
        ok, retry = limiter.check("k", now=102.0)
        assert not ok and retry > 0
        assert limiter.check("k", now=111.0)[0]

    # Concurrency saturation with a slow fake dispatcher: 1 slot -> 503 with Retry-After.
    class SlowDispatcher:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.cancelled = False

        def list_tools_page(self, cursor=None, page_size=5):
            return [], ""

        def is_known_tool(self, name):
            return True

        def call_tool(self, name, arguments, auth=None, cancel_event=None):
            self.started.set()
            for _ in range(80):
                if cancel_event is not None and cancel_event.is_set():
                    self.cancelled = True
                    return {"content": [{"type": "text", "text": "cancelled"}], "isError": True}
                time.sleep(0.01)
            return {"content": [{"type": "text", "text": "slow-ok"}]}

    slow = SlowDispatcher()
    store = ContextOSStore(tmp_path / "slow.sqlite3")
    token = store.create_token(project="p", session="s", label="slow")["token"]
    protocol = MCPProtocol(slow)  # type: ignore[arg-type]
    with _running_server(
        tmp_path, protocol=protocol, store=store, max_concurrency=2, request_timeout=0.2
    ) as env:
        port = env["port"]
        req = _modern_body("tools/call", {"name": "slow", "arguments": {}}, 1)
        headers = _modern_headers("tools/call", "slow")
        # Timeout path: slow call exceeds 0.2s -> 504 JSON-RPC -31008 and cancel_event set.
        status, _, payload = _tcp_request(port, body=req, headers=headers, token=token)
        assert status == 504, payload
        err = _json_response(payload)["error"]
        assert err["code"] == -31008
        assert _json_response(payload)["id"] == 1
        time.sleep(0.05)
        assert slow.cancelled is True

    # Slot saturation: max_concurrency=1 and a 6s slow call; second concurrent request -> 503.
    class VerySlow(SlowDispatcher):
        def call_tool(self, name, arguments, auth=None, cancel_event=None):
            self.started.set()
            for _ in range(120):
                if cancel_event is not None and cancel_event.is_set():
                    return {"content": [{"type": "text", "text": "cancelled"}], "isError": True}
                time.sleep(0.01)
            return {"content": [{"type": "text", "text": "ok"}]}

    very = VerySlow()
    store2 = ContextOSStore(tmp_path / "slow2.sqlite3")
    token2 = store2.create_token(project="p", session="s", label="slow2")["token"]
    with _running_server(
        tmp_path,
        protocol=MCPProtocol(very),  # type: ignore[arg-type]
        store=store2,
        max_concurrency=1,
        request_timeout=10.0,
    ) as env:
        port = env["port"]
        headers = _modern_headers("tools/call", "slow")
        results: list[int] = []

        def first_call() -> None:
            status, _, _ = _tcp_request(
                port,
                body=_modern_body("tools/call", {"name": "slow", "arguments": {}}, 1),
                headers=headers,
                token=token2,
            )
            results.append(status)

        thread = threading.Thread(target=first_call)
        thread.start()
        assert very.started.wait(timeout=3)
        status, headers2, payload = _tcp_request(
            port,
            body=_modern_body("tools/call", {"name": "slow", "arguments": {}}, 2),
            headers=headers,
            token=token2,
        )
        assert status == 503 and "retry-after" in headers2
        assert _json_response(payload)["error"]["code"] == -31053
        thread.join(timeout=10)
        assert results == [200]


def test_http_concurrent_clients_and_worker_store_integrity(tmp_path: Path) -> None:
    with _running_server(tmp_path, max_concurrency=16) as env:
        port = env["port"]
        store = env["store"]
        token = store.create_token(project="shared", session="s1", label="concurrent")["token"]

        def worker(index: int) -> tuple[int, dict]:
            req = _modern_body(
                "tools/call",
                {"name": "memory_remember", "arguments": {"content": f"concurrent fact {index}"}},
                index,
            )
            status, _, payload = _tcp_request(
                port,
                body=req,
                headers=_modern_headers("tools/call", "memory_remember"),
                token=token,
            )
            return status, _json_response(payload)

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(worker, range(24)))
        assert all(status == 200 for status, _ in results)
        assert all(not payload["result"].get("isError") for _, payload in results)
        assert (
            len({payload["result"]["structuredContent"]["memory_id"] for _, payload in results})
            == 24
        )
        memories = store.list_memories("shared", "s1")
        assert len(memories) == 24
        assert store.doctor()["ok"] is True


def test_run_http_token_file_and_timeout_validation(tmp_path: Path) -> None:
    store = ContextOSStore(tmp_path / "t.sqlite3")
    protocol = MCPProtocol(ToolDispatcher(store))
    # Missing token file is refused before binding a socket.
    with pytest.raises(ValueError):
        run_http(
            protocol, store, host="127.0.0.1", port=0, token_file=str(tmp_path / "missing-token")
        )
    loose = tmp_path / "loose-token"
    loose.write_text("mcos_test-token\n", encoding="utf-8")
    loose.chmod(0o644)
    with pytest.raises(ValueError) as loose_error:
        run_http(protocol, store, host="127.0.0.1", port=0, token_file=str(loose))
    assert "chmod 600" in str(loose_error.value)
    good = tmp_path / "good-token"
    good.write_text("mcos_test-token\n", encoding="utf-8")
    good.chmod(0o600)
    with pytest.raises(ValueError):
        run_http(protocol, store, host="0.0.0.0", port=0, token_file=str(good))
    with pytest.raises(ValueError):
        run_http(
            protocol, store, host="127.0.0.1", port=0, token_file=str(good), request_timeout=0.1
        )
