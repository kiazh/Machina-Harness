"""Bounded, deterministic reflection over recorded personal work.

The reflector reads only durable outcomes: completed or rested personal cycles
with their saved artifact metadata. It writes a bounded summary through the
self-model and may propose one interest rule through the existing RSI store.
Rules are always ``proposed``; the operator still activates them.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from machina.db.connection import db
from machina.observability.instrumentation import log_event
from machina.resident import rsi, self_model

PROFILE = self_model.DEFAULT_PROFILE_KEY
LOOKBACK = timedelta(days=14)
MAX_RUNS = 16
MAX_INSIGHTS = 3


def _now() -> datetime:
    return datetime.now(UTC)


async def _evidence_since(profile_key: str, since: datetime) -> bool:
    return bool(
        await db.fetchval(
            """SELECT EXISTS (
                   SELECT 1 FROM resident_life_runs
                   WHERE profile_key=$1 AND status IN ('completed','rested','failed')
                     AND finished_at > $2
               )""",
            profile_key,
            since,
        )
    )


async def due(*, now: datetime | None = None, profile_key: str = PROFILE) -> bool:
    """True when the cadence is due and at least one real outcome exists."""
    when = now or _now()
    model = await self_model.load(profile_key)
    if not self_model.reflection_due(model, when):
        return False
    last = self_model._parse_time(model.reflection.get("lastReflectedAt"))
    return await _evidence_since(profile_key, last or when - LOOKBACK)


async def run(
    *,
    now: datetime | None = None,
    profile_key: str = PROFILE,
    connection: Any | None = None,
) -> dict[str, Any] | None:
    """Record one bounded reflection if due; never invents a cycle."""
    when = now or _now()
    model = await self_model.load(profile_key)
    if not self_model.reflection_due(model, when):
        return None
    last = self_model._parse_time(model.reflection.get("lastReflectedAt"))
    since = last or when - LOOKBACK
    if not await _evidence_since(profile_key, since):
        return None
    rows = await db.fetch(
        """SELECT r.id::text AS id,r.status,r.drive,r.candidate_key,r.reflection,
                  r.artifact,r.revision,r.finished_at,p.title,p.interest
           FROM resident_life_runs r
           LEFT JOIN resident_life_projects p ON p.id=r.project_id
           WHERE r.profile_key=$1 AND r.status IN ('completed','rested','failed')
             AND r.finished_at > $2
           ORDER BY r.finished_at DESC, r.id LIMIT $3""",
        profile_key,
        since,
        MAX_RUNS,
    )
    if not rows:
        return None

    completed = [row for row in rows if row["status"] == "completed"]
    failed = [row for row in rows if row["status"] == "failed"]
    rests = len(rows) - len(completed) - len(failed)
    interests = Counter(
        str(row["interest"]).strip()
        for row in completed
        if row["interest"] and str(row["interest"]).strip()
    )
    topics = interests.most_common(2)
    reflections = sum(1 for row in completed if str(row["reflection"] or "").strip())
    artifacts = [
        {
            "name": str(row["artifact"]),
            "revision": str(row["revision"] or ""),
            "interest": str(row["interest"] or ""),
        }
        for row in completed
        if row["artifact"]
    ][:6]
    run_ids = [row["id"] for row in rows][:6]
    evidence = {
        "source": "reflection.kernel",
        "runIds": run_ids,
        "artifacts": artifacts,
        "windowStart": since.isoformat(),
        "completed": len(completed),
        "rested": rests,
        "failed": len(failed),
    }

    if topics:
        top, count = topics[0]
        summary = (
            f"Over {len(rows)} recorded personal cycles, Maki returned most often to {top} "
            f"({count} completed {'artifact' if count == 1 else 'artifacts'})"
            + (f" and rested {rests} times." if rests else ".")
            + (f" {len(failed)} cycles failed." if failed else "")
        )
    else:
        summary = f"Over {len(rows)} recorded personal cycles, Maki rested {rests} times."
        if failed:
            summary += f" {len(failed)} cycles failed."
    insights: list[str] = []
    if topics and topics[0][1] >= 2:
        insights.append(f"Continuity in {topics[0][0]} is carrying recent personal work.")
    if rests >= 2:
        insights.append("Rest appears between projects rather than as avoidance.")
    if reflections >= 2:
        insights.append("Reflections consistently follow completed artifacts.")
    insights = insights[:MAX_INSIGHTS]

    before = model.version
    updated = await self_model.record_reflection(
        summary=summary,
        insights=insights,
        evidence=evidence,
        at=when,
        require_due=True,
        connection=connection,
        profile_key=profile_key,
    )
    if updated.version == before or updated.reflection.get("lastReflectedAt") != when.isoformat():
        return None

    rule = None
    if topics and topics[0][1] >= 2:
        rule_text = (
            f"When choosing independent personal work, consider returning to "
            f"{topics[0][0]}; recent verified artifacts show it is carrying."
        )
        existing = {
            str(item.get("rule") or "")
            for item in await rsi.list_rules(limit=200)
            if item.get("status") in ("proposed", "active")
        }
        if rule_text not in existing:
            proposed = await rsi.propose_rule(
                rule_text,
                category="interest",
                confidence=min(0.8, 0.45 + 0.1 * topics[0][1]),
                evidence=evidence,
            )
            rule = proposed.get("id")
    log_event(
        "resident.reflection.recorded",
        profile_key=profile_key,
        version=updated.version,
        completed=len(completed),
        rested=rests,
        rule=rule,
    )
    return {
        "summary": summary,
        "insights": insights,
        "completed": len(completed),
        "rested": rests,
        "version": updated.version,
        "rule": rule,
    }
