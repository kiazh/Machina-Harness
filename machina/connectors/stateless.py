"""Stateless MCP 2026-07-28 protocol helpers (pure predicates + wire encoding).

The official SDK owns transport/session mechanics; this module holds the
deterministic rules Machina needs for negotiation, HTTP routing headers,
request metadata, MRTR, and Tasks polling. Everything here is pure,
stdlib-only, and cross-checked by Lean models and conformance fixtures.

References:
* MCP 2026-07-28 changelog/spec: stateless core (no initialize handshake or
  ``Mcp-Session-Id``), ``server/discover``, per-request ``_meta``,
  ``MCP-Protocol-Version`` + ``Mcp-Method`` + ``Mcp-Name`` headers, MRTR
  ``InputRequiredResult`` retry with ``inputResponses``/``requestState``, and
  the ``io.modelcontextprotocol/tasks`` extension (polling ``tasks/get``,
  ``tasks/update``, ``tasks/cancel``; terminal states immutable).
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Mapping
from typing import Any

MCP_PROTOCOL_VERSION = "2026-07-28"
TASKS_EXTENSION_ID = "io.modelcontextprotocol/tasks"
MCP_PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
MCP_METHOD_HEADER = "Mcp-Method"
MCP_NAME_HEADER = "Mcp-Name"
MCP_PARAM_HEADER_PREFIX = "Mcp-Param-"
PROTOCOL_VERSION_META_KEY = "io.modelcontextprotocol/protocolVersion"
CLIENT_INFO_META_KEY = "io.modelcontextprotocol/clientInfo"
CLIENT_CAPABILITIES_META_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_META_KEY = "io.modelcontextprotocol/serverInfo"
BASE64_SENTINEL_PREFIX = "=?base64?"
BASE64_SENTINEL_SUFFIX = "?="

MODERN_PROTOCOL_VERSIONS: tuple[str, ...] = ("2026-07-28",)
HANDSHAKE_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
KNOWN_PROTOCOL_VERSIONS = MODERN_PROTOCOL_VERSIONS + HANDSHAKE_PROTOCOL_VERSIONS
DEFAULT_LEGACY_VERSION = "2025-11-25"
#: JSON-RPC error codes fixed by the 2026-07-28 revision.
ERROR_HEADER_MISMATCH = -32020
ERROR_MISSING_CLIENT_CAPABILITY = -32021
ERROR_UNSUPPORTED_PROTOCOL_VERSION = -32022
#: Methods carrying params.name in Mcp-Name.
NAME_BEARING_METHODS = frozenset({"tools/call", "prompts/get"})
URI_NAME_METHOD = "resources/read"
TASKS_METHODS = frozenset({"tasks/get", "tasks/update", "tasks/cancel"})
TASK_TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
TASK_STATUSES = frozenset({"working", "input_required", "completed", "failed", "cancelled"})
MAX_MRTR_ROUNDS = 10
MAX_TASK_POLLS = 120
DEFAULT_TASK_POLL_INTERVAL_MS = 250
MIN_TASK_POLL_INTERVAL_MS = 10
MAX_TASK_POLL_INTERVAL_MS = 30_000

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}$")
_SAFE_HEADER_VALUE_RE = re.compile(r"^[\x20-\x7e\t]*$")


def is_known_protocol_version(version: str) -> bool:
    return version in KNOWN_PROTOCOL_VERSIONS


def is_modern_protocol_version(version: str) -> bool:
    return version in MODERN_PROTOCOL_VERSIONS


def is_legacy_protocol_version(version: str) -> bool:
    return version in HANDSHAKE_PROTOCOL_VERSIONS


def negotiate_protocol_version(
    server_supported: list[str] | tuple[str, ...],
    client_supported: tuple[str, ...] = KNOWN_PROTOCOL_VERSIONS,
) -> str | None:
    """Pick the newest mutual version, preferring modern over handshake."""
    for version in MODERN_PROTOCOL_VERSIONS:
        if version in client_supported and version in server_supported:
            return version
    for version in HANDSHAKE_PROTOCOL_VERSIONS:
        if version in client_supported and version in server_supported:
            return version
    return None


def discover_probe_action(
    *,
    success: bool,
    supported_versions: list[str] | tuple[str, ...] | None = None,
    error_code: int | None = None,
    error_supported: list[str] | tuple[str, ...] | None = None,
) -> str:
    """Classify one ``server/discover`` attempt per the stdio/HTTP compat rules.

    Returns ``modern`` (success/discover result), ``retry_supported`` (modern
    server rejected the requested version but named a mutual modern version),
    ``modern_incompatible`` (server is modern-only with no mutual modern
    version; do NOT fall back to initialize), or ``legacy_fallback`` (any
    other error/outcome is the legacy handshake era).
    """
    if success:
        if supported_versions is not None and any(
            version in MODERN_PROTOCOL_VERSIONS for version in supported_versions
        ):
            return "modern"
        if supported_versions is not None and any(
            version in HANDSHAKE_PROTOCOL_VERSIONS for version in supported_versions
        ):
            return "legacy_fallback"
        return "legacy_fallback"
    if error_code == ERROR_UNSUPPORTED_PROTOCOL_VERSION and error_supported:
        if any(version in MODERN_PROTOCOL_VERSIONS for version in error_supported):
            return "retry_supported"
        if not any(version in HANDSHAKE_PROTOCOL_VERSIONS for version in error_supported):
            return "modern_incompatible"
    return "legacy_fallback"


def classify_result_type(payload: Mapping[str, Any] | None) -> str:
    """Missing ``resultType`` from earlier servers is treated as complete."""
    if not isinstance(payload, Mapping):
        return "unknown"
    raw = payload.get("resultType")
    if raw is None or raw == "complete":
        return "complete"
    if raw == "input_required":
        return "input_required"
    if raw == "task":
        return "task"
    return "unknown"


def validate_request_meta(meta: Mapping[str, Any] | None, protocol_version: str) -> bool:
    """Every modern request carries protocolVersion + clientCapabilities in _meta."""
    if not isinstance(meta, Mapping) or protocol_version not in MODERN_PROTOCOL_VERSIONS:
        return False
    if meta.get(PROTOCOL_VERSION_META_KEY) != protocol_version:
        return False
    capabilities = meta.get(CLIENT_CAPABILITIES_META_KEY)
    if not isinstance(capabilities, Mapping):
        return False
    info = meta.get(CLIENT_INFO_META_KEY)
    if info is not None and (
        not isinstance(info, Mapping)
        or not isinstance(info.get("name"), str)
        or not isinstance(info.get("version"), str)
    ):
        return False
    return True


def header_value_safe(value: str) -> bool:
    """Plain RFC 9110 field-value characters without leading/trailing spaces."""
    if not isinstance(value, str):
        return False
    if not value or not _SAFE_HEADER_VALUE_RE.fullmatch(value):
        return False
    if value[0] == " " or value[-1] == " " or "\t" in value[:1] or "\t" in value[-1:]:
        return False
    return True


def encode_header_value(value: Any) -> str:
    """Encode a value for an MCP routing/parameter header per Value Encoding."""
    if value is True:
        text = "true"
    elif value is False:
        text = "false"
    elif isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    else:
        text = str(value)
    if header_value_safe(text):
        if text.startswith(BASE64_SENTINEL_PREFIX) and text.endswith(BASE64_SENTINEL_SUFFIX):
            return (
                BASE64_SENTINEL_PREFIX
                + base64.b64encode(text.encode("utf-8")).decode("ascii")
                + BASE64_SENTINEL_SUFFIX
            )
        return text
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"{BASE64_SENTINEL_PREFIX}{encoded}{BASE64_SENTINEL_SUFFIX}"


def decode_header_value(value: str) -> str | None:
    """Decode an MCP header value; returns None on malformed base64/sentinel."""
    if not isinstance(value, str):
        return None
    if value.startswith(BASE64_SENTINEL_PREFIX) and value.endswith(BASE64_SENTINEL_SUFFIX):
        body = value[len(BASE64_SENTINEL_PREFIX) : -len(BASE64_SENTINEL_SUFFIX)]
        try:
            raw = base64.b64decode(body.encode("ascii"), validate=True)
            return raw.decode("utf-8")
        except (binascii.Error, UnicodeError, ValueError):
            return None
    if any(ord(ch) < 0x21 and ch != "\t" and ch != " " or ord(ch) > 0x7E for ch in value):
        return None
    return value


def required_http_headers(
    method: str,
    params: Mapping[str, Any] | None,
    *,
    protocol_version: str = MCP_PROTOCOL_VERSION,
) -> dict[str, str]:
    """Standard routing headers for a Streamable HTTP POST body."""
    headers = {
        MCP_PROTOCOL_VERSION_HEADER: protocol_version,
        MCP_METHOD_HEADER: method,
    }
    if params:
        if method in NAME_BEARING_METHODS and isinstance(params.get("name"), str):
            headers[MCP_NAME_HEADER] = encode_header_value(params["name"])
        elif method == URI_NAME_METHOD and isinstance(params.get("uri"), str):
            headers[MCP_NAME_HEADER] = encode_header_value(params["uri"])
    return headers


def _static_x_mcp_headers_ok(schema: Any) -> bool:
    """Validate x-mcp-header annotations are on statically reachable primitives."""
    if not isinstance(schema, Mapping):
        return True
    names: set[str] = set()

    def _walk(node: Any, reachable: bool, *, property_root: bool = False) -> bool:
        if not isinstance(node, Mapping):
            return True
        props = node.get("properties")
        if isinstance(props, Mapping):
            for _prop_name, prop_schema in props.items():
                if not isinstance(prop_schema, Mapping):
                    continue
                annotation = prop_schema.get("x-mcp-header")
                prop_type = prop_schema.get("type")
                if annotation is not None:
                    if not reachable or not isinstance(annotation, str):
                        return False
                    if not _HEADER_NAME_RE.fullmatch(annotation):
                        return False
                    if annotation.lower() in names:
                        return False
                    if prop_type not in ("string", "integer", "boolean"):
                        return False
                    if any(
                        key in prop_schema
                        for key in ("oneOf", "anyOf", "allOf", "$ref", "not", "if", "then", "else")
                    ):
                        return False
                    names.add(annotation.lower())
                nested_reachable = (
                    reachable
                    and prop_type == "object"
                    and isinstance(prop_schema.get("properties"), Mapping)
                )
                if not _walk(prop_schema, nested_reachable, property_root=True):
                    return False
        for key, value in node.items():
            if key == "properties":
                continue
            if key == "x-mcp-header":
                if not property_root:
                    return False
                continue
            if isinstance(value, Mapping):
                if not _walk(value, False, property_root=False):
                    return False
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, Mapping) and not _walk(item, False, property_root=False):
                        return False
        return True

    return _walk(schema, True)


def x_mcp_header_values(
    schema: Mapping[str, Any] | None,
    arguments: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Mirror ``x-mcp-header`` annotated tool arguments into Mcp-Param headers."""
    if not isinstance(schema, Mapping) or not _static_x_mcp_headers_ok(schema):
        return {}
    values: dict[str, str] = {}
    args = arguments if isinstance(arguments, Mapping) else {}

    def _walk(node: Mapping[str, Any], current: Mapping[str, Any] | None) -> None:
        props = node.get("properties")
        if not isinstance(props, Mapping) or not isinstance(current, Mapping):
            return
        for prop_name, prop_schema in props.items():
            if not isinstance(prop_schema, Mapping):
                continue
            annotation = prop_schema.get("x-mcp-header")
            value = current.get(prop_name)
            if isinstance(annotation, str):
                if value is None:
                    continue
                if isinstance(value, int) and not isinstance(value, bool):
                    if abs(value) > 2**53 - 1:
                        continue
                if isinstance(value, (str, int, bool)):
                    values[f"{MCP_PARAM_HEADER_PREFIX}{annotation}"] = encode_header_value(value)
            if isinstance(value, Mapping):
                _walk(prop_schema, value)

    _walk(schema, args)
    return values


def validate_http_request_headers(
    headers: Mapping[str, str],
    *,
    method: str,
    params: Mapping[str, Any] | None,
    protocol_version: str,
    schema_for_tool: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate ``MCP-Protocol-Version``/``Mcp-Method``/``Mcp-Name``/param headers.

    Returns ``{"ok": bool, "code": int|None, "message": str}`` using
    ``HeaderMismatch`` (-32020) or ``UnsupportedProtocolVersion`` (-32022).
    """
    if protocol_version not in MODERN_PROTOCOL_VERSIONS:
        return {
            "ok": False,
            "code": ERROR_UNSUPPORTED_PROTOCOL_VERSION,
            "message": f"unsupported protocol version {protocol_version!r}",
        }
    lowered = {str(name).lower(): str(value) for name, value in headers.items()}
    for name, value in headers.items():
        if not _HEADER_NAME_RE.fullmatch(str(name)):
            return {"ok": False, "code": ERROR_HEADER_MISMATCH, "message": "invalid header name"}
        if any(ord(ch) < 0x20 and ch != "\t" or ord(ch) == 0x7F for ch in str(value)):
            return {"ok": False, "code": ERROR_HEADER_MISMATCH, "message": "invalid header value"}
    version_header = lowered.get(MCP_PROTOCOL_VERSION_HEADER.lower())
    if not version_header:
        return {
            "ok": False,
            "code": ERROR_HEADER_MISMATCH,
            "message": "missing MCP-Protocol-Version header",
        }
    if version_header != protocol_version:
        return {
            "ok": False,
            "code": ERROR_UNSUPPORTED_PROTOCOL_VERSION,
            "message": "protocol version header mismatch with supported version",
        }
    meta = (params or {}).get("_meta") if isinstance(params, Mapping) else None
    if isinstance(meta, Mapping):
        body_version = meta.get(PROTOCOL_VERSION_META_KEY)
        if body_version is not None and body_version != version_header:
            return {
                "ok": False,
                "code": ERROR_HEADER_MISMATCH,
                "message": "MCP-Protocol-Version does not match body _meta protocolVersion",
            }
    method_header = lowered.get(MCP_METHOD_HEADER.lower())
    if not method_header:
        return {"ok": False, "code": ERROR_HEADER_MISMATCH, "message": "missing Mcp-Method header"}
    if method_header != method:
        return {
            "ok": False,
            "code": ERROR_HEADER_MISMATCH,
            "message": "Mcp-Method does not match body method",
        }
    expects_name = method in NAME_BEARING_METHODS or method == URI_NAME_METHOD
    expected_name: str | None = None
    if params and method in NAME_BEARING_METHODS and isinstance(params.get("name"), str):
        expected_name = params["name"]
    elif params and method == URI_NAME_METHOD and isinstance(params.get("uri"), str):
        expected_name = params["uri"]
    name_header = lowered.get(MCP_NAME_HEADER.lower())
    if expects_name and expected_name is not None:
        if not name_header:
            return {
                "ok": False,
                "code": ERROR_HEADER_MISMATCH,
                "message": "missing Mcp-Name header",
            }
        decoded = decode_header_value(name_header)
        if decoded is None:
            return {
                "ok": False,
                "code": ERROR_HEADER_MISMATCH,
                "message": "malformed Mcp-Name header",
            }
        if decoded != expected_name:
            return {
                "ok": False,
                "code": ERROR_HEADER_MISMATCH,
                "message": "Mcp-Name header does not match body value",
            }
    if method == "tools/call" and schema_for_tool is not None:
        if not _static_x_mcp_headers_ok(schema_for_tool):
            return {
                "ok": False,
                "code": ERROR_HEADER_MISMATCH,
                "message": "invalid x-mcp-header annotations",
            }
        expected_params = x_mcp_header_values(
            schema_for_tool,
            params.get("arguments") if isinstance(params, Mapping) else None,
        )
        expected_lower = {name.lower(): value for name, value in expected_params.items()}
        for key, value in lowered.items():
            if key.startswith(MCP_PARAM_HEADER_PREFIX.lower()):
                if key not in expected_lower:
                    if decode_header_value(value) is None:
                        return {
                            "ok": False,
                            "code": ERROR_HEADER_MISMATCH,
                            "message": "invalid Mcp-Param header encoding",
                        }
                    continue
                decoded = decode_header_value(value)
                expected_decoded = decode_header_value(expected_lower[key])
                if decoded is None or decoded != expected_decoded:
                    return {
                        "ok": False,
                        "code": ERROR_HEADER_MISMATCH,
                        "message": "Mcp-Param header does not match body argument",
                    }
        for key in expected_lower:
            if key not in lowered:
                return {
                    "ok": False,
                    "code": ERROR_HEADER_MISMATCH,
                    "message": "missing Mcp-Param header",
                }
    return {"ok": True, "code": None, "message": ""}


def mrtr_retry_params(
    original_params: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    input_responses: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Build retry params for an InputRequiredResult; None when invalid.

    Echoes ``requestState`` exactly when present on the result, attaches the
    answers under ``inputResponses`` keyed to outstanding ``inputRequests``,
    and never mutates the original mapping.
    """
    if classify_result_type(result) != "input_required":
        return None
    requests = (result or {}).get("inputRequests")
    state = (result or {}).get("requestState")
    if requests is not None and not isinstance(requests, Mapping):
        return None
    if requests is None and state is None:
        return None
    if requests is not None:
        if not isinstance(input_responses, Mapping):
            return None
        if any(not isinstance(key, str) or key not in requests for key in input_responses):
            # Unknown extra keys are ignored by servers; keep only outstanding keys.
            filtered = {key: value for key, value in input_responses.items() if key in requests}
        else:
            filtered = dict(input_responses)
        if any(key not in filtered for key in requests):
            return None
        responses: Mapping[str, Any] = filtered
    else:
        responses = input_responses if isinstance(input_responses, Mapping) else {}
    retry = dict(original_params or {})
    if responses:
        retry["inputResponses"] = dict(responses)
    if state is not None:
        if not isinstance(state, str):
            return None
        retry["requestState"] = state
    return retry


def task_status_valid(status: Any) -> bool:
    return isinstance(status, str) and status in TASK_STATUSES


def task_is_terminal(status: Any) -> bool:
    return isinstance(status, str) and status in TASK_TERMINAL_STATES


def task_transition_allowed(current: str, target: str) -> bool:
    """Terminal states are immutable; non-terminal states may move to any valid state."""
    if not task_status_valid(current) or not task_status_valid(target):
        return False
    if task_is_terminal(current):
        return current == target
    return True


def task_poll_interval_ms(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TASK_POLL_INTERVAL_MS
    return max(MIN_TASK_POLL_INTERVAL_MS, min(MAX_TASK_POLL_INTERVAL_MS, parsed))


def task_poll_decision(status: Any, polls: int, max_polls: int = MAX_TASK_POLLS) -> str:
    """Return ``terminal`` / ``continue`` / ``cancel_required`` / ``exhausted``.

    A long-running task still in ``input_required`` cannot be answered by an
    unattended connector call; the caller cancels it rather than polling
    forever.
    """
    if not task_status_valid(status):
        return "exhausted"
    if task_is_terminal(status):
        return "terminal"
    if status == "input_required":
        return "cancel_required"
    if polls >= max(0, int(max_polls)):
        return "exhausted"
    return "continue"


def task_wire_status(payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize a 2026-07-28 flat Task/GetTaskResult/DetailedTask shape."""
    if not isinstance(payload, Mapping):
        return None
    status = payload.get("status")
    task_id = payload.get("taskId")
    if not task_status_valid(status) or not isinstance(task_id, str) or not task_id:
        return None
    normalized: dict[str, Any] = {
        "taskId": task_id,
        "status": status,
        "statusMessage": payload.get("statusMessage"),
        "createdAt": payload.get("createdAt"),
        "lastUpdatedAt": payload.get("lastUpdatedAt"),
        "ttlMs": payload.get("ttlMs"),
        "pollIntervalMs": task_poll_interval_ms(payload.get("pollIntervalMs")),
    }
    if "result" in payload:
        normalized["result"] = payload.get("result")
    if "error" in payload:
        normalized["error"] = payload.get("error")
    if "inputRequests" in payload:
        normalized["inputRequests"] = payload.get("inputRequests")
    return normalized


def task_status_snapshot(payload: Mapping[str, Any] | None) -> bool:
    """True when a flat task wire shape has a valid status and camelCase id."""
    return bool(
        isinstance(payload, Mapping)
        and task_status_valid(payload.get("status"))
        and isinstance(payload.get("taskId"), str)
    )


def tasks_capability_declared(capabilities: Mapping[str, Any] | None) -> bool:
    if not isinstance(capabilities, Mapping):
        return False
    extensions = capabilities.get("extensions")
    if not isinstance(extensions, Mapping):
        return False
    return isinstance(extensions.get(TASKS_EXTENSION_ID), Mapping)


# ---------------------------------------------------------------------------
# Client-side task polling claim (2026-07-28 extension)
# ---------------------------------------------------------------------------


def _task_models():
    from typing import Literal

    from mcp_types import Result
    from pydantic import ConfigDict, Field

    class FlatTaskResult(Result):
        """2026-07-28 flat CreateTaskResult (resultType: "task")."""

        model_config = ConfigDict(populate_by_name=True, extra="allow")

        result_type: Literal["task"] = Field(default="task", alias="resultType")
        task_id: str = Field(alias="taskId")
        status: str
        status_message: str | None = Field(default=None, alias="statusMessage")
        created_at: str | None = Field(default=None, alias="createdAt")
        last_updated_at: str | None = Field(default=None, alias="lastUpdatedAt")
        ttl_ms: int | None = Field(default=None, alias="ttlMs")
        poll_interval_ms: int | None = Field(default=None, alias="pollIntervalMs")

    return FlatTaskResult


async def send_tasks_request(
    session: Any,
    method: str,
    params: Mapping[str, Any],
    *,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send a 2026-07-28 tasks extension request and return the raw result dict.

    The pinned SDK's ClientSession send_request surface does not include
    extension methods, so this uses the same dispatcher + modern per-request
    envelope/header stamp the SDK uses for core methods.
    """
    if method not in TASKS_METHODS:
        raise ValueError(f"not a tasks extension method: {method}")
    version = getattr(session, "protocol_version", None)
    if version not in MODERN_PROTOCOL_VERSIONS:
        raise RuntimeError("tasks extension requires a 2026-07-28 connection")
    body_params = dict(params or {})
    meta = dict(body_params.get("_meta") or {})
    meta.setdefault(PROTOCOL_VERSION_META_KEY, version)
    meta.setdefault(CLIENT_INFO_META_KEY, {"name": "machina", "version": "1"})
    meta.setdefault(
        CLIENT_CAPABILITIES_META_KEY,
        {"extensions": {TASKS_EXTENSION_ID: {}}},
    )
    body_params["_meta"] = meta
    # Lowercase keys match the transport's cached header names so dict
    # replacement overrides instead of emitting duplicate HTTP headers.
    headers = {
        MCP_PROTOCOL_VERSION_HEADER.lower(): version,
        MCP_METHOD_HEADER.lower(): method,
    }
    opts: dict[str, Any] = {"headers": headers}
    if timeout is not None and timeout > 0:
        opts["timeout"] = timeout
    raw = await session._dispatcher.send_raw_request(method, body_params, opts)
    return raw if isinstance(raw, dict) else {}


async def resolve_task_result(
    claim: Any,
    ctx: Any,
    *,
    cancel_on_input_required: bool = True,
) -> Any:
    """Poll a 2026-07-28 task claim to completion and return a CallToolResult."""
    import asyncio
    import time

    from mcp.types import CallToolResult, TextContent

    status = str(getattr(claim, "status", "") or "")
    task_id = str(getattr(claim, "task_id", "") or "")
    deadline = time.monotonic() + float(ctx.read_timeout_seconds or 60.0)
    poll_interval = task_poll_interval_ms(getattr(claim, "poll_interval_ms", None))

    def _text_error(message: str) -> Any:
        return CallToolResult(
            content=[TextContent(type="text", text=message)],
            is_error=True,
        )

    async def _best_effort_cancel() -> None:
        try:
            remaining = max(0.5, deadline - time.monotonic())
            await send_tasks_request(
                ctx.session,
                "tasks/cancel",
                {"taskId": task_id},
                timeout=min(remaining, 5.0),
            )
        except Exception:
            pass

    polls = 0
    while True:
        if not task_status_valid(status):
            return _text_error(f"MCP task {task_id} returned an invalid status")
        if task_is_terminal(status):
            break
        decision = task_poll_decision(status, polls)
        if decision == "cancel_required":
            if cancel_on_input_required:
                await _best_effort_cancel()
            return _text_error("MCP task requires interactive input; connector cancelled it")
        if decision == "exhausted":
            await _best_effort_cancel()
            return _text_error("MCP task polling exhausted before completion")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            await _best_effort_cancel()
            return _text_error("MCP task timed out while polling")
        await asyncio.sleep(min(poll_interval / 1000.0, remaining, 0.5))
        polls += 1
        try:
            raw = await send_tasks_request(
                ctx.session,
                "tasks/get",
                {"taskId": task_id},
                timeout=min(max(1.0, deadline - time.monotonic()), 30.0),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return _text_error(f"MCP task poll failed: {type(exc).__name__}")
        snapshot = task_wire_status(raw)
        if snapshot is None:
            return _text_error("MCP task poll returned an invalid task shape")
        status = str(snapshot["status"])
        if snapshot.get("pollIntervalMs"):
            poll_interval = task_poll_interval_ms(snapshot.get("pollIntervalMs"))
        if status == "completed":
            result = snapshot.get("result")
            if not isinstance(result, Mapping):
                return _text_error("MCP task completed without a result")
            return CallToolResult.model_validate(dict(result))
        if status == "failed":
            error = snapshot.get("error")
            message = "MCP task failed"
            if isinstance(error, Mapping):
                message = str(error.get("message") or message)
            return _text_error(message)
        if status == "cancelled":
            return _text_error("MCP task was cancelled")
    if status == "completed":
        result = getattr(claim, "result", None)
        if isinstance(result, Mapping):
            return CallToolResult.model_validate(dict(result))
        return _text_error("MCP task completed without a result")
    if status == "failed":
        error = getattr(claim, "error", None)
        message = str(error.get("message") if isinstance(error, Mapping) else "MCP task failed")
        return _text_error(message)
    return _text_error("MCP task was cancelled")


def tasks_client_claim() -> Any:
    """Build the ResultClaim advertising and resolving 2026-07-28 task handles."""
    from mcp.client.extension import ResultClaim

    FlatTaskResult = _task_models()

    async def _resolve(claim: Any, ctx: Any) -> Any:
        return await resolve_task_result(claim, ctx)

    return ResultClaim(
        result_type="task",
        model=FlatTaskResult,
        resolve=_resolve,
        method="tools/call",
        protocol_versions=frozenset({MCP_PROTOCOL_VERSION}),
    )


def tasks_result_model() -> type[Any]:
    return _task_models()
