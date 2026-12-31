"""Context OS MCP tool catalog and handlers.

Every tool receives its effective project/session from the request arguments
constrained by the caller's token (HTTP) or local defaults (stdio). Inputs and
outputs are bounded; search/read pages carry omission disclosures, exact
character offsets, and revision-bound cursors that fail closed when stale.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from machina.context_os import engine
from machina.context_os.constants import (
    ARTIFACT_SCAN_LIMIT,
    DEFAULT_BODY_READ_LIMIT,
    DEFAULT_BUDGET_CHARS,
    DEFAULT_OUTPUT_CHARS,
    DEFAULT_PROJECT,
    DEFAULT_SEARCH_LIMIT,
    DEFAULT_SESSION,
    ENTRY_KINDS,
    ERR_CANCELLED,
    ERR_INTERNAL,
    ERR_INVALID_ARGUMENT,
    ERR_INVALID_CURSOR,
    ERR_NOT_FOUND,
    ERR_READ_ONLY,
    ERR_SCOPE_DENIED,
    ERR_STALE_CURSOR,
    MAX_ADAPTIVE_CHARS,
    MAX_BUDGET_CHARS,
    MAX_CHECKPOINT_CONSTRAINTS,
    MAX_CHECKPOINT_FINDINGS,
    MAX_CHECKPOINT_QUESTIONS,
    MAX_CONTENT_CHARS,
    MAX_CURSOR_CHARS,
    MAX_ENTRIES,
    MAX_MEMORY_CONTENT_CHARS,
    MAX_OUTPUT_CHARS,
    MAX_QUERY_CHARS,
    MAX_SEARCH_LIMIT,
    MEMORY_CATEGORIES,
    MIN_BUDGET_CHARS,
    MIN_OUTPUT_CHARS,
    ROLE_RO,
    SCOPE_NAME_MAX_CHARS,
    SCOPE_NAME_PATTERN,
    TOOL_LIST_PAGE_SIZE,
    TOOL_NAMES,
    WRITE_TOOLS,
)
from machina.context_os.store import ContextOSStore, StoreCorruptError, StoreError
from machina.context_os.validation import (
    SchemaError,
    ValidationError,
    _check_schema,
    validate_arguments,
)

logger = logging.getLogger("machina.context_os.tools")

__all__ = ["AuthContext", "ToolError", "ToolDispatcher"]

_COMPRESSION_ID_RE = re.compile(r"^cx_[0-9a-f]{24}$")
_CHUNK_ID_RE = re.compile(r"^ch_[0-9a-f]{24}$")
_ARTIFACT_ID_RE = re.compile(r"^art_[0-9a-f]{24}$")

_MAX_SCOPE_ECHO = 32


class ToolError(Exception):
    def __init__(self, code: str, message: str, *, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


@dataclass(frozen=True)
class AuthContext:
    """``token`` is the verified token record for HTTP, or None for local stdio."""

    token: dict[str, Any] | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    handler: Callable[
        [dict[str, Any], AuthContext, threading.Event | None], tuple[str, dict[str, Any]]
    ]


def _scope_props() -> dict[str, Any]:
    return {
        "project": {
            "type": "string",
            "minLength": 1,
            "maxLength": SCOPE_NAME_MAX_CHARS,
            "pattern": SCOPE_NAME_PATTERN,
            "description": "Project scope label. Tokens pin this value; local stdio defaults to config.",
        },
        "session": {
            "type": "string",
            "minLength": 1,
            "maxLength": SCOPE_NAME_MAX_CHARS,
            "pattern": SCOPE_NAME_PATTERN,
            "description": "Session scope label. Tokens pin this value unless paired with all-sessions.",
        },
    }


def _max_chars_prop(default: int = DEFAULT_OUTPUT_CHARS) -> dict[str, Any]:
    return {
        "type": "integer",
        "minimum": MIN_OUTPUT_CHARS,
        "maximum": MAX_OUTPUT_CHARS,
        "default": default,
        "description": "Maximum characters in the model-visible text result (bounded).",
    }


def _cursor_prop() -> dict[str, Any]:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": MAX_CURSOR_CHARS,
        "description": "Continuation cursor from the previous page; stale or malformed cursors are rejected.",
    }


def _checkpoint_properties() -> dict[str, Any]:
    return {
        "task_brief": {
            "type": "string",
            "maxLength": 100_000,
            "description": "Optional verbatim task brief (bounded to 1600 chars, keeping both ends).",
        },
        "objective": {"type": "string", "minLength": 1, "maxLength": 500},
        "expected_artifact": {"type": "string", "minLength": 1, "maxLength": 500},
        "constraints": {
            "type": "array",
            "maxItems": MAX_CHECKPOINT_CONSTRAINTS,
            "items": {"type": "string", "maxLength": 300},
        },
        "read_only_scope": {"type": "string", "maxLength": 500},
        "findings": {
            "type": "array",
            "maxItems": MAX_CHECKPOINT_FINDINGS,
            "items": {
                "type": "object",
                "properties": {
                    "finding": {"type": "string", "minLength": 1, "maxLength": 300},
                    "count": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000},
                },
                "required": ["finding", "count"],
                "additionalProperties": False,
            },
        },
        "unresolved_questions": {
            "type": "array",
            "maxItems": MAX_CHECKPOINT_QUESTIONS,
            "items": {"type": "string", "maxLength": 300},
        },
        "next_action": {"type": "string", "minLength": 1, "maxLength": 500},
    }


def _checkpoint_object_schema() -> dict[str, Any]:
    props = _checkpoint_properties()
    return {
        "type": "object",
        "properties": props,
        "required": [
            "objective",
            "expected_artifact",
            "constraints",
            "read_only_scope",
            "findings",
            "unresolved_questions",
            "next_action",
        ],
        "additionalProperties": False,
    }


def build_schemas() -> dict[str, dict[str, Any]]:
    """Build the closed JSON Schema for each tool (validated at import)."""
    schemas: dict[str, dict[str, Any]] = {}
    scope = _scope_props()

    schemas["context_checkpoint"] = {
        "type": "object",
        "properties": {
            **scope,
            **_checkpoint_properties(),
            "source": {"type": "string", "maxLength": 64},
            "activate": {"type": "boolean", "default": True},
            "max_chars": _max_chars_prop(),
        },
        "required": ["objective", "expected_artifact", "next_action"],
        "additionalProperties": False,
    }

    schemas["context_compress"] = {
        "type": "object",
        "properties": {
            **scope,
            "content": {
                "type": "string",
                "maxLength": MAX_CONTENT_CHARS,
                "description": "Exact content to compress (provide content XOR entries).",
            },
            "kind": {"type": "string", "enum": list(ENTRY_KINDS), "default": "chunk"},
            "entries": {
                "type": "array",
                "maxItems": MAX_ENTRIES,
                "description": "Structured transcript/tool entries (provide content XOR entries).",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(ENTRY_KINDS)},
                        "content": {"type": "string", "maxLength": 400_000},
                        "tool": {"type": "string", "maxLength": 80},
                        "args": {"type": ["object", "string"], "maxProperties": 32},
                        "status": {"type": "string", "maxLength": 40},
                        "call_id": {"type": "string", "maxLength": 80},
                        "source": {"type": "string", "maxLength": 64},
                    },
                    "required": ["kind"],
                    "additionalProperties": False,
                },
            },
            "source": {"type": "string", "maxLength": 64},
            "checkpoint": _checkpoint_object_schema(),
            "include_checkpoint": {"type": "boolean", "default": True},
            "mode": {"type": "string", "enum": ["receipts", "adaptive"], "default": "receipts"},
            "adaptive": {
                "type": "object",
                "properties": {
                    "l1": {"type": "string", "maxLength": MAX_ADAPTIVE_CHARS},
                    "l2": {"type": "string", "maxLength": 600},
                },
                "additionalProperties": False,
            },
            "budget_chars": {
                "type": "integer",
                "minimum": MIN_BUDGET_CHARS,
                "maximum": MAX_BUDGET_CHARS,
                "default": DEFAULT_BUDGET_CHARS,
                "description": "Hard character budget for the rendered view (640-8000).",
            },
        },
        "required": [],
        "additionalProperties": False,
    }

    schemas["context_decompress"] = {
        "type": "object",
        "properties": {
            **scope,
            "compression_id": {
                "type": "string",
                "minLength": 27,
                "maxLength": 27,
                "pattern": "^cx_[0-9a-f]{24}$",
                "description": "Reversible handle returned by context_compress.",
            },
            "tier": {"type": "string", "enum": ["exact", "L1", "L2"], "default": "exact"},
            "offset": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000, "default": 0},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20_000,
                "default": DEFAULT_BODY_READ_LIMIT,
            },
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["compression_id"],
        "additionalProperties": False,
    }

    schemas["context_search"] = {
        "type": "object",
        "properties": {
            **scope,
            "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
            "kind": {"type": "string", "enum": list(ENTRY_KINDS)},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_SEARCH_LIMIT,
                "default": DEFAULT_SEARCH_LIMIT,
            },
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    schemas["context_read"] = {
        "type": "object",
        "properties": {
            **scope,
            "chunk_id": {
                "type": "string",
                "minLength": 27,
                "maxLength": 27,
                "pattern": "^ch_[0-9a-f]{24}$",
            },
            "offset": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000, "default": 0},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20_000,
                "default": DEFAULT_BODY_READ_LIMIT,
            },
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["chunk_id"],
        "additionalProperties": False,
    }

    schemas["artifact_read"] = {
        "type": "object",
        "properties": {
            **scope,
            "artifact_id": {
                "type": "string",
                "minLength": 28,
                "maxLength": 28,
                "pattern": "^art_[0-9a-f]{24}$",
            },
            "offset": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000, "default": 0},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20_000,
                "default": DEFAULT_BODY_READ_LIMIT,
            },
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["artifact_id"],
        "additionalProperties": False,
    }

    schemas["artifact_search"] = {
        "type": "object",
        "properties": {
            **scope,
            "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
            "artifact_id": {"type": "string", "maxLength": 28, "pattern": "^$|^art_[0-9a-f]{24}$"},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_LIMIT, "default": 5},
            "mode": {"type": "string", "enum": ["literal", "ranked"], "default": "literal"},
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    schemas["memory_digest"] = {
        "type": "object",
        "properties": {
            **scope,
            "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
            "category": {"type": "string", "enum": list(MEMORY_CATEGORIES)},
            "max_items": {"type": "integer", "minimum": 1, "maximum": 12, "default": 6},
            "max_chars": {"type": "integer", "minimum": 120, "maximum": 4000, "default": 1200},
            "selection": {"type": "string", "enum": ["mmr", "topk"], "default": "mmr"},
            "include_dates": {"type": "boolean", "default": True},
            "adaptive_dates": {"type": "boolean", "default": False},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    schemas["memory_remember"] = {
        "type": "object",
        "properties": {
            **scope,
            "content": {"type": "string", "minLength": 1, "maxLength": MAX_MEMORY_CONTENT_CHARS},
            "category": {"type": "string", "enum": list(MEMORY_CATEGORIES), "default": "fact"},
            "importance": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
            "source": {"type": "string", "maxLength": 64},
        },
        "required": ["content"],
        "additionalProperties": False,
    }

    schemas["memory_recall"] = {
        "type": "object",
        "properties": {
            **scope,
            "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
            "category": {"type": "string", "enum": list(MEMORY_CATEGORIES)},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_LIMIT, "default": 5},
            "cursor": _cursor_prop(),
            "max_chars": _max_chars_prop(),
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    for name, schema in schemas.items():
        _check_schema(schema, name)
    return schemas


_DESCRIPTIONS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "context_checkpoint": (
        "Save a validated structured checkpoint",
        "Save the task brief, objective, expected artifact, constraints, findings with exact counts, open questions, and next action as the active checkpoint for this project/session scope. Deterministic id/digest; repeating the same checkpoint is idempotent. Later context_compress calls fold the active checkpoint automatically.",
        {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "context_compress": (
        "Compress context into a reversible bounded view",
        "Replace long content or transcript entries with deterministic receipts, a pinned working ledger (artifacts, targets, failures, outcomes, notes), and the active checkpoint within budget_chars. Returns compression_id for exact context_decompress recovery and creates searchable artifacts; oversized tool results get artifact pointers. mode=adaptive accepts a model-written summary (adaptive.l1/l2) plus a fallback ledger; invalid/empty summaries fall back to receipts. Omitted counts are always disclosed.",
        {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "context_decompress": (
        "Recover compressed context exactly or by tier",
        "Paged recovery of a context_compress result. tier=exact returns the stored source verbatim (redacted before persistence); tier=L1 returns the rendered receipts/ledger view; tier=L2 returns the compact headline. Resume with next_cursor; stale or mismatched cursors are rejected.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "context_search": (
        "Search this scope's stored context chunks",
        "Deterministic lexical search over stored chunks in this project/session scope. Returns chunk ids, scores, and bounded excerpts; use context_read for one exact chunk. Cursors are bound to the scope generation and query and must be restarted after writes.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "context_read": (
        "Read one exact stored context chunk",
        "Character-paged read of one chunk by id within this scope. The envelope is bounded by max_chars; resume with next_cursor, and a cursor bound to a different chunk revision is rejected explicitly.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "artifact_read": (
        "Read one retained artifact exactly",
        "Character-paged read of an immutable retained artifact (compression sources or oversized tool results) by id within this scope. Returns exact character offsets, revision hash, and a revision-bound continuation cursor.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "artifact_search": (
        "Search retained artifacts in this scope",
        "Search this scope's artifacts with case-insensitive literal substring matching (default, exact character positions) or ranked mode. Discloses scanned artifacts and scan limits; returns next_cursor so an empty page never implies absence. A single artifact_id scopes the search to one artifact.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "memory_digest": (
        "Build a bounded provenance memory digest",
        "Retrieve candidate memories in this scope for a query, collapse duplicates, select complementary facts with MMR or top-k within bounded facts/characters, disclose omitted facts, and render category/source provenance with optional adaptive dates.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "memory_remember": (
        "Remember a provenance-tagged memory",
        "Store one durable fact, preference, decision, event, or transient note in this scope with source/session provenance. Secrets are redacted before persistence; identical content in the same scope is idempotent and returns the existing memory id.",
        {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    "memory_recall": (
        "Recall relevant provenance memories",
        "Search stored memories in this scope for a query with deterministic lexical relevance and importance, returning bounded excerpts with category, importance, source, and session labels. Paged with scope-epoch-bound cursors.",
        {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
}


def _new_event() -> threading.Event:
    return threading.Event()


class ToolDispatcher:
    """Validated tool catalog + handlers over a :class:`ContextOSStore`."""

    def __init__(
        self,
        store: ContextOSStore,
        *,
        local_project: str = DEFAULT_PROJECT,
        local_session: str = DEFAULT_SESSION,
    ) -> None:
        self.store = store
        if not engine.valid_scope_name(local_project) or not engine.valid_scope_name(local_session):
            raise ValueError("local_project and local_session must be valid scope labels")
        self.local_project = local_project
        self.local_session = local_session
        self._schemas = build_schemas()
        missing = set(TOOL_NAMES) - set(self._schemas) - set(_DESCRIPTIONS)
        if missing:
            raise SchemaError(f"missing tool definitions: {sorted(missing)}")
        self._specs: dict[str, ToolSpec] = {}
        for name in TOOL_NAMES:
            title, description, annotations = _DESCRIPTIONS[name]
            handler = getattr(self, f"_handle_{name}")
            self._specs[name] = ToolSpec(
                name=name,
                title=title,
                description=description,
                input_schema=self._schemas[name],
                annotations=dict(annotations),
                handler=handler,
            )
        definitions = [
            {
                "name": spec.name,
                "title": spec.title,
                "description": spec.description,
                "inputSchema": spec.input_schema,
                "annotations": spec.annotations,
            }
            for spec in self._specs.values()
        ]
        self._catalog_hash = engine.hash16(engine.canonical_json(definitions))
        self._definitions = definitions

    # ── catalog / dispatch ───────────────────────────────────────────────

    def tool_definitions(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._definitions)

    def is_known_tool(self, name: str) -> bool:
        return name in self._specs

    def list_tools_page(
        self, cursor: str | None = None, *, page_size: int = TOOL_LIST_PAGE_SIZE
    ) -> tuple[list[dict[str, Any]], str]:
        offset = 0
        if cursor is not None:
            try:
                payload = engine.decode_cursor(cursor, expected_op="tools_list")
            except engine.CursorError as error:
                raise ToolError(error.code, str(error)) from None
            if (
                payload.get("cat") != self._catalog_hash
                or not isinstance(payload.get("off"), int)
                or isinstance(payload.get("off"), bool)
            ):
                raise ToolError(ERR_STALE_CURSOR, "tools/list cursor is stale; restart pagination")
            offset = payload["off"]
            if offset < 0 or offset > len(self._definitions):
                raise ToolError(ERR_INVALID_CURSOR, "tools/list cursor offset is out of range")
        end = min(offset + page_size, len(self._definitions))
        page = copy.deepcopy(self._definitions[offset:end])
        next_cursor = ""
        if end < len(self._definitions):
            next_cursor = engine.encode_cursor(
                {"v": 1, "op": "tools_list", "off": end, "cat": self._catalog_hash}
            )
        return page, next_cursor

    def call_tool(
        self,
        name: str,
        arguments: Any,
        auth: AuthContext | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Validate and execute one tool call; returns a CallToolResult-shaped dict."""
        auth = auth or AuthContext()
        if cancel_event is not None and cancel_event.is_set():
            return self._error_result(ToolError(ERR_CANCELLED, "request cancelled"))
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            args = validate_arguments(self._schemas[name], arguments)
        except ValidationError as error:
            return self._error_result(
                ToolError(ERR_INVALID_ARGUMENT, str(error), extra={"field": error.field})
            )
        except KeyError:
            return self._error_result(ToolError(ERR_NOT_FOUND, "unknown tool"))
        token = auth.token
        if token is not None and token.get("role") == ROLE_RO and name in WRITE_TOOLS:
            return self._error_result(
                ToolError(ERR_READ_ONLY, "this token is read-only; write tools are not permitted")
            )
        try:
            text, structured = self._specs[name].handler(args, auth, cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                return self._error_result(ToolError(ERR_CANCELLED, "request cancelled"))
            text = engine.redact_text(text) if isinstance(text, str) else str(text)
            return {"content": [{"type": "text", "text": text}], "structuredContent": structured}
        except ToolError as error:
            return self._error_result(error)
        except engine.ToolValidationError as error:
            return self._error_result(ToolError(error.code, str(error)))
        except engine.CursorError as error:
            return self._error_result(ToolError(error.code, str(error)))
        except engine.ScopeDenied as error:
            return self._error_result(ToolError(ERR_SCOPE_DENIED, str(error)))
        except StoreCorruptError as error:
            logger.error("context_os store corrupt: %s", type(error).__name__)
            return self._error_result(
                ToolError("store_corrupt", "local store is corrupt; run context-os doctor")
            )
        except StoreError as error:
            return self._error_result(ToolError(error.code, error.message))
        except ValueError as error:
            return self._error_result(ToolError(ERR_INVALID_ARGUMENT, str(error)))
        except Exception as error:  # noqa: BLE001 - never leak internals/secrets
            logger.error("context_os tool %s failed: %s", name, type(error).__name__)
            return self._error_result(
                ToolError(ERR_INTERNAL, "internal error while executing tool")
            )

    @staticmethod
    def _error_result(error: ToolError) -> dict[str, Any]:
        message = engine.bound_text(error.message, 600)
        code = error.code
        text = f"[context_os error code={code}] {message}"
        payload: dict[str, Any] = {"code": code, "message": message}
        payload.update(error.extra)
        return {
            "content": [{"type": "text", "text": text[:MAX_OUTPUT_CHARS]}],
            "structuredContent": {"error": payload},
            "isError": True,
        }

    # ── scope / helpers ──────────────────────────────────────────────────

    def _scope(self, auth: AuthContext, args: dict[str, Any]) -> engine.EffectiveScope:
        return engine.authorize_scope(
            auth.token,
            requested_project=args.get("project"),
            requested_session=args.get("session"),
            local_project=self.local_project,
            local_session=self.local_session,
        )

    @staticmethod
    def _label(value: str, limit: int = _MAX_SCOPE_ECHO) -> str:
        return engine.bound_text(engine.redact_text(value or "-"), limit)

    @classmethod
    def _redact_checkpoint(cls, value: Any) -> Any:
        if isinstance(value, str):
            return engine.redact_text(value)
        if isinstance(value, list):
            return [cls._redact_checkpoint(item) for item in value]
        if isinstance(value, dict):
            return {key: cls._redact_checkpoint(item) for key, item in value.items()}
        return value

    def _epoch(self, scope: engine.EffectiveScope) -> tuple[str, int]:
        epoch = self.store.scope_epoch(scope.project, scope.session)
        if epoch is None:
            raise ToolError(
                ERR_STALE_CURSOR, "scope changed or has no data; restart from the first page"
            )
        return epoch

    @staticmethod
    def _check_cancel(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise ToolError(ERR_CANCELLED, "request cancelled")

    def _source_label(self, args: dict[str, Any], scope: engine.EffectiveScope) -> str:
        raw = args.get("source")
        if isinstance(raw, str) and raw.strip():
            return engine.bound_text(engine.redact_text(raw.strip()), 64)
        return scope.session[:64]

    # ── handlers: checkpoint / compress / decompress ─────────────────────

    def _handle_context_checkpoint(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        cap = engine.resolve_output_chars(args.get("max_chars"))
        raw = {
            "objective": args["objective"],
            "expected_artifact": args["expected_artifact"],
            "constraints": args.get("constraints", []),
            "read_only_scope": args.get("read_only_scope", ""),
            "findings": args.get("findings", []),
            "unresolved_questions": args.get("unresolved_questions", []),
            "next_action": args["next_action"],
            "task_brief": args.get("task_brief", ""),
        }
        try:
            validated = engine.validate_checkpoint(raw)
        except ValueError as error:
            raise ToolError(ERR_INVALID_ARGUMENT, str(error)) from None
        # Redact every persisted/rendered field before the digest and id are
        # derived, so a secret in a checkpoint is never stored or echoed.
        validated = self._redact_checkpoint(validated)
        digest = engine.checkpoint_digest(validated)
        checkpoint_id = engine.make_checkpoint_id(scope.project, scope.session, validated)
        rendered_lines = engine.render_checkpoint_lines(validated)
        rendered = "\n".join(rendered_lines)
        source = self._source_label(args, scope)
        activate = bool(args.get("activate", True))
        row = self.store.save_checkpoint(
            scope.project,
            scope.session,
            checkpoint_id=checkpoint_id,
            digest=digest,
            checkpoint=validated,
            rendered=rendered,
            source=source,
            activate=activate,
        )
        header = (
            f"[context_os checkpoint id={checkpoint_id} digest={digest[:16]} "
            f"active={str(bool(row['active'])).lower()} created={str(bool(row['created'])).lower()} "
            f"duplicate={str(not bool(row['created'])).lower()} project={self._label(scope.project)} "
            f"session={self._label(scope.session)} source={self._label(source)}]"
        )
        text, returned, omitted = _fit_lines(header, rendered_lines, cap, "checkpoint lines")
        structured = {
            "checkpoint_id": checkpoint_id,
            "digest": digest,
            "active": bool(row["active"]),
            "created": bool(row["created"]),
            "duplicate": not bool(row["created"]),
            "project": scope.project,
            "session": scope.session,
            "source": source,
            "created_at": row.get("created_at", ""),
            "rendered_chars": len(rendered),
            "lines_total": len(rendered_lines),
            "lines_returned": returned,
            "lines_omitted": omitted,
            "token_estimate": engine.approx_tokens(text),
            "next_action": validated["next_action"],
            "objective": validated["objective"],
        }
        return text, structured

    def _handle_context_compress(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        self._check_cancel(cancel_event)
        has_content = "content" in args
        has_entries = "entries" in args
        if has_content and has_entries:
            raise ToolError(ERR_INVALID_ARGUMENT, "provide exactly one of content or entries")
        if not has_content and not has_entries:
            raise ToolError(ERR_INVALID_ARGUMENT, "provide content or entries")
        source_label = self._source_label(args, scope)
        if has_content:
            content = args.get("content", "")
            kind = args.get("kind", "chunk")
            entries = engine.normalize_single_content(
                content,
                kind=kind,
                source=source_label,
                project=scope.project,
                session=scope.session,
            )
            redacted_content = engine.redact_text(content)
            source_text = redacted_content
            source_kind = "content"
            redacted_any = redacted_content != content
        else:
            raw_entries = args.get("entries", [])
            entries = engine.normalize_entries(
                raw_entries, project=scope.project, session=scope.session
            )
            public = [
                {
                    "kind": entry["kind"],
                    "content": entry["content"],
                    "tool": entry["tool"],
                    "args": entry["args"],
                    "status": entry["status"],
                    "call_id": entry["call_id"],
                    "source": entry["source"],
                }
                for entry in entries
            ]
            source_text = engine.canonical_json(public)
            source_kind = "entries"
            redacted_any = any(entry["redacted"] for entry in entries) or any(
                entry["content"] != (raw.get("content", "") if isinstance(raw, dict) else "")
                for entry, raw in zip(entries, raw_entries)
            )
        budget = engine.resolve_budget(args.get("budget_chars"))
        mode_requested = args.get("mode", "receipts")
        adaptive = args.get("adaptive") or {}
        adaptive_l1 = adaptive.get("l1") if isinstance(adaptive, dict) else None
        adaptive_l2 = adaptive.get("l2") if isinstance(adaptive, dict) else None
        validated_checkpoint: dict[str, Any] | None = None
        if "checkpoint" in args:
            try:
                validated_checkpoint = engine.validate_checkpoint(args["checkpoint"])
            except ValueError as error:
                raise ToolError(ERR_INVALID_ARGUMENT, str(error)) from None
        elif args.get("include_checkpoint", True):
            latest = self.store.latest_checkpoint(scope.project, scope.session)
            if latest is not None:
                try:
                    validated_checkpoint = engine.validate_checkpoint(latest.get("checkpoint"))
                except ValueError:
                    validated_checkpoint = None
        checkpoint_digest = (
            engine.checkpoint_digest(validated_checkpoint) if validated_checkpoint else ""
        )
        now = self.store.now()
        span_id = engine.make_span_id(scope.project, scope.session, source_text)
        compression_id = engine.make_compression_id(
            span_id,
            mode_requested,
            budget,
            adaptive_l1 if mode_requested == "adaptive" else None,
            adaptive_l2 if mode_requested == "adaptive" else None,
            checkpoint_digest,
            kind=source_kind,
            source_label=source_label,
        )
        pack = engine.pack_view(
            entries,
            checkpoint=validated_checkpoint,
            compression_id=compression_id,
            span_id=span_id,
            source_sha256=engine.sha256_hex(source_text),
            original_chars=len(source_text),
            project=scope.project,
            session=scope.session,
            budget_chars=budget,
            timestamp=now,
            mode_requested=mode_requested,
            adaptive_text=adaptive_l1,
            adaptive_l2=adaptive_l2,
            source_label=source_label,
        )
        self._check_cancel(cancel_event)
        source_artifact_id = engine.make_artifact_id(
            scope.project, scope.session, "compression_source", source_text, source_label
        )
        artifacts: list[dict[str, Any]] = [
            {
                "id": source_artifact_id,
                "kind": "compression_source",
                "content": source_text,
                "source": source_label,
                "created_at": now,
                "complete": True,
            }
        ]
        seen_artifacts = {source_artifact_id}
        for entry in entries:
            artifact_id = entry.get("artifact") or ""
            if not artifact_id:
                continue
            expected = engine.make_artifact_id(
                scope.project, scope.session, "tool_result", entry["content"], ""
            )
            entry["artifact"] = expected
            if expected in seen_artifacts:
                continue
            seen_artifacts.add(expected)
            artifacts.append(
                {
                    "id": expected,
                    "kind": "tool_result",
                    "content": entry["content"],
                    "source": entry.get("source") or source_label,
                    "created_at": now,
                    "complete": True,
                }
            )
        chunks = [
            {
                "id": entry["id"],
                "kind": entry["kind"],
                "content": entry["content"],
                "sha256": engine.sha256_hex(entry["content"]),
                "source": entry.get("source") or source_label,
                "created_at": now,
                "payload": {
                    "kind": entry["kind"],
                    "tool": entry["tool"],
                    "args": entry["args"],
                    "status": entry["status"],
                    "call_id": entry["call_id"],
                    "source": entry["source"],
                    "index": entry["index"],
                    "artifact": entry.get("artifact", ""),
                },
            }
            for entry in entries
        ]
        payload = {
            "source_kind": source_kind,
            "total_receipts": pack["total_receipts"],
            "ledger": pack["ledger"],
            "span_id": span_id,
            "entry_count": len(entries),
        }
        if validated_checkpoint is not None:
            payload["checkpoint"] = validated_checkpoint
        compression = {
            "id": compression_id,
            "span_id": span_id,
            "mode_requested": pack["mode_requested"],
            "mode_used": pack["mode_used"],
            "budget_chars": budget,
            "original_chars": len(source_text),
            "view_chars": len(pack["view_text"]),
            "source_sha256": pack["source_sha256"],
            "source_text": source_text,
            "view_text": pack["view_text"],
            "tier_l1": pack["tier_l1"],
            "tier_l2": pack["tier_l2"],
            "artifact_id": source_artifact_id,
            "adaptive_truncated": pack["adaptive_truncated"],
            "checkpoint_truncated": pack["checkpoint_truncated"],
            "fallback": pack["fallback"],
            "omitted_receipts": pack["omitted_receipts"],
            "omitted_ledger_items": pack["omitted_ledger_items"],
            "redacted": redacted_any,
            "source_label": source_label,
            "created_at": now,
            "payload": payload,
        }
        row = self.store.save_compression(
            scope.project,
            scope.session,
            compression=compression,
            chunks=chunks,
            artifacts=artifacts,
        )
        duplicate = bool(row.get("duplicate"))
        stored_payload = row.get("payload") or payload
        view_text = str(row.get("view_text", pack["view_text"]))
        _ = view_text  # result text is bounded by budget_chars
        structured: dict[str, Any] = {
            "compression_id": str(row["id"]),
            "span_id": str(row["span_id"]),
            "artifact_id": str(row.get("artifact_id", source_artifact_id)),
            "artifact_ids": [item["id"] for item in artifacts],
            "source_sha256": str(row.get("source_sha256", pack["source_sha256"])),
            "original_chars": int(row.get("original_chars", len(source_text))),
            "view_chars": int(row.get("view_chars", len(pack["view_text"]))),
            "budget_chars": int(row.get("budget_chars", budget)),
            "token_estimate": engine.approx_tokens(view_text),
            "mode_requested": str(row.get("mode_requested", pack["mode_requested"])),
            "mode_used": str(row.get("mode_used", pack["mode_used"])),
            "fallback": bool(row.get("fallback", pack["fallback"])),
            "tier_l2": str(row.get("tier_l2", pack["tier_l2"])),
            "omitted_receipts": int(row.get("omitted_receipts", pack["omitted_receipts"])),
            "total_receipts": int(stored_payload.get("total_receipts", pack["total_receipts"])),
            "omitted_ledger_items": int(
                row.get("omitted_ledger_items", pack["omitted_ledger_items"])
            ),
            "checkpoint_truncated": bool(
                row.get("checkpoint_truncated", pack["checkpoint_truncated"])
            ),
            "adaptive_truncated": bool(row.get("adaptive_truncated", pack["adaptive_truncated"])),
            "redacted": bool(row.get("redacted", redacted_any)),
            "created": not duplicate,
            "duplicate": duplicate,
            "source_kind": source_kind,
            "source_label": str(row.get("source_label", source_label)),
            "project": scope.project,
            "session": scope.session,
            "created_at": str(row.get("created_at", now)),
            "entries": len(entries),
            "artifacts": [
                {"id": item["id"], "kind": item["kind"], "chars": len(item["content"])}
                for item in artifacts
            ],
            "checkpoint_attached": bool(validated_checkpoint is not None),
            "exact_recovery": f"context_decompress(compression_id={row['id']})",
        }
        return view_text, structured

    def _handle_context_decompress(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        compression_id = args["compression_id"]
        if not _COMPRESSION_ID_RE.match(compression_id):
            raise ToolError(ERR_INVALID_ARGUMENT, "compression_id must be a cx_ handle")
        tier = args.get("tier", "exact")
        cap = engine.resolve_output_chars(args.get("max_chars"))
        limit = max(1, min(int(args.get("limit", DEFAULT_BODY_READ_LIMIT)), 20_000))
        row = self.store.get_compression(scope.project, scope.session, compression_id)
        if row is None:
            raise ToolError(ERR_NOT_FOUND, "compression not found in this scope")
        if tier == "exact":
            full = str(row.get("source_text", ""))
            full_sha = str(row.get("source_sha256") or engine.sha256_hex(full))
        elif tier == "L1":
            full = str(row.get("tier_l1", ""))
            full_sha = engine.sha256_hex(full)
        else:
            full = str(row.get("tier_l2", ""))
            full_sha = engine.sha256_hex(full)
        offset = int(args.get("offset", 0))
        cursor = args.get("cursor")
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="dc")
            if (
                payload.get("cid") != compression_id
                or payload.get("tier") != tier
                or payload.get("sha") != full_sha[:16]
            ):
                raise ToolError(
                    ERR_STALE_CURSOR, "decompress cursor does not match this compression or tier"
                )
            cursor_off = payload.get("off")
            if (
                not isinstance(cursor_off, int)
                or isinstance(cursor_off, bool)
                or cursor_off < 0
                or cursor_off > len(full)
            ):
                raise ToolError(ERR_INVALID_CURSOR, "decompress cursor offset is invalid")
            if offset not in (0, cursor_off):
                raise ToolError(ERR_INVALID_CURSOR, "offset conflicts with cursor")
            offset = cursor_off

        def header_fn(off: int, end: int, total: int, truncated: bool) -> str:
            more = "; more remains" if truncated else ""
            return (
                f"[context_os decompress compression={compression_id} tier={tier} "
                f"project={self._label(scope.project)} session={self._label(scope.session)} "
                f"source={self._label(str(row.get('source_label') or '-'))} chars {off}-{end} of {total} "
                f"sha256={full_sha[:16]}{more}]"
            )

        def cursor_factory(next_off: int) -> str:
            return engine.encode_cursor(
                {
                    "v": 1,
                    "op": "dc",
                    "cid": compression_id,
                    "tier": tier,
                    "sha": full_sha[:16],
                    "off": next_off,
                }
            )

        page = _paged_envelope(
            "context_decompress",
            full_text=full,
            offset=offset,
            limit=limit,
            cap=cap,
            header_fn=header_fn,
            cursor_factory=cursor_factory,
        )
        structured = {
            "compression_id": compression_id,
            "span_id": row["span_id"],
            "tier": tier,
            "project": scope.project,
            "session": scope.session,
            "source_label": row.get("source_label", ""),
            "text": page["body"],
            "offset": page["offset"],
            "end": page["end"],
            "total_chars": page["total"],
            "sha256": full_sha,
            "truncated": page["truncated"],
            "next_cursor": page.get("next_cursor", ""),
            "mode_used": row.get("mode_used", "receipts"),
            "original_chars": row.get("original_chars", 0),
            "view_chars": row.get("view_chars", 0),
            "redacted": bool(row.get("redacted")),
            "artifact_id": row.get("artifact_id", ""),
            "created_at": row.get("created_at", ""),
            "refusal": page.get("refusal", ""),
        }
        return page["text"], structured

    # ── handlers: context search / read ──────────────────────────────────

    def _handle_context_search(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        query = engine.normalize_query(args.get("query"))
        kind = args.get("kind")
        limit = int(args.get("limit", DEFAULT_SEARCH_LIMIT))
        cap = engine.resolve_output_chars(args.get("max_chars"))
        query_hash = engine.hash16(query)
        epoch = self.store.scope_epoch(scope.project, scope.session)
        start = 0
        cursor = args.get("cursor")
        sid = epoch[0] if epoch else ""
        gen = epoch[1] if epoch else -1
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="cs")
            if epoch is None or not engine.cursor_matches(
                payload,
                op="cs",
                scope_id=epoch[0],
                generation=epoch[1],
                bindings={"qh": query_hash, "kind": kind or ""},
            ):
                raise ToolError(
                    ERR_STALE_CURSOR, "context_search cursor is stale; restart the search"
                )
            start = payload.get("off")
            if not isinstance(start, int) or isinstance(start, bool) or start < 0:
                raise ToolError(ERR_INVALID_CURSOR, "context_search cursor offset is invalid")
        chunks = self.store.list_chunks(scope.project, scope.session, kind=kind)
        self._check_cancel(cancel_event)
        scored: list[tuple[float, dict[str, Any]]] = []
        for index, chunk in enumerate(chunks):
            if index % 64 == 0:
                self._check_cancel(cancel_event)
            score = engine.score_text(query, chunk.get("content", ""))
            if score > 0:
                scored.append((score, chunk))
        scored.sort(
            key=lambda item: (-item[0], item[1].get("created_at", ""), item[1].get("id", ""))
        )
        total_matched = len(scored)
        matches = scored[:500]
        scan_truncated = total_matched > len(matches)
        if start > len(matches) or (start == len(matches) and matches):
            raise ToolError(ERR_INVALID_CURSOR, "context_search cursor offset is out of range")
        header_base = (
            f"[context_os search project={self._label(scope.project)} "
            f"session={self._label(scope.session)} scanned={len(chunks)} matched={total_matched} "
            f"scan_truncated={str(scan_truncated).lower()} query_sha={query_hash}"
        )

        def render(count: int) -> tuple[str, str, int]:
            selected = matches[start : start + count]
            next_off = start + count
            next_cursor = ""
            if next_off < len(matches):
                next_cursor = engine.encode_cursor(
                    {
                        "v": 1,
                        "op": "cs",
                        "sid": sid,
                        "gen": gen,
                        "qh": query_hash,
                        "kind": kind or "",
                        "off": next_off,
                    }
                )
            omitted_after = len(matches) - next_off
            header = f"{header_base} returned={count} offset={start} omitted_after={omitted_after}]"
            lines = [header]
            if not selected and total_matched == 0:
                lines.append("No matching context in this scope.")
            for score, chunk in selected:
                snippet = engine.snippet_around(chunk.get("content", ""), query, width=140)
                lines.append(
                    f"[chunk {chunk['id']} kind={chunk.get('kind', 'chunk')} score={score:.2f}] {snippet}"
                )
            if next_cursor:
                lines.append(f"next_cursor={next_cursor}")
            return "\n".join(lines), next_cursor, next_off

        page_count = min(limit, max(0, len(matches) - start))
        text = ""
        next_cursor = ""
        shown = 0
        # Always allow an empty page for zero matches; otherwise shrink until fit.
        while True:
            if page_count == 0 and total_matched > 0:
                # start == len(matches) is only possible with a cursor; handled as invalid.
                break
            text, next_cursor, next_off = render(page_count)
            if len(text) <= cap:
                shown = page_count
                break
            if page_count <= 1:
                refusal = _refusal("context_search", cap)
                return refusal, {
                    "project": scope.project,
                    "session": scope.session,
                    "refusal": refusal,
                    "scanned": len(chunks),
                    "matched": total_matched,
                }
            page_count -= 1
        if page_count == 0 and total_matched == 0:
            shown = 0
        results = []
        for score, chunk in matches[start : start + shown]:
            results.append(
                {
                    "chunk_id": chunk["id"],
                    "kind": chunk.get("kind", "chunk"),
                    "score": score,
                    "source": chunk.get("source", ""),
                    "created_at": chunk.get("created_at", ""),
                    "snippet": engine.snippet_around(chunk.get("content", ""), query, width=140),
                }
            )
        structured = {
            "project": scope.project,
            "session": scope.session,
            "query_sha256": query_hash,
            "scanned": len(chunks),
            "matched": total_matched,
            "scan_truncated": scan_truncated,
            "returned": len(results),
            "offset": start,
            "omitted_after": len(matches) - (start + len(results)),
            "next_cursor": next_cursor,
            "results": results,
        }
        return text, structured

    def _handle_context_read(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        chunk_id = args["chunk_id"]
        if not _CHUNK_ID_RE.match(chunk_id):
            raise ToolError(ERR_INVALID_ARGUMENT, "chunk_id must be a ch_ handle")
        cap = engine.resolve_output_chars(args.get("max_chars"))
        limit = max(1, min(int(args.get("limit", DEFAULT_BODY_READ_LIMIT)), 20_000))
        chunk = self.store.get_chunk(scope.project, scope.session, chunk_id)
        if chunk is None:
            raise ToolError(ERR_NOT_FOUND, "chunk not found in this scope")
        full = str(chunk.get("content", ""))
        revision = engine.sha256_hex(full)
        offset = int(args.get("offset", 0))
        cursor = args.get("cursor")
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="cr")
            if payload.get("cid") != chunk_id or payload.get("rev") != revision[:16]:
                raise ToolError(
                    ERR_STALE_CURSOR, "context_read cursor does not match this chunk revision"
                )
            cursor_off = payload.get("off")
            if (
                not isinstance(cursor_off, int)
                or isinstance(cursor_off, bool)
                or cursor_off < 0
                or cursor_off > len(full)
            ):
                raise ToolError(ERR_INVALID_CURSOR, "context_read cursor offset is invalid")
            if offset not in (0, cursor_off):
                raise ToolError(ERR_INVALID_CURSOR, "offset conflicts with cursor")
            offset = cursor_off

        def header_fn(off: int, end: int, total: int, truncated: bool) -> str:
            more = "; more remains — raise offset" if truncated else ""
            return (
                f"[context_read chunk={chunk_id} kind={chunk.get('kind', 'chunk')} "
                f"project={self._label(scope.project)} session={self._label(scope.session)} "
                f"source={self._label(str(chunk.get('source') or '-'))} chars {off}-{end} of {total} "
                f"sha256={revision[:16]}{more}]"
            )

        def cursor_factory(next_off: int) -> str:
            return engine.encode_cursor(
                {"v": 1, "op": "cr", "cid": chunk_id, "rev": revision[:16], "off": next_off}
            )

        page = _paged_envelope(
            "context_read",
            full_text=full,
            offset=offset,
            limit=limit,
            cap=cap,
            header_fn=header_fn,
            cursor_factory=cursor_factory,
        )
        structured = {
            "chunk_id": chunk_id,
            "kind": chunk.get("kind", "chunk"),
            "project": scope.project,
            "session": scope.session,
            "source": chunk.get("source", ""),
            "created_at": chunk.get("created_at", ""),
            "text": page["body"],
            "offset": page["offset"],
            "end": page["end"],
            "total_chars": page["total"],
            "sha256": revision,
            "truncated": page["truncated"],
            "next_cursor": page.get("next_cursor", ""),
            "refusal": page.get("refusal", ""),
        }
        return page["text"], structured

    # ── handlers: artifacts ──────────────────────────────────────────────

    def _handle_artifact_read(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        artifact_id = args["artifact_id"]
        if not _ARTIFACT_ID_RE.match(artifact_id):
            raise ToolError(ERR_INVALID_ARGUMENT, "artifact_id must be an art_ handle")
        cap = engine.resolve_output_chars(args.get("max_chars"))
        limit = max(1, min(int(args.get("limit", DEFAULT_BODY_READ_LIMIT)), 20_000))
        art = self.store.get_artifact(scope.project, scope.session, artifact_id)
        if art is None:
            raise ToolError(ERR_NOT_FOUND, "artifact not found in this scope")
        full = str(art.get("content", ""))
        revision = str(art.get("sha256") or engine.sha256_hex(full))
        offset = int(args.get("offset", 0))
        cursor = args.get("cursor")
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="ar")
            if payload.get("aid") != artifact_id or payload.get("rev") != revision[:16]:
                raise ToolError(
                    ERR_STALE_CURSOR, "artifact_read cursor does not match this artifact revision"
                )
            cursor_off = payload.get("off")
            if (
                not isinstance(cursor_off, int)
                or isinstance(cursor_off, bool)
                or cursor_off < 0
                or cursor_off > len(full)
            ):
                raise ToolError(ERR_INVALID_CURSOR, "artifact_read cursor offset is invalid")
            if offset not in (0, cursor_off):
                raise ToolError(ERR_INVALID_CURSOR, "offset conflicts with cursor")
            offset = cursor_off

        def header_fn(off: int, end: int, total: int, truncated: bool) -> str:
            more = "; more remains — raise offset" if truncated else ""
            return (
                f"[artifact_read artifact={artifact_id} kind={art.get('kind', 'artifact')} "
                f"project={self._label(scope.project)} session={self._label(scope.session)} "
                f"source={self._label(str(art.get('source') or '-'))} chars {off}-{end} of {total} "
                f"revision={revision[:16]}{more}]"
            )

        def cursor_factory(next_off: int) -> str:
            return engine.encode_cursor(
                {"v": 1, "op": "ar", "aid": artifact_id, "rev": revision[:16], "off": next_off}
            )

        page = _paged_envelope(
            "artifact_read",
            full_text=full,
            offset=offset,
            limit=limit,
            cap=cap,
            header_fn=header_fn,
            cursor_factory=cursor_factory,
        )
        structured = {
            "artifact_id": artifact_id,
            "kind": art.get("kind", "artifact"),
            "project": scope.project,
            "session": scope.session,
            "source": art.get("source", ""),
            "created_at": art.get("created_at", ""),
            "text": page["body"],
            "offset": page["offset"],
            "end": page["end"],
            "total_chars": page["total"],
            "sha256": revision,
            "content_revision": art.get("content_revision", f"sha256:{revision}"),
            "complete": bool(art.get("complete", 1)),
            "truncated": page["truncated"],
            "next_cursor": page.get("next_cursor", ""),
            "refusal": page.get("refusal", ""),
        }
        return page["text"], structured

    def _handle_artifact_search(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        query = engine.normalize_query(args.get("query"))
        artifact_filter = args.get("artifact_id", "") or ""
        limit = int(args.get("limit", 5))
        mode = args.get("mode", "literal")
        cap = engine.resolve_output_chars(args.get("max_chars"))
        query_hash = engine.hash16(engine.canonical_json([query, mode]))
        epoch = self.store.scope_epoch(scope.project, scope.session)
        sid = epoch[0] if epoch else ""
        gen = epoch[1] if epoch else -1
        all_artifacts = self.store.list_artifacts(scope.project, scope.session)
        if artifact_filter:
            artifacts = [art for art in all_artifacts if art["id"] == artifact_filter]
            if not artifacts:
                raise ToolError(ERR_NOT_FOUND, "artifact not found in this scope")
        else:
            artifacts = all_artifacts
        start_ai = 0
        start_mi = 0
        cursor = args.get("cursor")
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="as")
            if epoch is None or not engine.cursor_matches(
                payload,
                op="as",
                scope_id=epoch[0],
                generation=epoch[1],
                bindings={"qh": query_hash, "mode": mode, "aid": artifact_filter},
            ):
                raise ToolError(
                    ERR_STALE_CURSOR, "artifact_search cursor is stale; restart the search"
                )
            ai = payload.get("ai")
            mi = payload.get("mi")
            if (
                not isinstance(ai, int)
                or isinstance(ai, bool)
                or not isinstance(mi, int)
                or isinstance(mi, bool)
                or ai < 0
                or mi < 0
                or ai > len(artifacts)
                or (ai == len(artifacts) and (artifacts or mi != 0))
            ):
                raise ToolError(ERR_INVALID_CURSOR, "artifact_search cursor state is invalid")
            start_ai, start_mi = ai, mi
        if start_ai == len(artifacts) and artifacts:
            raise ToolError(ERR_INVALID_CURSOR, "artifact_search cursor is past the end")
        compiled_cache: dict[str, list[tuple[int, int, float]]] = {}
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        tokens = engine.query_tokens(query)
        token_patterns = [(token, re.compile(re.escape(token), re.IGNORECASE)) for token in tokens]

        def matches_for(content: str) -> list[tuple[int, int, float]]:
            cached = compiled_cache.get(
                content[:64] + ":" + str(len(content)) + ":" + engine.hash16(content)
            )
            if cached is not None:
                return cached
            found: list[tuple[int, int, float]] = []
            if mode == "literal":
                for match in pattern.finditer(content):
                    found.append((match.start(), match.end(), 1.0))
                    if len(found) >= 200:
                        break
            else:
                positions: dict[int, tuple[int, float]] = {}
                for match in pattern.finditer(content):
                    positions[match.start()] = (match.end(), 2.0)
                    if len(positions) >= 200:
                        break
                for _token, token_pattern in token_patterns:
                    count = 0
                    for match in token_pattern.finditer(content):
                        start = match.start()
                        if start in positions:
                            end, score = positions[start]
                            positions[start] = (max(end, match.end()), score + 0.5)
                        elif len(positions) < 200:
                            positions[start] = (match.end(), 0.5)
                        count += 1
                        if count >= 100:
                            break
                found = [(start, end, score) for start, (end, score) in positions.items()]
                found.sort(key=lambda item: (-item[2], item[0]))
            compiled_cache[
                content[:64] + ":" + str(len(content)) + ":" + engine.hash16(content)
            ] = found
            return found

        def run_page(page_limit: int) -> dict[str, Any]:
            matches: list[dict[str, Any]] = []
            ai = start_ai
            mi = start_mi
            scanned = 0
            while (
                ai < len(artifacts) and scanned < ARTIFACT_SCAN_LIMIT and len(matches) < page_limit
            ):
                art = artifacts[ai]
                scanned += 1
                content = str(art.get("content", ""))
                all_m = matches_for(content)
                if mi > len(all_m):
                    raise ToolError(
                        ERR_INVALID_CURSOR, "artifact_search cursor match index is out of range"
                    )
                remaining = all_m[mi:]
                take = remaining[: page_limit - len(matches)]
                for idx_in_take, (m_start, m_end, m_score) in enumerate(take):
                    raw_excerpt = content[m_start : m_start + 80]
                    excerpt = engine.redact_text(" ".join(raw_excerpt.split()))
                    if len(raw_excerpt) > 80 or m_start + 80 < len(content):
                        excerpt = excerpt + "..." if len(excerpt) < 83 else excerpt
                    matches.append(
                        {
                            "artifact_id": art["id"],
                            "kind": art.get("kind", "artifact"),
                            "total_chars": int(art.get("char_len", len(content))),
                            "position": m_start,
                            "end": m_end,
                            "score": m_score,
                            "excerpt": excerpt,
                            "source": art.get("source", ""),
                        }
                    )
                if len(take) < len(remaining):
                    # More matches remain in this artifact for the next page.
                    mi = mi + len(take)
                    break
                ai += 1
                mi = 0
            complete = ai >= len(artifacts)
            return {
                "matches": matches,
                "ai": ai,
                "mi": mi,
                "scanned": scanned,
                "complete": complete,
            }

        def render(page: dict[str, Any], page_limit: int) -> tuple[str, str]:
            complete = page["complete"]
            next_cursor = ""
            if not complete:
                next_cursor = engine.encode_cursor(
                    {
                        "v": 1,
                        "op": "as",
                        "sid": sid,
                        "gen": gen,
                        "qh": query_hash,
                        "mode": mode,
                        "aid": artifact_filter,
                        "ai": page["ai"],
                        "mi": page["mi"],
                    }
                )
            header = (
                f"[context_os artifact_search project={self._label(scope.project)} "
                f"session={self._label(scope.session)} scanned={page['scanned']} "
                f"artifacts={len(artifacts)} scan_limit={ARTIFACT_SCAN_LIMIT} "
                f"scan_truncated={str(not complete).lower()} mode={mode} "
                f"returned={len(page['matches'])}]"
            )
            lines = [header]
            if not page["matches"]:
                if complete:
                    lines.append(
                        "No artifact matches; every readable artifact in scope was scanned."
                    )
                else:
                    lines.append(
                        "No artifact matches in the scanned window; the window was cut short — resume with the cursor."
                    )
            for m in page["matches"]:
                lines.append(
                    f"artifact={m['artifact_id']} kind={m['kind']} chars={m['total_chars']} "
                    f"pos={m['position']} score={m['score']:.2f}: {json.dumps(m['excerpt'], ensure_ascii=False)}"
                )
            if next_cursor:
                lines.append(f"next_cursor={next_cursor}")
            return "\n".join(lines), next_cursor

        self._check_cancel(cancel_event)
        effective_limit = limit
        page: dict[str, Any] = {}
        text = ""
        next_cursor = ""
        while effective_limit >= 1:
            page = run_page(effective_limit)
            text, next_cursor = render(page, effective_limit)
            if len(text) <= cap:
                break
            effective_limit -= 1
            if effective_limit < 1:
                refusal = _refusal("artifact_search", cap)
                return refusal, {
                    "project": scope.project,
                    "session": scope.session,
                    "refusal": refusal,
                }
        structured = {
            "project": scope.project,
            "session": scope.session,
            "mode": mode,
            "artifact_scope": artifact_filter or "all",
            "scanned": page["scanned"],
            "total_artifacts": len(artifacts),
            "scan_limit": ARTIFACT_SCAN_LIMIT,
            "scan_truncated": not page["complete"],
            "scan_complete": page["complete"],
            "returned": len(page["matches"]),
            "matches": page["matches"],
            "next_cursor": next_cursor,
        }
        return text, structured

    # ── handlers: memory ─────────────────────────────────────────────────

    def _handle_memory_remember(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        content = engine.validate_memory_content(args["content"])
        category = args.get("category", "fact")
        if category not in MEMORY_CATEGORIES:
            raise ToolError(
                ERR_INVALID_ARGUMENT, f"category must be one of {', '.join(MEMORY_CATEGORIES)}"
            )
        importance = float(args.get("importance", 0.5))
        importance = max(0.0, min(1.0, importance))
        source = self._source_label(args, scope)
        redacted_content = engine.redact_text(content)
        content_hash = engine.sha256_hex(redacted_content)
        memory_id = engine.make_memory_id(scope.project, scope.session, redacted_content)
        row = self.store.save_memory(
            scope.project,
            scope.session,
            memory_id=memory_id,
            content=redacted_content,
            category=category,
            importance=importance,
            source=source,
            content_hash=content_hash,
        )
        snippet = engine.excerpt(redacted_content, max_chars=200)
        header = (
            f"[memory stored id={memory_id} category={row['category']} importance={float(row['importance']):.2f} "
            f"created={str(bool(row['created'])).lower()} duplicate={str(not bool(row['created'])).lower()} "
            f"project={self._label(scope.project)} session={self._label(scope.session)} "
            f"source={self._label(str(row.get('source') or source))} "
            f"redacted={str(redacted_content != content).lower()}]"
        )
        text = f"{header}\n{snippet}"
        structured = {
            "memory_id": memory_id,
            "category": row["category"],
            "importance": float(row["importance"]),
            "created": bool(row["created"]),
            "duplicate": not bool(row["created"]),
            "project": scope.project,
            "session": scope.session,
            "source": row.get("source", source),
            "content_hash": content_hash,
            "created_at": row.get("created_at", ""),
            "redacted": redacted_content != content,
            "excerpt": snippet,
        }
        return text[:2000], structured

    def _handle_memory_recall(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        query = engine.normalize_query(args.get("query"))
        category = args.get("category")
        limit = int(args.get("limit", 5))
        cap = engine.resolve_output_chars(args.get("max_chars"))
        query_hash = engine.hash16(query)
        epoch = self.store.scope_epoch(scope.project, scope.session)
        sid = epoch[0] if epoch else ""
        gen = epoch[1] if epoch else -1
        start = 0
        cursor = args.get("cursor")
        if cursor is not None:
            payload = engine.decode_cursor(cursor, expected_op="mr")
            if epoch is None or not engine.cursor_matches(
                payload,
                op="mr",
                scope_id=epoch[0],
                generation=epoch[1],
                bindings={"qh": query_hash, "cat": category or ""},
            ):
                raise ToolError(
                    ERR_STALE_CURSOR, "memory_recall cursor is stale; restart the search"
                )
            start = payload.get("off")
            if not isinstance(start, int) or isinstance(start, bool) or start < 0:
                raise ToolError(ERR_INVALID_CURSOR, "memory_recall cursor offset is invalid")
        memories = self.store.list_memories(scope.project, scope.session, category=category)
        self._check_cancel(cancel_event)
        scored: list[tuple[float, dict[str, Any]]] = []
        for memory in memories:
            score = engine.memory_digest_relevant(
                query, memory.get("content", ""), importance=float(memory.get("importance", 0.5))
            )
            if score > 0:
                scored.append((score, memory))
        scored.sort(
            key=lambda item: (
                -item[0],
                -float(item[1].get("importance", 0.5)),
                item[1].get("created_at", ""),
                item[1].get("id", ""),
            )
        )
        total_matched = len(scored)
        matches = scored[:500]
        if start > len(matches) or (start == len(matches) and matches):
            raise ToolError(ERR_INVALID_CURSOR, "memory_recall cursor offset is out of range")

        def render(count: int) -> tuple[str, str]:
            selected = matches[start : start + count]
            next_off = start + count
            next_cursor = ""
            if next_off < len(matches):
                next_cursor = engine.encode_cursor(
                    {
                        "v": 1,
                        "op": "mr",
                        "sid": sid,
                        "gen": gen,
                        "qh": query_hash,
                        "cat": category or "",
                        "off": next_off,
                    }
                )
            header = (
                f"[context_os memory_recall project={self._label(scope.project)} "
                f"session={self._label(scope.session)} scanned={len(memories)} matched={total_matched} "
                f"returned={count} offset={start} omitted_after={len(matches) - next_off} "
                f"query_sha={query_hash}]"
            )
            lines = [header]
            if not selected and total_matched == 0:
                lines.append("No matching memories in this scope.")
            for score, memory in selected:
                snippet = engine.snippet_around(memory.get("content", ""), query, width=140)
                lines.append(
                    f"[mem {memory['id']} cat={memory.get('category', 'fact')} "
                    f"imp={float(memory.get('importance', 0.5)):.2f} score={score:.2f} "
                    f"source={self._label(str(memory.get('source') or '-'), 24)} "
                    f"session={self._label(scope.session, 24)}] {snippet}"
                )
            if next_cursor:
                lines.append(f"next_cursor={next_cursor}")
            return "\n".join(lines), next_cursor

        page_count = min(limit, max(0, len(matches) - start))
        while True:
            text, next_cursor = render(page_count)
            if len(text) <= cap:
                break
            if page_count <= 1:
                refusal = _refusal("memory_recall", cap)
                return refusal, {
                    "project": scope.project,
                    "session": scope.session,
                    "refusal": refusal,
                    "scanned": len(memories),
                    "matched": total_matched,
                }
            page_count -= 1
        shown = page_count
        results = []
        for score, memory in matches[start : start + shown]:
            results.append(
                {
                    "memory_id": memory["id"],
                    "category": memory.get("category", "fact"),
                    "importance": float(memory.get("importance", 0.5)),
                    "score": score,
                    "source": memory.get("source", ""),
                    "created_at": memory.get("created_at", ""),
                    "snippet": engine.snippet_around(memory.get("content", ""), query, width=140),
                }
            )
        structured = {
            "project": scope.project,
            "session": scope.session,
            "query_sha256": query_hash,
            "scanned": len(memories),
            "matched": total_matched,
            "returned": shown,
            "offset": start,
            "omitted_after": len(matches) - (start + shown),
            "next_cursor": next_cursor,
            "results": results,
        }
        return text, structured

    def _handle_memory_digest(
        self, args: dict[str, Any], auth: AuthContext, cancel_event: threading.Event | None
    ) -> tuple[str, dict[str, Any]]:
        scope = self._scope(auth, args)
        query = engine.normalize_query(args.get("query"))
        category = args.get("category")
        max_items = int(args.get("max_items", 6))
        max_chars = int(args.get("max_chars", 1200))
        selection = args.get("selection", "mmr")
        include_dates = bool(args.get("include_dates", True))
        adaptive_dates = bool(args.get("adaptive_dates", False))
        effective_dates = engine.query_needs_dates(query) if adaptive_dates else include_dates
        memories = self.store.list_memories(scope.project, scope.session, category=category)
        self._check_cancel(cancel_event)
        candidates: list[dict[str, Any]] = []
        for memory in memories:
            score = engine.memory_digest_relevant(
                query, memory.get("content", ""), importance=float(memory.get("importance", 0.5))
            )
            if score <= 0:
                continue
            candidates.append(
                {
                    "id": memory["id"],
                    "content": memory.get("content", ""),
                    "category": memory.get("category", "fact"),
                    "importance": float(memory.get("importance", 0.5)),
                    "score": score,
                    "created_at": memory.get("created_at", ""),
                    "session_id": scope.session,
                    "source": memory.get("source", ""),
                }
            )
        candidates.sort(key=lambda item: (-item["score"], -item["importance"], item["id"]))
        candidate_limit = max(16, max_items * 3)
        candidates = candidates[:candidate_limit]
        scope_suffix = (
            f" project={self._label(scope.project, 24)} session={self._label(scope.session, 24)}"
        )
        engine_budget = max_chars - len(scope_suffix)
        annotate_scope = engine_budget >= 120 and bool(candidates)
        digest = engine.build_memory_digest(
            candidates,
            query,
            max_items=max_items,
            max_chars=engine_budget if annotate_scope else max_chars,
            selection=selection,
            include_dates=effective_dates,
        )
        digest_text = digest["text"] or "[memory digest: 0 of 0 facts]"
        if not candidates:
            digest_text = "[memory digest: 0 of 0 facts]\nNo matching memories in this scope."
        elif annotate_scope and digest_text.startswith("[memory digest:"):
            first_line, _, rest = digest_text.partition("\n")
            closing = first_line.rfind("]")
            if closing >= 0:
                first_line = first_line[:closing] + scope_suffix + first_line[closing:]
                digest_text = first_line + ("\n" + rest if rest else "")
        if len(digest_text) > max_chars:
            digest_text = digest_text[:max_chars]
        query_hash = engine.hash16(query)
        structured = {
            "project": scope.project,
            "session": scope.session,
            "query_sha256": query_hash,
            "category": category or "",
            "selection": selection,
            "max_items": max_items,
            "max_chars": max_chars,
            "include_dates": effective_dates,
            "candidates": len(candidates),
            "unique_count": digest["unique_count"],
            "selected_ids": digest["selected_ids"],
            "omitted": digest["omitted"],
            "char_count": len(digest_text),
            "token_estimate": engine.approx_tokens(digest_text),
            "digest_sha256": engine.sha256_hex(digest_text),
            "text": digest_text,
        }
        return digest_text, structured


# ── envelope helpers ────────────────────────────────────────────────────────


def _refusal(tool_name: str, cap: int) -> str:
    marker = f"{tool_name} response exceeds the {cap}-char budget; raise max_chars (up to {MAX_OUTPUT_CHARS}) or reduce scope."
    return marker[:cap]


def _fit_lines(header: str, lines: list[str], cap: int, label: str) -> tuple[str, int, int]:
    """Fit whole lines under *cap* with an explicit omission disclosure."""
    total = len(lines)
    kept: list[str] = []
    for line in lines:
        candidate_lines = [*kept, line]
        overhead = 96
        text = "\n".join([header, *candidate_lines])
        if len(text) + (overhead if len(candidate_lines) < total else 0) <= cap:
            kept.append(line)
        else:
            break
    omitted = total - len(kept)
    parts = [header, *kept]
    if omitted:
        parts.append(f"[omitted {label}={omitted} of {total}; raise max_chars]")
    text = "\n".join(parts)
    if len(text) > cap:
        # Not even the header plus one disclosure fits: return a bounded prefix.
        return text[:cap], len(kept), omitted
    return text, len(kept), omitted


def _paged_envelope(
    tool_name: str,
    *,
    full_text: str,
    offset: int,
    limit: int,
    cap: int,
    header_fn: Callable[[int, int, int, bool], str],
    cursor_factory: Callable[[int], str],
) -> dict[str, Any]:
    """Build a character-paged read envelope whose whole length fits *cap*.

    The header, body, and continuation cursor are all budgeted together: an
    overflowing attempt shrinks the body window by the exact overflow. If even
    a minimal page cannot fit, a structured refusal is returned instead of
    blind-slicing the envelope.
    """
    total = len(full_text)
    start = min(max(0, offset), total)
    attempt = max(1, min(limit, cap))
    for _ in range(6):
        end = min(start + attempt, total)
        body = full_text[start:end]
        truncated = end < total
        next_cursor = cursor_factory(end) if truncated else ""
        header = header_fn(start, end, total, truncated)
        text = header + "\n" + body
        if next_cursor:
            text += f"\nnext_cursor={next_cursor}"
        overflow = len(text) - cap
        if overflow <= 0:
            return {
                "text": text,
                "body": body,
                "offset": start,
                "end": end,
                "total": total,
                "truncated": truncated,
                "next_cursor": next_cursor,
                "refusal": "",
            }
        reduced = attempt - overflow
        if reduced < 1:
            break
        attempt = reduced
    refusal = _refusal(tool_name, cap)
    return {
        "text": refusal,
        "body": "",
        "offset": start,
        "end": start,
        "total": total,
        "truncated": total > start,
        "next_cursor": "",
        "refusal": refusal,
    }
