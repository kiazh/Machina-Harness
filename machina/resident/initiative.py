"""Deterministic policy for when Maki may start a conversation.

A personal cycle or a completed commitment may produce a candidate. This
module decides whether that candidate is worth the operator's attention and
records the decision as a ``resident_events`` row. It never invents content:
the public constructors read a recorded artifact or worker message and verify
the evidence before returning a candidate. Pending approvals keep their
existing permission-card path instead of creating a second approval surface.

Outcomes are bounded and inspectable:

* ``share_now`` - meaningful and the operator is available.
* ``defer`` - meaningful, but quiet hours, focus, cooldown, or recent
  interruptions make now a poor time. The event is durable and becomes ready
  at ``not_before``.
* ``stay_silent`` - not meaningful, dismissed, or unsupported. No event is
  enqueued.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from machina.core.config import config
from machina.db.connection import db
from machina.observability.instrumentation import log_event

SCHEMA_VERSION = "maki.initiative.v1"
SOURCE = "initiative"
SHARE_NOW = "share_now"
DEFER = "defer"
STAY_SILENT = "stay_silent"

KINDS = frozenset(
    {"discovery", "finished_work", "question", "event", "approval", "commitment", "revisit"}
)
_URGENT_KINDS = frozenset({"approval", "question", "commitment"})
_KIND_BONUS = {
    "approval": 0.15,
    "commitment": 0.12,
    "finished_work": 0.10,
    "discovery": 0.08,
    "question": 0.05,
    "event": 0.03,
    "revisit": 0.08,
}

MIN_SCORE = 0.55
MAX_RECENT_INTERRUPTIONS = 3
INTERRUPTION_WINDOW = timedelta(hours=2)
INTERRUPTION_BACKOFF = timedelta(minutes=30)
COOLDOWN = timedelta(minutes=30)
PENDING_TTL = timedelta(hours=24)
DISMISSAL_MEMORY = timedelta(days=7)
CLAIM_TIMEOUT = timedelta(minutes=1)
MIN_DEFER_MINUTES = 5
MAX_DEFER_MINUTES = 720
SUMMARY_LIMIT = 180
REFERENCE_LIMIT = 200
EVIDENCE_LIMIT = 12
GROUNDED_PREFIXES = (
    "personal-run:",
    "commitment:",
    "approval:",
    "event:",
    "project:",
    "revisit:",
)
ARTIFACT_LIMIT = 4_096
ARTIFACT_FORMATS = frozenset({"txt", "md", "py", "js", "json", "html", "svg"})


@dataclass(frozen=True, slots=True)
class Candidate:
    """A bounded, grounded reason Maki might speak first."""

    kind: str
    summary: str
    novelty: float
    relevance: float
    urgency: float
    source: str
    evidence: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Situation:
    """Everything outside the candidate that affects interruption."""

    recent_interruptions: int = 0
    user_available: bool = True
    focus_active: bool = False
    quiet_hours: bool = False
    cooldown_until: datetime | None = None
    dismissed: bool = False
    resume_at: datetime | None = None
    pending_shared: bool = False
    #: Last time an initiative was actually shared (populated by
    #: ``load_situation`` so ``status`` does not need a second aggregate query).
    last_shared: datetime | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: str
    reason: str
    score: float
    candidate: Candidate
    defer_until: datetime | None = None

    def event_payload(self, *, now: datetime) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "decision": self.outcome,
            "reason": self.reason,
            "score": self.score,
            "kind": self.candidate.kind,
            "summary": self.candidate.summary,
            "reference": self.candidate.source,
            "evidence": dict(self.candidate.evidence),
            "novelty": self.candidate.novelty,
            "relevance": self.candidate.relevance,
            "urgency": self.candidate.urgency,
            "not_before": self.defer_until.isoformat() if self.defer_until else None,
            "created_at": now.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class Enqueued:
    decision: Decision
    event_id: str | None = None
    duplicate: bool = False


def _printable(text: str) -> bool:
    return all(ord(char) >= 32 and not 127 <= ord(char) <= 159 for char in text)


def _clip(value: Any, limit: int = SUMMARY_LIMIT) -> str:
    if not isinstance(value, str):
        return ""
    normalized = " ".join(value.split())
    normalized = "".join(
        " " if ord(char) < 32 or 127 <= ord(char) <= 159 else char for char in normalized
    )
    return " ".join(normalized.split())[:limit].rstrip()


def _required_text(name: str, value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    text = " ".join(value.split())
    if not text or len(text) > limit or not _printable(text):
        raise ValueError(f"{name} must be non-empty printable text up to {limit} characters")
    return text


def _unit(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be between 0 and 1")
    return round(number, 3)


def _evidence(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("a candidate needs recorded evidence")
    result: dict[str, str] = {}
    for key, item in value.items():
        if len(result) >= EVIDENCE_LIMIT:
            raise ValueError("candidate evidence is too large")
        label = _required_text("evidence key", key, 40)
        result[label] = _required_text("evidence value", str(item), 300)
    if not result:
        raise ValueError("a candidate needs recorded evidence")
    return result


def normalize_candidate(candidate: Candidate) -> Candidate:
    if not isinstance(candidate, Candidate):
        raise TypeError("candidate must be a Candidate")
    kind = candidate.kind.strip().casefold() if isinstance(candidate.kind, str) else ""
    return Candidate(
        kind=kind,
        summary=_required_text("summary", candidate.summary, SUMMARY_LIMIT),
        novelty=_unit("novelty", candidate.novelty),
        relevance=_unit("relevance", candidate.relevance),
        urgency=_unit("urgency", candidate.urgency),
        source=_required_text("source", candidate.source, REFERENCE_LIMIT),
        evidence=_evidence(candidate.evidence),
    )


def score_candidate(candidate: Candidate) -> float:
    """Expose the weighted score so a decision can be inspected and tested."""
    normalized = normalize_candidate(candidate)
    if normalized.kind not in KINDS:
        return 0.0
    base = 0.45 * normalized.novelty + 0.35 * normalized.relevance + 0.20 * normalized.urgency
    return round(min(1.0, base + _KIND_BONUS[normalized.kind]), 3)


def _aware(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError(f"{name} must include a timezone")
    return value


def _resume(situation: Situation, now: datetime) -> datetime:
    if situation.quiet_hours or situation.focus_active or not situation.user_available:
        return _aware(situation.resume_at, "resume_at") or now + INTERRUPTION_BACKOFF
    if situation.cooldown_until is not None:
        return _aware(situation.cooldown_until, "cooldown_until") or now + INTERRUPTION_BACKOFF
    return now + INTERRUPTION_BACKOFF


def decide(candidate: Candidate, *, now: datetime, situation: Situation | None = None) -> Decision:
    """Return one deterministic outcome for a candidate and situation."""
    if now.tzinfo is None:
        raise ValueError("now must include a timezone")
    situation = situation or Situation()
    normalized = normalize_candidate(candidate)
    if normalized.kind not in KINDS:
        return Decision(STAY_SILENT, "unsupported initiative kind", 0.0, normalized)

    score = score_candidate(normalized)
    urgent = normalized.urgency >= 0.9 and normalized.kind in _URGENT_KINDS
    if situation.dismissed:
        return Decision(STAY_SILENT, "dismissed by operator", score, normalized)
    if score < MIN_SCORE and not urgent:
        return Decision(STAY_SILENT, "not meaningful enough to interrupt", score, normalized)

    recent = max(0, int(situation.recent_interruptions))
    if situation.quiet_hours:
        return Decision(DEFER, "quiet hours", score, normalized, _resume(situation, now))
    if situation.focus_active:
        return Decision(DEFER, "operator focus", score, normalized, _resume(situation, now))
    if not situation.user_available:
        return Decision(DEFER, "operator unavailable", score, normalized, _resume(situation, now))
    cooldown = _aware(situation.cooldown_until, "cooldown_until")
    if cooldown is not None and cooldown > now:
        return Decision(DEFER, "recent interruption cooldown", score, normalized, cooldown)
    if recent >= MAX_RECENT_INTERRUPTIONS:
        return Decision(
            DEFER,
            "too many recent interruptions",
            score,
            normalized,
            now + INTERRUPTION_BACKOFF,
        )
    return Decision(SHARE_NOW, "meaningful and available", score, normalized)


def within_quiet_hours(hour: int, start: int, end: int) -> bool:
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _config_int(key: str, default: int) -> int:
    try:
        value = int(config.get(key))
    except (TypeError, ValueError):
        return default
    return value if 0 <= value <= 23 else default


def quiet_window(now: datetime) -> tuple[bool, datetime | None]:
    """Return whether quiet hours are active and when they next end."""
    if now.tzinfo is None:
        raise ValueError("now must include a timezone")
    try:
        enabled = config.get("maki_quiet_hours_enabled")
    except Exception:
        enabled = True
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("0", "false", "no", "off")
    enabled = True if enabled is None else bool(enabled)
    start = _config_int("maki_quiet_start_hour", 22)
    end = _config_int("maki_quiet_end_hour", 8)
    local = now.astimezone()
    if not enabled or not within_quiet_hours(local.hour, start, end):
        return False, None
    end_local = local.replace(hour=end, minute=0, second=0, microsecond=0)
    if start < end:
        if local.hour >= end:  # pragma: no cover - guarded by within_quiet_hours
            end_local += timedelta(days=1)
    elif local.hour >= start:
        end_local += timedelta(days=1)
    return True, end_local.astimezone(UTC)


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _database(database: Any | None) -> Any:
    return database if database is not None else db


async def load_situation(
    database: Any | None = None,
    *,
    now: datetime,
    reference: str = "",
    quiet_hours: bool | None = None,
    resume_at: datetime | None = None,
    user_available: bool = True,
    focus_active: bool = False,
) -> Situation:
    """Read recent interruption history and the operator's quiet window."""
    target = _database(database)
    recent = 0
    cooldown_until: datetime | None = None
    dismissed = False
    pending_shared = False
    last_shared: datetime | None = None
    if getattr(target, "connected", False):
        row = await target.fetchrow(
            """
            SELECT count(*) FILTER (WHERE COALESCE(claimed_at, finished_at) > $1) AS recent,
                   max(COALESCE(claimed_at, finished_at)) AS last_shared,
                   count(*) FILTER (
                       WHERE status='claimed' AND claimed_at > $3
                         AND COALESCE(jsonb_typeof(payload->'delivered_at'), 'null')='string'
                   ) AS pending_shared
            FROM resident_events
            WHERE source=$2 AND status IN ('claimed', 'done')
            """,
            now - INTERRUPTION_WINDOW,
            SOURCE,
            now - PENDING_TTL,
        )
        if row is not None:
            recent = int(row["recent"] or 0)
            pending_shared = int(row["pending_shared"] or 0) > 0
            last_shared = row["last_shared"]
            if last_shared is not None and last_shared + COOLDOWN > now:
                cooldown_until = last_shared + COOLDOWN
        if reference:
            dismissed = bool(
                await target.fetchval(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM resident_events
                        WHERE source=$1 AND status='dropped'
                          AND payload->>'reference'=$2 AND finished_at > $3
                    )
                    """,
                    SOURCE,
                    reference,
                    now - DISMISSAL_MEMORY,
                )
            )
    if quiet_hours is None:
        quiet_hours, quiet_until = quiet_window(now)
        resume_at = resume_at or quiet_until
    return Situation(
        recent_interruptions=recent,
        user_available=bool(user_available),
        focus_active=bool(focus_active),
        quiet_hours=bool(quiet_hours),
        cooldown_until=cooldown_until,
        dismissed=dismissed,
        resume_at=resume_at,
        pending_shared=pending_shared,
        last_shared=last_shared,
    )


async def enqueue(
    candidate: Candidate,
    *,
    database: Any | None = None,
    now: datetime | None = None,
    situation: Situation | None = None,
) -> Enqueued:
    """Decide and durably record one candidate.

    ``share_now`` and ``defer`` insert one ``resident_events`` row. A silent
    decision is inspectable from its returned reason but writes no event.
    Repeating the same recorded reference is idempotent.
    """
    normalized = normalize_candidate(candidate)
    if not any(normalized.source.startswith(prefix) for prefix in GROUNDED_PREFIXES):
        raise ValueError(
            "candidate source must name a recorded artifact, message, approval, project, or event"
        )
    now = now or datetime.now(UTC)
    target = _database(database)
    if situation is None:
        situation = await load_situation(target, now=now, reference=normalized.source)
    decision = decide(normalized, now=now, situation=situation)
    if decision.outcome == STAY_SILENT:
        log_event(
            "resident.initiative.silent",
            level="debug",
            kind=normalized.kind,
            score=decision.score,
            reason=decision.reason,
        )
        return Enqueued(decision)
    if not getattr(target, "connected", False):
        return Enqueued(decision)

    payload = json.dumps(decision.event_payload(now=now))
    priority = min(100, int(round(decision.score * 100)) + (10 if normalized.urgency >= 0.9 else 0))
    event_id = await target.fetchval(
        """
        INSERT INTO resident_events (source, kind, payload, priority, status)
        SELECT $1, $2, $3::jsonb, $4, 'queued'
        WHERE NOT EXISTS (
            SELECT 1 FROM resident_events
            WHERE source=$1 AND payload->>'schema'=$5 AND payload->>'reference'=$6
        )
        RETURNING id::text
        """,
        SOURCE,
        normalized.kind,
        payload,
        priority,
        SCHEMA_VERSION,
        normalized.source,
    )
    duplicate = event_id is None
    if duplicate:
        event_id = await target.fetchval(
            """
            SELECT id::text FROM resident_events
            WHERE source=$1 AND payload->>'schema'=$2 AND payload->>'reference'=$3
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            SOURCE,
            SCHEMA_VERSION,
            normalized.source,
        )
    log_event(
        "resident.initiative.decided",
        kind=normalized.kind,
        outcome=decision.outcome,
        score=decision.score,
        duplicate=duplicate,
    )
    return Enqueued(decision, event_id=event_id, duplicate=duplicate)


def _view(row: Any, *, now: datetime) -> dict[str, Any] | None:
    payload = _payload(row["payload"])
    if payload.get("schema") != SCHEMA_VERSION:
        return None
    decision = payload.get("decision")
    if decision not in (SHARE_NOW, DEFER):
        return None
    created_at = row["created_at"]
    if created_at is None or created_at < now - PENDING_TTL:
        return None
    not_before = _parse_time(payload.get("not_before"))
    delivered_at = _parse_time(payload.get("delivered_at"))
    stored = str(row.get("status") or "queued")
    if stored == "claimed":
        if delivered_at is None:
            return None
        state = "shared"
    elif not_before is not None and not_before > now:
        state = "deferred"
    else:
        state = "ready"
    claimed_at = delivered_at or row.get("claimed_at")
    return {
        "id": row["id"],
        "noticeKey": f"initiative:{row['id']}",
        "kind": str(payload.get("kind") or row["kind"]),
        "summary": str(payload.get("summary") or "")[:SUMMARY_LIMIT],
        "reference": str(payload.get("reference") or "")[:REFERENCE_LIMIT],
        "evidence": payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {},
        "score": payload.get("score"),
        "reason": str(payload.get("reason") or ""),
        "decision": decision,
        "state": state,
        "status": stored,
        "createdAt": created_at.isoformat(),
        "notBefore": not_before.isoformat() if not_before else None,
        "deliveredAt": (claimed_at.isoformat() if isinstance(claimed_at, datetime) else None),
        "expiresAt": (created_at + PENDING_TTL).isoformat(),
    }


def _attention(
    items: list[dict[str, Any]], *, now: datetime, situation: Situation
) -> list[dict[str, Any]]:
    """Reflect the server's current interruption decision in each item state."""
    blocked_until = None
    reason = ""
    if situation.quiet_hours:
        blocked_until = situation.resume_at
        reason = "quiet hours"
    elif situation.cooldown_until is not None and situation.cooldown_until > now:
        blocked_until = situation.cooldown_until
        reason = "recent interruption cooldown"
    elif situation.recent_interruptions >= MAX_RECENT_INTERRUPTIONS:
        blocked_until = now + INTERRUPTION_BACKOFF
        reason = "too many recent interruptions"
    for item in items:
        if item["state"] not in ("ready", "deferred"):
            continue
        current = _parse_time(item.get("notBefore"))
        boundary = max(
            (value for value in (current, blocked_until) if value is not None),
            default=None,
        )
        if situation.pending_shared:
            item["state"] = "deferred"
            item["reason"] = "waiting for the current shared item"
            item["notBefore"] = boundary.isoformat() if boundary else None
        elif boundary is not None:
            if blocked_until is not None and (current is None or blocked_until > current):
                item["reason"] = reason
            item["state"] = "deferred"
            item["notBefore"] = boundary.isoformat()
    return items


async def _pending_items(target: Any, *, now: datetime, limit: int) -> list[dict[str, Any]]:
    rows = await target.fetch(
        """
        SELECT id::text AS id, kind, payload, status, created_at, claimed_at
        FROM resident_events
        WHERE source=$1 AND status IN ('queued', 'claimed')
        ORDER BY created_at DESC, id DESC LIMIT $2
        """,
        SOURCE,
        max(1, min(limit, 20)),
    )
    return [item for item in (_view(row, now=now) for row in rows) if item is not None]


async def pending(
    *, database: Any | None = None, now: datetime | None = None, limit: int = 8
) -> list[dict[str, Any]]:
    """Return durable initiative items, newest first, for status surfaces."""
    target = _database(database)
    now = now or datetime.now(UTC)
    if not getattr(target, "connected", False):
        return []
    items = await _pending_items(target, now=now, limit=limit)
    if not items:
        return items
    situation = await load_situation(target, now=now)
    return _attention(items, now=now, situation=situation)


async def status(*, database: Any | None = None, now: datetime | None = None) -> dict[str, Any]:
    target = _database(database)
    now = now or datetime.now(UTC)
    last_shared = None
    items: list[dict[str, Any]] = []
    if getattr(target, "connected", False):
        items = await _pending_items(target, now=now, limit=8)
        if items:
            # One combined read supplies interruption state, cooldown, and
            # ``last_shared``; the previous code issued a third aggregate query.
            situation = await load_situation(target, now=now)
            items = _attention(items, now=now, situation=situation)
            last_shared = situation.last_shared
        else:
            last_shared = await target.fetchval(
                "SELECT max(COALESCE(claimed_at, finished_at)) FROM resident_events "
                "WHERE source=$1 AND status IN ('claimed', 'done')",
                SOURCE,
            )
    cooldown_until = last_shared + COOLDOWN if last_shared is not None else None
    boundaries = [_parse_time(item.get("notBefore")) for item in items]
    boundaries = [value for value in boundaries if value is not None and value > now]
    quiet, quiet_until = quiet_window(now)
    return {
        "pending": items,
        "pendingCount": len(items),
        "readyCount": sum(item["state"] == "ready" for item in items),
        "deferredCount": sum(item["state"] == "deferred" for item in items),
        "sharedCount": sum(item["state"] == "shared" for item in items),
        "nextReadyAt": min(boundaries).isoformat() if boundaries else None,
        "quietHours": quiet,
        "quietUntil": quiet_until.isoformat() if quiet_until else None,
        "lastSharedAt": last_shared.isoformat() if last_shared else None,
        "cooldownUntil": (
            cooldown_until.isoformat() if cooldown_until and cooldown_until > now else None
        ),
        "policy": {
            "minScore": MIN_SCORE,
            "cooldownSeconds": int(COOLDOWN.total_seconds()),
            "pendingTtlSeconds": int(PENDING_TTL.total_seconds()),
            "deferMinutes": [MIN_DEFER_MINUTES, MAX_DEFER_MINUTES],
            "claimTimeoutSeconds": int(CLAIM_TIMEOUT.total_seconds()),
        },
    }


async def next_ready(
    *, database: Any | None = None, now: datetime | None = None
) -> dict[str, Any] | None:
    """Return the next item the server is willing to deliver right now."""
    target = _database(database)
    now = now or datetime.now(UTC)
    if not getattr(target, "connected", False):
        return None
    quiet, _ = quiet_window(now)
    if quiet:
        return None
    situation = await load_situation(target, now=now, quiet_hours=False)
    if situation.pending_shared:
        return None
    if situation.cooldown_until is not None and situation.cooldown_until > now:
        return None
    if situation.recent_interruptions >= MAX_RECENT_INTERRUPTIONS:
        return None
    rows = await target.fetch(
        """
        SELECT id::text AS id, kind, payload, status, created_at, claimed_at
        FROM resident_events
        WHERE source=$1 AND status='queued' AND payload->>'schema'=$2
          AND created_at > $3
          AND (payload->>'decision'='share_now'
               OR (payload->>'decision'='defer'
                   AND jsonb_typeof(payload->'not_before')='string'))
          AND (jsonb_typeof(payload->'not_before')<>'string'
               OR (payload->>'not_before')::timestamptz <= $4)
        ORDER BY priority DESC, created_at ASC LIMIT 5
        """,
        SOURCE,
        SCHEMA_VERSION,
        now - PENDING_TTL,
        now,
    )
    for row in rows:
        item = _view(row, now=now)
        if item is not None:
            return item
    return None


async def deliver_ready(
    *,
    deliver: Callable[[dict[str, Any]], Any],
    database: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Claim and deliver at most one ready initiative through ``deliver``.

    The item stays ``claimed`` until the operator shares, dismisses, or defers
    it, so the card remains resolvable across a client reconnect. A crash
    between claim and delivery releases the claim after ``CLAIM_TIMEOUT``.
    """
    if not callable(deliver):
        raise ValueError("deliver must be callable")
    target = _database(database)
    now = now or datetime.now(UTC)
    if not getattr(target, "connected", False):
        return None
    await target.execute(
        """
        UPDATE resident_events SET status='queued', claimed_at=NULL
        WHERE source=$1 AND status='claimed' AND claimed_at <= $2
          AND COALESCE(jsonb_typeof(payload->'delivered_at'), 'null')<>'string'
        """,
        SOURCE,
        now - CLAIM_TIMEOUT,
    )
    item = await next_ready(database=target, now=now)
    if item is None:
        return None
    try:
        identifier = uuid.UUID(item["id"])
    except (TypeError, ValueError):  # pragma: no cover - view produced by this module
        return None
    claimed = await target.fetchval(
        """
        UPDATE resident_events SET status='claimed', claimed_at=$2
        WHERE id=$1 AND source=$3 AND status='queued'
          AND (jsonb_typeof(payload->'not_before')<>'string'
               OR (payload->>'not_before')::timestamptz <= $4)
        RETURNING id::text
        """,
        identifier,
        now,
        SOURCE,
        now,
    )
    if claimed is None:
        return None
    try:
        result = deliver(item)
        if inspect.isawaitable(result):
            result = await result
    except Exception as error:
        await target.execute(
            """
            UPDATE resident_events SET status='queued', claimed_at=NULL
            WHERE id=$1 AND source=$2 AND status='claimed'
            """,
            identifier,
            SOURCE,
        )
        log_event(
            "resident.initiative.delivery_failed",
            level="warning",
            error=type(error).__name__,
        )
        return None
    if not result:
        await target.execute(
            """
            UPDATE resident_events SET status='queued', claimed_at=NULL
            WHERE id=$1 AND source=$2 AND status='claimed'
            """,
            identifier,
            SOURCE,
        )
        return None
    await target.execute(
        """
        UPDATE resident_events
        SET payload=jsonb_set(payload, '{delivered_at}', to_jsonb($2::text))
        WHERE id=$1 AND source=$3 AND status='claimed'
        """,
        identifier,
        now.isoformat(),
        SOURCE,
    )
    item.update(state="shared", status="claimed", deliveredAt=now.isoformat())
    log_event("resident.initiative.delivered", kind=item["kind"], score=item.get("score"))
    return item


async def resolve(
    event_id: str,
    status_value: str,
    *,
    defer_minutes: int = 60,
    database: Any | None = None,
) -> bool:
    """Share, dismiss, or defer one initiative item durably."""
    if status_value in ("share", "shared"):
        stored = "done"
    elif status_value in ("dismiss", "dismissed"):
        stored = "dropped"
    elif status_value in ("defer", "deferred"):
        stored = "queued"
    else:
        raise ValueError("status must be share|dismiss|defer")
    try:
        identifier = uuid.UUID(str(event_id))
    except (TypeError, ValueError):
        raise ValueError("initiative item must be a UUID") from None
    target = _database(database)
    if not getattr(target, "connected", False):
        return False
    if stored == "queued":
        if (
            type(defer_minutes) is not int
            or not MIN_DEFER_MINUTES <= defer_minutes <= MAX_DEFER_MINUTES
        ):
            raise ValueError(f"defer_minutes must be {MIN_DEFER_MINUTES}..{MAX_DEFER_MINUTES}")
        current = await target.fetchval("SELECT now()")
        not_before = current + timedelta(minutes=defer_minutes)
        result = await target.execute(
            """
            UPDATE resident_events
            SET status='queued', claimed_at=NULL, finished_at=NULL,
                payload=jsonb_set(payload - 'delivered_at', '{not_before}',
                                 to_jsonb($2::text))
            WHERE id=$1 AND source=$3 AND status IN ('queued', 'claimed')
            """,
            identifier,
            not_before.isoformat(),
            SOURCE,
        )
        return result.endswith(" 1")
    result = await target.execute(
        """
        UPDATE resident_events SET status=$2, finished_at=now()
        WHERE id=$1 AND source=$3 AND status IN ('queued', 'claimed')
        """,
        identifier,
        stored,
        SOURCE,
    )
    return result.endswith(" 1")


async def mark_shared(event_id: str, *, database: Any | None = None) -> bool:
    return await resolve(event_id, "shared", database=database)


async def dismiss(event_id: str, *, database: Any | None = None) -> bool:
    return await resolve(event_id, "dismissed", database=database)


async def defer(event_id: str, *, minutes: int = 60, database: Any | None = None) -> bool:
    return await resolve(event_id, "deferred", defer_minutes=minutes, database=database)


def _artifact_name(name: Any, run_id: uuid.UUID) -> bool:
    if not isinstance(name, str):
        return False
    stem, _, suffix = name.rpartition(".")
    return suffix in ARTIFACT_FORMATS and stem == str(run_id)


def _verified_artifact(root: str | Path, name: Any, revision: Any, run_id: uuid.UUID) -> bool:
    if not _artifact_name(name, run_id) or not isinstance(revision, str):
        return False
    from machina.resident import platform_support

    path = Path(root) / str(name)
    try:
        if (
            platform_support.is_link_like(path)
            or not path.is_file()
            or path.stat().st_size > ARTIFACT_LIMIT
        ):
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == revision
    except OSError:
        return False


def _personal_summary(kind: str, row: Mapping[str, Any]) -> str:
    title = _clip(row.get("title")) or "an untitled project"
    detail = _clip(row.get("reflection")) or _clip(row.get("observation"))
    if kind == "finished_work":
        return f"Finished {title}: {detail}" if detail else f"Finished {title}."
    if kind == "revisit":
        return f"Returned to {title}: {detail}" if detail else f"Returned to {title}."
    if kind == "question":
        return f"An open question from {title}: {_clip(row.get('next_question'))}"
    return f"A new note in {title}: {detail}" if detail else f"Saved a new note in {title}."


async def record_personal_work(
    run_id: str | uuid.UUID,
    *,
    action: str,
    artifact_root: str | Path,
    database: Any | None = None,
    now: datetime | None = None,
) -> Enqueued | None:
    """Create one grounded initiative from a completed personal run."""
    if action not in {"start", "continue", "finish"}:
        return None
    try:
        identifier = uuid.UUID(str(run_id))
    except (TypeError, ValueError):
        return None
    target = _database(database)
    if not getattr(target, "connected", False):
        return None
    row = await target.fetchrow(
        """
        SELECT r.id::text AS run_id, r.artifact, r.revision, r.observation, r.reflection,
               r.finished_at, p.id::text AS project_id, p.title, p.next_question,
               previous.finished_at AS previous_finished_at
        FROM resident_life_runs r
        JOIN resident_life_projects p ON p.id=r.project_id
        LEFT JOIN LATERAL (
            SELECT prev.finished_at FROM resident_life_runs prev
            WHERE prev.project_id=p.id AND prev.status='completed' AND prev.id<>r.id
              AND prev.finished_at IS NOT NULL AND prev.finished_at < r.finished_at
            ORDER BY prev.finished_at DESC LIMIT 1
        ) previous ON TRUE
        WHERE r.id=$1 AND r.status='completed'
        """,
        identifier,
    )
    if row is None or not row["artifact"]:
        return None
    if not await asyncio.to_thread(
        _verified_artifact, artifact_root, row["artifact"], row["revision"], identifier
    ):
        log_event(
            "resident.initiative.unverified_artifact",
            level="warning",
            run_id=identifier,
        )
        return None

    previous = row["previous_finished_at"]
    gap = (
        row["finished_at"] - previous
        if previous is not None and row["finished_at"] is not None
        else None
    )
    if action == "finish":
        kind = "finished_work"
        scores = (0.55, 0.8, 0.4)
    elif action == "continue" and gap is not None and gap >= timedelta(hours=20):
        kind = "revisit"
        scores = (0.5, 0.7, 0.35)
    elif _clip(row["next_question"]):
        kind = "question"
        scores = (0.5, 0.7, 0.5)
    else:
        kind = "discovery"
        scores = (0.6, 0.55, 0.3)
    candidate = Candidate(
        kind=kind,
        summary=_personal_summary(kind, row),
        novelty=scores[0],
        relevance=scores[1],
        urgency=scores[2],
        source=f"personal-run:{row['run_id']}",
        evidence={
            "runId": row["run_id"],
            "projectId": row["project_id"] or "",
            "artifact": str(row["artifact"]),
            "revision": str(row["revision"] or ""),
        },
    )
    return await enqueue(
        candidate,
        database=target,
        now=now or row["finished_at"] or datetime.now(UTC),
    )


async def record_commitment(
    goal: Mapping[str, Any],
    *,
    parent_session_id: str | uuid.UUID,
    worker_id: str | uuid.UUID | None,
    status_value: str,
    database: Any | None = None,
    now: datetime | None = None,
) -> Enqueued | None:
    """Create one grounded initiative after a commitment worker succeeds."""
    if status_value not in {"complete", "completed"} or worker_id is None:
        return None
    try:
        goal_id = uuid.UUID(str(goal.get("id")))
        parent_id = uuid.UUID(str(parent_session_id))
        worker = uuid.UUID(str(worker_id))
    except (TypeError, ValueError):
        return None
    target = _database(database)
    if not getattr(target, "connected", False):
        return None
    row = await target.fetchrow(
        """
        SELECT m.id::text AS message_id, m.response, g.title
        FROM agent_messages m
        JOIN sessions s ON s.id=m.child_session_id
        JOIN resident_goals g ON g.id=$3
        WHERE m.child_session_id=$1 AND m.session_id=$2
          AND s.parent_session_id=$2 AND NOT s.is_fork AND m.status='complete'
        ORDER BY m.created_at DESC, m.id DESC LIMIT 1
        """,
        worker,
        parent_id,
        goal_id,
    )
    if row is None or not _clip(row["response"]):
        return None
    detail = _clip(row["response"])
    candidate = Candidate(
        kind="commitment",
        summary=f"Finished \u201c{_clip(row['title'])}\u201d: {detail}",
        novelty=0.45,
        relevance=0.95,
        urgency=0.5,
        source=f"commitment:{goal_id}:{worker}",
        evidence={
            "goalId": str(goal_id),
            "workerSessionId": str(worker),
            "messageId": row["message_id"],
        },
    )
    return await enqueue(candidate, database=target, now=now)
