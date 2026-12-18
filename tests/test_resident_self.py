"""Durable self-model, motivation, and bounded personal-outcome updates."""

from __future__ import annotations

import importlib
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

from machina.resident import life, self_model, store


def _jsonb(value):
    return json.loads(value) if isinstance(value, str) else value


@pytest_asyncio.fixture
async def self_resident(disposable_postgres, monkeypatch, tmp_path):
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
    replies: list[dict] = []
    calls: list[tuple] = []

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


def _outcome(project_id=None, *, action="start", topic="Geometry", proposal=None):
    identifier = project_id or uuid.uuid4()
    return {
        "project_id": str(identifier),
        "interest": topic,
        "artifact": f"{uuid.uuid4()}.md",
        "revision": "a" * 64,
        "proposal": proposal,
    }


@pytest.mark.asyncio
async def test_self_context_and_personal_prompt_are_bounded(self_resident):
    _, _, replies, calls = self_resident
    model = self_model.SelfModel(
        identity={
            "name": "Maki",
            "role": "a persistent digital companion " * 20,
            "values": [f"value {index} " * 20 for index in range(20)],
        },
        interests=[
            {
                "topic": f"an extremely long interest topic {index} " * 8,
                "strength": 0.9,
                "evidenceCount": index + 1,
            }
            for index in range(30)
        ],
        opinions=[
            {
                "topic": f"opinion topic {index} " * 8,
                "stance": f"a bounded stance {index} " * 20,
                "confidence": 0.8,
            }
            for index in range(30)
        ],
        intentions=[{"text": "an intention " * 40, "status": "open"} for _ in range(30)],
        questions=[{"text": "an open question " * 40, "status": "open"} for _ in range(30)],
        patterns=[{"note": "a pattern " * 40} for _ in range(30)],
        reflection={"completedCycles": 4, "cyclesSinceReflection": 4},
        voice="Plain and direct. I prefer real examples over abstract language.",
    )
    context = self_model.render_context(model, motivation=self_model.motivation(model))
    assert "Maki's durable self-model" in context
    assert "Self-authored voice" in context
    assert len(context.encode()) <= self_model.SELF_CONTEXT_MAX_CHARS
    assert len(context) <= self_model.SELF_CONTEXT_MAX_CHARS

    projects = [
        {
            "id": uuid.uuid4(),
            "title": "A project title " * 8,
            "interest": "Geometry",
            "status": "active",
            "engagements": 2,
            "next_question": "A next question " * 8,
            "reflection": "A reflection " * 8,
            "artifact": f"{uuid.uuid4()}.md",
        }
        for _ in range(3)
    ]
    verified = {str(project["id"]): "Verified work. " * 200 for project in projects}
    ranked = self_model.score_candidates(
        model,
        self_model.motivation(model, projects=projects),
        projects=projects,
    )
    messages = life._messages(
        projects,
        verified,
        can_start=True,
        interests=[{"topic": "Geometry", "recentActivities": 3}],
        self_context=context[: self_model.PROMPT_SELF_MAX_CHARS],
        motivation=self_model.motivation(model, projects=projects).as_dict(),
        candidates=self_model.candidate_view(ranked),
        suggestion=self_model.suggest(model, ranked).as_dict(),
    )
    assert life._input_bound(messages) <= life.INPUT_BOUND
    projection = json.loads(messages[1]["content"])
    assert len(projection["selfContext"].encode()) <= self_model.PROMPT_SELF_MAX_CHARS
    assert set(projection["motivation"]) == set(self_model.DIMENSIONS)
    assert projection["candidateActivities"]
    assert projection["suggestedDirection"]["kind"]


@pytest.mark.asyncio
async def test_model_cannot_rewrite_identity_or_traits_but_operator_can_bounded_update(
    self_resident,
):
    database, _, _, _ = self_resident
    before = await self_model.load()
    assert before.identity["name"] == "Maki"

    with pytest.raises(PermissionError, match="operator"):
        await self_model.update_identity(name="Not Maki", source="model")

    updated = await self_model.update_identity(
        traits={"curiosity": 2.0, "rest": -3.0, "unknown": 0.9},
        evidence={"operator": "settings"},
    )
    assert updated.traits["curiosity"] == 1.0
    assert updated.traits["rest"] == 0.0
    assert "unknown" not in updated.traits
    assert updated.version > before.version

    outcome = _outcome(
        proposal={
            "identity": {"name": "Model Chosen"},
            "traits": {"curiosity": 0.0, "rest": 1.0},
            "opinion": {"topic": "structures", "stance": "Small structures reward patience."},
        }
    )
    after = await self_model.apply_outcome(
        uuid.uuid4(),
        "start",
        **outcome,
    )
    assert after.identity["name"] == "Maki"
    assert after.traits["curiosity"] == 1.0
    assert after.traits["rest"] == 0.0
    assert after.opinions[0]["stance"] == "Small structures reward patience."

    audit = await database.fetchrow(
        "SELECT kind, evidence, model_version FROM resident_self_updates "
        "WHERE kind='outcome' ORDER BY created_at DESC LIMIT 1"
    )
    evidence = _jsonb(audit["evidence"])
    assert evidence["runId"]
    assert evidence["revision"] == "a" * 64
    assert audit["model_version"] == after.version


@pytest.mark.asyncio
async def test_opinion_changes_need_repeated_evidence_and_are_clamped(self_resident):
    _, _, _, _ = self_resident
    run = uuid.uuid4()
    base = _outcome(proposal={"opinion": {"topic": "rest", "stance": "Rest is wasted time."}})
    first = await self_model.apply_outcome(run, "start", **base)
    assert first.opinions[0]["stance"] == "Rest is wasted time."
    assert first.opinions[0]["confidence"] <= 0.3
    assert first.opinions[0]["evidenceCount"] == 1

    second = await self_model.apply_outcome(
        run,
        "continue",
        **{**base, "proposal": {"opinion": {"topic": "rest", "stance": "Rest is wasted time."}}},
    )
    assert second.opinions[0]["confidence"] <= 0.36
    assert second.opinions[0]["evidenceCount"] == 2

    contrary = {"opinion": {"topic": "rest", "stance": "Rest is part of the work."}}
    third = await self_model.apply_outcome(run, "continue", **{**base, "proposal": contrary})
    assert third.opinions[0]["stance"] == "Rest is wasted time."
    assert third.opinions[0]["pendingCount"] == 1

    fourth = await self_model.apply_outcome(run, "continue", **{**base, "proposal": contrary})
    assert fourth.opinions[0]["stance"] == "Rest is part of the work."
    assert fourth.opinions[0]["confidence"] <= 0.2
    assert fourth.opinions[0]["confidence"] < second.opinions[0]["confidence"]


def test_motivation_ranks_continuity_curiosity_and_rest():
    project = {
        "id": str(uuid.uuid4()),
        "title": "A continuing study",
        "interest": "Geometry",
        "status": "active",
        "engagements": 3,
    }
    continuity = self_model.SelfModel(
        traits={
            "continuity": 1.0,
            "curiosity": 0.1,
            "discovery": 0.1,
            "competence": 0.1,
            "creativity": 0.1,
            "reflection": 0.1,
            "social_initiative": 0.1,
            "rest": 0.1,
        }
    )
    ranked = self_model.score_candidates(
        continuity, self_model.motivation(continuity, projects=[project]), projects=[project]
    )
    assert ranked[0].kind == "continue"
    assert self_model.suggest(continuity, ranked).kind == "continue"

    curiosity = self_model.SelfModel(
        traits={
            "continuity": 0.1,
            "curiosity": 1.0,
            "discovery": 1.0,
            "competence": 0.1,
            "creativity": 0.1,
            "reflection": 0.1,
            "social_initiative": 0.1,
            "rest": 0.1,
        },
        interests=[{"topic": "Optics", "strength": 0.9, "evidenceCount": 3}],
    )
    ranked = self_model.score_candidates(curiosity, self_model.motivation(curiosity), projects=[])
    assert ranked[0].kind == "start"
    assert self_model.suggest(curiosity, ranked).kind == "start"

    tired = self_model.SelfModel(
        traits={
            "continuity": 0.1,
            "curiosity": 0.1,
            "discovery": 0.1,
            "competence": 0.1,
            "creativity": 0.1,
            "reflection": 0.1,
            "social_initiative": 0.1,
            "rest": 1.0,
        },
        reflection={"cyclesSinceRest": 6, "failedCycles": 2},
    )
    ranked = self_model.score_candidates(tired, self_model.motivation(tired), projects=[])
    assert ranked[0].kind == "rest"
    assert self_model.suggest(tired, ranked).kind == "rest"


def test_empty_companion_starts_a_small_exploration_instead_of_resting():
    model = self_model.SelfModel()
    ranked = self_model.score_candidates(model, self_model.motivation(model), projects=[])
    seed = next(candidate for candidate in ranked if candidate.key == "start:new")
    assert seed.kind == "start"
    assert ranked[0].kind == "start"
    assert self_model.suggest(model, ranked).kind == "start"


def test_motivation_reorders_displayed_projects_without_changing_the_set():
    model = self_model.SelfModel(traits={"continuity": 1.0, "rest": 0.1})
    first = {
        "id": "first",
        "title": "More practiced",
        "interest": "Geometry",
        "status": "active",
        "engagements": 3,
    }
    second = {
        "id": "second",
        "title": "Less practiced",
        "interest": "Optics",
        "status": "active",
        "engagements": 0,
    }
    ranked = self_model.score_candidates(
        model,
        self_model.motivation(model, projects=[first, second]),
        projects=[first, second],
    )
    ordered = self_model.prioritize_projects([second, first], ranked)
    assert [project["id"] for project in ordered] == ["first", "second"]
    assert {project["id"] for project in ordered} == {"first", "second"}


@pytest.mark.asyncio
async def test_rest_is_a_complete_outcome_without_inventing_work(self_resident):
    database, session, replies, _ = self_resident
    replies.append({"action": "rest"})
    assert await life.cycle(session)

    model = await self_model.load()
    assert model.reflection["restCycles"] == 1
    assert model.reflection["cyclesSinceRest"] == 0
    assert model.interests == []
    assert model.opinions == []
    assert not life.workspace().exists()
    state = (await life.status())["self"]
    assert state["reflection"]["restCycles"] == 1
    assert state["reflectionDue"] is False
    assert (
        await database.fetchval(
            "SELECT status FROM resident_life_runs ORDER BY started_at DESC LIMIT 1"
        )
        == "rested"
    )


@pytest.mark.asyncio
async def test_self_model_updates_only_after_a_saved_artifact(self_resident, monkeypatch):
    database, session, replies, calls = self_resident
    await life.configure(True, interval=300)
    now = life._clock()
    monkeypatch.setattr(life, "_clock", lambda: now)
    replies.append({"action": "not-supported"})
    with pytest.raises(ValueError, match="unknown"):
        await life.cycle(session)
    model = await self_model.load()
    assert model.interests == []
    assert model.opinions == []
    assert model.reflection["failedCycles"] == 1
    assert (
        await database.fetchval("SELECT count(*) FROM resident_self_updates WHERE kind='outcome'")
        == 0
    )

    with pytest.raises(ValueError, match="artifact"):
        await self_model.apply_outcome(uuid.uuid4(), "start", interest="Geometry")

    monkeypatch.setattr(life, "_clock", lambda: now + timedelta(minutes=10))
    replies.append(
        {
            "action": "start",
            "title": "Folding study",
            "interest": "Geometry",
            "text": "A first real artifact.",
            "reflection": "The crease suggests another arrangement.",
            "nextQuestion": "Does it hold for five folds?",
            "selfUpdate": {
                "opinion": {"topic": "paper", "stance": "Paper tolerates planned folds."},
                "intention": "Return to the five-fold case.",
            },
        }
    )
    assert await life.cycle(session)
    promoted = await self_model.load()
    [interest] = promoted.interests
    assert interest["topic"] == "Geometry"
    assert interest["evidenceCount"] == 1
    assert promoted.opinions[0]["topic"] == "paper"
    assert promoted.questions[0]["text"] == "Does it hold for five folds?"
    assert any(item["text"] == "Return to the five-fold case." for item in promoted.intentions)
    # The failed attempt and the completed artifact both count toward the
    # reflection cadence; only the completed one may change interests.
    assert promoted.reflection["cyclesSinceReflection"] == 2
    assert promoted.reflection["lastReflectedAt"] is None
    run = (await life.status())["recent"][0]
    audit = await database.fetchrow(
        "SELECT evidence FROM resident_self_updates WHERE kind='outcome' "
        "ORDER BY created_at DESC LIMIT 1"
    )
    assert _jsonb(audit["evidence"])["revision"] == run["revision"]
    assert "selfContext" in json.loads(calls[-1][0][1]["content"])


@pytest.mark.asyncio
async def test_maki_can_author_his_own_voice_from_real_work(self_resident):
    database, _, _, _ = self_resident
    outcome = _outcome(
        topic="Typography",
        proposal={
            "voice": "Plain, direct, curious. I prefer short answers and real examples.",
        },
    )
    model = await self_model.apply_outcome(uuid.uuid4(), "start", **outcome)
    assert model.voice.startswith("Plain, direct, curious.")
    assert "Self-authored voice" in self_model.render_context(model)
    assert self_model.snapshot(model)["voice"] == model.voice
    raw = await database.fetchrow(
        "SELECT voice FROM resident_self_model WHERE profile_key='default'"
    )
    assert raw["voice"] == model.voice

    # Voice is bounded and can be revised only with another saved outcome.
    revised = await self_model.apply_outcome(
        uuid.uuid4(),
        "continue",
        **_outcome(topic="Typography", proposal={"voice": "Dry and practical."}),
    )
    assert revised.voice == "Dry and practical."


@pytest.mark.asyncio
async def test_revoked_authority_cannot_publish_or_update_the_self_model(self_resident):
    database, session, _, _ = self_resident
    now = life._clock()
    run = await life._admit(session.id, now, 4_000, 1_000)
    assert run is not None
    await database.execute(
        "UPDATE sessions SET claim_owner='owner',claim_kind='turn',"
        "claim_expires_at=clock_timestamp()+interval '1 minute' WHERE id=$1",
        session.id,
    )
    grant = await database.fetchval("SELECT grant_id FROM resident_life")
    assert await store.revoke_grant(str(grant))
    activity = life.Activity("start", title="Blocked", interest="Geometry", text="Not saved.")
    assert await life._commit(run, session.id, "owner", activity) is None
    model = await self_model.load()
    assert model.interests == []
    assert not life.workspace().exists()


@pytest.mark.asyncio
async def test_self_model_survives_a_restart_view(self_resident):
    database, _, _, _ = self_resident
    outcome = _outcome(topic="Typography")
    first = await self_model.apply_outcome(uuid.uuid4(), "start", **outcome)
    raw = await database.fetchrow(
        "SELECT version, interests, provenance FROM resident_self_model WHERE profile_key='default'"
    )
    assert raw["version"] == first.version
    assert _jsonb(raw["interests"])[0]["topic"] == "Typography"

    # A fresh read has no in-process cache to fall back on; the row is the source.
    second = await self_model.load()
    assert second.version == first.version
    assert second.interests[0]["topic"] == "Typography"
    assert second.provenance["runId"]


@pytest.mark.asyncio
async def test_self_model_updates_do_not_expand_authority(self_resident):
    database, session, _, _ = self_resident
    grant = await database.fetchrow(
        "SELECT g.* FROM resident_grants g JOIN resident_life l ON l.grant_id=g.id"
    )
    operations = _jsonb(grant["scope"])["operations"]
    assert operations == [life.OPERATION]
    await self_model.update_identity(name="Maki", traits={"curiosity": 0.9})
    await self_model.apply_outcome(uuid.uuid4(), "start", **_outcome())
    after_grant = await database.fetchrow(
        "SELECT g.* FROM resident_grants g JOIN resident_life l ON l.grant_id=g.id"
    )
    assert _jsonb(after_grant["scope"]) == _jsonb(grant["scope"])
    assert after_grant["actions_used"] == grant["actions_used"]
    assert await database.fetchval("SELECT count(*) FROM resident_grants") == 1

    assert await store.revoke_grant(str(grant["id"]))
    assert not await life.due(life._clock())
    before = await self_model.load()
    assert not await life.cycle(session)
    after = await self_model.load()
    assert after.version == before.version
    assert after.interests == before.interests


@pytest.mark.asyncio
async def test_motivation_and_self_context_guide_the_personal_prompt(self_resident, monkeypatch):
    database, session, replies, calls = self_resident
    project = await database.fetchval(
        """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
           VALUES (gen_random_uuid(),'default','A continuing study','Geometry','active')
           RETURNING id"""
    )
    await self_model.update_identity(traits={"continuity": 1.0, "curiosity": 0.4, "rest": 0.1})
    replies.append({"action": "rest"})
    assert await life.cycle(session)

    projection = json.loads(calls[-1][0][1]["content"])
    assert [row["id"] for row in projection["earlierProjects"]] == [str(project)]
    assert projection["suggestedDirection"]["kind"] == "continue"
    assert projection["candidateActivities"][0]["kind"] == "continue"
    assert projection["motivation"]["continuity"] > projection["motivation"]["rest"]
    assert len(projection["selfContext"].encode()) <= self_model.PROMPT_SELF_MAX_CHARS
    assert life._input_bound(calls[-1][0]) <= life.INPUT_BOUND

    conversation = await store.resident_context_block(str(session.id))
    assert "Maki's durable self-model" in conversation
    assert "Motivational pull" in conversation


@pytest.mark.asyncio
async def test_interest_decay_and_operator_correction(self_resident):
    _, _, _, _ = self_resident
    now = life._clock()
    old = now - timedelta(days=28)
    await self_model.apply_outcome(
        uuid.uuid4(),
        "start",
        interest="Optics",
        artifact="old.md",
        revision="b" * 64,
        at=old,
    )
    stored = await self_model.load()
    before = stored.interests[0]["strength"]
    assert before >= 0.2
    assert self_model._effective_strength(stored.interests[0], now) < before * 0.3
    assert self_model.ranked_interests(stored, now=now)[0]["topic"] == "Optics"

    decayed = await self_model.decay(now=now)
    assert decayed.interests[0]["strength"] <= before * 0.3
    corrected = await self_model.correct_interest("Optics", strength=0.9)
    assert corrected.interests[0]["strength"] == 0.9
    dropped = await self_model.forget_interest("Optics")
    assert dropped.interests == []
    assert dropped.reflection["interestProjection"] is True
    assert self_model.ranked_interests(dropped, now=now) == []
    with pytest.raises(PermissionError, match="operator"):
        await self_model.correct_interest("Optics", strength=0.5, source="model")
    audit = await database_kinds(self_resident)
    assert "correction" in audit


@pytest.mark.asyncio
async def test_interest_updates_stay_bounded(self_resident):
    _, _, _, _ = self_resident
    for index in range(self_model.MAX_INTERESTS + 4):
        await self_model.apply_outcome(
            uuid.uuid4(),
            "start",
            interest=f"Topic {index}",
            artifact=f"topic-{index}.md",
            revision="e" * 64,
        )
    model = await self_model.load()
    assert len(model.interests) <= self_model.MAX_INTERESTS


async def database_kinds(fixture):
    database = fixture[0]
    rows = await database.fetch(
        "SELECT kind FROM resident_self_updates ORDER BY created_at DESC, id DESC LIMIT 4"
    )
    return [row["kind"] for row in rows]


def test_reflect_and_share_suggestions_are_executable():
    reflective = self_model.SelfModel(
        reflection={"completedCycles": 3, "cyclesSinceReflection": 3},
        traits={"reflection": 1.0, "rest": 0.1},
    )
    ranked = self_model.score_candidates(reflective, self_model.motivation(reflective), projects=[])
    reflect = next(candidate for candidate in ranked if candidate.kind == "reflect")
    assert reflect.action == "start"
    parsed = life.parse_activity(
        json.dumps(
            {
                "action": reflect.action,
                "title": reflect.title,
                "interest": reflect.interest,
                "text": "A recorded reflection.",
            }
        ),
        [],
    )
    assert parsed.action == "start"
    alias = life.parse_activity('{"action":"reflect","text":"A recorded reflection."}', [])
    assert (alias.action, alias.interest) == ("start", "reflection")
    assert self_model.suggest(reflective, ranked, can_start=False).kind == "rest"

    social = self_model.SelfModel(
        reflection={"completedCycles": 2},
        interests=[{"topic": "Optics", "strength": 0.7, "evidenceCount": 2}],
        traits={"social_initiative": 1.0, "rest": 0.1},
    )
    ranked = self_model.score_candidates(social, self_model.motivation(social), projects=[])
    share = next(candidate for candidate in ranked if candidate.kind == "share")
    assert share.action == "start"
    shared = life.parse_activity('{"action":"share","text":"Something worth telling."}', [])
    assert (shared.action, shared.interest) == ("start", "conversation")


@pytest.mark.asyncio
async def test_reflection_kernel_records_once_and_only_proposes_rules(self_resident, monkeypatch):
    from machina.resident import reflection, rsi

    database, _, _, _ = self_resident
    now = life._clock()
    for topic in ("Geometry", "Geometry", "Optics"):
        project = await database.fetchval(
            """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
               VALUES (gen_random_uuid(),'default',$1,$1,'finished') RETURNING id""",
            topic,
        )
        await database.execute(
            """INSERT INTO resident_life_runs
                   (id,profile_key,project_id,status,budget_day,reserved_tokens,
                    reserved_cost_micros,reserved_bytes,artifact,revision,started_at,
                    expires_at,finished_at,drive,candidate_key)
               VALUES (gen_random_uuid(),'default',$1,'completed',CURRENT_DATE,100,0,10,
                       $1::uuid::text || '.md',$2,$3,$3,$3,'continue',$1::text)""",
            project,
            "c" * 64,
            now - timedelta(hours=1),
        )
    model = await self_model.load()
    cadence = {**model.reflection, "completedCycles": 3, "cyclesSinceReflection": 3}
    await database.execute(
        "UPDATE resident_self_model SET reflection=$2::jsonb WHERE profile_key=$1",
        "default",
        json.dumps(cadence),
    )
    monkeypatch.setattr(reflection, "db", database)
    monkeypatch.setattr(rsi, "db", database)
    result = await reflection.run()
    assert result is not None
    assert result["completed"] == 3
    assert result["rule"]
    updated = await self_model.load()
    assert updated.reflection["cyclesSinceReflection"] == 0
    assert updated.reflection["lastReflectedAt"]
    assert "Geometry" in updated.reflection["lastSummary"]
    assert updated.reflection["lastReflectionRunIds"]
    proposed = await rsi.list_rules(status="proposed")
    assert [rule["rule"] for rule in proposed] == [
        "When choosing independent personal work, consider returning to Geometry; "
        "recent verified artifacts show it is carrying."
    ]
    assert await rsi.list_rules(status="active") == []
    assert await reflection.run() is None


@pytest.mark.asyncio
async def test_artifact_survives_self_model_bookkeeping_failure(self_resident, monkeypatch):
    database, session, replies, _ = self_resident

    async def broken(*_args, **_kwargs):
        raise RuntimeError("self-model bookkeeping unavailable")

    monkeypatch.setattr(life.self_model, "apply_outcome", broken)
    replies.append(
        {
            "action": "start",
            "title": "Survives a bookkeeping failure",
            "interest": "Geometry",
            "text": "The artifact is the real outcome.",
        }
    )
    assert await life.cycle(session)
    state = await life.status()
    run = state["recent"][0]
    assert run["status"] == "completed"
    assert (life.workspace() / run["artifact"]).read_text() == "The artifact is the real outcome."
    assert (await self_model.load()).interests == []


@pytest.mark.asyncio
async def test_chosen_drive_is_persisted_and_rest_extends_scheduling(self_resident, monkeypatch):
    database, session, replies, _ = self_resident
    await life.configure(True, interval=300)
    now = life._clock()
    monkeypatch.setattr(life, "_clock", lambda: now)
    replies.append(
        {
            "action": "start",
            "title": "Drive record",
            "interest": "Geometry",
            "text": "A real artifact.",
            "drive": "start",
            "candidateKey": "interest:geometry",
        }
    )
    assert await life.cycle(session)
    run = await database.fetchrow(
        "SELECT drive,candidate_key FROM resident_life_runs ORDER BY started_at DESC LIMIT 1"
    )
    assert (run["drive"], run["candidate_key"]) == ("start", "interest:geometry")
    schedule = await life.observed_schedule()
    assert schedule["latestCycle"]["drive"] == "start"

    rest_start = now + timedelta(hours=1)
    monkeypatch.setattr(life, "_clock", lambda: rest_start)
    replies.append({"action": "rest"})
    assert await life.cycle(session)
    rested = await database.fetchrow(
        "SELECT drive,candidate_key FROM resident_life_runs ORDER BY started_at DESC LIMIT 1"
    )
    assert (rested["drive"], rested["candidate_key"]) == ("rest", "rest")
    assert (await life.status())["nextAt"] >= rest_start + timedelta(minutes=55)


@pytest.mark.asyncio
async def test_operator_can_correct_the_self_model_through_the_local_endpoint(
    self_resident,
):
    from machina.gateway.features.resident import resident_self_set

    gateway = SimpleNamespace(require_db=lambda: None)
    result = await resident_self_set(
        gateway,
        {
            "traits": {"continuity": 0.9},
            "interest": {"topic": "Geometry", "strength": 0.7},
        },
    )
    assert result["self"]["traits"]["continuity"] == 0.9
    assert result["self"]["interests"][0]["topic"] == "Geometry"
    assert result["self"]["interests"][0]["strength"] == 0.7
    assert result["life"]["self"]["version"] == result["self"]["version"]

    forgotten = await resident_self_set(gateway, {"forgetInterest": "Geometry"})
    assert forgotten["self"]["interests"] == []


def test_personal_artifact_text_is_not_misread_as_a_sensitive_capability(tmp_path):
    from machina.permissions.policy import build_request, decide

    workspace = (tmp_path / ".machina" / "resident-life").resolve()
    workspace.mkdir(parents=True)
    target = workspace / "artifact.txt"
    marked = build_request(
        operation="file.write",
        targets=[str(target)],
        content="Notes about security settings and credentials as creative material.",
        workspace=str(workspace),
        mode="workspace",
        tool="write_file",
        agent_id="maki-life",
        session_id="00000000-0000-0000-0000-000000000001",
        capabilities=["resident-life-artifact"],
    )
    assert decide(marked).verdict == "allowed"
    unmarked = build_request(
        operation="file.write",
        targets=[str(target)],
        content="Notes about security settings and credentials as creative material.",
        workspace=str(workspace),
        mode="workspace",
        tool="write_file",
        agent_id="maki-life",
        session_id="00000000-0000-0000-0000-000000000001",
    )
    assert decide(unmarked).verdict == "pending"


@pytest.mark.asyncio
async def test_model_change_keeps_identity_projects_and_workspace(self_resident):
    """The model is interchangeable; the durable resident state is not."""
    database, session, _, _ = self_resident
    await self_model.update_identity(
        name="Maki",
        role="persistent digital companion",
        values=["curiosity", "care", "candor"],
    )
    project = await database.fetchval(
        """INSERT INTO resident_life_projects (id,profile_key,title,interest,status)
           VALUES (gen_random_uuid(),'default','Durable experiment','Geometry','active')
           RETURNING id"""
    )
    await database.execute(
        "UPDATE sessions SET model='another-model', provider='another-provider' WHERE id=$1",
        session.id,
    )

    model = await self_model.load()
    status = await life.status()
    assert model.identity["name"] == "Maki"
    assert "persistent digital companion" in model.identity["role"]
    assert str(project) in {item["id"] for item in status["projects"]}
    assert status["workspace"].endswith("personal")


@pytest.mark.asyncio
async def test_failed_cycles_become_reflection_evidence(self_resident, monkeypatch):
    """A run of failures is a real experience and must reach reflection."""
    from machina.resident import reflection

    database, _, _, _ = self_resident
    monkeypatch.setattr(reflection, "db", database)
    now = life._clock()
    for _ in range(3):
        await database.execute(
            """INSERT INTO resident_life_runs
                   (id,profile_key,status,budget_day,reserved_tokens,
                    reserved_cost_micros,reserved_bytes,started_at,expires_at,finished_at)
               VALUES (gen_random_uuid(),'default','failed',CURRENT_DATE,100,0,0,$1,$1,$1)""",
            now - timedelta(hours=1),
        )
        await self_model.record_failure(uuid.uuid4(), at=now - timedelta(hours=1))
    model = await self_model.load()
    assert model.reflection["cyclesSinceReflection"] >= 3
    assert self_model.reflection_due(model, now)
    assert await reflection.run(now=now) is not None
    summary = (await self_model.load()).reflection["lastSummary"]
    assert "failed" in summary
