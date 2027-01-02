from __future__ import annotations

import importlib
import uuid
from types import SimpleNamespace

import msgpack
import pytest
import pytest_asyncio

from machina.core.orchestrator import Orchestrator
from machina.core.turn_lifecycle import TurnLifecycle
from machina.core.turns import end_turn
from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import _common
from machina.gateway.features import resident as feature
from machina.resident import store, threads


@pytest_asyncio.fixture
async def resident(disposable_postgres, monkeypatch):
    for name in (
        "machina.db.connection",
        "machina.core.orchestrator",
        "machina.gateway.server",
        "machina.resident.store",
    ):
        module = importlib.import_module(name)
        monkeypatch.setattr(module, "db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,title) VALUES ('harness','Maki') RETURNING id"
    )
    await store.update_profile(session_id=str(session))
    return session


@pytest.mark.asyncio
async def test_prompt_creates_task_chat_and_reply_marks_done_unread(resident) -> None:
    resident_id = await threads.record_prompt(resident, "turn-a", "Look for hotels in Tokyo")
    assert resident_id and resident_id["threadId"] != resident_id["residentThreadId"]
    claim = await TurnLifecycle.acquire_claim(resident, turn_id="turn-a")
    assert claim

    listed = await threads.list_threads(resident)
    assert listed["resident"]["id"] == resident_id["residentThreadId"]
    assert len(listed["threads"]) == 1
    task = listed["threads"][0]
    assert task["id"] == resident_id["threadId"]
    assert task["title"] == "Look for hotels in Tokyo"
    assert task["status"] == "working"
    assert task["unread"] is False
    assert listed["active"] == 1 and listed["unread"] == 0

    await end_turn(resident, claim)
    await threads.record_assistant_reply(resident, "turn-a", "I found three quiet hotels.")
    listed = await threads.list_threads(resident)
    task = listed["threads"][0]
    assert task["status"] == "done"
    assert task["unread"] is True
    assert listed["unread"] == 1 and listed["active"] == 0
    assert task["preview"] == "I found three quiet hotels."

    chat = await threads.get_thread(resident, uuid.UUID(task["id"]))
    assert chat is not None
    assert [(m["role"], m["content"]) for m in chat["messages"]] == [
        ("user", "Look for hotels in Tokyo"),
        ("assistant", "I found three quiet hotels."),
    ]
    assert await threads.mark_read(resident, uuid.UUID(task["id"])) is True
    assert (await threads.list_threads(resident))["unread"] == 0

    home = await threads.get_thread(resident, uuid.UUID(resident_id["residentThreadId"]))
    assert home is not None
    assert [(m["role"], m["content"]) for m in home["messages"]] == [
        ("user", "Look for hotels in Tokyo"),
        ("assistant", "I found three quiet hotels."),
    ]


@pytest.mark.asyncio
async def test_follow_up_prompt_stays_in_the_open_chat(resident) -> None:
    first = await threads.record_prompt(resident, "turn-1", "Compare two phones")
    await threads.record_assistant_reply(resident, "turn-1", "Here are two options.")
    chat_id = first["threadId"]

    await threads.record_prompt(resident, "turn-2", "Make it the cheaper one", thread_id=chat_id)
    await threads.record_assistant_reply(resident, "turn-2", "I picked the cheaper one.")

    listed = await threads.list_threads(resident)
    assert [t["id"] for t in listed["threads"]] == [chat_id]
    chat = await threads.get_thread(resident, uuid.UUID(chat_id))
    assert [m["content"] for m in chat["messages"]] == [
        "Compare two phones",
        "Here are two options.",
        "Make it the cheaper one",
        "I picked the cheaper one.",
    ]
    home = await threads.get_thread(resident, uuid.UUID(first["residentThreadId"]))
    assert len(home["messages"]) == 4


@pytest.mark.asyncio
async def test_delegated_worker_is_tracked_end_to_end(resident, monkeypatch) -> None:
    created = await threads.record_prompt(resident, "turn-work", "Look for hotels in Tokyo")
    chat_id = uuid.UUID(created["threadId"])
    monkeypatch.setattr("machina.resident.worker_updates.WORKER_REPORT_COALESCE_SECONDS", 0)
    claim = await TurnLifecycle.acquire_claim(resident, turn_id="turn-work")
    assert claim
    runner = Orchestrator()
    child = uuid.uuid4()
    try:
        # The worker's own session exists as a child of the resident session.
        await threads.db.execute(
            "INSERT INTO sessions (id, agent_id, parent_session_id, ancestor_session_ids) "
            "VALUES ($1, 'researcher', $2, ARRAY[$2::uuid])",
            child,
            resident,
        )
        message_id = await runner._record_start(
            resident, "harness", "researcher", "Search hotel options", child_session_id=child
        )
        row = await threads.db.fetchrow(
            "SELECT thread_id, status FROM agent_messages WHERE id=$1", message_id
        )
        assert row["thread_id"] == chat_id
        listed = await threads.list_threads(resident)
        assert listed["threads"][0]["status"] == "working"
        assert listed["threads"][0]["agents"] == ["researcher"]
        chat = await threads.get_thread(resident, chat_id)
        assert any(m["kind"] == "worker_started" for m in chat["messages"])

        # A nested worker under the same conversation inherits the task chat.
        nested = uuid.uuid4()
        await threads.db.execute(
            "INSERT INTO sessions (id, agent_id, parent_session_id, ancestor_session_ids) "
            "VALUES ($1, 'builder', $2, ARRAY[$2::uuid, $3::uuid])",
            nested,
            resident,
            child,
        )
        nested_message = await runner._record_start(
            child, "researcher", "builder", "Draft a shortlist", child_session_id=nested
        )
        nested_row = await threads.db.fetchrow(
            "SELECT thread_id FROM agent_messages WHERE id=$1", nested_message
        )
        assert nested_row["thread_id"] == chat_id

        await runner._record_end(
            message_id, status="complete", response="Found three quiet hotels.", tokens=12
        )
        listed = await threads.list_threads(resident)
        # A complete worker still awaits Maki's report, so the chat stays live.
        assert listed["threads"][0]["status"] == "working"
        chat = await threads.get_thread(resident, chat_id)
        results = [m for m in chat["messages"] if m["kind"] == "worker_result"]
        assert results and results[0]["content"] == "Found three quiet hotels."
        assert results[0]["status"] == "complete"
        assert results[0]["metadata"]["workerId"] == str(child)

        await end_turn(resident, claim)
        claim = None
        await threads.db.execute(
            "UPDATE agent_messages SET resident_report_turn_id='report-1' WHERE id=$1",
            message_id,
        )
        await threads.record_assistant_reply(
            resident, "report-1", "Found three quiet hotels and saved the shortlist."
        )
        listed = await threads.list_threads(resident)
        assert listed["threads"][0]["status"] == "done"
        chat = await threads.get_thread(resident, chat_id)
        assert chat["messages"][-1]["role"] == "assistant"
        assert chat["messages"][-1]["kind"] == "update"
    finally:
        if claim:
            await end_turn(resident, claim)


@pytest.mark.asyncio
async def test_failed_worker_marks_chat_failed_until_reply(resident, monkeypatch) -> None:
    created = await threads.record_prompt(resident, "turn-fail", "Book a table")
    claim = await TurnLifecycle.acquire_claim(resident, turn_id="turn-fail")
    assert claim
    runner = Orchestrator()
    try:
        message_id = await runner._record_start(
            resident, "harness", "researcher", "Find a table", child_session_id=uuid.uuid4()
        )
        await runner._record_end(
            message_id, status="error", response="The site blocked the request", tokens=2
        )
        listed = await threads.list_threads(resident)
        # Report pending after a failure keeps it live until Maki responds.
        assert listed["threads"][0]["status"] == "working"
        await threads.db.execute(
            "UPDATE agent_messages SET resident_report_due=NULL WHERE id=$1", message_id
        )
        await end_turn(resident, claim)
        listed = await threads.list_threads(resident)
        assert listed["threads"][0]["status"] == "failed"
        await threads.record_assistant_reply(
            resident, "turn-fail", "The booking site was unavailable.", failed=True
        )
        listed = await threads.list_threads(resident)
        assert listed["threads"][0]["status"] == "failed"
        chat = await threads.get_thread(resident, uuid.UUID(created["threadId"]))
        assert chat["messages"][-1]["status"] == "failed"
    finally:
        await end_turn(resident, claim)


@pytest.mark.asyncio
async def test_waiting_worker_shows_needs_you(resident) -> None:
    created = await threads.record_prompt(resident, "turn-wait", "Close the dialog")
    runner = Orchestrator()
    child = uuid.uuid4()
    await threads.db.execute(
        "INSERT INTO sessions (id, agent_id, parent_session_id) VALUES ($1,'worker',$2)",
        child,
        resident,
    )
    claim = await TurnLifecycle.acquire_claim(resident, turn_id="turn-wait")
    assert claim
    try:
        message_id = await runner._record_start(
            resident, "harness", "worker", "Press the confirmation", child_session_id=child
        )
        await runner._record_end(
            message_id, status="waiting_approval", response="Waiting for approval", tokens=0
        )
        await end_turn(resident, claim)
        listed = await threads.list_threads(resident)
        assert listed["threads"][0]["status"] == "waiting"
        assert listed["threads"][0]["id"] == created["threadId"]
    finally:
        await end_turn(resident, claim)


@pytest.mark.asyncio
async def test_clear_session_removes_threads_and_detaches_workers(resident) -> None:
    await threads.record_prompt(resident, "turn-clear", "Clear me")
    await threads.record_assistant_reply(resident, "turn-clear", "Done.")
    assert await threads.clear_session(resident) == 2
    listed = await threads.list_threads(resident)
    assert listed["threads"] == [] and listed["resident"] is not None
    assert listed["resident"]["preview"] == ""


@pytest.mark.asyncio
async def test_first_list_backfills_existing_history(resident) -> None:
    payload_user = msgpack.packb({"content": "Old question"}, use_bin_type=True)
    payload_reply = msgpack.packb({"content": "Old answer"}, use_bin_type=True)
    payload_nudge = msgpack.packb(
        {
            "content": "Reflection: you have run the same tool action repeatedly without a "
            "source edit or new coverage. This is a prompt to rethink, not a stop."
        },
        use_bin_type=True,
    )
    for kind, payload in (
        ("user_message", payload_user),
        ("user_message", payload_nudge),
        ("assistant_message", payload_reply),
    ):
        await threads.db.execute(
            "INSERT INTO context_chunks (session_id, agent_id, chunk_type, payload_msgpack) "
            "VALUES ($1, 'harness', $2, $3)",
            resident,
            kind,
            payload,
        )
    child = uuid.uuid4()
    await threads.db.execute(
        "INSERT INTO agent_messages (session_id, from_agent, to_agent, task, status, response, "
        "child_session_id, completed_at) VALUES ($1,'harness','researcher','Legacy lookup',"
        "'complete','Legacy result',$2, now())",
        resident,
        child,
    )
    listed = await threads.list_threads(resident)
    assert [t["title"] for t in listed["threads"]] == ["Legacy lookup"]
    assert listed["threads"][0]["status"] == "done"
    assert listed["threads"][0]["unread"] is False
    home = await threads.get_thread(resident, uuid.UUID(listed["resident"]["id"]))
    assert [m["content"] for m in home["messages"]] == ["Old question", "Old answer"]
    chat = await threads.get_thread(resident, uuid.UUID(listed["threads"][0]["id"]))
    assert [m["kind"] for m in chat["messages"]] == ["worker_started", "worker_result"]


@pytest.mark.asyncio
async def test_thread_rpcs_are_local_and_shape_history(resident, monkeypatch) -> None:
    class _Gateway:
        _local_only = True

        def require_db(self) -> None:
            pass

    async def fake_session():
        return {"session_id": str(resident)}, SimpleNamespace(id=resident)

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    monkeypatch.setattr(_common, "notch_local", lambda: False)

    created = await threads.record_prompt(resident, "turn-rpc", "Plan a weekend")
    await threads.record_assistant_reply(resident, "turn-rpc", "Here is a plan.")

    listed = await feature.resident_threads_list(_Gateway(), {})
    assert listed["threads"][0]["id"] == created["threadId"]
    fetched = await feature.resident_threads_get(_Gateway(), {"threadId": created["threadId"]})
    assert fetched["thread"]["messages"][-1]["content"] == "Here is a plan."
    read = await feature.resident_threads_read(_Gateway(), {"threadId": created["threadId"]})
    assert read == {"threadId": created["threadId"], "read": True}
    assert (await feature.resident_threads_list(_Gateway(), {}))["unread"] == 0

    with pytest.raises(RpcError):
        await feature.resident_threads_get(_Gateway(), {"threadId": str(uuid.uuid4())})
    with pytest.raises(RpcError):
        await feature.resident_threads_list(_Gateway(), {"sessionId": "not-a-uuid"})
    assert features.METHODS["resident.threads.list"] is feature.resident_threads_list
    assert features.METHODS["resident.threads.get"] is feature.resident_threads_get
    assert features.METHODS["resident.threads.read"] is feature.resident_threads_read

    class _RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_threads_list(_RemoteGateway(), {})


@pytest.mark.asyncio
async def test_resident_prompt_rpc_records_chat_and_reply_hook(resident, monkeypatch) -> None:
    class _Gateway:
        _local_only = True

        def require_db(self) -> None:
            pass

        async def _prompt_submit(self, payload, **options):
            assert options["resident_receipt"] is True
            return {"turnId": "turn-rpc-prompt"}

    async def fake_session():
        return {"session_id": str(resident)}, SimpleNamespace(id=resident)

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    result = await feature.resident_prompt(
        _Gateway(),
        {
            "text": "Look for hotels in Tokyo",
            "clientRequestId": str(uuid.uuid4()),
            "threadId": "not-a-thread",
        },
    )
    assert result == {"turnId": "turn-rpc-prompt"}
    listed = await threads.list_threads(resident)
    assert listed["threads"][0]["title"] == "Look for hotels in Tokyo"


@pytest.mark.asyncio
async def test_thread_hooks_are_failure_isolated(resident, monkeypatch) -> None:
    async def boom(*args, **kwargs):
        raise RuntimeError("threads unavailable")

    monkeypatch.setattr(threads, "record_worker_finished", boom)
    runner = Orchestrator()
    claim = await TurnLifecycle.acquire_claim(resident, turn_id="turn-safe")
    assert claim
    try:
        message_id = await runner._record_start(
            resident, "harness", "researcher", "Safe task", child_session_id=uuid.uuid4()
        )
        await runner._record_end(message_id, status="complete", response="ok", tokens=1)
        row = await threads.db.fetchrow(
            "SELECT status, response FROM agent_messages WHERE id=$1", message_id
        )
        assert row["status"] == "complete" and row["response"] == "ok"
    finally:
        await end_turn(resident, claim)


@pytest.mark.asyncio
async def test_folders_and_thread_delete_keep_resident_chat(resident) -> None:
    first = await threads.record_prompt(resident, "turn-fold-1", "Plan a trip to Kyoto")
    second = await threads.record_prompt(resident, "turn-fold-2", "Compare train passes")
    first_id = uuid.UUID(first["threadId"])
    second_id = uuid.UUID(second["threadId"])
    resident_id = uuid.UUID(first["residentThreadId"])

    folder = await threads.create_folder(resident, "  Trip  planning ", thread_id=first_id)
    assert folder is not None
    assert folder["name"] == "Trip planning"
    nested = await threads.create_folder(resident, "Passes")

    listed = await threads.list_threads(resident)
    assert [f["name"] for f in listed["folders"]] == ["Trip planning", "Passes"]
    by_id = {thread["id"]: thread for thread in listed["threads"]}
    assert by_id[first["threadId"]]["folderId"] == folder["id"]
    assert by_id[second["threadId"]]["folderId"] == ""

    moved = await threads.move_thread(resident, second_id, uuid.UUID(nested["id"]))
    assert moved == {"threadId": second["threadId"], "folderId": nested["id"]}
    renamed = await threads.rename_folder(resident, uuid.UUID(nested["id"]), "Rail passes")
    assert renamed is not None and renamed["name"] == "Rail passes"
    assert await threads.move_thread(resident, second_id, None) == {
        "threadId": second["threadId"],
        "folderId": "",
    }

    # Deleting a folder leaves its chats in history, ungrouped.
    assert await threads.delete_folder(resident, uuid.UUID(folder["id"])) is True
    assert await threads.delete_folder(resident, uuid.UUID(folder["id"])) is False
    listed = await threads.list_threads(resident)
    assert [f["name"] for f in listed["folders"]] == ["Rail passes"]
    assert all(thread["folderId"] == "" for thread in listed["threads"])

    # A worker attached to a deleted task chat is detached, not orphaned.
    runner = Orchestrator()
    message_id = await runner._record_start(
        resident, "harness", "researcher", "Check pass prices", child_session_id=uuid.uuid4()
    )
    await threads.db.execute(
        "UPDATE agent_messages SET thread_id=$2 WHERE id=$1", message_id, first_id
    )
    assert await threads.delete_thread(resident, first_id) is True
    assert await threads.delete_thread(resident, first_id) is False
    # Maki's resident chat can never be deleted through this path.
    assert await threads.delete_thread(resident, resident_id) is False
    detached = await threads.db.fetchval(
        "SELECT thread_id FROM agent_messages WHERE id=$1", message_id
    )
    assert detached is None
    gone = await threads.db.fetchval("SELECT 1 FROM resident_chat_threads WHERE id=$1", first_id)
    assert gone is None
    assert await threads.delete_thread(resident, first_id) is False

    listed = await threads.list_threads(resident)
    assert [thread["id"] for thread in listed["threads"]] == [second["threadId"]]
    assert listed["resident"]["id"] == first["residentThreadId"]
    assert await threads.delete_folder(resident, uuid.UUID(nested["id"])) is True

    # Clear removes folders along with thread history.
    await threads.create_folder(resident, "Temp")
    await threads.clear_session(resident)
    listed = await threads.list_threads(resident)
    titles = [thread["title"] for thread in listed["threads"]]
    assert listed["folders"] == []
    assert "Plan a trip to Kyoto" not in titles and "Compare train passes" not in titles


@pytest.mark.asyncio
async def test_folder_and_delete_rpcs_are_local_and_scoped(resident, monkeypatch) -> None:
    class _Gateway:
        _local_only = True

        def require_db(self) -> None:
            pass

    async def fake_session():
        return {"session_id": str(resident)}, SimpleNamespace(id=resident)

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    created = await threads.record_prompt(resident, "turn-rpc-fold", "Draft a moving checklist")

    made = await feature.resident_folders_create(
        _Gateway(), {"name": "Moving", "threadId": created["threadId"]}
    )
    folder_id = made["folder"]["id"]
    listed = await feature.resident_threads_list(_Gateway(), {})
    assert listed["folders"][0]["id"] == folder_id
    assert listed["threads"][0]["folderId"] == folder_id

    renamed = await feature.resident_folders_rename(
        _Gateway(), {"folderId": folder_id, "name": "Move plan"}
    )
    assert renamed["folder"]["name"] == "Move plan"
    second = await threads.record_prompt(resident, "turn-rpc-fold-2", "Book a moving van")
    third = await threads.record_prompt(resident, "turn-rpc-fold-3", "Forward mail")
    batch_folder = await feature.resident_folders_create(
        _Gateway(),
        {"name": "Urgent", "threadIds": [second["threadId"], third["threadId"]]},
    )
    batch_folder_id = batch_folder["folder"]["id"]
    reordered = await feature.resident_folders_reorder(
        _Gateway(), {"folderIds": [batch_folder_id, folder_id]}
    )
    assert [f["id"] for f in reordered["folders"]] == [batch_folder_id, folder_id]
    batch_moved = await feature.resident_threads_move(
        _Gateway(),
        {"threadIds": [second["threadId"], third["threadId"]], "folderId": folder_id},
    )
    assert batch_moved["moved"] == 2
    assert batch_moved["folderId"] == folder_id
    batch_deleted = await feature.resident_threads_delete(
        _Gateway(), {"threadIds": [second["threadId"], third["threadId"]]}
    )
    assert batch_deleted["deletedCount"] == 2 and batch_deleted["deleted"] is True
    assert await feature.resident_folders_delete(_Gateway(), {"folderId": batch_folder_id}) == {
        "folderId": batch_folder_id,
        "deleted": True,
    }
    moved = await feature.resident_threads_move(
        _Gateway(), {"threadId": created["threadId"], "folderId": None}
    )
    assert moved == {"threadId": created["threadId"], "folderId": ""}
    deleted_folder = await feature.resident_folders_delete(_Gateway(), {"folderId": folder_id})
    assert deleted_folder == {"folderId": folder_id, "deleted": True}
    deleted_thread = await feature.resident_threads_delete(
        _Gateway(), {"threadId": created["threadId"]}
    )
    assert deleted_thread == {"threadId": created["threadId"], "deleted": True}
    assert (await feature.resident_threads_list(_Gateway(), {}))["threads"] == []

    assert features.METHODS["resident.threads.delete"] is feature.resident_threads_delete
    assert features.METHODS["resident.threads.move"] is feature.resident_threads_move
    assert features.METHODS["resident.folders.create"] is feature.resident_folders_create
    assert features.METHODS["resident.folders.reorder"] is feature.resident_folders_reorder
    assert features.METHODS["resident.folders.rename"] is feature.resident_folders_rename
    assert features.METHODS["resident.folders.delete"] is feature.resident_folders_delete

    with pytest.raises(RpcError):
        await feature.resident_threads_move(_Gateway(), {"threadId": "bad", "folderId": None})
    with pytest.raises(RpcError):
        await feature.resident_folders_rename(_Gateway(), {"folderId": folder_id, "name": " "})

    class _RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_folders_create(_RemoteGateway(), {"name": "Nope"})


@pytest.mark.asyncio
async def test_task_chat_steer_and_stop_rpcs(resident, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from machina.core.steering import (
        SteeringInbox,
        apply_steering,
        queue_worker_steering,
        register_worker_inbox,
        steering_inbox,
        unregister_worker_inbox,
    )

    class _Gateway:
        _local_only = True

        def require_db(self) -> None:
            pass

        _prompt_cancel = AsyncMock(return_value={"cancelled": True})

    async def fake_session():
        return {"session_id": str(resident)}, SimpleNamespace(id=resident)

    monkeypatch.setattr(feature.resident_runtime, "ensure_session", fake_session)
    created = await threads.record_prompt(resident, "turn-live", "Message Bloofi")
    chat_id = uuid.UUID(created["threadId"])
    child = uuid.uuid4()
    msg_id = uuid.uuid4()
    await threads.db.execute(
        "INSERT INTO sessions "
        "(id, agent_id, parent_session_id, claim_owner, claim_kind, claim_expires_at) "
        "VALUES ($1, 'harness', $2, 'worker-owner', 'turn', now() + interval '5 minutes')",
        child,
        resident,
    )
    await threads.db.execute(
        """INSERT INTO agent_messages
               (id, session_id, from_agent, to_agent, task, status, child_session_id, thread_id)
           VALUES ($1, $2, 'harness', 'harness', 'Message Bloofi', 'running', $3, $4)""",
        msg_id,
        resident,
        child,
        chat_id,
    )
    inbox = SteeringInbox(child)
    register_worker_inbox(child, inbox)
    try:
        assert queue_worker_steering(uuid.uuid4(), "not live") is False
        gateway = _Gateway()
        steered = await feature.resident_threads_steer(
            gateway, {"threadId": str(chat_id), "text": "Use quick switcher instead"}
        )
        assert steered == {"threadId": str(chat_id), "steered": 1, "workerCount": 1}
        assert [item.text for item in inbox.items] == ["Use quick switcher instead"]

        # Worker steering goes through the normal apply_steering boundary.
        from machina.core.context import context_manager

        async def fake_add_chunk(**kwargs) -> None:
            return None

        monkeypatch.setattr(context_manager, "add_chunk", fake_add_chunk)
        token = steering_inbox.set(inbox)
        messages = []
        try:
            assert await apply_steering(child, "harness", messages) is True
        finally:
            steering_inbox.reset(token)
        assert messages == [{"role": "user", "content": "Use quick switcher instead"}]
        assert inbox.items == []

        chat = await threads.get_thread(resident, chat_id)
        assert any(
            message["kind"] == "steering" and "Use quick switcher instead" in message["content"]
            for message in chat["messages"]
        )

        stopped = await feature.resident_threads_stop(gateway, {"threadId": str(chat_id)})
        assert stopped == {"threadId": str(chat_id), "stopped": 1}
        row = await threads.db.fetchrow(
            "SELECT status, response FROM agent_messages WHERE id=$1", msg_id
        )
        assert row["status"] == "cancelled"
        assert row["response"] == "Stopped before finishing."
        assert await threads.db.fetchval(
            "SELECT claim_expires_at <= now() FROM sessions WHERE id=$1", child
        )
        assert (
            await threads.db.fetchval(
                "SELECT status FROM resident_chat_threads WHERE id=$1", chat_id
            )
            == "done"
        )
        chat = await threads.get_thread(resident, chat_id)
        assert any(
            message["kind"] == "worker_result"
            and message["status"] == "cancelled"
            and "Stopped before finishing." in message["content"]
            for message in chat["messages"]
        )
        gateway._prompt_cancel.assert_awaited_once_with({"sessionId": str(resident)})
        assert await feature.resident_threads_stop(gateway, {"threadId": str(chat_id)}) == {
            "threadId": str(chat_id),
            "stopped": 0,
        }
        assert features.METHODS["resident.threads.stop"] is feature.resident_threads_stop
        assert features.METHODS["resident.threads.steer"] is feature.resident_threads_steer
        with pytest.raises(RpcError):
            await feature.resident_threads_steer(
                gateway, {"threadId": str(uuid.uuid4()), "text": "hello"}
            )
    finally:
        unregister_worker_inbox(child, inbox)
