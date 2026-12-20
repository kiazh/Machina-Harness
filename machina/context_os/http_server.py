"""Loopback-first Streamable HTTP transport for the stateless Context OS MCP server.

One POST endpoint (default ``/mcp``). Modern 2026-07-28 requests are validated
strictly against the transport headers and body; legacy ``initialize`` clients
are accepted by the same endpoint with no session state. DNS-rebinding Origin
checks, bearer auth, rate limits, size caps, concurrency slots, and request
timeouts are enforced before tool work runs.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from machina.context_os import PRODUCT_NAME, PRODUCT_VERSION
from machina.context_os.constants import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ERROR_AUTH_REQUIRED,
    ERROR_FORBIDDEN,
    ERROR_PAYLOAD_TOO_LARGE,
    ERROR_RATE_LIMITED,
    ERROR_REQUEST_TIMEOUT,
    ERROR_SERVICE_UNAVAILABLE,
    INVALID_REQUEST,
    MAX_BODY_BYTES,
    PARSE_ERROR,
    PROTOCOL_VERSION,
)
from machina.context_os.protocol import MCPProtocol, RPCError, http_status_for_error
from machina.context_os.store import ContextOSStore

logger = logging.getLogger("machina.context_os.http")

__all__ = ["RateLimiter", "create_http_server", "origin_allowed"]


class _RPCErrorBody(Exception):
    def __init__(
        self, status: int, payload: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(payload.get("error", {}).get("message", "error"))
        self.status = status
        self.payload = payload
        self.headers = headers or {}


def _error_payload(code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": None, "error": error}


def origin_allowed(origin: str | None) -> bool:
    """Allow loopback origins (any port); reject everything else when Origin is present."""
    if origin is None:
        return True
    origin = origin.strip()
    if origin == "null" or not origin:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if (
        parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return False
    host = (parts.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


class RateLimiter:
    """Per-token sliding-window limiter (bounded memory)."""

    def __init__(self, *, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(0.1, float(window_seconds))
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        moment = time.monotonic() if now is None else now
        cutoff = moment - self.window_seconds
        with self._lock:
            bucket = self._events.get(key)
            if bucket is None:
                bucket = deque()
                self._events[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry = max(0.1, bucket[0] + self.window_seconds - moment)
                return False, retry
            bucket.append(moment)
            if len(self._events) > 4096:
                stale = [
                    name for name, items in self._events.items() if not items or items[-1] <= cutoff
                ]
                for name in stale[:2048]:
                    self._events.pop(name, None)
            return True, 0.0


class _BoundHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        address_family: int,
        protocol: MCPProtocol,
        store: ContextOSStore,
        request_timeout: float,
        rate_limiter: RateLimiter,
        max_concurrency: int,
    ) -> None:
        self.address_family = address_family
        self.protocol_handler = protocol
        self.store = store
        self.request_timeout = request_timeout
        self.rate_limiter = rate_limiter
        self.slots = threading.BoundedSemaphore(max(1, max_concurrency))
        self.executor = ThreadPoolExecutor(
            max_workers=max(1, max_concurrency), thread_name_prefix="context-os-http"
        )
        super().__init__(server_address, handler)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.executor.shutdown(wait=False, cancel_futures=True)


class _Handler(BaseHTTPRequestHandler):
    server_version = f"{PRODUCT_NAME}/{PRODUCT_VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Silence default stderr access logging (paths only; bodies never logged).
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(
        self,
        status: int,
        payload: dict[str, Any] | None,
        headers: dict[str, str] | None = None,
    ) -> None:
        body = (
            b""
            if payload is None
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        try:
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            if payload is not None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client disconnected; closing the connection is the cancellation signal.
            pass
        self.close_connection = True

    def _send_rpc_error(self, error: RPCError, headers: dict[str, str] | None = None) -> None:
        status = http_status_for_error(error)
        payload = error.to_dict(None)
        self._send(status, payload, headers)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._send(
                200,
                {
                    "status": "ok",
                    "server": PRODUCT_NAME,
                    "version": PRODUCT_VERSION,
                    "transport": "streamable-http",
                    "protocol": PROTOCOL_VERSION,
                },
            )
            return
        if path == "/mcp":
            self._send(
                405,
                _error_payload(
                    INVALID_REQUEST, "Streamable HTTP GET is not supported; use POST /mcp"
                ),
                {"Allow": "POST"},
            )
            return
        self._send(404, _error_payload(INVALID_REQUEST, "Not found"))

    def do_DELETE(self) -> None:  # noqa: N802
        self._send(
            405,
            _error_payload(INVALID_REQUEST, "Protocol sessions are not supported; use POST /mcp"),
            {"Allow": "POST"},
        )

    def do_PUT(self) -> None:  # noqa: N802
        self._send(405, _error_payload(INVALID_REQUEST, "Method not allowed"), {"Allow": "POST"})

    def do_PATCH(self) -> None:  # noqa: N802
        self._send(405, _error_payload(INVALID_REQUEST, "Method not allowed"), {"Allow": "POST"})

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(405, _error_payload(INVALID_REQUEST, "Method not allowed"), {"Allow": "POST"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except Exception as error:  # noqa: BLE001 - never leak internals
            logger.error("context_os http handler error: %s", type(error).__name__)
            try:
                self._send(500, _error_payload(-32603, "Internal error"))
            except Exception:  # noqa: BLE001
                pass

    def _handle_post(self) -> None:
        server: _BoundHTTPServer = self.server  # type: ignore[assignment]
        path = urlsplit(self.path).path
        if path != "/mcp":
            self._send(404, _error_payload(INVALID_REQUEST, "Not found"))
            return
        # DNS-rebinding defense: validate Origin before auth or body work.
        origin = self.headers.get("Origin")
        if origin is not None and not origin_allowed(origin):
            self._send(
                403,
                _error_payload(ERROR_FORBIDDEN, "Origin is not allowed for this local MCP server"),
            )
            return
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send(
                415,
                _error_payload(INVALID_REQUEST, "Content-Type must be application/json"),
            )
            return
        # Bearer authentication is required for every /mcp request.
        authorization = self.headers.get("Authorization")
        token_value = ""
        if authorization:
            parts = authorization.strip().split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                token_value = parts[1].strip()
        if not token_value:
            self._send(
                401,
                _error_payload(
                    ERROR_AUTH_REQUIRED,
                    "Authentication required: send Authorization: Bearer <token>",
                ),
                {"WWW-Authenticate": 'Bearer realm="machina-context-os"'},
            )
            return
        try:
            record = server.store.verify_token(token_value)
        except Exception:  # noqa: BLE001 - fail closed on store errors
            record = None
        if record is None:
            self._send(
                401,
                _error_payload(ERROR_AUTH_REQUIRED, "Invalid, expired, or revoked bearer token"),
                {"WWW-Authenticate": 'Bearer realm="machina-context-os", error="invalid_token"'},
            )
            return
        # Per-token rate limit.
        allowed, retry_after = server.rate_limiter.check(str(record.get("token_id", "")))
        if not allowed:
            self._send(
                429,
                _error_payload(ERROR_RATE_LIMITED, "Rate limit exceeded; retry later"),
                {"Retry-After": str(int(max(1.0, retry_after)))},
            )
            return
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._send(411, _error_payload(INVALID_REQUEST, "Content-Length header is required"))
            return
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if transfer_encoding and transfer_encoding != "identity":
            self._send(400, _error_payload(INVALID_REQUEST, "Transfer-Encoding is not supported"))
            return
        try:
            content_length = int(length_header)
        except ValueError:
            self._send(400, _error_payload(INVALID_REQUEST, "Invalid Content-Length"))
            return
        if content_length < 0:
            self._send(400, _error_payload(INVALID_REQUEST, "Invalid Content-Length"))
            return
        if content_length > MAX_BODY_BYTES:
            self._send(
                413,
                _error_payload(
                    ERROR_PAYLOAD_TOO_LARGE,
                    f"Request body exceeds the {MAX_BODY_BYTES}-byte limit",
                ),
            )
            return
        if not server.slots.acquire(blocking=False):
            self._send(
                503,
                _error_payload(
                    ERROR_SERVICE_UNAVAILABLE, "Server is at its concurrency limit; retry later"
                ),
                {"Retry-After": "1"},
            )
            return
        try:
            raw = self.rfile.read(content_length) if content_length else b""
            if len(raw) != content_length:
                self._send(400, _error_payload(PARSE_ERROR, "Incomplete request body"))
                return
            try:
                body = server.protocol_handler.parse_json(raw)
            except RPCError as error:
                self._send_rpc_error(error)
                return
            # Validate transport headers against the body before dispatch.
            try:
                server.protocol_handler.validate_http_request(body, self.headers)
            except RPCError as error:
                request_id = body.get("id") if isinstance(body, dict) else None
                if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
                    request_id = None
                payload = error.to_dict(request_id)
                self._send(http_status_for_error(error), payload)
                return
            if isinstance(body, dict) and "id" not in body:
                # Notification: validate shape via protocol, then accept.
                outcome = server.protocol_handler.handle_message(
                    body, token=record, transport="http"
                )
                if outcome.response is not None:
                    self._send(outcome.http_status, outcome.response)
                else:
                    self._send(202, None)
                return
            cancel_event = threading.Event()
            future = server.executor.submit(
                server.protocol_handler.handle_message,
                body,
                token=record,
                transport="http",
                cancel_event=cancel_event,
            )
            try:
                outcome = future.result(timeout=server.request_timeout)
            except TimeoutError:
                cancel_event.set()
                future.cancel()
                request_id = body.get("id") if isinstance(body, dict) else None
                if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
                    request_id = None
                err = RPCError(
                    ERROR_REQUEST_TIMEOUT,
                    "Request timed out",
                    data={"error": {"code": "timeout", "timeout_seconds": server.request_timeout}},
                    http_status=504,
                )
                self._send(504, err.to_dict(request_id))
                return
            if outcome.response is None:
                self._send(202, None)
                return
            self._send(outcome.http_status, outcome.response)
        finally:
            server.slots.release()


def create_http_server(
    protocol: MCPProtocol,
    store: ContextOSStore,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    rate_limit_requests: int = DEFAULT_RATE_LIMIT_REQUESTS,
    rate_limit_window: float = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
) -> _BoundHTTPServer:
    """Create (but do not start) the loopback Streamable HTTP server."""
    bind_host = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    limiter = RateLimiter(max_requests=rate_limit_requests, window_seconds=rate_limit_window)
    return _BoundHTTPServer(
        (bind_host, int(port)),
        _Handler,
        address_family=family,
        protocol=protocol,
        store=store,
        request_timeout=float(request_timeout),
        rate_limiter=limiter,
        max_concurrency=int(max_concurrency),
    )
