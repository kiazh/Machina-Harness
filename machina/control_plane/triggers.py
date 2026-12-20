"""Event triggers: signature-verified webhooks, GitHub events, MCP pushes.

Ingress contract (pure kernels at the top, modeled in ``ControlPlane.lean``):

* Secrets are **never stored**.  A trigger names an environment secret
  (``secret_env``); its SHA-256 fingerprint is stored so removing or rotating
  the secret fails closed (401/503) instead of silently weakening checks.
* Generic webhooks and MCP pushes use ``X-Machina-Timestamp`` +
  ``X-Machina-Signature-256`` (HMAC-SHA256 over ``<timestamp>.<body>``) with a
  bounded clock-skew window; GitHub uses ``X-Hub-Signature-256`` over the raw
  body with the ``X-GitHub-Event`` header and ``X-GitHub-Delivery`` id.
* Plans are deduplicated/idempotent by delivery id, event id, and body hash;
  duplicate replays return the existing delivery without creating a second run.
* Payloads are size-bounded, rate-limited per trigger, and summarized through
  an allowlisted redaction function (no free-form body text reaches prompts).
* Triggers are **approval-paused by default**: a verified event creates a
  durable ``pending_approval`` delivery; an operator approval maps it to a
  durable detached turn on the bound session (capped at ask authority).  A
  trigger may set ``require_approval=false`` explicitly for auto-queueing.

Every transition writes ``trigger_delivery_history`` and a sanitized audit
event so status is inspectable after a restart.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from machina.core.config import config
from machina.db.connection import db
from machina.observability.diagnostics import record_failure
from machina.security.secrets import get_secret

logger = logging.getLogger(__name__)

TRIGGER_KINDS = ("webhook", "github", "mcp_push")
MAX_PAYLOAD_DEFAULT = 262_144
MIN_PAYLOAD_BYTES = 1024
MAX_PAYLOAD_CEILING = 1_048_576
MIN_RATE_LIMIT = 1
MAX_RATE_LIMIT = 600
DEFAULT_RATE_LIMIT = 30
SIGNATURE_TOLERANCE_SECONDS = 300
MAX_PROMPT_TEMPLATE_CHARS = 5000
MAX_DELIVERY_KEY_CHARS = 200
MAX_EVENT_TYPE_CHARS = 64
GITHUB_KNOWN_EVENTS = frozenset(
    {
        "push",
        "pull_request",
        "pull_request_review",
        "issues",
        "issue_comment",
        "workflow_run",
        "check_run",
        "check_suite",
        "release",
        "ping",
        "installation",
        "merge_group",
        "discussion",
        "pull_request_target",
    }
)
GITHUB_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
EVENT_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
SECRET_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,64}$")
DELIVERY_STATUSES = (
    "received",
    "pending_approval",
    "approved",
    "queued",
    "running",
    "completed",
    "failed",
    "rejected",
    "cancelled",
    "interrupted",
    "expired",
    "ignored",
)
TERMINAL_DELIVERY_STATUSES = frozenset(
    {"completed", "failed", "rejected", "cancelled", "interrupted", "expired", "ignored"}
)
_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "received": frozenset(
        {"pending_approval", "approved", "queued", "rejected", "ignored", "expired"}
    ),
    "pending_approval": frozenset(
        {"approved", "queued", "rejected", "expired", "cancelled", "failed"}
    ),
    "approved": frozenset({"queued", "rejected", "failed"}),
    "queued": frozenset({"running", "completed", "failed", "cancelled", "interrupted"}),
    "running": frozenset({"completed", "failed", "cancelled", "interrupted"}),
}
_SUMMARY_TEXT_KEYS = ("action", "ref", "status", "conclusion", "workflow", "event_name", "name")


class TriggerError(ValueError):
    """A trigger operation failed with an HTTP/RPC-mappable status."""

    def __init__(self, message: str, *, http_status: int = 400, code: str = "trigger.error"):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


# ─── Pure kernels (Lean-modeled) ────────────────────────────────────────────


def secret_fingerprint(secret: str) -> str:
    """Non-reversible fingerprint used to detect rotation/removal fail-closed."""
    if not secret:
        return ""
    return hashlib.sha256(("machina-trigger-secret:" + secret).encode("utf-8")).hexdigest()[:32]


def sign_github(secret: str, body: bytes) -> str:
    """GitHub webhook signature header value: ``sha256=<hex>``."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def sign_timestamped(secret: str, timestamp: str | int, body: bytes) -> str:
    """Generic/MCP signature: hex HMAC-SHA256 over ``<timestamp>.<body>``."""
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_signature(
    kind: str,
    secret: str,
    body: bytes,
    *,
    signature: str | None,
    timestamp: str | None = None,
    now: int | None = None,
    tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
) -> tuple[bool, str]:
    """Verify a delivery signature; returns ``(ok, error_code)``."""
    if not secret:
        return False, "secret_missing"
    header = str(signature or "").strip()
    if not header:
        return False, "signature_missing"
    if kind == "github":
        if not header.startswith("sha256="):
            return False, "signature_malformed"
        expected = sign_github(secret, body)
        try:
            ok = hmac.compare_digest(header, expected)
        except TypeError:
            return False, "signature_malformed"
        return (True, "") if ok else (False, "signature_mismatch")
    if kind not in ("webhook", "mcp_push"):
        return False, "unsupported_trigger_kind"
    raw_ts = str(timestamp or "").strip()
    if not raw_ts or not raw_ts.lstrip("-").isdigit():
        return False, "timestamp_missing"
    try:
        stamp = int(raw_ts)
    except ValueError:
        return False, "timestamp_missing"
    if stamp <= 0:
        return False, "timestamp_malformed"
    current = int(now if now is not None else datetime.now(UTC).timestamp())
    if abs(current - stamp) > max(1, int(tolerance)):
        return False, "timestamp_out_of_window"
    expected = sign_timestamped(secret, stamp, body)
    candidate = header[7:] if header.startswith("sha256=") else header
    try:
        ok = hmac.compare_digest(candidate.lower(), expected)
    except TypeError:
        return False, "signature_malformed"
    return (True, "") if ok else (False, "signature_mismatch")


def payload_digest(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def normalize_allowed_events(value: Any) -> list[str]:
    """Validate the per-trigger event allowlist (empty = accept known events)."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw = [str(part).strip() for part in value if str(part).strip()]
    else:
        raise TriggerError("allowedEvents must be a list of event names")
    unique = sorted(set(raw))
    if len(unique) > 32:
        raise TriggerError("allowedEvents may contain at most 32 entries")
    for item in unique:
        if not EVENT_TOKEN_RE.fullmatch(item):
            raise TriggerError("allowedEvents entries must be short lowercase event tokens")
    return unique


def event_known_and_allowed(kind: str, event_type: str, allowed_events: list[str]) -> bool:
    """True when the event type is known and accepted by the allowlist."""
    name = str(event_type or "").strip()
    if not name or len(name) > MAX_EVENT_TYPE_CHARS or not EVENT_TOKEN_RE.fullmatch(name):
        return False
    if kind == "github" and name not in GITHUB_KNOWN_EVENTS:
        return False
    if allowed_events:
        return name in allowed_events
    return True


def delivery_key_for(delivery_id: str, event_id: str, body_sha256: str) -> tuple[str, list[str]]:
    """Compute dedupe keys: explicit id > event id > body hash, plus body hash."""
    keys: list[str] = []
    explicit = str(delivery_id or "").strip()[:256]
    event_ident = str(event_id or "").strip()[:256]
    if explicit and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", explicit):
        primary = f"delivery:{explicit}"
    elif event_ident and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", event_ident):
        primary = f"event:{event_ident}"
    else:
        primary = f"body:{body_sha256}"
    keys.append(primary[:MAX_DELIVERY_KEY_CHARS])
    body_key = f"body:{body_sha256}"[:MAX_DELIVERY_KEY_CHARS]
    if body_key not in keys:
        keys.append(body_key)
    return primary[:MAX_DELIVERY_KEY_CHARS], keys


def decide_ingest(
    *,
    secret_present: bool,
    signature_ok: bool,
    signature_error: str = "",
    enabled: bool,
    payload_size: int,
    max_payload_bytes: int,
    duplicate: bool,
    event_allowed: bool,
    rate_count: int,
    rate_limit: int,
    require_approval: bool,
) -> tuple[str, str]:
    """Pure ingress decision; returns ``(outcome, reason)``.

    Order matters: verification first (never reveal payload details to an
    unauthenticated caller), then enablement/size/event validity, then
    idempotent duplicate handling, then flood control, then approval pause.
    """
    if not secret_present:
        return "reject_secret_missing", "verification secret is not configured"
    if not signature_ok:
        return "reject_signature", signature_error or "invalid signature"
    if not enabled:
        return "reject_disabled", "trigger is disabled"
    if payload_size > max(0, int(max_payload_bytes)):
        return "reject_payload_too_large", "payload exceeds the configured bound"
    if not event_allowed:
        return "reject_unknown_event", "event type is unknown or not allowed"
    if duplicate:
        return "duplicate", "delivery was already received"
    if rate_count >= max(1, int(rate_limit)):
        return "reject_rate_limited", "trigger rate limit exceeded"
    if require_approval:
        return "pending_approval", "awaiting operator approval"
    return "queued", "auto-approved by trigger configuration"


def can_transition(current: str, nxt: str) -> bool:
    """True when a delivery state transition is legal."""
    if current == nxt:
        return True
    return nxt in _ALLOWED_TRANSITIONS.get(current, frozenset())


def redact_event_summary(
    kind: str,
    event_type: str,
    payload: Any,
    *,
    delivery_id: str = "",
    size: int = 0,
) -> dict[str, Any]:
    """Allowlisted, bounded summary: never copies free-form body/comment text."""
    data = payload if isinstance(payload, dict) else {}
    summary: dict[str, Any] = {
        "kind": kind,
        "eventType": event_type[:MAX_EVENT_TYPE_CHARS],
        "deliveryId": str(delivery_id or "")[:128],
        "size": max(0, int(size)),
    }
    for key in _SUMMARY_TEXT_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            if re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,120}", text):
                summary[key] = text[:120]
    repository = data.get("repository")
    if isinstance(repository, dict):
        full = repository.get("full_name")
        if isinstance(full, str) and re.fullmatch(
            r"[A-Za-z0-9_.-]{1,80}/[A-Za-z0-9_.-]{1,80}", full
        ):
            summary["repository"] = full
    for key in ("issue", "pull_request"):
        section = data.get(key)
        if isinstance(section, dict) and isinstance(section.get("number"), int):
            summary[f"{key}Number"] = int(section["number"])
    for key in ("sha", "after", "before"):
        value = data.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{7,64}", value):
            summary[key] = value[:64]
    ref = data.get("ref")
    if isinstance(ref, str) and re.fullmatch(r"refs/[A-Za-z0-9_./-]{1,120}", ref):
        summary["ref"] = ref[:140]
    return summary


def render_prompt(template: str, *, trigger: dict[str, Any], summary: dict[str, Any]) -> str:
    """Render a bound prompt from a template and allowlisted summary values."""
    raw = str(template or "").strip() or (
        "Trigger {{trigger_name}} received event {{event_type}}. Summary: {{summary}}"
    )
    values = {
        "trigger": str(trigger.get("name") or trigger.get("id") or "")[:120],
        "trigger_name": str(trigger.get("name") or "")[:120],
        "trigger_id": str(trigger.get("id") or "")[:64],
        "kind": str(summary.get("kind") or "")[:32],
        "event_type": str(summary.get("eventType") or "")[:64],
        "delivery_id": str(summary.get("deliveryId") or "")[:128],
        "summary": json.dumps(summary, sort_keys=True, ensure_ascii=False)[:1500],
    }

    def replace(match: re.Match[str]) -> str:
        token = match.group(1).strip().lower()
        return values.get(token, "")

    rendered = re.sub(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}", replace, raw)
    rendered = rendered.replace("\x00", "").strip()
    return rendered[:20_000]


# ─── Store/service ──────────────────────────────────────────────────────────


def _now_iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def trigger_public(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "kind": str(row["kind"]),
        "sessionId": str(row["session_id"]) if row["session_id"] else None,
        "promptTemplate": str(row["prompt_template"] or ""),
        "secretEnv": str(row["secret_env"]),
        "allowedEvents": list(row["allowed_events"] or []),
        "enabled": bool(row["enabled"]),
        "requireApproval": bool(row["require_approval"]),
        "maxPayloadBytes": int(row["max_payload_bytes"]),
        "rateLimitPerMinute": int(row["rate_limit_per_minute"]),
        "createdBy": str(row["created_by"] or ""),
        "createdAt": _now_iso(row["created_at"]),
        "updatedAt": _now_iso(row["updated_at"]),
    }


def delivery_public(row: Any, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    summary = row["summary"]
    if isinstance(summary, str):
        with contextlib.suppress(ValueError):
            summary = json.loads(summary)
    data = {
        "id": str(row["id"]),
        "triggerId": str(row["trigger_id"]),
        "deliveryKey": str(row["delivery_key"]),
        "eventType": str(row["event_type"] or ""),
        "bodySha256": str(row["body_sha256"] or ""),
        "status": str(row["status"]),
        "summary": summary if isinstance(summary, dict) else {},
        "turnId": str(row["turn_id"] or ""),
        "approvedBy": str(row["approved_by"] or ""),
        "approvedAt": _now_iso(row["approved_at"]),
        "decidedAt": _now_iso(row["decided_at"]),
        "completedAt": _now_iso(row["completed_at"]),
        "error": str(row["error"] or ""),
        "createdAt": _now_iso(row["created_at"]),
        "updatedAt": _now_iso(row["updated_at"]),
    }
    if history is not None:
        data["history"] = history
    return data


def _require_db() -> None:
    if not db.connected:
        raise TriggerError("database is not connected", http_status=503, code="trigger.db")


def _load_secret(secret_env: str) -> str:
    try:
        value = get_secret(secret_env)
    except Exception as error:
        record_failure("triggers.secret", error)
        return ""
    return str(value or "")


def _secret_state(trigger: dict[str, Any] | Any) -> tuple[bool, str]:
    """Return (present_and_matching, secret_value) for a trigger row."""
    env_name = str(
        trigger["secret_env"] if not isinstance(trigger, dict) else trigger.get("secret_env") or ""
    )
    stored = str(
        trigger["secret_fingerprint"]
        if not isinstance(trigger, dict)
        else trigger.get("secret_fingerprint") or ""
    )
    if not SECRET_ENV_RE.fullmatch(env_name):
        return False, ""
    secret = _load_secret(env_name)
    if not secret:
        return False, ""
    if stored and not hmac.compare_digest(secret_fingerprint(secret), stored):
        return False, ""
    return True, secret


def _audit(action: str, **fields: Any) -> None:
    try:
        from machina.core.provider import audit_log

        audit_log(action, **fields)
    except Exception as error:
        record_failure("triggers.audit", error)


async def _history(conn: Any, delivery_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT status, detail, created_at FROM trigger_delivery_history
           WHERE delivery_id = $1 ORDER BY id ASC LIMIT 100""",
        delivery_id,
    )
    return [
        {
            "status": str(row["status"]),
            "detail": str(row["detail"] or ""),
            "createdAt": _now_iso(row["created_at"]),
        }
        for row in rows
    ]


async def _append_history(conn: Any, delivery_id: uuid.UUID, status: str, detail: str = "") -> None:
    await conn.execute(
        "INSERT INTO trigger_delivery_history (delivery_id, status, detail) VALUES ($1, $2, $3)",
        delivery_id,
        str(status)[:32],
        str(detail)[:300],
    )


class TriggerService:
    """Durable trigger definitions, deliveries, approvals, and status."""

    async def create(
        self,
        *,
        name: str,
        kind: str,
        session_id: str | uuid.UUID,
        secret_env: str,
        prompt_template: str = "",
        allowed_events: Any = None,
        require_approval: bool = True,
        max_payload_bytes: int = MAX_PAYLOAD_DEFAULT,
        rate_limit_per_minute: int = DEFAULT_RATE_LIMIT,
        actor: str = "",
    ) -> dict[str, Any]:
        _require_db()
        clean_name = " ".join(str(name or "").split())[:120]
        if not clean_name:
            raise TriggerError("trigger name is required")
        if kind not in TRIGGER_KINDS:
            raise TriggerError("kind must be webhook, github, or mcp_push")
        if not isinstance(require_approval, bool):
            raise TriggerError("requireApproval must be a boolean")
        env_name = str(secret_env or "").strip()
        if not SECRET_ENV_RE.fullmatch(env_name):
            raise TriggerError("secretEnv must be an environment variable name")
        secret = _load_secret(env_name)
        if not secret:
            raise TriggerError(
                f"verification secret {env_name} is not configured (fail-closed)",
                http_status=503,
                code="trigger.secret_missing",
            )
        try:
            sid = session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))
        except ValueError:
            raise TriggerError("sessionId must be a UUID") from None
        exists = await db.fetchval("SELECT 1 FROM sessions WHERE id = $1", sid)
        if not exists:
            raise TriggerError("session not found", http_status=404, code="trigger.session_missing")
        events = normalize_allowed_events(allowed_events)
        template = str(prompt_template or "").replace("\x00", "")
        if len(template) > MAX_PROMPT_TEMPLATE_CHARS:
            raise TriggerError(
                f"promptTemplate must be at most {MAX_PROMPT_TEMPLATE_CHARS} characters"
            )
        try:
            max_payload = int(max_payload_bytes)
            rate = int(rate_limit_per_minute)
        except (TypeError, ValueError):
            raise TriggerError("payload and rate limits must be integers") from None
        if not (MIN_PAYLOAD_BYTES <= max_payload <= MAX_PAYLOAD_CEILING):
            raise TriggerError(
                f"maxPayloadBytes must be between {MIN_PAYLOAD_BYTES} and {MAX_PAYLOAD_CEILING}"
            )
        if not (MIN_RATE_LIMIT <= rate <= MAX_RATE_LIMIT):
            raise TriggerError(
                f"rateLimitPerMinute must be between {MIN_RATE_LIMIT} and {MAX_RATE_LIMIT}"
            )
        row = await db.fetchrow(
            """
            INSERT INTO event_triggers
                (name, kind, session_id, prompt_template, secret_env, secret_fingerprint,
                 allowed_events, require_approval, max_payload_bytes, rate_limit_per_minute,
                 created_by)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            RETURNING *
            """,
            clean_name,
            kind,
            sid,
            template,
            env_name,
            secret_fingerprint(secret),
            events,
            require_approval,
            max_payload,
            rate,
            str(actor or "")[:200],
        )
        view = trigger_public(row)
        _audit(
            "trigger.created",
            trigger_id=view["id"],
            kind=kind,
            session_id=str(sid),
            require_approval=require_approval,
            actor=str(actor or "")[:200],
        )
        return view

    async def get(self, trigger_id: str) -> dict[str, Any] | None:
        _require_db()
        try:
            uid = uuid.UUID(str(trigger_id))
        except ValueError:
            return None
        row = await db.fetchrow("SELECT * FROM event_triggers WHERE id = $1", uid)
        return trigger_public(row) if row else None

    async def _row(self, trigger_id: str) -> Any:
        _require_db()
        try:
            uid = uuid.UUID(str(trigger_id))
        except ValueError:
            return None
        return await db.fetchrow("SELECT * FROM event_triggers WHERE id = $1", uid)

    async def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        _require_db()
        rows = await db.fetch(
            "SELECT * FROM event_triggers ORDER BY created_at DESC LIMIT $1",
            max(1, min(int(limit), 200)),
        )
        return [trigger_public(row) for row in rows]

    async def update(
        self,
        trigger_id: str,
        *,
        actor: str = "",
        enabled: bool | None = None,
        allowed_events: Any = None,
        prompt_template: str | None = None,
        require_approval: bool | None = None,
        rate_limit_per_minute: int | None = None,
        secret_env: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        _require_db()
        row = await self._row(trigger_id)
        if row is None:
            raise TriggerError("trigger not found", http_status=404, code="trigger.not_found")
        updates: dict[str, Any] = {}
        if name is not None:
            clean = " ".join(str(name).split())[:120]
            if not clean:
                raise TriggerError("trigger name cannot be empty")
            updates["name"] = clean
        if enabled is not None:
            if not isinstance(enabled, bool):
                raise TriggerError("enabled must be a boolean")
            updates["enabled"] = enabled
        if allowed_events is not None:
            updates["allowed_events"] = normalize_allowed_events(allowed_events)
        if prompt_template is not None:
            template = str(prompt_template).replace("\x00", "")
            if len(template) > MAX_PROMPT_TEMPLATE_CHARS:
                raise TriggerError("promptTemplate is too long")
            updates["prompt_template"] = template
        if require_approval is not None:
            if not isinstance(require_approval, bool):
                raise TriggerError("requireApproval must be a boolean")
            updates["require_approval"] = require_approval
        if rate_limit_per_minute is not None:
            rate = int(rate_limit_per_minute)
            if not (MIN_RATE_LIMIT <= rate <= MAX_RATE_LIMIT):
                raise TriggerError("rateLimitPerMinute is out of bounds")
            updates["rate_limit_per_minute"] = rate
        if secret_env is not None:
            env_name = str(secret_env).strip()
            if not SECRET_ENV_RE.fullmatch(env_name):
                raise TriggerError("secretEnv must be an environment variable name")
            secret = _load_secret(env_name)
            if not secret:
                raise TriggerError(
                    f"verification secret {env_name} is not configured (fail-closed)",
                    http_status=503,
                    code="trigger.secret_missing",
                )
            updates["secret_env"] = env_name
            updates["secret_fingerprint"] = secret_fingerprint(secret)
        if not updates:
            return trigger_public(row)
        sets: list[str] = []
        params: list[Any] = [uuid.UUID(str(trigger_id))]
        for index, (column, value) in enumerate(updates.items(), start=2):
            sets.append(f"{column} = ${index}")
            params.append(value)
        sets.append("updated_at = now()")
        updated = await db.fetchrow(
            f"UPDATE event_triggers SET {', '.join(sets)} WHERE id = $1 RETURNING *",  # nosec B608
            *params,
        )
        view = trigger_public(updated)
        _audit(
            "trigger.updated",
            trigger_id=view["id"],
            fields=sorted(updates),
            actor=str(actor or "")[:200],
        )
        return view

    async def delete(self, trigger_id: str, *, actor: str = "") -> bool:
        _require_db()
        try:
            uid = uuid.UUID(str(trigger_id))
        except ValueError:
            return False
        result = await db.execute("DELETE FROM event_triggers WHERE id = $1", uid)
        deleted = result.endswith("1") if isinstance(result, str) else bool(result)
        if deleted:
            _audit("trigger.deleted", trigger_id=str(uid), actor=str(actor or "")[:200])
        return deleted

    async def _find_duplicate(self, trigger_id: uuid.UUID, keys: list[str]) -> Any:
        row = await db.fetchrow(
            """SELECT d.* FROM trigger_deliveries d
               JOIN trigger_dedupe k ON k.delivery_id = d.id AND k.trigger_id = d.trigger_id
               WHERE k.trigger_id = $1 AND k.dedupe_key = ANY($2::text[])
               ORDER BY d.created_at ASC LIMIT 1""",
            trigger_id,
            keys,
        )
        if row is not None:
            return row
        return await db.fetchrow(
            "SELECT * FROM trigger_deliveries WHERE trigger_id = $1 AND delivery_key = $2",
            trigger_id,
            keys[0],
        )

    async def deliver(
        self,
        trigger_id: str,
        *,
        kind: str,
        event_type: str,
        body: bytes,
        signature: str | None,
        timestamp: str | None = None,
        delivery_id: str = "",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Authenticate, dedupe, rate-limit, and record a trigger delivery."""
        _require_db()
        row = await self._row(trigger_id)
        if row is None or str(row["kind"]) != kind:
            raise TriggerError("trigger not found", http_status=404, code="trigger.not_found")
        raw_body = body if isinstance(body, (bytes, bytearray)) else b""
        size = len(raw_body)
        max_payload = int(row["max_payload_bytes"])
        secret_ok, secret = _secret_state(row)
        sig_ok = False
        sig_error = "secret_missing"
        if secret_ok:
            sig_ok, sig_error = verify_signature(
                kind,
                secret,
                bytes(raw_body),
                signature=signature,
                timestamp=timestamp,
                now=now,
            )
        # Malformed JSON is rejected after signature verification and size bound.
        if sig_ok and size <= max_payload:
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (UnicodeDecodeError, ValueError):
                raise TriggerError(
                    "payload must be valid UTF-8 JSON",
                    http_status=400,
                    code="trigger.malformed_payload",
                ) from None
            if not isinstance(payload, dict):
                raise TriggerError(
                    "payload must be a JSON object",
                    http_status=400,
                    code="trigger.malformed_payload",
                )
        else:
            payload = {}
        body_sha = payload_digest(bytes(raw_body))
        event_id = str(
            payload.get("id") or payload.get("event_id") or payload.get("delivery_id") or ""
        )
        key, keys = delivery_key_for(delivery_id, event_id, body_sha)
        allowed = list(row["allowed_events"] or [])
        event_allowed = event_known_and_allowed(kind, event_type, allowed)
        enabled = bool(row["enabled"])
        outcome = "reject_signature"
        reason = sig_error
        existing: Any = None
        delivery_uuid: uuid.UUID | None = None
        # Early decision stages that never touch delivery rows.
        pre = decide_ingest(
            secret_present=secret_ok,
            signature_ok=sig_ok,
            signature_error=sig_error,
            enabled=enabled,
            payload_size=size,
            max_payload_bytes=max_payload,
            duplicate=False,
            event_allowed=True,
            rate_count=0,
            rate_limit=1,
            require_approval=True,
        )
        if pre[0] != "pending_approval":
            outcome, reason = pre
            return self._delivery_rejection(outcome, reason, row, event_type, delivery_id, keys)
        if kind == "github" and event_type == "ping":
            _audit(
                "trigger.delivery_ignored",
                trigger_id=str(row["id"]),
                event_type="ping",
                delivery_id=str(delivery_id or "")[:64],
            )
            return {
                "httpStatus": 200,
                "status": "ignored",
                "reason": "github ping acknowledged",
                "delivery": None,
                "triggerId": str(row["id"]),
            }
        if not event_allowed:
            return self._delivery_rejection(
                "reject_unknown_event",
                "event type is unknown or not allowed",
                row,
                event_type,
                delivery_id,
                keys,
            )
        summary = redact_event_summary(
            kind, event_type, payload, delivery_id=delivery_id or event_id, size=size
        )
        summary["deliveryKey"] = key
        async with db.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('machina:trigger:' || $1))",
                str(row["id"]),
            )
            duplicate_row = await conn.fetchrow(
                """SELECT d.* FROM trigger_deliveries d
                   JOIN trigger_dedupe k
                     ON k.delivery_id = d.id AND k.trigger_id = d.trigger_id
                   WHERE k.trigger_id = $1 AND k.dedupe_key = ANY($2::text[])
                   ORDER BY d.created_at ASC LIMIT 1""",
                row["id"],
                keys,
            )
            if duplicate_row is None:
                duplicate_row = await conn.fetchrow(
                    "SELECT * FROM trigger_deliveries WHERE trigger_id = $1 AND delivery_key = $2",
                    row["id"],
                    key,
                )
            rate_count = int(
                await conn.fetchval(
                    """SELECT count(*) FROM trigger_deliveries
                       WHERE trigger_id = $1
                         AND created_at > clock_timestamp() - interval '60 seconds'""",
                    row["id"],
                )
                or 0
            )
            decision, decision_reason = decide_ingest(
                secret_present=secret_ok,
                signature_ok=sig_ok,
                signature_error=sig_error,
                enabled=enabled,
                payload_size=size,
                max_payload_bytes=max_payload,
                duplicate=duplicate_row is not None,
                event_allowed=event_allowed,
                rate_count=rate_count,
                rate_limit=int(row["rate_limit_per_minute"]),
                require_approval=bool(row["require_approval"]),
            )
            if decision == "duplicate":
                existing = duplicate_row
                outcome, reason = decision, decision_reason
            elif decision in ("pending_approval", "queued"):
                delivery_uuid = uuid.uuid4()
                await conn.execute(
                    """
                    INSERT INTO trigger_deliveries
                        (id, trigger_id, delivery_key, event_type, body_sha256, status, summary)
                    VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
                    """,
                    delivery_uuid,
                    row["id"],
                    key,
                    str(event_type)[:MAX_EVENT_TYPE_CHARS],
                    body_sha,
                    decision,
                    json.dumps(summary),
                )
                for dedupe_key in keys:
                    await conn.execute(
                        """INSERT INTO trigger_dedupe (trigger_id, dedupe_key, delivery_id)
                           VALUES ($1, $2, $3) ON CONFLICT DO NOTHING""",
                        row["id"],
                        dedupe_key,
                        delivery_uuid,
                    )
                await _append_history(conn, delivery_uuid, "received", f"{kind} delivery verified")
                await _append_history(conn, delivery_uuid, decision, decision_reason)
                outcome, reason = decision, decision_reason
            else:
                outcome, reason = decision, decision_reason
        if outcome == "duplicate":
            duplicate_view = delivery_public(existing)
            _audit(
                "trigger.delivery_duplicate",
                trigger_id=str(row["id"]),
                delivery_id=duplicate_view["id"],
                event_type=event_type[:64],
            )
            return {
                "httpStatus": 200,
                "status": "duplicate",
                "duplicate": True,
                "reason": "delivery was already received",
                "delivery": duplicate_view,
                "triggerId": str(row["id"]),
            }
        if outcome not in ("pending_approval", "queued"):
            return self._delivery_rejection(outcome, reason, row, event_type, delivery_id, keys)
        # Record trigger.fire lifecycle hook (contained, never fails delivery).
        try:
            from machina.control_plane.hooks import emit_lifecycle_hook

            emit_lifecycle_hook(
                "trigger.fire",
                {
                    "triggerId": str(row["id"]),
                    "eventType": str(event_type)[:64],
                    "deliveryId": str(delivery_uuid),
                    "status": outcome,
                },
            )
        except Exception as error:
            record_failure("triggers.hook", error)
        if outcome == "queued":
            await self._start_delivery_turn(str(delivery_uuid), actor="auto")
        else:
            try:
                from machina.control_plane.push import push_service

                await push_service.enqueue(
                    "trigger_pending",
                    session_id=str(row["session_id"]) if row["session_id"] else None,
                    trigger_id=str(row["id"]),
                    status="pending_approval",
                )
            except Exception as error:
                record_failure("triggers.push_pending", error)
        fresh = await self.get_delivery(str(delivery_uuid))
        http_status = 202 if outcome == "queued" else 202
        _audit(
            "trigger.delivery_received",
            trigger_id=str(row["id"]),
            delivery_id=str(delivery_uuid),
            event_type=str(event_type)[:64],
            status=outcome,
        )
        return {
            "httpStatus": http_status,
            "status": outcome if fresh is None else str(fresh["status"]),
            "delivery": fresh,
            "triggerId": str(row["id"]),
        }

    def _delivery_rejection(
        self,
        outcome: str,
        reason: str,
        row: Any,
        event_type: str,
        delivery_id: str,
        keys: list[str],
    ) -> dict[str, Any]:
        mapping = {
            "reject_secret_missing": 503,
            "reject_signature": 401,
            "reject_disabled": 403,
            "reject_payload_too_large": 413,
            "reject_rate_limited": 429,
            "reject_unknown_event": 422,
        }
        http_status = mapping.get(outcome, 400)
        _audit(
            "trigger.delivery_rejected",
            trigger_id=str(row["id"]),
            outcome=outcome,
            event_type=str(event_type or "")[:64],
            delivery_id=str(delivery_id or "")[:64],
        )
        return {
            "httpStatus": http_status,
            "status": "rejected",
            "outcome": outcome,
            "reason": reason,
            "delivery": None,
            "triggerId": str(row["id"]),
        }

    async def _start_delivery_turn(self, delivery_id: str, *, actor: str = "") -> dict[str, Any]:
        """Map a queued/approved delivery to a durable detached turn (once)."""
        _require_db()
        from machina.control_plane import durable_turns

        uid = uuid.UUID(str(delivery_id))
        async with db.acquire() as conn, conn.transaction():
            delivery = await conn.fetchrow(
                "SELECT * FROM trigger_deliveries WHERE id = $1 FOR UPDATE", uid
            )
            if delivery is None:
                raise TriggerError(
                    "delivery not found", http_status=404, code="trigger.delivery_not_found"
                )
            status = str(delivery["status"])
            if status == "queued" and str(delivery["turn_id"] or ""):
                return delivery_public(delivery)
            if status in ("running", "completed"):
                return delivery_public(delivery)
            if status not in ("approved", "pending_approval", "queued"):
                raise TriggerError(
                    f"delivery is {status}; cannot queue a turn",
                    http_status=409,
                    code="trigger.invalid_state",
                )
            trigger = await conn.fetchrow(
                "SELECT * FROM event_triggers WHERE id = $1", delivery["trigger_id"]
            )
            if trigger is None:
                await conn.execute(
                    """UPDATE trigger_deliveries
                       SET status = 'failed', error = 'trigger deleted', updated_at = now(),
                           completed_at = now()
                       WHERE id = $1""",
                    uid,
                )
                await _append_history(conn, uid, "failed", "trigger deleted before queue")
                raise TriggerError(
                    "trigger no longer exists", http_status=409, code="trigger.deleted"
                )
            secret_ok, _secret = _secret_state(trigger)
            if not secret_ok:
                await conn.execute(
                    """UPDATE trigger_deliveries
                       SET status = 'rejected', error = 'verification secret unavailable; fail-closed',
                           updated_at = now(), completed_at = now()
                       WHERE id = $1""",
                    uid,
                )
                await _append_history(conn, uid, "rejected", "verification secret unavailable")
                _audit(
                    "trigger.delivery_rejected",
                    trigger_id=str(trigger["id"]),
                    delivery_id=str(uid),
                    outcome="reject_secret_missing",
                )
                raise TriggerError(
                    "verification secret is no longer configured or rotated; fail-closed",
                    http_status=409,
                    code="trigger.secret_missing",
                )
            if trigger["session_id"] is None:
                await conn.execute(
                    """UPDATE trigger_deliveries
                       SET status = 'failed', error = 'trigger has no target session',
                           updated_at = now(), completed_at = now()
                       WHERE id = $1""",
                    uid,
                )
                await _append_history(conn, uid, "failed", "trigger has no target session")
                raise TriggerError(
                    "trigger has no target session", http_status=409, code="trigger.no_session"
                )
            summary = delivery["summary"]
            if isinstance(summary, str):
                summary = json.loads(summary)
            if not isinstance(summary, dict):
                summary = {}
            prompt = render_prompt(
                str(trigger["prompt_template"] or ""),
                trigger={"id": str(trigger["id"]), "name": str(trigger["name"])},
                summary=summary,
            )
            if status == "pending_approval":
                await conn.execute(
                    """UPDATE trigger_deliveries
                       SET status = 'approved', approved_by = $2, approved_at = now(),
                           decided_at = now(), updated_at = now()
                       WHERE id = $1""",
                    uid,
                    str(actor or "auto")[:200],
                )
                await _append_history(
                    conn, uid, "approved", f"approved by {str(actor or 'auto')[:80]}"
                )
            target_session = trigger["session_id"]
            trigger_id = str(trigger["id"])
        # Submit outside the delivery lock; idempotency key makes this one turn.
        try:
            submitted = await durable_turns.submit_turn(
                target_session,
                prompt,
                principal=f"trigger:{trigger_id}",
                authority={"max_mode": "ask"},
                idempotency_key=f"trigger:{delivery_id}",
            )
        except Exception as error:
            reason = str(error)[:300]
            async with db.acquire() as conn, conn.transaction():
                await conn.execute(
                    """UPDATE trigger_deliveries
                       SET status = 'failed', error = $2, updated_at = now(), completed_at = now()
                       WHERE id = $1 AND status NOT IN ('completed', 'running')""",
                    uid,
                    reason,
                )
                await _append_history(conn, uid, "failed", f"turn enqueue failed: {reason}")
            raise TriggerError(
                f"could not enqueue trigger turn: {reason}",
                http_status=409,
                code="trigger.enqueue_failed",
            ) from None
        async with db.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE trigger_deliveries
                   SET status = 'queued', turn_id = $2, updated_at = now(), error = ''
                   WHERE id = $1""",
                uid,
                str(submitted.get("turnId") or ""),
            )
            await _append_history(
                conn,
                uid,
                "queued",
                f"durable turn {str(submitted.get('turnId') or '')[:32]} queued",
            )
        try:
            await durable_turns.start_background_runner()
        except Exception as error:
            record_failure("triggers.runner_start", error)
        fresh = await self.get_delivery(str(uid))
        _audit(
            "trigger.delivery_queued",
            trigger_id=trigger_id,
            delivery_id=str(uid),
            turn_id=str(submitted.get("turnId") or ""),
        )
        return fresh or {}

    async def approve(self, delivery_id: str, *, actor: str = "") -> dict[str, Any]:
        """Approve a pending delivery and map it into a durable turn."""
        _require_db()
        try:
            uid = uuid.UUID(str(delivery_id))
        except ValueError:
            raise TriggerError(
                "delivery not found", http_status=404, code="trigger.delivery_not_found"
            ) from None
        row = await db.fetchrow("SELECT * FROM trigger_deliveries WHERE id = $1", uid)
        if row is None:
            raise TriggerError(
                "delivery not found", http_status=404, code="trigger.delivery_not_found"
            )
        status = str(row["status"])
        if status == "queued" and str(row["turn_id"] or ""):
            # Idempotent re-approval of an already-queued delivery returns it
            # without creating a second turn.
            return await self.get_delivery(str(uid)) or delivery_public(row)
        if status != "pending_approval":
            raise TriggerError(
                f"delivery is {status}, not pending approval",
                http_status=409,
                code="trigger.invalid_state",
            )
        result = await self._start_delivery_turn(str(uid), actor=actor)
        _audit("trigger.delivery_approved", delivery_id=str(uid), actor=str(actor or "")[:200])
        return result

    async def reject(
        self, delivery_id: str, *, actor: str = "", reason: str = ""
    ) -> dict[str, Any]:
        _require_db()
        try:
            uid = uuid.UUID(str(delivery_id))
        except ValueError:
            raise TriggerError(
                "delivery not found", http_status=404, code="trigger.delivery_not_found"
            ) from None
        async with db.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM trigger_deliveries WHERE id = $1 FOR UPDATE", uid
            )
            if row is None:
                raise TriggerError(
                    "delivery not found", http_status=404, code="trigger.delivery_not_found"
                )
            if str(row["status"]) != "pending_approval":
                raise TriggerError(
                    f"delivery is {row['status']}, not pending approval",
                    http_status=409,
                    code="trigger.invalid_state",
                )
            await conn.execute(
                """UPDATE trigger_deliveries
                   SET status = 'rejected', error = $2, approved_by = $3, decided_at = now(),
                       updated_at = now(), completed_at = now()
                   WHERE id = $1""",
                uid,
                str(reason or "rejected by operator")[:300],
                str(actor or "")[:200],
            )
            await _append_history(
                conn, uid, "rejected", str(reason or "rejected by operator")[:200]
            )
        _audit("trigger.delivery_rejected", delivery_id=str(uid), actor=str(actor or "")[:200])
        fresh = await self.get_delivery(str(uid))
        return fresh or {}

    async def mark_delivery_for_turn(
        self, turn_id: str, status: str, *, detail: str = ""
    ) -> dict[str, Any] | None:
        """Update the delivery row bound to a durable turn (runner callback)."""
        if not db.connected or not turn_id:
            return None
        target = {
            "running": "running",
            "queued": "queued",
            "completed": "completed",
            "failed": "failed",
            "cancelled": "cancelled",
            "interrupted": "interrupted",
        }.get(status)
        if target is None:
            return None
        try:
            async with db.acquire() as conn, conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM trigger_deliveries WHERE turn_id = $1 ORDER BY created_at DESC LIMIT 1 FOR UPDATE",
                    str(turn_id)[:64],
                )
                if row is None:
                    return None
                current = str(row["status"])
                if current in TERMINAL_DELIVERY_STATUSES:
                    return delivery_public(row)
                if not can_transition(current, target):
                    return delivery_public(row)
                terminal = target in TERMINAL_DELIVERY_STATUSES
                await conn.execute(
                    """UPDATE trigger_deliveries
                        SET status = $2, updated_at = now(),
                            completed_at = CASE WHEN $3 THEN now() ELSE completed_at END,
                            error = CASE WHEN $2 = 'failed' THEN $4 ELSE error END
                        WHERE id = $1""",  # nosec B608 - fixed SQL fragment
                    row["id"],
                    target,
                    terminal,
                    str(detail or "")[:300],
                )
                await _append_history(conn, row["id"], target, str(detail or "")[:200])
                fresh = await conn.fetchrow(
                    "SELECT * FROM trigger_deliveries WHERE id = $1", row["id"]
                )
                return delivery_public(fresh) if fresh else None
        except Exception as error:
            record_failure("triggers.delivery_turn_status", error)
            return None

    async def get_delivery(self, delivery_id: str) -> dict[str, Any] | None:
        _require_db()
        try:
            uid = uuid.UUID(str(delivery_id))
        except ValueError:
            return None
        async with db.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM trigger_deliveries WHERE id = $1", uid)
            if row is None:
                return None
            history = await _history(conn, uid)
        return delivery_public(row, history)

    async def list_deliveries(self, trigger_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        _require_db()
        try:
            uid = uuid.UUID(str(trigger_id))
        except ValueError:
            return []
        rows = await db.fetch(
            """SELECT * FROM trigger_deliveries WHERE trigger_id = $1
               ORDER BY created_at DESC LIMIT $2""",
            uid,
            max(1, min(int(limit), 200)),
        )
        return [delivery_public(row) for row in rows]

    async def expire_stale_pending(self, *, max_age_hours: int = 24) -> int:
        """Expire unapproved deliveries so pending queues do not grow forever."""
        if not db.connected:
            return 0
        try:
            async with db.acquire() as conn, conn.transaction():
                rows = await conn.fetch(
                    """UPDATE trigger_deliveries
                       SET status = 'expired', decided_at = now(), completed_at = now(),
                           updated_at = now(), error = 'approval window expired'
                       WHERE status = 'pending_approval'
                         AND created_at < clock_timestamp() - ($1 * interval '1 hour')
                       RETURNING id""",
                    max(1, min(int(max_age_hours), 24 * 30)),
                )
                for row in rows:
                    await _append_history(conn, row["id"], "expired", "approval window expired")
                return len(rows)
        except Exception as error:
            record_failure("triggers.expire_pending", error)
            return 0


trigger_service = TriggerService()


def triggers_enabled() -> bool:
    try:
        return bool(config.get("event_triggers_enabled"))
    except Exception:
        return True
