import uuid
from types import SimpleNamespace

import pytest

from machina.core.exceptions import ToolError
from machina.resident import runtime, store
from machina.tools import agents, resident


@pytest.mark.asyncio
async def test_maki_handoff_uses_the_existing_owned_harness_session(
    disposable_postgres, monkeypatch
):
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.session.db", disposable_postgres)

    async def session(title):
        return await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id,title) VALUES ('harness',$1) RETURNING id", title
        )

    maki, project, unrelated = [
        await session(title) for title in ("Maki", "Existing project", "Private project")
    ]
    await store.update_profile(session_id=str(maki))
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='owner', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id IN ($1,$2)",
        project,
        unrelated,
    )
    gateway = SimpleNamespace(turn_running=lambda _id: False)
    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    try:
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_project_direct(str(project), "Run the focused tests")
        grant = await store.create_grant(
            operations=["harness.project.steer"], sessions=[str(project)]
        )
        reply = await resident.resident_project_direct(str(project), "Run the focused tests")
        queued = await disposable_postgres.fetchrow(
            "SELECT receipt,guidance FROM resident_project_guidance WHERE session_id=$1", project
        )
        assert str(queued["receipt"]) in reply
        assert queued["guidance"] == "Run the focused tests"
        for denied in (unrelated, uuid.uuid4()):
            with pytest.raises(ToolError):
                await resident.resident_project_direct(str(denied), "Continue")
        await store.revoke_grant(grant["id"])
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_project_direct(str(project), "Continue")
    finally:
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_maki_project_dispatch_yields_to_an_operator_who_claims_the_turn_first(
    disposable_postgres, monkeypatch
):
    import importlib

    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.core.turns import end_turn
    from machina.gateway.server import Gateway

    for module in ("machina.db.connection", "machina.core.session", "machina.gateway.server"):
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    monkeypatch.setattr(store, "db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    submit_grant = await store.create_grant(
        operations=["harness.project.submit"], sessions=[str(target)], max_actions=1
    )
    steer_grant = await store.create_grant(
        operations=["harness.project.steer"], sessions=[str(target)], max_actions=1
    )

    acquire_claim = TurnLifecycle.acquire_claim
    operator_claim = None

    async def competing_claim(session_id, *, turn_id):
        nonlocal operator_claim
        assert session_id == target
        operator_claim = await acquire_claim(session_id, turn_id="operator")
        return await acquire_claim(session_id, turn_id=turn_id)

    monkeypatch.setattr(TurnLifecycle, "acquire_claim", staticmethod(competing_claim))
    gateway = Gateway(lambda _: None, owns_db=False)
    gateway.db_ready = True
    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    try:
        reply = await resident.resident_project_direct(str(target), "Continue with testing")
        assert "Guidance queued" in reply
        queued = await disposable_postgres.fetchrow(
            "SELECT turn_owner,guidance FROM resident_project_guidance WHERE session_id=$1", target
        )
        assert queued["turn_owner"] == operator_claim
        assert queued["guidance"] == "Continue with testing"
        assert (await store.get_grant(submit_grant["id"]))["actions_used"] == 0
        assert (await store.get_grant(steer_grant["id"]))["actions_used"] == 1
    finally:
        if operator_claim:
            await end_turn(target, operator_claim)
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)
        await gateway.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke_before_admission", [False, True])
async def test_maki_project_submit_admits_the_claim_and_exact_grant_together(
    disposable_postgres, monkeypatch, revoke_before_admission
):
    import asyncio
    import importlib

    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.core.turns import end_turn, turn_active
    from machina.gateway.server import Gateway

    for module in ("machina.db.connection", "machina.core.session", "machina.gateway.server"):
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    monkeypatch.setattr(store, "db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    grant = await store.create_grant(
        operations=["harness.project.submit"], sessions=[str(target)], max_actions=1
    )
    acquire_claim = TurnLifecycle.acquire_claim
    claim = None

    async def acquire_then_check_authority(session_id, *, turn_id):
        nonlocal claim
        claim = await acquire_claim(session_id, turn_id=turn_id)
        if revoke_before_admission:
            await store.revoke_grant(grant["id"])
        return claim

    monkeypatch.setattr(TurnLifecycle, "acquire_claim", staticmethod(acquire_then_check_authority))
    gateway = Gateway(lambda _: None, owns_db=False)
    gateway.db_ready = True
    dispatched = []

    async def run_project(session_id, turn_id, text):
        assert agents.current_session_id.get() is None
        dispatched.append((session_id, turn_id, text))
        await end_turn(session_id, claim)

    monkeypatch.setattr(gateway, "_run_turn_with_timeout", run_project)
    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    try:
        if revoke_before_admission:
            with pytest.raises(ToolError, match="No active grant"):
                await resident.resident_project_direct(str(target), "Continue with testing")
            assert not await turn_active(target)
            assert dispatched == []
            assert (await store.get_grant(grant["id"]))["actions_used"] == 0
        else:
            reply = await resident.resident_project_direct(str(target), "Continue with testing")
            await asyncio.wait_for(gateway._turns[str(target)], 2)
            ((session_id, turn_id, text),) = dispatched
            assert (session_id, text) == (target, "Continue with testing")
            assert turn_id in reply
            assert (await store.get_grant(grant["id"]))["actions_used"] == 1
            assert (
                await disposable_postgres.fetchval(
                    "SELECT detail->>'turnId' FROM resident_actions "
                    "WHERE grant_id=$1 AND action='harness.project.submit' AND verdict='accepted'",
                    uuid.UUID(grant["id"]),
                )
                == turn_id
            )
    finally:
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)
        if claim:
            await end_turn(target, claim)
        await gateway.close()


@pytest.mark.asyncio
async def test_handoff_grants_project_and_steers_the_gateway_queue(
    disposable_postgres, monkeypatch, tmp_path
):
    from machina.core.agent_factory import parent_authority_var
    from machina.core.steering import SteeringInbox, apply_steering, steering_inbox
    from machina.gateway.features.resident import resident_project_handoff
    from machina.gateway.server import Gateway
    from machina.permissions.broker import clear_execution_context, permission_broker
    from machina.permissions.policy import build_request
    from machina.resident import project_handoffs

    monkeypatch.setenv("MACHINA_GATEWAY_NO_SCHEDULER", "1")
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.session.db", disposable_postgres)
    monkeypatch.setattr("machina.core.context.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id, title) VALUES ('harness',$1) RETURNING id", title
        )
        for title in ("Resident", "Coding project")
    ]
    await store.update_profile(session_id=str(maki))
    project = SimpleNamespace(
        id=target, agent_id="harness", status="active", is_fork=False, parent_session_id=None
    )
    sent = []

    async def load(params):
        assert params["sessionId"] == str(target)
        return project

    async def submit(params, *, admit_project=None):
        if params["sessionId"] == str(target):
            assert admit_project is not None
            assert project_handoffs.active_handoff.get() is None
            assert runtime.turn_screen_text.get() is None
            assert agents.current_session_id.get() is None
            try:
                await permission_broker.guard(
                    build_request(
                        operation="file.write",
                        targets=[str(tmp_path / "answer.py")],
                        workspace=str(tmp_path),
                        session_id=str(target),
                        agent_id="harness",
                        tool="write_file",
                    )
                )
            finally:
                clear_execution_context()
        sent.append(params)
        return {"turnId": "handoff-turn"}

    async def ensure():
        return await store.get_profile(), SimpleNamespace(id=maki)

    monkeypatch.setattr(runtime, "ensure_session", ensure)
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='owner', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        target,
    )
    inbox = SteeringInbox(target, owner_token="owner")
    gateway = SimpleNamespace(
        require_db=lambda: None,
        _local_only=True,
        get_session=load,
        turn_running=lambda sid: sid == target,
        _prompt_submit=submit,
        _steering={str(target): inbox},
        _turns={str(target): SimpleNamespace(done=lambda: False)},
    )

    receipt = await resident_project_handoff(
        gateway, {"sessionId": str(target), "minutes": 60, "goal": "Finish the tests"}
    )
    assert receipt["turnId"] == "handoff-turn"
    grant = await store.get_grant(receipt["grantId"])
    assert grant["scope"]["sessions"] == [str(target)]
    assert sent[0]["sessionId"] == str(maki)
    assert str(target) in sent[0]["text"]
    assert "Finish the tests" in sent[0]["text"]

    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    inbox_token = steering_inbox.set(inbox)
    parent_token = parent_authority_var.set({"tools": ["resident_project_direct"]})
    handoff = project_handoffs.Binding(target, uuid.UUID(grant["id"]), 1)
    bound = project_handoffs.active_handoff.set(handoff)
    captured = runtime.turn_screen_text.set((str(maki), "Resident-only evidence"))
    try:
        await Gateway._prompt_steer(
            gateway, {"sessionId": str(target), "text": "Operator guidance"}
        )
        await resident.resident_project_direct(str(target), "Worker guidance")
        messages = []
        assert await apply_steering(target, "harness", messages)
        assert messages[-1]["content"] == "Operator guidance"
        assert await apply_steering(target, "harness", messages)
        assert "Worker guidance" in messages[-1]["content"]
        await disposable_postgres.execute(
            "UPDATE sessions SET claim_owner=NULL, claim_kind=NULL, claim_expires_at=NULL WHERE id=$1",
            target,
        )
        gateway.turn_running = lambda _id: False
        reply = await resident.resident_project_direct(str(target), "Review the test results")
        assert "handoff-turn" in reply
        assert sent[-1] == {"sessionId": str(target), "text": "Review the test results"}
        assert project_handoffs.active_handoff.get() == handoff
        assert parent_authority_var.get()["tools"] == ["resident_project_direct"]
    finally:
        runtime.turn_screen_text.reset(captured)
        project_handoffs.active_handoff.reset(bound)
        parent_authority_var.reset(parent_token)
        steering_inbox.reset(inbox_token)
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_project_approval_requires_the_reviewed_digest_and_an_explicit_session(
    disposable_postgres,
    monkeypatch,
):
    from machina.permissions import store as permission_store
    from machina.permissions.policy import build_request

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    proposal = await permission_store.create_approval(
        build_request(operation="file.write", agent_id="harness", session_id=str(target)), "tui"
    )
    request_id, digest = proposal["request_id"], proposal["digest"]
    await store.create_grant(operations=["file.write"])
    turn = agents.current_session_id.set(maki)
    try:
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_proxy_resolve(request_id, "approved", digest)
        grant = await store.create_grant(
            operations=["file.write"], sessions=[str(target)], max_actions=1
        )
        with pytest.raises(ToolError, match="Inspect"):
            await resident.resident_proxy_resolve(request_id, "approved", "wrong-digest")
        assert (await permission_store.get_approval(request_id))["status"] == "pending"
        assert "approved" in await resident.resident_proxy_resolve(request_id, "approved", digest)
        assert (await permission_store.get_approval(request_id))["status"] == "approved"
        assert (await store.get_grant(grant["id"]))["actions_used"] == 1
    finally:
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_remote_steering_delivers_once_to_the_owner_and_respects_revocation(
    disposable_postgres,
    monkeypatch,
):
    from machina.core.context import context_manager
    from machina.core.steering import SteeringInbox, apply_steering, steering_inbox
    from machina.resident import project_guidance

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.context.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='active', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        target,
    )
    grant = await store.create_grant(operations=["harness.project.steer"], sessions=[str(target)])
    receipt = await project_guidance.enqueue(maki, target, "Continue the tests")
    assert receipt
    messages = []
    stale = steering_inbox.set(SteeringInbox(target, owner_token="old"))
    try:
        assert not await apply_steering(target, "harness", messages)
    finally:
        steering_inbox.reset(stale)
    inbox = SteeringInbox(target, owner_token="active")
    token = steering_inbox.set(inbox)
    try:
        inbox.add("Operator goes first")
        assert await apply_steering(target, "harness", messages)
        assert messages[-1]["content"] == "Operator goes first"
        assert await apply_steering(target, "harness", messages)
        assert "Continue the tests" in messages[-1]["content"]
        assert not await apply_steering(target, "harness", messages)

        await project_guidance.enqueue(maki, target, "Should be revoked")
        await store.revoke_grant(grant["id"])
        assert not await apply_steering(target, "harness", messages)
        chunks = await context_manager.get_recent_context(target)
        assert sum(receipt in str(chunk["payload"]) for chunk in chunks) == 1
        assert "Should be revoked" not in str(chunks)
    finally:
        steering_inbox.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expires", "lock"), [("turn", "turn"), ("turn", "grant"), ("grant", "grant")]
)
async def test_project_guidance_rechecks_deadlines_after_lock_wait(
    disposable_postgres, monkeypatch, expires, lock
):
    import asyncio

    from machina.core.context import context_manager
    from machina.resident import project_guidance

    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.core.context.db", database)
    maki, target = [
        await database.fetchval("INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id")
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    await database.execute(
        "UPDATE sessions SET claim_owner='active', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        target,
    )
    grant = await store.create_grant(operations=["harness.project.steer"], sessions=[str(target)])
    grant_id = uuid.UUID(grant["id"])
    assert await project_guidance.enqueue(maki, target, "Use the saved fixture.")
    if expires == "turn":
        cutoff = await database.fetchval(
            "UPDATE sessions SET claim_expires_at=clock_timestamp()+interval '2 seconds' "
            "WHERE id=$1 RETURNING claim_expires_at",
            target,
        )
    else:
        cutoff = await database.fetchval(
            "UPDATE resident_grants SET expires_at=clock_timestamp()+interval '2 seconds' "
            "WHERE id=$1 RETURNING expires_at",
            grant_id,
        )

    delivery = None
    try:
        async with database.acquire() as blocker, blocker.transaction():
            if lock == "turn":
                await blocker.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", target)
            else:
                await blocker.fetchval(
                    "SELECT id FROM resident_grants WHERE id=$1 FOR UPDATE", grant_id
                )
            async with database.acquire() as waiting_connection:
                waiting_pid = await waiting_connection.fetchval("SELECT pg_backend_pid()")
            delivery = asyncio.create_task(project_guidance.deliver(target, "active", "harness"))
            async with asyncio.timeout(3):
                while not await blocker.fetchval(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))", waiting_pid
                ):
                    assert not delivery.done(), "Delivery did not wait for the locked row"
                    await asyncio.sleep(0.01)
            await blocker.execute("SELECT pg_sleep_until($1::timestamptz)", cutoff)
        assert await delivery is None
        assert not await context_manager.get_recent_context(target)
    finally:
        if delivery is not None and not delivery.done():
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)


@pytest.mark.asyncio
async def test_handoff_due_checks_resume_once_and_stop_after_checkpoint(
    disposable_postgres, monkeypatch
):
    import asyncio

    from machina.resident import project_handoffs

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    maki, project = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    await project_handoffs.create(maki, project, "Finish the coding task", 60)
    await disposable_postgres.execute("UPDATE resident_project_handoffs SET next_check_at = now()")
    launched = []

    async def prompt(params):
        launched.append((params, project_handoffs.active_handoff.get()))
        return {"turnId": "recovered"}

    first, second = (SimpleNamespace(_prompt_submit=prompt) for _ in range(2))
    outcomes = await asyncio.gather(
        project_handoffs.dispatch_due(first, maki), project_handoffs.dispatch_due(second, maki)
    )
    assert sum(receipt is not None for receipt in outcomes) == 1
    params, binding = launched[0]
    assert params["sessionId"] == str(maki)
    assert str(project) in params["text"] and "Finish the coding task" in params["text"]
    assert binding is not None
    child = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,parent_session_id) VALUES ('harness',$1) RETURNING id",
        project,
    )
    nested = await disposable_postgres.fetchval(
        """INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids)
           VALUES ('harness',$1,ARRAY[$1,$2]::uuid[]) RETURNING id""",
        child,
        project,
    )
    await disposable_postgres.execute(
        """INSERT INTO permission_approvals
               (request_id,session_id,agent_id,principal,operation,target,digest)
           VALUES ('nested-review',$1,'harness','tui','process.exec','','digest')""",
        nested,
    )
    assert not await project_handoffs.finish(maki, binding, "completed", "Tests passed")
    await disposable_postgres.execute(
        "UPDATE permission_approvals SET status='denied' WHERE request_id='nested-review'"
    )
    assert await project_handoffs.finish(maki, binding, "completed", "Tests passed")

    await disposable_postgres.execute("UPDATE resident_project_handoffs SET next_check_at = now()")
    assert not await project_handoffs.dispatch_due(second, maki)
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_gateway_restore_checks_a_handoff_without_personal_activity(
    disposable_postgres,
    monkeypatch,
):
    import asyncio

    from machina.resident import daemon, project_handoffs

    monkeypatch.delenv("MACHINA_GATEWAY_NO_SCHEDULER", raising=False)
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    maki, project = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    await project_handoffs.create(maki, project, "Finish the script", 60)
    prompted = asyncio.Event()
    dispatched = []

    async def ensure():
        return await store.get_profile(), SimpleNamespace(id=maki)

    async def prompt(params):
        dispatched.append(params)
        prompted.set()
        return {"turnId": "after-restart"}

    monkeypatch.setattr(runtime, "ensure_session", ensure)
    gateway = SimpleNamespace(turn_running=lambda _sid: False, _prompt_submit=prompt)
    await daemon.restore(gateway)
    try:
        await asyncio.wait_for(prompted.wait(), 3)
        assert gateway._maki_daemon.running
    finally:
        await asyncio.gather(gateway._maki_daemon.stop(), return_exceptions=True)

    assert len(dispatched) == 1 and str(project) in dispatched[0]["text"]
    assert await project_handoffs.take_back(project)
    assert (await project_handoffs.recent(maki))[0]["status"] == "returned"
    await disposable_postgres.execute("UPDATE resident_project_handoffs SET next_check_at=now()")
    restored_again = SimpleNamespace(turn_running=lambda _sid: False, _prompt_submit=prompt)
    await daemon.restore(restored_again)
    assert not hasattr(restored_again, "_maki_daemon")


@pytest.mark.asyncio
async def test_gateway_handoff_continues_real_work_and_preserves_operator_approval(
    disposable_postgres,
    monkeypatch,
    tmp_path,
):
    import asyncio
    import importlib
    import json

    from machina.core.context import context_manager
    from machina.core.models import AgentResponse, StreamEvent
    from machina.core.steering import apply_steering
    from machina.gateway.features.resident import resident_project_handoff
    from machina.gateway.server import Gateway
    from machina.permissions import store as permission_store
    from machina.permissions.broker import permission_broker
    from machina.permissions.policy import build_request
    from machina.resident import daemon, project_handoffs

    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.gateway.server",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    monkeypatch.setenv("MACHINA_GATEWAY_NO_SCHEDULER", "1")
    maki, project = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id, title) VALUES ('harness',$1) RETURNING id", title
        )
        for title in ("Maki", "Handoff coding fixture")
    ]
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,parent_session_id) VALUES ('coder',$1) RETURNING id",
        project,
    )
    await store.update_profile(session_id=str(maki))
    await disposable_postgres.execute(
        """INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,task,status)
           VALUES ($1,$2,'harness','coder','Review test results','running')""",
        project,
        worker,
    )
    pending_worker = await permission_store.create_approval(
        build_request(operation="file.write", agent_id="coder", session_id=str(worker)), "tui"
    )
    await store.create_grant(operations=["process.exec"], sessions=[str(project)], max_actions=1)
    artifact = tmp_path / "answer.py"
    project_waiting, work_done, checkpointed = (asyncio.Event() for _ in range(3))

    class ScriptedAgent:
        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            token = agents.current_session_id.set(session_id)
            try:
                async for event in self._run(session_id, text):
                    yield event
            finally:
                agents.current_session_id.reset(token)

        async def _run(self, session_id, text):
            await context_manager.add_chunk(
                session_id, "harness", "user_message", {"content": text}
            )
            if session_id == project:
                request = build_request(
                    operation="process.exec",
                    shell_payload="printf fixture",
                    workspace=str(tmp_path),
                    cwd=str(tmp_path),
                    agent_id="harness",
                    session_id=str(project),
                    mode="ask",
                    tool="terminal",
                )
                project_waiting.set()
                await permission_broker.guard(request)
                messages = []
                assert await apply_steering(project, "harness", messages)
                assert "Write the minimal implementation" in messages[-1]["content"]
                artifact.write_text("def answer():\n    return 42\n", encoding="utf-8")
                namespace = {}
                exec(compile(artifact.read_text(), str(artifact), "exec"), namespace)
                assert namespace["answer"]() == 42
                reply = "Wrote answer.py and verified answer() returns 42."
                work_done.set()
            else:
                inspected = await resident.resident_project_inspect(str(project))
                evidence = json.loads(inspected.split("\n", 1)[1])
                assert evidence["sessionId"] == str(project)
                decisions = {row["request_id"]: row for row in evidence["approvals"]}
                assert pending_worker["request_id"] in decisions
                if artifact.exists():
                    await resident.resident_project_checkpoint(
                        "waiting",
                        "answer.py passed its test. The worker approval needs the operator.",
                    )
                    reply = "The function works. The worker approval is waiting for you."
                    checkpointed.set()
                else:
                    approval = next(
                        row for row in decisions.values() if row["operation"] == "process.exec"
                    )
                    await resident.resident_project_direct(
                        str(project), "Write the minimal implementation"
                    )
                    await resident.resident_proxy_resolve(
                        approval["request_id"], "approved", approval["digest"]
                    )
                    await resident.resident_project_checkpoint(
                        "active", "Steered the existing project."
                    )
                    reply = "I took over the existing turn."
            await context_manager.add_chunk(
                session_id, "harness", "assistant_message", {"content": reply}
            )
            yield StreamEvent(type="done", response=AgentResponse(content=reply))

    def gateway():
        instance = Gateway(lambda _: None, lambda *_: ScriptedAgent(), owns_db=False)
        instance.db_ready = True
        return instance

    first, replacement = gateway(), None
    try:
        kickoff = await first._prompt_submit(
            {"sessionId": str(project), "text": "Start the coding project"}
        )
        async with asyncio.timeout(5):
            await project_waiting.wait()
            while not await permission_store.list_pending(str(project)):
                await asyncio.sleep(0.01)
            receipt = await resident_project_handoff(
                first,
                {"sessionId": str(project), "minutes": 60, "goal": "Implement and test answer()"},
            )
            assert receipt["turnId"] != kickoff["turnId"]
            await work_done.wait()
            while first.turn_running(maki) or first.turn_running(project):
                await asyncio.sleep(0.01)

        await first.close()
        replacement = gateway()
        await disposable_postgres.execute(
            "UPDATE resident_project_handoffs SET next_check_at=now()"
        )
        monkeypatch.delenv("MACHINA_GATEWAY_NO_SCHEDULER")
        await daemon.restore(replacement)
        await asyncio.wait_for(checkpointed.wait(), 5)
        assert (await project_handoffs.recent(maki))[0]["status"] == "waiting"
        assert (await permission_store.get_approval(pending_worker["request_id"]))[
            "status"
        ] == "pending"
        await replacement._prompt_cancel({"sessionId": str(project)})
        assert (await project_handoffs.recent(maki))[0]["status"] == "returned"
        assert artifact.is_file()
    finally:
        if replacement is not None:
            await replacement.close()
        else:
            await first.close()
