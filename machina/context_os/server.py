"""Standalone Context OS MCP server entry point (stdio + Streamable HTTP).

Usage::

    python -m machina.context_os.server --transport stdio --store ~/.machina/context-os/store/context_os.sqlite3
    python -m machina.context_os.server --transport http --host 127.0.0.1 --port 8765 --token-file ~/.machina/context-os/token

The stdio transport requires no token (local process boundary); the HTTP
transport always requires a paired bearer token and defaults to loopback.
Diagnostics go to stderr only; stdout (stdio) carries exclusively MCP messages.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, BinaryIO

from machina.context_os import PRODUCT_NAME, PRODUCT_VERSION
from machina.context_os.config import resolve_config, write_private_file
from machina.context_os.constants import (
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ERROR_PAYLOAD_TOO_LARGE,
    INVALID_REQUEST,
    LOOPBACK_HOSTS,
    MAX_BODY_BYTES,
    MAX_LINE_BYTES,
    MAX_REQUEST_TIMEOUT_SECONDS,
    MIN_REQUEST_TIMEOUT_SECONDS,
    PROTOCOL_VERSION,
    TOOL_NAMES,
)
from machina.context_os.http_server import create_http_server
from machina.context_os.protocol import MCPProtocol, RPCError, header_base64_decode  # noqa: F401
from machina.context_os.store import ContextOSStore, StoreError
from machina.context_os.tools import ToolDispatcher

logger = logging.getLogger("machina.context_os.server")

__all__ = ["build_parser", "main", "run_http", "run_stdio", "validate_host"]

_EOF = object()
_OVERSIZED = object()
_BLANK = object()


def validate_host(host: str, *, allow_non_loopback: bool = False) -> str:
    if host == "localhost":
        host = "127.0.0.1"
    if host in LOOPBACK_HOSTS or host in ("127.0.0.1", "::1"):
        return host
    if not allow_non_loopback:
        raise ValueError(
            f"refusing to bind non-loopback host {host!r}; Context OS defaults to local-only. "
            "Use a loopback bind behind a TLS reverse proxy, or explicitly pass --allow-non-loopback."
        )
    return host


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="machina-context-os",
        description=f"{PRODUCT_NAME} {PRODUCT_VERSION} — stateless MCP {PROTOCOL_VERSION} context server",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default=None,
        help="Transport (default: config or stdio)",
    )
    parser.add_argument("--store", default=None, help="Local SQLite store file or directory")
    parser.add_argument("--project", default=None, help="Default project scope label")
    parser.add_argument("--session", default=None, help="Default session scope label")
    parser.add_argument(
        "--host", default=None, help=f"HTTP bind host (default {DEFAULT_HTTP_HOST})"
    )
    parser.add_argument(
        "--port", type=int, default=None, help=f"HTTP port (default {DEFAULT_HTTP_PORT})"
    )
    parser.add_argument(
        "--port-file", default=None, help="Write the bound HTTP port to this file after bind"
    )
    parser.add_argument(
        "--token-file", default=None, help="Path to a 0600 bearer token file (HTTP mode)"
    )
    parser.add_argument("--config", default=None, help="Path to a Context OS config.json")
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        help="Per-request timeout in seconds (0.5-120)",
    )
    parser.add_argument(
        "--rate-limit",
        type=int,
        default=DEFAULT_RATE_LIMIT_REQUESTS,
        help="HTTP requests per token per window",
    )
    parser.add_argument(
        "--rate-window",
        type=float,
        default=DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
        help="HTTP rate-limit window in seconds",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=DEFAULT_MAX_CONCURRENCY,
        help="Maximum concurrent HTTP/tool requests",
    )
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Explicitly allow binding HTTP to a non-loopback interface (keep bearer auth and use TLS)",
    )
    parser.add_argument(
        "--version", action="store_true", help="Print server version and protocol, then exit"
    )
    parser.add_argument(
        "--check", action="store_true", help="Validate configuration/store and exit without serving"
    )
    return parser


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("machina.context_os")
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    root.propagate = False


def _load_token(token_file: str | None, explicit: str | None = None) -> str:
    path = token_file or os.environ.get("MACHINA_CONTEXT_OS_TOKEN_FILE")
    if not path:
        raise ValueError("HTTP transport requires --token-file (or MACHINA_CONTEXT_OS_TOKEN_FILE)")
    token_path = Path(path).expanduser()
    if not token_path.is_file():
        raise ValueError(f"token file not found: {token_path}")
    try:
        mode = token_path.stat().st_mode & 0o777
        if mode & 0o077:
            raise ValueError(
                f"token file {token_path} is accessible by group/others; chmod 600 it first"
            )
    except OSError as error:
        raise ValueError(f"cannot inspect token file: {error}") from None
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("token file is empty")
    return token


def _error_response(
    request_id: Any, code: int, message: str, data: Any = None, http_status: int = 400
) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        payload["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": payload}


def _pending_key(request_id: Any) -> str:
    return json.dumps(request_id, sort_keys=True)


# ── stdio ────────────────────────────────────────────────────────────────────


def _read_next(stdin: BinaryIO) -> Any:
    line = stdin.readline(MAX_LINE_BYTES + 2)
    if line == b"" or line is None:
        return _EOF
    if not line.strip():
        return _BLANK
    if len(line) > MAX_LINE_BYTES and not line.endswith(b"\n"):
        # Drain the oversized line without buffering it, then report the error.
        while True:
            chunk = stdin.readline(65536)
            if not chunk or chunk.endswith(b"\n"):
                break
        return _OVERSIZED
    return line


async def run_stdio(
    protocol: MCPProtocol,
    *,
    token: dict[str, Any] | None = None,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Serve newline-delimited JSON-RPC on stdio until EOF; supports cancellation."""
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    write_lock = asyncio.Lock()
    pending: dict[str, tuple[asyncio.Task[Any], threading.Event]] = {}
    cancelled_by_client: set[str] = set()

    async def write_message(payload: dict[str, Any]) -> None:
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )

        def _write() -> None:
            try:
                out_stream.write(line)
                out_stream.flush()
            except (BrokenPipeError, OSError):
                pass

        async with write_lock:
            await asyncio.to_thread(_write)

    async def handle_request(message: dict[str, Any], cancel_event: threading.Event) -> None:
        request_id = message.get("id")
        key = _pending_key(request_id)
        try:
            call = asyncio.to_thread(
                protocol.handle_message,
                message,
                token=token,
                transport="stdio",
                cancel_event=cancel_event,
            )
            try:
                outcome = await asyncio.wait_for(call, timeout=request_timeout)
            except TimeoutError:
                cancel_event.set()
                if key in cancelled_by_client:
                    return
                await write_message(
                    _error_response(
                        request_id,
                        -31008,
                        "Request timed out",
                        {"error": {"code": "timeout", "timeout_seconds": request_timeout}},
                        504,
                    )
                )
                return
            except asyncio.CancelledError:
                cancel_event.set()
                raise
            if cancel_event.is_set():
                return
            if outcome.response is not None:
                await write_message(outcome.response)
        finally:
            cancelled_by_client.discard(key)
            current = pending.get(key)
            if current is not None and current[0] is asyncio.current_task():
                pending.pop(key, None)

    def _spawn_task(message: dict[str, Any], cancel_event: threading.Event) -> None:
        task = asyncio.create_task(handle_request(message, cancel_event))
        pending[_pending_key(message["id"])] = (task, cancel_event)
        task.add_done_callback(lambda _t: None)

    completed_input = False
    try:
        while True:
            item = await asyncio.to_thread(_read_next, in_stream)
            if item is _EOF:
                completed_input = True
                break
            if item is _BLANK:
                continue
            if item is _OVERSIZED:
                await write_message(
                    _error_response(
                        None,
                        ERROR_PAYLOAD_TOO_LARGE,
                        f"Message exceeds the {MAX_BODY_BYTES}-byte line limit",
                    )
                )
                continue
            try:
                message = protocol.parse_json(item)
            except RPCError as error:
                await write_message(error.to_dict(None))
                continue
            if not isinstance(message, dict):
                outcome = protocol.handle_message(message, token=token, transport="stdio")
                if outcome.response is not None:
                    await write_message(outcome.response)
                continue
            method = message.get("method")
            if method == "notifications/cancelled" and "id" not in message:
                params = message.get("params") if isinstance(message.get("params"), dict) else {}
                cancel_id = params.get("requestId")
                if isinstance(cancel_id, (str, int)) and not isinstance(cancel_id, bool):
                    entry = pending.get(_pending_key(cancel_id))
                    if entry is not None:
                        task, cancel_event = entry
                        cancelled_by_client.add(_pending_key(cancel_id))
                        cancel_event.set()
                        task.cancel()
                continue
            if "id" not in message:
                # Other notifications are accepted silently (no response).
                if isinstance(method, str):
                    protocol.handle_message(message, token=token, transport="stdio")
                continue
            request_id = message.get("id")
            if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
                outcome = protocol.handle_message(message, token=token, transport="stdio")
                if outcome.response is not None:
                    await write_message(outcome.response)
                continue
            key = _pending_key(request_id)
            if key in pending:
                await write_message(
                    _error_response(request_id, INVALID_REQUEST, "Duplicate in-flight request id")
                )
                continue
            cancel_event = threading.Event()
            _spawn_task(message, cancel_event)
    finally:
        if completed_input:
            # Input closed: finish in-flight requests (each bounded by its own
            # timeout) so a client that half-closes stdin still receives replies.
            tasks = [task for task, _ in list(pending.values())]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        else:
            for task, cancel_event in list(pending.values()):
                cancel_event.set()
                task.cancel()
            if pending:
                await asyncio.gather(
                    *(task for task, _ in pending.values()), return_exceptions=True
                )
    return 0


# ── HTTP ─────────────────────────────────────────────────────────────────────


def run_http(
    protocol: MCPProtocol,
    store: ContextOSStore,
    *,
    host: str = DEFAULT_HTTP_HOST,
    port: int = DEFAULT_HTTP_PORT,
    token_file: str | None = None,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    rate_limit: int = DEFAULT_RATE_LIMIT_REQUESTS,
    rate_window: float = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    allow_non_loopback: bool = False,
    port_file: str | None = None,
) -> int:
    bind_host = validate_host(host, allow_non_loopback=allow_non_loopback)
    if not token_file and not os.environ.get("MACHINA_CONTEXT_OS_TOKEN_FILE"):
        raise ValueError(
            "HTTP transport requires --token-file (pair a token with `machina context-os pair`)"
        )
    # Fail fast if the token file is missing or loose before binding a socket.
    _load_token(token_file)
    if not (MIN_REQUEST_TIMEOUT_SECONDS <= request_timeout <= MAX_REQUEST_TIMEOUT_SECONDS):
        raise ValueError(
            f"request_timeout must be between {MIN_REQUEST_TIMEOUT_SECONDS} and {MAX_REQUEST_TIMEOUT_SECONDS}s"
        )
    server = create_http_server(
        protocol,
        store,
        host=bind_host,
        port=port,
        request_timeout=request_timeout,
        rate_limit_requests=rate_limit,
        rate_limit_window=rate_window,
        max_concurrency=max_concurrency,
    )
    actual_host, actual_port = server.server_address[0], server.server_address[1]
    if port_file:
        write_private_file(port_file, f"{actual_port}\n", mode=0o600)
    sys.stderr.write(
        f"{PRODUCT_NAME} {PRODUCT_VERSION}: listening on http://{actual_host}:{actual_port}/mcp "
        f"(stateless MCP {PROTOCOL_VERSION}; bearer auth required)\n"
    )
    sys.stderr.flush()
    stop_requested = threading.Event()

    def _stop(*_args: Any) -> None:
        if not stop_requested.is_set():
            stop_requested.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except ValueError:
        pass
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    return 0


# ── CLI entry ────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    _configure_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"{PRODUCT_NAME} {PRODUCT_VERSION} (MCP {PROTOCOL_VERSION}, tools={len(TOOL_NAMES)})")
        return 0
    if args.config:
        os.environ["MACHINA_CONTEXT_OS_CONFIG"] = args.config
    cfg = resolve_config(
        store=args.store,
        project=args.project,
        session=args.session,
        transport=args.transport,
        host=args.host,
        port=args.port,
    )
    transport = str(cfg.get("transport") or "stdio").lower()
    if transport not in ("stdio", "http"):
        sys.stderr.write(f"error: unsupported transport {transport!r} (use stdio or http)\n")
        return 2
    try:
        store = ContextOSStore(cfg["store_path"])
        dispatcher = ToolDispatcher(
            store,
            local_project=str(cfg.get("project") or "local"),
            local_session=str(cfg.get("session") or "default"),
        )
        protocol = MCPProtocol(dispatcher)
        if args.check:
            doctor = store.doctor()
            print(
                json.dumps(
                    {
                        "ok": doctor["ok"],
                        "store": str(store.path),
                        "transport": transport,
                        "project": cfg.get("project"),
                        "session": cfg.get("session"),
                        "tools": list(TOOL_NAMES),
                        "protocol": PROTOCOL_VERSION,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0 if doctor["ok"] else 1
        if transport == "stdio":
            return asyncio.run(run_stdio(protocol, request_timeout=args.request_timeout))
        return run_http(
            protocol,
            store,
            host=str(cfg.get("host") or DEFAULT_HTTP_HOST),
            port=int(cfg.get("port") or DEFAULT_HTTP_PORT),
            token_file=args.token_file,
            request_timeout=args.request_timeout,
            rate_limit=args.rate_limit,
            rate_window=args.rate_window,
            max_concurrency=args.max_concurrency,
            allow_non_loopback=args.allow_non_loopback,
            port_file=args.port_file,
        )
    except StoreError as error:
        sys.stderr.write(f"error: {error.code}: {error.message}\n")
        return 1
    except ValueError as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
