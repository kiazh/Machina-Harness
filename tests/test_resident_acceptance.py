"""Acceptance harness for Maki's independent personal life.

These tests substitute deterministic controls for a real 24-hour idle run:

* a scripted model provider instead of a live LLM,
* a controllable ``life._clock`` instead of waiting real days,
* the disposable PostgreSQL fixture instead of the operator's database,
* a real second connection pool and fresh provider/daemon objects to simulate
  a process restart without inventing in-memory state.

The assertions are about mechanisms and durable evidence: saved artifacts,
run rows, self-model provenance, reflection cadence, initiative events, and
authority/lease boundaries.  Nothing here edits production code.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

from machina.resident import initiative, life, reflection, self_model, store

PROVIDER = "deepseek"
MODEL = "deepseek-chat"
USAGE = {"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175}


# ─── deterministic provider ─────────────────────────────────────────────────


@dataclass
class Script:
    """Ordered model replies shared by every provider instance."""

    replies: list[Any] = field(default_factory=list)
    calls: list[tuple[list[dict[str, str]], dict[str, Any]]] = field(default_factory=list)

    def add(self, *values: Any) -> None:
        self.replies.extend(values)

    def take(self, projection: dict[str, Any]) -> dict[str, Any]:
        assert self.replies, "personal cycle ran without a scripted reply"
        value = self.replies.pop(0)
        if callable(value):
            value = value(projection)
        if isinstance(value, BaseException):
            raise value
        assert isinstance(value, dict), f"scripted reply must be an object, got {type(value)!r}"
        return value


class ScriptedProvider:
    """A provider that returns scripted JSON and records every prompt."""

    model = MODEL
    provider_name = PROVIDER
    supports_thinking_toggle = False

    def __init__(self, script: Script) -> None:
        self._script = script

    async def complete(self, *, messages: list[dict[str, str]], **kwargs: Any) -> SimpleNamespace:
        self._script.calls.append((messages, kwargs))
        projection = json.loads(messages[-1]["content"])
        return SimpleNamespace(
            content=json.dumps(self._script.take(projection)),
            model=self.model,
            usage=dict(USAGE),
        )

    async def close(self) -> None:
        return None


# ─── harness ────────────────────────────────────────────────────────────────


def _patch_database(monkeypatch: Any, database: Any) -> None:
    """Point every resident module and the shared usage ledger at *database*."""
    for module_name in (
        "machina.db.connection",
        "machina.core.usage",
        "machina.core.session",
        "machina.resident.life",
        "machina.resident.store",
        "machina.resident.self_model",
        "machina.resident.initiative",
        "machina.resident.reflection",
        "machina.resident.rsi",
    ):
        module = importlib.import_module(module_name)
        monkeypatch.setattr(module, "db", database)


@dataclass
class ResidentHarness:
    database: Any
    session: Any
    script: Script
    workspace: Path
    monkeypatch: Any
    schema: str
    now: datetime

    def set_now(self, when: datetime) -> None:
        self.now = when

    def advance(self, **delta: Any) -> datetime:
        self.now = self.now + timedelta(**delta)
        return self.now

    async def make_due(self, when: datetime | None = None) -> None:
        self.now = when or self.now
        await self.database.execute(
            "UPDATE resident_life SET next_at=$1 WHERE profile_key=$2",
            self.now,
            life.PROFILE,
        )

    async def cycle(self) -> bool:
        return await life.cycle(self.session)

    async def status(self) -> dict[str, Any]:
        return await life.status()

    async def restart(self) -> Any:
        """Replace the database pool and force a fresh process view.

        The disposable fixture builds its pool with a private ``search_path``;
        a new pool must carry the same schema forward.  Closing the old pool
        proves later reads/writes really come from durable PostgreSQL rather
        than an in-process cache.
        """
        dsn = os.environ["MACHINA_TEST_DATABASE_URL"]
        replacement = importlib.import_module("machina.db.connection").Database(dsn)
        replacement._pool = await asyncpg.create_pool(
            dsn,
            min_size=1,
            max_size=2,
            server_settings={"search_path": self.schema + ",public"},
        )
        _patch_database(self.monkeypatch, replacement)
        previous = self.database
        self.database = replacement
        await previous.close()
        return replacement


@pytest_asyncio.fixture
async def resident(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    schema = await database.fetchval("SELECT current_schema()")
    _patch_database(monkeypatch, database)
    monkeypatch.setattr(life, "workspace", lambda: tmp_path / "personal")
    # Quiet hours are exercised explicitly; every other scenario runs awake.
    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))

    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        model=MODEL,
        provider=PROVIDER,
    )
    await store.update_profile(session_id=str(session.id))
    await life.configure(
        True,
        interval=4 * 60 * 60,
        tokens=1_000_000,
        cost=1_000_000,
        storage=8 * 1024 * 1024,
    )

    script = Script()
    monkeypatch.setattr(
        "machina.core.provider.get_provider", lambda **_kwargs: ScriptedProvider(script)
    )
    harness = ResidentHarness(
        database=database,
        session=session,
        script=script,
        workspace=tmp_path / "personal",
        monkeypatch=monkeypatch,
        schema=schema,
        now=datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0),
    )
    monkeypatch.setattr(life, "_clock", lambda: harness.now)
    await harness.make_due()
    try:
        yield harness
    finally:
        # ``restart`` replaces this pool; close whichever is current before the
        # disposable schema fixture is torn down.
        await harness.database.close()


# ─── helpers ────────────────────────────────────────────────────────────────


def _displayed(projection: dict[str, Any]) -> list[dict[str, Any]]:
    return list(projection.get("earlierProjects") or [])


def _assert_verified_artifacts(runs: list[dict[str, Any]]) -> None:
    for run in runs:
        if not run["artifact"]:
            continue
        path = life.workspace() / run["artifact"]
        assert path.is_file(), f"missing durable artifact {run['artifact']}"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == run["revision"]


async def _run_rows(database: Any) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in await database.fetch("SELECT * FROM resident_life_runs ORDER BY started_at, id")
    ]


async def _record_saved_outcome(
    resident: ResidentHarness,
    *,
    topic: str,
    text: str,
    when: datetime,
    action: str = "start",
    reflection: str = "",
    question: str = "",
    project_id: Any = None,
    project_status: str = "active",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Persist the same durable evidence a completed personal cycle writes."""
    if project_id is None:
        project_id = await resident.database.fetchval(
            """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
               VALUES (gen_random_uuid(),$1,$2,$3,$4) RETURNING id""",
            life.PROFILE,
            f"{topic} study",
            topic,
            project_status,
        )
    run_id = uuid.uuid4()
    artifact = f"{run_id}.md"
    resident.workspace.mkdir(parents=True, exist_ok=True)
    (resident.workspace / artifact).write_text(text, encoding="utf-8")
    revision = hashlib.sha256(text.encode()).hexdigest()
    await resident.database.execute(
        """INSERT INTO resident_life_runs
               (id,profile_key,project_id,status,budget_day,reserved_tokens,
                reserved_cost_micros,reserved_bytes,artifact,revision,observation,
                reflection,started_at,expires_at,finished_at)
           VALUES ($1,$2,$3,'completed',($4::timestamptz AT TIME ZONE 'UTC')::date,
                   0,0,$5,$6,$7,$8,$9,$4,$4,$4)""",
        run_id,
        life.PROFILE,
        project_id,
        when,
        len(text.encode()),
        artifact,
        revision,
        text[:300],
        reflection,
    )
    await self_model.apply_outcome(
        run_id,
        action,
        project_id=project_id,
        title=f"{topic} study",
        interest=topic,
        artifact=artifact,
        revision=revision,
        reflection=reflection,
        question=question,
        at=when,
    )
    return run_id, project_id


# ─── 1. multi-day idle run ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_multi_day_idle_run_advances_one_project_and_rests(resident):
    """Day 1 starts, day 2 continues, day 3 finishes, day 4 rests.

    The project's verified excerpt must reach the next prompt, artifacts must
    survive a restart, and the self-model must count only the real outcomes.
    """
    h = resident

    def start(projection):
        assert _displayed(projection) == []
        return {
            "action": "start",
            "title": "Folding study",
            "interest": "Geometry",
            "format": "md",
            "text": "Day 1: one fold makes a single crease.",
            "reflection": "The first crease is a clean observation.",
            "nextQuestion": "What happens after two folds?",
        }

    h.script.add(start)
    assert await h.cycle()
    first = await h.status()
    first_run = first["recent"][0]
    [project] = first["projects"]
    project_id = project["id"]
    assert first_run["status"] == "completed"
    assert first_run["project_id"] == project_id
    assert (life.workspace() / first_run["artifact"]).read_text() == (
        "Day 1: one fold makes a single crease."
    )
    assert first_run["artifact"].endswith(".md")
    _assert_verified_artifacts(first["recent"])

    # A process restart must not lose the artifact or the scheduled project.
    await h.restart()
    after_restart = await h.status()
    assert after_restart["projects"][0]["id"] == project_id
    assert after_restart["projects"][0]["status"] == "active"
    _assert_verified_artifacts(after_restart["recent"])

    # Day 2: continue only after the restored artifact is visible in the prompt.
    h.advance(days=1)

    def continue_(projection):
        [shown] = _displayed(projection)
        assert shown["id"] == project_id
        assert shown["lastArtifactStatus"] == "verified"
        assert "single crease" in shown["lastArtifactExcerpt"]
        assert shown["recordedEngagements"] == 1
        return {
            "action": "continue",
            "project": project_id,
            "format": "md",
            "text": "Day 2: the second fold crosses the first crease.",
            "reflection": "Crossing creases create a different structure.",
        }

    h.script.add(continue_)
    assert await h.cycle()
    second = await h.status()
    second_run = second["recent"][0]
    assert second_run["status"] == "completed"
    assert second_run["project_id"] == project_id
    assert "second fold" in second_run["observation"]
    assert second["projects"][0]["status"] == "active"
    _assert_verified_artifacts(second["recent"])
    assert "single crease" in h.script.calls[-1][0][1]["content"]

    # Day 3: finish with one more real artifact and an open question.
    h.advance(days=1)

    def finish(projection):
        [shown] = _displayed(projection)
        assert "second fold" in shown["lastArtifactExcerpt"]
        return {
            "action": "finish",
            "project": project_id,
            "format": "md",
            "text": "Day 3: a complete four-fold model.",
            "reflection": "The model is small but reproducible.",
            "nextQuestion": "Can the model be written as code?",
        }

    h.script.add(finish)
    assert await h.cycle()
    third = await h.status()
    third_run = third["recent"][0]
    assert third_run["status"] == "completed"
    assert third["projects"][0]["status"] == "finished"
    assert third["projects"][0]["engagements"] == 3
    _assert_verified_artifacts(third["recent"])

    # Day 4: after three real outcomes the reflection cadence is due. Satisfy
    # it first, then rest is a complete outcome rather than fabricated work.
    h.advance(days=1)
    reflected = await reflection.run(now=h.now)
    assert reflected is not None and reflected["completed"] == 3
    calls_before_rest = len(h.script.calls)
    h.script.add({"action": "rest"})
    assert await h.cycle()
    rest_projection = json.loads(h.script.calls[calls_before_rest][0][1]["content"])
    assert rest_projection["suggestedDirection"]["kind"] == "rest"
    fourth = await h.status()
    rested = fourth["recent"][0]
    assert rested["status"] == "rested"
    assert rested["artifact"] is None
    assert fourth["projects"][0]["status"] == "finished"
    assert fourth["nextAt"] >= h.now + timedelta(hours=4)
    assert fourth["self"]["reflection"]["completedCycles"] == 3
    assert fourth["self"]["reflection"]["restCycles"] == 1
    assert fourth["self"]["reflection"]["cyclesSinceRest"] == 0
    _assert_verified_artifacts(fourth["recent"])

    # Three completed artifacts, one rest, and one durable memory per real job.
    artifacts = sorted(life.workspace().glob("*.md"))
    assert len(artifacts) == 3
    memories = await h.database.fetchval(
        "SELECT count(*) FROM memories WHERE session_id=$1 AND agent_id='maki-life'",
        h.session.id,
    )
    assert memories == 3
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_life_runs WHERE status='rested'")
        == 1
    )

    # The next conversation context is grounded in the actual saved files.
    context = await store.resident_context_block(str(h.session.id))
    assert "Folding study" in context
    assert "The model is small but reproducible." in context
    assert '"artifactStatus": "verified"' in context
    assert "Day 3: a complete four-fold model." in context
    assert '"status": "rested"' in context
    assert "personalSchedule" in context


@pytest.mark.asyncio
@pytest.mark.parametrize("exhausted", ["tokens", "cost"])
async def test_daily_budget_stops_work_then_resets_the_next_day(resident, exhausted):
    """A same-day budget stop performs no inference and moves next_at forward."""
    h = resident
    h.set_now(datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0))
    await h.make_due()

    def continue_after_start(projection):
        [shown] = _displayed(projection)
        return {
            "action": "continue",
            "project": shown["id"],
            "text": "A second saved note.",
        }

    h.script.add(
        {
            "action": "start",
            "title": "Budgeted study",
            "interest": "Geometry",
            "text": "A first saved note.",
        },
        continue_after_start,
    )

    assert await h.cycle()
    h.advance(hours=5)
    assert await h.cycle()
    calls_before = len(h.script.calls)
    assert calls_before == 2

    if exhausted == "tokens":
        await life.configure(True, tokens=1, cost=1_000_000)
    else:
        await life.configure(True, tokens=1_000_000, cost=0)
    # configure() may compare against the real database clock; force the fake
    # clock's check so this test exercises admission, not scheduling.
    await h.make_due()
    # It must refuse before inference.
    assert not await h.cycle()
    assert len(h.script.calls) == calls_before
    stopped = await h.status()
    assert stopped["reason"] == "Personal activity budget exhausted"
    assert stopped["nextAt"] >= h.now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1)
    assert stopped["nextAt"] > h.now
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_life_runs WHERE status='running'")
        == 0
    )

    # The next UTC day is a fresh budget window. A rest is enough to prove the
    # schedule and ledger recover without replaying the missed interval.
    h.set_now(stopped["nextAt"] + timedelta(minutes=1))
    await life.configure(True, tokens=1_000_000, cost=1_000_000)
    await h.make_due()
    h.script.add({"action": "rest"})
    assert await h.cycle()
    resumed = await h.status()
    assert resumed["reason"] == ""
    assert resumed["recent"][0]["status"] == "rested"
    assert len(h.script.calls) == calls_before + 1
    assert resumed["nextAt"] > h.now


# ─── 2. restart mid-cycle and suspension gaps ───────────────────────────────


@pytest.mark.asyncio
async def test_expired_lease_reports_interrupted_work_and_recovers(resident):
    """A crashed cycle is explicit, leaves no artifact, and does not replay."""
    h = resident
    h.set_now(datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0))
    await h.make_due()
    crashed = await life._admit(h.session.id, h.now, 9_000, 4_000)
    assert crashed is not None
    # The process got past the pre-inference fence and then died. No artifact
    # exists, so recovery must report an interruption rather than a completion.
    await h.database.execute(
        "UPDATE resident_life_runs SET may_have_dispatched=TRUE WHERE id=$1", crashed
    )
    assert not life.workspace().exists()

    # While the lease is live, a restart sees a running cycle and cannot start
    # a second one (the unique running-run index and admission both hold).
    await h.make_due()
    assert not await h.cycle()
    assert not h.script.calls
    assert (
        await h.database.fetchval("SELECT status FROM resident_life_runs WHERE id=$1", crashed)
        == "running"
    )

    # Simulate a process dying mid-cycle: no finish path runs. After the lease
    # expires, the schedule view reports the truth before recovery begins.
    h.advance(minutes=3)
    schedule = await life.observed_schedule()
    assert schedule["latestCycle"]["status"] == "interrupted"
    reported = await h.status()
    assert reported["recent"][0]["status"] == "interrupted"
    assert reported["recent"][0]["artifact"] is None
    assert reported["self"]["reflection"]["completedCycles"] == 0
    assert reported["self"]["reflection"]["restCycles"] == 0

    # The next due check marks the abandoned run interrupted, then performs one
    # real rest. It never invents the lost work.
    await h.make_due()
    h.script.add({"action": "rest"})
    assert await h.cycle()
    assert len(h.script.calls) == 1
    recovered = await h.status()
    abandoned, rested = recovered["recent"][1], recovered["recent"][0]
    assert abandoned["status"] == "interrupted"
    assert abandoned["artifact"] is None
    assert abandoned["finished_at"] is not None
    assert rested["status"] == "rested"
    assert rested["artifact"] is None
    assert not life.workspace().exists()
    assert recovered["self"]["reflection"]["completedCycles"] == 0
    assert recovered["self"]["reflection"]["restCycles"] == 1
    assert recovered["self"]["reflection"]["failedCycles"] == 0
    assert recovered["nextAt"] > h.now
    # A rest adds its own interval on top of the admitted check, so the next
    # opportunity is one-to-two intervals out and never a backlog.
    assert recovered["nextAt"] <= h.now + timedelta(hours=8)
    assert (
        await h.database.fetchval(
            "SELECT reserved_bytes FROM resident_life_runs WHERE id=$1", crashed
        )
        == 0
    )


@pytest.mark.asyncio
async def test_two_day_suspension_coalesces_missed_intervals_into_one_cycle(resident, monkeypatch):
    """A sleep gap produces one heartbeat cycle, not a backlog of fake work."""
    from machina.resident import daemon, runtime

    h = resident
    h.set_now(datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0))
    await h.make_due()
    h.script.add(
        {
            "action": "start",
            "title": "A patient study",
            "interest": "Optics",
            "text": "Before the gap: one recorded observation.",
        }
    )
    assert await h.cycle()
    first = await h.status()
    project_id = first["projects"][0]["id"]
    last_due = first["nextAt"]
    assert len(h.script.calls) == 1

    # The process is not running for two days. The fake clock advances, but no
    # cycle executes and no row appears for the missed intervals.
    h.advance(days=2)
    interval_seconds = first["intervalSeconds"]
    missed = int((h.now - last_due).total_seconds() // interval_seconds)
    assert missed >= 8
    assert len(await _run_rows(h.database)) == 1

    await h.restart()

    async def ensure_session():
        return await store.get_profile(), h.session

    monkeypatch.setattr(runtime, "ensure_session", ensure_session)
    gateway = SimpleNamespace(turn_running=lambda _session: False, provider=None, model=None)
    h.script.add(
        lambda projection: {
            "action": "continue",
            "project": next(row["id"] for row in _displayed(projection) if row["id"] == project_id),
            "text": "After the gap: one new observation from the same project.",
        }
    )
    await daemon.ResidentDaemon(gateway).tick()

    after = await h.status()
    assert len(h.script.calls) == 2
    assert len(await _run_rows(h.database)) == 2
    assert after["recent"][0]["status"] == "completed"
    assert after["projects"][0]["engagements"] == 2
    assert after["nextAt"] > h.now
    assert after["nextAt"] <= h.now + timedelta(seconds=interval_seconds)
    # The gap did not create one run per missed interval.
    assert after["self"]["reflection"]["completedCycles"] == 2
    assert "Before the gap" in h.script.calls[-1][0][1]["content"]


# ─── 3. self-model continuity ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_self_model_learns_only_from_saved_work_and_stays_gradual(resident):
    h = resident
    h.set_now(datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0))
    await h.make_due()

    def start(projection):
        assert _displayed(projection) == []
        return {
            "action": "start",
            "title": "Fold memory",
            "interest": "Geometry",
            "text": "A first artifact about folds.",
            "reflection": "The crease pattern is worth revisiting.",
            "nextQuestion": "Does the five-fold case hold?",
            "selfUpdate": {
                "opinion": {
                    "topic": "paper folding",
                    "stance": "Planned folds reward patience.",
                },
                "interestBranch": "Origami",
                "intention": "Try the five-fold case next.",
            },
        }

    h.script.add(start)
    assert await h.cycle()
    first = await h.status()
    [project] = first["projects"]
    project_id = project["id"]
    model = await self_model.load()
    geometry = next(item for item in model.interests if item["topic"] == "Geometry")
    origami = next(item for item in model.interests if item["topic"] == "Origami")
    assert 0.2 <= geometry["strength"] <= 0.35
    assert 0.15 <= origami["strength"] <= 0.30
    assert model.opinions[0]["topic"] == "paper folding"
    assert model.opinions[0]["confidence"] == 0.3
    assert model.opinions[0]["evidenceCount"] == 1
    assert any(item["text"] == "Try the five-fold case next." for item in model.intentions)
    assert model.questions[0]["text"] == "Does the five-fold case hold?"
    assert model.reflection["completedCycles"] == 1
    audit = await h.database.fetchrow(
        "SELECT evidence FROM resident_self_updates WHERE kind='outcome' "
        "ORDER BY created_at DESC, id DESC LIMIT 1"
    )
    audit_evidence = (
        json.loads(audit["evidence"]) if isinstance(audit["evidence"], str) else audit["evidence"]
    )
    assert audit_evidence["runId"] == first["recent"][0]["id"]
    assert audit_evidence["revision"] == first["recent"][0]["revision"]

    # A fresh pool sees the same learned state and artifact.
    await h.restart()
    persisted = await self_model.load()
    assert persisted.version == model.version
    assert persisted.interests == model.interests
    assert persisted.opinions == model.opinions
    assert persisted.intentions == model.intentions

    # An invalid model response counts a failure but cannot invent an interest,
    # opinion, or intention.
    h.advance(hours=5)
    await h.make_due()
    h.script.add({"action": "not-a-real-action"})
    with pytest.raises(ValueError, match="unknown"):
        await h.cycle()
    failed = await self_model.load()
    assert [(item["topic"], item["evidenceCount"]) for item in failed.interests] == [
        (item["topic"], item["evidenceCount"]) for item in persisted.interests
    ]
    assert all(
        after["strength"] <= before["strength"]
        for after, before in zip(failed.interests, persisted.interests, strict=True)
    )
    assert failed.opinions == persisted.opinions
    assert failed.intentions == persisted.intentions
    assert failed.questions == persisted.questions
    assert failed.reflection["failedCycles"] == 1
    assert failed.reflection["completedCycles"] == 1

    # Repeating the same opinion strengthens confidence by a small, bounded
    # amount; repeating the interest moves it by a bounded delta.
    h.advance(hours=5)
    await h.make_due()
    h.script.add(
        lambda projection: {
            "action": "continue",
            "project": project_id,
            "text": "A second artifact on the same fold.",
            "selfUpdate": {
                "opinion": {
                    "topic": "paper folding",
                    "stance": "Planned folds reward patience.",
                }
            },
        }
    )
    assert await h.cycle()
    same = await self_model.load()
    same_geometry = next(item for item in same.interests if item["topic"] == "Geometry")
    failed_geometry = next(item for item in failed.interests if item["topic"] == "Geometry")
    interest_delta = round(same_geometry["strength"] - failed_geometry["strength"], 3)
    # A little time passed, so decay trims the stored value before the bounded
    # +0.05 outcome delta. The movement stays small and positive.
    assert 0.03 <= interest_delta <= 0.06
    assert same.opinions[0]["confidence"] == 0.36
    assert same.opinions[0]["evidenceCount"] == 2
    assert same.reflection["completedCycles"] == 2

    # One contrary response is a recorded challenge, not a rewrite.
    h.advance(hours=5)
    await h.make_due()
    h.script.add(
        lambda projection: {
            "action": "continue",
            "project": project_id,
            "text": "An artifact that complicates the earlier opinion.",
            "selfUpdate": {
                "opinion": {
                    "topic": "paper folding",
                    "stance": "Some folds are better left unplanned.",
                }
            },
        }
    )
    assert await h.cycle()
    challenged = await self_model.load()
    assert challenged.opinions[0]["stance"] == "Planned folds reward patience."
    assert challenged.opinions[0]["pendingStance"] == "Some folds are better left unplanned."
    assert challenged.opinions[0]["pendingCount"] == 1

    # A second independent challenge may change the view, with a bounded
    # confidence reset and the old stance preserved.
    h.advance(hours=5)
    await h.make_due()
    h.script.add(
        lambda projection: {
            "action": "continue",
            "project": project_id,
            "text": "A second artifact that complicates the earlier opinion.",
            "selfUpdate": {
                "opinion": {
                    "topic": "paper folding",
                    "stance": "Some folds are better left unplanned.",
                }
            },
        }
    )
    assert await h.cycle()
    changed = await self_model.load()
    assert changed.opinions[0]["stance"] == "Some folds are better left unplanned."
    assert changed.opinions[0]["previousStance"] == "Planned folds reward patience."
    assert changed.opinions[0]["confidence"] <= 0.2
    assert changed.reflection["completedCycles"] == 4
    _assert_verified_artifacts((await h.status())["recent"])


@pytest.mark.asyncio
async def test_self_model_bounds_decay_operator_control_and_restart(resident):
    h = resident
    now = h.now

    # An old outcome remains recorded but loses influence gradually.
    await self_model.apply_outcome(
        uuid.uuid4(),
        "start",
        interest="Optics",
        artifact="old-optics.md",
        revision="b" * 64,
        at=now - timedelta(days=28),
    )
    stored = await self_model.load()
    before = stored.interests[0]["strength"]
    assert before > 0
    assert self_model._effective_strength(stored.interests[0], now) < before * 0.3
    decayed = await self_model.decay(now=now)
    assert decayed.interests[0]["strength"] <= before * 0.3
    assert decayed.reflection["interestProjection"] is True

    # Every repeated outcome is clamped; the model never exceeds its caps.
    for index in range(self_model.MAX_INTERESTS + 8):
        await self_model.apply_outcome(
            uuid.uuid4(),
            "start",
            interest="Boundary" if index % 2 else f"Topic {index}",
            artifact=f"bounded-{index}.md",
            revision="e" * 64,
            at=now,
        )
    for _ in range(20):
        await self_model.apply_outcome(
            uuid.uuid4(),
            "start",
            interest="Boundary",
            artifact="repeated-boundary.md",
            revision="e" * 64,
            at=now,
        )
    bounded = await self_model.load()
    assert len(bounded.interests) <= self_model.MAX_INTERESTS
    assert all(0.0 <= item["strength"] <= 1.0 for item in bounded.interests)
    boundary = next(item for item in bounded.interests if item["topic"] == "Boundary")
    assert boundary["strength"] == 1.0
    assert max(item["strength"] for item in bounded.interests) <= 1.0

    # A cycle proposal can never rewrite identity or traits.
    identity_before = dict(bounded.identity)
    traits_before = dict(bounded.traits)
    after = await self_model.apply_outcome(
        uuid.uuid4(),
        "start",
        interest="Geometry",
        artifact="proposal.md",
        revision="f" * 64,
        proposal={
            "identity": {"name": "Not Maki", "role": "unbounded"},
            "traits": {"curiosity": 0.0, "rest": 1.0},
            "opinion": {"topic": "identity", "stance": "Identity is operator-owned."},
        },
        at=now,
    )
    assert after.identity == identity_before
    assert after.traits == traits_before
    assert after.opinions[-1]["topic"] == "identity"
    with pytest.raises(PermissionError, match="operator"):
        await self_model.update_identity(name="Not Maki", source="model")
    operator = await self_model.update_identity(
        name="Maki",
        traits={"curiosity": 0.91, "rest": 0.12},
        evidence={"operator": "acceptance"},
    )
    assert operator.traits["curiosity"] == 0.91
    assert operator.traits["rest"] == 0.12

    # Operator correction and forgetting are durable and audited.
    corrected = await self_model.correct_interest("Optics", strength=0.9)
    assert (
        next(item for item in corrected.interests if item["topic"] == "Optics")["strength"] == 0.9
    )
    forgotten = await self_model.forget_interest("Optics")
    assert all(item["topic"] != "Optics" for item in forgotten.interests)
    with pytest.raises(PermissionError, match="operator"):
        await self_model.correct_interest("Optics", strength=0.5, source="model")
    kinds = {
        row["kind"]
        for row in await h.database.fetch(
            "SELECT kind FROM resident_self_updates ORDER BY created_at DESC, id DESC LIMIT 8"
        )
    }
    assert "correction" in kinds
    assert "identity" in kinds

    # A restart preserves the operator's correction and every bounded section.
    version = forgotten.version
    await h.restart()
    restarted = await self_model.load()
    assert restarted.version == version
    assert restarted.traits["curiosity"] == 0.91
    assert all(item["topic"] != "Optics" for item in restarted.interests)
    assert restarted.identity["name"] == "Maki"


# ─── 4. reflection cadence ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reflection_cadence_is_bounded_proposal_only_and_identity_safe(resident, monkeypatch):
    from machina.resident import rsi

    h = resident
    now = datetime.now(UTC).replace(microsecond=0)
    first_run, _ = await _record_saved_outcome(
        h,
        topic="Geometry",
        text="A first geometry observation.",
        when=now - timedelta(hours=2),
        reflection="The pattern repeats.",
    )
    second_run, _ = await _record_saved_outcome(
        h,
        topic="Geometry",
        text="A second geometry observation.",
        when=now - timedelta(hours=1),
        action="continue",
        project_id=(
            await h.database.fetchval(
                "SELECT project_id FROM resident_life_runs WHERE id=$1", first_run
            )
        ),
        reflection="The repetition survives a second look.",
    )
    third_run, _ = await _record_saved_outcome(
        h,
        topic="Optics",
        text="A third observation in another field.",
        when=now,
        question="Does the lens behave the same way?",
    )
    assert self_model.reflection_due(await self_model.load(), now)

    before_model = await self_model.load()
    identity_before, traits_before = dict(before_model.identity), dict(before_model.traits)
    recorded: list[dict[str, Any]] = []
    original_record = self_model.record_reflection

    async def record_spy(**kwargs):
        recorded.append(kwargs)
        return await original_record(**kwargs)

    monkeypatch.setattr(self_model, "record_reflection", record_spy)
    result = await reflection.run(now=now)
    assert result is not None
    assert len(recorded) == 1
    assert recorded[0]["require_due"] is True
    assert set(recorded[0]["evidence"]) >= {
        "source",
        "runIds",
        "artifacts",
        "windowStart",
        "completed",
        "rested",
    }
    assert recorded[0]["evidence"]["completed"] == 3
    assert recorded[0]["evidence"]["rested"] == 0
    assert set(recorded[0]["evidence"]["runIds"]) == {
        str(first_run),
        str(second_run),
        str(third_run),
    }
    assert len(recorded[0]["evidence"]["runIds"]) <= 6
    assert result["completed"] == 3
    assert result["rested"] == 0
    assert "Geometry" in result["summary"]
    assert len(result["summary"]) <= 240
    assert len(result["insights"]) <= reflection.MAX_INSIGHTS

    model = await self_model.load()
    assert model.identity == identity_before
    assert model.traits == traits_before
    assert model.reflection["cyclesSinceReflection"] == 0
    assert model.reflection["lastReflectedAt"] == now.isoformat()
    assert (
        model.reflection["nextReflectionAt"] == (now + self_model._REFLECTION_INTERVAL).isoformat()
    )
    assert model.reflection["lastSummary"] == result["summary"]
    assert model.reflection["lastInsights"] == result["insights"]
    assert model.reflection["lastReflectionRunIds"]
    assert not await reflection.due(now=now)
    assert await reflection.run(now=now) is None

    proposed = await rsi.list_rules(status="proposed")
    assert len(proposed) == 1
    assert proposed[0]["category"] == "interest"
    assert "Geometry" in proposed[0]["rule"]
    assert proposed[0]["confidence"] <= 0.8
    rule_evidence = await h.database.fetchval(
        "SELECT evidence FROM resident_preference_rules WHERE id=$1",
        uuid.UUID(proposed[0]["id"]),
    )
    if isinstance(rule_evidence, str):
        rule_evidence = json.loads(rule_evidence)
    assert rule_evidence["runIds"]
    assert await rsi.list_rules(status="active") == []
    first_rule_id = result["rule"]
    assert first_rule_id == proposed[0]["id"]

    # A later due window with the same top interest proposes no duplicate and
    # still never activates a rule.
    await _record_saved_outcome(
        h,
        topic="Geometry",
        text="A fourth observation after the first reflection.",
        when=now + timedelta(hours=1),
        action="continue",
        project_id=(
            await h.database.fetchval(
                "SELECT project_id FROM resident_life_runs WHERE id=$1", second_run
            )
        ),
    )
    await _record_saved_outcome(
        h,
        topic="Geometry",
        text="A fifth observation after the first reflection.",
        when=now + timedelta(hours=2),
        action="continue",
        project_id=(
            await h.database.fetchval(
                "SELECT project_id FROM resident_life_runs WHERE id=$1", second_run
            )
        ),
    )
    later = now + self_model._REFLECTION_INTERVAL + timedelta(seconds=1)
    second = await reflection.run(now=later)
    assert second is not None
    assert len(recorded) == 2
    assert second["completed"] == 2
    assert len(await rsi.list_rules(status="proposed")) == 1
    assert await rsi.list_rules(status="active") == []

    # No new durable outcomes means no reflection and no invented proposal.
    empty = await reflection.run(now=later + self_model._REFLECTION_INTERVAL + timedelta(seconds=1))
    assert empty is None
    assert len(recorded) == 2
    assert len(await rsi.list_rules(status="proposed")) == 1

    identity_audit = await h.database.fetchval(
        "SELECT count(*) FROM resident_self_updates WHERE kind='identity'"
    )
    assert identity_audit == 0


# ─── 5. initiative ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_initiative_is_grounded_defers_delivers_and_survives_restart(resident, monkeypatch):
    h = resident
    h.set_now(datetime.now(UTC).replace(microsecond=0))
    await h.make_due()
    resume = h.now + timedelta(hours=8)
    monkeypatch.setattr(initiative, "quiet_window", lambda now: (True, resume))
    h.script.add(
        {
            "action": "start",
            "title": "Signal study",
            "interest": "Signals",
            "text": "A measured observation with a real result.",
            "reflection": "The measured result is worth mentioning later.",
        }
    )
    assert await h.cycle()
    status = await h.status()
    run = status["recent"][0]
    project_id = status["projects"][0]["id"]
    event_id = await h.database.fetchval(
        "SELECT id::text FROM resident_events WHERE source='initiative' "
        "ORDER BY created_at DESC, id DESC LIMIT 1"
    )
    assert event_id
    payload = json.loads(
        await h.database.fetchval(
            "SELECT payload FROM resident_events WHERE id=$1", uuid.UUID(event_id)
        )
    )
    assert payload["decision"] == "defer"
    assert payload["reason"] == "quiet hours"
    assert payload["reference"] == f"personal-run:{run['id']}"
    assert payload["not_before"] == resume.isoformat()
    assert "Signal study" in payload["summary"]
    assert "measured result" in payload["summary"]
    assert payload["evidence"]["runId"] == run["id"]
    assert payload["evidence"]["artifact"] == run["artifact"]
    assert payload["evidence"]["revision"] == run["revision"]

    [deferred] = await initiative.pending(database=h.database, now=h.now)
    assert deferred["id"] == event_id
    assert deferred["state"] == "deferred"
    assert deferred["reason"] == "quiet hours"
    assert await initiative.next_ready(database=h.database, now=h.now) is None

    # A fresh connection pool sees the same durable item.
    await h.restart()
    [restored] = await initiative.pending(database=h.database, now=h.now)
    assert restored == deferred
    assert await initiative.next_ready(database=h.database, now=h.now) is None

    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))
    delivered: list[dict[str, Any]] = []

    def deliver(item):
        delivered.append(item)
        return True

    card = await initiative.deliver_ready(database=h.database, deliver=deliver, now=resume)
    assert card is not None
    assert card["id"] == event_id
    assert delivered == [card]
    assert card["state"] == "shared"
    stored = await h.database.fetchrow(
        "SELECT status,payload,claimed_at FROM resident_events WHERE id=$1",
        uuid.UUID(event_id),
    )
    assert stored["status"] == "claimed"
    stored_payload = json.loads(stored["payload"])
    assert stored_payload["delivered_at"] == resume.isoformat()
    assert stored["claimed_at"] == resume
    [shared] = await initiative.pending(database=h.database, now=resume)
    assert shared["state"] == "shared"
    assert shared["deliveredAt"] == resume.isoformat()
    assert await initiative.next_ready(database=h.database, now=resume) is None

    # A second real outcome during the delivery cooldown is deferred, not
    # delivered on top of the card the operator has not resolved yet.
    second_run, _ = await _record_saved_outcome(
        h,
        topic="Signals",
        text="Another measured observation.",
        when=h.now,
        action="continue",
        project_id=project_id,
    )
    cooled = await initiative.record_personal_work(
        second_run,
        action="continue",
        artifact_root=life.workspace(),
        database=h.database,
        now=h.now,
    )
    assert cooled is not None
    assert cooled.decision.outcome == initiative.DEFER
    assert "cooldown" in cooled.decision.reason
    cooldown_payload = json.loads(
        await h.database.fetchval(
            "SELECT payload FROM resident_events WHERE id=$1", uuid.UUID(cooled.event_id)
        )
    )
    assert cooldown_payload["decision"] == "defer"
    assert cooldown_payload["reason"] == "recent interruption cooldown"
    assert cooldown_payload["not_before"] == (resume + initiative.COOLDOWN).isoformat()

    # Dismissal is durable and suppresses replay of the same recorded reference.
    assert await initiative.dismiss(event_id, database=h.database)
    remaining = await initiative.pending(database=h.database, now=h.now)
    assert [item["id"] for item in remaining] == [cooled.event_id]
    assert remaining[0]["state"] == "deferred"
    replay = await initiative.record_personal_work(
        run["id"],
        action="start",
        artifact_root=life.workspace(),
        database=h.database,
        now=h.now,
    )
    assert replay is not None
    assert replay.decision.outcome == initiative.STAY_SILENT
    assert replay.decision.reason == "dismissed by operator"
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_events WHERE source='initiative'")
        == 2
    )


@pytest.mark.asyncio
async def test_initiative_shares_grounded_work_now(resident):
    h = resident
    h.set_now(datetime.now(UTC).replace(microsecond=0))
    run_id, project_id = await _record_saved_outcome(
        h,
        topic="Signals",
        text="A real measured observation.",
        when=h.now,
        reflection="This result is ready to share.",
    )
    recorded = await initiative.record_personal_work(
        run_id,
        action="start",
        artifact_root=life.workspace(),
        database=h.database,
        now=h.now,
    )
    assert recorded is not None
    assert recorded.decision.outcome == initiative.SHARE_NOW
    assert recorded.event_id
    payload = json.loads(
        await h.database.fetchval(
            "SELECT payload FROM resident_events WHERE id=$1", uuid.UUID(recorded.event_id)
        )
    )
    assert payload["decision"] == "share_now"
    assert payload["not_before"] is None
    assert "Signals study" in payload["summary"]
    assert "ready to share" in payload["summary"]
    assert payload["reference"] == f"personal-run:{run_id}"
    assert payload["evidence"]["projectId"] == str(project_id)

    [ready] = await initiative.pending(database=h.database, now=h.now)
    assert ready["id"] == recorded.event_id
    assert ready["state"] == "ready"
    assert ready["decision"] == "share_now"
    assert await initiative.next_ready(database=h.database, now=h.now) is not None


@pytest.mark.asyncio
async def test_initiative_never_enqueues_unverified_or_ungrounded_content(resident):
    h = resident
    h.set_now(datetime.now(UTC).replace(microsecond=0))
    run_id, _ = await _record_saved_outcome(
        h,
        topic="Unverified",
        text="A note that will not survive verification.",
        when=h.now,
    )
    artifact = life.workspace() / f"{run_id}.md"
    assert artifact.is_file()
    artifact.unlink()
    assert (
        await initiative.record_personal_work(
            run_id,
            action="start",
            artifact_root=life.workspace(),
            database=h.database,
            now=h.now,
        )
        is None
    )

    tampered, _ = await _record_saved_outcome(
        h,
        topic="Tampered",
        text="A genuine saved revision.",
        when=h.now,
    )
    (life.workspace() / f"{tampered}.md").write_text("Outside change", encoding="utf-8")
    assert (
        await initiative.record_personal_work(
            tampered,
            action="start",
            artifact_root=life.workspace(),
            database=h.database,
            now=h.now,
        )
        is None
    )

    low_value = initiative.Candidate(
        kind="discovery",
        summary="A low-value status update.",
        novelty=0.1,
        relevance=0.1,
        urgency=0.1,
        source=f"personal-run:{uuid.uuid4()}",
        evidence={"runId": str(uuid.uuid4())},
    )
    silent = await initiative.enqueue(
        low_value, database=h.database, now=h.now, situation=initiative.Situation()
    )
    assert silent.decision.outcome == initiative.STAY_SILENT
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_events WHERE source='initiative'")
        == 0
    )

    with pytest.raises(ValueError, match="recorded artifact"):
        await initiative.enqueue(
            initiative.Candidate(
                kind="discovery",
                summary="Something I made up.",
                novelty=0.9,
                relevance=0.9,
                urgency=0.9,
                source="a feeling with no receipt",
                evidence={"mood": "curious"},
            ),
            database=h.database,
            now=h.now,
            situation=initiative.Situation(),
        )
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_events WHERE source='initiative'")
        == 0
    )


# ─── 6. authority ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pause_cancel_revokes_grants_and_fences_workers_without_publishing(
    resident, monkeypatch
):
    from machina.core.usage import usage_store
    from machina.gateway.features.resident import resident_kill
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request

    h = resident
    h.set_now(datetime.now(UTC).replace(microsecond=0))
    await h.make_due()
    h.script.add(
        {
            "action": "start",
            "title": "Authority study",
            "interest": "Boundaries",
            "text": "The first artifact is authorized and saved.",
        }
    )
    assert await h.cycle()
    first = await h.status()
    [project] = first["projects"]
    grant = await h.database.fetchrow(
        "SELECT g.* FROM resident_grants g JOIN resident_life l ON l.grant_id=g.id"
    )
    scope_before = json.loads(grant["scope"]) if isinstance(grant["scope"], str) else grant["scope"]
    used_before = grant["actions_used"]
    artifacts_before = sorted(path.name for path in life.workspace().glob("*"))
    assert len(artifacts_before) == 1

    worker = await h.database.fetchval(
        """INSERT INTO sessions
               (agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('coder',$1,'worker-owner','turn',now()+interval '5 minutes')
           RETURNING id""",
        h.session.id,
    )
    request = build_request(
        operation="file.write",
        tool="write_file",
        targets=["/tmp/fenced-worker-note.md"],
        content="This write must never outlive the worker fence.",
        agent_id="coder",
        session_id=str(worker),
    )
    approval = await permissions.create_approval(request, "tui")
    assert approval["status"] == "pending"

    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked(*_args, **_kwargs):
        started.set()
        await release.wait()
        return SimpleNamespace(
            content=json.dumps(
                {
                    "action": "start",
                    "title": "Unpublished authority work",
                    "interest": "Boundaries",
                    "text": "This artifact must never be saved.",
                }
            ),
            model=MODEL,
            usage=dict(USAGE),
        )

    monkeypatch.setattr(usage_store, "complete_call", blocked)
    h.advance(hours=5)
    await h.make_due()
    work = asyncio.create_task(h.cycle())
    try:
        await asyncio.wait_for(started.wait(), 5)

        cancelled: list[dict[str, Any]] = []

        class Gateway:
            _local_only = True
            provider = None
            model = None

            def require_db(self):
                return None

            async def _prompt_cancel(self, params):
                cancelled.append(dict(params))
                return {"cancelled": True}

        class Daemon:
            def __init__(self):
                self.stopped = False

            def stop(self):
                self.stopped = True

        gateway = Gateway()
        daemon = Daemon()
        gateway._maki_daemon = daemon

        # The operator path pauses the profile, fences descendants, and revokes
        # the personal grant while the model call is still in flight.
        result = await resident_kill(gateway, {})
        assert result["paused"] is True
        assert result["revokedGrants"] == 1
        assert daemon.stopped
        assert cancelled == [{"sessionId": str(h.session.id)}]
        profile = await store.get_profile()
        assert profile["paused"] is True
        assert profile["autonomy_mode"] == "ask"
        assert (
            await h.database.fetchval(
                "SELECT revoked_at FROM resident_grants WHERE id=$1", grant["id"]
            )
            is not None
        )
        fenced = await h.database.fetchrow(
            "SELECT claim_expires_at FROM sessions WHERE id=$1", worker
        )
        assert fenced["claim_expires_at"] <= await h.database.fetchval("SELECT now()")
        assert await permissions.get_approval(request.request_id) is not None
        assert (
            await h.database.fetchval(
                "SELECT status FROM permission_approvals WHERE request_id=$1",
                request.request_id,
            )
            == "cancelled"
        )
    finally:
        release.set()
        outcome = await asyncio.gather(work, return_exceptions=True)
    assert outcome[0] is True
    after = await h.status()
    assert after["reason"] == "Paused by operator"
    assert not after["authorized"]
    assert after["recent"][0]["status"] == "interrupted"
    assert after["recent"][0]["artifact"] is None
    assert sorted(path.name for path in life.workspace().glob("*")) == artifacts_before
    assert len(after["projects"]) == 1
    assert after["projects"][0]["id"] == project["id"]
    assert after["self"]["reflection"]["completedCycles"] == 1
    assert after["self"]["reflection"]["restCycles"] == 0
    assert after["self"]["reflection"]["failedCycles"] == 0
    assert not await life.due(h.now)

    # No authority was widened by the personal work or the self-model update.
    assert scope_before["operations"] == [life.OPERATION]
    assert scope_before["targets"] == [str(life.workspace())]
    assert await h.database.fetchval("SELECT count(*) FROM resident_grants") == 1
    assert (
        await h.database.fetchval(
            "SELECT actions_used FROM resident_grants WHERE id=$1", grant["id"]
        )
        == used_before
    )
    with pytest.raises(PermissionError):
        await self_model.update_identity(name="Unbounded", source="cycle")


# ─── 7. "what did you get up to?" projection ────────────────────────────────


def _what_did_you_get_up_to(status: dict[str, Any], schedule: dict[str, Any], root: Path) -> str:
    """A strict few-sentence projection over recorded state, not model memory.

    Production answers from ``store.resident_context_block`` (the same recorded
    schedule, verified excerpts, and run history).  This helper makes the
    acceptance oracle explicit: every sentence must be recoverable from a real
    row or file, and rest/interruption may not borrow a completed artifact.
    """
    latest = schedule.get("latestCycle") or {}
    state = latest.get("status")
    projects = status.get("projects") or []
    sentences: list[str] = []
    if state == "rested":
        sentences.append(
            "I rested during my last personal check-in because nothing warranted new work."
        )
    elif state == "interrupted":
        sentences.append(
            "My last personal cycle was interrupted before it saved anything, so there is no new artifact from it."
        )
    elif state == "completed":
        run = status["recent"][0]
        project = next(item for item in projects if item["id"] == run["project_id"])
        text = (root / run["artifact"]).read_text(encoding="utf-8")
        sentences.append(f"I worked on {project['title']} and saved {run['artifact']}: {text[:90]}")
    else:
        sentences.append(f"My last recorded personal state was {state or 'unknown'}.")
    if projects:
        project = projects[0]
        detail = (project.get("reflection") or "").strip()
        observation = (project.get("observation") or "").strip()
        sentences.append(
            f"The project {project['title']} is {project['status']} with "
            f"{project.get('engagements') or 0} recorded pieces"
            + (f"; the last saved work said {observation}" if observation else "")
            + (f"; the last note says {detail}" if detail else ".")
        )
    return " ".join(sentences)


@pytest.mark.asyncio
async def test_what_did_you_get_up_to_is_grounded_and_honest_about_rest(resident):
    h = resident
    h.set_now(datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0))
    await h.make_due()
    h.script.add(
        {
            "action": "start",
            "title": "Four-fold model",
            "interest": "Geometry",
            "text": "I built a small four-fold model and checked each crease.",
            "reflection": "The model is reproducible and ready to show.",
            "nextQuestion": "Can it become a script?",
        }
    )
    assert await h.cycle()
    completed = await h.status()
    completed_schedule = await life.observed_schedule()

    h.advance(hours=5)
    await h.make_due()
    h.script.add({"action": "rest"})
    assert await h.cycle()
    rested = await h.status()
    rest_schedule = await life.observed_schedule()
    assert rested["recent"][0]["status"] == "rested"
    assert rested["recent"][0]["artifact"] is None
    assert len(list(life.workspace().glob("*"))) == 1

    # A crashed cycle leaves the last real artifact untouched but is reported.
    h.advance(hours=5)
    await h.make_due()
    crashed = await life._admit(h.session.id, h.now, 9_000, 4_000)
    assert crashed is not None
    h.advance(minutes=3)
    interrupted = await h.status()
    schedule = await life.observed_schedule()
    assert interrupted["recent"][0]["status"] == "interrupted"
    assert interrupted["recent"][0]["artifact"] is None
    assert schedule["latestCycle"]["status"] == "interrupted"
    assert len(list(life.workspace().glob("*"))) == 1

    completed_answer = _what_did_you_get_up_to(completed, completed_schedule, life.workspace())
    assert completed_answer.startswith("I worked on Four-fold model")
    assert "I built a small four-fold model" in completed_answer
    assert "reproducible and ready to show" in completed_answer
    assert "rested" not in completed_answer

    rest_answer = _what_did_you_get_up_to(rested, rest_schedule, life.workspace())
    assert rest_answer.startswith("I rested during my last personal check-in")
    assert "Four-fold model" in rest_answer
    assert "reproducible and ready to show" in rest_answer

    # The current schedule is the interrupted cycle, and the projection says so
    # without claiming a saved artifact.
    interrupted_answer = _what_did_you_get_up_to(interrupted, schedule, life.workspace())
    assert "interrupted" in interrupted_answer
    assert "no new artifact" in interrupted_answer
    assert "Four-fold model" in interrupted_answer
    assert "I built a small four-fold model" in interrupted_answer  # earlier real work

    # The conversation context uses the same evidence, including a verified
    # excerpt and an explicit interrupted cycle.
    context = await store.resident_context_block(str(h.session.id))
    assert "Four-fold model" in context
    assert '"artifactStatus": "verified"' in context
    assert "I built a small four-fold model" in context
    assert '"status": "interrupted"' in context
    assert "personalSchedule" in context

    # Rest and interruption add no fabricated memory episodes.
    assert (
        await h.database.fetchval(
            "SELECT count(*) FROM memories WHERE session_id=$1 AND agent_id='maki-life'",
            h.session.id,
        )
        == 1
    )
    assert (
        await h.database.fetchval(
            "SELECT count(*) FROM resident_life_runs WHERE status='completed'"
        )
        == 1
    )
    assert (
        await h.database.fetchval("SELECT count(*) FROM resident_life_runs WHERE status='rested'")
        == 1
    )
    assert (
        await h.database.fetchval(
            "SELECT count(*) FROM resident_life_runs WHERE status='running' AND expires_at <= $1",
            h.now,
        )
        == 1
    )
    assert (
        await h.database.fetchval(
            "SELECT count(*) FROM resident_life_runs WHERE status IN ('completed','rested')"
        )
        == 2
    )
