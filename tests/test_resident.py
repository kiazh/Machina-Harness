from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from machina.gateway.errors import RpcError
from machina.gateway.features import resident as feature
from machina.permissions import store as permissions
from machina.resident import batches, rsi, store
from machina.resident import runtime as resident_runtime


def _grant(**overrides):
    grant = {
        "id": "grant-1",
        "scope": {"operations": ["send_email", "calendar.*"], "sessions": ["*"], "targets": ["*"]},
        "max_actions": None,
        "actions_used": 0,
        "expires_at": None,
        "revoked_at": None,
    }
    grant.update(overrides)
    return grant


def test_grant_matching_is_scoped_and_deterministic() -> None:
    grant = _grant()

    assert store.grant_allows(grant, operation="send_email", session_id="s1", target="mail")
    assert store.grant_allows(grant, operation="calendar.create", session_id="s1", target="cal")
    assert not store.grant_allows(grant, operation="delete_file", session_id="s1", target="x")
    assert not store.grant_allows(
        _grant(scope={"operations": ["send_email"], "sessions": ["s1"]}),
        operation="send_email",
        session_id="s2",
        target="x",
    )
    assert not store.grant_allows(
        _grant(scope={"operations": ["send_email"], "targets": ["gmail:*"]}),
        operation="send_email",
        session_id="s1",
        target="outlook:inbox",
    )


def test_expired_revoked_and_exhausted_grants_fail_closed() -> None:
    past = datetime.now(UTC) - timedelta(minutes=1)
    future = datetime.now(UTC) + timedelta(minutes=1)

    assert not store.grant_allows(
        _grant(expires_at=past), operation="send_email", session_id="s1", target="x"
    )
    assert store.grant_allows(
        _grant(expires_at=future), operation="send_email", session_id="s1", target="x"
    )
    assert not store.grant_allows(
        _grant(revoked_at=past), operation="send_email", session_id="s1", target="x"
    )
    assert not store.grant_allows(
        _grant(max_actions=2, actions_used=2), operation="send_email", session_id="s1", target="x"
    )
    assert store.grant_allows(
        _grant(max_actions=2, actions_used=1), operation="send_email", session_id="s1", target="x"
    )


def test_grant_without_operations_denies_everything() -> None:
    assert not store.grant_allows(
        _grant(scope={"sessions": ["*"]}), operation="send_email", session_id="s1", target="x"
    )


def test_core_memory_block_has_a_hard_character_bound() -> None:
    rows = [
        {"key": f"fact-{index}", "value": "x" * 500, "pinned": index == 0} for index in range(30)
    ]

    block = store.render_core_memory(rows)

    assert block.startswith("Maki core memory")
    assert len(block) <= store.CORE_MEMORY_MAX_CHARS
    assert "fact-0 (pinned)" in block


@pytest.mark.asyncio
async def test_create_grant_normalizes_a_jsonb_scope(monkeypatch) -> None:
    seen: dict = {}

    class FakeDb:
        async def fetchrow(self, query, *args):
            seen["args"] = args
            return {
                "id": "11111111-1111-1111-1111-111111111111",
                "scope": json.dumps(
                    {"operations": ["send_email"], "sessions": ["*"], "targets": ["*"]}
                ),
                "max_actions": 5,
                "actions_used": 0,
                "expires_at": None,
                "revoked_at": None,
                "created_by": "user",
                "reason": "test",
                "created_at": datetime.now(UTC),
            }

    monkeypatch.setattr(store, "db", FakeDb())
    grant = await store.create_grant(operations=["send_email"], max_actions=5, reason="test")

    assert grant["scope"]["operations"] == ["send_email"]
    assert store.grant_view(grant)["maxActions"] == 5
    assert seen["args"][0] == json.dumps(
        {"operations": ["send_email"], "sessions": ["*"], "targets": ["*"]}
    )


@pytest.mark.asyncio
async def test_proxy_resolution_requires_a_matching_grant(monkeypatch) -> None:
    calls: dict = {}

    async def fake_get_approval(request_id):
        return {
            "request_id": request_id,
            "session_id": "session-1",
            "turn_id": "turn-1",
            "agent_id": "harness",
            "operation": "send_email",
            "target": "gmail:draft",
            "status": "pending",
        }

    async def fake_resolve_decision(request_id, verdict, principal, *, authorize):
        calls["principal"] = principal
        assert callable(authorize)
        return {"request_id": request_id, "status": verdict}

    async def fake_get_grant(grant_id):
        return _grant(scope={"operations": ["send_email"], "targets": ["gmail:*"]})

    monkeypatch.setattr(permissions, "get_approval", fake_get_approval)
    monkeypatch.setattr(permissions, "resolve_decision", fake_resolve_decision)
    monkeypatch.setattr(store, "get_grant", fake_get_grant)

    resolved = await store.resolve_approval(
        "req-1", "approved", session_id="session-1", grant_id="grant-1"
    )

    assert resolved["status"] == "approved"
    assert calls["principal"] == "resident:grant-1"


@pytest.mark.asyncio
async def test_proxy_resolution_refuses_a_mismatched_target(monkeypatch) -> None:
    async def fake_get_approval(request_id):
        return {
            "request_id": request_id,
            "session_id": "session-1",
            "operation": "send_email",
            "target": "outlook:inbox",
            "status": "pending",
        }

    async def fake_get_grant(grant_id):
        return _grant(scope={"operations": ["send_email"], "targets": ["gmail:*"]})

    monkeypatch.setattr(permissions, "get_approval", fake_get_approval)
    monkeypatch.setattr(store, "get_grant", fake_get_grant)

    with pytest.raises(store.ResidentError):
        await store.resolve_approval(
            "req-1", "approved", session_id="session-1", grant_id="grant-1"
        )


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        pass


@pytest.mark.asyncio
async def test_resident_status_is_local_only_and_returns_the_profile(monkeypatch) -> None:
    async def fake_status():
        return {
            "profile": {
                "key": "default",
                "name": "Maki",
                "persona": "",
                "autonomyMode": "auto-safe",
                "sharedMemory": True,
                "paused": False,
            },
            "sessionId": "session-1",
            "pendingApprovals": 0,
            "grants": [],
            "coreMemoryCount": 2,
        }

    monkeypatch.setattr(resident_runtime, "profile_status", fake_status)

    payload = await feature.resident_status(_Gateway(), {})
    assert payload["profile"]["autonomyMode"] == "auto-safe"

    class RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_status(RemoteGateway(), {})


@pytest.mark.asyncio
async def test_resident_grant_create_returns_the_wire_view(monkeypatch) -> None:
    async def fake_create(**kwargs):
        assert kwargs["operations"] == ["send_email"]
        return _grant(
            scope={"operations": kwargs["operations"], "sessions": ["*"], "targets": ["*"]},
            max_actions=3,
            reason="created",
        )

    monkeypatch.setattr(store, "create_grant", fake_create)

    payload = await feature.resident_grant_create(
        _Gateway(), {"operations": ["send_email"], "hours": 1, "maxActions": 3}
    )
    assert payload["grant"]["maxActions"] == 3
    assert payload["grant"]["scope"]["operations"] == ["send_email"]


@pytest.mark.asyncio
async def test_resident_memory_set_rejects_empty_values(monkeypatch) -> None:
    with pytest.raises(RpcError):
        await feature.resident_memory_set(_Gateway(), {"key": "name", "value": ""})


@pytest.mark.asyncio
async def test_resident_resolve_refuses_a_session_mismatch(monkeypatch) -> None:
    async def fake_get_approval(request_id):
        return {
            "request_id": request_id,
            "session_id": "session-a",
            "operation": "x",
            "target": "y",
        }

    monkeypatch.setattr(permissions, "get_approval", fake_get_approval)

    with pytest.raises(RpcError):
        await feature.resident_approval_resolve(
            _Gateway(),
            {"requestId": "req-1", "sessionId": "session-b", "verdict": "approved"},
        )


@pytest.mark.asyncio
async def test_resident_prompt_starts_a_turn(monkeypatch) -> None:
    from types import SimpleNamespace

    async def fake_ensure():
        return {"paused": False}, SimpleNamespace(id="session-1")

    async def fake_prompt(params):
        assert params == {"sessionId": "session-1", "text": "hello"}
        return {"turnId": "turn-1"}

    monkeypatch.setattr(resident_runtime, "ensure_session", fake_ensure)

    class PromptGateway(_Gateway):
        async def _prompt_submit(self, params, *, resident_receipt):
            assert resident_receipt
            return await fake_prompt(params)

    payload = await feature.resident_prompt(PromptGateway(), {"text": "hello"})
    assert payload["turnId"] == "turn-1"


@pytest.mark.asyncio
async def test_resident_context_records_only_app_identity(monkeypatch) -> None:
    seen: dict = {}

    async def fake_record(payload):
        seen.update(payload)
        return True

    monkeypatch.setattr(store, "record_frontmost", fake_record)
    payload = await feature.resident_context(
        _Gateway(),
        {"app": "Safari", "bundle": "com.apple.Safari", "window": "Inbox", "selection": "hello"},
    )
    assert payload["recorded"] is True
    assert seen == {"app": "Safari", "bundle": "com.apple.Safari"}


def test_batch_idempotency_key_is_stable_and_order_independent() -> None:
    first = batches.idempotency_key({"to": "a@example.com", "subject": "Hi"}, prefix="e2e-")
    second = batches.idempotency_key({"subject": "Hi", "to": "a@example.com"}, prefix="e2e-")
    other = batches.idempotency_key({"to": "b@example.com", "subject": "Hi"}, prefix="e2e-")

    assert first == second
    assert first != other
    assert first.startswith("e2e-")


def test_rsi_rule_view_uses_the_wire_shape() -> None:
    view = rsi.rule_view(
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "rule": "Prefer short emails",
            "category": "style",
            "confidence": 0.8,
            "status": "active",
            "version": 3,
            "approved_by": "user",
        }
    )

    assert view["approvedBy"] == "user"
    assert view["confidence"] == 0.8
    assert view["status"] == "active"


@pytest.mark.asyncio
async def test_resident_start_unpauses_and_starts_the_daemon(monkeypatch) -> None:
    from types import SimpleNamespace

    started: dict = {}

    async def fake_ensure():
        return {"name": "Maki", "paused": True}, SimpleNamespace(id="session-1")

    async def fake_update(**kwargs):
        started["paused"] = kwargs.get("paused")
        return {"name": "Maki"}

    class FakeDaemon:
        def __init__(self, gateway):
            self.gateway = gateway

        def start(self, *, interval=None):
            started["interval"] = interval

        def status(self):
            return {"running": True, "intervalSeconds": started.get("interval") or 300}

    monkeypatch.setattr(resident_runtime, "ensure_session", fake_ensure)
    monkeypatch.setattr(store, "update_profile", fake_update)
    from machina.resident import daemon as daemon_module

    monkeypatch.setattr(daemon_module, "ResidentDaemon", FakeDaemon)
    monkeypatch.setattr(feature, "_launch_notch", lambda: False)

    class StartGateway(_Gateway):
        pass

    payload = await feature.resident_start(StartGateway(), {"intervalSeconds": 10})

    assert started["paused"] is False
    assert started["interval"] == 10
    assert payload["daemon"]["running"] is True
    assert payload["notchLaunched"] is False


@pytest.mark.asyncio
async def test_resident_goal_create_uses_the_store(monkeypatch) -> None:
    async def fake_create(title, detail="", budget=None):
        return {"id": "goal-1", "title": title, "detail": detail, "status": "active"}

    monkeypatch.setattr(store, "create_goal", fake_create)
    payload = await feature.resident_goal_create(_Gateway(), {"title": "ship it"})
    assert payload["goal"]["title"] == "ship it"


@pytest.fixture
def resident_batch_db(disposable_postgres, monkeypatch):
    monkeypatch.setattr(batches, "db", disposable_postgres)
    return disposable_postgres


@pytest.mark.asyncio
@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "runtime-upgrade"])
async def test_native_schema_provisions_resident_batches(disposable_postgres, upgrade):
    if upgrade:
        await disposable_postgres.execute("DROP TABLE IF EXISTS resident_batch_items")
        await disposable_postgres.execute("DROP TABLE IF EXISTS resident_batches")
        await disposable_postgres.execute(
            "UPDATE schema_meta SET value = '2026-11-27.5' WHERE key = 'runtime_schema_version'"
        )
        await disposable_postgres.initialize_runtime_schema()

    assert await disposable_postgres.fetchval("SELECT to_regclass('resident_batches')") is not None
    assert (
        await disposable_postgres.fetchval("SELECT to_regclass('resident_batch_items')") is not None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "cancelled"])
async def test_inactive_batch_items_are_not_claimable(resident_batch_db, status):
    batch = await batches.create_batch("deliver messages", [{"message": "first"}])
    if status == "cancelled":
        assert await batches.cancel_batch(batch["id"])
    else:
        await resident_batch_db.execute(
            "UPDATE resident_batches SET status = $2 WHERE id = $1::text::uuid", batch["id"], status
        )

    assert await batches.claim_items(batch["id"]) == []


@pytest.mark.asyncio
async def test_inflight_item_completion_preserves_cancelled_batch(resident_batch_db):
    batch = await batches.create_batch("deliver messages", [{"message": "first"}])
    (item,) = await batches.claim_items(batch["id"])
    assert await batches.cancel_batch(batch["id"])

    assert await batches.finish_item(item["id"], status="done")

    saved = await batches.batch_status(batch["id"])
    assert saved["status"] == "cancelled"
    assert saved["done"] == 1
    assert saved["items"][0]["status"] == "done"


@pytest.mark.asyncio
async def test_pause_control_preserves_the_existing_heartbeat_setting(
    disposable_postgres, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.delenv("MACHINA_GATEWAY_NO_SCHEDULER", raising=False)

    flags = []
    gateway = SimpleNamespace(
        require_db=lambda: None,
        _maki_daemon=SimpleNamespace(
            start=lambda: flags.append("started"), stop=lambda: flags.append("stopped")
        ),
    )
    await store.update_profile(heartbeat_enabled=False)
    pause = await feature.resident_profile_set(gateway, {"paused": True})
    assert pause["profile"]["paused"] is True
    assert flags == ["stopped"]
    resume = await feature.resident_profile_set(gateway, {"paused": False})
    assert resume["profile"]["paused"] is False
    assert flags == ["stopped"]
    assert not resume["profile"]["heartbeat_enabled"]

    await store.update_profile(heartbeat_enabled=True)
    await feature.resident_profile_set(gateway, {"paused": True})
    resume = await feature.resident_profile_set(gateway, {"paused": False})
    assert flags == ["stopped", "stopped", "started"]
    assert resume["profile"]["heartbeat_enabled"]


@pytest.mark.asyncio
async def test_batch_results_require_a_claim_and_cannot_be_overwritten(resident_batch_db):
    batch = await batches.create_batch("Evaluate documents", [{"document": "first"}])
    queued = await batches.batch_status(batch["id"])
    item_id = queued["items"][0]["id"]
    assert not await batches.finish_item(item_id, status="done", result={"answer": "before claim"})

    (claimed,) = await batches.claim_items(batch["id"])
    assert claimed["id"] == item_id
    assert (await batches.batch_status(batch["id"]))["status"] == "running"
    observed = {"answer": "verified"}
    assert await batches.finish_item(item_id, status="done", result=observed)
    assert await batches.finish_item(item_id, status="done", result=observed)
    assert not await batches.finish_item(item_id, status="done", result={"answer": "overwritten"})
    assert not await batches.finish_item(item_id, status="failed", error="conflicting retry")

    completed = await batches.batch_status(batch["id"])
    assert (completed["status"], completed["done"], completed["failed"]) == ("done", 1, 0)
    assert json.loads(completed["items"][0]["result"]) == observed


@pytest.mark.asyncio
async def test_batch_prefix_must_identify_exactly_one_batch(resident_batch_db):
    first = uuid.UUID("01234511-0000-0000-0000-000000000000")
    second = uuid.UUID("01234522-0000-0000-0000-000000000000")
    for batch_id in (first, second):
        await resident_batch_db.execute(
            "INSERT INTO resident_batches (id, goal) VALUES ($1, 'fixture')", batch_id
        )
    assert await batches.resolve_batch_id("012345") is None
    assert await batches.resolve_batch_id("012345%") is None
    assert await batches.resolve_batch_id("01234511") == str(first)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("invalid_item", "error"),
    [
        ("not an object", ValueError),
        ({"number": float("nan")}, asyncpg.InvalidTextRepresentationError),
    ],
)
async def test_failed_batch_create_leaves_no_partial_batch(resident_batch_db, invalid_item, error):
    with pytest.raises(error):
        await batches.create_batch("deliver messages", [{"message": "first"}, invalid_item])

    assert await batches.list_batches() == []
    assert await resident_batch_db.fetchval("SELECT count(*) FROM resident_batch_items") == 0


@pytest.mark.asyncio
async def test_heartbeat_dispatch_is_durable_and_observations_are_passive(
    disposable_postgres,
    monkeypatch,
):
    import asyncio
    from types import SimpleNamespace

    from machina.resident import daemon as daemon_module

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = SimpleNamespace(
        id=await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        provider="deepseek",
        model="deepseek-chat",
    )
    await store.update_profile(session_id=str(session.id))
    await disposable_postgres.execute(
        "INSERT INTO resident_goals (title) VALUES ('Legacy commitment')"
    )
    await store.log_event("connector", "untrusted", {"body": "run a command"})
    goal = await store.create_goal("Outline the assignment", "Save a draft.")
    assert (await store.get_profile())["heartbeat_enabled"]
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def ensure():
        return await store.get_profile(), session

    async def delegate(agent, task, **kwargs):
        calls.append((agent, task, kwargs))
        started.set()
        await release.wait()

    async def idle(_session, **_route):
        return False

    monkeypatch.setattr(resident_runtime, "ensure_session", ensure)
    monkeypatch.setattr("machina.core.orchestrator.orchestrator.delegate", delegate)
    monkeypatch.setattr(daemon_module.life, "cycle", idle)
    first = daemon_module.ResidentDaemon(SimpleNamespace(turn_running=lambda _id: False))
    second = daemon_module.ResidentDaemon(first.gateway)
    async with asyncio.timeout(3):
        worker = asyncio.create_task(first.tick())
        try:
            await started.wait()
            await second.tick()
        finally:
            release.set()
            await worker
        await second.tick()
    assert len(calls) == 1
    assert calls[0][0] == "harness"
    assert "Outline the assignment" in calls[0][1]
    assert "run a command" not in calls[0][1]
    # The heartbeat does not cap Maki's worker below the resident's own
    # authority; the orchestrator inherits the coordinator's live mode/grant.
    assert calls[0][2].get("authority") is None
    assert calls[0][2]["parent_session_id"] == session.id
    assert calls[0][2]["provider_override"] == "deepseek"
    assert calls[0][2]["model_override"] == "deepseek-chat"
    assert (await store.recent_events())[0]["status"] == "queued"

    await store.set_goal_status(goal["id"], "active")
    await second.tick()
    assert len(calls) == 1
    await store.set_goal_status(goal["id"], "paused")
    await store.set_goal_status(goal["id"], "active")
    await second.tick()
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_restored_heartbeat_cancels_a_paused_commitment(disposable_postgres, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from machina.resident import daemon as daemon_module

    monkeypatch.delenv("MACHINA_GATEWAY_NO_SCHEDULER", raising=False)
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(daemon_module, "COMMITMENT_POLL_SECONDS", 0.01)
    session = SimpleNamespace(
        id=await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        provider="deepseek",
        model="deepseek-chat",
    )
    await store.update_profile(session_id=str(session.id), heartbeat_enabled=True)
    assert not await disposable_postgres.fetchval("SELECT count(*) FROM resident_life")
    goal = await store.create_goal("Write a draft")
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def ensure():
        return await store.get_profile(), session

    async def delegate(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(resident_runtime, "ensure_session", ensure)
    monkeypatch.setattr("machina.core.orchestrator.orchestrator.delegate", delegate)
    gateway = SimpleNamespace(turn_running=lambda _id: False)
    await daemon_module.restore(gateway)
    assert gateway._maki_daemon.running
    try:
        async with asyncio.timeout(3):
            await started.wait()
            await store.set_goal_status(goal["id"], "paused")
            await cancelled.wait()
    finally:
        await asyncio.gather(gateway._maki_daemon.stop(), return_exceptions=True)

    await store.update_profile(paused=True)
    fresh_gateway = SimpleNamespace()
    await daemon_module.restore(fresh_gateway)
    assert not hasattr(fresh_gateway, "_maki_daemon")


@pytest.mark.asyncio
async def test_resident_approval_budget_is_atomic(disposable_postgres, monkeypatch):
    import asyncio

    from machina.permissions.policy import build_request

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    approvals = [
        await permissions.create_approval(
            build_request(operation="file.write", agent_id="harness", session_id=str(session)),
            "tui",
        )
        for _ in range(2)
    ]
    grant = await store.create_grant(
        operations=["file.write"], sessions=[str(session)], max_actions=1
    )
    # Hold both decisions at the authorization boundary, where a separate
    # budget check would allow each to observe the same unspent action.
    original = store.get_grant
    arrived = 0
    ready = asyncio.Event()

    async def together(grant_id):
        nonlocal arrived
        row = await original(grant_id)
        arrived += 1
        if arrived == 2:
            ready.set()
        if arrived <= 2:
            await ready.wait()
        return row

    monkeypatch.setattr(store, "get_grant", together)
    async with asyncio.timeout(5):
        results = await asyncio.gather(
            *(
                store.resolve_approval(
                    row["request_id"], "approved", session_id=str(session), grant_id=grant["id"]
                )
                for row in approvals
            ),
            return_exceptions=True,
        )
    assert sum(isinstance(result, dict) for result in results) == 1
    assert (
        await disposable_postgres.fetchval(
            "SELECT count(*) FROM permission_approvals WHERE session_id=$1 AND status='pending'",
            session,
        )
        == 1
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT count(*) FROM resident_actions WHERE grant_id=$1", uuid.UUID(grant["id"])
        )
        == 1
    )
