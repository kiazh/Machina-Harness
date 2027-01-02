"""End-to-end tests for Maki batch folder, multi-select, and reorder operations."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from machina.api.routes import rpc
from machina.api.routes.models import RpcRequest
from machina.gateway.errors import RpcError
from machina.gateway.features import METHODS
from machina.gateway.features import resident as resident_rpc
from machina.gateway.local_transport import allow_notch_local
from machina.resident import threads


class _FolderFakeDb:
    """Stateful in-memory database implementing the exact folder/thread SQL queries."""

    def __init__(self, resident_session_id: uuid.UUID) -> None:
        self.connected = True
        self.resident_session_id = resident_session_id
        self.threads: dict[uuid.UUID, dict[str, Any]] = {}
        self.folders: dict[uuid.UUID, dict[str, Any]] = {}
        self.agent_messages: dict[uuid.UUID, dict[str, Any]] = {}

    def seed_thread(
        self,
        *,
        kind: str = "task",
        title: str = "Task",
        session_id: uuid.UUID | None = None,
        folder_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        tid = uuid.uuid4()
        self.threads[tid] = {
            "id": tid,
            "resident_session_id": session_id or self.resident_session_id,
            "kind": kind,
            "title": title,
            "folder_id": folder_id,
        }
        return tid

    def seed_agent_message(self, thread_id: uuid.UUID) -> uuid.UUID:
        mid = uuid.uuid4()
        self.agent_messages[mid] = {"id": mid, "thread_id": thread_id}
        return mid

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def fetchval(self, sql: str, *args: Any) -> Any:
        q = " ".join(sql.split())
        if "FROM resident_profile WHERE profile_key=$1 AND session_id=$2" in q:
            return 1 if args[1] == self.resident_session_id else None
        if "SELECT count(*) FROM resident_chat_folders" in q:
            return sum(1 for f in self.folders.values() if f["resident_session_id"] == args[0])
        if "SELECT COALESCE(MAX(position), -1) + 1 FROM resident_chat_folders" in q:
            positions = [
                f["position"] for f in self.folders.values() if f["resident_session_id"] == args[0]
            ]
            return (max(positions) + 1) if positions else 0
        if "SELECT 1 FROM resident_chat_folders WHERE id=$1 AND resident_session_id=$2" in q:
            folder = self.folders.get(args[0])
            return 1 if (folder and folder["resident_session_id"] == args[1]) else None
        if "DELETE FROM resident_chat_folders WHERE id=$1 AND resident_session_id=$2" in q:
            folder = self.folders.get(args[0])
            if folder and folder["resident_session_id"] == args[1]:
                del self.folders[args[0]]
                return args[0]
            return None
        raise AssertionError(f"Unhandled fetchval SQL: {q}")

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        q = " ".join(sql.split())
        if q.startswith("INSERT INTO resident_chat_folders"):
            fid = uuid.uuid4()
            now = datetime.now(UTC)
            row = {
                "id": fid,
                "resident_session_id": args[0],
                "name": args[1],
                "position": int(args[2]),
                "created_at": now,
                "updated_at": now,
            }
            self.folders[fid] = row
            return dict(row)
        if q.startswith("UPDATE resident_chat_folders SET name=$3"):
            folder = self.folders.get(args[0])
            if folder and folder["resident_session_id"] == args[1]:
                folder["name"] = args[2]
                folder["updated_at"] = datetime.now(UTC)
                return dict(folder)
            return None
        raise AssertionError(f"Unhandled fetchrow SQL: {q}")

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        q = " ".join(sql.split())
        if "SELECT id FROM resident_chat_threads WHERE id = ANY($1::uuid[])" in q:
            wanted = set(args[0])
            sid = args[1]
            return [
                {"id": t["id"]}
                for t in self.threads.values()
                if t["id"] in wanted and t["resident_session_id"] == sid and t["kind"] == "task"
            ]
        if "UPDATE resident_chat_threads SET folder_id=$3 WHERE id = ANY($1::uuid[])" in q:
            wanted = set(args[0])
            sid, folder_id = args[1], args[2]
            updated: list[dict[str, Any]] = []
            for t in self.threads.values():
                if t["id"] in wanted and t["resident_session_id"] == sid and t["kind"] == "task":
                    t["folder_id"] = folder_id
                    updated.append({"id": t["id"]})
            return updated
        if "FROM resident_chat_folders WHERE resident_session_id=$1 ORDER BY position ASC" in q:
            sid = args[0]
            rows = [f for f in self.folders.values() if f["resident_session_id"] == sid]
            rows.sort(key=lambda f: (f["position"], f["created_at"], str(f["id"])))
            return [dict(r) for r in rows]
        raise AssertionError(f"Unhandled fetch SQL: {q}")

    async def execute(self, sql: str, *args: Any) -> str:
        q = " ".join(sql.split())
        if "UPDATE resident_chat_threads SET folder_id=$3 WHERE id = ANY($1::uuid[])" in q:
            wanted = set(args[0])
            sid, folder_id = args[1], args[2]
            n = 0
            for t in self.threads.values():
                if t["id"] in wanted and t["resident_session_id"] == sid and t["kind"] == "task":
                    t["folder_id"] = folder_id
                    n += 1
            return f"UPDATE {n}"
        if "UPDATE resident_chat_threads SET folder_id=NULL WHERE folder_id=$1" in q:
            fid, sid = args[0], args[1]
            n = 0
            for t in self.threads.values():
                if t["folder_id"] == fid and t["resident_session_id"] == sid:
                    t["folder_id"] = None
                    n += 1
            return f"UPDATE {n}"
        if "UPDATE agent_messages SET thread_id=NULL WHERE thread_id = ANY($1::uuid[])" in q:
            wanted = set(args[0])
            n = 0
            for m in self.agent_messages.values():
                if m["thread_id"] in wanted:
                    m["thread_id"] = None
                    n += 1
            return f"UPDATE {n}"
        if "DELETE FROM resident_chat_threads WHERE id = ANY($1::uuid[])" in q:
            wanted = set(args[0])
            sid = args[1]
            to_delete = [
                tid
                for tid, t in self.threads.items()
                if tid in wanted and t["resident_session_id"] == sid and t["kind"] == "task"
            ]
            for tid in to_delete:
                del self.threads[tid]
            return f"DELETE {len(to_delete)}"
        if "UPDATE resident_chat_folders SET position=$3" in q:
            fid, sid, pos = args[0], args[1], int(args[2])
            folder = self.folders.get(fid)
            if folder and folder["resident_session_id"] == sid:
                folder["position"] = pos
                folder["updated_at"] = datetime.now(UTC)
                return "UPDATE 1"
            return "UPDATE 0"
        raise AssertionError(f"Unhandled execute SQL: {q}")


@pytest.mark.asyncio
async def test_batch_create_move_reorder_and_delete_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = uuid.uuid4()
    other_sid = uuid.uuid4()
    fake_db = _FolderFakeDb(sid)
    monkeypatch.setattr(threads, "db", fake_db)

    resident_chat = fake_db.seed_thread(kind="resident", title="Maki")
    t1 = fake_db.seed_thread(title="Tokyo hotels")
    t2 = fake_db.seed_thread(title="Lisbon flights")
    t3 = fake_db.seed_thread(title="Project brief")
    foreign = fake_db.seed_thread(title="Foreign chat", session_id=other_sid)
    worker_msg = fake_db.seed_agent_message(t2)

    # Create folder with multiple chats (duplicates & non-task/foreign chats are safely ignored).
    f_travel = await threads.create_folder(
        sid, "  Travel   plans ", thread_ids=[t1, t2, t1, resident_chat, foreign]
    )
    assert f_travel is not None
    assert f_travel["name"] == "Travel plans"
    f_travel_id = uuid.UUID(f_travel["id"])
    assert fake_db.threads[t1]["folder_id"] == f_travel_id
    assert fake_db.threads[t2]["folder_id"] == f_travel_id
    assert fake_db.threads[t3]["folder_id"] is None
    assert fake_db.threads[resident_chat]["folder_id"] is None
    assert fake_db.threads[foreign]["folder_id"] is None

    f_work = await threads.create_folder(sid, "Work")
    f_archive = await threads.create_folder(sid, "Archive")
    assert f_work is not None and f_archive is not None
    f_work_id = uuid.UUID(f_work["id"])
    f_archive_id = uuid.UUID(f_archive["id"])

    # Reorder folders; unlisted existing folders are preserved after explicit entries.
    reordered = await threads.reorder_folders(sid, [f_archive_id, f_travel_id, uuid.uuid4()])
    assert [f["id"] for f in reordered] == [f_archive["id"], f_travel["id"], f_work["id"]]
    assert [f["position"] for f in reordered] == [0, 1, 2]

    # Batch move multiple chats to Work, then ungroup them to Unsorted.
    moved = await threads.move_threads(sid, [t1, t3, resident_chat], f_work_id)
    assert moved is not None
    assert moved["folderId"] == str(f_work_id)
    assert set(moved["threadIds"]) == {str(t1), str(t3)}
    assert moved["moved"] == 2
    assert fake_db.threads[t1]["folder_id"] == f_work_id
    assert fake_db.threads[t3]["folder_id"] == f_work_id
    assert fake_db.threads[resident_chat]["folder_id"] is None

    # Moving to a nonexistent folder is rejected without mutating existing assignments.
    assert await threads.move_threads(sid, [t1, t3], uuid.uuid4()) is None
    assert fake_db.threads[t1]["folder_id"] == f_work_id

    ungrouped = await threads.move_threads(sid, [t1, t3], None)
    assert ungrouped is not None
    assert ungrouped["folderId"] == ""
    assert fake_db.threads[t1]["folder_id"] is None
    assert fake_db.threads[t3]["folder_id"] is None

    # Batch delete removes only owned task chats, detaches workers, and keeps Maki's resident chat.
    deleted = await threads.delete_threads(sid, [t1, t2, resident_chat, foreign])
    assert deleted == 2
    assert t1 not in fake_db.threads
    assert t2 not in fake_db.threads
    assert t3 in fake_db.threads
    assert resident_chat in fake_db.threads
    assert foreign in fake_db.threads
    assert fake_db.agent_messages[worker_msg]["thread_id"] is None


@pytest.mark.asyncio
async def test_folder_batch_rpcs_and_notch_http_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert METHODS["resident.folders.reorder"] is resident_rpc.resident_folders_reorder

    sid = uuid.uuid4()
    fake_db = _FolderFakeDb(sid)
    monkeypatch.setattr(threads, "db", fake_db)

    t1 = fake_db.seed_thread(title="Chat one")
    t2 = fake_db.seed_thread(title="Chat two")
    t3 = fake_db.seed_thread(title="Chat three")

    async def fake_ensure_session():
        return {"session_id": str(sid)}, SimpleNamespace(id=sid)

    monkeypatch.setattr(resident_rpc.resident_runtime, "ensure_session", fake_ensure_session)

    class _Gateway:
        _local_only = False

        def require_db(self) -> None:
            pass

        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            return await METHODS[method](self, params)

    gw = _Gateway()

    # Notch HTTP dispatch path allows resident.folders.reorder + batch thread mutations.
    monkeypatch.setattr(rpc, "is_notch_token", lambda tok: tok == "notch-secret")

    def _request() -> Any:
        return SimpleNamespace(
            headers={"x-machina-notch": "notch-secret"},
            app=SimpleNamespace(state=SimpleNamespace(gateway=gw)),
        )

    made = await rpc.rpc_dispatch(
        RpcRequest(
            method="resident.folders.create",
            params={"name": "Batch Folder", "threadIds": [str(t1), str(t2)]},
        ),
        _request(),
        auth=SimpleNamespace(method="notch", principal="notch"),
    )
    f1_id = made["result"]["folder"]["id"]
    assert fake_db.threads[t1]["folder_id"] == uuid.UUID(f1_id)
    assert fake_db.threads[t2]["folder_id"] == uuid.UUID(f1_id)

    made2 = await rpc.rpc_dispatch(
        RpcRequest(method="resident.folders.create", params={"name": "Second"}),
        _request(),
        auth=SimpleNamespace(method="notch", principal="notch"),
    )
    f2_id = made2["result"]["folder"]["id"]

    reordered = await rpc.rpc_dispatch(
        RpcRequest(
            method="resident.folders.reorder",
            params={"folderIds": [f2_id, f1_id]},
        ),
        _request(),
        auth=SimpleNamespace(method="notch", principal="notch"),
    )
    assert [f["id"] for f in reordered["result"]["folders"]] == [f2_id, f1_id]

    moved = await rpc.rpc_dispatch(
        RpcRequest(
            method="resident.threads.move",
            params={"threadIds": [str(t1), str(t3)], "folderId": f2_id},
        ),
        _request(),
        auth=SimpleNamespace(method="notch", principal="notch"),
    )
    assert set(moved["result"]["threadIds"]) == {str(t1), str(t3)}
    assert moved["result"]["folderId"] == f2_id

    # Legacy single-thread RPC signatures remain unchanged.
    with allow_notch_local():
        single_move = await resident_rpc.resident_threads_move(
            gw, {"threadId": str(t3), "folderId": None}
        )
        assert single_move == {"threadId": str(t3), "folderId": ""}

        single_del = await resident_rpc.resident_threads_delete(gw, {"threadId": str(t3)})
        assert single_del == {"threadId": str(t3), "deleted": True}

        batch_del = await resident_rpc.resident_threads_delete(
            gw, {"threadIds": [str(t1), str(t2)]}
        )
        assert batch_del["deletedCount"] == 2
        assert batch_del["deleted"] is True

        # Invalid batch payloads raise clean RpcError.
        with pytest.raises(RpcError):
            await resident_rpc.resident_folders_reorder(gw, {"folderIds": []})
        with pytest.raises(RpcError):
            await resident_rpc.resident_threads_move(
                gw, {"threadIds": ["not-a-uuid"], "folderId": None}
            )
        with pytest.raises(RpcError):
            await resident_rpc.resident_threads_move(
                gw, {"threadIds": [str(uuid.uuid4())], "folderId": str(uuid.uuid4())}
            )
