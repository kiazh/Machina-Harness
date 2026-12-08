#!/usr/bin/env python3
"""Loopback-only OpenAI-compatible mock provider for harness benchmarks.

The server implements just enough of the OpenAPI chat-completions surface for
Machina and OpenCode to complete their first model step:

* ``POST /v1/chat/completions`` with ``stream: false`` returns one fixed
  assistant message and a usage object.
* The same endpoint with ``stream: true`` returns a valid SSE event stream,
  including the final usage chunk when ``stream_options.include_usage`` is set.
* ``GET /v1/models`` advertises the configured model for providers that probe
  the catalog.
* Every chat request body is appended to a JSONL log before the response is
  written, so a benchmark can recover the exact model-facing payload.

It never contacts another host. Bind it to ``127.0.0.1`` and pass port ``0``
to let the OS choose a free port.

Run standalone::

    python tools/mock_openai_provider.py --log /tmp/requests.jsonl

The process prints the bound URL on stdout and serves until interrupted.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DEFAULT_TEXT = "# Head-to-Head Benchmark Fixture"
DEFAULT_MODEL = "mock"


def _usage_for(text: str, prompt_chars: int) -> dict[str, int]:
    """A deterministic, deliberately approximate usage object.

    The mock has no tokenizer dependency. The benchmark counts the logged
    prompt itself; this usage block exists only because OpenAI-compatible
    clients expect one.
    """
    prompt_tokens = max(1, prompt_chars // 4)
    completion_tokens = max(1, len(text) // 4)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _message_text(content: Any) -> str:
    """Flatten string or content-part message content into text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                value = part.get("text")
                if isinstance(value, str):
                    parts.append(value)
        return "".join(parts)
    return ""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MachinaMockOpenAI/1.0"

    # Set by ``MockProviderServer`` on the underlying ``HTTPServer`` instance.
    def _mock(self) -> MockProviderServer:
        return self.server.mock  # type: ignore[attr-defined, no-any-return]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep the mock quiet; benchmark stdout is the report.
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _send_sse(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _read_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("/v1/models", "/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": self._mock().model,
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "mock",
                        }
                    ],
                },
            )
            return
        if path in ("/health", "/healthz"):
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"error": {"message": f"unknown path {path}", "type": "not_found"}})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        if path != "/v1/chat/completions":
            self._send_json(
                404, {"error": {"message": f"unknown path {path}", "type": "not_found"}}
            )
            return
        raw = self._read_body()
        try:
            body_text = raw.decode("utf-8")
            body = json.loads(body_text) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self._send_json(
                400,
                {
                    "error": {
                        "message": f"invalid JSON body: {error}",
                        "type": "invalid_request_error",
                    }
                },
            )
            return
        if not isinstance(body, dict):
            self._send_json(
                400,
                {"error": {"message": "body must be an object", "type": "invalid_request_error"}},
            )
            return

        record = self._mock().record_request(
            path=path, body=body, body_text=body_text, headers=dict(self.headers)
        )
        model = str(body.get("model") or record["request_id"])
        prompt_chars = len(
            _message_text(
                next(
                    (
                        message.get("content")
                        for message in body.get("messages", [])
                        if isinstance(message, dict) and message.get("role") == "system"
                    ),
                    "",
                )
            )
        )
        prompt_chars += sum(
            len(_message_text(message.get("content")))
            for message in body.get("messages", [])
            if isinstance(message, dict) and message.get("role") != "system"
        )
        usage = _usage_for(self._mock().text, prompt_chars)
        created = int(time.time())

        if body.get("stream"):
            self._send_sse(
                self._mock().stream_body(model=model, created=created, usage=usage, body=body)
            )
        else:
            self._send_json(
                200,
                {
                    "id": record["request_id"],
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": self._mock().text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": usage,
                },
            )

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True


class MockProviderServer:
    """A running mock provider plus the request bodies it observed."""

    def __init__(
        self,
        log_path: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        model: str = DEFAULT_MODEL,
        text: str = DEFAULT_TEXT,
    ) -> None:
        self.log_path = Path(log_path)
        self.host = host
        self.model = model
        self.text = text
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._sequence = 0
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.mock = self  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{host}:{self.port}"

    def start(self) -> MockProviderServer:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("", encoding="utf-8")
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="mock-openai-provider",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def mark(self) -> int:
        """Return a cursor into the request log for a later slice."""
        with self._lock:
            return len(self.records)

    def records_since(self, mark: int) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.records[mark:])

    def record_request(
        self,
        *,
        path: str,
        body: dict[str, Any],
        body_text: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
            request_id = f"chatcmpl-mock-{sequence}"
            safe_headers = {
                key: value
                for key, value in headers.items()
                if key.lower() in {"content-type", "user-agent", "accept", "accept-encoding"}
            }
            record = {
                "sequence": sequence,
                "request_id": request_id,
                "timestamp": time.time(),
                "path": path,
                "stream": bool(body.get("stream")),
                "model": body.get("model"),
                "headers": safe_headers,
                "body": body,
                "body_text": body_text,
            }
            self.records.append(record)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
        return record

    def stream_body(
        self, *, model: str, created: int, usage: dict[str, int], body: dict[str, Any]
    ) -> bytes:
        """Build a complete SSE response for one assistant text message."""
        events: list[dict[str, Any]] = []
        pieces = [self.text[i : i + 12] for i in range(0, len(self.text), 12)] or [""]
        for index, piece in enumerate(pieces):
            delta: dict[str, Any] = {"content": piece}
            if index == 0:
                delta["role"] = "assistant"
            events.append(
                {
                    "id": f"chatcmpl-mock-stream-{created}",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            )
        events.append(
            {
                "id": f"chatcmpl-mock-stream-{created}",
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        )
        stream_options = body.get("stream_options")
        include_usage = isinstance(stream_options, dict) and bool(
            stream_options.get("include_usage")
        )
        if include_usage:
            events.append(
                {
                    "id": f"chatcmpl-mock-stream-{created}",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [],
                    "usage": usage,
                }
            )
        chunks = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode() for event in events]
        chunks.append(b"data: [DONE]\n\n")
        return b"".join(chunks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="Bind port (default: ephemeral)")
    parser.add_argument("--log", type=Path, required=True, help="JSONL request log path")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model id to advertise")
    parser.add_argument("--text", default=DEFAULT_TEXT, help="Fixed assistant response text")
    args = parser.parse_args(argv)

    server = MockProviderServer(
        args.log,
        host=args.host,
        port=args.port,
        model=args.model,
        text=args.text,
    ).start()
    print(server.base_url, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
