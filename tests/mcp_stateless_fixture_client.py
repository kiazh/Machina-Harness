"""Reference raw MCP 2026-07-28 client helpers (HTTP POST + SSE parsing)."""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any

import httpx

PROTOCOL_VERSION = "2026-07-28"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"


def modern_meta(
    *,
    version: str = PROTOCOL_VERSION,
    tasks: bool = False,
    client_name: str = "machina-reference-client",
) -> dict[str, Any]:
    capabilities: dict[str, Any] = {}
    if tasks:
        capabilities["extensions"] = {TASKS_EXTENSION: {}}
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": client_name, "version": "1.0.0"},
        "io.modelcontextprotocol/clientCapabilities": capabilities,
    }


def modern_headers(
    method: str,
    *,
    version: str = PROTOCOL_VERSION,
    name: str | None = None,
    include_protocol: bool = True,
    include_method: bool = True,
    include_name: bool = True,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if include_protocol:
        headers["MCP-Protocol-Version"] = version
    if include_method:
        headers["Mcp-Method"] = method
    if name is not None and include_name:
        headers["Mcp-Name"] = name
    headers.update(extra or {})
    return headers


def parse_http_body(response: httpx.Response) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in response.text.splitlines():
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload:
                    return json.loads(payload)
        raise AssertionError("SSE response contained no data frame")
    return response.json()


def post_jsonrpc(
    client: httpx.Client,
    url: str,
    method: str,
    *,
    params: dict[str, Any] | None = None,
    request_id: int | None = 1,
    headers: dict[str, str] | None = None,
    version: str = PROTOCOL_VERSION,
    tasks: bool = False,
) -> tuple[httpx.Response, dict[str, Any] | None]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        body["id"] = request_id
    if params is not None:
        body["params"] = params
    response = client.post(
        url,
        json=body,
        headers=headers or modern_headers(method, version=version),
    )
    if not response.content:
        return response, None
    return response, parse_http_body(response)


def discover(
    client: httpx.Client, url: str, *, request_id: int = 1, version: str = PROTOCOL_VERSION
):
    return post_jsonrpc(
        client,
        url,
        "server/discover",
        params={"_meta": modern_meta(version=version)},
        request_id=request_id,
        headers=modern_headers("server/discover", version=version),
        version=version,
    )


def list_tools(
    client: httpx.Client, url: str, *, request_id: int = 2, version: str = PROTOCOL_VERSION
):
    return post_jsonrpc(
        client,
        url,
        "tools/list",
        params={"_meta": modern_meta(version=version)},
        request_id=request_id,
        headers=modern_headers("tools/list", version=version),
        version=version,
    )


def call_tool(
    client: httpx.Client,
    url: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    request_id: int = 3,
    tasks: bool = False,
    version: str = PROTOCOL_VERSION,
    input_responses: dict[str, Any] | None = None,
    request_state: str | None = None,
):
    params: dict[str, Any] = {
        "name": name,
        "arguments": arguments or {},
        "_meta": modern_meta(version=version, tasks=tasks),
    }
    if input_responses is not None:
        params["inputResponses"] = input_responses
    if request_state is not None:
        params["requestState"] = request_state
    return post_jsonrpc(
        client,
        url,
        "tools/call",
        params=params,
        request_id=request_id,
        headers=modern_headers("tools/call", name=name, version=version),
        version=version,
        tasks=tasks,
    )


def tasks_request(
    client: httpx.Client,
    url: str,
    method: str,
    task_id: str,
    *,
    request_id: int = 4,
    input_responses: dict[str, Any] | None = None,
):
    params: dict[str, Any] = {"taskId": task_id, "_meta": modern_meta(tasks=True)}
    if input_responses is not None:
        params["inputResponses"] = input_responses
    return post_jsonrpc(
        client,
        url,
        method,
        params=params,
        request_id=request_id,
        headers=modern_headers(method, version=PROTOCOL_VERSION),
        version=PROTOCOL_VERSION,
        tasks=True,
    )


def poll_task(
    client: httpx.Client,
    url: str,
    task_id: str,
    *,
    timeout: float = 10.0,
    request_id_start: int = 20,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    request_id = request_id_start
    while time.monotonic() < deadline:
        response, payload = tasks_request(client, url, "tasks/get", task_id, request_id=request_id)
        assert response.status_code == 200 and payload and "result" in payload, payload
        result = payload["result"]
        if result.get("status") in {"completed", "failed", "cancelled"}:
            return result
        time.sleep(0.05)
        request_id += 1
    raise AssertionError(f"task {task_id} did not complete within {timeout}s")


class StdioMCPClient:
    """Minimal newline-delimited JSON-RPC client for stdio MCP servers."""

    def __init__(
        self, argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None
    ):
        import subprocess

        self.process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=cwd,
            bufsize=1,
        )
        self._lines: queue.Queue[str] = queue.Queue()
        self._stderr: list[str] = []
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._err_reader.start()
        self._next_id = 1

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(line)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            if len(self._stderr) < 200:
                self._stderr.append(line)

    def send_raw(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.send_raw(message)

    def read_message(self, *, timeout: float = 5.0) -> dict[str, Any] | None:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            return None
        line = line.strip()
        if not line:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return {"non_json": line}

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        request_id: int | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        if request_id is None:
            request_id = self._next_id
            self._next_id += 1
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send_raw(message)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.read_message(timeout=max(0.05, deadline - time.monotonic()))
            if response is None:
                break
            if response.get("id") == request_id:
                return response
        raise AssertionError(f"no response for {method} id={request_id}; stderr={self.stderr()}")

    def stderr(self) -> str:
        return "".join(self._stderr)

    def close(self) -> None:
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=5)
        except Exception:
            self.process.kill()
            self.process.wait(timeout=5)

    def __enter__(self) -> StdioMCPClient:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()
