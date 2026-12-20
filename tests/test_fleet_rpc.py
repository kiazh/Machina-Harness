"""End-to-end control-plane RPCs: fleet overview, real worktree delegation, ship, ACP, triggers, team."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

import machina.api.auth as auth_module
from machina.acp_client import acp_client_manager
from machina.control_plane import durable_turns
from machina.control_plane import worktrees as worktrees_module
from machina.core.config import config
from machina.core.orchestrator import Orchestrator
from machina.core.runtime import RuntimeServices
from machina.core.session import session_manager
from machina.db.connection import db as shared_db
from machina.gateway.errors import INVALID_PARAMS, NOT_FOUND, RpcError
from machina.gateway.server import Gateway

FIXTURE_ACP = str((Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py").resolve())
OPERATOR_KEY = "isolated-fleet-operator-key"


@pytest_asyncio.fixture
async def fleet_env(disposable_postgres, monkeypatch, tmp_path: Path):
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setattr(auth_module, "configured_key", lambda: OPERATOR_KEY)
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("MACHINA_TEAM_MODE", "single")
    for name in ("MACHINA_VAPID_PUBLIC_KEY", "MACHINA_VAPID_PRIVATE_KEY", "MACHINA_VAPID_SUBJECT"):
        monkeypatch.delenv(name, raising=False)
    frames: list[dict] = []
    gw = Gateway(frames.append, owns_db=False, runtime=RuntimeServices(), inherit_env_token=False)
    gw.db_ready = True
    gw.frames = frames
    await acp_client_manager.close_all()
    config.set(
        "acp_agents",
        [{"name": "fixture", "command": [sys.executable, FIXTURE_ACP]}],
        persist=False,
    )
    try:
        yield SimpleNamespace(gw=gw, frames=frames, tmp_path=tmp_path, db=disposable_postgres)
    finally:
        await acp_client_manager.close_all()
        await durable_turns.shutdown_detached_runner()
        durable_turns.reset_runtime_state_for_tests()
        config.set("acp_agents", [], persist=False)
        gw.db_ready = False
        await gw.close(timeout=0.2)
        shared_db._pool = previous


def _repo(tmp_path: Path) -> Path:
    import subprocess

    repo = tmp_path / "fleet-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial"], check=True)
    return repo


class _WriterAgent:
    """Delegated fake agent that writes one file inside its own session workspace."""

    allowed_tools = None

    async def run(self, child_id, prompt, verbose=False, **_kwargs):
        del verbose
        session = await session_manager.get_fresh(child_id)
        assert session is not None
        root = Path(session.state["desktop_workspace_root"])
        assert root.is_dir()
        (root / f"worker-{child_id}.txt").write_text(f"written by {prompt}\n", encoding="utf-8")
        return SimpleNamespace(
            content=f"finished {prompt}",
            tokens_used=7,
            iterations=1,
            needs_approval=[],
            outcome="completed",
        )


@pytest.mark.asyncio
async def test_orchestrator_parallel_workers_get_isolated_worktrees_end_to_end(fleet_env) -> None:
    repo = _repo(fleet_env.tmp_path)
    parent = await session_manager.create(
        title="Fleet parent", state={"desktop_workspace_root": str(repo)}
    )
    orch = Orchestrator(agent_factory=lambda _definition: _WriterAgent())
    results = await orch.run_parallel(
        [("harness", "alpha task"), ("harness", "beta task")], parent_session_id=parent.id
    )
    assert len(results) == 2
    summaries = []
    for item in results:
        assert not isinstance(item, BaseException), item
        assert item.status == "complete"
        assert item.worktree is not None
        worktree = item.worktree
        assert worktree["status"] == "retained"
        assert worktree["parentSessionId"] == str(parent.id)
        assert worktree["branch"].startswith("machina/wt/")
        assert len(worktree["changedFiles"]) == 1
        assert worktree["aheadCommits"] == 0
        assert Path(worktree["path"]).is_dir()
        summaries.append(worktree)
    assert summaries[0]["path"] != summaries[1]["path"]
    assert summaries[0]["branch"] != summaries[1]["branch"]
    assert summaries[0]["changedFiles"] != summaries[1]["changedFiles"]
    # Neither worker wrote into the shared main checkout.
    import subprocess

    assert (
        subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        == ""
    )
    # Both workers' files live in their own isolated worktrees.
    assert (Path(summaries[0]["path"]) / summaries[0]["changedFiles"][0]).is_file()
    assert (Path(summaries[1]["path"]) / summaries[1]["changedFiles"][0]).is_file()
    # Gateway worktrees.list + ship plan/execute RPCs operate on retained worktrees.
    gw = fleet_env.gw
    listed = await gw.call("worktrees.list", {"limit": 10})
    ids = {row["id"] for row in listed["worktrees"]}
    assert {item["id"] for item in summaries} <= ids
    target = summaries[0]
    overview = await gw.call("fleet.overview", {})
    assert set(overview["counts"]) >= {"activeWorktrees", "retainedWorktrees", "pendingApprovals"}
    assert overview["sources"] and all("ok" in source for source in overview["sources"])
    worktree_rows = {row["id"]: row for row in overview["worktrees"]}
    assert worktree_rows[target["id"]]["parentTitle"] == "Fleet parent"
    assert worktree_rows[target["id"]]["dirty"] is True
    assert worktree_rows[target["id"]]["behindCommits"] == 0
    # Fleet overview also exposes discovered/configured fixture agent.
    fixture_agent = next(row for row in overview["agents"] if row["name"] == "fixture")
    assert fixture_agent["found"] is True and fixture_agent["configured"] is True
    # Governed ship RPC: plan read-only, confirm false refused, explicit digest executes.
    plan = await gw.call(
        "ship.plan",
        {
            "worktreeId": target["id"],
            "title": "Ship worker alpha",
            "body": "Body",
            "checks": [{"name": "status", "argv": ["git", "status", "--porcelain"]}],
            "commit": True,
        },
    )
    ship = plan["ship"]
    assert ship["status"] == "planned"
    assert ship["plan"]["changedFiles"] == target["changedFiles"]
    with pytest.raises(RpcError):
        await gw.call(
            "ship.execute", {"shipId": ship["id"], "digest": ship["digest"], "confirm": False}
        )
    with pytest.raises(RpcError):
        await gw.call("ship.execute", {"shipId": ship["id"], "digest": "wrong", "confirm": True})
    executed = await gw.call(
        "ship.execute", {"shipId": ship["id"], "digest": ship["digest"], "confirm": True}
    )
    assert executed["ship"]["status"] == "committed", executed
    assert executed["ship"]["result"]["commit"]
    # Ship list/get expose the committed run for the Activity panel.
    ships = await gw.call("ship.list", {"limit": 10})
    assert any(row["id"] == ship["id"] for row in ships["ships"])
    fetched = await gw.call("ship.get", {"shipId": ship["id"]})
    assert fetched["ship"]["status"] == "committed"
    # Cleanup requires confirmation; discarded worktree is removed.
    with pytest.raises(RpcError):
        await gw.call("worktrees.cleanup", {"worktreeId": target["id"], "confirm": False})
    cleaned = await gw.call(
        "worktrees.cleanup", {"worktreeId": target["id"], "confirm": True, "discard": True}
    )
    assert cleaned["worktree"]["status"] == "removed"
    assert not Path(target["path"]).exists()
    # Clean up second worktree via manager (test hygiene).
    second = await worktrees_module.worktree_manager.cleanup(summaries[1]["id"], force_discard=True)
    assert second["status"] == "removed"


@pytest.mark.asyncio
async def test_acp_client_rpc_lifecycle_permissions_streaming_cancel_and_close(fleet_env) -> None:
    gw = fleet_env.gw
    discovered = await gw.call("acp.discover", {})
    fixture = next(row for row in discovered["agents"] if row["name"] == "fixture")
    assert fixture["found"] is True and fixture["command"][0] == sys.executable
    with pytest.raises(RpcError) as unknown:
        await gw.call("acp.connect", {"agent": "not-a-real-agent", "cwd": str(fleet_env.tmp_path)})
    assert unknown.value.code == NOT_FOUND
    with pytest.raises(RpcError):
        await gw.call("acp.connect", {"agent": "warpspeed", "cwd": str(fleet_env.tmp_path)})
    # Auto-allow is not available over RPC: the bridge stays ask/deny.
    with pytest.raises(RpcError) as bad_mode:
        await gw.call(
            "acp.connect",
            {"agent": "fixture", "cwd": str(fleet_env.tmp_path), "permissionMode": "allow"},
        )
    assert bad_mode.value.code == INVALID_PARAMS
    chat_session = await session_manager.create(title="ACP chat")
    connected = await gw.call(
        "acp.connect",
        {
            "agent": "fixture",
            "machinaSessionId": str(chat_session.id),
            "permissionMode": "ask",
            "permissionTimeout": 5,
        },
    )
    acp_id = connected["session"]["id"]
    assert connected["machinaSessionId"] == str(chat_session.id)
    assert connected["session"]["state"] == "ready"
    assert connected["session"]["processAlive"] is True
    assert connected["session"]["externalAuthority"] is True
    status = await gw.call("acp.session.get", {"sessionId": acp_id})
    assert status["session"]["agent"] == "fixture"
    assert status["promptState"]["running"] is False
    assert status["pendingApprovals"] == []
    # Background prompt + streamed history + explanation.
    started = await gw.call("acp.prompt.steer", {"sessionId": acp_id, "text": "ECHO rpc works"})
    assert started["queued"] is False
    await _wait_acp(
        lambda s: not s["promptState"]["running"] and "rpc works" in s["promptState"]["text"]
    )
    status = await gw.call("acp.session.get", {"sessionId": acp_id})
    assert status["promptState"]["stopReason"] == "end_turn"
    assert any(event.get("type") == "text" for event in status["history"])
    assert all(event.get("untrusted") is True for event in status["history"])
    # Fleet overview includes the live ACP session for the Activity Fleet panel.
    overview = await gw.call("fleet.overview", {})
    acp_rows = {row["id"]: row for row in overview["acpSessions"]}
    assert acp_id in acp_rows
    row = acp_rows[acp_id]
    assert row["agent"] == "fixture" and row["state"] == "ready"
    assert row["permissionMode"] == "ask"
    assert any(agent["name"] == "fixture" and agent["connected"] for agent in overview["agents"])
    assert overview["counts"]["liveAcpSessions"] >= 1
    # Permission approve through the broker: durable exact action + digest shown, never auto.
    await gw.call("acp.prompt.steer", {"sessionId": acp_id, "text": "PERMISSION"})
    status = await _wait_acp(lambda s: bool(s["pendingApprovals"]))
    approval = status["pendingApprovals"][0]
    assert approval["operation"] == "acp.external.request"
    assert approval["digest"]
    assert approval["sessionId"] == str(chat_session.id)
    assert approval["turnId"] == f"acp:{acp_id}"
    assert approval["cwd"]
    assert approval["status"] == "pending"
    resolved = await gw.call(
        "acp.resolvePermission",
        {
            "machinaSessionId": str(chat_session.id),
            "requestId": approval["requestId"],
            "verdict": "approved",
            "grant": "once",
        },
    )
    assert resolved["approval"]["status"] == "approved"
    await _wait_acp(
        lambda s: "permission:allow-1" in s["promptState"]["text"] and not s["pendingApprovals"]
    )
    # Permission deny.
    await gw.call("acp.prompt.steer", {"sessionId": acp_id, "text": "PERMISSION"})
    status = await _wait_acp(lambda s: bool(s["pendingApprovals"]))
    approval = status["pendingApprovals"][0]
    denied = await gw.call(
        "acp.resolvePermission",
        {
            "machinaSessionId": str(chat_session.id),
            "requestId": approval["requestId"],
            "verdict": "denied",
            "grant": "once",
        },
    )
    assert denied["approval"]["status"] == "denied"
    await _wait_acp(
        lambda s: "permission:reject-1" in s["promptState"]["text"] and not s["pendingApprovals"]
    )
    # Cancel a long-running prompt, and steer queues a follow-up at turn boundary.
    await gw.call("acp.prompt.start", {"sessionId": acp_id, "text": "SLOW"})
    await _wait_acp(lambda s: s["promptState"]["running"])
    steered = await gw.call("acp.prompt.steer", {"sessionId": acp_id, "text": "ECHO after cancel"})
    assert steered["queued"] is True
    await gw.call("acp.cancel", {"sessionId": acp_id})
    await _wait_acp(
        lambda s: not s["promptState"]["running"] and "after cancel" in s["promptState"]["text"],
        timeout=8.0,
    )
    # Invalid params and unknown sessions produce honest RPC errors.
    with pytest.raises(RpcError):
        await gw.call("acp.prompt.steer", {"sessionId": acp_id, "text": "   "})
    with pytest.raises(RpcError) as unknown_session:
        await gw.call("acp.session.get", {"sessionId": "acp_missing"})
    assert unknown_session.value.code == NOT_FOUND
    # Close tears down the process and removes the live session.
    closed = await gw.call("acp.close", {"sessionId": acp_id})
    assert closed["closed"] is True and closed["session"]["state"] == "closed"
    assert acp_client_manager.list_sessions() == []
    with pytest.raises(RpcError):
        await gw.call("acp.close", {"sessionId": acp_id})
    overview = await gw.call("fleet.overview", {})
    assert overview["counts"]["liveAcpSessions"] == 0


async def _wait_acp(predicate, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        from machina.acp_client import acp_client_manager as manager

        sessions = manager.list_sessions()
        if sessions:
            last = await manager.status(sessions[0]["id"])
            if predicate(last):
                return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"ACP condition not reached; last={last}")


@pytest.mark.asyncio
async def test_control_plane_rpc_triggers_team_and_http_rpc_contract(
    fleet_env, monkeypatch
) -> None:
    gw = fleet_env.gw
    session = await session_manager.create(title="RPC trigger session")
    monkeypatch.setenv("RPC_TRIGGER_SECRET", "rpc-secret-value")
    created = await gw.call(
        "triggers.create",
        {
            "name": "RPC trigger",
            "kind": "webhook",
            "sessionId": str(session.id),
            "secretEnv": "RPC_TRIGGER_SECRET",
            "allowedEvents": ["deploy"],
            "requireApproval": True,
        },
    )
    trigger = created["trigger"]
    assert trigger["enabled"] is True and trigger["requireApproval"] is True
    updated = await gw.call("triggers.update", {"triggerId": trigger["id"], "enabled": False})
    assert updated["trigger"]["enabled"] is False
    listed = await gw.call("triggers.list", {})
    assert [row["id"] for row in listed["triggers"]] == [trigger["id"]]
    with pytest.raises(RpcError):
        await gw.call(
            "triggers.create",
            {"name": "bad", "kind": "bogus", "sessionId": str(session.id), "secretEnv": "X"},
        )
    # Team RPC: local operator (http/api_key) can create/read its own team, invite won't escalate.
    me = await gw.call("team.me", {})
    assert me["principal"] == "http" and me["method"] == "api_key"
    team = await gw.call("team.create", {"name": "Ops", "slug": "ops-rpc"})
    team_id = team["team"]["id"]
    members = await gw.call("team.members", {"teamId": team_id})
    assert members["members"][0]["principal"] == "http" and members["members"][0]["role"] == "owner"
    invitation = await gw.call(
        "team.invite", {"teamId": team_id, "role": "member", "email": "x@example.com"}
    )
    assert invitation["invitation"]["token"].startswith("mti_")
    with pytest.raises(RpcError):
        await gw.call("team.acceptInvitation", {"token": "mti_0000000000000000_" + "a" * 32})
    withdrew = await gw.call(
        "team.revokeInvitation",
        {"teamId": team_id, "invitationId": invitation["invitation"]["id"]},
    )
    assert withdrew["invitation"]["revokedAt"]
    audit = await gw.call("team.audit", {"teamId": team_id})
    assert any(row["action"] == "team.created" for row in audit["events"])
    # Team me aggregates members for the Activity Fleet panel.
    overview = await gw.call("fleet.overview", {})
    assert overview["team"]["principal"] == "http"
    assert any(row["id"] == team_id and row["members"] for row in overview["team"]["teams"])
    # Ship/team/trigger RPC methods are also exposed on the typed platform contract client.
    from machina.platform.contract import CORE_OPERATION_METHODS

    for operation in (
        "fleet.overview",
        "ship.plan",
        "ship.execute",
        "acp.connect",
        "trigger.list",
        "team.me",
    ):
        assert operation in CORE_OPERATION_METHODS
    await gw.call("triggers.delete", {"triggerId": trigger["id"]})
    with pytest.raises(RpcError) as gone:
        await gw.call("triggers.get", {"triggerId": trigger["id"]})
    assert gone.value.code == NOT_FOUND


@pytest.mark.asyncio
async def test_fleet_overview_degrades_honestly_when_database_offline(fleet_env) -> None:
    # Force the overview to observe a disconnected DB for DB-backed sources.
    pg = fleet_env.db
    original_connected = type(pg).connected
    try:
        type(pg).connected = property(lambda _self: False)  # type: ignore[assignment]
        overview = await fleet_env.gw.call("fleet.overview", {})
        sources = {row["name"]: row for row in overview["sources"]}
        assert sources["triggers"]["ok"] is False
        assert "database" in sources["triggers"]["error"]
        assert sources["acp"]["ok"] is True
        assert sources["worktrees"]["ok"] is True
    finally:
        type(pg).connected = original_connected  # type: ignore[assignment]
