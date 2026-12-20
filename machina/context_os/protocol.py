"""Stateless MCP 2026-07-28 protocol handler with dual-era legacy compatibility.

Modern requests carry ``_meta.io.modelcontextprotocol/protocolVersion`` and
``clientCapabilities`` on every request; no connection state is assumed. On
HTTP the transport headers (``MCP-Protocol-Version``, ``Mcp-Method``,
``Mcp-Name``) are validated against the body and mismatches return
``HeaderMismatch`` (-32020). Legacy ``initialize`` clients (2025-11-25 and
earlier) are served statelessly by the same process: ``initialize`` negotiates
a legacy version and subsequent requests work without any per-connection state.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from machina.context_os import PRODUCT_NAME, PRODUCT_VERSION
from machina.context_os.constants import (
    CACHE_SCOPE_PUBLIC,
    DISCOVER_TTL_MS,
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    LEGACY_DEFAULT_VERSION,
    LEGACY_PROTOCOL_VERSIONS,
    MAX_BODY_BYTES,
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    PARSE_ERROR,
    SUPPORTED_PROTOCOL_VERSIONS,
    TOOLS_LIST_TTL_MS,
    UNSUPPORTED_PROTOCOL_VERSION,
)
from machina.context_os.tools import AuthContext, ToolDispatcher, ToolError

logger = logging.getLogger("machina.context_os.protocol")

__all__ = [
    "MCPProtocol",
    "Outcome",
    "RPCError",
    "header_base64_decode",
    "http_status_for_error",
]

_INSTRUCTIONS = (
    "Machina Context OS: local-first, scope-isolated context engine. "
    "Use context_compress to shrink long transcripts/tool output into deterministic receipts, "
    "a pinned ledger, and the active checkpoint; keep the returned compression_id and call "
    "context_decompress for exact recovery. Use context_search/context_read for stored chunks, "
    "artifact_search/artifact_read for exact retained artifacts, and memory_remember/memory_recall/"
    "memory_digest for provenance-tagged memory. Every call is stateless and requires explicit "
    "project/session scope when not pinned by configuration or a bearer token."
)

_HTTP_HEADER_SAFE_RE = re.compile(r"^[\x21-\x7e \t]*$")
_BASE64_SENTINEL_PREFIX = "=?base64?"
_BASE64_SENTINEL_SUFFIX = "?="


@dataclass
class RPCError(Exception):
    code: int
    message: str
    data: Any = None
    http_status: int | None = None

    def to_dict(self, request_id: Any = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            payload["data"] = self.data
        return {"jsonrpc": "2.0", "id": request_id, "error": payload}


@dataclass
class Outcome:
    """Result of processing one JSON-RPC message."""

    response: dict[str, Any] | None
    http_status: int = 200
    method: str = ""
    notification: bool = False
    matched_id: Any = None
    duration_ms: float = 0.0
    error_code: int | None = None
    fields: dict[str, Any] = field(default_factory=dict)


def http_status_for_error(error: RPCError) -> int:
    if error.http_status is not None:
        return error.http_status
    if error.code in {
        HEADER_MISMATCH,
        MISSING_REQUIRED_CLIENT_CAPABILITY,
        UNSUPPORTED_PROTOCOL_VERSION,
        INVALID_PARAMS,
        INVALID_REQUEST,
        PARSE_ERROR,
    }:
        return 400
    if error.code == METHOD_NOT_FOUND:
        return 404
    if error.code == -31001:
        return 401
    if error.code == -31003:
        return 403
    if error.code == -31013:
        return 413
    if error.code == -31029:
        return 429
    if error.code == -31053:
        return 503
    if error.code == -31008:
        return 504
    return 500


def header_base64_decode(value: str) -> str:
    """Decode the MCP ``=?base64?...?=`` header sentinel; plain values pass through."""
    if value.startswith(_BASE64_SENTINEL_PREFIX) and value.endswith(_BASE64_SENTINEL_SUFFIX):
        body = value[len(_BASE64_SENTINEL_PREFIX) : -len(_BASE64_SENTINEL_SUFFIX)]
        try:
            raw = base64.b64decode(body.encode("ascii"), validate=True)
            return raw.decode("utf-8")
        except Exception:
            raise RPCError(HEADER_MISMATCH, "invalid base64 encoded MCP header value") from None
    if not _HTTP_HEADER_SAFE_RE.match(value):
        raise RPCError(HEADER_MISMATCH, "MCP header value contains invalid characters")
    return value


def _header_get(headers: Mapping[str, str], name: str) -> str | None:
    lowered = name.lower()
    value: str | None = None
    for key, item in headers.items():
        if key.lower() == lowered:
            if value is not None:
                return None
            value = str(item)
    return value


class MCPProtocol:
    """Transport-agnostic stateless MCP handler."""

    def __init__(
        self,
        dispatcher: ToolDispatcher,
        *,
        server_name: str = PRODUCT_NAME,
        server_version: str = PRODUCT_VERSION,
        instructions: str = _INSTRUCTIONS,
    ) -> None:
        self.dispatcher = dispatcher
        self.server_name = server_name
        self.server_version = server_version
        self.instructions = instructions

    # ── public entry points ──────────────────────────────────────────────

    def parse_json(self, raw: bytes | str) -> Any:
        if isinstance(raw, bytes):
            if len(raw) > MAX_BODY_BYTES:
                raise RPCError(-31013, "message exceeds size bound", http_status=413)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise RPCError(PARSE_ERROR, "Parse error: invalid UTF-8", http_status=400) from None
        else:
            text = raw
            if len(text.encode("utf-8", "replace")) > MAX_BODY_BYTES:
                raise RPCError(-31013, "message exceeds size bound", http_status=413)
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            raise RPCError(PARSE_ERROR, "Parse error", http_status=400) from None

    def validate_http_request(self, body: Any, headers: Mapping[str, str]) -> None:
        """Validate modern HTTP headers against the JSON-RPC body; raise RPCError on mismatch."""
        if not isinstance(body, dict):
            return
        params = body.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        body_version = meta.get(META_PROTOCOL_VERSION) if isinstance(meta, dict) else None
        header_version = _header_get(headers, "MCP-Protocol-Version")
        header_method = _header_get(headers, "Mcp-Method")
        header_name = _header_get(headers, "Mcp-Name")
        modern = (
            META_PROTOCOL_VERSION in (meta if isinstance(meta, dict) else {})
            or header_version is not None
            or header_method is not None
            or header_name is not None
        )
        if not modern:
            return
        if not isinstance(meta, dict) or not isinstance(body_version, str) or not body_version:
            raise RPCError(
                INVALID_PARAMS,
                "Missing required _meta fields: io.modelcontextprotocol/protocolVersion, io.modelcontextprotocol/clientCapabilities",
                data={"error": {"code": "missing_meta"}},
                http_status=400,
            )
        if header_version is None:
            raise RPCError(
                HEADER_MISMATCH,
                "Header mismatch: missing MCP-Protocol-Version header",
                http_status=400,
            )
        if not _HTTP_HEADER_SAFE_RE.match(header_version):
            raise RPCError(
                HEADER_MISMATCH,
                "Header mismatch: invalid MCP-Protocol-Version header",
                http_status=400,
            )
        if header_version != body_version:
            raise RPCError(
                HEADER_MISMATCH,
                f"Header mismatch: MCP-Protocol-Version header {header_version!r} does not match body value {body_version!r}",
                http_status=400,
            )
        method = body.get("method")
        if header_method is None:
            raise RPCError(
                HEADER_MISMATCH, "Header mismatch: missing Mcp-Method header", http_status=400
            )
        if not _HTTP_HEADER_SAFE_RE.match(header_method):
            raise RPCError(
                HEADER_MISMATCH, "Header mismatch: invalid Mcp-Method header", http_status=400
            )
        if not isinstance(method, str) or header_method != method:
            raise RPCError(
                HEADER_MISMATCH,
                f"Header mismatch: Mcp-Method header {header_method!r} does not match body value {method!r}",
                http_status=400,
            )
        if method == "tools/call":
            if header_name is None:
                raise RPCError(
                    HEADER_MISMATCH, "Header mismatch: missing Mcp-Name header", http_status=400
                )
            decoded = header_base64_decode(header_name)
            body_name = params.get("name") if isinstance(params, dict) else None
            if not isinstance(body_name, str):
                raise RPCError(
                    INVALID_PARAMS,
                    "tools/call params.name must be a string",
                    data={"error": {"code": "invalid_params"}},
                    http_status=400,
                )
            if decoded != body_name:
                raise RPCError(
                    HEADER_MISMATCH,
                    f"Header mismatch: Mcp-Name header value {decoded!r} does not match body value {body_name!r}",
                    http_status=400,
                )

    def handle_message(
        self,
        message: Any,
        *,
        token: dict[str, Any] | None = None,
        transport: str = "stdio",
        cancel_event: Any = None,
    ) -> Outcome:
        """Process one decoded JSON-RPC message. Never raises for protocol errors."""
        started = time.perf_counter()
        if isinstance(message, list):
            error = RPCError(INVALID_REQUEST, "Batch requests are not supported", http_status=400)
            outcome = self._error_outcome(error, None, started, method="")
            return outcome
        if not isinstance(message, dict):
            error = RPCError(INVALID_REQUEST, "Invalid Request", http_status=400)
            return self._error_outcome(error, None, started, method="")
        request_id = message.get("id")
        has_id = "id" in message
        method = message.get("method")
        method_name = method if isinstance(method, str) else ""
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method:
            error = RPCError(INVALID_REQUEST, "Invalid Request", http_status=400)
            return self._error_outcome(
                error,
                request_id if self._valid_id(request_id) else None,
                started,
                method=method_name,
            )
        if has_id and not self._valid_id(request_id):
            error = RPCError(
                INVALID_REQUEST, "Invalid Request: id must be a string or integer", http_status=400
            )
            return self._error_outcome(error, None, started, method=method_name)
        if not has_id:
            return Outcome(
                response=None,
                http_status=202,
                method=method_name,
                notification=True,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
        params_raw = message.get("params")
        if params_raw is not None and not isinstance(params_raw, dict):
            error = RPCError(INVALID_PARAMS, "params must be an object", http_status=400)
            return self._error_outcome(error, request_id, started, method=method_name)
        params: dict[str, Any] = params_raw if isinstance(params_raw, dict) else {}
        meta = params.get("_meta")
        if meta is not None and not isinstance(meta, dict):
            error = RPCError(
                INVALID_PARAMS,
                "_meta must be an object",
                data={"error": {"code": "invalid_meta"}},
                http_status=400,
            )
            return self._error_outcome(error, request_id, started, method=method_name)
        modern = isinstance(meta, dict) and META_PROTOCOL_VERSION in meta
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise RPCError(-31008, "Request cancelled", data={"error": {"code": "cancelled"}})
            if modern:
                result = self._handle_modern(
                    method, params, meta or {}, token, transport, cancel_event
                )
                return Outcome(
                    response={"jsonrpc": "2.0", "id": request_id, "result": result},
                    http_status=200,
                    method=method,
                    matched_id=request_id,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                )
            result = self._handle_legacy(method, params, token, transport, cancel_event)
            return Outcome(
                response={"jsonrpc": "2.0", "id": request_id, "result": result},
                http_status=200,
                method=method,
                matched_id=request_id,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
        except RPCError as error:
            return self._error_outcome(error, request_id, started, method=method)
        except Exception as error:  # noqa: BLE001
            logger.error("unhandled protocol error in %s: %s", method[:64], type(error).__name__)
            internal = RPCError(INTERNAL_ERROR, "Internal error")
            return self._error_outcome(internal, request_id, started, method=method)

    def _valid_id(self, value: Any) -> bool:
        return isinstance(value, (str, int)) and not isinstance(value, bool)

    def _error_outcome(
        self, error: RPCError, request_id: Any, started: float, *, method: str
    ) -> Outcome:
        payload = error.to_dict(request_id)
        return Outcome(
            response=payload,
            http_status=http_status_for_error(error),
            method=method,
            matched_id=request_id,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            error_code=error.code,
        )

    # ── result shaping ───────────────────────────────────────────────────

    def _meta(self) -> dict[str, Any]:
        return {META_SERVER_INFO: {"name": self.server_name, "version": self.server_version}}

    def _complete(
        self, fields: dict[str, Any], *, cacheable: bool = False, ttl_ms: int | None = None
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"resultType": "complete", **fields}
        if cacheable:
            result["ttlMs"] = int(ttl_ms if ttl_ms is not None else TOOLS_LIST_TTL_MS)
            result["cacheScope"] = CACHE_SCOPE_PUBLIC
        result["_meta"] = self._meta()
        return result

    async def handle_message_async(
        self, message: Any, *, token: dict[str, Any] | None = None
    ) -> Outcome:
        """Async wrapper for callers that prefer awaiting."""
        return self.handle_message(message, token=token)

    # ── modern (2026-07-28) ──────────────────────────────────────────────

    def _validate_modern_meta(self, meta: dict[str, Any]) -> None:
        version = meta.get(META_PROTOCOL_VERSION)
        if not isinstance(version, str) or not version:
            raise RPCError(
                INVALID_PARAMS,
                "Missing required _meta fields: io.modelcontextprotocol/protocolVersion, io.modelcontextprotocol/clientCapabilities",
                data={"error": {"code": "missing_meta"}},
                http_status=400,
            )
        if "io.modelcontextprotocol/clientCapabilities" not in meta:
            raise RPCError(
                INVALID_PARAMS,
                "Missing required _meta field: io.modelcontextprotocol/clientCapabilities",
                data={
                    "error": {"code": "missing_meta", "required": [META_CLIENT_CAPABILITIES]},
                },
                http_status=400,
            )
        if not isinstance(meta.get(META_CLIENT_CAPABILITIES), dict):
            raise RPCError(
                INVALID_PARAMS,
                "_meta.io.modelcontextprotocol/clientCapabilities must be an object",
                data={"error": {"code": "invalid_meta"}},
                http_status=400,
            )
        client_info = meta.get(META_CLIENT_INFO)
        if client_info is not None and not isinstance(client_info, dict):
            raise RPCError(
                INVALID_PARAMS,
                "_meta.io.modelcontextprotocol/clientInfo must be an object",
                data={"error": {"code": "invalid_meta"}},
                http_status=400,
            )
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise RPCError(
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                data={"supported": list(SUPPORTED_PROTOCOL_VERSIONS), "requested": version},
                http_status=400,
            )

    def _handle_modern(
        self,
        method: str,
        params: dict[str, Any],
        meta: dict[str, Any],
        token: dict[str, Any] | None,
        transport: str,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        self._validate_modern_meta(meta)
        if method == "server/discover":
            extra = set(params) - {"_meta"}
            if extra:
                raise RPCError(
                    INVALID_PARAMS, f"server/discover accepts no parameters: {sorted(extra)}"
                )
            return self._complete(
                {
                    "supportedVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
                    "capabilities": {"tools": {}},
                    "instructions": self.instructions,
                },
                cacheable=True,
                ttl_ms=DISCOVER_TTL_MS,
            )
        if method == "tools/list":
            extra = set(params) - {"_meta", "cursor"}
            if extra:
                raise RPCError(
                    INVALID_PARAMS, f"tools/list got unexpected parameters: {sorted(extra)}"
                )
            cursor = params.get("cursor")
            if cursor is not None and not isinstance(cursor, str):
                raise RPCError(INVALID_PARAMS, "cursor must be a string")
            try:
                tools, next_cursor = self.dispatcher.list_tools_page(cursor)
            except ToolError as error:
                raise RPCError(
                    INVALID_PARAMS,
                    str(error),
                    data={"error": {"code": error.code}},
                    http_status=400,
                ) from None
            fields: dict[str, Any] = {"tools": tools}
            if next_cursor:
                fields["nextCursor"] = next_cursor
            return self._complete(fields, cacheable=True, ttl_ms=TOOLS_LIST_TTL_MS)
        if method == "tools/call":
            extra = set(params) - {
                "_meta",
                "name",
                "arguments",
                "inputResponses",
                "requestState",
            }
            if extra:
                raise RPCError(
                    INVALID_PARAMS, f"tools/call got unexpected parameters: {sorted(extra)}"
                )
            result = self._call_tool(params, token, cancel_event)
            return self._complete(result)
        if method == "initialize":
            raise RPCError(
                METHOD_NOT_FOUND,
                "Method not found: MCP 2026-07-28 is stateless (no initialize handshake); call server/discover",
                data={"supported": list(SUPPORTED_PROTOCOL_VERSIONS)},
                http_status=404,
            )
        raise RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

    # ── legacy (initialize handshake era, statelessly served) ────────────

    def _handle_legacy(
        self,
        method: str,
        params: dict[str, Any],
        token: dict[str, Any] | None,
        transport: str,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            chosen = requested if requested in LEGACY_PROTOCOL_VERSIONS else LEGACY_DEFAULT_VERSION
            return {
                "protocolVersion": chosen,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.server_name, "version": self.server_version},
                "instructions": self.instructions,
            }
        if method == "ping":
            return {}
        if method == "logging/setLevel":
            return {}
        if method == "tools/list":
            cursor = params.get("cursor")
            if cursor is not None and not isinstance(cursor, str):
                raise RPCError(INVALID_PARAMS, "cursor must be a string")
            try:
                tools, next_cursor = self.dispatcher.list_tools_page(cursor)
            except ToolError as error:
                raise RPCError(
                    INVALID_PARAMS, str(error), data={"error": {"code": error.code}}
                ) from None
            result: dict[str, Any] = {"tools": tools}
            if next_cursor:
                result["nextCursor"] = next_cursor
            return result
        if method == "tools/call":
            return self._call_tool(params, token, cancel_event)
        raise RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _call_tool(
        self, params: dict[str, Any], token: dict[str, Any] | None, cancel_event: Any = None
    ) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name or len(name) > 128:
            raise RPCError(INVALID_PARAMS, "tools/call requires a non-empty string params.name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RPCError(INVALID_PARAMS, "tools/call params.arguments must be an object")
        if not self.dispatcher.is_known_tool(name):
            raise RPCError(
                INVALID_PARAMS,
                f"Unknown tool: {name}",
                data={"error": {"code": "unknown_tool", "name": name}},
            )
        # MRTR retry fields (inputResponses/requestState) are accepted for
        # forward compatibility; this server never returns input_required.
        try:
            result = self.dispatcher.call_tool(
                name, arguments, AuthContext(token=token), cancel_event=cancel_event
            )
        except TypeError:
            # Dispatcher test doubles without cancel_event support.
            result = self.dispatcher.call_tool(name, arguments, AuthContext(token=token))
        return result
