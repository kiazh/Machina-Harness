"""SQLite store tests for Context OS: persistence, idempotency, corruption, concurrency."""

from __future__ import annotations

import concurrent.futures
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from machina.context_os.store import (
    ContextOSStore,
    StoreCorruptError,
    StoreError,
    StoreUnavailableError,
)
from machina.context_os.tools import AuthContext, ToolDispatcher

FIXED_NOW = "2026-01-15T12:00:00.000000Z"


def _store(tmp_path: Path, name: str = "store.sqlite3", clock=None) -> tuple[ContextOSStore, Path]:
    path = tmp_path / name
    return ContextOSStore(path, clock=clock or (lambda: FIXED_NOW)), path


def test_store_creates_private_wal_database_and_reports_doctor(tmp_path: Path) -> None:
    store, path = _store(tmp_path)
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    report = store.doctor()
    assert report["ok"] is True
    assert all(check["ok"] for check in report["checks"])
    # Loose permissions are detected, then fixed.
    os.chmod(path, 0o644)
    assert store.doctor()["ok"] is False
    os.chmod(path, 0o600)
    assert store.doctor()["ok"] is True
    # Reopening a directory path places the DB inside it.
    dir_store = ContextOSStore(tmp_path / "data-dir")
    assert dir_store.path == tmp_path / "data-dir" / "context_os.sqlite3"
    assert dir_store.path.is_file()
    store.close()


def test_store_rejects_missing_when_create_false_and_handles_non_sqlite(tmp_path: Path) -> None:
    with pytest.raises(StoreUnavailableError):
        ContextOSStore(tmp_path / "absent.sqlite3", create=False)
    bad = tmp_path / "corrupt.sqlite3"
    bad.write_bytes(b"this is not a sqlite database" * 10)
    with pytest.raises(StoreCorruptError) as error:
        ContextOSStore(bad)
    assert error.value.code == "store_corrupt"
    # An existing directory is treated as a data directory (DB lives inside it).
    dir_store = ContextOSStore(tmp_path)
    assert dir_store.path == tmp_path / "context_os.sqlite3" and dir_store.path.is_file()
    dir_store.close()


def test_store_detects_corrupted_pages_and_bad_schema_versions(tmp_path: Path) -> None:
    store, path = _store(tmp_path, "pages.sqlite3")
    dispatcher = ToolDispatcher(store)
    assert not dispatcher.call_tool(
        "memory_remember", {"content": "persisted fact", "source": "test"}, AuthContext()
    ).get("isError")
    store.close()
    raw = bytearray(path.read_bytes())
    # Keep the SQLite magic but corrupt later pages.
    for index in range(100, min(len(raw), 4000), 7):
        raw[index] = 0xFF
    path.write_bytes(bytes(raw))
    try:
        broken = ContextOSStore(path)
    except StoreError as error:
        assert error.code in ("store_corrupt", "store_error")
    else:
        report = broken.doctor()
        assert report["ok"] is False
        # Reads/writes on a damaged DB fail closed with a typed error.
        with pytest.raises(StoreError):
            broken.list_memories("local", "default")
        broken.close()

    schema_store, schema_path = _store(tmp_path, "schema.sqlite3")
    schema_store.close()
    with sqlite3.connect(schema_path) as conn:
        conn.execute("PRAGMA user_version=99")
        conn.commit()
    with pytest.raises(StoreError) as version_error:
        ContextOSStore(schema_path)
    assert version_error.value.code == "store_schema"


def test_store_persists_compression_memories_and_tokens_across_reopen(tmp_path: Path) -> None:
    store, path = _store(tmp_path)
    dispatcher = ToolDispatcher(store)
    auth = AuthContext()
    comp = dispatcher.call_tool(
        "context_compress",
        {"entries": [{"kind": "user", "content": "persist me\r\n東京"}], "source": "unit"},
        auth,
    )
    assert not comp.get("isError")
    cid = comp["structuredContent"]["compression_id"]
    mem = dispatcher.call_tool(
        "memory_remember", {"content": "Durable fact", "source": "unit"}, auth
    )
    assert not mem.get("isError")
    mid = mem["structuredContent"]["memory_id"]
    cp = dispatcher.call_tool(
        "context_checkpoint",
        {
            "objective": "Persist",
            "expected_artifact": "out.md",
            "next_action": "Reopen",
        },
        auth,
    )
    assert not cp.get("isError")
    token = store.create_token(project="alpha", session="s1", label="unit")
    store.close()

    reopened = ContextOSStore(path, clock=lambda: FIXED_NOW)
    reopened_dispatcher = ToolDispatcher(reopened)
    recovered = reopened_dispatcher.call_tool(
        "context_decompress", {"compression_id": cid}, AuthContext()
    )
    assert not recovered.get("isError")
    assert json.loads(recovered["structuredContent"]["text"])[0]["content"] == "persist me\r\n東京"
    recall = reopened_dispatcher.call_tool(
        "memory_digest", {"query": "Durable fact"}, AuthContext()
    )
    assert mid in recall["structuredContent"]["selected_ids"]
    assert reopened.get_checkpoint("local", "default", "") is None
    assert reopened.latest_checkpoint("local", "default")["checkpoint"]["objective"] == "Persist"
    verified = reopened.verify_token(token["token"])
    assert verified is not None and verified["project"] == "alpha" and verified["role"] == "rw"
    assert reopened.revoke_token(token["token_id"]) is True
    assert reopened.verify_token(token["token"]) is None
    reopened.close()


def test_store_tokens_are_hashed_not_plaintext_and_never_exported(tmp_path: Path) -> None:
    store, path = _store(tmp_path)
    token = store.create_token(project="alpha", session="s1", label="hash-check")
    plaintext = token["token"]
    assert plaintext.startswith("mcos_")
    store.close()
    raw_bytes = path.read_bytes()
    assert plaintext.encode() not in raw_bytes
    reopened = ContextOSStore(path)
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT token_hash FROM tokens").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == ContextOSStore.hash_token(plaintext)
    assert rows[0][0] != plaintext
    listed = reopened.list_tokens()
    assert listed[0]["token_id"] == token["token_id"]
    assert "token_hash" not in listed[0] and "token" not in listed[0]
    exported = reopened.export_data()
    serialized = json.dumps(exported)
    assert plaintext not in serialized
    assert rows[0][0] not in serialized
    assert "token_hash" not in serialized
    assert reopened.verify_token("mcos_wrong") is None
    assert reopened.verify_token("") is None
    assert reopened.verify_token(None) is None  # type: ignore[arg-type]
    reopened.close()


def test_store_compression_save_is_idempotent_and_generation_tracks_new_writes(
    tmp_path: Path,
) -> None:
    store, _ = _store(tmp_path)
    assert store.scope_epoch("p", "s") is None
    payload = {
        "id": "cx_" + "a" * 24,
        "span_id": "sp_" + "b" * 24,
        "mode_requested": "receipts",
        "mode_used": "receipts",
        "budget_chars": 800,
        "original_chars": 5,
        "view_chars": 5,
        "source_sha256": "0" * 64,
        "source_text": "hello",
        "view_text": "view!",
        "tier_l1": "view!",
        "tier_l2": "[L2]",
        "artifact_id": "art_" + "c" * 24,
        "created_at": FIXED_NOW,
    }
    chunk = {
        "id": "ch_" + "d" * 24,
        "kind": "user",
        "content": "hello",
        "sha256": "x",
        "source": "s",
    }
    artifact = {
        "id": "art_" + "c" * 24,
        "kind": "compression_source",
        "content": "hello",
        "source": "s",
    }
    first = store.save_compression(
        "p", "s", compression=payload, chunks=[chunk], artifacts=[artifact]
    )
    assert first["duplicate"] is False and first["generation"] == 1
    epoch1 = store.scope_epoch("p", "s")
    assert epoch1 is not None and epoch1[1] == 1
    # Same ids/content again is a no-op: duplicate=True, generation unchanged.
    second = store.save_compression(
        "p", "s", compression=payload, chunks=[chunk], artifacts=[artifact]
    )
    assert second["duplicate"] is True
    assert store.scope_epoch("p", "s") == epoch1
    # Identical memory is idempotent; a new memory bumps generation once.
    mem_id = "mem_" + "e" * 24
    m1 = store.save_memory(
        "p",
        "s",
        memory_id=mem_id,
        content="fact",
        category="fact",
        importance=0.5,
        source="t",
        content_hash="h",
    )
    assert m1["created"] is True and m1["generation"] == 2
    m2 = store.save_memory(
        "p",
        "s",
        memory_id=mem_id,
        content="fact",
        category="fact",
        importance=0.5,
        source="t",
        content_hash="h",
    )
    assert m2["duplicate"] is True and m2["created"] is False
    assert store.scope_epoch("p", "s")[1] == 2  # type: ignore[index]
    # Checkpoints: duplicate id is idempotent; activation switch bumps generation.
    cp1 = store.save_checkpoint(
        "p",
        "s",
        checkpoint_id="ck_" + "1" * 24,
        digest="d1",
        checkpoint={"objective": "o"},
        rendered="r",
        source="t",
    )
    assert cp1["created"] is True and cp1["active"] is True
    cp2 = store.save_checkpoint(
        "p",
        "s",
        checkpoint_id="ck_" + "2" * 24,
        digest="d2",
        checkpoint={"objective": "o2"},
        rendered="r",
        source="t",
    )
    assert cp2["created"] is True and cp2["active"] is True
    assert store.get_checkpoint("p", "s", "ck_" + "1" * 24)["active"] is False  # type: ignore[index]
    assert store.latest_checkpoint("p", "s")["id"] == "ck_" + "2" * 24  # type: ignore[index]
    cp2_again = store.save_checkpoint(
        "p",
        "s",
        checkpoint_id="ck_" + "2" * 24,
        digest="d2",
        checkpoint={"objective": "o2"},
        rendered="r",
        source="t",
    )
    assert cp2_again["created"] is False and cp2_again["duplicate"] is True
    # Delete and recreate gives a fresh scope_id so old cursors cannot validate.
    old_scope_id = store.scope_epoch("p", "s")[0]  # type: ignore[index]
    store.delete(project="p", session="s")
    assert store.scope_epoch("p", "s") is None
    store.save_memory(
        "p",
        "s",
        memory_id=mem_id,
        content="fact",
        category="fact",
        importance=0.5,
        source="t",
        content_hash="h",
    )
    new_scope_id, new_gen = store.scope_epoch("p", "s")  # type: ignore[misc]
    assert new_scope_id != old_scope_id and new_gen == 1
    store.close()


def test_store_inspect_export_delete_scope_isolation(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    dispatcher = ToolDispatcher(store, local_project="alpha", local_session="s1")
    auth = AuthContext()
    dispatcher.call_tool(
        "memory_remember", {"content": "alpha secret-free fact", "source": "a"}, auth
    )
    dispatcher.call_tool("context_compress", {"content": "alpha data"}, auth)
    beta = ToolDispatcher(store, local_project="beta", local_session="s1")
    beta.call_tool("memory_remember", {"content": "beta fact", "source": "b"}, auth)
    store.create_token(project="alpha", session="s1", label="a-token")
    info = store.inspect()
    assert {scope["project"] for scope in info["scopes"]} == {"alpha", "beta"}
    alpha_info = store.inspect(project="alpha")
    assert len(alpha_info["scopes"]) == 1
    assert alpha_info["scopes"][0]["counts"]["memories"] == 1
    assert alpha_info["scopes"][0]["counts"]["compressions"] == 1
    assert alpha_info["scopes"][0]["recent"]["memories"][0]["id"].startswith("mem_")
    exported = store.export_data(project="alpha")
    assert [scope["project"] for scope in exported["scopes"]] == ["alpha"]
    assert exported["scopes"][0]["memories"][0]["content"] == "alpha secret-free fact"
    assert exported["scopes"][0]["compressions"][0]["source_text"] == "alpha data"
    deleted = store.delete(project="alpha", session="s1")
    assert deleted["removed"]["memories"] == 1
    assert store.scope_epoch("alpha", "s1") is None
    assert store.scope_epoch("beta", "s1") is not None
    with pytest.raises(ValueError):
        store.delete()
    with pytest.raises(ValueError):
        store.delete(session="s1")
    wiped = store.delete(all_data=True)
    assert wiped["all"] is True
    assert store.list_scopes() == [] and store.list_tokens() == []
    store.close()


def test_store_crash_rollback_and_restart_persistence(tmp_path: Path) -> None:
    store, path = _store(tmp_path)
    # Simulate a crashed writer: an uncommitted write transaction disappears.
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO memories(project, session, id, content, category, importance, source, content_hash, "
        "created_at, access_count) VALUES('local','default','mem_deadbeef','uncommitted','fact',0.5,'crash','h','x',0)"
    )
    conn.close()  # process death rolls the transaction back
    assert store.list_memories("local", "default") == []
    # A real subprocess writes and exits; the parent sees all committed rows.
    script = (
        f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r});"
        "from machina.context_os.store import ContextOSStore;"
        "from machina.context_os.tools import ToolDispatcher, AuthContext;"
        f"store = ContextOSStore({str(path)!r});"
        "d = ToolDispatcher(store);"
        "r = d.call_tool('memory_remember', {'content': 'from subprocess', 'source': 'sub'}, AuthContext());"
        "c = d.call_tool('context_compress', {'content': 'subprocess payload ' * 50}, AuthContext());"
        "assert not r.get('isError') and not c.get('isError');"
        "print(c['structuredContent']['compression_id'])"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    cid = proc.stdout.strip()
    assert any(m["content"] == "from subprocess" for m in store.list_memories("local", "default"))
    assert store.get_compression("local", "default", cid) is not None
    # A new process/store instance sees the same data (restart persistence).
    reopened = ContextOSStore(path)
    dispatcher = ToolDispatcher(reopened)
    recovered = dispatcher.call_tool(
        "context_decompress",
        {"compression_id": cid, "tier": "exact", "limit": 20000},
        AuthContext(),
    )
    assert recovered["structuredContent"]["text"] == "subprocess payload " * 50
    store.close()
    reopened.close()


def test_store_concurrent_clients_reads_and_writes(tmp_path: Path) -> None:
    store, path = _store(tmp_path)
    # Warm schema/WAL before concurrent open.
    store.close()

    def worker(index: int) -> tuple[str, str]:
        local = ContextOSStore(path)
        dispatcher = ToolDispatcher(local, local_project=f"proj{index % 2}", local_session="shared")
        auth = AuthContext()
        mem = dispatcher.call_tool(
            "memory_remember",
            {"content": f"worker {index} fact", "source": f"w{index}"},
            auth,
        )
        comp = dispatcher.call_tool(
            "context_compress",
            {"content": f"worker {index} payload " * 40, "budget_chars": 800},
            auth,
        )
        dup = dispatcher.call_tool(
            "memory_remember", {"content": "shared duplicate fact", "source": "shared"}, auth
        )
        recall = dispatcher.call_tool("memory_digest", {"query": "shared duplicate"}, auth)
        local.close()
        assert not mem.get("isError"), mem
        assert not comp.get("isError"), comp
        assert not dup.get("isError"), dup
        assert not recall.get("isError"), recall
        return mem["structuredContent"]["memory_id"], dup["structuredContent"]["created"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(16)))
    assert len(results) == 16
    created_flags = [flag for _mid, flag in results]
    assert (
        created_flags.count(True) == 2
    )  # one created per project scope; duplicates are idempotent
    reopened = ContextOSStore(path)
    scopes = {scope["project"]: scope for scope in reopened.list_scopes()}
    assert set(scopes) == {"proj0", "proj1"}
    for scope in scopes.values():
        assert scope["memories_count"] == 9  # 8 unique worker facts + 1 shared
        assert scope["compressions_count"] == 8
    assert reopened.doctor()["ok"] is True
    reopened.close()
