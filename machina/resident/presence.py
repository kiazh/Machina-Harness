"""Durable temporal presence for the resident heartbeat.

Presence records only what the runtime observed: when the heartbeat was last
awake, when it was suspended, and how many scheduled checks could not run. It
never writes personal-run, self-model, or memory rows, so a restart cannot turn
downtime into invented activity.

The row is deliberately small and additive. ``mark_started`` opens a new boot,
``tick`` observes a heartbeat and detects a wall-clock gap such as a system
sleep, ``finish_tick`` records its completion, and ``suspended`` records the
last known awake time. A later resume computes the offline gap and a bounded
line for the resident prompt.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from machina.db.connection import db
from machina.observability.instrumentation import log_event

DEFAULT_PROFILE_KEY = "default"
DEFAULT_INTERVAL_SECONDS = 300
MIN_INTERVAL_SECONDS = 5
MAX_INTERVAL_SECONDS = 3_600
# A live tick can take a bounded amount of time. Only a gap larger than the
# interval plus this grace is treated as an unexpected absence.
HEARTBEAT_GRACE_SECONDS = 180
MIN_CONTEXT_GAP_SECONDS = 60
CONTEXT_WINDOW = timedelta(hours=24)
CONTEXT_MAX_CHARS = 400

_SELECT = (
    "SELECT profile_key, boot_id::text AS boot_id, epoch, interval_seconds, "
    "last_tick_at, last_awake_at, suspended_at, resumed_at, missed_cycles, "
    "missed_cycles_total, last_reflection_at, last_initiative_at, suspend_reason, "
    "awake, updated_at FROM resident_presence WHERE profile_key=$1"
)


@dataclass(frozen=True, slots=True)
class Presence:
    profile_key: str = DEFAULT_PROFILE_KEY
    boot_id: str = ""
    epoch: int = 0
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    last_tick_at: datetime | None = None
    last_awake_at: datetime | None = None
    suspended_at: datetime | None = None
    resumed_at: datetime | None = None
    missed_cycles: int = 0
    missed_cycles_total: int = 0
    last_reflection_at: datetime | None = None
    last_initiative_at: datetime | None = None
    suspend_reason: str = ""
    awake: bool = False
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OfflineGap:
    start: datetime
    end: datetime
    seconds: int
    missed_cycles: int
    ongoing: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": _iso(self.start),
            "end": _iso(self.end),
            "seconds": self.seconds,
            "missedCycles": self.missed_cycles,
            "ongoing": self.ongoing,
        }


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _when(value: datetime | None) -> datetime:
    return _utc(value) or datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _interval(value: Any) -> int:
    try:
        number = int(value) if value is not None else DEFAULT_INTERVAL_SECONDS
    except (TypeError, ValueError):
        number = DEFAULT_INTERVAL_SECONDS
    return max(MIN_INTERVAL_SECONDS, min(number, MAX_INTERVAL_SECONDS))


def _target() -> Any | None:
    """Resolve the live database, including test fixtures that swap it late."""
    target = db
    if not getattr(target, "connected", False):
        from machina.db import connection

        target = connection.db
    return target if getattr(target, "connected", False) else None


def _default_presence(profile_key: str, interval: int | None = None) -> Presence:
    return Presence(profile_key=profile_key, interval_seconds=_interval(interval))


def _from_row(row: Any, profile_key: str) -> Presence:
    return Presence(
        profile_key=str(row["profile_key"] or profile_key),
        boot_id=str(row["boot_id"] or ""),
        epoch=max(0, int(row["epoch"] or 0)),
        interval_seconds=_interval(row["interval_seconds"]),
        last_tick_at=_utc(row["last_tick_at"]),
        last_awake_at=_utc(row["last_awake_at"]),
        suspended_at=_utc(row["suspended_at"]),
        resumed_at=_utc(row["resumed_at"]),
        missed_cycles=max(0, int(row["missed_cycles"] or 0)),
        missed_cycles_total=max(0, int(row["missed_cycles_total"] or 0)),
        last_reflection_at=_utc(row["last_reflection_at"]),
        last_initiative_at=_utc(row["last_initiative_at"]),
        suspend_reason=str(row["suspend_reason"] or "")[:80],
        awake=bool(row["awake"]),
        updated_at=_utc(row["updated_at"]),
    )


def _resume_start(row: Any) -> datetime | None:
    """When the last known availability ended, or None before the first start."""
    if row["awake"]:
        return _utc(row["last_awake_at"]) or _utc(row["last_tick_at"])
    return _utc(row["suspended_at"]) or _utc(row["last_awake_at"]) or _utc(row["last_tick_at"])


def missed_cycle_count(
    start: datetime | None,
    end: datetime | None,
    interval_seconds: int | None = DEFAULT_INTERVAL_SECONDS,
) -> int:
    """How many scheduled checks fit in an offline gap, without inventing one."""
    first, last = _utc(start), _utc(end)
    if first is None or last is None or last <= first:
        return 0
    return max(0, int((last - first).total_seconds() // _interval(interval_seconds)))


def _gap(current: Presence, now: datetime) -> OfflineGap | None:
    start = current.suspended_at
    if start is None:
        return None
    if current.awake:
        end = current.resumed_at or current.last_awake_at
        if end is None or end < start:
            return None
        missed = current.missed_cycles
        ongoing = False
    else:
        end = now
        missed = missed_cycle_count(start, end, current.interval_seconds)
        ongoing = True
    return OfflineGap(
        start=start,
        end=end,
        seconds=max(0, int((end - start).total_seconds())),
        missed_cycles=max(0, missed),
        ongoing=ongoing,
    )


def _missed_phrase(count: int) -> str:
    count = max(0, int(count))
    if count == 0:
        return "no scheduled cycles were missed"
    noun = "cycle" if count == 1 else "cycles"
    return f"{count} scheduled {noun} did not run"


async def _ensure_row(connection: Any, profile_key: str, interval: int) -> None:
    await connection.execute(
        "INSERT INTO resident_presence (profile_key, interval_seconds) VALUES ($1, $2) "
        "ON CONFLICT (profile_key) DO NOTHING",
        profile_key,
        interval,
    )


async def load(profile_key: str = DEFAULT_PROFILE_KEY) -> Presence:
    """Read the durable row, or bounded defaults before the first heartbeat."""
    target = _target()
    if target is None:
        return _default_presence(profile_key)
    row = await target.fetchrow(_SELECT, profile_key)
    return _from_row(row, profile_key) if row is not None else _default_presence(profile_key)


async def mark_started(
    *,
    now: datetime | None = None,
    interval_seconds: int | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> Presence:
    """Open a new runtime boot and count the gap since the last known presence."""
    target = _target()
    when = _when(now)
    interval = _interval(interval_seconds)
    if target is None:
        return _default_presence(profile_key, interval)
    async with target.acquire() as conn, conn.transaction():
        await _ensure_row(conn, profile_key, interval)
        row = await conn.fetchrow(_SELECT + " FOR UPDATE", profile_key)
        if row is None:  # pragma: no cover - ensured above
            raise RuntimeError("resident presence row disappeared")
        start = _resume_start(row)
        missed = missed_cycle_count(start, when, interval)
        epoch = max(0, int(row["epoch"] or 0)) + 1
        boot_id = uuid.uuid4()
        await conn.execute(
            """
            UPDATE resident_presence SET
                boot_id=$2, epoch=$3, interval_seconds=$4, awake=TRUE,
                last_tick_at=NULL, last_awake_at=$5,
                suspended_at=$6, resumed_at=$7,
                missed_cycles=$8, missed_cycles_total=missed_cycles_total+$8,
                suspend_reason='', updated_at=now()
            WHERE profile_key=$1
            """,
            profile_key,
            boot_id,
            epoch,
            interval,
            when,
            start,
            when if start is not None else None,
            missed,
        )
        updated = await conn.fetchrow(_SELECT, profile_key)
    if updated is None:  # pragma: no cover - updated above
        raise RuntimeError("resident presence row disappeared")
    log_event(
        "resident.presence.started",
        epoch=epoch,
        interval_seconds=interval,
        missed_cycles=missed,
        resumed=start is not None,
    )
    return _from_row(updated, profile_key)


async def resumed(
    *,
    now: datetime | None = None,
    interval_seconds: int | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> Presence:
    """Record an awake runtime after a gap without opening a new boot."""
    target = _target()
    when = _when(now)
    interval = _interval(interval_seconds)
    if target is None:
        return _default_presence(profile_key, interval)
    async with target.acquire() as conn, conn.transaction():
        await _ensure_row(conn, profile_key, interval)
        row = await conn.fetchrow(_SELECT + " FOR UPDATE", profile_key)
        if row is None:  # pragma: no cover - ensured above
            raise RuntimeError("resident presence row disappeared")
        if row["awake"]:
            previous = _utc(row["last_awake_at"]) or _utc(row["last_tick_at"])
            if (
                previous is None
                or (when - previous).total_seconds() <= interval + HEARTBEAT_GRACE_SECONDS
            ):
                return _from_row(row, profile_key)
        start = _resume_start(row) or when
        missed = missed_cycle_count(start, when, interval)
        await conn.execute(
            """
            UPDATE resident_presence SET
                awake=TRUE, interval_seconds=$2, last_awake_at=$3,
                suspended_at=$4, resumed_at=$3, missed_cycles=$5,
                missed_cycles_total=missed_cycles_total+$5,
                suspend_reason='', updated_at=now()
            WHERE profile_key=$1
            """,
            profile_key,
            interval,
            when,
            start,
            missed,
        )
        updated = await conn.fetchrow(_SELECT, profile_key)
    if updated is None:  # pragma: no cover - updated above
        raise RuntimeError("resident presence row disappeared")
    log_event("resident.presence.resumed", missed_cycles=missed, interval_seconds=interval)
    return _from_row(updated, profile_key)


async def tick(
    *,
    now: datetime | None = None,
    interval_seconds: int | None = None,
    completed: bool = True,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> Presence:
    """Observe one heartbeat and detect an unexpected wall-clock gap.

    The daemon observes at the start of a tick and calls ``finish_tick`` after
    the work. A single direct call defaults to a completed tick.
    """
    target = _target()
    when = _when(now)
    interval = _interval(interval_seconds)
    if target is None:
        return _default_presence(profile_key, interval)
    async with target.acquire() as conn, conn.transaction():
        await _ensure_row(conn, profile_key, interval)
        row = await conn.fetchrow(_SELECT + " FOR UPDATE", profile_key)
        if row is None:  # pragma: no cover - ensured above
            raise RuntimeError("resident presence row disappeared")
        # Only a previously completed tick can show an unexpected absence. The
        # first tick after a start is skipped because mark_started already
        # accounted for the offline gap. If a resumed observation did not reach
        # finish_tick, use that resume time as the next baseline so a failed
        # tick cannot count the same gap twice.
        last_tick = _utc(row["last_tick_at"])
        resumed_at = _utc(row["resumed_at"])
        previous = max(
            (value for value in (last_tick, resumed_at) if value is not None),
            default=None,
        )
        suspended_at = _utc(row["suspended_at"])
        missed = max(0, int(row["missed_cycles"] or 0))
        increment = 0
        resumed_from = None
        if not row["awake"]:
            resumed_from = _resume_start(row)
            missed = missed_cycle_count(resumed_from, when, interval)
            suspended_at = resumed_from
            resumed_at = when
            increment = missed
        elif (
            last_tick is not None
            and previous is not None
            and (when - previous).total_seconds() > interval + HEARTBEAT_GRACE_SECONDS
        ):
            resumed_from = previous
            missed = missed_cycle_count(previous, when, interval)
            suspended_at = previous
            resumed_at = when
            increment = missed
        await conn.execute(
            """
            UPDATE resident_presence SET
                awake=TRUE, interval_seconds=$2,
                last_tick_at=CASE WHEN $9 THEN $3 ELSE last_tick_at END,
                last_awake_at=$3,
                suspended_at=$4, resumed_at=$5, missed_cycles=$6,
                missed_cycles_total=missed_cycles_total+$7,
                suspend_reason=CASE WHEN $8 THEN '' ELSE suspend_reason END,
                updated_at=now()
            WHERE profile_key=$1
            """,
            profile_key,
            interval,
            when,
            suspended_at,
            resumed_at,
            missed,
            increment,
            resumed_from is not None,
            completed,
        )
        updated = await conn.fetchrow(_SELECT, profile_key)
    if updated is None:  # pragma: no cover - updated above
        raise RuntimeError("resident presence row disappeared")
    if resumed_from is not None:
        log_event(
            "resident.presence.gap_detected",
            missed_cycles=missed,
            gap_seconds=max(0, int((when - resumed_from).total_seconds())),
        )
    return _from_row(updated, profile_key)


async def finish_tick(
    *,
    now: datetime | None = None,
    interval_seconds: int | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> Presence:
    """Mark a heartbeat complete without counting its work as absence."""
    target = _target()
    when = _when(now)
    interval = _interval(interval_seconds)
    if target is None:
        return _default_presence(profile_key, interval)
    async with target.acquire() as conn, conn.transaction():
        await _ensure_row(conn, profile_key, interval)
        await conn.execute(
            """
            UPDATE resident_presence SET
                awake=TRUE, last_tick_at=$2, last_awake_at=$2, updated_at=now()
            WHERE profile_key=$1
            """,
            profile_key,
            when,
        )
        updated = await conn.fetchrow(_SELECT, profile_key)
    if updated is None:  # pragma: no cover - updated above
        raise RuntimeError("resident presence row disappeared")
    return _from_row(updated, profile_key)


async def suspended(
    *,
    now: datetime | None = None,
    reason: str = "",
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> Presence:
    """Record that the runtime is no longer available to the resident."""
    target = _target()
    when = _when(now)
    if target is None:
        return _default_presence(profile_key)
    note = str(reason or "")[:80]
    async with target.acquire() as conn, conn.transaction():
        await _ensure_row(conn, profile_key, DEFAULT_INTERVAL_SECONDS)
        row = await conn.fetchrow(_SELECT + " FOR UPDATE", profile_key)
        if row is None:  # pragma: no cover - ensured above
            raise RuntimeError("resident presence row disappeared")
        was_awake = bool(row["awake"])
        if was_awake:
            await conn.execute(
                """
                UPDATE resident_presence SET
                    awake=FALSE, suspended_at=$2, last_awake_at=$2, resumed_at=NULL,
                    suspend_reason=$3, updated_at=now()
                WHERE profile_key=$1
                """,
                profile_key,
                when,
                note,
            )
        else:
            await conn.execute(
                """
                UPDATE resident_presence SET
                    suspend_reason=CASE WHEN $2<>'' THEN $2 ELSE suspend_reason END,
                    updated_at=now()
                WHERE profile_key=$1
                """,
                profile_key,
                note,
            )
        updated = await conn.fetchrow(_SELECT, profile_key)
    if updated is None:  # pragma: no cover - updated above
        raise RuntimeError("resident presence row disappeared")
    if was_awake:
        log_event("resident.presence.suspended", reason=note)
    return _from_row(updated, profile_key)


async def mark_reflection(
    *,
    now: datetime | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> None:
    """Record that a bounded self-model reflection was actually written."""
    await _mark("last_reflection_at", now=now, profile_key=profile_key)


async def mark_initiative(
    *,
    now: datetime | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> None:
    """Record that a grounded initiative event was actually recorded."""
    await _mark("last_initiative_at", now=now, profile_key=profile_key)


async def _mark(
    column: str,
    *,
    now: datetime | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
) -> None:
    if column not in {"last_reflection_at", "last_initiative_at"}:
        raise ValueError("unknown presence timestamp")
    target = _target()
    if target is None:
        return
    when = _when(now)
    await target.execute(
        f"INSERT INTO resident_presence (profile_key, interval_seconds, {column}) "
        "VALUES ($1, $2, $3) ON CONFLICT (profile_key) DO UPDATE SET "
        f"{column}=EXCLUDED.{column}, updated_at=now()",
        profile_key,
        DEFAULT_INTERVAL_SECONDS,
        when,
    )


async def offline_gap(
    now: datetime | None = None, *, profile_key: str = DEFAULT_PROFILE_KEY
) -> OfflineGap | None:
    """The most recent completed gap, or the currently open one."""
    current = await load(profile_key)
    return _gap(current, _when(now))


async def _resting(profile_key: str, now: datetime) -> bool:
    """A rest is a chosen schedule, never evidence of downtime."""
    target = _target()
    if target is None:
        return False
    row = await target.fetchrow(
        """
        SELECT l.enabled, l.next_at, p.paused,
               latest.status AS last_status, latest.expires_at AS last_expires_at
        FROM resident_life l JOIN resident_profile p USING (profile_key)
        LEFT JOIN LATERAL (
            SELECT status, expires_at FROM resident_life_runs
            WHERE profile_key=l.profile_key
            ORDER BY started_at DESC, id DESC LIMIT 1
        ) latest ON TRUE
        WHERE l.profile_key=$1
        """,
        profile_key,
    )
    if row is None or not row["enabled"] or row["paused"]:
        return False
    if row["last_status"] == "running" and (
        row["last_expires_at"] is None or row["last_expires_at"] > now
    ):
        return False
    return bool(row["next_at"] is not None and row["next_at"] > now)


async def status(
    *, now: datetime | None = None, profile_key: str = DEFAULT_PROFILE_KEY
) -> dict[str, Any]:
    """Wire-safe presence view for ``resident.status`` and ``life.presence``."""
    when = _when(now)
    # The durable presence row and the latest personal cycle are independent.
    current, resting = await asyncio.gather(load(profile_key), _resting(profile_key, when))
    gap = _gap(current, when)
    missed = gap.missed_cycles if gap is not None and gap.ongoing else current.missed_cycles
    reference = current.last_awake_at or current.last_tick_at
    elapsed = max(0, int((when - reference).total_seconds())) if reference is not None else None
    if not current.boot_id and current.epoch == 0:
        state = "dormant"
    elif not current.awake:
        state = "suspended"
    else:
        state = "resting" if resting else "awake"
    return {
        "state": state,
        "awake": current.awake,
        "resting": resting,
        "bootId": current.boot_id or None,
        "epoch": current.epoch,
        "intervalSeconds": current.interval_seconds,
        "lastTickAt": _iso(current.last_tick_at),
        "lastAwakeAt": _iso(current.last_awake_at),
        "suspendedAt": _iso(current.suspended_at),
        "resumedAt": _iso(current.resumed_at),
        "elapsedSeconds": elapsed,
        "missedCycles": missed,
        "missedCyclesTotal": current.missed_cycles_total,
        "lastReflectionAt": _iso(current.last_reflection_at),
        "lastInitiativeAt": _iso(current.last_initiative_at),
        "suspendReason": current.suspend_reason,
        "offlineGap": gap.as_dict() if gap is not None else None,
    }


def context_line(
    current: Presence,
    *,
    now: datetime | None = None,
    max_chars: int = CONTEXT_MAX_CHARS,
) -> str:
    """A bounded, honest sentence about the most recent absence."""
    when = _when(now)
    gap = _gap(current, when)
    if gap is None or gap.seconds < MIN_CONTEXT_GAP_SECONDS:
        return ""
    if gap.ongoing:
        text = (
            f"You have been unavailable since {_stamp(gap.start)}; "
            f"{_missed_phrase(gap.missed_cycles)} so far. Do not describe activity "
            "during that gap."
        )
    else:
        if current.resumed_at is None or when - current.resumed_at > CONTEXT_WINDOW:
            return ""
        text = (
            f"You were unavailable from {_stamp(gap.start)} to {_stamp(gap.end)}; "
            f"{_missed_phrase(gap.missed_cycles)}. No scheduled work ran during that "
            "gap; do not describe activity from it."
        )
    return text[: max(1, int(max_chars))]


async def context(*, now: datetime | None = None, max_chars: int = CONTEXT_MAX_CHARS) -> str:
    """Load and render the bounded presence line for the resident prompt."""
    return context_line(await load(), now=now, max_chars=max_chars)
