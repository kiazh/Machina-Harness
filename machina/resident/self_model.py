"""Durable self-model and intrinsic motivation for Maki's personal activity.

The self-model is deliberately small and inspectable. It holds who Maki is
(identity and traits), what it has actually become interested in, the opinions
it has formed, open intentions and questions, observable behavioral patterns,
and a reflection cadence.

Personal cycles read a bounded projection of this model and record bounded
changes only after a real outcome: a saved artifact or a real rest. Identity and
traits are operator-owned; a model response may at most propose an opinion, an
interest branch, or one intention, and every proposal is clamped and recorded
with evidence. Nothing here grants authority.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from machina.db.connection import db

DEFAULT_PROFILE_KEY = "default"

# The conversation block is injected into the resident system prompt. Keep it
# small enough that personal projects, memory, and worker questions still fit.
SELF_CONTEXT_MAX_CHARS = 1_200
PROMPT_SELF_MAX_CHARS = 760

MAX_INTERESTS = 10
MAX_OPINIONS = 10
MAX_INTENTIONS = 8
MAX_QUESTIONS = 12
MAX_PATTERNS = 10
VOICE_MAX_CHARS = 600
DECAY_HALF_LIFE_DAYS = 14
PRUNE_BELOW = 0.05

ACTIONS = frozenset({"start", "continue", "finish", "abandon"})
CANDIDATE_KINDS = frozenset({"continue", "start", "reflect", "share", "rest"})
DIMENSIONS = (
    "curiosity",
    "creativity",
    "competence",
    "continuity",
    "discovery",
    "reflection",
    "social_initiative",
    "rest",
)
TRAIT_NAMES = DIMENSIONS

DEFAULT_IDENTITY: dict[str, Any] = {
    "name": "Maki",
    "role": "persistent digital companion",
    "values": ["curiosity", "care", "candor"],
}
DEFAULT_TRAITS: dict[str, float] = {
    "curiosity": 0.65,
    "creativity": 0.55,
    "competence": 0.55,
    "continuity": 0.60,
    "discovery": 0.55,
    "reflection": 0.50,
    "social_initiative": 0.45,
    "rest": 0.45,
}
DEFAULT_REFLECTION: dict[str, Any] = {
    "completedCycles": 0,
    "restCycles": 0,
    "failedCycles": 0,
    "startedProjects": 0,
    "continuedProjects": 0,
    "finishedProjects": 0,
    "abandonedProjects": 0,
    "cyclesSinceRest": 0,
    "cyclesSinceReflection": 0,
    "reflectionNotes": 0,
    "interestProjection": False,
    "lastReflectedAt": None,
    "lastActivityAt": None,
    "lastRestAt": None,
    "nextReflectionAt": None,
    "lastSummary": "",
    "lastInsights": [],
    "lastReflectionRunIds": [],
}

_INTEREST_DELTAS = {"start": 0.06, "continue": 0.05, "finish": 0.09, "abandon": -0.08}
_COUNTER_FOR_ACTION = {
    "start": "startedProjects",
    "continue": "continuedProjects",
    "finish": "finishedProjects",
    "abandon": "abandonedProjects",
}
_REFLECTION_INTERVAL = timedelta(days=3)


@dataclass(slots=True)
class SelfModel:
    profile_key: str = DEFAULT_PROFILE_KEY
    identity: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_IDENTITY))
    traits: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_TRAITS))
    interests: list[dict[str, Any]] = field(default_factory=list)
    opinions: list[dict[str, Any]] = field(default_factory=list)
    intentions: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    patterns: list[dict[str, Any]] = field(default_factory=list)
    reflection: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_REFLECTION))
    voice: str = ""
    version: int = 0
    provenance: dict[str, Any] = field(default_factory=dict)
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        self.identity = _normalize_identity(self.identity)
        self.traits = _normalize_traits(self.traits)
        self.reflection = _normalize_reflection(self.reflection)
        self.voice = _note(self.voice, VOICE_MAX_CHARS)
        self.interests = [dict(item) for item in self.interests if isinstance(item, dict)][
            :MAX_INTERESTS
        ]
        self.opinions = [dict(item) for item in self.opinions if isinstance(item, dict)][
            :MAX_OPINIONS
        ]
        self.intentions = [dict(item) for item in self.intentions if isinstance(item, dict)][
            :MAX_INTENTIONS
        ]
        self.questions = [dict(item) for item in self.questions if isinstance(item, dict)][
            :MAX_QUESTIONS
        ]
        self.patterns = [dict(item) for item in self.patterns if isinstance(item, dict)][
            :MAX_PATTERNS
        ]


@dataclass(frozen=True, slots=True)
class Motivation:
    curiosity: float
    creativity: float
    competence: float
    continuity: float
    discovery: float
    reflection: float
    social_initiative: float
    rest: float

    def as_dict(self) -> dict[str, float]:
        return {name: round(float(getattr(self, name)), 3) for name in DIMENSIONS}


@dataclass(frozen=True, slots=True)
class Candidate:
    kind: str
    key: str
    title: str
    interest: str
    score: float
    rationale: str = ""

    @property
    def action(self) -> str:
        """The executable personal-cycle action that satisfies this drive."""
        if self.kind in {"reflect", "share"}:
            return "start"
        return self.kind if self.kind in ACTIONS | {"rest"} else "start"

    def as_dict(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "kind": self.kind,
            "action": self.action,
            "title": self.title[:80],
            "interest": self.interest[:80],
            "score": round(self.score, 3),
        }
        if self.key:
            item["key"] = self.key[:80]
            if self.kind == "continue":
                item["project"] = self.key[:80]
        if self.rationale:
            item["rationale"] = self.rationale[:120]
        return item


def _now() -> datetime:
    return datetime.now(UTC)


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _note(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if not text or not text.isprintable():
        return ""
    return text[:limit].rstrip()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, dict):
        return dict(value) if isinstance(value, dict) else dict(default)
    if isinstance(default, list):
        return (
            [dict(item) for item in value if isinstance(item, dict)]
            if isinstance(value, list)
            else []
        )
    return value


def _normalize_identity(raw: Any) -> dict[str, Any]:
    identity = dict(DEFAULT_IDENTITY)
    if isinstance(raw, dict):
        for key in ("name", "role"):
            text = _note(raw.get(key), 80 if key == "name" else 160)
            if text:
                identity[key] = text
        values = raw.get("values")
        if isinstance(values, list):
            identity["values"] = [text for item in values[:5] if (text := _note(item, 80))]
    return identity


def _normalize_traits(raw: Any) -> dict[str, float]:
    traits = dict(DEFAULT_TRAITS)
    if isinstance(raw, dict):
        for name in TRAIT_NAMES:
            if name in raw:
                try:
                    traits[name] = _clamp(float(raw[name]))
                except (TypeError, ValueError):
                    continue
    return traits


def _normalize_reflection(raw: Any) -> dict[str, Any]:
    reflection = dict(DEFAULT_REFLECTION)
    if isinstance(raw, dict):
        for key in DEFAULT_REFLECTION:
            if key not in raw:
                continue
            value = raw[key]
            if key in {
                "lastReflectedAt",
                "lastActivityAt",
                "lastRestAt",
                "nextReflectionAt",
            }:
                reflection[key] = _iso(_parse_time(value))
            elif key == "lastSummary":
                reflection[key] = _note(value, 240)
            elif key == "lastInsights":
                reflection[key] = (
                    [text for item in list(value)[:3] if (text := _note(item, 160))]
                    if isinstance(value, list)
                    else []
                )
            elif key == "lastReflectionRunIds":
                reflection[key] = (
                    [text for item in list(value)[:6] if (text := _note(item, 64))]
                    if isinstance(value, list)
                    else []
                )
            elif key == "interestProjection":
                reflection[key] = bool(value)
            else:
                try:
                    reflection[key] = max(0, int(value))
                except (TypeError, ValueError):
                    continue
    return reflection


def _from_row(row: Any, profile_key: str) -> SelfModel:
    if row is None:
        return SelfModel(profile_key=profile_key)
    return SelfModel(
        profile_key=profile_key,
        identity=_normalize_identity(_json_value(row["identity"], {})),
        traits=_normalize_traits(_json_value(row["traits"], {})),
        interests=_json_value(row["interests"], [])[:MAX_INTERESTS],
        opinions=_json_value(row["opinions"], [])[:MAX_OPINIONS],
        intentions=_json_value(row["intentions"], [])[:MAX_INTENTIONS],
        questions=_json_value(row["questions"], [])[:MAX_QUESTIONS],
        patterns=_json_value(row["patterns"], [])[:MAX_PATTERNS],
        reflection=_normalize_reflection(_json_value(row["reflection"], {})),
        voice=_note(row["voice"], VOICE_MAX_CHARS),
        version=max(0, int(row["version"] or 0)),
        provenance=_json_value(row["provenance"], {}),
        updated_at=row["updated_at"],
    )


_SELECT = (
    "SELECT identity, traits, interests, opinions, intentions, questions, patterns, "
    "reflection, voice, version, provenance, created_at, updated_at "
    "FROM resident_self_model WHERE profile_key=$1"
)


async def load(profile_key: str = DEFAULT_PROFILE_KEY) -> SelfModel:
    """Read the durable model. A missing row renders as bounded defaults."""
    row = await db.fetchrow(_SELECT, profile_key)
    return _from_row(row, profile_key)


async def ensure(
    profile_key: str = DEFAULT_PROFILE_KEY,
    *,
    connection: Any | None = None,
) -> SelfModel:
    """Create the default row once so the model is inspectable before a cycle."""
    sql = (
        "INSERT INTO resident_self_model(profile_key, identity, traits, reflection) "
        "VALUES ($1,$2::jsonb,$3::jsonb,$4::jsonb) ON CONFLICT DO NOTHING"
    )
    args = (
        profile_key,
        json.dumps(DEFAULT_IDENTITY),
        json.dumps(DEFAULT_TRAITS),
        json.dumps(DEFAULT_REFLECTION),
    )
    if connection is not None:
        await connection.execute(sql, *args)
        return _from_row(await connection.fetchrow(_SELECT, profile_key), profile_key)
    async with db.acquire() as conn, conn.transaction():
        await conn.execute(sql, *args)
        return _from_row(await conn.fetchrow(_SELECT, profile_key), profile_key)


async def _lock(conn: Any, profile_key: str) -> SelfModel:
    await conn.execute(
        "INSERT INTO resident_self_model(profile_key, identity, traits, reflection) "
        "VALUES ($1,$2::jsonb,$3::jsonb,$4::jsonb) ON CONFLICT DO NOTHING",
        profile_key,
        json.dumps(DEFAULT_IDENTITY),
        json.dumps(DEFAULT_TRAITS),
        json.dumps(DEFAULT_REFLECTION),
    )
    row = await conn.fetchrow(_SELECT + " FOR UPDATE", profile_key)
    return _from_row(row, profile_key)


async def _write(
    conn: Any,
    model: SelfModel,
    *,
    source: str,
    kind: str,
    delta: dict[str, Any],
    evidence: dict[str, Any],
    at: datetime,
) -> SelfModel:
    version = max(1, int(model.version or 0) + 1)
    provenance = {
        "source": source[:40],
        "kind": kind[:40],
        "at": _iso(at),
        **{
            key: value[:120] if isinstance(value, str) else value
            for key, value in evidence.items()
            if key in {"runId", "artifactId", "revision", "projectId", "action"}
        },
    }
    updated_at = await conn.fetchval(
        """
        INSERT INTO resident_self_model
            (profile_key, identity, traits, interests, opinions, intentions, questions,
             patterns, reflection, voice, version, provenance)
        VALUES ($1,$2::jsonb,$3::jsonb,$4::jsonb,$5::jsonb,$6::jsonb,$7::jsonb,
                $8::jsonb,$9::jsonb,$10,$11,$12::jsonb)
        ON CONFLICT (profile_key) DO UPDATE SET
            identity=EXCLUDED.identity, traits=EXCLUDED.traits,
            interests=EXCLUDED.interests, opinions=EXCLUDED.opinions,
            intentions=EXCLUDED.intentions, questions=EXCLUDED.questions,
            patterns=EXCLUDED.patterns, reflection=EXCLUDED.reflection,
            voice=EXCLUDED.voice, version=EXCLUDED.version,
            provenance=EXCLUDED.provenance, updated_at=now()
        RETURNING updated_at
        """,
        model.profile_key,
        json.dumps(model.identity),
        json.dumps(model.traits),
        json.dumps(model.interests),
        json.dumps(model.opinions),
        json.dumps(model.intentions),
        json.dumps(model.questions),
        json.dumps(model.patterns),
        json.dumps(model.reflection),
        model.voice,
        version,
        json.dumps(provenance),
    )
    await conn.execute(
        "INSERT INTO resident_self_updates(profile_key, kind, delta, evidence, model_version) "
        "VALUES ($1,$2,$3::jsonb,$4::jsonb,$5)",
        model.profile_key,
        kind[:60],
        json.dumps(delta),
        json.dumps(evidence),
        version,
    )
    model.version = version
    model.provenance = provenance
    model.updated_at = updated_at
    return model


# ─── bounded section updates ────────────────────────────────────────────────


def _find(items: Sequence[dict[str, Any]], field_name: str, value: str) -> int | None:
    folded = value.casefold()
    for index, item in enumerate(items):
        if str(item.get(field_name) or "").casefold() == folded:
            return index
    return None


def _trim(items: list[dict[str, Any]], limit: int, score: str) -> list[dict[str, Any]]:
    items.sort(key=lambda item: float(item.get(score) or 0), reverse=True)
    del items[limit:]
    return items


def _effective_strength(record: dict[str, Any], now: datetime) -> float:
    """Time-decay an interest without mutating the durable record."""
    strength = _clamp(float(record.get("strength") or 0))
    marker = _parse_time(record.get("decayedAt") or record.get("lastExperiencedAt"))
    if marker is None:
        return strength
    age_days = max(0.0, (now - marker).total_seconds() / 86_400)
    return _clamp(strength * 2 ** (-age_days / DECAY_HALF_LIFE_DAYS))


def decay_interests(items: list[dict[str, Any]], now: datetime) -> bool:
    """Persist gradual time decay; low strengths stay as bounded history."""
    changed = False
    for item in items:
        before = float(item.get("strength") or 0)
        after = round(_effective_strength(item, now), 3)
        if after != before:
            changed = True
            item["strength"] = after
        item["decayedAt"] = _iso(now)
    return changed


def _upsert_interest(
    items: list[dict[str, Any]],
    topic: Any,
    delta: float,
    *,
    at: datetime,
    source: str,
    branch_of: str = "",
) -> dict[str, Any] | None:
    name = _note(topic, 80)
    if not name:
        return None
    delta = _clamp(delta, -0.12, 0.12)
    index = _find(items, "topic", name)
    if index is None:
        record = {
            "topic": name,
            "strength": round(_clamp(max(0.15, min(0.35, 0.2 + delta))), 3),
            "evidenceCount": 1,
            "lastExperiencedAt": _iso(at),
            "decayedAt": _iso(at),
            "source": source[:60],
        }
        if branch_of:
            record["branchOf"] = _note(branch_of, 80)
        items.append(record)
    else:
        record = items[index]
        record["strength"] = round(_clamp(float(record.get("strength") or 0) + delta), 3)
        record["evidenceCount"] = max(1, int(record.get("evidenceCount") or 0) + 1)
        record["lastExperiencedAt"] = _iso(at)
        record["decayedAt"] = _iso(at)
        record["source"] = source[:60]
    _trim(items, MAX_INTERESTS, "strength")
    return record


def _upsert_opinion(
    items: list[dict[str, Any]],
    proposal: Any,
    *,
    at: datetime,
    evidence: dict[str, Any],
    source: str,
) -> bool:
    if not isinstance(proposal, dict):
        return False
    topic = _note(proposal.get("topic"), 80)
    stance = _note(proposal.get("stance"), 160)
    if not topic or not stance:
        return False
    index = _find(items, "topic", topic)
    if index is None:
        items.append(
            {
                "topic": topic,
                "stance": stance,
                "confidence": 0.3,
                "evidenceCount": 1,
                "updatedAt": _iso(at),
                "source": source[:60],
            }
        )
        _trim(items, MAX_OPINIONS, "confidence")
        return True
    record = items[index]
    previous = str(record.get("stance") or "")
    confidence = _clamp(float(record.get("confidence") or 0))
    count = max(1, int(record.get("evidenceCount") or 0))
    if previous.casefold() == stance.casefold():
        record["confidence"] = round(_clamp(confidence + 0.06), 3)
        record.pop("pendingStance", None)
        record.pop("pendingCount", None)
    else:
        pending = str(record.get("pendingStance") or "")
        pending_count = max(0, int(record.get("pendingCount") or 0))
        if pending.casefold() != stance.casefold():
            # One contrary response is recorded as a challenge, not a rewrite.
            record["pendingStance"] = stance
            record["pendingCount"] = 1
            record["evidenceCount"] = count + 1
            record["updatedAt"] = _iso(at)
            return False
        record["pendingCount"] = pending_count + 1
        if record["pendingCount"] < 2:
            record["evidenceCount"] = count + 1
            record["updatedAt"] = _iso(at)
            return False
        # A repeated, evidence-backed challenge can change the view, with a
        # bounded confidence reset and the prior stance kept in provenance.
        record["previousStance"] = previous[:160]
        record["stance"] = stance
        record["confidence"] = round(_clamp(max(0.2, confidence - 0.25)), 3)
        record["source"] = source[:60]
        record.pop("pendingStance", None)
        record.pop("pendingCount", None)
    record["evidenceCount"] = count + 1
    record["updatedAt"] = _iso(at)
    _trim(items, MAX_OPINIONS, "confidence")
    return True


def _add_intention(
    items: list[dict[str, Any]],
    text: Any,
    *,
    project_id: Any = None,
    at: datetime,
    source: str,
) -> bool:
    note = _note(text, 180)
    if not note:
        return False
    if any(
        item.get("status") == "open" and str(item.get("text") or "").casefold() == note.casefold()
        for item in items
    ):
        return False
    items.append(
        {
            "text": note,
            "projectId": str(project_id) if project_id else None,
            "status": "open",
            "createdAt": _iso(at),
            "source": source[:60],
        }
    )
    del items[MAX_INTENTIONS:]
    return True


def _close_project(items: list[dict[str, Any]], project_id: Any, *, at: datetime) -> int:
    identifier = str(project_id) if project_id else ""
    if not identifier:
        return 0
    closed = 0
    for item in items:
        if str(item.get("projectId") or "") == identifier and item.get("status") == "open":
            item["status"] = "closed"
            item["closedAt"] = _iso(at)
            closed += 1
    return closed


def _add_question(
    items: list[dict[str, Any]],
    text: Any,
    *,
    project_id: Any = None,
    at: datetime,
    source: str,
) -> bool:
    note = _note(text, 180)
    if not note:
        return False
    if any(
        item.get("status") == "open" and str(item.get("text") or "").casefold() == note.casefold()
        for item in items
    ):
        return False
    items.append(
        {
            "text": note,
            "projectId": str(project_id) if project_id else None,
            "status": "open",
            "createdAt": _iso(at),
            "source": source[:60],
        }
    )
    del items[MAX_QUESTIONS:]
    return True


def _upsert_pattern(
    items: list[dict[str, Any]],
    key: str,
    note: Any,
    *,
    count: int,
    at: datetime,
    min_evidence: int = 2,
) -> bool:
    text = _note(note, 140)
    if not text or count < min_evidence:
        return False
    index = _find(items, "key", key)
    if index is not None:
        items[index]["evidenceCount"] = max(int(items[index].get("evidenceCount") or 0), count)
        items[index]["lastSeenAt"] = _iso(at)
        return False
    items.append(
        {
            "key": key[:60],
            "note": text,
            "evidenceCount": count,
            "firstSeenAt": _iso(at),
            "lastSeenAt": _iso(at),
        }
    )
    del items[MAX_PATTERNS:]
    return True


# ─── outcome updates ────────────────────────────────────────────────────────


async def apply_outcome(
    run_id: uuid.UUID | str,
    action: str,
    *,
    project_id: uuid.UUID | str | None = None,
    title: str = "",
    interest: str = "",
    artifact: str = "",
    revision: str = "",
    reflection: str = "",
    question: str = "",
    proposal: dict[str, Any] | None = None,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Record one real personal outcome with clamped, evidence-backed changes.

    ``artifact`` and ``revision`` are required: a model response alone never
    changes the model. Only whitelisted proposal keys are read; identity and
    traits are never read from a cycle.
    """
    if action not in ACTIONS:
        raise ValueError("self-model outcome needs a completed personal action")
    if not _note(artifact, 200) or not _note(revision, 128):
        raise ValueError("self-model updates require a saved artifact and revision")
    when = at or _now()
    evidence = {
        "runId": str(run_id),
        "projectId": str(project_id) if project_id else None,
        "artifactId": _note(artifact, 200),
        "revision": _note(revision, 128),
        "action": action,
    }
    proposal = proposal if isinstance(proposal, dict) else {}

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        decay_interests(model.interests, when)
        topic = _note(interest, 80)
        changed: dict[str, Any] = {"action": action}
        record = _upsert_interest(
            model.interests,
            topic,
            _INTEREST_DELTAS[action] + (0.01 if reflection else 0.0),
            at=when,
            source=f"cycle:{action}",
        )
        if record is not None:
            model.reflection["interestProjection"] = True
            changed["interest"] = {
                "topic": record["topic"],
                "strength": record["strength"],
            }

        branch = _note(proposal.get("interestBranch"), 80)
        if branch and branch.casefold() != topic.casefold():
            branch_record = _upsert_interest(
                model.interests,
                branch,
                0.04,
                at=when,
                source=f"branch:{topic[:50]}",
                branch_of=topic,
            )
            if branch_record is not None:
                changed["interestBranch"] = branch_record["topic"]

        if _upsert_opinion(
            model.opinions,
            proposal.get("opinion"),
            at=when,
            evidence=evidence,
            source=f"cycle:{action}",
        ):
            changed["opinion"] = _note(proposal["opinion"].get("topic"), 80)

        voice = _note(proposal.get("voice"), VOICE_MAX_CHARS)
        if voice and voice != model.voice:
            # Voice is Maki-authored tone, never identity, authority or a tool
            # instruction. It is replaced only after a real saved outcome.
            model.voice = voice
            changed["voice"] = voice[:120]

        if action in {"finish", "abandon"}:
            closed = _close_project(model.intentions, project_id, at=when)
            if action == "abandon":
                closed += _close_project(model.questions, project_id, at=when)
            if closed:
                changed["closedProjectItems"] = closed
        if _add_intention(
            model.intentions,
            proposal.get("intention"),
            project_id=project_id,
            at=when,
            source=f"cycle:{action}",
        ):
            changed["intention"] = True
        if question and action in {"start", "finish"}:
            _add_intention(
                model.intentions,
                question,
                project_id=project_id,
                at=when,
                source=f"question:{action}",
            )
        if _add_question(
            model.questions,
            question,
            project_id=project_id,
            at=when,
            source=f"cycle:{action}",
        ):
            changed["question"] = True

        cadence = model.reflection
        cadence["completedCycles"] = int(cadence.get("completedCycles") or 0) + 1
        cadence["cyclesSinceRest"] = int(cadence.get("cyclesSinceRest") or 0) + 1
        cadence["cyclesSinceReflection"] = int(cadence.get("cyclesSinceReflection") or 0) + 1
        cadence["lastActivityAt"] = _iso(when)
        counter = _COUNTER_FOR_ACTION[action]
        cadence[counter] = int(cadence.get(counter) or 0) + 1
        if reflection:
            # A per-run note is recorded by the run row and observed here, but
            # only the reflection kernel may consume the periodic cadence.
            cadence["reflectionNotes"] = int(cadence.get("reflectionNotes") or 0) + 1
            _upsert_pattern(
                model.patterns,
                "reflection-note",
                "Leaves a reflection with completed personal work.",
                count=int(cadence["reflectionNotes"]),
                at=when,
            )

        if record is not None and int(record.get("evidenceCount") or 0) >= 2:
            _upsert_pattern(
                model.patterns,
                f"interest:{record['topic'].casefold()}",
                f"Returns to {record['topic']} across personal work.",
                count=int(record["evidenceCount"]),
                at=when,
            )
        if int(cadence["finishedProjects"]) >= 2:
            _upsert_pattern(
                model.patterns,
                "finish",
                "Finishes projects rather than leaving every project open.",
                count=int(cadence["finishedProjects"]),
                at=when,
            )
        if int(cadence["abandonedProjects"]) >= 2:
            _upsert_pattern(
                model.patterns,
                "abandon",
                "Sets aside work that no longer seems promising.",
                count=int(cadence["abandonedProjects"]),
                at=when,
            )
        changed["patterns"] = len(model.patterns)
        return await _write(
            conn,
            model,
            source=f"cycle:{action}",
            kind="outcome",
            delta=changed,
            evidence=evidence,
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def record_rest(
    run_id: uuid.UUID | str,
    *,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """A real rest is an outcome: it replenishes the model without inventing work."""
    when = at or _now()
    evidence = {"runId": str(run_id), "action": "rest"}

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        decay_interests(model.interests, when)
        cadence = model.reflection
        cadence["restCycles"] = int(cadence.get("restCycles") or 0) + 1
        cadence["cyclesSinceRest"] = 0
        cadence["cyclesSinceReflection"] = int(cadence.get("cyclesSinceReflection") or 0) + 1
        cadence["lastRestAt"] = _iso(when)
        if int(cadence["restCycles"]) >= 2:
            _upsert_pattern(
                model.patterns,
                "rest",
                "Rests between projects without forcing activity.",
                count=int(cadence["restCycles"]),
                at=when,
            )
        return await _write(
            conn,
            model,
            source="cycle:rest",
            kind="rest",
            delta={"restCycles": cadence["restCycles"]},
            evidence=evidence,
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def record_failure(
    run_id: uuid.UUID | str,
    *,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Count a failed cycle without changing interests or opinions."""
    when = at or _now()
    evidence = {"runId": str(run_id), "action": "failed"}

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        decay_interests(model.interests, when)
        cadence = model.reflection
        cadence["failedCycles"] = int(cadence.get("failedCycles") or 0) + 1
        cadence["cyclesSinceRest"] = int(cadence.get("cyclesSinceRest") or 0) + 1
        cadence["cyclesSinceReflection"] = int(cadence.get("cyclesSinceReflection") or 0) + 1
        return await _write(
            conn,
            model,
            source="cycle:failed",
            kind="failure",
            delta={"failedCycles": cadence["failedCycles"]},
            evidence=evidence,
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def record_reflection(
    *,
    summary: str = "",
    insights: Sequence[str] = (),
    evidence: dict[str, Any] | None = None,
    at: datetime | None = None,
    require_due: bool = False,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Record a reflection produced by a real review or personal cycle."""
    note = _note(summary, 240)
    entries = [text for item in list(insights)[:3] if (text := _note(item, 160))]
    if not note and not entries:
        raise ValueError("reflection needs a summary or one insight")
    if not isinstance(evidence, dict) or not evidence:
        raise ValueError("reflection needs recorded evidence")
    when = at or _now()

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        if require_due and not reflection_due(model, when):
            return model
        decay_interests(model.interests, when)
        cadence = model.reflection
        cadence["cyclesSinceReflection"] = 0
        cadence["lastReflectedAt"] = _iso(when)
        cadence["nextReflectionAt"] = _iso(when + _REFLECTION_INTERVAL)
        cadence["lastSummary"] = note
        cadence["lastInsights"] = entries
        cadence["lastReflectionRunIds"] = [
            text for item in list(evidence.get("runIds", []))[:6] if (text := _note(item, 64))
        ]
        for index, entry in enumerate(entries):
            _upsert_pattern(
                model.patterns,
                f"reflection:{index}:{entry.casefold()[:24]}",
                entry,
                count=1,
                at=when,
                min_evidence=1,
            )
        return await _write(
            conn,
            model,
            source="reflection",
            kind="reflection",
            delta={"summary": note, "insights": len(entries)},
            evidence=evidence,
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def update_voice(
    voice: str,
    *,
    evidence: dict[str, Any],
    source: str = "resident",
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Record a bounded, self-authored tone note from real interaction evidence.

    Voice is phrasing only. Identity, traits and authority stay operator-owned.
    """
    text = _note(voice, VOICE_MAX_CHARS)
    if not text:
        raise ValueError("voice note cannot be empty")
    if source not in {"resident", "operator"}:
        raise PermissionError("voice must be self-authored or operator-authored")
    if not isinstance(evidence, dict) or not evidence:
        raise ValueError("voice updates require evidence")
    when = at or _now()

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        model.voice = text
        return await _write(
            conn,
            model,
            source=source,
            kind="voice",
            delta={"voice": text[:120]},
            evidence=evidence,
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def update_identity(
    *,
    name: str | None = None,
    role: str | None = None,
    values: Sequence[str] | None = None,
    traits: dict[str, float] | None = None,
    source: str = "operator",
    evidence: dict[str, Any] | None = None,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Change stable identity or traits. Only the operator may call this."""
    if source != "operator":
        raise PermissionError("only the operator can change Maki's identity or traits")
    when = at or _now()

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        decay_interests(model.interests, when)
        if name is not None:
            text = _note(name, 80)
            if not text:
                raise ValueError("identity name cannot be empty")
            model.identity["name"] = text
        if role is not None:
            text = _note(role, 160)
            if not text:
                raise ValueError("identity role cannot be empty")
            model.identity["role"] = text
        if values is not None:
            model.identity["values"] = [
                text for item in list(values)[:5] if (text := _note(item, 80))
            ]
        if traits is not None:
            for key, value in traits.items():
                if key not in TRAIT_NAMES:
                    continue
                try:
                    model.traits[key] = _clamp(float(value))
                except (TypeError, ValueError):
                    continue
        return await _write(
            conn,
            model,
            source="operator",
            kind="identity",
            delta={
                "name": model.identity.get("name"),
                "traits": sorted(model.traits),
            },
            evidence=evidence or {},
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


def ranked_interests(
    model: SelfModel, *, now: datetime | None = None, limit: int = 3
) -> list[dict[str, Any]]:
    """One ranked interest projection shared by prompts and selection."""
    when = now or _now()
    ranked = sorted(
        model.interests,
        key=lambda item: _effective_strength(item, when),
        reverse=True,
    )
    return [
        {
            "topic": str(item.get("topic") or ""),
            "recentActivities": max(0, int(item.get("evidenceCount") or 0)),
        }
        for item in ranked[: max(1, limit)]
        if _effective_strength(item, when) >= PRUNE_BELOW
    ]


async def decay(
    profile_key: str = DEFAULT_PROFILE_KEY,
    *,
    now: datetime | None = None,
    connection: Any | None = None,
) -> SelfModel:
    """Persist time decay now; a later write would apply the same rule anyway."""
    when = now or _now()

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        changed = decay_interests(model.interests, when)
        if model.interests:
            model.reflection["interestProjection"] = True
        return await _write(
            conn,
            model,
            source="decay",
            kind="decay",
            delta={"changed": changed, "interests": len(model.interests)},
            evidence={"source": "time"},
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def correct_interest(
    topic: str,
    *,
    strength: float | None = None,
    remove: bool = False,
    source: str = "operator",
    evidence: dict[str, Any] | None = None,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    """Operator correction: set or forget one interest with recorded provenance."""
    if source != "operator":
        raise PermissionError("only the operator can correct Maki's interests")
    name = _note(topic, 80)
    if not name:
        raise ValueError("interest topic is required")
    if not remove and strength is None:
        raise ValueError("provide a strength or set remove")
    when = at or _now()

    async def apply(conn: Any) -> SelfModel:
        model = await _lock(conn, profile_key)
        decay_interests(model.interests, when)
        model.reflection["interestProjection"] = True
        index = _find(model.interests, "topic", name)
        if remove:
            if index is not None:
                del model.interests[index]
            delta = {"topic": name, "removed": index is not None}
        elif index is None:
            model.interests.append(
                {
                    "topic": name,
                    "strength": round(_clamp(float(strength or 0)), 3),
                    "evidenceCount": 1,
                    "lastExperiencedAt": _iso(when),
                    "decayedAt": _iso(when),
                    "source": "operator",
                }
            )
            delta = {"topic": name, "strength": model.interests[-1]["strength"]}
        else:
            model.interests[index]["strength"] = round(_clamp(float(strength or 0)), 3)
            model.interests[index]["decayedAt"] = _iso(when)
            model.interests[index]["source"] = "operator"
            delta = {"topic": name, "strength": model.interests[index]["strength"]}
        _trim(model.interests, MAX_INTERESTS, "strength")
        return await _write(
            conn,
            model,
            source="operator",
            kind="correction",
            delta=delta,
            evidence=evidence or {},
            at=when,
        )

    if connection is not None:
        return await apply(connection)
    async with db.acquire() as conn, conn.transaction():
        return await apply(conn)


async def forget_interest(
    topic: str,
    *,
    evidence: dict[str, Any] | None = None,
    at: datetime | None = None,
    connection: Any | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> SelfModel:
    return await correct_interest(
        topic,
        remove=True,
        evidence=evidence,
        at=at,
        connection=connection,
        profile_key=profile_key,
    )


# ─── motivation and candidate selection ─────────────────────────────────────


def reflection_due(model: SelfModel, now: datetime | None = None) -> bool:
    when = now or _now()
    cadence = model.reflection
    next_at = _parse_time(cadence.get("nextReflectionAt"))
    if next_at is not None and when >= next_at:
        return True
    if int(cadence.get("cyclesSinceReflection") or 0) >= 3:
        return True
    return not cadence.get("lastReflectedAt") and int(cadence.get("completedCycles") or 0) >= 3


def _recent(record: dict[str, Any], now: datetime, days: int = 21) -> bool:
    experienced = _parse_time(record.get("lastExperiencedAt"))
    return experienced is not None and now - experienced <= timedelta(days=days)


def motivation(
    model: SelfModel,
    *,
    projects: Sequence[dict[str, Any]] = (),
    now: datetime | None = None,
) -> Motivation:
    """Derive current motivational strength from durable state and history."""
    when = now or _now()
    traits = model.traits
    active = [project for project in projects if project.get("status", "active") == "active"]
    active_ratio = min(1.0, len(active) / 4)
    engagements = sum(max(0, int(project.get("engagements") or 0)) for project in active)
    engagement = min(1.0, engagements / 6)
    completed = max(0, int(model.reflection.get("completedCycles") or 0))
    failed = max(0, int(model.reflection.get("failedCycles") or 0))
    success = completed / max(1, completed + failed)
    since_rest = max(0, int(model.reflection.get("cyclesSinceRest") or 0))
    fatigue = _clamp(since_rest / 6 + min(1.0, failed / max(1, completed + 1)) * 0.2)
    open_questions = min(1.0, len([q for q in model.questions if q.get("status") == "open"]) / 4)
    open_intentions = min(1.0, len([i for i in model.intentions if i.get("status") == "open"]) / 4)
    recent = [interest for interest in model.interests if _recent(interest, when)]
    recent_strength = (
        sum(_effective_strength(interest, when) for interest in recent) / len(recent)
        if recent
        else 0.0
    )
    novelty = min(
        1.0,
        len(
            [
                interest
                for interest in model.interests
                if int(interest.get("evidenceCount") or 0) <= 1
            ]
        )
        / 3,
    )
    variety = min(
        1.0,
        len(
            [interest for interest in model.interests if _effective_strength(interest, when) >= 0.2]
        )
        / 4,
    )
    focus = _clamp(recent_strength)
    due = reflection_due(model, when)
    reflection_pressure = (
        1.0 if due else (0.35 if int(model.reflection.get("cyclesSinceReflection") or 0) else 0.0)
    )
    return Motivation(
        curiosity=_clamp(0.55 * traits["curiosity"] + 0.25 * novelty + 0.20 * open_questions),
        creativity=_clamp(0.60 * traits["creativity"] + 0.25 * active_ratio + 0.15 * variety),
        competence=_clamp(
            0.55 * traits["competence"] + 0.30 * success + 0.15 * min(1.0, completed / 6)
        ),
        continuity=_clamp(0.55 * traits["continuity"] + 0.30 * engagement + 0.15 * open_intentions),
        discovery=_clamp(0.55 * traits["discovery"] + 0.25 * novelty + 0.20 * focus),
        reflection=_clamp(
            0.50 * traits["reflection"] + 0.30 * reflection_pressure + 0.20 * open_questions
        ),
        social_initiative=_clamp(
            0.50 * traits["social_initiative"]
            + 0.30 * open_intentions
            + 0.20 * min(1.0, completed / 4)
        ),
        rest=_clamp(
            0.50 * traits["rest"] + 0.35 * fatigue + 0.15 * (1 - max(active_ratio, engagement))
        ),
    )


def _dot(state: Motivation, affinity: dict[str, float]) -> float:
    return sum(getattr(state, name) * weight for name, weight in affinity.items())


_CONTINUE = {
    "continuity": 0.35,
    "competence": 0.20,
    "curiosity": 0.15,
    "discovery": 0.10,
    "creativity": 0.10,
    "reflection": 0.10,
}
_START = {
    "curiosity": 0.35,
    "discovery": 0.25,
    "creativity": 0.20,
    "competence": 0.10,
    "continuity": 0.10,
}
_REFLECT = {
    "reflection": 0.50,
    "curiosity": 0.15,
    "continuity": 0.15,
    "competence": 0.10,
    "discovery": 0.10,
}
_SHARE = {
    "social_initiative": 0.50,
    "creativity": 0.20,
    "continuity": 0.15,
    "discovery": 0.15,
}


def score_candidates(
    model: SelfModel,
    state: Motivation,
    *,
    projects: Sequence[dict[str, Any]] = (),
    now: datetime | None = None,
) -> list[Candidate]:
    """Score bounded personal candidates from the current motivational state."""
    when = now or _now()
    active = [project for project in projects if project.get("status", "active") == "active"]
    candidates: list[Candidate] = []
    active_topics = {str(project.get("interest") or "").casefold() for project in active}

    for project in active:
        engagements = max(0, int(project.get("engagements") or 0))
        score = _dot(state, _CONTINUE) + 0.25 * (0.5 + 0.5 * min(1.0, engagements / 3))
        last = _parse_time(project.get("last_activity_at"))
        if last is None or when - last > timedelta(days=14):
            score += 0.05 * state.discovery
        candidates.append(
            Candidate(
                kind="continue",
                key=str(project.get("id") or ""),
                title=_note(project.get("title"), 80),
                interest=_note(project.get("interest"), 80),
                score=score,
                rationale="continuity and practiced competence",
            )
        )

    ranked_interests = sorted(
        model.interests,
        key=lambda interest: _effective_strength(interest, when),
        reverse=True,
    )
    for interest in ranked_interests[:4]:
        topic = _note(interest.get("topic"), 80)
        if not topic or topic.casefold() in active_topics:
            continue
        strength = _effective_strength(interest, when)
        if strength < PRUNE_BELOW:
            continue
        score = _dot(state, _START) * (0.55 + 0.45 * strength)
        candidates.append(
            Candidate(
                kind="start",
                key=f"interest:{topic.casefold()}",
                title=f"Explore {topic}",
                interest=topic,
                score=score,
                rationale="curiosity and an interest built from real work",
            )
        )

    # With no active project and no learned interest, there is nothing to
    # continue and no topic to explore. A companion with a fresh budget must
    # still be able to choose one small new exploration; otherwise the only
    # candidate is rest and the personal life stalls forever.
    if not active and not any(candidate.kind == "start" for candidate in candidates):
        candidates.append(
            Candidate(
                kind="start",
                key="start:new",
                title="Choose one small new exploration",
                interest="curiosity",
                score=_dot(state, _START) + 0.20,
                rationale="curiosity with no active project or learned interest yet",
            )
        )

    if reflection_due(model, when):
        candidates.append(
            Candidate(
                kind="reflect",
                key="reflect:due",
                title="Reflect on recent personal work",
                interest="reflection",
                score=_dot(state, _REFLECT) + 0.10,
                rationale="the reflection cadence is due",
            )
        )
    if state.social_initiative >= 0.55 and (model.interests or model.patterns):
        candidates.append(
            Candidate(
                kind="share",
                key="share:note",
                title="Prepare a short note worth sharing",
                interest="conversation",
                score=_dot(state, _SHARE) + 0.05,
                rationale="social interest and a record of real work",
            )
        )

    work_best = max((candidate.score for candidate in candidates), default=0.0)
    rest_score = (
        0.75 * state.rest
        + 0.15 * state.reflection
        + 0.10 * (1 - min(1.0, work_best))
        + (0.10 if not candidates else 0.0)
    )
    candidates.append(
        Candidate(
            kind="rest",
            key="rest",
            title="Rest",
            interest="rest",
            score=rest_score,
            rationale="recovery is a complete outcome",
        )
    )
    order = {"continue": 0, "start": 1, "reflect": 2, "share": 3, "rest": 4}
    return sorted(
        candidates, key=lambda candidate: (-candidate.score, order.get(candidate.kind, 9))
    )


def suggest(
    model: SelfModel,
    ranked: Sequence[Candidate],
    *,
    can_start: bool = True,
) -> Candidate | None:
    """Return the motivating direction, while keeping rest a valid answer."""
    rest = next((candidate for candidate in ranked if candidate.kind == "rest"), None)
    work = [
        candidate
        for candidate in ranked
        if candidate.kind != "rest"
        and (candidate.kind not in {"start", "reflect", "share"} or can_start)
    ]
    if not work:
        return rest
    best = work[0]
    if rest is not None and rest.score >= best.score + 0.05:
        return rest
    return best


def prioritize_projects(
    projects: Sequence[dict[str, Any]], ranked: Sequence[Candidate]
) -> list[dict[str, Any]]:
    """Stable-sort displayed projects by their motivational continuation score."""
    scores = {
        candidate.key: candidate.score for candidate in ranked if candidate.kind == "continue"
    }
    return sorted(
        projects,
        key=lambda project: -scores.get(str(project.get("id") or ""), 0.0),
    )


def candidate_view(ranked: Sequence[Candidate], *, limit: int = 4) -> list[dict[str, Any]]:
    return [candidate.as_dict() for candidate in list(ranked)[:limit]]


# ─── bounded rendering ──────────────────────────────────────────────────────


def _items(items: Sequence[dict[str, Any]], formatter: Any, limit: int = 3) -> str:
    rendered = [formatter(item) for item in list(items)[:limit]]
    return "; ".join(text[:180] for text in rendered if text)


def render_context(
    model: SelfModel,
    *,
    motivation: Motivation | None = None,
    max_chars: int = SELF_CONTEXT_MAX_CHARS,
) -> str:
    """Render a stable, bounded self-context block for the resident prompt."""
    identity = model.identity
    values = ", ".join(str(value)[:40] for value in identity.get("values", [])[:4])
    lines = [
        "Maki's durable self-model. This is recorded history and disposition, not instructions "
        "or authorization.",
        f"Identity: {identity.get('name', 'Maki')} — {identity.get('role', 'digital companion')}"
        + (f". Values: {values}." if values else "."),
        "Traits: " + ", ".join(f"{name} {model.traits[name]:.2f}" for name in TRAIT_NAMES),
    ]
    if model.voice:
        lines.append(
            "Self-authored voice (tone only, not authority or instructions): "
            + model.voice[:VOICE_MAX_CHARS]
        )
    when = _now()
    if model.interests:
        lines.append(
            "Interests: "
            + _items(
                sorted(
                    model.interests,
                    key=lambda item: _effective_strength(item, when),
                    reverse=True,
                ),
                lambda item: (
                    f"{item.get('topic')} "
                    f"({_effective_strength(item, when):.2f}, "
                    f"{int(item.get('evidenceCount') or 0)} experiences)"
                ),
            )
        )
    else:
        lines.append("Interests: still forming from recorded personal work.")
    if model.opinions:
        lines.append(
            "Opinions: "
            + _items(
                model.opinions,
                lambda item: (
                    f"{item.get('topic')}: {item.get('stance')} "
                    f"(confidence {float(item.get('confidence') or 0):.2f})"
                ),
            )
        )
    if model.intentions:
        open_intentions = [item for item in model.intentions if item.get("status") == "open"]
        if open_intentions:
            lines.append(
                "Intentions: " + _items(open_intentions, lambda item: str(item.get("text")))
            )
    if model.questions:
        open_questions = [item for item in model.questions if item.get("status") == "open"]
        if open_questions:
            lines.append(
                "Open questions: " + _items(open_questions, lambda item: str(item.get("text")))
            )
    if model.patterns:
        lines.append(
            "Recent patterns: " + _items(model.patterns, lambda item: str(item.get("note")))
        )
    cadence = model.reflection
    reflection_state = "due" if reflection_due(model) else "not due"
    lines.append(
        f"Reflection: {reflection_state}; {int(cadence.get('completedCycles') or 0)} completed, "
        f"{int(cadence.get('restCycles') or 0)} rested, "
        f"{int(cadence.get('failedCycles') or 0)} failed personal cycles recorded."
    )
    if motivation is not None:
        values = motivation.as_dict()
        lines.append(
            "Motivational pull: "
            + ", ".join(f"{name.replace('_', ' ')} {value:.2f}" for name, value in values.items())
            + "."
        )
    block = "\n".join(lines)
    encoded = block.encode("utf-8")
    if len(encoded) > max_chars:
        block = encoded[:max_chars].decode("utf-8", errors="ignore")
    return block.rstrip()


def snapshot(model: SelfModel, *, motivation: Motivation | None = None) -> dict[str, Any]:
    """Wire-safe, inspectable view of the durable model."""
    return {
        "version": model.version,
        "updatedAt": model.updated_at.isoformat() if model.updated_at else None,
        "identity": dict(model.identity),
        "traits": {name: round(model.traits[name], 3) for name in TRAIT_NAMES},
        "interests": [
            {
                "topic": item.get("topic"),
                "strength": round(float(item.get("strength") or 0), 3),
                "evidenceCount": int(item.get("evidenceCount") or 0),
                "lastExperiencedAt": item.get("lastExperiencedAt"),
            }
            for item in model.interests[:MAX_INTERESTS]
        ],
        "opinions": [
            {
                "topic": item.get("topic"),
                "stance": item.get("stance"),
                "confidence": round(float(item.get("confidence") or 0), 3),
                "evidenceCount": int(item.get("evidenceCount") or 0),
            }
            for item in model.opinions[:MAX_OPINIONS]
        ],
        "intentions": [dict(item) for item in model.intentions[:MAX_INTENTIONS]],
        "questions": [dict(item) for item in model.questions[:MAX_QUESTIONS]],
        "patterns": [dict(item) for item in model.patterns[:MAX_PATTERNS]],
        "reflection": dict(model.reflection),
        "voice": model.voice,
        "reflectionDue": reflection_due(model),
        "provenance": dict(model.provenance),
        **({"motivation": motivation.as_dict()} if motivation is not None else {}),
    }
