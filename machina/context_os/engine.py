"""Pure deterministic kernels for Context OS.

No database, filesystem, network, clock, or provider access lives here. The
store and tools call these functions; the Lean models in
``verification/lean/MachinaVerification/ContextOS.lean`` mirror the invariants
and the conformance exporter cross-checks concrete outputs.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from machina.context_os.constants import (
    ARGS_MAX_CHARS,
    ARTIFACT_THRESHOLD_CHARS,
    CURSOR_PREFIX,
    CURSOR_VERSION,
    DEFAULT_BUDGET_CHARS,
    DEFAULT_OUTPUT_CHARS,
    ENTRY_KINDS,
    ERR_INVALID_CURSOR,
    ERR_OVERSIZED,
    FAILURE_STATUSES,
    FOOTER_RESERVE_CHARS,
    HEADER_LABEL_CHARS,
    MAX_ADAPTIVE_CHARS,
    MAX_ARG_VALUE_CHARS,
    MAX_BUDGET_CHARS,
    MAX_CHECKPOINT_CONSTRAINTS,
    MAX_CHECKPOINT_FIELD_CHARS,
    MAX_CHECKPOINT_FINDINGS,
    MAX_CHECKPOINT_LIST_ITEM_CHARS,
    MAX_CHECKPOINT_QUESTIONS,
    MAX_CHECKPOINT_TASK_BRIEF_CHARS,
    MAX_CONTENT_CHARS,
    MAX_CURSOR_CHARS,
    MAX_ENTRIES,
    MAX_ENTRY_CHARS,
    MAX_LEDGER_ARTIFACTS,
    MAX_LEDGER_FAILURES,
    MAX_LEDGER_NOTES,
    MAX_LEDGER_OUTCOMES,
    MAX_LEDGER_TARGETS,
    MAX_MEMORY_CONTENT_CHARS,
    MAX_OUTPUT_CHARS,
    MAX_QUERY_CHARS,
    MAX_RECEIPT_ENTRIES,
    MAX_RECEIPTS,
    MIN_BUDGET_CHARS,
    MIN_OUTPUT_CHARS,
    RECEIPT_EXCERPT_CHARS,
    SCOPE_NAME_MAX_CHARS,
)
from machina.context_os.redact import redact_text

__all__ = [
    "CursorError",
    "ScopeDenied",
    "ToolValidationError",
    "adaptive_candidate",
    "approx_tokens",
    "authorize_scope",
    "bound_text",
    "build_ledger",
    "build_memory_digest",
    "build_receipts",
    "canonical_json",
    "check_output_bounds",
    "checkpoint_digest",
    "cursor_matches",
    "decode_cursor",
    "effective_instruction",
    "encode_cursor",
    "excerpt",
    "hash16",
    "leading_excerpt",
    "memory_digest_relevant",
    "normalize_entries",
    "pack_view",
    "query_needs_dates",
    "query_tokens",
    "redact_text",
    "render_checkpoint_block",
    "render_checkpoint_lines",
    "render_ledger_lines",
    "render_receipt",
    "resolve_budget",
    "resolve_output_chars",
    "scope_key",
    "score_text",
    "sha256_hex",
    "validate_checkpoint",
    "valid_scope_name",
]

_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_+#.-]*", re.IGNORECASE)
_SCOPE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

_ARG_PRIORITY = (
    "path",
    "file_path",
    "file",
    "command",
    "cmd",
    "query",
    "pattern",
    "url",
    "skill",
    "agent",
    "provider",
    "model",
)
_DECISION_PREFIXES = ("decision", "decided", "plan:", "next:", "todo", "blocker", "constraint")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "please",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)

_TEMPORAL_QUERY_RE = re.compile(
    r"\b(?:when|what\s+(?:date|day|year|month)|which\s+(?:date|day|year|month)|"
    r"how\s+(?:long|old|many\s+(?:days?|weeks?|months?|years?))|"
    r"before|after|since|until|during|ago|earlier|later|first|last|recent|recently|"
    r"date|dates|year|years|month|months|week|weeks|day|days|"
    r"january|february|march|april|june|july|august|september|october|november|december|"
    r"(?:19|20)\d{2})\b",
    re.IGNORECASE,
)


class ToolValidationError(ValueError):
    """User-correctable argument validation failure."""

    def __init__(self, message: str, *, code: str = "invalid_argument", field: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.field = field


class CursorError(ValueError):
    """Invalid or stale cursor. ``code`` is ``invalid_cursor`` or ``stale_cursor``."""

    def __init__(self, message: str, *, code: str = ERR_INVALID_CURSOR) -> None:
        super().__init__(message)
        self.code = code


class ScopeDenied(PermissionError):
    """Requested project/session is outside the caller's authorization."""


# ── Primitive helpers ───────────────────────────────────────────────────────


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def hash16(text: str) -> str:
    return sha256_hex(text)[:16]


def canonical_json(value: Any) -> str:
    """Deterministic compact JSON used for hashing, storage, and cursors."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def approx_tokens(text: str) -> int:
    """Deterministic character-based token estimate (no tokenizer dependency)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _now_date(value: Any) -> str:
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    if isinstance(value, datetime):
        return value.date().isoformat()
    return ""


def valid_scope_name(name: Any) -> bool:
    """Project/session labels are bounded opaque keys, never paths."""
    return (
        isinstance(name, str)
        and 1 <= len(name) <= SCOPE_NAME_MAX_CHARS
        and bool(_SCOPE_RE.fullmatch(name))
    )


def scope_key(project: str, session: str) -> str:
    return f"{project}\x00{session}"


def bound_text(text: Any, limit: int) -> str:
    """Bound *text* to *limit* characters, preserving both ends when cut."""
    value = "" if text is None else str(text)
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= 8:
        return value[:limit]
    marker = "..."
    head = (limit - len(marker)) * 2 // 3
    tail = limit - len(marker) - head
    return f"{value[:head]}{marker}{value[-tail:] if tail > 0 else ''}"


def _clean_ws(text: Any) -> str:
    if text is None:
        return ""
    return _WHITESPACE_RE.sub(" ", str(text)).strip()


def excerpt(value: Any, *, max_chars: int = RECEIPT_EXCERPT_CHARS) -> str:
    """Collapse whitespace, redact, and bound an excerpt deterministically."""
    text = _clean_ws(value)
    if len(text) <= max_chars:
        return redact_text(text)
    if max_chars <= 8:
        return redact_text(text[:max_chars])
    head = (max_chars * 2) // 3
    tail = max_chars - head - 3
    return redact_text(f"{text[:head]}...{text[-tail:] if tail > 0 else ''}")


def leading_excerpt(value: Any, *, max_chars: int = 110) -> str:
    text = _clean_ws(value)
    if len(text) <= max_chars:
        return redact_text(text)
    return redact_text(text[: max(0, max_chars - 3)] + "...")


def _scalar_arg(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _WHITESPACE_RE.sub(" ", value).strip()
    if isinstance(value, (list, tuple)):
        parts = [_scalar_arg(item) for item in list(value)[:4]]
        return "[" + ",".join(part for part in parts if part) + "]"
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def compact_args_and_target(args: Any) -> tuple[str, str]:
    if not isinstance(args, dict) or not args:
        return "", ""
    parts: list[str] = []
    target = ""
    for key in _ARG_PRIORITY:
        if key not in args:
            continue
        value = excerpt(_scalar_arg(args[key]), max_chars=MAX_ARG_VALUE_CHARS)
        if not value:
            continue
        part = f"{key}={value}"
        if len(", ".join([*parts, part])) > ARGS_MAX_CHARS:
            continue
        parts.append(part)
        if not target:
            target = part
    if not parts:
        for key in sorted(args):
            value = args[key]
            if isinstance(value, (dict, list, tuple)):
                continue
            text = excerpt(_scalar_arg(value), max_chars=MAX_ARG_VALUE_CHARS)
            if not text:
                continue
            part = f"{key}={text}"
            if len(", ".join([*parts, part])) > ARGS_MAX_CHARS:
                continue
            parts.append(part)
            if not target:
                target = part
    if not parts:
        try:
            raw = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = str(args)
        text = excerpt(raw, max_chars=ARGS_MAX_CHARS)
        return text, text
    return ", ".join(parts), target


def _tool_status(payload: dict[str, Any]) -> str:
    status = payload.get("status")
    if isinstance(status, str) and status.strip():
        return excerpt(status, max_chars=24)
    text = payload.get("content", payload.get("text", ""))
    if isinstance(text, str):
        lowered = text.lstrip().lower()
        if lowered.startswith(("error:", "error ", "traceback", "denied", "permission denied")):
            return "error"
    return ""


# ── Cursor encoding ─────────────────────────────────────────────────────────


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = canonical_json(payload).encode("utf-8")
    token = CURSOR_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(token) > MAX_CURSOR_CHARS:
        raise ToolValidationError(
            "cursor payload exceeds bound", code=ERR_OVERSIZED, field="cursor"
        )
    return token


def decode_cursor(token: Any, *, expected_op: str) -> dict[str, Any]:
    if not isinstance(token, str) or not token or len(token) > MAX_CURSOR_CHARS:
        raise CursorError("cursor is empty or exceeds the size bound")
    if not token.startswith(CURSOR_PREFIX):
        raise CursorError("unsupported cursor version")
    body = token[len(CURSOR_PREFIX) :]
    try:
        padded = body + "=" * ((4 - len(body) % 4) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        raise CursorError("cursor is malformed") from None
    if (
        not isinstance(payload, dict)
        or payload.get("v") != CURSOR_VERSION
        or payload.get("op") != expected_op
    ):
        raise CursorError("cursor does not match this operation")
    return payload


def cursor_matches(
    payload: dict[str, Any],
    *,
    op: str,
    scope_id: str,
    generation: int,
    bindings: dict[str, Any] | None = None,
) -> bool:
    """Return True iff a decoded cursor still names the exact same evidence basis.

    A cursor is invalidated whenever the scope's backing data changed
    (``generation``/``scope_id``), the query/filter bindings changed, or the
    operation differs.
    """
    if payload.get("v") != CURSOR_VERSION or payload.get("op") != op:
        return False
    if payload.get("sid") != scope_id or payload.get("gen") != generation:
        return False
    for key, value in (bindings or {}).items():
        if payload.get(key) != value:
            return False
    return True


# ── Scope authorization ────────────────────────────────────────────────────


@dataclass(frozen=True)
class EffectiveScope:
    project: str
    session: str


def authorize_scope(
    token: dict[str, Any] | None,
    *,
    requested_project: str | None,
    requested_session: str | None,
    local_project: str,
    local_session: str,
) -> EffectiveScope:
    """Resolve the effective scope or raise ``ScopeDenied``.

    ``token is None`` is the local stdio case: the local user may select any
    well-formed project/session label. With a token, the project is fixed and
    the session is fixed unless the token was paired with ``all_sessions``.
    Invalid labels are rejected before any store lookup.
    """
    project = (
        requested_project
        if requested_project is not None
        else (token["project"] if token is not None else local_project)
    )
    session = (
        requested_session
        if requested_session is not None
        else (token["session"] if token is not None else local_session)
    )
    if not valid_scope_name(project) or not valid_scope_name(session):
        raise ToolValidationError("project and session must be bounded identifier labels")
    if token is not None:
        if project != token.get("project"):
            raise ScopeDenied("project is outside this token's scope")
        if not token.get("all_sessions") and session != token.get("session"):
            raise ScopeDenied("session is outside this token's scope")
    return EffectiveScope(project=project, session=session)


# ── Checkpoint schema ───────────────────────────────────────────────────────


def _check_str(
    value: Any, name: str, *, max_chars: int = MAX_CHECKPOINT_FIELD_CHARS, required: bool = True
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"checkpoint {name} must be a string")
    if required and not value.strip():
        raise ValueError(f"checkpoint {name} must be a non-empty string")
    if len(value) > max_chars:
        raise ValueError(f"checkpoint {name} exceeds {max_chars} characters")
    return value


def _check_list(
    value: Any, name: str, *, max_items: int, item_chars: int = MAX_CHECKPOINT_LIST_ITEM_CHARS
) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"checkpoint {name} must be a list of strings")
    if len(value) > max_items:
        raise ValueError(f"checkpoint {name} exceeds {max_items} items")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"checkpoint {name} must be a list of strings")
        if len(item) > item_chars:
            raise ValueError(f"checkpoint {name} item exceeds {item_chars} characters")
        out.append(item)
    return out


def validate_checkpoint(data: Any) -> dict[str, Any]:
    """Validate and normalize a structured checkpoint; raise ValueError if invalid."""
    if not isinstance(data, dict):
        raise ValueError("checkpoint must be a mapping")
    required = (
        "objective",
        "expected_artifact",
        "constraints",
        "read_only_scope",
        "findings",
        "unresolved_questions",
        "next_action",
    )
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError(f"incomplete checkpoint, missing: {', '.join(missing)}")
    objective = _check_str(data["objective"], "objective")
    expected_artifact = _check_str(data["expected_artifact"], "expected_artifact")
    constraints = _check_list(
        data["constraints"], "constraints", max_items=MAX_CHECKPOINT_CONSTRAINTS
    )
    read_only_scope = _check_str(data["read_only_scope"], "read_only_scope", required=False)
    findings_raw = data["findings"]
    if not isinstance(findings_raw, list):
        raise ValueError("checkpoint findings must be a list")
    if len(findings_raw) > MAX_CHECKPOINT_FINDINGS:
        raise ValueError(f"checkpoint findings exceeds {MAX_CHECKPOINT_FINDINGS} items")
    findings: list[dict[str, Any]] = []
    for entry in findings_raw:
        if not isinstance(entry, dict):
            raise ValueError("checkpoint findings entries must be mappings")
        if set(entry) - {"finding", "count"}:
            raise ValueError("checkpoint findings entries allow only finding/count keys")
        finding = _check_str(
            entry.get("finding"), "finding", max_chars=MAX_CHECKPOINT_LIST_ITEM_CHARS
        )
        count = entry.get("count")
        if type(count) is not int or count < 0:
            raise ValueError("checkpoint findings entries need an exact count (int >= 0)")
        findings.append({"finding": finding, "count": count})
    unresolved = _check_list(
        data["unresolved_questions"], "unresolved_questions", max_items=MAX_CHECKPOINT_QUESTIONS
    )
    next_action = _check_str(data["next_action"], "next_action")
    task_brief = data.get("task_brief", "")
    if not isinstance(task_brief, str):
        raise ValueError("checkpoint task_brief must be a string")
    task_brief = bound_checkpoint_brief(task_brief)
    normalized: dict[str, Any] = {
        "task_brief": task_brief,
        "objective": objective,
        "expected_artifact": expected_artifact,
        "constraints": constraints,
        "read_only_scope": read_only_scope,
        "findings": findings,
        "unresolved_questions": unresolved,
        "next_action": next_action,
    }
    if "version" in data:
        normalized["version"] = data["version"]
    return normalized


def bound_checkpoint_brief(text: str, *, limit: int = MAX_CHECKPOINT_TASK_BRIEF_CHARS) -> str:
    """Bound the verbatim task brief while keeping opening context and final ask."""
    brief = str(text or "").strip()
    if limit <= 80:
        return brief[: max(0, limit)] if limit > 0 else ""
    if len(brief) <= limit:
        return brief
    marker = "\n[... task truncated ...]\n"
    if limit <= len(marker):
        return brief[:limit]
    keep = limit - len(marker)
    head = (keep * 2) // 3
    return f"{brief[:head]}{marker}{brief[-(keep - head) :]}"


def render_checkpoint_lines(checkpoint: dict[str, Any]) -> list[str]:
    validated = validate_checkpoint(checkpoint)
    lines: list[str] = []
    if validated["task_brief"]:
        lines.append(f"task: {validated['task_brief']}")
    lines.extend(
        [
            f"objective: {validated['objective']}",
            f"artifact: {validated['expected_artifact']}",
            f"constraints: {'; '.join(validated['constraints']) or '(none)'}",
            f"read-only scope: {validated['read_only_scope'] or '(none)'}",
        ]
    )
    lines.extend(f"finding ({item['count']}): {item['finding']}" for item in validated["findings"])
    if validated["unresolved_questions"]:
        lines.append("open: " + "; ".join(validated["unresolved_questions"]))
    lines.append(f"next: {validated['next_action']}")
    lines.append("Latest explicit user instruction overrides this checkpoint.")
    return lines


def checkpoint_digest(checkpoint: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(validate_checkpoint(checkpoint)))


def render_checkpoint_block(checkpoint: dict[str, Any], max_chars: int) -> tuple[str, bool]:
    """Render checkpoint lines bounded to *max_chars*; returns (text, truncated)."""
    if max_chars <= 0:
        return "", True
    full = "\n".join(render_checkpoint_lines(checkpoint))
    if len(full) <= max_chars:
        return full, False
    marker = "\n[checkpoint truncated]"
    if max_chars <= len(marker):
        return full[:max_chars], True
    keep = max_chars - len(marker)
    head = (keep * 2) // 3
    tail = keep - head
    return f"{full[:head]}{marker}{full[-tail:] if tail > 0 else ''}", True


def effective_instruction(
    checkpoint: dict[str, Any] | None, latest_instruction: str | None
) -> str | None:
    if isinstance(latest_instruction, str) and latest_instruction.strip():
        return latest_instruction
    if isinstance(checkpoint, dict):
        nxt = checkpoint.get("next_action")
        if isinstance(nxt, str) and nxt.strip():
            return nxt
    return None


# ── Entries / receipts / ledger ─────────────────────────────────────────────


def _redact_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact string values in tool arguments (depth bounded)."""
    if depth > 6:
        return "[truncated]"
    if isinstance(value, str):
        return redact_text(value[:2000])
    if isinstance(value, dict):
        return {
            redact_text(str(key)[:80]): _redact_value(item, depth=depth + 1)
            for key, item in list(value.items())[:32]
        }
    if isinstance(value, list):
        return [_redact_value(item, depth=depth + 1) for item in value[:32]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_text(str(value)[:2000])


def validate_args_object(args: Any, field: str = "args") -> dict[str, Any]:
    if args is None:
        return {}
    if isinstance(args, str):
        stripped = args.strip()
        if len(stripped) > 2000:
            raise ToolValidationError(
                f"{field} exceeds 2000 characters", code=ERR_OVERSIZED, field=field
            )
        return {"command": stripped} if stripped else {}
    if not isinstance(args, dict):
        raise ToolValidationError(f"{field} must be an object or string", field=field)
    if len(args) > 32:
        raise ToolValidationError(
            f"{field} allows at most 32 keys", code=ERR_OVERSIZED, field=field
        )
    return args


def normalize_entries(raw_entries: Any, *, project: str, session: str) -> list[dict[str, Any]]:
    """Validate raw ``entries`` (or ``content``) into normalized deterministic entries.

    Each normalized entry carries a deterministic content-addressed chunk id
    scoped to project/session, the exact redacted content, and tool metadata.
    """
    if not isinstance(raw_entries, list):
        raise ToolValidationError("entries must be an array", field="entries")
    if len(raw_entries) > MAX_ENTRIES:
        raise ToolValidationError(
            f"entries allows at most {MAX_ENTRIES} items", code=ERR_OVERSIZED, field="entries"
        )
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_entries):
        field = f"entries[{index}]"
        if not isinstance(raw, dict):
            raise ToolValidationError(f"{field} must be an object", field=field)
        allowed = {"kind", "content", "tool", "args", "status", "call_id", "source"}
        unknown = set(raw) - allowed
        if unknown:
            raise ToolValidationError(
                f"{field} has unknown field(s): {', '.join(sorted(unknown))}", field=field
            )
        kind = raw.get("kind", "chunk")
        if kind not in ENTRY_KINDS:
            raise ToolValidationError(
                f"{field}.kind must be one of {', '.join(ENTRY_KINDS)}", field=f"{field}.kind"
            )
        content = raw.get("content", "")
        if not isinstance(content, str):
            raise ToolValidationError(f"{field}.content must be a string", field=f"{field}.content")
        if len(content) > MAX_ENTRY_CHARS:
            raise ToolValidationError(
                f"{field}.content exceeds {MAX_ENTRY_CHARS} characters",
                code=ERR_OVERSIZED,
                field=f"{field}.content",
            )
        tool = raw.get("tool", "")
        if tool is None:
            tool = ""
        if not isinstance(tool, str) or len(tool) > 80:
            raise ToolValidationError(
                f"{field}.tool must be a string (<= 80 chars)", field=f"{field}.tool"
            )
        status = raw.get("status", "")
        if status is None:
            status = ""
        if not isinstance(status, str) or len(status) > 40:
            raise ToolValidationError(
                f"{field}.status must be a string (<= 40 chars)", field=f"{field}.status"
            )
        call_id = raw.get("call_id", "")
        if call_id is None:
            call_id = ""
        if not isinstance(call_id, str) or len(call_id) > 80:
            raise ToolValidationError(
                f"{field}.call_id must be a string (<= 80 chars)", field=f"{field}.call_id"
            )
        call_id = redact_text(call_id.strip())[:80]
        source = raw.get("source", "")
        if source is None:
            source = ""
        if not isinstance(source, str) or len(source) > 64:
            raise ToolValidationError(
                f"{field}.source must be a string (<= 64 chars)", field=f"{field}.source"
            )
        args = validate_args_object(raw.get("args"), field=f"{field}.args")
        args = _redact_value(args)
        redacted_content = redact_text(content)
        redacted_tool = redact_text(tool.strip())
        redacted_status = redact_text(status.strip())
        redacted_source = redact_text(source.strip())
        entry_payload = {
            "kind": kind,
            "content": redacted_content,
            "tool": redacted_tool,
            "args": args,
            "status": redacted_status,
            "call_id": call_id,
            "source": redacted_source,
        }
        chunk_id = "ch_" + sha256_hex(canonical_json([project, session, entry_payload]))[:24]
        artifact_id = ""
        if kind in ("tool", "result") and len(redacted_content) > ARTIFACT_THRESHOLD_CHARS:
            artifact_id = make_artifact_id(project, session, "tool_result", redacted_content, "")
        normalized.append(
            {
                "id": chunk_id,
                "index": index,
                **entry_payload,
                "artifact": artifact_id,
                "redacted": (
                    redacted_content != content
                    or args != validate_args_object(raw.get("args"), field=f"{field}.args")
                    or redacted_tool != tool.strip()
                    or redacted_status != status.strip()
                    or redacted_source != source.strip()
                ),
            }
        )
    return normalized


def normalize_single_content(
    content: str, *, kind: str = "chunk", source: str = "", project: str, session: str
) -> list[dict[str, Any]]:
    if not isinstance(content, str):
        raise ToolValidationError("content must be a string", field="content")
    if len(content) > MAX_CONTENT_CHARS:
        raise ToolValidationError(
            f"content exceeds {MAX_CONTENT_CHARS} characters", code=ERR_OVERSIZED, field="content"
        )
    if kind not in ENTRY_KINDS:
        raise ToolValidationError(f"kind must be one of {', '.join(ENTRY_KINDS)}", field="kind")
    return normalize_entries(
        [{"kind": kind, "content": content, "source": source}], project=project, session=session
    )


def _call_id(entry: dict[str, Any]) -> str:
    value = entry.get("call_id")
    return value if isinstance(value, str) and value else ""


def _pair_tool_results(entries: Sequence[dict[str, Any]]) -> dict[int, int]:
    """Map tool-entry index -> result-entry index (oldest-first entries)."""
    pairs: dict[int, int] = {}
    consumed_calls: set[int] = set()
    paired_results: set[int] = set()
    for result_index, entry in enumerate(entries):
        if entry.get("kind") != "result":
            continue
        cid = _call_id(entry)
        if not cid:
            continue
        for tool_index in range(result_index - 1, -1, -1):
            candidate = entries[tool_index]
            if candidate.get("kind") != "tool" or tool_index in consumed_calls:
                continue
            if _call_id(candidate) == cid:
                consumed_calls.add(tool_index)
                pairs[tool_index] = result_index
                paired_results.add(result_index)
                break
    # Positional fallback: a result with a tool name pairs with the nearest
    # older unpaired tool entry carrying the same tool name.
    for result_index, entry in enumerate(entries):
        if entry.get("kind") != "result" or result_index in paired_results or _call_id(entry):
            continue
        tool_name = entry.get("tool", "")
        if not tool_name:
            continue
        for tool_index in range(result_index - 1, -1, -1):
            if tool_index in consumed_calls:
                continue
            candidate = entries[tool_index]
            if candidate.get("kind") != "tool":
                continue
            if candidate.get("tool") != tool_name or _call_id(candidate):
                continue
            consumed_calls.add(tool_index)
            pairs[tool_index] = result_index
            paired_results.add(result_index)
            break
    return pairs


def _result_receipt(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "result",
        "chunk_id": entry["id"],
        "text": excerpt(entry.get("content", "")),
        "tool": excerpt(entry.get("tool", ""), max_chars=60) if entry.get("tool") else "",
        "status": _tool_status(entry),
        "artifact": entry.get("artifact", ""),
    }


def _tool_receipt(
    tool_entry: dict[str, Any], result_entry: dict[str, Any] | None = None
) -> dict[str, Any]:
    args, target = compact_args_and_target(tool_entry.get("args"))
    tool = tool_entry.get("tool") or (result_entry or {}).get("tool") or "unknown"
    text_source = (result_entry or {}).get("content") or tool_entry.get("content", "")
    artifact = (result_entry or {}).get("artifact") or tool_entry.get("artifact", "")
    status = _tool_status(result_entry or {}) or _tool_status(tool_entry)
    return {
        "kind": "tool",
        "chunk_id": tool_entry["id"],
        "tool": excerpt(tool, max_chars=60),
        "args": args,
        "target": target,
        "status": status,
        "text": excerpt(text_source),
        "artifact": artifact,
        "result_chunk_id": result_entry["id"] if result_entry is not None else "",
    }


def build_receipts(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build oldest-to-newest receipts from oldest-to-newest normalized entries.

    Tool/result pairs merge into one receipt with both chunk pointers. Entries
    beyond ``MAX_RECEIPT_ENTRIES`` are ignored (callers bound inputs first),
    duplicate ``(kind, chunk_id)`` receipts collapse, and the result is capped
    at ``MAX_RECEIPTS`` keeping the newest.
    """
    ordered = list(entries)[:MAX_RECEIPT_ENTRIES]
    pairs = _pair_tool_results(ordered)
    paired_results = set(pairs.values())
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(ordered):
        if index in paired_results:
            continue
        if index in pairs:
            entries_out = [_tool_receipt(entry, ordered[pairs[index]])]
        else:
            kind = entry.get("kind", "chunk")
            content = entry.get("content", "")
            if kind == "tool":
                entries_out = [_tool_receipt(entry)]
            elif kind == "result":
                entries_out = [_result_receipt(entry)] if excerpt(content) else []
            elif kind == "assistant":
                entries_out = (
                    [{"kind": "assistant", "chunk_id": entry["id"], "text": excerpt(content)}]
                    if content.strip()
                    else []
                )
            elif kind in ("user", "memory", "system", "note", "chunk"):
                entries_out = (
                    [{"kind": kind, "chunk_id": entry["id"], "text": excerpt(content)}]
                    if content.strip()
                    else []
                )
            else:
                entries_out = []
        for receipt in entries_out:
            key = (receipt["kind"], receipt["chunk_id"])
            if key in seen:
                continue
            seen.add(key)
            out.append(receipt)
    if len(out) > MAX_RECEIPTS:
        out = out[-MAX_RECEIPTS:]
    return out


def _receipt_target(entry: dict[str, Any]) -> str:
    target = str(entry.get("target", "")).strip()
    if target:
        return target
    args = str(entry.get("args", "")).strip()
    if "=" in args:
        return args.split(", ", 1)[0].strip()
    return ""


def build_ledger(receipts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Derive the bounded pinned working ledger from receipts."""
    artifacts: list[dict[str, str]] = []
    seen_artifacts: set[str] = set()
    targets: list[str] = []
    failures: list[dict[str, str]] = []
    outcomes: list[dict[str, str]] = []
    notes: list[dict[str, str]] = []
    tool_count = 0

    def add_unique(items: list[dict[str, str]], entry: dict[str, str]) -> None:
        if entry not in items:
            items.append(entry)

    for entry in receipts:
        kind = entry.get("kind", "")
        if kind in ("memory", "note"):
            add_unique(
                notes,
                {
                    "text": leading_excerpt(entry.get("text", ""), max_chars=110),
                    "chunk_id": entry.get("chunk_id", ""),
                },
            )
            continue
        if kind == "assistant":
            text = str(entry.get("text", ""))
            if text.strip().lower().startswith(_DECISION_PREFIXES):
                add_unique(
                    notes,
                    {
                        "text": leading_excerpt(text, max_chars=110),
                        "chunk_id": entry.get("chunk_id", ""),
                    },
                )
            continue
        if kind not in ("tool", "result"):
            continue
        tool_count += 1
        pointer = entry.get("result_chunk_id") or entry.get("chunk_id", "")
        tool = entry.get("tool", "") or kind
        artifact = entry.get("artifact", "")
        if artifact and artifact not in seen_artifacts:
            seen_artifacts.add(artifact)
            artifacts.append({"artifact": artifact, "tool": tool, "chunk_id": pointer})
        target = _receipt_target(entry)
        if target and target not in targets:
            targets.append(target)
        status = str(entry.get("status", "")).strip().lower()
        if status in FAILURE_STATUSES:
            add_unique(
                failures,
                {
                    "tool": tool,
                    "status": status,
                    "text": excerpt(entry.get("text", ""), max_chars=90),
                    "chunk_id": pointer,
                },
            )
        elif str(entry.get("text", "")).strip():
            add_unique(
                outcomes,
                {
                    "tool": tool,
                    "status": status or "ok",
                    "text": excerpt(entry.get("text", ""), max_chars=90),
                    "chunk_id": pointer,
                },
            )
    ledger: dict[str, Any] = {}
    if artifacts:
        ledger["artifacts"] = artifacts[-MAX_LEDGER_ARTIFACTS:]
    if targets:
        ledger["targets"] = targets[-MAX_LEDGER_TARGETS:]
    if failures:
        ledger["failures"] = failures[-MAX_LEDGER_FAILURES:]
    if outcomes:
        ledger["outcomes"] = outcomes[-MAX_LEDGER_OUTCOMES:]
    if notes:
        ledger["notes"] = notes[-MAX_LEDGER_NOTES:]
    if tool_count:
        ledger["tool_count"] = tool_count
    return ledger


def render_ledger_lines(
    ledger: dict[str, Any], *, covered_by: Sequence[dict[str, Any]] = ()
) -> list[str]:
    """Render each ledger item as its own bounded line (packable atomically)."""
    covered = list(covered_by)
    covered_artifacts = {entry.get("artifact", "") for entry in covered if entry.get("artifact")}
    covered_targets = {
        _receipt_target(entry)
        for entry in covered
        if entry.get("kind") in ("tool", "result") and _receipt_target(entry)
    }
    covered_pointers = {
        entry.get("result_chunk_id") or entry.get("chunk_id", "") for entry in covered
    }
    covered_note_ids = {
        entry.get("chunk_id", "")
        for entry in covered
        if entry.get("kind") in ("memory", "assistant", "note")
    }
    lines: list[str] = []
    for item in ledger.get("artifacts", []) if isinstance(ledger.get("artifacts"), list) else []:
        if not isinstance(item, dict):
            continue
        artifact = str(item.get("artifact", "")).strip()
        if not artifact or artifact in covered_artifacts:
            continue
        tool = str(item.get("tool", "")).strip()
        lines.append(f"- artifact {artifact} ({tool})" if tool else f"- artifact {artifact}")
    for target in ledger.get("targets", []) if isinstance(ledger.get("targets"), list) else []:
        text = str(target).strip()
        if text and text not in covered_targets:
            lines.append(f"- target {text}")
    for item in ledger.get("failures", []) if isinstance(ledger.get("failures"), list) else []:
        if not isinstance(item, dict):
            continue
        pointer = str(item.get("chunk_id", "")).strip()
        if pointer and pointer in covered_pointers:
            continue
        tool = str(item.get("tool", "")).strip() or "tool"
        status = str(item.get("status", "")).strip() or "failed"
        text = str(item.get("text", "")).strip()
        detail = f": {text}" if text else ""
        pointer_text = f" [chunk {pointer}]" if pointer else ""
        lines.append(f"- failure {tool} -> {status}{detail}{pointer_text}")
    for item in ledger.get("outcomes", []) if isinstance(ledger.get("outcomes"), list) else []:
        if not isinstance(item, dict):
            continue
        pointer = str(item.get("chunk_id", "")).strip()
        if pointer and pointer in covered_pointers:
            continue
        tool = str(item.get("tool", "")).strip() or "tool"
        status = str(item.get("status", "")).strip() or "ok"
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        lines.append(f"- outcome {tool} -> {status}: {text}")
    for item in ledger.get("notes", []) if isinstance(ledger.get("notes"), list) else []:
        if not isinstance(item, dict):
            continue
        pointer = str(item.get("chunk_id", "")).strip()
        if pointer and pointer in covered_note_ids:
            continue
        text = str(item.get("text", "")).strip()
        if text:
            lines.append(f"- note {text}")
    return lines


def render_receipt(entry: dict[str, Any]) -> str:
    kind = entry.get("kind", "")
    chunk_id = str(entry.get("chunk_id", ""))
    text = str(entry.get("text", "")).strip()
    pointer = f" [chunk {chunk_id}]" if chunk_id else ""
    if kind == "user":
        return f"- user: {text}{pointer}"
    if kind == "assistant":
        return f"- assistant: {text}{pointer}"
    if kind == "memory":
        return f"- memory: {text}{pointer}"
    if kind in ("system", "note", "chunk"):
        return f"- {kind}: {text}{pointer}"
    if kind == "tool":
        tool = entry.get("tool", "unknown")
        args = entry.get("args", "")
        call = f"{tool}({args})" if args else str(tool)
        status = entry.get("status", "")
        outcome = f" -> {status}" if status else ""
        body = f": {text}" if text else ""
        artifact = entry.get("artifact", "")
        artifact_text = f" artifact={artifact}" if artifact else ""
        result_chunk_id = str(entry.get("result_chunk_id") or chunk_id)
        result_pointer = f" [chunk {result_chunk_id}]" if result_chunk_id else ""
        return f"- tool {call}{outcome}{body}{artifact_text}{result_pointer}"
    if kind == "result":
        tool = entry.get("tool", "")
        tool_text = f" {tool}" if tool else ""
        status = entry.get("status", "")
        status_text = f" {status}" if status else ""
        artifact = entry.get("artifact", "")
        artifact_text = f" artifact={artifact}" if artifact else ""
        return f"- result{tool_text}{status_text}: {text}{artifact_text}{pointer}"
    return f"- {kind}: {text}{pointer}"


# ── Budgets and view packing ────────────────────────────────────────────────


def resolve_budget(value: Any) -> int:
    if value is None:
        return DEFAULT_BUDGET_CHARS
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolValidationError("budget_chars must be an integer", field="budget_chars")
    if value < MIN_BUDGET_CHARS or value > MAX_BUDGET_CHARS:
        raise ToolValidationError(
            f"budget_chars must be between {MIN_BUDGET_CHARS} and {MAX_BUDGET_CHARS}",
            field="budget_chars",
        )
    return value


def resolve_output_chars(
    value: Any, *, default: int = DEFAULT_OUTPUT_CHARS, field: str = "max_chars"
) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolValidationError(f"{field} must be an integer", field=field)
    if value < MIN_OUTPUT_CHARS or value > MAX_OUTPUT_CHARS:
        raise ToolValidationError(
            f"{field} must be between {MIN_OUTPUT_CHARS} and {MAX_OUTPUT_CHARS}", field=field
        )
    return value


def check_output_bounds(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


def adaptive_candidate(raw: Any) -> str | None:
    """Validate an optional model-supplied adaptive summary; return cleaned text or None."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    cleaned = redact_text(cleaned)
    if len(cleaned) > MAX_ADAPTIVE_CHARS:
        cleaned = cleaned[: MAX_ADAPTIVE_CHARS - 3].rstrip() + "..."
    return cleaned


def _bounded_label(value: str) -> str:
    return bound_text(value, HEADER_LABEL_CHARS) if value else "-"


# ── Deterministic scoped pointers ───────────────────────────────────────────


def make_artifact_id(project: str, session: str, kind: str, content: str, source: str = "") -> str:
    return "art_" + sha256_hex(canonical_json([project, session, kind, content, source]))[:24]


def make_span_id(project: str, session: str, source_text: str) -> str:
    return "sp_" + sha256_hex(canonical_json([project, session, source_text]))[:24]


def make_compression_id(
    span_id: str,
    mode_requested: str,
    budget_chars: int,
    adaptive_l1: str | None = None,
    adaptive_l2: str | None = None,
    checkpoint_digest: str = "",
    *,
    kind: str = "",
    source_label: str = "",
) -> str:
    options = {
        "span_id": span_id,
        "mode": mode_requested,
        "budget_chars": budget_chars,
        "adaptive_l1": adaptive_candidate(adaptive_l1) or "",
        "adaptive_l2": (adaptive_l2 or "").strip()[:600] if isinstance(adaptive_l2, str) else "",
        "checkpoint_digest": checkpoint_digest,
        "kind": str(kind or ""),
        "source_label": str(source_label or ""),
    }
    return "cx_" + sha256_hex(canonical_json(options))[:24]


def make_memory_id(project: str, session: str, content: str) -> str:
    normalized = " ".join((content or "").lower().split())
    return "mem_" + sha256_hex(canonical_json([project, session, normalized]))[:24]


def make_checkpoint_id(project: str, session: str, checkpoint: dict[str, Any]) -> str:
    return (
        "ck_" + sha256_hex(canonical_json([project, session, checkpoint_digest(checkpoint)]))[:24]
    )


def pack_view(
    entries: Sequence[dict[str, Any]],
    *,
    receipts: Sequence[dict[str, Any]] | None = None,
    checkpoint: dict[str, Any] | None = None,
    compression_id: str,
    span_id: str,
    source_sha256: str,
    original_chars: int,
    project: str,
    session: str,
    budget_chars: int,
    timestamp: str,
    mode_requested: str = "receipts",
    adaptive_text: str | None = None,
    adaptive_l2: str | None = None,
    source_label: str = "-",
) -> dict[str, Any]:
    """Render a deterministic, budget-bounded, omission-disclosing context view.

    Guarantees for any budget in ``[MIN_BUDGET_CHARS, MAX_BUDGET_CHARS]``:

    * output length never exceeds ``budget_chars``;
    * the header/footer and omission disclosure are always present;
    * every rendered receipt/ledger line is atomic (never blind-sliced);
    * pointers (chunk ids / artifact ids) present in rendered lines are exact;
    * exact source recovery is always available through ``compression_id``.
    """
    validated_checkpoint = validate_checkpoint(checkpoint) if checkpoint is not None else None
    all_receipts = list(receipts) if receipts is not None else build_receipts(entries)
    ledger = build_ledger(all_receipts)
    ledger_lines = render_ledger_lines(ledger, covered_by=())
    mode_requested = mode_requested if mode_requested in ("receipts", "adaptive") else "receipts"
    adaptive = adaptive_candidate(adaptive_text)
    mode_used = "adaptive" if mode_requested == "adaptive" and adaptive else "receipts"
    fallback = mode_requested == "adaptive" and adaptive is None

    header = (
        f"[context_os view compression={compression_id} mode={mode_used} "
        f"project={_bounded_label(project)} session={_bounded_label(session)} "
        f"source={_bounded_label(str(source_label or '-'))} "
        f"entries={len(entries)} budget={budget_chars}]"
    )
    content_budget = budget_chars - len(header) - 1 - FOOTER_RESERVE_CHARS
    if content_budget < 0:
        content_budget = 0

    sections: list[str] = []
    omitted_receipts = 0
    omitted_ledger = 0
    checkpoint_truncated = False
    adaptive_truncated = False
    selected_receipts: list[dict[str, Any]] = []

    if mode_used == "adaptive":
        # Adaptive mode: model-facing summary + pinned fallback ledger.
        remaining = content_budget
        summary_title = "Adaptive summary (model-supplied):"
        marker = "\n[adaptive summary truncated]"
        full_summary = f"{summary_title}\n{adaptive or ''}"
        if remaining <= len(summary_title) + 1:
            adaptive_truncated = True
            omitted_receipts = len(all_receipts)
        elif len(full_summary) + 1 > remaining:
            if remaining > len(summary_title) + 1 + len(marker):
                keep = remaining - len(summary_title) - 1 - len(marker) - 1
                body = f"{summary_title}\n{(adaptive or '')[:keep].rstrip()}{marker}"
                sections.append(body)
                remaining -= len(body) + 1
            else:
                sections.append(full_summary[: remaining - 1])
                remaining = 0
            adaptive_truncated = True
            omitted_receipts = len(all_receipts)
        else:
            sections.append(full_summary)
            remaining -= len(full_summary) + 1
            omitted_receipts = len(all_receipts)
        ledger_title = "Fallback ledger:\n"
        included_ledger: list[str] = []
        if remaining > len(ledger_title) + 1:
            budget_left = remaining - len(ledger_title) - 1
            for line in ledger_lines:
                cost = len(line) + 1
                if cost <= budget_left:
                    included_ledger.append(line)
                    budget_left -= cost
                else:
                    omitted_ledger += 1
        else:
            omitted_ledger = len(ledger_lines)
        if included_ledger:
            section = ledger_title + "\n".join(included_ledger)
            sections.append(section)
            remaining -= len(section) + 1
    else:
        remaining = content_budget
        if validated_checkpoint is not None:
            checkpoint_title = "Checkpoint:\n"
            if remaining > len(checkpoint_title) + 1:
                block, truncated = render_checkpoint_block(
                    validated_checkpoint, remaining - len(checkpoint_title) - 1
                )
                checkpoint_truncated = truncated
                if block:
                    section = checkpoint_title + block
                    sections.append(section)
                    remaining -= len(section) + 1
                    if remaining < 0:
                        remaining = 0
            else:
                checkpoint_truncated = True
        included_ledger = []
        ledger_title = "Ledger:\n"
        if remaining > len(ledger_title) + 1:
            budget_left = remaining - len(ledger_title) - 1
            for line in ledger_lines:
                cost = len(line) + 1
                if cost <= budget_left:
                    included_ledger.append(line)
                    budget_left -= cost
                else:
                    omitted_ledger += 1
            if included_ledger:
                section = ledger_title + "\n".join(included_ledger)
                sections.append(section)
                remaining = budget_left
        else:
            omitted_ledger = len(ledger_lines)
        # Receipts are chosen newest-first within the remaining budget. A line
        # that does not fit is skipped atomically and counted as omitted.
        receipts_title = "Receipts (oldest -> newest):\n"
        picked: list[int] = []
        if remaining > len(receipts_title) + 1:
            budget_left = remaining - len(receipts_title) - 1
            for index in range(len(all_receipts) - 1, -1, -1):
                line = render_receipt(all_receipts[index])
                cost = len(line) + 1
                if cost <= budget_left:
                    picked.append(index)
                    budget_left -= cost
                    if len(picked) >= MAX_RECEIPTS:
                        break
            if picked:
                remaining = budget_left
        selected_indices = sorted(picked)
        selected_receipts = [all_receipts[index] for index in selected_indices]
        omitted_receipts = len(all_receipts) - len(selected_receipts)
        if selected_receipts:
            rendered_lines = [render_receipt(entry) for entry in selected_receipts]
            sections.append(receipts_title + "\n".join(rendered_lines))
        if not sections:
            sections.append("- (no receipts; empty or empty-body entries)")

    disclosure = (
        f"[omitted receipts={omitted_receipts} of {len(all_receipts)}; "
        f"ledger_items={omitted_ledger}; checkpoint_truncated={str(checkpoint_truncated).lower()}; "
        f"adaptive_truncated={str(adaptive_truncated).lower()}]"
    )
    pointer_line = (
        f"[exact source: context_decompress(compression_id={compression_id}) "
        f"chars={original_chars} sha256={source_sha256[:16]}]"
    )
    body = "\n".join([header, *sections, disclosure, pointer_line])
    if len(body) > budget_chars:
        # Defensive: should be unreachable for schema-valid budgets. Trim
        # content sections (never header/footer) by dropping whole sections.
        while len(body) > budget_chars and len(sections) > 1:
            sections.pop()
            body = "\n".join([header, *sections, disclosure, pointer_line])
        if len(body) > budget_chars:
            body = body[:budget_chars]
    # Tier L2: compact headline (adaptive override when valid, else deterministic).
    objective = validated_checkpoint["objective"] if validated_checkpoint else ""
    next_action = validated_checkpoint["next_action"] if validated_checkpoint else ""
    failures = len(ledger.get("failures", [])) if isinstance(ledger.get("failures"), list) else 0
    artifacts = ledger.get("artifacts", []) if isinstance(ledger.get("artifacts"), list) else []
    if adaptive_l2:
        tier_l2 = redact_text(adaptive_l2.strip())[:600]
        if not tier_l2:
            tier_l2 = ""
    else:
        tier_l2 = ""
    if not tier_l2:
        tier_l2 = (
            f"[L2] entries={len(entries)} receipts={len(all_receipts)} tools={ledger.get('tool_count', 0)} "
            f"failures={failures} artifacts={len(artifacts)} "
            f"objective={bound_text(objective or '(none)', 120)} "
            f"next={bound_text(next_action or '(none)', 80)}"
        )

    return {
        "view_text": body,
        "tier_l1": body,
        "tier_l2": tier_l2,
        "header": header,
        "sections": sections,
        "ledger": ledger,
        "ledger_lines": ledger_lines,
        "receipts": all_receipts,
        "selected_receipts": selected_receipts,
        "mode_requested": mode_requested,
        "mode_used": mode_used,
        "fallback": fallback,
        "omitted_receipts": omitted_receipts,
        "total_receipts": len(all_receipts),
        "omitted_ledger_items": omitted_ledger,
        "checkpoint_truncated": checkpoint_truncated,
        "adaptive_truncated": adaptive_truncated,
        "char_count": len(body),
        "token_estimate": approx_tokens(body),
        "source_sha256": source_sha256,
        "original_chars": original_chars,
        "compression_id": compression_id,
        "span_id": span_id,
        "project": project,
        "session": session,
        "created_at": timestamp,
        "budget_chars": budget_chars,
    }


# ── Search / recall scoring ─────────────────────────────────────────────────


def query_tokens(query: str, *, limit: int = 16) -> list[str]:
    seen: list[str] = []
    for match in _WORD_RE.finditer(query or ""):
        token = match.group(0).lower().strip(".-")
        if len(token) < 2 or token in _STOPWORDS or token in seen:
            continue
        seen.append(token)
        if len(seen) >= limit:
            break
    return seen


def query_needs_dates(query: str) -> bool:
    return bool(_TEMPORAL_QUERY_RE.search(query or ""))


def normalize_query(query: Any) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ToolValidationError("query must be a non-empty string", field="query")
    cleaned = query.strip()
    if len(cleaned) > MAX_QUERY_CHARS:
        raise ToolValidationError(
            f"query exceeds {MAX_QUERY_CHARS} characters", code=ERR_OVERSIZED, field="query"
        )
    return cleaned


def score_text(query: str, text: str) -> float:
    """Deterministic lexical relevance score for search/recall ranking."""
    q = (query or "").strip().lower()
    hay = (text or "").lower()
    if not q or not hay:
        return 0.0
    score = 0.0
    if q in hay:
        score += 2.0
    tokens = query_tokens(q)
    if tokens:
        present = 0
        for token in tokens:
            if token in hay:
                present += 1
                score += 0.5
        if present == len(tokens):
            score += 0.5
    return round(score, 4)


def snippet_around(text: str, query: str, *, width: int = 200) -> str:
    """Return a redacted, single-line snippet around the first query match."""
    clean = _clean_ws(text)
    if len(clean) <= width:
        return redact_text(clean)
    q = (query or "").strip().lower()
    lowered = clean.lower()
    position = lowered.find(q) if q else -1
    if position < 0:
        for token in query_tokens(q):
            position = lowered.find(token)
            if position >= 0:
                break
    if position < 0:
        position = 0
    start = max(0, position - width // 3)
    if start + width > len(clean):
        start = max(0, len(clean) - width)
    end = min(len(clean), start + width)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    allowance = max(16, width - len(prefix) - len(suffix))
    body = clean[start : start + allowance].rstrip()
    return redact_text(f"{prefix}{body}{suffix}")


# ── Memory digest (MMR over plain candidate dicts) ─────────────────────────


def _normalize_memory_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _one_line(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "..."


def _render_digest_item(candidate: dict[str, Any], *, include_dates: bool = True) -> str:
    content = _one_line(str(candidate.get("content", "")), 320)
    category = str(candidate.get("category", "fact"))
    label = category
    if include_dates:
        date = _now_date(candidate.get("created_at"))
        if date:
            label = f"{category} · {date}"
    source = str(candidate.get("source", "") or "").strip()
    if source:
        label = f"{label} · source:{bound_text(redact_text(source), 32)}"
    interpretation = candidate.get("persona_interpretation")
    rendered = f"- [{label}] {content}"
    if isinstance(interpretation, str) and interpretation:
        rendered += f" (persona: {_one_line(redacted_text(interpretation), 120)})"
    return rendered


def redacted_text(text: str) -> str:
    return redact_text(text)


def build_memory_digest(
    candidates: Sequence[dict[str, Any]],
    query: str,
    *,
    max_items: int = 6,
    max_chars: int = 1200,
    diversity: float = 0.28,
    selection: str = "mmr",
    include_dates: bool = True,
) -> dict[str, Any]:
    """Bounded, query-conditioned digest with explicit omission accounting.

    Mirrors ``machina.memory.digest`` over plain dicts: collapse duplicate
    contents, select complementary facts with MMR (or top-k), render within
    ``max_chars``, and never slice a fact mid-sentence while another can be
    dropped whole.
    """
    if selection not in ("mmr", "topk"):
        raise ValueError(f"unknown digest selection mode: {selection}")
    if not candidates or max_items <= 0 or max_chars < 80:
        return {
            "text": "",
            "selected_ids": [],
            "omitted": 0,
            "char_count": 0,
            "unique_count": 0,
            "token_estimate": 0,
            "selected": [],
        }
    query_l = (query or "").strip()
    q_tokens = set(query_tokens(query_l))
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        content = _normalize_memory_text(str(candidate.get("content", "")))
        if not content or content in seen:
            continue
        seen.add(content)
        unique.append(candidate)
    if not unique:
        return {
            "text": "",
            "selected_ids": [],
            "omitted": 0,
            "char_count": 0,
            "unique_count": 0,
            "token_estimate": 0,
            "selected": [],
        }
    unique_count = len(unique)
    max_score = max(float(c.get("score", 0.0)) for c in unique) or 1.0

    def relevance(candidate: dict[str, Any]) -> float:
        normalized = float(candidate.get("score", 0.0)) / max_score if max_score > 0 else 0.0
        importance = float(candidate.get("importance", 0.5))
        return min(1.0, max(0.0, 0.78 * normalized + 0.22 * importance))

    token_sets = {id(c): set(query_tokens(str(c.get("content", "")))) for c in unique}
    rel = {id(c): relevance(c) for c in unique}
    overlap = {
        id(c): (
            len(token_sets[id(c)] & q_tokens) / len(q_tokens)
            if q_tokens and token_sets[id(c)]
            else 0.0
        )
        for c in unique
    }
    char_budget = max_chars - len("[memory digest: 0 of 0 facts]\n")
    selected: list[dict[str, Any]] = []
    if selection == "topk":
        ranked = sorted(
            unique,
            key=lambda c: (
                -float(c.get("score", 0.0)),
                -float(c.get("importance", 0.5)),
                str(c.get("id", "")),
            ),
        )
        for candidate in ranked:
            if len(selected) >= max_items:
                break
            rendered = _render_digest_item(candidate, include_dates=include_dates)
            if selected and len(rendered) + 1 > char_budget:
                break
            if not selected and len(rendered) > char_budget:
                category = str(candidate.get("category", "fact"))
                allowance = max(20, char_budget - 60)
                rendered = (
                    f"- [{category}] {_one_line(str(candidate.get('content', '')), allowance)}"
                )
                char_budget = 0
            selected.append(candidate)
            char_budget -= len(rendered) + 1
    else:
        selected_tokens: list[set[str]] = []
        remaining = list(unique)
        while remaining and len(selected) < max_items:
            best: dict[str, Any] | None = None
            best_score = -1.0
            for candidate in remaining:
                key = id(candidate)
                redundancy = max(
                    (_jaccard(token_sets[key], prior) for prior in selected_tokens), default=0.0
                )
                category = str(candidate.get("category", "")).lower()
                category_bonus = (
                    1.0
                    if category
                    and any(
                        t == category or t.startswith(category) or category.startswith(t)
                        for t in q_tokens
                    )
                    else 0.0
                )
                utility = (
                    0.52 * rel[key]
                    + 0.24 * overlap[key]
                    + 0.12 * category_bonus
                    + 0.12 * float(candidate.get("importance", 0.5))
                    - diversity * redundancy
                )
                if utility > best_score or (
                    utility == best_score and best is not None and rel[key] > rel[id(best)]
                ):
                    best, best_score = candidate, utility
            if best is None:
                break
            rendered = _render_digest_item(best, include_dates=include_dates)
            if selected and len(rendered) + 1 > char_budget:
                break
            if not selected and len(rendered) > char_budget:
                category = str(best.get("category", "fact"))
                allowance = max(20, char_budget - 60)
                rendered = f"- [{category}] {_one_line(str(best.get('content', '')), allowance)}"
            selected.append(best)
            selected_tokens.append(token_sets[id(best)])
            char_budget -= len(rendered) + 1
            remaining.remove(best)
    if not selected:
        return {
            "text": "",
            "selected_ids": [],
            "omitted": unique_count,
            "char_count": 0,
            "unique_count": unique_count,
            "token_estimate": 0,
            "selected": [],
        }
    rendered_pairs = [
        (candidate, _render_digest_item(candidate, include_dates=include_dates))
        for candidate in selected
    ]
    text = ""
    omitted = 0
    while rendered_pairs:
        omitted = max(0, unique_count - len(rendered_pairs))
        header = f"[memory digest: {len(rendered_pairs)} of {unique_count} facts]"
        lines = [header, *(line for _, line in rendered_pairs)]
        if omitted:
            lines.append(f"[+{omitted} omitted]")
        text = "\n".join(lines)
        if len(text) <= max_chars:
            break
        if len(rendered_pairs) > 1:
            rendered_pairs.pop()
            continue
        candidate, line = rendered_pairs[0]
        header = f"[memory digest: 1 of {unique_count} facts]"
        allowance = max_chars - len(header) - 2
        if allowance <= 0:
            text = header[:max_chars]
            rendered_pairs = []
            omitted = unique_count
            break
        text = "\n".join([header, _one_line(line, allowance)])
        if unique_count > 1:
            text += f"\n[+{unique_count - 1} omitted]"
        omitted = max(0, unique_count - 1)
        if len(text) > max_chars:
            if max_chars <= 3:
                text = text[:max_chars]
            else:
                text = text[: max_chars - 3].rstrip() + "..."
        break
    selected_final = [candidate for candidate, _ in rendered_pairs]
    return {
        "text": text,
        "selected_ids": [str(c.get("id", "")) for c in selected_final],
        "omitted": omitted,
        "char_count": len(text),
        "unique_count": unique_count,
        "token_estimate": approx_tokens(text),
        "selected": selected_final,
    }


def memory_digest_relevant(query: str, content: str, *, importance: float = 0.5) -> float:
    """Candidate retrieval score used before digest selection."""
    base = score_text(query, content)
    if base <= 0:
        return 0.0
    return round(base + 0.25 * max(0.0, min(1.0, importance)), 4)


# ── Memory content validation ───────────────────────────────────────────────


def validate_memory_content(content: Any) -> str:
    if not isinstance(content, str) or not content.strip():
        raise ToolValidationError("content must be a non-empty string", field="content")
    if len(content) > MAX_MEMORY_CONTENT_CHARS:
        raise ToolValidationError(
            f"content exceeds {MAX_MEMORY_CONTENT_CHARS} characters",
            code=ERR_OVERSIZED,
            field="content",
        )
    return content
