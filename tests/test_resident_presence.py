"""Durable temporal presence: starts, gaps, rest, and honest recovery."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

from machina.resident import daemon as daemon_module
from machina.resident import life, presence, reflection, self_model, store


@pytest_asyncio.fixture
async def maki_presence(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    db_module = importlib.import_module("machina.db.connection")
    usage_module = importlib.import_module("machina.core.usage")
    monkeypatch.setattr(db_module, "db", database)
    monkeypatch.setattr(usage_module, "db", database)
    for module in (life, store, self_model, reflection, presence):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.setattr("machina.resident.initiative.db", database)
    monkeypatch.setattr("machina.resident.rsi.db", database)
    monkeypatch.setattr(life, "workspace", lambda: tmp_path / "personal")
    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        model="deepseek-chat",
        provider="deepseek",
    )
    await store.update_profile(session_id=str(session.id))
    await life.configure(True)

    async def ensure_session():
        return await store.get_profile(), session

    monkeypatch.setattr("machina.resident.runtime.ensure_session", ensure_session)
    gateway = SimpleNamespace(
        turn_running=lambda _session_id: False,
        provider="deepseek",
        model="deepseek-chat",
    )
    return database, session, gateway


async def _stop(service: daemon_module.ResidentDaemon) -> None:
    task = service.stop()
    if task is not None:
        await task


@pytest.mark.asyncio
async def test_daemon_start_tick_and_stop_are_recorded(maki_presence, monkeypatch):
    database, _, gateway = maki_presence
    calls: list[str] = []

    async def no_reflection():
        calls.append("reflection")
        return None

    async def dispatch(*_args, **_kwargs):
        calls.append("handoffs")
        return False

    async def idle(*_args, **_kwargs):
        calls.append("cycle")
        return False

    monkeypatch.setattr(daemon_module.reflection, "run", no_reflection)
    monkeypatch.setattr(daemon_module.project_handoffs, "dispatch_due", dispatch)
    monkeypatch.setattr(daemon_module.life, "cycle", idle)

    service = daemon_module.ResidentDaemon(gateway, interval=60)
    service.start()
    try:
        async with asyncio.timeout(2):
            while service.last_tick is None:
                await asyncio.sleep(0.01)
    finally:
        await _stop(service)

    state = await presence.status()
    assert state["awake"] is False
    assert state["state"] == "suspended"
    assert state["epoch"] == 1
    assert state["lastTickAt"] is not None
    assert state["lastAwakeAt"] is not None
    assert state["suspendedAt"] is not None
    assert state["suspendReason"] == "heartbeat_stopped"
    assert calls == ["reflection", "handoffs", "cycle"]

    row = await database.fetchrow(
        "SELECT epoch, awake, last_tick_at, suspended_at FROM resident_presence"
    )
    assert row["epoch"] == 1
    assert row["awake"] is False
    assert row["last_tick_at"] is not None
    assert row["suspended_at"] is not None
    assert (await life.status())["presence"]["state"] == "suspended"


@pytest.mark.asyncio
async def test_restart_gap_counts_missed_cycles_and_renders_bounded_context(maki_presence):
    _, _, _ = maki_presence
    start = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
    first = await presence.mark_started(now=start, interval_seconds=300)
    assert first.awake is True
    assert first.epoch == 1

    await presence.suspended(now=start + timedelta(minutes=5), reason="gateway_stopped")
    resumed = await presence.mark_started(now=start + timedelta(minutes=35), interval_seconds=300)
    assert resumed.awake is True
    assert resumed.epoch == 2
    assert resumed.boot_id != first.boot_id
    assert resumed.suspended_at == start + timedelta(minutes=5)
    assert resumed.resumed_at == start + timedelta(minutes=35)
    assert resumed.missed_cycles == 6
    assert resumed.missed_cycles_total == 6

    gap = await presence.offline_gap(now=start + timedelta(minutes=35))
    assert gap is not None
    assert gap.ongoing is False
    assert gap.seconds == 1_800
    assert gap.missed_cycles == 6

    line = await presence.context(now=start + timedelta(minutes=35))
    assert "You were unavailable from" in line
    assert "6 scheduled cycles did not run" in line
    assert "do not describe activity from it" in line
    assert len(line.encode()) <= presence.CONTEXT_MAX_CHARS

    later = start + timedelta(minutes=35, hours=25)
    assert presence.context_line(resumed, now=later) == ""


@pytest.mark.asyncio
async def test_tick_detects_a_gap_without_a_clean_stop(maki_presence):
    _, _, _ = maki_presence
    start = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    await presence.mark_started(now=start, interval_seconds=300)
    healthy = await presence.tick(now=start + timedelta(minutes=5), interval_seconds=300)
    assert healthy.awake is True
    assert healthy.missed_cycles == 0

    slept = await presence.tick(now=start + timedelta(minutes=35), interval_seconds=300)
    assert slept.awake is True
    assert slept.missed_cycles == 6
    gap = await presence.offline_gap(now=start + timedelta(minutes=35))
    assert gap is not None
    assert gap.start == start + timedelta(minutes=5)
    assert gap.end == start + timedelta(minutes=35)
    assert gap.ongoing is False
    assert gap.missed_cycles == 6

    after = await presence.tick(now=start + timedelta(minutes=37), interval_seconds=300)
    assert after.missed_cycles == 6  # a short healthy tick does not reset the gap


@pytest.mark.asyncio
async def test_heartbeat_work_time_is_not_an_offline_gap(maki_presence):
    _, _, _ = maki_presence
    start = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    await presence.mark_started(now=start, interval_seconds=300)
    await presence.tick(completed=False, now=start + timedelta(minutes=5))
    await presence.finish_tick(now=start + timedelta(minutes=10))  # five minutes of work

    after_wait = await presence.tick(completed=False, now=start + timedelta(minutes=15))
    assert after_wait.awake is True
    assert after_wait.missed_cycles == 0
    assert await presence.offline_gap(now=start + timedelta(minutes=15)) is None


@pytest.mark.asyncio
async def test_incomplete_resume_is_not_counted_twice(maki_presence):
    _, _, _ = maki_presence
    start = datetime(2026, 11, 28, 16, 0, tzinfo=UTC)
    await presence.mark_started(now=start, interval_seconds=300)
    await presence.finish_tick(now=start + timedelta(minutes=5))
    await presence.suspended(now=start + timedelta(minutes=10))

    first = await presence.tick(completed=False, now=start + timedelta(minutes=40))
    assert first.missed_cycles == 6
    assert first.missed_cycles_total == 6
    second = await presence.tick(completed=False, now=start + timedelta(minutes=45))
    assert second.missed_cycles == 6
    assert second.missed_cycles_total == 6


@pytest.mark.asyncio
async def test_resident_context_includes_the_recent_gap(maki_presence):
    _, session, _ = maki_presence
    now = datetime.now(UTC)
    await presence.mark_started(now=now - timedelta(hours=2), interval_seconds=300)
    await presence.suspended(now=now - timedelta(hours=1))
    await presence.mark_started(now=now, interval_seconds=300)

    context = await store.resident_context_block(str(session.id))
    assert "You were unavailable from" in context
    assert "12 scheduled cycles did not run" in context
    assert "do not describe activity from it" in context


@pytest.mark.asyncio
async def test_resume_recovers_due_personal_work_without_inventing_activity(
    maki_presence, monkeypatch
):
    database, _, gateway = maki_presence
    now = datetime.now(UTC)
    due = now - timedelta(hours=4)
    await database.execute(
        "UPDATE resident_life SET next_at=$1 WHERE profile_key=$2", due, "default"
    )
    await presence.mark_started(now=now - timedelta(hours=2), interval_seconds=300)
    await presence.suspended(now=now - timedelta(hours=2) + timedelta(minutes=5))

    next_at_before = await database.fetchval(
        "SELECT next_at FROM resident_life WHERE profile_key='default'"
    )
    runs_before = await database.fetchval("SELECT count(*) FROM resident_life_runs")
    completed_before = (await self_model.load()).reflection["completedCycles"]

    resumed = await presence.mark_started(now=now, interval_seconds=300)
    assert resumed.awake is True
    assert resumed.missed_cycles == 23  # two hours of five-minute presence checks
    assert (
        await database.fetchval("SELECT next_at FROM resident_life WHERE profile_key='default'")
        == next_at_before
    )
    assert await database.fetchval("SELECT count(*) FROM resident_life_runs") == runs_before
    state = await life.status()
    assert state["recent"] == []
    assert state["presence"]["awake"] is True
    assert (await self_model.load()).reflection["completedCycles"] == completed_before

    calls: list[int] = []

    async def recover_one(*_args, **_kwargs):
        assert await life.due(life._clock())
        calls.append(1)
        return True

    async def no_reflection():
        return None

    async def dispatch(*_args, **_kwargs):
        return False

    monkeypatch.setattr(daemon_module.life, "cycle", recover_one)
    monkeypatch.setattr(daemon_module.reflection, "run", no_reflection)
    monkeypatch.setattr(daemon_module.project_handoffs, "dispatch_due", dispatch)
    await daemon_module.ResidentDaemon(gateway).tick()

    assert calls == [1]  # one due opportunity, not one replay per missed check
    assert await database.fetchval("SELECT count(*) FROM resident_life_runs") == runs_before


@pytest.mark.asyncio
async def test_suspended_and_resting_are_distinct(maki_presence):
    database, _, _ = maki_presence
    now = datetime.now(UTC)
    await database.execute(
        """
        INSERT INTO resident_life_runs
            (id, profile_key, status, budget_day, reserved_tokens,
             reserved_cost_micros, reserved_bytes, started_at, expires_at, finished_at)
        VALUES ($1, 'default', 'rested', current_date, 0, 0, 0, $2, $3, $2)
        """,
        uuid.uuid4(),
        now - timedelta(minutes=5),
        now + timedelta(minutes=5),
    )
    await database.execute(
        "UPDATE resident_life SET next_at=$1 WHERE profile_key='default'",
        now + timedelta(hours=3),
    )
    await presence.mark_started(now=now, interval_seconds=300)

    resting = await presence.status(now=now)
    assert resting["awake"] is True
    assert resting["resting"] is True
    assert resting["state"] == "resting"
    assert resting["offlineGap"] is None

    await presence.suspended(now=now + timedelta(minutes=10), reason="operator_pause")
    stopped = await presence.status(now=now + timedelta(minutes=20))
    assert stopped["awake"] is False
    assert stopped["resting"] is True  # the chosen rest window did not become activity
    assert stopped["state"] == "suspended"
    assert stopped["missedCycles"] == 2  # ten ongoing minutes at a five-minute interval
    assert stopped["suspendReason"] == "operator_pause"
    assert stopped["offlineGap"]["ongoing"] is True
    assert stopped["offlineGap"]["seconds"] == 600
    assert (await database.fetchval("SELECT count(*) FROM resident_life_runs")) == 1
    assert (await life.status())["state"] == "resting"


@pytest.mark.asyncio
async def test_presence_steps_preserve_reflection_and_initiative(maki_presence, monkeypatch):
    _, session, gateway = maki_presence
    calls: list[str] = []

    async def tick(**_kwargs):
        calls.append("presence.tick")

    async def finish_tick(**_kwargs):
        calls.append("presence.finish")

    async def mark_reflection(**_kwargs):
        calls.append("presence.reflection")

    async def reflect():
        calls.append("reflection")
        return {"summary": "A recorded reflection."}

    async def dispatch(*_args, **_kwargs):
        calls.append("handoffs")
        return False

    async def cycle(*_args, **_kwargs):
        calls.append("cycle")
        return False

    monkeypatch.setattr(daemon_module.presence, "tick", tick)
    monkeypatch.setattr(daemon_module.presence, "finish_tick", finish_tick)
    monkeypatch.setattr(daemon_module.presence, "mark_reflection", mark_reflection)
    monkeypatch.setattr(daemon_module.reflection, "run", reflect)
    monkeypatch.setattr(daemon_module.project_handoffs, "dispatch_due", dispatch)
    monkeypatch.setattr(daemon_module.life, "cycle", cycle)
    await daemon_module.ResidentDaemon(gateway).tick()
    assert calls == [
        "presence.tick",
        "reflection",
        "presence.reflection",
        "handoffs",
        "cycle",
        "presence.finish",
    ]

    async def record(_goal, **_kwargs):
        calls.append("initiative")
        return SimpleNamespace(event_id="event-1")

    async def mark_initiative(**_kwargs):
        calls.append("presence.initiative")

    monkeypatch.setattr(daemon_module.initiative, "record_commitment", record)
    monkeypatch.setattr(daemon_module.presence, "mark_initiative", mark_initiative)
    service = daemon_module.ResidentDaemon(gateway)
    await service._share_commitment_result(
        session,
        {"id": "goal-1"},
        SimpleNamespace(session_id="worker-1", status="complete"),
    )
    assert calls[-2:] == ["initiative", "presence.initiative"]
