"""End-to-end regression tests for permission persistence and TCC stability.

Verifies that granted permissions and autonomy modes are remembered across
turns, session restarts, helper rebuilds, and TUI/gateway updates without
silently reverting to ``ask`` or losing full-mode grants.
"""

from __future__ import annotations

import plistlib
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest


class _FakeConn:
    """Minimal transactional Postgres double for resident/session/grant state."""

    def __init__(self, state: _FakeDb) -> None:
        self._state = state

    async def __aenter__(self) -> _FakeConn:
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    def transaction(self) -> _FakeConn:
        return self

    async def fetchrow(self, query: str, *args):
        return await self._state.fetchrow(query, *args)

    async def fetchval(self, query: str, *args):
        return await self._state.fetchval(query, *args)

    async def fetch(self, query: str, *args):
        return await self._state.fetch(query, *args)

    async def execute(self, query: str, *args):
        return await self._state.execute(query, *args)


class _FakeDb:
    """Stateful in-memory stand-in for resident_profile, sessions, permission_grants."""

    def __init__(self) -> None:
        self.connected = True
        self.profiles: dict[str, dict] = {}
        self.sessions: dict[uuid.UUID, dict] = {}
        self.grants: list[dict] = []

    def acquire(self) -> _FakeConn:
        return _FakeConn(self)

    def add_session(self, *, mode: str = "workspace", agent_id: str = "harness") -> uuid.UUID:
        sid = uuid.uuid4()
        now = datetime.now(UTC)
        self.sessions[sid] = {
            "id": sid,
            "title": "Maki",
            "agent_id": agent_id,
            "status": "active",
            "state_msgpack": b"\x80",
            "goal": "Maki, the resident companion",
            "model": None,
            "provider": None,
            "context_budget": 8000,
            "execution_mode": mode,
            "parent_session_id": None,
            "is_fork": False,
            "delegation_authority": "{}",
            "created_at": now,
            "last_activity": now,
        }
        return sid

    async def fetchrow(self, query: str, *args):
        q = " ".join(query.split())
        if "FROM resident_profile WHERE profile_key = $1" in q:
            row = self.profiles.get(args[0])
            return dict(row) if row else None
        if q.startswith("UPDATE resident_profile SET"):
            key = args[0]
            row = self.profiles.get(key)
            if row is None:
                return None
            # Parse "col = $N" assignments in the UPDATE clause
            set_clause = q.split("SET ", 1)[1].split(" WHERE ", 1)[0]
            for part in set_clause.split(","):
                part = part.strip()
                if part.startswith("updated_at"):
                    row["updated_at"] = datetime.now(UTC)
                    continue
                col, placeholder = [p.strip() for p in part.split("=", 1)]
                idx = int(placeholder.lstrip("$")) - 1
                row[col] = (
                    str(args[idx]) if col == "session_id" and args[idx] is not None else args[idx]
                )
            return dict(row)
        if q.startswith("SELECT execution_mode FROM sessions WHERE id = $1"):
            row = self.sessions.get(args[0])
            return {"execution_mode": row["execution_mode"]} if row else None
        if q.startswith("SELECT id FROM sessions WHERE id = $1 FOR UPDATE"):
            row = self.sessions.get(args[0])
            return {"id": row["id"]} if row else None
        if "FROM sessions WHERE id = $1" in q:
            row = self.sessions.get(args[0])
            return dict(row) if row else None
        if q.startswith("INSERT INTO sessions"):
            sid = uuid.uuid4()
            now = datetime.now(UTC)
            row = {
                "id": sid,
                "title": args[0],
                "agent_id": args[1],
                "state_msgpack": args[2],
                "status": "active",
                "goal": args[3],
                "model": args[4],
                "provider": args[5],
                "context_budget": args[6],
                "execution_mode": args[7],
                "parent_session_id": args[8],
                "is_fork": False,
                "delegation_authority": args[9],
                "created_at": now,
                "last_activity": now,
            }
            self.sessions[sid] = row
            return dict(row)
        if "UPDATE permission_grants AS full_grant" in q:
            sid = args[0]
            revoked_id = None
            for g in self.grants:
                if (
                    g["session_id"] == sid
                    and g["mode"] == "full"
                    and g["capability"] == "session"
                    and g["digest"] == "full-mode-session"
                    and not g["revoked"]
                ):
                    g["revoked"] = True
                    revoked_id = g["id"]
            return {"id": revoked_id} if revoked_id else None
        raise AssertionError(f"Unhandled fetchrow: {q}")

    async def fetchval(self, query: str, *args):
        q = " ".join(query.split())
        if q.startswith("SELECT 1 FROM sessions WHERE id = $1 AND status = 'active'"):
            row = self.sessions.get(args[0])
            return 1 if row and row["status"] == "active" else None
        if q.startswith("UPDATE resident_profile SET session_id = $2"):
            row = self.profiles[args[0]]
            row["session_id"] = str(args[1])
            row["updated_at"] = datetime.now(UTC)
            return row["updated_at"]
        if q.startswith("SELECT agent_id FROM sessions WHERE id = $1"):
            row = self.sessions.get(args[0])
            return row["agent_id"] if row else None
        raise AssertionError(f"Unhandled fetchval: {q}")

    async def fetch(self, query: str, *args):
        q = " ".join(query.split())
        if "FROM permission_grants" in q:
            sid = args[0]
            return [dict(g) for g in self.grants if g["session_id"] == sid and not g["revoked"]]
        raise AssertionError(f"Unhandled fetch: {q}")

    async def execute(self, query: str, *args):
        q = " ".join(query.split())
        if q.startswith("INSERT INTO resident_profile"):
            key, name, persona = args
            now = datetime.now(UTC)
            self.profiles.setdefault(
                key,
                {
                    "profile_key": key,
                    "session_id": None,
                    "name": name,
                    "persona": persona,
                    "autonomy_mode": "auto-safe",
                    "shared_memory": True,
                    "paused": False,
                    "heartbeat_enabled": False,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            return "INSERT 0 1"
        if q.startswith("UPDATE sessions SET execution_mode = $2"):
            sid, mode = args[0], args[1]
            if sid in self.sessions:
                self.sessions[sid]["execution_mode"] = mode
                return "UPDATE 1"
            return "UPDATE 0"
        if q.startswith("UPDATE permission_grants SET revoked = TRUE WHERE session_id = $1"):
            sid = args[0]
            count = 0
            for g in self.grants:
                if g["session_id"] == sid and not g["revoked"]:
                    g["revoked"] = True
                    count += 1
            return f"UPDATE {count}"
        if q.startswith("INSERT INTO permission_grants"):
            self.grants.append(
                {
                    "id": args[0],
                    "session_id": args[1],
                    "agent_id": args[2],
                    "mode": args[3],
                    "capability": args[4],
                    "scope_path": args[5],
                    "scope_type": args[6],
                    "grant_kind": args[7],
                    "digest": args[8],
                    "expires_at": args[9],
                    "created_at": datetime.now(UTC),
                    "revoked": False,
                }
            )
            return "INSERT 0 1"
        raise AssertionError(f"Unhandled execute: {q}")


def _wire_fake_db(fake_db: _FakeDb, monkeypatch: pytest.MonkeyPatch) -> None:
    from machina.core import session as session_mod
    from machina.core import session_mode
    from machina.db import connection as conn_mod
    from machina.permissions import store as perm_store
    from machina.resident import store as resident_store

    session_mode.reset_for_tests()
    perm_store.clear_grant_cache()
    perm_store._mem.grants.clear()
    session_mod.session_manager._cache.clear()
    monkeypatch.setattr(conn_mod, "db", fake_db)
    monkeypatch.setattr(session_mod, "db", fake_db)
    monkeypatch.setattr(resident_store, "db", fake_db)


@pytest.mark.asyncio
async def test_update_profile_full_persists_session_execution_mode_and_invalidates_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrading Maki to full autonomy must persist sessions.execution_mode='full'
    and update in-memory mode caches so permissions are remembered immediately
    and after a simulated restart."""
    from machina.core import session_mode
    from machina.permissions import policy
    from machina.permissions import store as perm_store
    from machina.resident import store as resident_store

    fake_db = _FakeDb()
    _wire_fake_db(fake_db, monkeypatch)
    sid = fake_db.add_session(mode="workspace")
    await resident_store.update_profile(session_id=str(sid))
    session_mode.set_session_mode(str(sid), "workspace")

    profile = await resident_store.update_profile(autonomy_mode="full")
    assert profile["autonomy_mode"] == "full"
    # Durable DB execution_mode MUST be updated to 'full' (not left at 'workspace').
    assert fake_db.sessions[sid]["execution_mode"] == "full"
    # In-memory cache MUST reflect 'full' immediately.
    assert session_mode.get_effective_mode(str(sid)) == "full"

    # Simulate process restart: wipe all in-memory caches and resolve from DB.
    session_mode.reset_for_tests()
    perm_store.clear_grant_cache()
    resolved = await session_mode.resolve_effective_mode(str(sid))
    assert resolved == "full"
    grants = await perm_store.list_grants(str(sid), fresh=True)
    req = policy.build_request(
        operation="tool.resident_desktop_run",
        mode=resolved,
        agent_id="harness",
        session_id=str(sid),
    )
    decision = policy.decide(req, grants)
    assert decision.verdict == "allowed", decision.reason


@pytest.mark.asyncio
async def test_ensure_session_mints_and_reconciles_full_authority_across_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bootstrapping a fresh session or reopening a drifted session under a saved
    autonomy_mode='full' profile must preserve working full authority."""
    from machina.permissions import policy
    from machina.permissions import store as perm_store
    from machina.resident import runtime, store

    fake_db = _FakeDb()
    _wire_fake_db(fake_db, monkeypatch)
    await store.ensure_profile()
    fake_db.profiles["default"]["autonomy_mode"] = "full"

    # Case 1: Fresh session creation with saved autonomy_mode='full'.
    profile, session = await runtime.ensure_session()
    assert profile["autonomy_mode"] == "full"
    assert session.execution_mode == "full"
    grants = await perm_store.list_grants(str(session.id), fresh=True)
    req = policy.build_request(
        operation="tool.resident_desktop_run",
        mode=session.execution_mode,
        agent_id=session.agent_id,
        session_id=str(session.id),
    )
    assert policy.decide(req, grants).verdict == "allowed"

    # Case 2: Existing session whose execution_mode drifted back to 'workspace'
    # while profile.autonomy_mode stayed 'full' must reconcile on ensure_session().
    fake_db.sessions[session.id]["execution_mode"] = "workspace"
    profile2, session2 = await runtime.ensure_session()
    assert profile2["autonomy_mode"] == "full"
    assert session2.execution_mode == "full"
    assert fake_db.sessions[session.id]["execution_mode"] == "full"


@pytest.mark.asyncio
async def test_mode_set_global_with_apply_to_session_remembers_and_activates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving a global default from /permission with applyToSession=True must
    both persist the future-session default AND activate the current session."""
    from machina.core import session_mode
    from machina.core.config import config
    from machina.gateway.features import mode as mode_feature

    fake_db = _FakeDb()
    _wire_fake_db(fake_db, monkeypatch)
    sid = fake_db.add_session(mode="ask")

    persisted: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        config,
        "set",
        lambda key, val, persist=False: persisted.append((key, val, persist)),
    )
    monkeypatch.setattr(mode_feature, "sync_execution_mode_env", lambda *_a, **_kw: None)

    session_obj = SimpleNamespace(id=sid, agent_id="harness", execution_mode="ask")

    class _Gw:
        def require_db(self) -> None:
            return None

        async def get_session(self, _params):
            return session_obj

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _no_lock(_sid):
        yield "tok"

    monkeypatch.setattr("machina.core.turns.mutation_scope", _no_lock)

    result = await mode_feature.mode_set(
        _Gw(),
        {
            "mode": "full",
            "scope": "global",
            "persist": True,
            "sessionId": str(sid),
            "applyToSession": True,
        },
    )
    assert result["mode"] == "full"
    assert result["scope"] == "global"
    assert ("execution_mode", "full", True) in persisted
    assert fake_db.sessions[sid]["execution_mode"] == "full"
    assert session_mode.get_effective_mode(str(sid)) == "full"


def test_maki_app_bundle_plist_declares_tcc_usage_descriptions_and_stable_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Maki.app must carry usage descriptions for Mic/Speech/Automation and sign
    with a stable identifier requirement so macOS TCC retains permissions."""
    from machina.resident import setup as desktop

    source = tmp_path / "maki"
    (source / "native" / "macos").mkdir(parents=True)
    (source / "native" / "macos" / "MakiInput.swift").write_text("// input", encoding="utf-8")
    (source / "native" / "macos" / "MakiVoice.swift").write_text("// voice", encoding="utf-8")
    (source / "assets").mkdir()
    binary = tmp_path / "maki-bin"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)

    commands: list[tuple[str, ...]] = []

    def fake_command(*args: str, **_kwargs):
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(desktop, "_command", fake_command)
    app = tmp_path / "Maki.app"
    desktop._compose_bundle(source, binary, app)

    info = plistlib.loads((app / desktop.PLIST).read_bytes())
    assert info.get("NSMicrophoneUsageDescription")
    assert info.get("NSSpeechRecognitionUsageDescription")
    assert info.get("NSAppleEventsUsageDescription")
    assert any(
        cmd[0] == "/usr/bin/codesign"
        and "--requirements" in cmd
        and f'=designated => identifier "{desktop.APP_ID}"' in cmd
        for cmd in commands
    )
