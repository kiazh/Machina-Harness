#!/usr/bin/env python3
"""Loopback-only OpenAI-compatible mock provider for harness benchmarks.

The server implements just enough of the OpenAI chat-completions surface for
Machina and OpenCode to complete scripted model steps:

* ``POST /v1/chat/completions`` with ``stream: false`` returns one assistant
  message and a usage object.
* The same endpoint with ``stream: true`` returns a valid SSE event stream,
  including the final usage chunk when ``stream_options.include_usage`` is set.
* Assistant messages may contain OpenAI-style tool calls, either as one
  non-streaming message or as streamed ``delta.tool_calls`` fragments.
* ``GET /v1/models`` advertises the configured model for providers that probe
  the catalog.
* Every chat request body is appended to a JSONL log before the response is
  written, so a benchmark can recover the exact model-facing payload.

A server may be given a fixed ``text`` response (the first-request benchmark)
or a deterministic ``script`` of :class:`ScriptedTurn` steps. Script steps are
served only to tool-bearing requests whose body contains ``script_marker``;
auxiliary calls (session titles, memory extraction) receive ``fallback_text``
and never consume a step. This keeps multi-step tool loops reproducible even
when a harness emits side requests.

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
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DEFAULT_TEXT = "# Head-to-Head Benchmark Fixture"
DEFAULT_FALLBACK_TEXT = "Mock auxiliary response."
DEFAULT_MODEL = "mock"


@dataclass(frozen=True)
class ScriptedToolCall:
    """One OpenAI-style function call served by a scripted turn."""

    name: str
    arguments: dict[str, Any] | str
    call_id: str | None = None

    def arguments_text(self) -> str:
        if isinstance(self.arguments, str):
            return self.arguments
        return json.dumps(self.arguments, separators=(",", ":"), ensure_ascii=False)


def _output_text(content: str | None, tool_calls: tuple[ScriptedToolCall, ...]) -> str:
    """Text counted as assistant output for benchmark accounting."""
    parts = [content or ""]
    for call in tool_calls:
        parts.append(call.name)
        parts.append(call.arguments_text())
    return "\n".join(parts)


@dataclass(frozen=True)
class ScriptedTurn:
    """One assistant response in a deterministic mock script.

    ``content`` is optional for tool-call steps. The finish reason is derived:
    ``tool_calls`` when calls are present, otherwise ``stop``.
    """

    content: str | None = None
    tool_calls: tuple[ScriptedToolCall, ...] = ()

    @property
    def finish_reason(self) -> str:
        return "tool_calls" if self.tool_calls else "stop"

    def output_text(self) -> str:
        return _output_text(self.content, self.tool_calls)


@dataclass(frozen=True)
class _Plan:
    content: str | None
    tool_calls: tuple[ScriptedToolCall, ...]
    finish_reason: str
    script_index: int | None
    script_matched: bool
    script_exhausted: bool

    def output_text(self) -> str:
        return _output_text(self.content, self.tool_calls)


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

        if self._mock().delay_seconds:
            time.sleep(self._mock().delay_seconds)
        plan = self._mock().plan_for(body, body_text)
        record = self._mock().record_request(
            path=path, body=body, body_text=body_text, headers=dict(self.headers)
        )
        tool_calls = self._mock().tool_calls_payload(plan, record["sequence"])
        self._mock().record_response(record, plan)
        model = str(body.get("model") or record["request_id"])
        prompt_chars = sum(
            len(_message_text(message.get("content")))
            for message in body.get("messages", [])
            if isinstance(message, dict)
        )
        usage = _usage_for(plan.output_text(), prompt_chars)
        created = int(time.time())

        if body.get("stream"):
            self._send_sse(
                self._mock().stream_body(
                    model=model,
                    created=created,
                    usage=usage,
                    body=body,
                    content=plan.content,
                    tool_calls=tool_calls,
                    finish_reason=plan.finish_reason,
                )
            )
        else:
            message: dict[str, Any] = {
                "role": "assistant",
                "content": plan.content
                if plan.content is not None
                else (None if tool_calls else ""),
            }
            if tool_calls:
                message["tool_calls"] = tool_calls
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
                            "message": message,
                            "finish_reason": plan.finish_reason,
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
        script: list[ScriptedTurn] | tuple[ScriptedTurn, ...] | None = None,
        script_marker: str | None = None,
        fallback_text: str = DEFAULT_FALLBACK_TEXT,
        delay_seconds: float = 0.0,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("the mock provider binds loopback only")
        if script is not None and not script:
            raise ValueError("a mock script must contain at least one turn")
        if script is not None and script_marker is not None and not script_marker:
            raise ValueError("script_marker must be a non-empty string when set")
        self.log_path = Path(log_path)
        self.host = host
        self.model = model
        self.text = text
        self.script: tuple[ScriptedTurn, ...] | None = tuple(script) if script is not None else None
        self.script_marker = script_marker
        self.fallback_text = fallback_text
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.records: list[dict[str, Any]] = []
        self.responses: list[dict[str, Any]] = []
        self.script_exhausted = 0
        self._script_index = 0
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
        return f"http://{self.host}:{self.port}"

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

    @property
    def script_progress(self) -> int:
        with self._lock:
            return self._script_index

    def plan_for(self, body: dict[str, Any], body_text: str) -> _Plan:
        """Choose the fixed or scripted response for one request.

        Script steps are consumed only by tool-bearing requests that carry the
        configured marker. Everything else gets ``fallback_text``. Exhausting
        a script returns the fallback too, but increments a counter so a
        benchmark can fail the task instead of silently accepting extra turns.
        """
        if self.script is None:
            return _Plan(
                content=self.text,
                tool_calls=(),
                finish_reason="stop",
                script_index=None,
                script_matched=False,
                script_exhausted=False,
            )
        tools = body.get("tools")
        tool_bearing = isinstance(tools, list) and bool(tools)
        marker_present = self.script_marker is None or self.script_marker in body_text
        if not (tool_bearing and marker_present):
            return _Plan(
                content=self.fallback_text,
                tool_calls=(),
                finish_reason="stop",
                script_index=None,
                script_matched=False,
                script_exhausted=False,
            )
        with self._lock:
            if self._script_index >= len(self.script):
                self.script_exhausted += 1
                return _Plan(
                    content=self.fallback_text,
                    tool_calls=(),
                    finish_reason="stop",
                    script_index=None,
                    script_matched=True,
                    script_exhausted=True,
                )
            index = self._script_index
            self._script_index += 1
            turn = self.script[index]
        return _Plan(
            content=turn.content,
            tool_calls=turn.tool_calls,
            finish_reason=turn.finish_reason,
            script_index=index,
            script_matched=True,
            script_exhausted=False,
        )

    def tool_calls_payload(self, plan: _Plan, sequence: int) -> list[dict[str, Any]]:
        """Materialize stable OpenAI tool-call objects for one response."""
        payload: list[dict[str, Any]] = []
        for index, call in enumerate(plan.tool_calls):
            payload.append(
                {
                    "id": call.call_id or f"call_mock_{sequence}_{index}",
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments_text(),
                    },
                }
            )
        return payload

    def record_response(self, record: dict[str, Any], plan: _Plan) -> None:
        """Keep the served response for output-token accounting."""
        with self._lock:
            self.responses.append(
                {
                    "sequence": record["sequence"],
                    "request_id": record["request_id"],
                    "script_index": plan.script_index,
                    "script_matched": plan.script_matched,
                    "script_exhausted": plan.script_exhausted,
                    "finish_reason": plan.finish_reason,
                    "content": plan.content,
                    "tool_calls": [
                        {
                            "name": call.name,
                            "arguments": call.arguments_text(),
                        }
                        for call in plan.tool_calls
                    ],
                    "output_text": plan.output_text(),
                }
            )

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
        self,
        *,
        model: str,
        created: int,
        usage: dict[str, int],
        body: dict[str, Any],
        content: str | None,
        tool_calls: list[dict[str, Any]],
        finish_reason: str,
    ) -> bytes:
        """Build a complete SSE response for one assistant turn."""
        events: list[dict[str, Any]] = []
        first = True

        def event(delta: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
            return {
                "id": f"chatcmpl-mock-stream-{created}",
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            }

        text = content or ""
        for start in range(0, len(text), 12):
            delta: dict[str, Any] = {"content": text[start : start + 12]}
            if first:
                delta["role"] = "assistant"
                first = False
            events.append(event(delta))
        for index, call in enumerate(tool_calls):
            delta = {
                "tool_calls": [
                    {
                        "index": index,
                        "id": call["id"],
                        "type": "function",
                        "function": {"name": call["function"]["name"], "arguments": ""},
                    }
                ]
            }
            if first:
                delta["role"] = "assistant"
                first = False
            events.append(event(delta))
            arguments = call["function"]["arguments"]
            for start in range(0, len(arguments), 24):
                events.append(
                    event(
                        {
                            "tool_calls": [
                                {
                                    "index": index,
                                    "function": {"arguments": arguments[start : start + 24]},
                                }
                            ]
                        }
                    )
                )
        if first:
            events.append(event({"role": "assistant", "content": ""}))
        events.append(event({}, reason=finish_reason))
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
