"""Maki may speak first only for a grounded, meaningful reason."""

from __future__ import annotations

import hashlib
import importlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from machina.resident import daemon, initiative, life, self_model, store

NOW = datetime.now(UTC).replace(microsecond=0)
_REAL_QUIET_WINDOW = initiative.quiet_window


def candidate(**overrides) -> initiative.Candidate:
    values = {
        "kind": "discovery",
        "summary": "A verified note from today's work.",
        "novelty": 0.6,
        "relevance": 0.55,
        "urgency": 0.3,
        "source": "personal-run:11111111-1111-1111-1111-111111111111",
        "evidence": {
            "runId": "11111111-1111-1111-1111-111111111111",
            "artifact": "11111111-1111-1111-1111-111111111111.md",
        },
    }
    values.update(overrides)
    return initiative.Candidate(**values)


@pytest_asyncio.fixture
async def resident(disposable_postgres, monkeypatch):
    database = disposable_postgres
    db_module = importlib.import_module("machina.db.connection")
    monkeypatch.setattr(db_module, "db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(life, "db", database)
    monkeypatch.setattr(initiative, "db", database)
    monkeypatch.setattr(self_model, "db", database)
    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        model="deepseek-chat",
        provider="deepseek",
    )
    await store.update_profile(session_id=str(session.id))
    await database.execute(
        "INSERT INTO resident_life (profile_key) VALUES ('default') ON CONFLICT DO NOTHING"
    )
    return database, session


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))


async def personal_run(
    database,
    root,
    *,
    action="start",
    title="A small study",
    text="The saved note contains a real observation.",
    question="",
    reflection="The result suggests a follow-up.",
    finished_at=None,
    project_id=None,
):
    if project_id is None:
        project_id = await database.fetchval(
            """
            INSERT INTO resident_life_projects
                (id, profile_key, title, interest, status, next_question)
            VALUES (gen_random_uuid(), 'default', $1, 'patterns', $2, $3)
            RETURNING id
            """,
            title,
            "finished" if action == "finish" else "active",
            question,
        )
    run_id = uuid.uuid4()
    artifact = f"{run_id}.md"
    root.mkdir(parents=True, exist_ok=True)
    (root / artifact).write_text(text, encoding="utf-8")
    revision = hashlib.sha256(text.encode()).hexdigest()
    await database.execute(
        """
        INSERT INTO resident_life_runs
            (id, profile_key, project_id, status, budget_day, reserved_tokens,
             reserved_cost_micros, reserved_bytes, artifact, revision, observation,
             reflection, started_at, expires_at, finished_at)
        VALUES ($1, 'default', $2, 'completed', CURRENT_DATE, 0, 0, $3, $4, $5, $6, $7,
                $8, $8, $8)
        """,
        run_id,
        project_id,
        len(text.encode()),
        artifact,
        revision,
        text[:300],
        reflection,
        finished_at or NOW,
    )
    return run_id, project_id, artifact, revision


def test_meaningful_discovery_shares_now():
    decision = initiative.decide(candidate(), now=NOW)
    assert decision.outcome == initiative.SHARE_NOW
    assert decision.score >= initiative.MIN_SCORE
    assert decision.defer_until is None


@pytest.mark.parametrize("kind", ["greeting", "loneliness", "engagement_bait"])
def test_random_greetings_and_engagement_bait_stay_silent(kind):
    decision = initiative.decide(
        candidate(kind=kind, novelty=1.0, relevance=1.0, urgency=1.0), now=NOW
    )
    assert decision.outcome == initiative.STAY_SILENT
    assert decision.reason == "unsupported initiative kind"


def test_low_value_candidate_stays_silent():
    decision = initiative.decide(
        candidate(novelty=0.1, relevance=0.1, urgency=0.1), now=NOW
    )
    assert decision.outcome == initiative.STAY_SILENT
    assert "not meaningful" in decision.reason


def test_quiet_hours_defer_without_losing_the_item():
    resume = NOW + timedelta(hours=8)
    decision = initiative.decide(
        candidate(),
        now=NOW,
        situation=initiative.Situation(quiet_hours=True, resume_at=resume),
    )
    assert decision.outcome == initiative.DEFER
    assert decision.reason == "quiet hours"
    assert decision.defer_until == resume


@pytest.mark.parametrize(
    "situation,reason",
    [
        (initiative.Situation(focus_active=True, resume_at=NOW + timedelta(minutes=20)), "focus"),
        (initiative.Situation(user_available=False, resume_at=NOW + timedelta(hours=1)), "unavailable"),
    ],
)
def test_focus_and_unavailability_defer(situation, reason):
    decision = initiative.decide(candidate(), now=NOW, situation=situation)
    assert decision.outcome == initiative.DEFER
    assert reason in decision.reason
    assert decision.defer_until == situation.resume_at


def test_cooldown_defers_and_expired_cooldown_shares():
    cooldown = NOW + timedelta(minutes=10)
    deferred = initiative.decide(
        candidate(), now=NOW, situation=initiative.Situation(cooldown_until=cooldown)
    )
    assert deferred.outcome == initiative.DEFER
    assert deferred.defer_until == cooldown
    shared = initiative.decide(
        candidate(), now=NOW, situation=initiative.Situation(cooldown_until=NOW - timedelta(1))
    )
    assert shared.outcome == initiative.SHARE_NOW


def test_dismissed_candidate_stays_silent_even_when_urgent():
    decision = initiative.decide(
        candidate(kind="approval", urgency=1.0, relevance=1.0),
        now=NOW,
        situation=initiative.Situation(dismissed=True),
    )
    assert decision.outcome == initiative.STAY_SILENT
    assert decision.reason == "dismissed by operator"


def test_recent_interruptions_back_off():
    decision = initiative.decide(
        candidate(),
        now=NOW,
        situation=initiative.Situation(
            recent_interruptions=initiative.MAX_RECENT_INTERRUPTIONS
        ),
    )
    assert decision.outcome == initiative.DEFER
    assert decision.defer_until == NOW + initiative.INTERRUPTION_BACKOFF


@pytest.mark.parametrize(
    "overrides",
    [
        {"summary": ""},
        {"summary": "x" * (initiative.SUMMARY_LIMIT + 1)},
        {"evidence": {}},
        {"evidence": {"runId": ""}},
        {"novelty": 1.5},
        {"urgency": float("nan")},
        {"urgency": True},
        {"source": ""},
    ],
)
def test_malformed_candidates_are_rejected(overrides):
    with pytest.raises(ValueError):
        initiative.decide(candidate(**overrides), now=NOW)


@pytest.mark.asyncio
async def test_personal_work_enqueues_once_and_survives_a_restart(resident, tmp_path, monkeypatch):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, project_id, artifact, revision = await personal_run(database, root)
    monkeypatch.setattr(
        initiative,
        "quiet_window",
        lambda now: (True, NOW + timedelta(hours=8)),
    )

    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None
    assert recorded.decision.outcome == initiative.DEFER
    assert recorded.event_id

    # A new process reads the same durable row; nothing is kept in memory.
    first = await initiative.pending(database=database, now=NOW)
    second = await initiative.pending(database=database, now=NOW + timedelta(minutes=5))
    assert [item["id"] for item in first] == [item["id"] for item in second] == [
        recorded.event_id
    ]
    assert first[0]["state"] == "deferred"
    assert first[0]["reference"] == f"personal-run:{run_id}"
    assert first[0]["evidence"] == {
        "runId": str(run_id),
        "projectId": str(project_id),
        "artifact": artifact,
        "revision": revision,
    }

    state = await life.status()
    assert state["initiative"]["pending"][0]["state"] == "deferred"

    # Repeating the same recorded reference never creates a second item.
    duplicate = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert duplicate is not None and duplicate.duplicate
    assert await database.fetchval(
        "SELECT count(*) FROM resident_events WHERE source='initiative'"
    ) == 1


@pytest.mark.asyncio
async def test_unverified_or_low_value_personal_work_never_enqueues(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, artifact, _revision = await personal_run(database, root)
    (root / artifact).unlink()

    assert (
        await initiative.record_personal_work(
            run_id, action="start", artifact_root=root, database=database, now=NOW
        )
        is None
    )

    (root / artifact).write_text("A different file than the recorded revision.")
    assert (
        await initiative.record_personal_work(
            run_id, action="start", artifact_root=root, database=database, now=NOW
        )
        is None
    )

    genuine, _, _, _ = await personal_run(database, root, text="Genuine saved work.")
    assert (
        await initiative.record_personal_work(
            genuine, action="abandon", artifact_root=root, database=database, now=NOW
        )
        is None
    )
    assert await database.fetchval(
        "SELECT count(*) FROM resident_events WHERE source='initiative'"
    ) == 0


@pytest.mark.asyncio
async def test_deferred_items_do_not_wake_the_heartbeat_queue(resident, tmp_path, monkeypatch):
    database, _ = resident
    root = tmp_path / "personal"
    deferred_run, _, _, _ = await personal_run(database, root, title="Deferred")
    monkeypatch.setattr(
        initiative,
        "quiet_window",
        lambda now: (True, NOW + timedelta(hours=8)),
    )
    deferred = await initiative.record_personal_work(
        deferred_run, action="start", artifact_root=root, database=database, now=NOW
    )
    assert deferred is not None and deferred.event_id
    assert await store.queued_events() == []

    # The same durable item becomes eligible when its quiet boundary passes.
    await database.execute(
        """
        UPDATE resident_events
        SET payload=jsonb_set(payload, '{not_before}', to_jsonb($1::text))
        WHERE id=$2
        """,
        (NOW - timedelta(minutes=1)).isoformat(),
        uuid.UUID(deferred.event_id),
    )
    assert [event["id"] for event in await store.queued_events()] == [deferred.event_id]
    await database.execute(
        """
        UPDATE resident_events
        SET payload=jsonb_set(payload, '{not_before}', to_jsonb($1::text))
        WHERE id=$2
        """,
        (NOW + timedelta(hours=8)).isoformat(),
        uuid.UUID(deferred.event_id),
    )

    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))
    shared_run, _, _, _ = await personal_run(database, root, title="Shared")
    shared = await initiative.record_personal_work(
        shared_run, action="start", artifact_root=root, database=database, now=NOW + timedelta(hours=9)
    )
    assert shared is not None and shared.decision.outcome == initiative.SHARE_NOW
    events = await store.queued_events()
    assert [event["id"] for event in events] == [shared.event_id]


def test_approval_candidate_is_urgent_and_grounded():
    decision = initiative.decide(
        candidate(
            kind="approval",
            summary="Approval needed for file.write: notes/fixture.md",
            novelty=0.35,
            relevance=0.95,
            urgency=1.0,
            source="approval:request-1",
            evidence={"requestId": "request-1", "operation": "file.write"},
        ),
        now=NOW,
    )
    assert decision.outcome == initiative.SHARE_NOW


@pytest.mark.asyncio
async def test_commitment_candidate_is_grounded_in_a_recorded_reply(resident):
    database, session = resident
    goal = await store.create_goal("Verify the commitment result")
    worker = await database.fetchval(
        "INSERT INTO sessions (agent_id, parent_session_id) VALUES ('harness', $1) RETURNING id",
        session.id,
    )
    await database.execute(
        """
        INSERT INTO agent_messages
            (session_id, child_session_id, from_agent, to_agent, task, status, response)
        VALUES ($1, $2, 'harness', 'harness', 'fixture', 'complete', 'Verified the fixture result.')
        """,
        session.id,
        worker,
    )
    commitment = await initiative.record_commitment(
        goal,
        parent_session_id=session.id,
        worker_id=worker,
        status_value="complete",
        database=database,
        now=NOW,
    )
    assert commitment is not None and commitment.decision.outcome == initiative.SHARE_NOW
    commitment_payload = json.loads(
        await database.fetchval(
            "SELECT payload FROM resident_events WHERE id=$1", uuid.UUID(commitment.event_id)
        )
    )
    assert commitment_payload["kind"] == "commitment"
    assert "Verified the fixture result." in commitment_payload["summary"]
    assert commitment_payload["evidence"]["workerSessionId"] == str(worker)

    # An incomplete or unrecorded effort cannot become a fabricated discovery.
    assert (
        await initiative.record_commitment(
            goal,
            parent_session_id=session.id,
            worker_id=worker,
            status_value="error",
            database=database,
            now=NOW,
        )
        is None
    )
    assert (
        await initiative.record_commitment(
            goal,
            parent_session_id=session.id,
            worker_id=uuid.uuid4(),
            status_value="complete",
            database=database,
            now=NOW,
        )
        is None
    )


@pytest.mark.asyncio
async def test_daemon_offers_a_completed_commitment_to_initiative(
    resident, monkeypatch
):
    _database, session = resident
    called: list[tuple[dict, dict]] = []

    async def record(goal, **kwargs):
        called.append((dict(goal), kwargs))
        return None

    async def delegate(*_args, **_kwargs):
        return SimpleNamespace(
            status="complete",
            session_id=uuid.uuid4(),
            response="The recorded worker result.",
        )

    monkeypatch.setattr(initiative, "record_commitment", record)
    monkeypatch.setattr(store, "heartbeat_goal_current", AsyncMock(return_value=True))
    monkeypatch.setattr(daemon, "COMMITMENT_POLL_SECONDS", 0.01)
    monkeypatch.setattr("machina.core.orchestrator.orchestrator.delegate", delegate)
    goal = {"id": str(uuid.uuid4()), "title": "Finish the fixture", "detail": "Continue."}
    await daemon.ResidentDaemon(SimpleNamespace())._run_commitment(session, goal)
    assert called
    assert called[0][0]["id"] == goal["id"]
    assert called[0][1]["status_value"] == "complete"


@pytest.mark.asyncio
async def test_dismissal_is_durable_and_suppresses_the_same_reference(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id
    assert await initiative.dismiss(recorded.event_id, database=database)
    assert await initiative.pending(database=database, now=NOW) == []
    assert await database.fetchval(
        "SELECT status FROM resident_events WHERE id=$1", uuid.UUID(recorded.event_id)
    ) == "dropped"

    replay = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert replay is not None
    assert replay.decision.outcome == initiative.STAY_SILENT
    assert replay.decision.reason == "dismissed by operator"
    assert await database.fetchval(
        "SELECT count(*) FROM resident_events WHERE source='initiative'"
    ) == 1


@pytest.mark.asyncio
async def test_delivery_claims_one_card_then_honours_the_server_cooldown(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id

    ready = await initiative.next_ready(database=database, now=NOW)
    assert ready is not None and ready["id"] == recorded.event_id
    delivered: list[dict] = []

    def deliver(item):
        delivered.append(item)
        return True

    card = await initiative.deliver_ready(database=database, deliver=deliver, now=NOW)
    assert card is not None and delivered == [card]
    assert card["state"] == "shared"
    assert await database.fetchval(
        "SELECT status FROM resident_events WHERE id=$1", uuid.UUID(recorded.event_id)
    ) == "claimed"

    # The delivered card remains in status so the notch can resolve it, while
    # the server cooldown prevents a second interruption.
    items = await initiative.pending(database=database, now=NOW)
    assert [item["state"] for item in items] == ["shared"]
    assert await initiative.next_ready(database=database, now=NOW) is None
    assert await initiative.deliver_ready(database=database, deliver=deliver, now=NOW) is None
    assert await initiative.mark_shared(recorded.event_id, database=database)
    assert await initiative.pending(database=database, now=NOW) == []


@pytest.mark.asyncio
async def test_delivery_obeys_quiet_hours_and_deferred_boundaries(resident, tmp_path, monkeypatch):
    database, _ = resident
    root = tmp_path / "personal"
    resume = NOW + timedelta(hours=8)
    monkeypatch.setattr(initiative, "quiet_window", lambda now: (True, resume))
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None
    assert recorded.decision.outcome == initiative.DEFER
    [pending] = await initiative.pending(database=database, now=NOW)
    assert pending["state"] == "deferred"
    assert pending["reason"] == "quiet hours"
    assert await initiative.next_ready(database=database, now=NOW) is None

    monkeypatch.setattr(initiative, "quiet_window", lambda now: (False, None))
    assert await initiative.next_ready(database=database, now=NOW) is None
    assert await initiative.next_ready(database=database, now=resume) is not None

    delivered = await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=resume
    )
    assert delivered is not None
    assert delivered["id"] == recorded.event_id
    assert delivered["notBefore"] == resume.isoformat()


@pytest.mark.asyncio
async def test_resident_status_emits_one_initiative_card(resident, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from machina.gateway.features import resident as feature

    database, session = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None

    async def life_status():
        return {"initiative": await initiative.status(database=database)}

    async def profile_status(*, include_approvals: bool = False):
        return {
            "sessionId": str(session.id),
            "provider": "deepseek",
            "model": "deepseek-chat",
        }

    frames: list[dict] = []

    class Gateway:
        provider = "deepseek"
        model = "deepseek-chat"

        def require_db(self):
            pass

        def _write(self, frame):
            frames.append(frame)

        def event_payload(self, event_type, session_id, turn_id, **fields):
            return {
                "type": event_type,
                "sessionId": session_id,
                "turnId": turn_id,
                **fields,
            }

    monkeypatch.setattr(feature.resident_runtime, "profile_status", profile_status)
    monkeypatch.setattr(life, "status", life_status)
    monkeypatch.setattr(feature, "notch_local", lambda: False)
    monkeypatch.setattr(feature.resident_store, "worker_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        "machina.resident.project_handoffs.recent", AsyncMock(return_value=[])
    )
    monkeypatch.setattr("machina.core.turns.turn_active", AsyncMock(return_value=False))

    payload = await feature.resident_status(Gateway(), {})
    assert len(frames) == 1
    event = frames[0]["params"]
    assert event["type"] == "resident.initiative"
    assert event["sessionId"] == str(session.id)
    assert event["initiative"]["id"] == recorded.event_id
    assert event["initiative"]["state"] == "shared"
    assert payload["initiative"]["pending"][0]["state"] == "shared"


def test_resident_initiative_event_is_declared():
    from machina.protocol import wire_event

    frame = wire_event(
        "resident.initiative",
        "session-id",
        "",
        initiative={"id": "item-1", "summary": "A verified result."},
    )
    assert frame["type"] == "resident.initiative"


@pytest.mark.asyncio
async def test_defer_resolution_sets_a_durable_boundary(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id
    assert await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=NOW
    )
    assert await initiative.defer(recorded.event_id, minutes=15, database=database)

    [item] = await initiative.pending(database=database, now=NOW)
    assert item["state"] == "deferred"
    assert item["status"] == "queued"
    assert item["notBefore"] is not None

    # Deferred cards are invisible to delivery until the boundary passes.
    assert await initiative.next_ready(database=database, now=NOW) is None
    boundary = datetime.fromisoformat(item["notBefore"])
    assert await initiative.next_ready(database=database, now=boundary) is not None

    assert await initiative.dismiss(recorded.event_id, database=database)
    assert await initiative.pending(database=database, now=NOW) == []


@pytest.mark.asyncio
async def test_delivery_recovery_does_not_repeat_a_delivered_card(
    resident, tmp_path, monkeypatch
):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id
    assert await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=NOW
    )

    # A delivered card remains claimed until the operator resolves it. Stale
    # claim recovery must not requeue it, even after the cooldown elapses.
    monkeypatch.setattr(initiative, "COOLDOWN", timedelta(0))
    await database.execute(
        "UPDATE resident_events SET claimed_at=$1 WHERE id=$2",
        NOW - timedelta(minutes=2),
        uuid.UUID(recorded.event_id),
    )
    assert await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=NOW
    ) is None
    assert await database.fetchval(
        "SELECT status FROM resident_events WHERE id=$1", uuid.UUID(recorded.event_id)
    ) == "claimed"

    # A crash after claim but before delivery is recoverable.
    await database.execute(
        """UPDATE resident_events
           SET status='claimed', claimed_at=$1,
               payload=payload - 'delivered_at'
           WHERE id=$2""",
        NOW - timedelta(minutes=2),
        uuid.UUID(recorded.event_id),
    )
    recovered = await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=NOW
    )
    assert recovered is not None
    assert recovered["id"] == recorded.event_id


@pytest.mark.asyncio
async def test_returning_to_project_after_a_break_is_a_grounded_revisit(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    _first_run, project_id, _, _ = await personal_run(
        database,
        root,
        title="A returning idea",
        text="The first recorded pass.",
        finished_at=NOW - timedelta(days=2),
    )
    run_id, _, _, _ = await personal_run(
        database,
        root,
        action="continue",
        title="A returning idea",
        text="A later recorded pass.",
        reflection="A second arrangement changes the earlier answer.",
        project_id=project_id,
        finished_at=NOW,
    )
    recorded = await initiative.record_personal_work(
        run_id, action="continue", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None
    assert recorded.decision.candidate.kind == "revisit"
    assert recorded.decision.outcome == initiative.SHARE_NOW
    assert "Returned to A returning idea" in recorded.decision.candidate.summary
    assert recorded.decision.candidate.evidence["runId"] == str(run_id)


@pytest.mark.asyncio
async def test_enqueue_rejects_a_candidate_without_a_recorded_reference(resident):
    database, _ = resident
    with pytest.raises(ValueError, match="recorded artifact"):
        await initiative.enqueue(
            candidate(source="a feeling I invented"),
            database=database,
            now=NOW,
            situation=initiative.Situation(),
        )
    assert await database.fetchval(
        "SELECT count(*) FROM resident_events WHERE source='initiative'"
    ) == 0


@pytest.mark.asyncio
async def test_resolve_surface_supports_defer_and_share(resident, tmp_path):
    from machina.gateway.features.resident import resident_initiative_resolve

    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id
    gateway = SimpleNamespace(require_db=lambda: None)
    deferred = await resident_initiative_resolve(
        gateway,
        {"id": recorded.event_id, "status": "defer", "deferMinutes": 15},
    )
    assert deferred["initiative"]["pending"][0]["state"] == "deferred"
    shared = await resident_initiative_resolve(
        gateway, {"id": recorded.event_id, "status": "share"}
    )
    assert shared["initiative"]["pending"] == []


@pytest.mark.asyncio
async def test_one_outstanding_card_blocks_another(resident, tmp_path, monkeypatch):
    database, _ = resident
    root = tmp_path / "personal"
    first_run, _, _, _ = await personal_run(database, root, title="First")
    second_run, _, _, _ = await personal_run(database, root, title="Second")
    first = await initiative.record_personal_work(
        first_run, action="start", artifact_root=root, database=database, now=NOW
    )
    second = await initiative.record_personal_work(
        second_run, action="start", artifact_root=root, database=database, now=NOW
    )
    assert first is not None and second is not None
    assert await initiative.deliver_ready(
        database=database, deliver=lambda item: True, now=NOW
    )
    monkeypatch.setattr(initiative, "COOLDOWN", timedelta(0))
    assert await initiative.next_ready(database=database, now=NOW) is None

    assert await initiative.dismiss(first.event_id, database=database)
    [waiting] = await initiative.pending(database=database, now=NOW)
    assert waiting["id"] == second.event_id
    assert waiting["state"] == "ready"
    assert await initiative.next_ready(database=database, now=NOW) is not None


def test_quiet_window_is_server_configured_and_wraps_midnight(monkeypatch):
    values = {
        "maki_quiet_hours_enabled": True,
        "maki_quiet_start_hour": 22,
        "maki_quiet_end_hour": 8,
    }
    monkeypatch.setattr(initiative, "quiet_window", _REAL_QUIET_WINDOW)
    monkeypatch.setattr(initiative.config, "get", lambda key: values[key])
    local = datetime.now().astimezone().tzinfo
    quiet, until = initiative.quiet_window(datetime(2026, 11, 28, 23, 0, tzinfo=local))
    assert quiet is True
    assert until == datetime(2026, 11, 29, 8, 0, tzinfo=local)
    assert initiative.quiet_window(datetime(2026, 11, 28, 12, 0, tzinfo=local)) == (
        False,
        None,
    )

    values["maki_quiet_hours_enabled"] = False
    assert initiative.quiet_window(datetime(2026, 11, 28, 23, 0, tzinfo=local)) == (
        False,
        None,
    )


@pytest.mark.asyncio
async def test_expired_items_are_neither_pending_nor_delivered(resident, tmp_path):
    database, _ = resident
    root = tmp_path / "personal"
    run_id, _, _, _ = await personal_run(database, root)
    recorded = await initiative.record_personal_work(
        run_id, action="start", artifact_root=root, database=database, now=NOW
    )
    assert recorded is not None and recorded.event_id
    await database.execute(
        "UPDATE resident_events SET created_at=$1 WHERE id=$2",
        NOW - timedelta(hours=25),
        uuid.UUID(recorded.event_id),
    )
    assert await initiative.pending(database=database, now=NOW) == []
    assert await initiative.next_ready(database=database, now=NOW) is None
