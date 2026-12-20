"""Hard per-day budget envelopes, cooldowns, and reservations for Maki.

Every autonomous resident action passes one durable admission gate before it
can touch the outside world: personal cycles, commitments that carry a budget,
channel prompts, outbound channel sends, handoffs, desktop actions and
connector resolutions. The gate is a single PostgreSQL transaction holding an
advisory lock plus the budget row:

    day (UTC) usage: tokens, estimated cost (micros), actions, storage bytes

Admission denies when the envelope is disabled, any dimension would be
exceeded, a cooldown key is still cooling down, the resident is paused, or a
required private vault is unavailable. Denials are decisions, not exceptions;
callers raise ``BudgetDenied`` and emit a denied receipt. Infrastructure errors
(DB unreachable, bad state) fail closed: nothing is admitted.

Reservations are durable rows. ``settle`` adjusts a reservation to actual
measured values (adds overage to usage so the next admission denies; refunds
unused allowance), and ``release`` refunds a reservation that provably had no
effect. A crash leaves the reservation counted, so a restart cannot reset
spend.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

DEFAULT_PROFILE_KEY = "default"

DEFAULT_DAILY_TOKENS = 200_000
DEFAULT_DAILY_COST_MICROS = 2_000_000  # $2.00 conservative admission
DEFAULT_DAILY_ACTIONS = 500
DEFAULT_DAILY_STORAGE_BYTES = 64 * 1024 * 1024
DEFAULT_COOLDOWN_SECONDS = 0

MAX_DAILY_TOKENS = 100_000_000
MAX_DAILY_COST_MICROS = 1_000_000_000
MAX_DAILY_ACTIONS = 1_000_000
MAX_DAILY_STORAGE_BYTES = 10 * 1024 * 1024 * 1024
MAX_COOLDOWN_SECONDS = 86_400

DEFAULT_LIMITS: dict[str, Any] = {
    "enabled": True,
    "daily_tokens": DEFAULT_DAILY_TOKENS,
    "daily_cost_micros": DEFAULT_DAILY_COST_MICROS,
    "daily_actions": DEFAULT_DAILY_ACTIONS,
    "daily_storage_bytes": DEFAULT_DAILY_STORAGE_BYTES,
    "cooldown_seconds": DEFAULT_COOLDOWN_SECONDS,
}


class BudgetUnavailable(RuntimeError):
    """The budget store cannot be consulted; callers must fail closed."""


class BudgetDenied(PermissionError):
    """Admission was denied by the budget envelope, cooldown, pause, or vault."""

    def __init__(self, reason: str, snapshot: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.snapshot = snapshot or {}

    def __str__(self) -> str:
        return self.reason


@dataclass(frozen=True)
class BudgetLimits:
    daily_tokens: int
    daily_cost_micros: int
    daily_actions: int
    daily_storage_bytes: int
    cooldown_seconds: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "dailyTokens": self.daily_tokens,
            "dailyCostMicros": self.daily_cost_micros,
            "dailyActions": self.daily_actions,
            "dailyStorageBytes": self.daily_storage_bytes,
            "cooldownSeconds": self.cooldown_seconds,
        }


@dataclass(frozen=True)
class BudgetUsage:
    tokens: int = 0
    cost_micros: int = 0
    actions: int = 0
    storage_bytes: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "tokens": self.tokens,
            "costMicros": self.cost_micros,
            "actions": self.actions,
            "storageBytes": self.storage_bytes,
        }


@dataclass(frozen=True)
class BudgetRequest:
    tokens: int = 0
    cost_micros: int = 0
    actions: int = 1
    storage_bytes: int = 0
    action_key: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "tokens": self.tokens,
            "costMicros": self.cost_micros,
            "actions": self.actions,
            "storageBytes": self.storage_bytes,
            "actionKey": self.action_key,
        }


# ─── Pure decision kernel (mirrored in Lean + conformance fixtures) ─────────


def within_limits(limits: BudgetLimits, usage: BudgetUsage, request: BudgetRequest) -> bool:
    """True iff all four daily dimensions fit without exceeding the envelope."""
    return (
        usage.tokens + request.tokens <= limits.daily_tokens
        and usage.cost_micros + request.cost_micros <= limits.daily_cost_micros
        and usage.actions + request.actions <= limits.daily_actions
        and usage.storage_bytes + request.storage_bytes <= limits.daily_storage_bytes
    )


def denial_reason(
    limits: BudgetLimits,
    usage: BudgetUsage,
    request: BudgetRequest,
    *,
    enabled: bool = True,
    cooldown_active: bool = False,
    paused: bool = False,
    vault_ready: bool = True,
) -> str:
    """Deterministic denial reason, or ``"ok"`` when admission is allowed.

    Order is fixed so receipts and tests are reproducible:
    paused -> disabled -> vault -> cooldown -> tokens -> cost -> actions -> storage.
    """
    if paused:
        return "resident_paused"
    if not enabled:
        return "budget_disabled"
    if not vault_ready:
        return "vault_unavailable"
    if cooldown_active and request.actions > 0 and request.action_key:
        return "cooldown_active"
    if usage.tokens + request.tokens > limits.daily_tokens:
        return "token_budget_exhausted"
    if usage.cost_micros + request.cost_micros > limits.daily_cost_micros:
        return "cost_budget_exhausted"
    if usage.actions + request.actions > limits.daily_actions:
        return "action_budget_exhausted"
    if usage.storage_bytes + request.storage_bytes > limits.daily_storage_bytes:
        return "storage_budget_exhausted"
    return "ok"


def apply_charge(usage: BudgetUsage, request: BudgetRequest) -> BudgetUsage:
    return BudgetUsage(
        tokens=usage.tokens + request.tokens,
        cost_micros=usage.cost_micros + request.cost_micros,
        actions=usage.actions + request.actions,
        storage_bytes=usage.storage_bytes + request.storage_bytes,
    )


def remaining(limits: BudgetLimits, usage: BudgetUsage) -> dict[str, int]:
    return {
        "tokens": max(0, limits.daily_tokens - usage.tokens),
        "costMicros": max(0, limits.daily_cost_micros - usage.cost_micros),
        "actions": max(0, limits.daily_actions - usage.actions),
        "storageBytes": max(0, limits.daily_storage_bytes - usage.storage_bytes),
    }


def next_utc_midnight(now: datetime) -> datetime:
    day = now.astimezone(UTC).date()
    return datetime.combine(day + timedelta(days=1), time.min, UTC)


def validate_limit_update(
    *,
    daily_tokens: int | None = None,
    daily_cost_micros: int | None = None,
    daily_actions: int | None = None,
    daily_storage_bytes: int | None = None,
    cooldown_seconds: int | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Validate operator budget changes; raises ValueError on malformed input."""
    out: dict[str, Any] = {}
    checks = (
        ("daily_tokens", daily_tokens, 0, MAX_DAILY_TOKENS),
        ("daily_cost_micros", daily_cost_micros, 0, MAX_DAILY_COST_MICROS),
        ("daily_actions", daily_actions, 0, MAX_DAILY_ACTIONS),
        ("daily_storage_bytes", daily_storage_bytes, 0, MAX_DAILY_STORAGE_BYTES),
        ("cooldown_seconds", cooldown_seconds, 0, MAX_COOLDOWN_SECONDS),
    )
    for name, value, minimum, maximum in checks:
        if value is None:
            continue
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
        out[name] = value
    if enabled is not None:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        out["enabled"] = enabled
    return out


def limit_row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "enabled": bool(row["enabled"]),
        "daily_tokens": int(row["daily_tokens"]),
        "daily_cost_micros": int(row["daily_cost_micros"]),
        "daily_actions": int(row["daily_actions"]),
        "daily_storage_bytes": int(row["daily_storage_bytes"]),
        "cooldown_seconds": int(row["cooldown_seconds"]),
    }


def _limits_from(settings: dict[str, Any]) -> BudgetLimits:
    return BudgetLimits(
        daily_tokens=int(settings["daily_tokens"]),
        daily_cost_micros=int(settings["daily_cost_micros"]),
        daily_actions=int(settings["daily_actions"]),
        daily_storage_bytes=int(settings["daily_storage_bytes"]),
        cooldown_seconds=int(settings.get("cooldown_seconds") or 0),
    )


def _usage_from(row: Any) -> BudgetUsage:
    if row is None:
        return BudgetUsage()
    return BudgetUsage(
        tokens=int(row["tokens"]),
        cost_micros=int(row["cost_micros"]),
        actions=int(row["actions"]),
        storage_bytes=int(row["storage_bytes"]),
    )


def _snapshot(
    *,
    day: date,
    settings: dict[str, Any],
    usage: BudgetUsage,
    action_key: str = "",
    cooldown_until: str | None = None,
) -> dict[str, Any]:
    limits = _limits_from(settings)
    return {
        "available": True,
        "day": day.isoformat(),
        "enabled": bool(settings["enabled"]),
        "limits": {**limits.as_dict(), "enabled": bool(settings["enabled"])},
        "usage": usage.as_dict(),
        "remaining": remaining(limits, usage),
        "actionKey": action_key,
        "cooldownUntil": cooldown_until,
    }


# ─── DB-facing operations ───────────────────────────────────────────────────


def _database() -> Any:
    from machina.db.connection import db

    return db


@contextlib.asynccontextmanager
async def _acquire(conn: Any):
    """Yield a connection from a Database pool or use an asyncpg Connection directly."""
    if hasattr(conn, "acquire"):
        async with conn.acquire() as acquired:
            yield acquired
    else:
        yield conn


def _require_connection(connection: Any) -> Any:
    conn = connection if connection is not None else _database()
    if conn is None or not getattr(conn, "connected", True):
        raise BudgetUnavailable("budget store is unavailable")
    return conn


async def _ensure_limits_row(conn: Any, profile_key: str) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM resident_budgets WHERE profile_key=$1", profile_key)
    if row is None:
        await conn.execute(
            """INSERT INTO resident_budgets
               (profile_key, enabled, daily_tokens, daily_cost_micros, daily_actions,
                daily_storage_bytes, cooldown_seconds)
               VALUES ($1, TRUE, $2, $3, $4, $5, $6)
               ON CONFLICT (profile_key) DO NOTHING""",
            profile_key,
            DEFAULT_DAILY_TOKENS,
            DEFAULT_DAILY_COST_MICROS,
            DEFAULT_DAILY_ACTIONS,
            DEFAULT_DAILY_STORAGE_BYTES,
            DEFAULT_COOLDOWN_SECONDS,
        )
        row = await conn.fetchrow(
            "SELECT * FROM resident_budgets WHERE profile_key=$1", profile_key
        )
    if row is None:  # pragma: no cover - database contract violation
        raise BudgetUnavailable("budget envelope could not be created")
    return limit_row_to_dict(row)


async def get_limits(
    *, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None
) -> dict[str, Any]:
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            return await _ensure_limits_row(acquired, profile_key)
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget store read failed: {type(error).__name__}") from error


async def snapshot_or_unavailable(
    *, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None, now: datetime | None = None
) -> dict[str, Any]:
    """Read-only snapshot for receipts; never writes and never raises."""
    try:
        conn = connection if connection is not None else _database()
        if conn is None or not getattr(conn, "connected", True):
            return {"available": False, "reason": "budget store unavailable"}
        moment = now or datetime.now(UTC)
        day = moment.astimezone(UTC).date()
        limits_row = await conn.fetchrow(
            "SELECT * FROM resident_budgets WHERE profile_key=$1", profile_key
        )
        settings = limit_row_to_dict(limits_row) if limits_row is not None else dict(DEFAULT_LIMITS)
        usage_row = await conn.fetchrow(
            "SELECT tokens, cost_micros, actions, storage_bytes FROM resident_budget_usage "
            "WHERE profile_key=$1 AND day=$2",
            profile_key,
            day,
        )
        return _snapshot(day=day, settings=settings, usage=_usage_from(usage_row))
    except Exception as error:
        return {"available": False, "reason": f"budget snapshot failed: {type(error).__name__}"}


async def get_status(
    *, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None, now: datetime | None = None
) -> dict[str, Any]:
    """Current envelope + today's usage for operator status."""
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            settings = await _ensure_limits_row(acquired, profile_key)
            moment = now or datetime.now(UTC)
            day = moment.astimezone(UTC).date()
            usage_row = await acquired.fetchrow(
                "SELECT tokens, cost_micros, actions, storage_bytes FROM resident_budget_usage "
                "WHERE profile_key=$1 AND day=$2",
                profile_key,
                day,
            )
            return _snapshot(day=day, settings=settings, usage=_usage_from(usage_row))
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget store read failed: {type(error).__name__}") from error


async def set_limits(
    *,
    profile_key: str = DEFAULT_PROFILE_KEY,
    daily_tokens: int | None = None,
    daily_cost_micros: int | None = None,
    daily_actions: int | None = None,
    daily_storage_bytes: int | None = None,
    cooldown_seconds: int | None = None,
    enabled: bool | None = None,
    connection: Any = None,
) -> dict[str, Any]:
    """Operator-only envelope update. Callers must enforce operator local auth."""
    changes = validate_limit_update(
        daily_tokens=daily_tokens,
        daily_cost_micros=daily_cost_micros,
        daily_actions=daily_actions,
        daily_storage_bytes=daily_storage_bytes,
        cooldown_seconds=cooldown_seconds,
        enabled=enabled,
    )
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            await acquired.execute(
                "SELECT pg_advisory_xact_lock(hashtext('machina.resident.budgets'))"
            )
            current = await _ensure_limits_row(acquired, profile_key)
            if not changes:
                return current
            merged = {**current, **changes}
            updated = await acquired.fetchrow(
                """UPDATE resident_budgets
                   SET enabled=$2, daily_tokens=$3, daily_cost_micros=$4, daily_actions=$5,
                       daily_storage_bytes=$6, cooldown_seconds=$7, updated_at=now()
                   WHERE profile_key=$1
                   RETURNING *""",
                profile_key,
                merged["enabled"],
                merged["daily_tokens"],
                merged["daily_cost_micros"],
                merged["daily_actions"],
                merged["daily_storage_bytes"],
                merged["cooldown_seconds"],
            )
            return limit_row_to_dict(updated)
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget store update failed: {type(error).__name__}") from error


def _vault_ready() -> bool:
    try:
        from machina.resident import vault

        return vault.Vault().available()
    except Exception:
        return False


async def reserve(
    kind: str,
    *,
    action_key: str = "",
    tokens: int = 0,
    cost_micros: int = 0,
    actions: int = 1,
    storage_bytes: int = 0,
    cooldown_seconds: int | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
    connection: Any = None,
    require_unpaused: bool = False,
    require_vault: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically admit or deny one action against the daily envelope.

    Returns ``{"allowed": bool, "reason": str, "reservationId": str|None,
    "snapshot": {...}}``. Raises ``BudgetUnavailable`` when the durable store
    cannot be consulted — callers must treat that as a denial.
    """
    for name, value in (
        ("tokens", tokens),
        ("cost_micros", cost_micros),
        ("actions", actions),
        ("storage_bytes", storage_bytes),
    ):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if cooldown_seconds is not None and (type(cooldown_seconds) is not int or cooldown_seconds < 0):
        raise ValueError("cooldown_seconds must be a non-negative integer")
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            await acquired.execute(
                "SELECT pg_advisory_xact_lock(hashtext('machina.resident.budgets'))"
            )
            settings = await _ensure_limits_row(acquired, profile_key)
            moment = now or datetime.now(UTC)
            day = moment.astimezone(UTC).date()
            paused = False
            if require_unpaused:
                row = await acquired.fetchrow(
                    "SELECT paused FROM resident_profile WHERE profile_key=$1", profile_key
                )
                paused = bool(row["paused"]) if row is not None else True
            usage = _usage_from(
                await acquired.fetchrow(
                    "SELECT tokens, cost_micros, actions, storage_bytes FROM resident_budget_usage "
                    "WHERE profile_key=$1 AND day=$2",
                    profile_key,
                    day,
                )
            )
            effective_cooldown = (
                int(settings["cooldown_seconds"])
                if cooldown_seconds is None
                else int(cooldown_seconds)
            )
            cooldown_until = None
            cooldown_active = False
            if action_key and effective_cooldown > 0:
                cooldown_row = await acquired.fetchrow(
                    "SELECT next_allowed_at, next_allowed_at > $3 AS active "
                    "FROM resident_cooldowns WHERE profile_key=$1 AND action_key=$2",
                    profile_key,
                    action_key,
                    moment,
                )
                if cooldown_row is not None and bool(cooldown_row["active"]):
                    cooldown_active = True
                    value = cooldown_row["next_allowed_at"]
                    cooldown_until = (
                        value.isoformat() if isinstance(value, datetime) else str(value)
                    )
            vault_ready = (not require_vault) or _vault_ready()
            request = BudgetRequest(
                tokens=tokens,
                cost_micros=cost_micros,
                actions=actions,
                storage_bytes=storage_bytes,
                action_key=action_key,
            )
            limits = _limits_from(settings)
            reason = denial_reason(
                limits,
                usage,
                request,
                enabled=bool(settings["enabled"]),
                cooldown_active=cooldown_active,
                paused=paused,
                vault_ready=vault_ready,
            )
            if reason != "ok":
                return {
                    "allowed": False,
                    "reason": reason,
                    "reservationId": None,
                    "snapshot": _snapshot(
                        day=day,
                        settings=settings,
                        usage=usage,
                        action_key=action_key,
                        cooldown_until=cooldown_until,
                    ),
                }
            if require_vault:
                # The vault must also be writable, not merely present.
                try:
                    from machina.resident import vault as vault_module

                    vault_module.Vault().require_ready()
                except Exception:
                    return {
                        "allowed": False,
                        "reason": "vault_unavailable",
                        "reservationId": None,
                        "snapshot": _snapshot(
                            day=day, settings=settings, usage=usage, action_key=action_key
                        ),
                    }
            after = apply_charge(usage, request)
            await acquired.execute(
                """INSERT INTO resident_budget_usage
                   (profile_key, day, tokens, cost_micros, actions, storage_bytes, updated_at)
                   VALUES ($1,$2,$3,$4,$5,$6,now())
                   ON CONFLICT (profile_key, day) DO UPDATE SET
                       tokens=EXCLUDED.tokens, cost_micros=EXCLUDED.cost_micros,
                       actions=EXCLUDED.actions, storage_bytes=EXCLUDED.storage_bytes,
                       updated_at=now()""",
                profile_key,
                day,
                after.tokens,
                after.cost_micros,
                after.actions,
                after.storage_bytes,
            )
            reservation_id = uuid.uuid4()
            await acquired.execute(
                """INSERT INTO resident_budget_reservations
                   (id, profile_key, day, kind, action_key, tokens, cost_micros, actions,
                    storage_bytes, status)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'reserved')""",
                reservation_id,
                profile_key,
                day,
                str(kind)[:80],
                str(action_key)[:200],
                tokens,
                cost_micros,
                actions,
                storage_bytes,
            )
            if action_key and effective_cooldown > 0:
                until = moment + timedelta(seconds=effective_cooldown)
                await acquired.execute(
                    """INSERT INTO resident_cooldowns
                       (profile_key, action_key, next_allowed_at, updated_at)
                       VALUES ($1,$2,$3,now())
                       ON CONFLICT (profile_key, action_key) DO UPDATE SET
                           next_allowed_at=GREATEST(resident_cooldowns.next_allowed_at,
                                                    EXCLUDED.next_allowed_at),
                           updated_at=now()""",
                    profile_key,
                    action_key,
                    until,
                )
                cooldown_until = until.isoformat()
            return {
                "allowed": True,
                "reason": "ok",
                "reservationId": str(reservation_id),
                "snapshot": _snapshot(
                    day=day,
                    settings=settings,
                    usage=after,
                    action_key=action_key,
                    cooldown_until=cooldown_until,
                ),
            }
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget admission failed: {type(error).__name__}") from error


async def reserve_or_deny(**kwargs: Any) -> dict[str, Any]:
    """``reserve`` that raises ``BudgetDenied`` instead of returning denied."""
    result = await reserve(**kwargs)
    if not result.get("allowed"):
        raise BudgetDenied(str(result.get("reason") or "budget_denied"), result.get("snapshot"))
    return result


async def _load_reservation(conn: Any, reservation_id: str) -> Any:
    try:
        identifier = uuid.UUID(str(reservation_id))
    except (ValueError, TypeError):
        return None
    return await conn.fetchrow(
        "SELECT * FROM resident_budget_reservations WHERE id=$1 FOR UPDATE", identifier
    )


async def settle(
    reservation_id: str | None,
    *,
    actual_tokens: int | None = None,
    actual_cost_micros: int | None = None,
    actual_storage_bytes: int | None = None,
    connection: Any = None,
) -> bool:
    """Adjust a reservation to actual measured usage (overage counts against usage)."""
    if not reservation_id:
        return False
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            await acquired.execute(
                "SELECT pg_advisory_xact_lock(hashtext('machina.resident.budgets'))"
            )
            row = await _load_reservation(acquired, reservation_id)
            if row is None or row["status"] != "reserved":
                return False
            delta_tokens = (
                (int(actual_tokens) - int(row["tokens"])) if actual_tokens is not None else 0
            )
            delta_cost = (
                (int(actual_cost_micros) - int(row["cost_micros"]))
                if actual_cost_micros is not None
                else 0
            )
            delta_storage = (
                (int(actual_storage_bytes) - int(row["storage_bytes"]))
                if actual_storage_bytes is not None
                else 0
            )
            await acquired.execute(
                """UPDATE resident_budget_usage SET
                       tokens=GREATEST(0, tokens + $3),
                       cost_micros=GREATEST(0, cost_micros + $4),
                       storage_bytes=GREATEST(0, storage_bytes + $5),
                       updated_at=now()
                   WHERE profile_key=$1 AND day=$2""",
                row["profile_key"],
                row["day"],
                delta_tokens,
                delta_cost,
                delta_storage,
            )
            await acquired.execute(
                """UPDATE resident_budget_reservations SET
                       status='settled', settled_at=now(),
                       actual_tokens=COALESCE($2, tokens),
                       actual_cost_micros=COALESCE($3, cost_micros),
                       actual_storage_bytes=COALESCE($4, storage_bytes)
                   WHERE id=$1""",
                row["id"],
                int(actual_tokens) if actual_tokens is not None else None,
                int(actual_cost_micros) if actual_cost_micros is not None else None,
                int(actual_storage_bytes) if actual_storage_bytes is not None else None,
            )
            return True
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget settle failed: {type(error).__name__}") from error


async def release(reservation_id: str | None, *, connection: Any = None) -> bool:
    """Refund a reservation that provably produced no effect (idempotent)."""
    if not reservation_id:
        return False
    conn = _require_connection(connection)
    try:
        async with _acquire(conn) as acquired, acquired.transaction():
            await acquired.execute(
                "SELECT pg_advisory_xact_lock(hashtext('machina.resident.budgets'))"
            )
            row = await _load_reservation(acquired, reservation_id)
            if row is None or row["status"] != "reserved":
                return False
            await acquired.execute(
                """UPDATE resident_budget_usage SET
                       tokens=GREATEST(0, tokens - $3),
                       cost_micros=GREATEST(0, cost_micros - $4),
                       actions=GREATEST(0, actions - $5),
                       storage_bytes=GREATEST(0, storage_bytes - $6),
                       updated_at=now()
                   WHERE profile_key=$1 AND day=$2""",
                row["profile_key"],
                row["day"],
                int(row["tokens"]),
                int(row["cost_micros"]),
                int(row["actions"]),
                int(row["storage_bytes"]),
            )
            await acquired.execute(
                "UPDATE resident_budget_reservations SET status='released', settled_at=now() "
                "WHERE id=$1",
                row["id"],
            )
            return True
    except BudgetUnavailable:
        raise
    except Exception as error:
        raise BudgetUnavailable(f"budget release failed: {type(error).__name__}") from error


async def ensure_defaults(
    *, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None
) -> dict[str, Any]:
    """Create the default envelope if absent (called by operator bootstrap)."""
    return await get_limits(profile_key=profile_key, connection=connection)


def evaluate(
    limits: dict[str, Any],
    usage: dict[str, Any],
    request: dict[str, Any],
    *,
    enabled: bool = True,
    cooldown_active: bool = False,
    paused: bool = False,
    vault_ready: bool = True,
) -> dict[str, Any]:
    """Pure dict-based decision facade (used by CLI dry-run + conformance)."""
    parsed_limits = BudgetLimits(
        daily_tokens=int(limits.get("daily_tokens", 0)),
        daily_cost_micros=int(limits.get("daily_cost_micros", 0)),
        daily_actions=int(limits.get("daily_actions", 0)),
        daily_storage_bytes=int(limits.get("daily_storage_bytes", 0)),
        cooldown_seconds=int(limits.get("cooldown_seconds", 0)),
    )
    parsed_usage = BudgetUsage(
        tokens=int(usage.get("tokens", 0)),
        cost_micros=int(usage.get("cost_micros", 0)),
        actions=int(usage.get("actions", 0)),
        storage_bytes=int(usage.get("storage_bytes", 0)),
    )
    parsed_request = BudgetRequest(
        tokens=int(request.get("tokens", 0)),
        cost_micros=int(request.get("cost_micros", 0)),
        actions=int(request.get("actions", 1)),
        storage_bytes=int(request.get("storage_bytes", 0)),
        action_key=str(request.get("action_key", "")),
    )
    reason = denial_reason(
        parsed_limits,
        parsed_usage,
        parsed_request,
        enabled=enabled,
        cooldown_active=cooldown_active,
        paused=paused,
        vault_ready=vault_ready,
    )
    return {
        "allowed": reason == "ok",
        "reason": reason,
        "after": apply_charge(parsed_usage, parsed_request).as_dict(),
        "remaining": remaining(parsed_limits, parsed_usage),
    }
