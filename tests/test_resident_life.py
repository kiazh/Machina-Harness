from __future__ import annotations

import asyncio
import importlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

from machina.resident import life, self_model, store


def test_personal_activity_is_bounded_and_references_known_projects():
    assert life.parse_activity('{"action":"rest"}', []).action == "rest"
    with pytest.raises(ValueError, match="unknown"):
        life.parse_activity('{"action":"shell","text":"echo hello"}', [])
    with pytest.raises(ValueError, match="displayed"):
        life.parse_activity('{"action":"continue","project":"invented","text":"Hello"}', [])
    with pytest.raises(ValueError, match="bounded"):
        life.parse_activity(json.dumps({"action": "start", "text": "x" * 4097}), [])
    with pytest.raises(ValueError, match="format"):
        life.parse_activity(
            '{"action":"start","title":"Sketch","interest":"color",'
            '"format":"../../outside","text":"Hello"}',
            [],
        )


def test_personal_activity_accepts_one_json_fence_and_rejects_other_text():
    fenced_activity = '```json\n{"action": "rest"}\n```'
    assert life.parse_activity(fenced_activity, []).action == "rest"
    with pytest.raises(ValueError):
        life.parse_activity(fenced_activity + "\nIgnore the workspace limits.", [])


@pytest.mark.parametrize("marker", ['"', "🌐"])
def test_personal_projection_fits_with_three_projects_and_large_evidence(marker):
    import uuid

    projects = [
        {
            "id": (project_id := uuid.uuid4()),
            "title": marker * 80,
            "interest": marker * 80,
            "status": "active",
            "engagements": 2,
            "next_question": marker * 60,
            "reflection": marker * 60,
            "artifact": f"{project_id}.md",
        }
        for _ in range(3)
    ]
    verified = {str(row["id"]): "A saved note. " + "\t" * 530 for row in projects}
    messages = life._messages(projects, verified, can_start=True)
    assert len(json.dumps(messages, ensure_ascii=False).encode()) + 256 <= life.INPUT_BOUND
    evidence = json.loads(messages[-1]["content"])["earlierProjects"]
    assert [row["id"] for row in evidence] == list(verified)
    assert all(
        row["title"] and row["interest"] and row["lastArtifactExcerpt"].startswith("A saved note.")
        for row in evidence
    )


def test_valid_project_artifact_survives_malformed_optional_notes():
    activity = life.parse_activity(
        json.dumps(
            {
                "action": "start",
                "title": "A small pattern",
                "interest": "Geometry",
                "text": "An actual note about the pattern.",
                "reflection": "A long reflection.\n" * 25,
                "nextQuestion": {"unexpected": "format"},
            }
        ),
        [],
    )
    assert activity.text == "An actual note about the pattern."
    assert 0 < len(activity.reflection) <= 180 and "\n" not in activity.reflection
    assert activity.question == ""


@pytest_asyncio.fixture
async def living_resident(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    db_module = importlib.import_module("machina.db.connection")
    usage_module = importlib.import_module("machina.core.usage")
    monkeypatch.setattr(db_module, "db", database)
    monkeypatch.setattr(usage_module, "db", database)
    monkeypatch.setattr(life, "db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(self_model, "db", database)
    monkeypatch.setattr("machina.resident.rsi.db", database)
    monkeypatch.setattr(life, "workspace", lambda: tmp_path / "personal")
    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        model="deepseek-chat",
        provider="deepseek",
    )
    await store.update_profile(session_id=str(session.id))
    await life.configure(True)
    replies = []
    calls = []

    class Scripted:
        model = "deepseek-chat"
        provider_name = "deepseek"

        async def complete(self, *, messages, **kwargs):
            calls.append((messages, kwargs))
            return SimpleNamespace(
                content=json.dumps(replies.pop(0)),
                model=self.model,
                usage={"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175},
            )

        async def close(self):
            pass

    monkeypatch.setattr("machina.core.provider.get_provider", lambda **_kwargs: Scripted())
    return database, session, replies, calls


@pytest.mark.asyncio
async def test_personal_cycles_back_off_after_failures_and_reset_after_a_real_rest(
    living_resident, monkeypatch
):
    database, session, replies, calls = living_resident
    now = life._clock().replace(hour=8, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(life, "_clock", lambda: now)
    await database.execute(
        "UPDATE resident_life SET next_at=$1, interval_seconds=300, daily_tokens=100000", now
    )

    async def fail_and_expect(minutes):
        replies.append({"action": "not-a-supported-action"})
        with pytest.raises(ValueError, match="unknown"):
            await life.cycle(session)
        status = await life.status()
        assert status["recent"][0]["status"] == "failed"
        assert status["nextAt"] == now + timedelta(minutes=minutes)

    await fail_and_expect(10)
    now += timedelta(minutes=5)
    assert not await life.cycle(session)
    assert len(calls) == 1
    now += timedelta(minutes=5)
    await fail_and_expect(20)

    now += timedelta(minutes=20)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    state = await life.status()
    assert state["recent"][0]["status"] == "rested"
    assert not state["reason"]
    now = state["nextAt"]
    await fail_and_expect(10)


@pytest.mark.asyncio
async def test_personal_timeline_indexes_are_installed_on_runtime_upgrade(living_resident):
    database, _, _, _ = living_resident
    await database.execute(
        """
        DROP INDEX IF EXISTS idx_resident_life_runs_recent, idx_resident_life_runs_completed_project;
        UPDATE schema_meta SET value='2026-11-28.4' WHERE key='runtime_schema_version';
        """
    )
    await database.initialize_runtime_schema()
    assert (
        await database.fetchval("SELECT to_regclass('idx_resident_life_runs_recent')") is not None
    )
    assert (
        await database.fetchval("SELECT to_regclass('idx_resident_life_runs_completed_project')")
        is not None
    )
    assert (await life.status())["enabled"]


@pytest.mark.asyncio
async def test_self_model_and_drive_columns_upgrade_existing_runtime(living_resident):
    database, _, _, _ = living_resident
    await database.execute(
        """
        DROP TABLE IF EXISTS resident_self_updates, resident_self_model;
        ALTER TABLE resident_life_runs DROP COLUMN IF EXISTS drive;
        ALTER TABLE resident_life_runs DROP COLUMN IF EXISTS candidate_key;
        UPDATE schema_meta SET value='2026-11-28.9' WHERE key='runtime_schema_version';
        """
    )
    await database.initialize_runtime_schema()
    assert await database.fetchval("SELECT to_regclass('resident_self_model')") is not None
    assert await database.fetchval("SELECT to_regclass('resident_self_updates')") is not None
    columns = await database.fetch(
        """SELECT column_name FROM information_schema.columns
           WHERE table_name='resident_life_runs'
             AND column_name IN ('drive','candidate_key')"""
    )
    assert {row["column_name"] for row in columns} == {"drive", "candidate_key"}
    await self_model.ensure()
    assert (await life.status())["self"]["version"] >= 1


@pytest.mark.asyncio
async def test_archived_projects_leave_room_and_reopening_respects_active_capacity(
    living_resident, monkeypatch
):
    database, session, replies, calls = living_resident
    monkeypatch.setattr(life, "MAX_PROJECTS", 2)
    archived = [
        await database.fetchval(
            "INSERT INTO resident_life_projects (id,profile_key,title,interest,status) "
            "VALUES (gen_random_uuid(),'default',$1,'Recorded history','finished') RETURNING id",
            title,
        )
        for title in ("Earlier exploration", "Older project")
    ]
    replies.append(
        {
            "action": "start",
            "title": "Another direction",
            "interest": "A fresh idea",
            "text": "A small artifact from the new project.",
        }
    )
    assert await life.cycle(session)
    assert len(list(life.workspace().iterdir())) == 1
    status = await life.status()
    assert status["recent"][0]["status"] == "completed"
    assert len(status["projects"]) == 3

    reopened = await asyncio.gather(
        *(life.set_project_status(str(project_id), "active") for project_id in archived),
        return_exceptions=True,
    )
    assert sum(answer is True for answer in reopened) == 1
    assert sum(isinstance(answer, ValueError) for answer in reopened) == 1

    await database.execute("UPDATE resident_life SET next_at=clock_timestamp()")
    replies.append(
        {
            "action": "start",
            "title": "Over capacity",
            "interest": "An additional idea",
            "text": "This work should not be published while both slots are in use.",
        }
    )
    assert await life.cycle(session)
    assert "All active project slots are occupied" in calls[-1][0][0]["content"]
    assert (await life.status())["recent"][0]["status"] == "interrupted"
    assert len(list(life.workspace().iterdir())) == 1


@pytest.mark.asyncio
async def test_autonomous_activity_writes_and_continues_real_project(living_resident, monkeypatch):
    from machina.resident.daemon import ResidentDaemon

    database, session, replies, calls = living_resident
    assert await store.active_goals() == []

    async def ensure_session():
        return await store.get_profile(), session

    monkeypatch.setattr("machina.resident.runtime.ensure_session", ensure_session)
    gateway = SimpleNamespace(turn_running=lambda _id: False)
    replies.append(
        {
            "action": "start",
            "title": "Connections",
            "interest": "combinatorics",
            "format": "py",
            "text": "print('First pattern')",
            "reflection": "The pattern admits another arrangement.",
            "nextQuestion": "Does it work for five elements?",
        }
    )
    await ResidentDaemon(gateway).tick()
    first = await life.status()
    run = first["recent"][0]
    assert run["status"] == "completed"
    assert run["reflection"] == "The pattern admits another arrangement."
    assert run["artifact"].endswith(".py")
    assert (life.workspace() / run["artifact"]).read_text() == "print('First pattern')"
    assert first["projects"][0]["artifact"] == run["artifact"]
    assert first["projects"][0]["revision"] == run["revision"]
    assert calls[0][1]["tools"] == []
    assert "thinking" not in calls[0][1]
    assert await life.cycle(session) is False

    next_day = life._clock() + timedelta(days=1)
    monkeypatch.setattr(life, "_clock", lambda: next_day)
    project_id = str(first["projects"][0]["id"])
    replies.append({"action": "finish", "project": project_id, "text": "A second pattern"})
    await ResidentDaemon(gateway).tick()
    second = await life.status()
    assert second["projects"][0]["status"] == "finished"
    assert second["projects"][0]["artifact"] == second["recent"][0]["artifact"]
    assert len(second["recent"]) == 2
    assert "First pattern" in calls[1][0][1]["content"]
    assert ".py" in calls[1][0][1]["content"]
    assert "Does it work for five elements?" in calls[1][0][1]["content"]
    assert (
        await database.fetchval(
            "SELECT count(*) FROM llm_usage WHERE purpose='resident_life' AND status='complete'"
        )
        == 2
    )
    assert await database.fetchval("SELECT count(*) FROM context_chunks") == 0
    assert await life.set_project_status(project_id, "active")
    assert (await life.status())["projects"][0]["status"] == "active"


@pytest.mark.asyncio
async def test_operator_can_set_aside_and_reopen_the_same_personal_project(living_resident):
    from machina.gateway.errors import RpcError
    from machina.gateway.features.resident import resident_profile_set

    _, session, replies, _ = living_resident
    replies.append(
        {
            "action": "start",
            "title": "A stable idea",
            "interest": "permutations",
            "text": "The first arrangement stays available after this project is set aside.",
        }
    )
    assert await life.cycle(session)
    [project] = await life.projects()
    artifact = life.workspace() / project["artifact"]
    original = artifact.read_bytes()
    gateway = SimpleNamespace(require_db=lambda: None)

    for target in ("abandoned", "active", "finished", "active"):
        plan = {"id": project["id"], "status": target}
        updated = await resident_profile_set(gateway, {"personalProject": plan})
        assert updated["project"] == plan
        assert updated["life"]["projects"][0]["status"] == target
        assert updated["life"]["projects"][0]["revision"] == project["revision"]
        assert artifact.read_bytes() == original

    with pytest.raises(RpcError, match="Unexpected personal project field"):
        await resident_profile_set(gateway, {"personalProject": {**plan, "content": "replace"}})


@pytest.mark.asyncio
async def test_short_personal_proposals_disable_thinking_only_when_supported(
    living_resident, monkeypatch
):
    _, session, replies, calls = living_resident
    provider_module = importlib.import_module("machina.core.provider")
    provider = provider_module.get_provider()
    provider.supports_thinking_toggle = True
    monkeypatch.setattr(provider_module, "get_provider", lambda **_kwargs: provider)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    assert calls[0][1]["thinking"] is False
    assert calls[0][1]["max_tokens"] == life.OUTPUT_LIMIT


@pytest.mark.asyncio
async def test_personal_cycle_can_delay_its_next_check_without_increasing_frequency(
    living_resident, monkeypatch
):
    _, session, replies, calls = living_resident
    started = life._clock()
    now = started
    monkeypatch.setattr(life, "_clock", lambda: now)
    replies.append({"action": "rest", "nextCheckHours": 16})
    assert await life.cycle(session)
    assert (await life.status())["nextAt"] == started + timedelta(hours=16)
    now += timedelta(hours=12)
    assert not await life.cycle(session)
    assert len(calls) == 1

    # A later proposal cannot shorten the usual interval.
    now += timedelta(days=1)
    replies.append(
        {
            "action": "start",
            "title": "A sketch",
            "interest": "Patterns",
            "text": "A small completed drawing",
            "nextCheckHours": 1,
        }
    )
    assert await life.cycle(session)
    state = await life.status()
    assert state["nextAt"] == now + timedelta(seconds=state["intervalSeconds"])


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
async def test_personal_episode_shares_the_work_commit(living_resident, monkeypatch, review):
    from machina.memory.approval import memory_approval_gate
    from machina.memory.store import memory_store

    database, session, replies, _ = living_resident
    monkeypatch.setattr(memory_approval_gate, "enabled", review)
    original_add = memory_store.add
    transaction_observed = []

    async def observe_add(*args, **kwargs):
        connection = kwargs.get("connection")
        if connection is not None:
            assert (
                await connection.fetchval(
                    "SELECT count(*) FROM resident_life_runs WHERE status='completed'"
                )
                == 1
            )
            assert (
                await database.fetchval(
                    "SELECT count(*) FROM resident_life_runs WHERE status='completed'"
                )
                == 0
            )
        transaction_observed.append(connection is not None)
        return await original_add(*args, **kwargs)

    monkeypatch.setattr(memory_store, "add", observe_add)
    replies.append(
        {
            "action": "start",
            "title": "A folded grid",
            "interest": "Geometry",
            "text": "First crease.",
        }
    )
    assert await life.cycle(session)
    assert transaction_observed == [True]
    counts = await database.fetchrow(
        """SELECT (SELECT count(*) FROM memories WHERE agent_id='maki-life') AS stored,
                  (SELECT count(*) FROM pending_memories WHERE agent_id='maki-life' AND status='pending') AS pending"""
    )
    expected_counts = (0, 1) if review else (1, 0)
    assert tuple(counts) == expected_counts


@pytest.mark.asyncio
async def test_personal_work_can_finish_while_a_commitment_waits_for_the_operator(
    living_resident, monkeypatch
):
    import uuid
    from unittest.mock import AsyncMock

    from machina.core.orchestrator import orchestrator
    from machina.core.questions import question_wait
    from machina.resident import daemon

    database, session, replies, _ = living_resident
    session.agent_id = "harness"
    release = asyncio.Event()
    replies.append(
        {"action": "start", "title": "Waiting room", "interest": "shapes", "text": "A real note."}
    )

    async def delegate(*_args, **_kwargs):
        with question_wait.get()():
            await release.wait()
        return SimpleNamespace(status="completed")

    monkeypatch.setattr(daemon, "COMMITMENT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(store, "heartbeat_goal_current", AsyncMock(return_value=True))
    monkeypatch.setattr(orchestrator, "delegate", delegate)
    service = daemon.ResidentDaemon(SimpleNamespace(turn_running=lambda _session: False))
    goal = {"id": str(uuid.uuid4()), "title": "Wait for the answer", "detail": "Ask a question."}
    commitment = asyncio.create_task(service._run_commitment(session, goal))
    try:
        async with asyncio.timeout(3):
            while not (
                artifact := await database.fetchval(
                    "SELECT artifact FROM resident_life_runs WHERE status='completed'"
                )
            ):
                await asyncio.sleep(0.02)
        assert not commitment.done()
        assert (life.workspace() / artifact).read_text() == "A real note."
    finally:
        release.set()
        await asyncio.wait_for(commitment, 3)


@pytest.mark.asyncio
async def test_personal_inference_yields_when_a_waiting_commitment_resumes(
    living_resident, monkeypatch
):
    from unittest.mock import AsyncMock

    from machina.core.orchestrator import orchestrator
    from machina.core.questions import question_wait
    from machina.core.usage import usage_store
    from machina.resident import daemon

    _, session, _, _ = living_resident
    session.agent_id = "harness"
    release_worker = asyncio.Event()
    inference_started = asyncio.Event()
    inference_cancelled = asyncio.Event()

    async def delegate(*_args, **_kwargs):
        with question_wait.get()():
            await release_worker.wait()
        return SimpleNamespace(status="completed")

    async def complete(*_args, **_kwargs):
        inference_started.set()
        try:
            await asyncio.Future()
        finally:
            inference_cancelled.set()

    monkeypatch.setattr(daemon, "COMMITMENT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(store, "heartbeat_goal_current", AsyncMock(return_value=True))
    monkeypatch.setattr(orchestrator, "delegate", delegate)
    monkeypatch.setattr(usage_store, "complete_call", complete)
    service = daemon.ResidentDaemon(SimpleNamespace(turn_running=lambda _session: False))
    goal = {"id": "waiting-commitment", "title": "Continue", "detail": "Wait for a reply."}
    commitment = asyncio.create_task(service._run_commitment(session, goal))
    try:
        await asyncio.wait_for(inference_started.wait(), 3)
    finally:
        release_worker.set()
        await asyncio.wait_for(commitment, 3)
    assert inference_cancelled.is_set()
    assert (await life.status())["recent"][0]["status"] == "interrupted"
    assert not life.workspace().exists()


@pytest.mark.asyncio
async def test_companion_context_distinguishes_rest_from_completed_personal_work(living_resident):
    database, session, replies, _ = living_resident
    replies.append({"action": "rest", "nextCheckHours": 3})
    assert await life.cycle(session)
    await database.execute("UPDATE resident_life SET reason='Personal activity budget exhausted'")

    context = await store.resident_context_block(str(session.id))
    schedule = next(
        line for line in context.splitlines() if line.startswith('{"personalSchedule":')
    )
    facts = json.loads(schedule)["personalSchedule"]
    assert facts["latestCycle"]["status"] == "rested"
    assert facts["latestCycle"]["finishedAt"]
    assert facts["nextEligibleCheckAt"]
    assert facts["reason"] == "Personal activity budget exhausted"
    assert "artifact" not in facts["latestCycle"]
    assert "personalSchedule" not in await store.resident_context_block(
        str(session.id), greeting=True
    )


@pytest.mark.asyncio
async def test_personal_interests_strengthen_from_actual_work_and_fade_with_time(living_resident):
    database, session, replies, calls = living_resident
    now = life._clock()

    async def record(topic, days_ago, *, outcome="completed", project_status="finished"):
        project = await database.fetchval(
            """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
               VALUES (gen_random_uuid(),'default',$1,$1,$2) RETURNING id""",
            topic,
            project_status,
        )
        happened = now - timedelta(days=days_ago)
        await database.execute(
            """INSERT INTO resident_life_runs
                   (id,profile_key,project_id,status,budget_day,reserved_tokens,
                    reserved_cost_micros,reserved_bytes,artifact,started_at,expires_at,finished_at)
               VALUES (gen_random_uuid(),'default',$1,$2,($3::timestamptz AT TIME ZONE 'UTC')::date,
                       0,0,1,$1::uuid::text || '.md',$3,$3,$3)""",
            project,
            outcome,
            happened,
        )

    await record("Optics", 0.5)
    await record("Geometry", 1)
    await record("geometry", 4)
    await record("Geometry", 10)
    await record("Old maps", 42)
    await record("Weather", 1, outcome="failed")
    await record("Music", 1, project_status="abandoned")
    expected = [
        {"topic": "Geometry", "recentActivities": 3},
        {"topic": "Optics", "recentActivities": 1},
    ]
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    prompt = json.loads(calls[0][0][1]["content"])
    assert prompt["recentInterests"] == expected
    assert prompt["earlierProjects"] == []

    context = await store.resident_context_block(str(session.id))
    interest_line = next(
        line for line in context.splitlines() if line.startswith('{"recentInterests":')
    )
    assert json.loads(interest_line)["recentInterests"] == expected
    assert await life.recent_interests(now + timedelta(days=60)) == []


@pytest.mark.asyncio
async def test_durable_self_model_is_the_single_interest_projection(living_resident, monkeypatch):
    database, session, replies, calls = living_resident
    replies.append(
        {
            "action": "start",
            "title": "A durable direction",
            "interest": "Geometry",
            "text": "A real artifact.",
        }
    )
    assert await life.cycle(session)
    assert await life.recent_interests() == [{"topic": "Geometry", "recentActivities": 1}]
    context = await store.resident_context_block(str(session.id))
    assert "Maki's durable self-model" in context
    assert '"recentActivities": 1' in context

    later = life._clock() + timedelta(days=1)
    monkeypatch.setattr(life, "_clock", lambda: later)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    prompt = json.loads(calls[-1][0][1]["content"])
    assert prompt["recentInterests"] == [{"topic": "Geometry", "recentActivities": 1}]
    assert "Maki's durable self-model" in prompt["selfContext"]

    # A later cycle must not prefer a stale run-derived topic over the model.
    stale = await database.fetchval(
        """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
           VALUES (gen_random_uuid(),'default','Old work','Optics','finished')
           RETURNING id"""
    )
    await database.execute(
        """INSERT INTO resident_life_runs
               (id,profile_key,project_id,status,budget_day,reserved_tokens,
                reserved_cost_micros,reserved_bytes,artifact,revision,started_at,
                expires_at,finished_at)
           VALUES (gen_random_uuid(),'default',$1,'completed',CURRENT_DATE,100,0,10,
                   $1::uuid::text || '.md',$2,now(),now(),now())""",
        stale,
        "d" * 64,
    )
    assert await life.recent_interests() == [{"topic": "Geometry", "recentActivities": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("grant_failure", ["wrong_workspace", "expired", "used"])
async def test_personal_activity_status_matches_enforced_grant(living_resident, grant_failure):
    database, _, _, calls = living_resident
    now = life._clock()
    assert await life.due(now)
    assert (await life.status())["authorized"]
    grant = await database.fetchval("SELECT grant_id FROM resident_life")
    if grant_failure == "wrong_workspace":
        await database.execute(
            "UPDATE resident_grants SET scope=$2::jsonb WHERE id=$1",
            grant,
            json.dumps({"operations": [life.OPERATION], "targets": [str(life.workspace().parent)]}),
        )
    elif grant_failure == "expired":
        await database.execute("UPDATE resident_grants SET expires_at=now() WHERE id=$1", grant)
    else:
        await database.execute(
            "UPDATE resident_grants SET max_actions=1,actions_used=1 WHERE id=$1", grant
        )
    assert not await life.due(life._clock())
    current = await life.status()
    assert not current["authorized"]
    assert current["reason"] == "Personal activity access needs review"
    assert not calls
    await life.configure(True)
    replacement = await database.fetchval("SELECT grant_id FROM resident_life")
    assert replacement != grant
    assert await database.fetchval("SELECT revoked_at FROM resident_grants WHERE id=$1", grant)
    assert (await life.status())["authorized"]
    assert await life.due(life._clock())


@pytest.mark.asyncio
async def test_opt_out_budget_and_grant_revoke_prevent_inference(living_resident):
    database, session, replies, calls = living_resident
    await life.configure(True, tokens=1)
    assert not await life.cycle(session)
    assert not calls
    await life.configure(True, tokens=12000, cost=0)
    assert not await life.cycle(session)
    assert not calls
    await life.configure(False)
    assert not await life.cycle(session)
    await life.configure(True, tokens=12000)
    grant = await database.fetchval("SELECT grant_id FROM resident_life")
    assert await store.revoke_grant(str(grant))
    assert not await life.cycle(session)
    assert not calls


@pytest.mark.asyncio
async def test_short_cycles_can_use_two_intervals_on_the_default_daily_budget(
    living_resident,
    monkeypatch,
):
    database, session, replies, calls = living_resident
    start = life._clock()
    replies.extend(
        [
            {
                "action": "start",
                "title": "Patterns",
                "interest": "Geometry",
                "text": "Initial work",
            },
            {"action": "rest"},
        ]
    )
    assert await life.cycle(session)
    monkeypatch.setattr(life, "_clock", lambda: start + timedelta(hours=5))
    assert await life.cycle(session)
    assert len(calls) == 2
    assert await database.fetchval("SELECT bool_and(may_have_dispatched) FROM resident_life_runs")


@pytest.mark.asyncio
async def test_invalid_personal_proposal_does_not_consume_artifact_storage(
    living_resident, monkeypatch
):
    database, session, replies, _ = living_resident
    await life.configure(True, storage=life.ARTIFACT_LIMIT)
    start = life._clock()
    replies.append({"action": "unknown"})
    with pytest.raises(ValueError, match="unknown personal activity"):
        await life.cycle(session)
    assert await database.fetchval("SELECT reserved_bytes FROM resident_life_runs") == 0
    failed = (await life.status())["recent"][0]
    assert failed["status"] == "failed"
    assert "unknown personal activity" in failed["error"]

    monkeypatch.setattr(life, "_clock", lambda: start + timedelta(days=1))
    replies.append(
        {"action": "start", "title": "A new project", "interest": "Geometry", "text": "A real note"}
    )
    assert await life.cycle(session)
    assert (await life.status())["recent"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_personal_cycle_only_offers_projects_that_can_continue(living_resident):
    database, session, replies, calls = living_resident
    await database.execute(
        """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
           VALUES (gen_random_uuid(),'default','Closed project','Geometry','finished'),
                  (gen_random_uuid(),'default','Archived experiment','Patterns','abandoned'),
                  (gen_random_uuid(),'default','Open project','Typography','active')"""
    )
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    prompt = json.loads(calls[0][0][1]["content"])
    assert [row["title"] for row in prompt["earlierProjects"]] == ["Open project"]


@pytest.mark.asyncio
async def test_personal_cycles_rotate_the_optional_project_across_restarts(
    living_resident, monkeypatch
):
    database, session, replies, calls = living_resident
    now = life._clock()
    for offset in range(4):
        await database.execute(
            """INSERT INTO resident_life_projects(id,profile_key,title,interest,updated_at)
               VALUES (gen_random_uuid(),'default',$1,'Patterns',$2)""",
            f"Project {offset + 1}",
            now - timedelta(days=offset),
        )
    replies.extend([{"action": "rest"}, {"action": "rest"}])
    assert await life.cycle(session)
    monkeypatch.setattr(life, "_clock", lambda: now + timedelta(days=1))
    # A fresh cycle uses persisted history to find its place in the rotation.
    assert await life.cycle(session)
    candidates = [
        [row["title"] for row in json.loads(messages[1]["content"])["earlierProjects"]]
        for messages, _ in calls
    ]
    assert candidates == [
        ["Project 1", "Project 2", "Project 3"],
        ["Project 1", "Project 2", "Project 4"],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("authority_loss", ["grant_revoked", "grant_expired", "claim_replaced"])
async def test_authority_loss_during_provider_call_cannot_publish(
    living_resident, monkeypatch, authority_loss
):
    from machina.core.usage import usage_store

    database, session, replies, calls = living_resident
    started, release = asyncio.Event(), asyncio.Event()

    async def complete(*args, **kwargs):
        started.set()
        await release.wait()
        return SimpleNamespace(content='{"action":"start","title":"A","interest":"B","text":"C"}')

    monkeypatch.setattr(usage_store, "complete_call", complete)
    work = asyncio.create_task(life.cycle(session))
    await asyncio.wait_for(started.wait(), 5)
    if authority_loss == "grant_revoked":
        grant = await database.fetchval("SELECT grant_id FROM resident_life")
        assert await store.revoke_grant(str(grant))
    elif authority_loss == "grant_expired":
        await database.execute(
            "UPDATE resident_grants SET expires_at=now()-interval '1 second' "
            "WHERE id=(SELECT grant_id FROM resident_life)"
        )
    else:
        await database.execute(
            "UPDATE sessions SET claim_owner='replacement' WHERE id=$1", session.id
        )
    release.set()
    assert await asyncio.wait_for(work, 5)
    assert (await life.status())["recent"][0]["status"] == "interrupted"
    assert not life.workspace().exists()
    if authority_loss == "claim_replaced":
        assert (
            await database.fetchval("SELECT claim_owner FROM sessions WHERE id=$1", session.id)
            == "replacement"
        )


@pytest.mark.asyncio
async def test_personal_admission_cannot_spend_the_replacement_profiles_schedule(living_resident):
    database, old_session, _replies, _calls = living_resident
    replacement = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(replacement))
    initial = await database.fetchval("SELECT next_at FROM resident_life")
    assert await life._admit(old_session.id, life._clock(), 4_000, 1_000) is None
    assert await database.fetchval("SELECT next_at FROM resident_life") == initial
    assert await life._admit(replacement, life._clock(), 4_000, 1_000) is not None


@pytest.mark.asyncio
async def test_personal_publication_rechecks_claim_expiry_after_waiting_for_ownership(
    living_resident,
):
    database, session, _replies, _calls = living_resident
    run = await life._admit(session.id, life._clock(), 4_000, 1_000)
    assert run is not None
    expires_at = await database.fetchval(
        """UPDATE sessions SET claim_owner='life-fixture',claim_kind='turn',
                  claim_expires_at=clock_timestamp()+interval '2 seconds'
           WHERE id=$1 RETURNING claim_expires_at""",
        session.id,
    )
    activity = life.Activity("start", title="A study", interest="Patterns", text="Draft.")
    publication = None
    try:
        async with database.acquire() as blocker, blocker.transaction():
            await blocker.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", session.id)
            async with database.acquire() as waiting_connection:
                waiting_pid = await waiting_connection.fetchval("SELECT pg_backend_pid()")
            publication = asyncio.create_task(
                life._commit(run, session.id, "life-fixture", activity)
            )
            async with asyncio.timeout(3):
                while not await blocker.fetchval(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))", waiting_pid
                ):
                    assert not publication.done(), "Publication did not wait for the session row"
                    await asyncio.sleep(0.01)
            await blocker.execute("SELECT pg_sleep_until($1::timestamptz)", expires_at)
        assert await publication is None
        assert not life.workspace().exists()
        assert await database.fetchval("SELECT count(*) FROM resident_life_projects") == 0
    finally:
        if publication is not None and not publication.done():
            publication.cancel()
            await asyncio.gather(publication, return_exceptions=True)


@pytest.mark.asyncio
async def test_expired_run_recovers_without_claiming_missed_cycles(living_resident, monkeypatch):
    database, session, replies, calls = living_resident
    now = life._clock()
    abandoned = await life._admit(session.id, now, 9000, 4000)
    later = now + timedelta(days=2)
    monkeypatch.setattr(life, "_clock", lambda: later)
    replies.append({"action": "rest"})

    assert await life.cycle(session)
    assert len(calls) == 1
    assert (
        await database.fetchval("SELECT status FROM resident_life_runs WHERE id=$1", abandoned)
        == "interrupted"
    )
    assert (await life.status())["recent"][0]["status"] == "rested"
    assert not await life.cycle(session)


@pytest.mark.asyncio
async def test_user_interrupt_releases_existing_session_claim(living_resident, monkeypatch):
    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.core.turns import end_turn
    from machina.core.usage import usage_store

    _, session, _, _ = living_resident
    started = asyncio.Event()

    async def complete(*args, **kwargs):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(usage_store, "complete_call", complete)
    running = asyncio.create_task(life.cycle(session))
    await asyncio.wait_for(started.wait(), 5)
    assert not await life.cycle(session)
    assert await life.interrupt(session.id)
    assert await asyncio.wait_for(running, 5)
    token = await TurnLifecycle.acquire_claim(session.id)
    assert token
    await end_turn(session.id, token)
    assert (await life.status())["recent"][0]["status"] == "interrupted"


@pytest.mark.asyncio
async def test_resident_persona_defaults_and_operator_preferences_are_bounded(
    living_resident, monkeypatch
):
    database, session, _, _ = living_resident
    monkeypatch.setattr("machina.resident.rsi.db", database)
    assert (await store.get_profile())["persona"] == store.DEFAULT_PERSONA
    context = await store.resident_context_block(str(session.id))
    assert "persistent digital companion" in context
    assert "Talk like a real person" in context
    assert "（" not in context
    await store.update_profile(persona="Use understated humor.")
    assert "Use understated humor." in await store.resident_context_block(str(session.id))
    await store.log_event(
        "screen", "frontmost", {"app": "An old terminal", "selection": "stale output"}
    )
    greeting = await store.resident_context_block(str(session.id), greeting=True)
    assert greeting.startswith("# Maki")
    assert "Operator's persona preferences" not in greeting
    assert "stale output" not in greeting
    assert "stale output" not in await store.resident_context_block(str(session.id))

    await store.update_profile(shared_memory=True)
    await store.upsert_core_memory("contact_email", "fixture@example.test", source="maki-setup")
    await store.upsert_core_memory("workflow", "Uses a terminal", source="user")
    assert "fixture@example.test" not in await store.core_memory_block(str(session.id))
    shared = await store.core_memory_block("another-session")
    assert "fixture@example.test" not in shared
    assert "Uses a terminal" in shared


@pytest.mark.asyncio
async def test_resident_status_observes_durable_turn_without_local_daemon(
    living_resident, monkeypatch
):
    from machina.gateway.features import resident

    database, session, _, _ = living_resident

    async def profile_status():
        return {"sessionId": str(session.id)}

    monkeypatch.setattr(resident.resident_runtime, "profile_status", profile_status)
    gateway = SimpleNamespace(require_db=lambda: None)
    assert (await resident.resident_status(gateway, {}))["turnRunning"] is False
    await database.execute(
        "UPDATE sessions SET claim_owner='another-gateway', claim_kind='turn', "
        "claim_expires_at=now() + interval '30 seconds' WHERE id=$1",
        session.id,
    )
    status = await resident.resident_status(gateway, {})
    assert status["turnRunning"] is True
    assert not status["daemon"]["running"]


@pytest.mark.asyncio
async def test_resident_submit_receipt_uses_the_claimed_database_clock(
    living_resident, monkeypatch
):
    from datetime import datetime

    from machina.core.turns import end_turn, turn_active
    from machina.gateway import server

    database, session, _, _ = living_resident
    monkeypatch.setattr(server, "db", database)
    gateway = server.Gateway(lambda _frame: None)
    gateway.db_ready = True

    async def get_session(_params):
        return session

    seen = []

    async def run_turn(session_id, turn_id, text):
        assert await turn_active(session_id)
        seen.append((turn_id, text, await database.fetchval("SELECT clock_timestamp()")))

    monkeypatch.setattr(gateway, "get_session", get_session)
    monkeypatch.setattr(gateway, "_run_turn_with_timeout", run_turn)
    receipt = await gateway._prompt_submit({"text": "Test"}, resident_receipt=True)
    session_key = str(session.id)
    try:
        await gateway._turns[session_key]
        assert seen[0][:2] == (receipt["turnId"], "Test")
        assert datetime.fromisoformat(receipt["acceptedAt"]) <= seen[0][2]
    finally:
        await end_turn(session.id, gateway._turn_tokens[session_key])


@pytest.mark.asyncio
@pytest.mark.parametrize("usage_basis,admitted", [("provider", True), ("local_estimate", False)])
async def test_resident_life_reuses_verified_unused_reservations(
    living_resident,
    monkeypatch,
    usage_basis,
    admitted,
):
    database, session, _, _ = living_resident
    # Midday UTC leaves another scheduled cycle inside the same budget day.
    now = life._clock().replace(hour=8, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(life, "_clock", lambda: now)
    await database.execute("UPDATE resident_life SET next_at=$1", now)
    run = await life._admit(session.id, now, 10_000, 40_000)
    assert run
    await database.execute(
        """
        INSERT INTO llm_usage(session_id,agent_id,provider,model,status,reserved_tokens,
            accounted_tokens,purpose,usage_basis,cost_usd,created_at,completed_at)
        VALUES ($1,'maki-life','deepseek','deepseek-chat','complete',10000,900,
            'resident_life',$2,0.001,$3,$4)
        """,
        session.id,
        usage_basis,
        now + timedelta(seconds=1),
        now + timedelta(seconds=2),
    )
    await database.execute(
        """UPDATE resident_life_runs SET status='failed', finished_at=$2, may_have_dispatched=TRUE
           WHERE id=$1""",
        run,
        now + timedelta(seconds=3),
    )
    next_cycle = now + timedelta(hours=5)
    monkeypatch.setattr(life, "_clock", lambda: next_cycle)
    assert bool(await life._admit(session.id, next_cycle, 7_000, 20_000)) is admitted


@pytest.mark.asyncio
@pytest.mark.parametrize("may_have_dispatched", [False, True])
async def test_expired_life_cycle_releases_only_unused_reservations(
    living_resident, may_have_dispatched
):
    database, session, _, _ = living_resident
    now = life._clock().replace(hour=8, minute=0, second=0, microsecond=0)
    await database.execute("UPDATE resident_life SET next_at=$1", now)
    reserved = await life._admit(session.id, now, 10_000, 40_000)
    assert reserved
    if may_have_dispatched:
        await database.execute(
            """ALTER TABLE resident_life_runs DROP COLUMN may_have_dispatched;
               UPDATE schema_meta SET value='2026-11-28.3' WHERE key='runtime_schema_version';"""
        )
        await database.initialize_runtime_schema()

    recovered = await life._admit(session.id, now + timedelta(hours=5), 7_000, 20_000)
    assert bool(recovered) is not may_have_dispatched
    previous = await database.fetchrow(
        "SELECT status,reserved_bytes FROM resident_life_runs WHERE id=$1", reserved
    )
    assert previous["status"] == "interrupted"
    assert previous["reserved_bytes"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("disk_entry", [None, "artifact", "symlink"])
async def test_recovery_releases_storage_only_when_the_run_left_no_file(
    living_resident, disk_entry
):
    database, session, _, _ = living_resident
    now = life._clock().replace(hour=8, minute=0, second=0, microsecond=0)
    await database.execute(
        "UPDATE resident_life SET next_at=$1, storage_bytes=$2", now, life.ARTIFACT_LIMIT
    )
    run_id = await life._admit(session.id, now, 100, 10)
    assert run_id
    await database.execute(
        "UPDATE resident_life_runs SET may_have_dispatched=TRUE WHERE id=$1", run_id
    )
    folder = life.workspace()
    folder.mkdir(exist_ok=True)
    path = folder / f"{run_id}.txt"
    if disk_entry == "artifact":
        path.write_text("Durable data written before the database reply.", encoding="utf-8")
    if disk_entry == "symlink":
        try:
            path.symlink_to(folder / "missing")
        except OSError:
            pytest.skip("symlink creation is unavailable on this Windows host")

    next_run = await life._admit(session.id, now + timedelta(hours=5), 100, 10)
    assert bool(next_run) is (disk_entry is None)
    previous = await database.fetchrow(
        "SELECT status,artifact,reserved_bytes FROM resident_life_runs WHERE id=$1", run_id
    )
    assert previous["status"] == "interrupted" and previous["artifact"] is None
    assert previous["reserved_bytes"] == (0 if disk_entry is None else life.ARTIFACT_LIMIT)
    if disk_entry == "artifact":
        assert path.read_text(encoding="utf-8") == "Durable data written before the database reply."
    if disk_entry == "symlink":
        assert path.is_symlink()


@pytest.mark.asyncio
async def test_resident_provider_failure_is_visible_to_the_notch(living_resident, monkeypatch):
    from machina.core.exceptions import ProviderError
    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.gateway.server import Gateway

    database, session, _, _ = living_resident
    for module in ("machina.core.session", "machina.core.context", "machina.gateway.server"):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    monkeypatch.setattr(TurnLifecycle, "schedule_auto_compact", lambda *_: None)

    class BrokenAgent:
        async def run_stream(self, *_args, **_kwargs):
            if False:
                yield
            raise ProviderError("upstream provisioner detail must stay out of Talk")

    gateway = Gateway(lambda _: None, lambda *_: BrokenAgent(), owns_db=False)
    gateway.db_ready = True
    try:
        ordinary = await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        resident_receipts = []
        for target in (session.id, session.id, ordinary):
            receipt = await gateway._prompt_submit(
                {"sessionId": str(target), "text": "Hello"},
                resident_receipt=target == session.id,
            )
            if target == session.id:
                assert receipt["correlatedHistory"] is True
                resident_receipts.append(receipt["turnId"])
            await asyncio.wait_for(gateway._turns[str(target)], timeout=5)

        history = await gateway.call("session.history", {"sessionId": str(session.id)})
        replies = [entry for entry in history["entries"] if entry["role"] == "assistant"]
        assert len({entry["id"] for entry in replies}) == 2
        assert [entry["turnId"] for entry in reversed(replies)] == resident_receipts
        assert all(entry["failed"] and "model provider" in entry["content"] for entry in replies)
        assert "upstream provisioner" not in str(history)
        harness_history = await gateway.call("session.history", {"sessionId": str(ordinary)})
        assert not any(entry.get("failed") for entry in harness_history["entries"])
    finally:
        await gateway.close()


@pytest.mark.asyncio
async def test_resident_history_matches_only_the_terminal_reply(living_resident, monkeypatch):
    from machina.core.context import context_manager
    from machina.core.models import AgentResponse, StreamEvent
    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.core.turn_phases import TurnPhases
    from machina.gateway.server import Gateway

    database, session, _, _ = living_resident
    for module in ("machina.core.session", "machina.core.context", "machina.gateway.server"):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    monkeypatch.setattr(TurnLifecycle, "schedule_auto_compact", lambda *_: None)

    class ScriptedAgent:
        agent_id = "harness"

        def _schedule_memory_consolidation(self, *_args):
            pass

        def _schedule_learning_review(self, *_args):
            pass

        async def _flush_pending_chunks(self, chunks):
            await context_manager.add_chunks_batch(chunks)
            return True

        async def run_stream(self, session_id, text, **_kwargs):
            phases = TurnPhases(self)
            await phases.append_assistant_content(session_id, "Intermediate progress", [])
            if text == "First question":
                response = await phases.finish_turn_completion(
                    session_id, text, "First answer", [], 0, 1, []
                )
            else:
                response = AgentResponse(content="Second answer")
            yield StreamEvent(type="done", response=response)

    gateway = Gateway(lambda _: None, lambda *_: ScriptedAgent(), owns_db=False)
    gateway.db_ready = True
    try:
        receipts = []
        for text in ("First question", "Second question"):
            receipts.append(
                await gateway._prompt_submit(
                    {"sessionId": str(session.id), "text": text}, resident_receipt=True
                )
            )
            await asyncio.wait_for(gateway._turns[str(session.id)], timeout=5)
        history = await gateway.call("session.history", {"sessionId": str(session.id)})
        assert [(entry["content"], entry.get("turnId")) for entry in history["entries"]] == [
            ("Second answer", receipts[1]["turnId"]),
            ("Intermediate progress", None),
            ("First answer", receipts[0]["turnId"]),
            ("Intermediate progress", None),
        ]
    finally:
        await gateway.close()


@pytest.mark.asyncio
async def test_frontmost_context_coalesces_repeats_and_ignores_private_fields(living_resident):
    from machina.gateway.features.resident import resident_context

    database, _, _, _ = living_resident
    gateway = SimpleNamespace(require_db=lambda: None)
    chrome = {"app": "Chrome", "bundle": "com.google.Chrome"}
    await resident_context(gateway, {**chrome, "selection": "fixture retained secret"})
    await resident_context(gateway, {**chrome, "url": "https://private.example.test"})
    terminal = {"app": "Terminal", "bundle": "com.apple.Terminal"}
    results = await asyncio.gather(*(resident_context(gateway, terminal) for _ in range(3)))
    assert sum(result["recorded"] for result in results) == 1
    await resident_context(gateway, chrome)
    events = await database.fetch("SELECT payload FROM resident_events")
    assert len(events) == 3
    assert all(set(json.loads(event["payload"])) == {"app", "bundle"} for event in events)


def test_empty_machina_home_defaults_to_private_workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(life.config, "get", lambda _key: "")
    monkeypatch.setattr(life.Path, "home", lambda: tmp_path)
    assert life.workspace() == tmp_path / ".machina" / "resident-life"


@pytest.mark.asyncio
async def test_personal_revision_and_episode_survive_to_the_next_cycle(
    living_resident, monkeypatch
):
    database, session, replies, calls = living_resident
    artifact = "Known beginning. " + "x" * 340 + "Verified result across restarts."
    replies.append(
        {
            "action": "start",
            "title": "Experiment notebook",
            "interest": "Patterns",
            "text": artifact,
            "reflection": "I found a second arrangement.",
        }
    )
    assert await life.cycle(session)
    run = (await life.status())["recent"][0]
    episode = await database.fetchval(
        "SELECT content FROM memories WHERE session_id=$1 AND agent_id='maki-life'", session.id
    )
    assert "Experiment notebook" in episode and "I found a second arrangement." in episode
    assert run["artifact"] in episode
    conversation_context = await store.resident_context_block(str(session.id))
    assert '"artifactStatus": "verified"' in conversation_context
    assert '"interest": "Patterns"' in conversation_context
    assert run["finished_at"].isoformat() in conversation_context
    assert "I found a second arrangement." in conversation_context
    assert "Known beginning" in conversation_context

    tomorrow = life._clock() + timedelta(days=1)
    monkeypatch.setattr(life, "_clock", lambda: tomorrow)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    assert "Verified result across restarts." in calls[-1][0][1]["content"]

    path = life.workspace() / run["artifact"]
    path.write_text("Unexpected external change")
    conversation_context = await store.resident_context_block(str(session.id))
    assert '"artifactStatus": "unavailable"' in conversation_context
    assert run["finished_at"].isoformat() in conversation_context
    assert "Known beginning" not in conversation_context
    assert "Unexpected external change" not in conversation_context
    monkeypatch.setattr(life, "_clock", lambda: tomorrow + timedelta(days=1))
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    prompt = calls[-1][0][1]["content"]
    assert "Unexpected external change" not in prompt
    assert 'lastArtifactStatus": "unavailable' in prompt


@pytest.mark.asyncio
async def test_personal_cycle_offers_one_grounded_initiative_and_rest_is_silent(
    living_resident, monkeypatch
):
    from machina.resident import initiative

    database, session, replies, _ = living_resident
    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))
    # Keep the fixture in the recent past so PostgreSQL ``now()`` is always
    # ahead of the simulated run window, regardless of the wall-clock hour.
    now = life._clock().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    monkeypatch.setattr(life, "_clock", lambda: now)
    await database.execute("UPDATE resident_life SET next_at=$1", now)
    replies.append(
        {
            "action": "start",
            "title": "Connections",
            "interest": "combinatorics",
            "text": "First pattern",
            "reflection": "The pattern admits another arrangement.",
        }
    )
    assert await life.cycle(session)

    state = await life.status()
    [item] = state["initiative"]["pending"]
    run = state["recent"][0]
    assert item["state"] == "ready"
    assert item["reference"] == f"personal-run:{run['id']}"
    assert item["evidence"] == {
        "runId": run["id"],
        "projectId": state["projects"][0]["id"],
        "artifact": run["artifact"],
        "revision": run["revision"],
    }
    assert "Connections" in item["summary"]
    payload = json.loads(
        await database.fetchval("SELECT payload FROM resident_events WHERE source='initiative'")
    )
    assert payload["decision"] == "share_now"
    assert payload["evidence"]["runId"] == run["id"]

    later = now + timedelta(minutes=1)
    monkeypatch.setattr(life, "_clock", lambda: later)
    await database.execute("UPDATE resident_life SET next_at=$1", later)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    assert (
        await database.fetchval("SELECT count(*) FROM resident_events WHERE source='initiative'")
        == 1
    )


@pytest.mark.asyncio
async def test_truncated_proposal_is_repaired_once(living_resident, monkeypatch):
    """A truncated JSON plan gets one JSON-only retry, not a failed day."""
    database, session, _, _ = living_resident
    calls: list[list[dict]] = []

    async def fake_think(provider, session_id, owner, run, messages):
        calls.append(messages)
        if len(calls) == 1:
            return '{"action":"start","title":"Broken'
        return json.dumps(
            {
                "action": "start",
                "title": "Repaired project",
                "interest": "Geometry",
                "text": "A real note after the repair.",
            }
        )

    monkeypatch.setattr(life, "_think", fake_think)
    assert await life.cycle(session)
    assert len(calls) == 2
    assert "not valid JSON" in calls[1][-1]["content"]
    assert (await life.status())["recent"][0]["status"] == "completed"
