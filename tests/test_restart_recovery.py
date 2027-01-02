"""Restart/reboot recovery, live reload, and guarded model-requested restart."""

from __future__ import annotations

import importlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core import instances
from machina.core.config import DEFAULTS, config, get_config, reload_config_file
from machina.core.recovery import (
    INTERRUPTION_MARKER_TEXT,
    RestartRequestError,
    reconcile_restart_state,
    recover_stale_session_claim,
    request_runtime_restart,
)
from machina.core.runtime import RuntimeServices
from machina.gateway.errors import OPERATION_FAILED, UNAUTHORIZED, RpcError
from machina.gateway.features.runtime import runtime_reload
from machina.gateway.server import Gateway


def _patch_database(monkeypatch, database):
    for module_name in (
        "machina.db.connection",
        "machina.core.session",
        "machina.core.context",
        "machina.core.turn_events",
        "machina.gateway.server",
    ):
        module = importlib.import_module(module_name)
        monkeypatch.setattr(module, "db", database, raising=False)


async def _new_session(database, *, parent=None, title="restart chat"):
    return await database.fetchval(
        """
        INSERT INTO sessions (agent_id, title, parent_session_id)
        VALUES ('harness', $1, $2)
        RETURNING id
        """,
        title,
        parent,
    )


async def _dead_instance(database, instance_id="dead-instance-1"):
    await database.execute(
        """
        INSERT INTO runtime_instances (instance_id, kind, pid, host, start_marker, heartbeat_at)
        VALUES ($1, 'process', 0, $2, '', now())
        """,
        instance_id,
        instances._hostname(),
    )


async def _claim(
    database,
    session_id,
    *,
    owner="turn:abc123def456:nonce",
    kind="turn",
    instance=None,
    expires="now() + interval '1 hour'",
):
    await database.execute(
        f"""
        UPDATE sessions
        SET claim_owner = $2, claim_kind = $3, claim_instance = $4,
            claim_expires_at = {expires}
        WHERE id = $1
        """,  # nosec B608 - test-only fixed SQL fragments
        session_id,
        owner,
        kind,
        instance,
    )


def _turn_owner(turn_id="abc123def456", nonce="nonce"):
    return f"turn:{turn_id}:{nonce}"


# ─── durable reconciliation ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dead_instance_turn_recovers_claim_transcript_approval_steering_and_worker(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _patch_database(monkeypatch, database)
    session_id = await _new_session(database)
    from machina.core.context import context_manager

    await context_manager.add_chunk(
        session_id, "harness", "user_message", {"content": "fix the failing test"}
    )
    await _dead_instance(database)
    await _claim(
        database,
        session_id,
        owner=_turn_owner("abc123def456", "secret-nonce"),
        instance="dead-instance-1",
    )
    await database.execute(
        """
        INSERT INTO permission_approvals
            (request_id, session_id, turn_id, agent_id, principal, operation, target, digest, status)
        VALUES ('req-restart', $1, 'abc123def456', 'harness', 'tui', 'process.exec', 'pytest', 'digest', 'pending')
        """,
        session_id,
    )
    await database.execute(
        "INSERT INTO session_steering (session_id, turn_owner, body) VALUES ($1, $2, $3)",
        session_id,
        _turn_owner("abc123def456", "secret-nonce"),
        "then run the linter",
    )
    child_id = await _new_session(database, parent=session_id, title="worker")
    await _claim(
        database,
        child_id,
        owner=_turn_owner("childturn001", "childnonce"),
        instance="dead-instance-1",
    )
    message_id = uuid.uuid4()
    await database.execute(
        """
        INSERT INTO agent_messages
            (id, session_id, from_agent, to_agent, task, status, child_session_id)
        VALUES ($1, $2, 'harness', 'researcher', 'inspect repo', 'running', $3)
        """,
        message_id,
        session_id,
        child_id,
    )

    report = await reconcile_restart_state()

    counts = report["counts"]
    assert report["deadInstances"] >= 1
    assert counts["sessions"] >= 2
    assert counts["interrupted"] >= 2
    assert counts["markersWritten"] >= 1
    assert counts["approvalsCancelled"] == 1
    assert counts["workersInterrupted"] >= 1
    assert "secret-nonce" not in json.dumps(report)

    claim = await database.fetchrow(
        "SELECT claim_owner, claim_kind, claim_instance, claim_expires_at FROM sessions WHERE id=$1",
        session_id,
    )
    assert dict(claim) == {
        "claim_owner": None,
        "claim_kind": None,
        "claim_instance": None,
        "claim_expires_at": None,
    }
    row = await database.fetchrow(
        """
        SELECT chunk_type, payload_msgpack FROM context_chunks
        WHERE session_id = $1 AND chunk_type = 'assistant_message'
        ORDER BY created_at DESC, id DESC LIMIT 1
        """,
        session_id,
    )
    assert row is not None
    import msgpack

    payload = msgpack.unpackb(row["payload_msgpack"], raw=False)
    assert payload["content"] == INTERRUPTION_MARKER_TEXT
    assert payload["recovery"] == "restart"
    assert payload["turn_id"] == "abc123def456"
    approval_status = await database.fetchval(
        "SELECT status FROM permission_approvals WHERE request_id = 'req-restart'"
    )
    assert approval_status == "cancelled"
    steering = await database.fetchval(
        "SELECT body FROM session_steering WHERE session_id = $1", session_id
    )
    assert steering == "then run the linter"
    worker = await database.fetchrow(
        "SELECT status, response FROM agent_messages WHERE id = $1", message_id
    )
    assert worker["status"] == "interrupted"
    assert "gateway restart" in worker["response"]

    # Idempotent: a second sweep does not duplicate the marker or reopen state.
    second = await reconcile_restart_state()
    assert second["counts"]["sessions"] == 0
    assert second["counts"]["markersWritten"] == 0
    marker_count = await database.fetchval(
        """
        SELECT count(*) FROM context_chunks
        WHERE session_id = $1 AND chunk_type = 'assistant_message'
        """,
        session_id,
    )
    assert marker_count == 1


@pytest.mark.asyncio
async def test_expired_legacy_claim_recovers_and_live_claims_are_untouched(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _patch_database(monkeypatch, database)
    expired = await _new_session(database, title="expired")
    await _claim(
        database,
        expired,
        owner=_turn_owner("legacy000001", "old"),
        instance=None,
        expires="now() - interval '1 minute'",
    )
    from machina.core.context import context_manager

    await context_manager.add_chunk(expired, "harness", "user_message", {"content": "resume me"})

    live_local = await _new_session(database, title="live local")
    await instances.ensure_registered(database)
    await _claim(
        database,
        live_local,
        owner=_turn_owner("live00000001", "live"),
        instance=instances.INSTANCE_ID,
        expires="now() + interval '1 hour'",
    )

    live_remote = await _new_session(database, title="live remote")
    await database.execute(
        """
        INSERT INTO runtime_instances (instance_id, kind, pid, host, start_marker, heartbeat_at)
        VALUES ('remote-live', 'process', 123, 'other-host', 'x', now())
        """
    )
    await _claim(
        database,
        live_remote,
        owner=_turn_owner("remote000001", "live"),
        instance="remote-live",
        expires="now() + interval '1 hour'",
    )

    stale_remote = await _new_session(database, title="stale remote")
    await database.execute(
        """
        INSERT INTO runtime_instances (instance_id, kind, pid, host, start_marker, heartbeat_at)
        VALUES ('remote-dead', 'process', 456, 'other-host', 'x', now() - interval '10 minutes')
        """
    )
    await _claim(
        database,
        stale_remote,
        owner=_turn_owner("remote000002", "dead"),
        instance="remote-dead",
        expires="now() + interval '1 hour'",
    )

    report = await reconcile_restart_state()
    recovered_ids = {item["sessionId"] for item in report["sessions"]}
    assert str(expired) in recovered_ids
    assert str(stale_remote) in recovered_ids
    assert str(live_local) not in recovered_ids
    assert str(live_remote) not in recovered_ids

    assert await database.fetchval("SELECT claim_owner FROM sessions WHERE id=$1", expired) is None
    marker = await database.fetchval(
        "SELECT count(*) FROM context_chunks WHERE session_id=$1 AND chunk_type='assistant_message'",
        expired,
    )
    assert marker == 1
    # Live claims stay owned with no interruption marker.
    assert (
        await database.fetchval("SELECT claim_owner FROM sessions WHERE id=$1", live_local)
        is not None
    )
    assert (
        await database.fetchval("SELECT claim_owner FROM sessions WHERE id=$1", live_remote)
        is not None
    )
    assert await recover_stale_session_claim(live_local) is None
    marker = await database.fetchval(
        "SELECT count(*) FROM context_chunks WHERE session_id=$1 AND chunk_type='assistant_message'",
        live_local,
    )
    assert marker == 0


@pytest.mark.asyncio
async def test_prompt_submit_reclaims_dead_claim_and_accepts_continue(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _patch_database(monkeypatch, database)
    session_id = await _new_session(database, title="continue chat")
    from machina.core.context import context_manager

    await context_manager.add_chunk(
        session_id, "harness", "user_message", {"content": "implement the parser"}
    )
    await _dead_instance(database, "dead-claim-owner")
    await _claim(
        database,
        session_id,
        owner=_turn_owner("interrupted1", "dead"),
        instance="dead-claim-owner",
    )
    gateway = Gateway(
        lambda _frame: None,
        owns_db=False,
        runtime=RuntimeServices(),
        inherit_env_token=False,
    )
    gateway.db_ready = True
    gateway._run_turn_with_timeout = AsyncMock()
    key = str(session_id)
    try:
        accepted = await gateway._prompt_submit({"sessionId": str(session_id), "text": "continue"})
        assert accepted["turnId"]
        token = gateway._turn_tokens[key]
        assert token.startswith(f"turn:{accepted['turnId']}:")
        current = await database.fetchrow(
            "SELECT claim_owner, claim_instance FROM sessions WHERE id=$1", session_id
        )
        assert current["claim_owner"] == token
        assert current["claim_instance"] == instances.INSTANCE_ID
        history = await context_manager.get_transcript_chunks(session_id, include_embedding=False)
        from machina.core.transcript import TranscriptProjector

        roles = [TranscriptProjector().chunk(chunk) for chunk in reversed(history)]
        assert any(turn is not None and "interrupted" in turn.content for turn in roles)
        task = gateway._turns.get(key)
        if task is not None:
            await task
        from machina.core.turns import end_turn

        await end_turn(session_id, token)
        gateway._turn_tokens.pop(key, None)
    finally:
        await gateway.close(timeout=0.2)


# ─── live reload (config/skills/connectors/plugins) ─────────────────────────


def test_config_reload_file_updates_live_singleton_without_leaking_values(monkeypatch, tmp_path):
    home = tmp_path / "state"
    monkeypatch.setenv("MACHINA_HOME", str(home))
    monkeypatch.setenv("MACHINA_ENV_FILE", str(tmp_path / "empty.env"))
    monkeypatch.setattr("machina.core.config._config", None)
    config_path = home / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("theme: dracula\ntemperature: 0.25\n", encoding="utf-8")
    live = get_config()
    assert live.get("theme") == "dracula"
    assert live.get("temperature") == 0.25

    config_path.write_text("theme: monokai\ntemperature: 0.25\n", encoding="utf-8")
    result = reload_config_file()
    assert result["changed"] == ["theme"]
    assert live.get("theme") == "monokai"

    config_path.write_text("temperature: 0.25\n", encoding="utf-8")
    result = reload_config_file()
    assert "theme" in result["changed"]
    assert live.get("theme") == DEFAULTS["theme"]
    # No value material leaves the reload report.
    assert all(isinstance(item, str) for item in result["changed"])


@pytest.mark.asyncio
async def test_runtime_reload_refreshes_environment_config_skills_connectors_and_plugins(
    monkeypatch, tmp_path
):
    home = tmp_path / "state"
    env_file = tmp_path / "runtime.env"
    env_file.write_text("MACHINA_THEME=dracula\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_HOME", str(home))
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.delenv("MACHINA_THEME", raising=False)
    monkeypatch.setattr("machina.core.config._config", None)
    config_path = home / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("theme: codex\n", encoding="utf-8")
    get_config()
    config_path.write_text("theme: monokai\n", encoding="utf-8")

    fake_skill_registry = SimpleNamespace()
    skills = []
    calls = []

    def list_skills():
        return list(skills)

    def load_all(*, refresh=False):
        calls.append(("skills", refresh))
        if refresh and not any(skill.name == "new-skill" for skill in skills):
            skills.append(SimpleNamespace(name="new-skill"))

    fake_skill_registry.list_skills = list_skills
    fake_skill_registry.load_all = load_all
    monkeypatch.setattr("machina.skills.registry.skill_registry", fake_skill_registry)
    section_clears = []
    monkeypatch.setattr(
        "machina.skills.sections.clear_section_cache", lambda: section_clears.append(True)
    )

    connector_results = {}

    async def auto_connect():
        calls.append(("connectors", True))
        connector_results["demo"] = "connected"
        return {"demo": "connected"}

    service = SimpleNamespace(auto_connect_authorized=auto_connect)
    monkeypatch.setattr("machina.plugins.loader.load_plugins", lambda: ["plugin-a"])
    host = SimpleNamespace(activate_hooks=AsyncMock(return_value=("plugin-a",)))
    monkeypatch.setattr("machina.platform.plugin_runtime.plugin_host", host)

    runtime = RuntimeServices()
    monkeypatch.setattr(runtime, "get_connector_service", lambda: service)

    async def fake_refresh():
        return {"capabilities": [{"name": "database", "state": "available"}]}

    monkeypatch.setattr(runtime, "refresh", fake_refresh)

    report = await runtime.reload()
    assert report["environment"]["reloaded"] is True
    assert "theme" in report["config"]["changed"]
    assert report["skills"] == {"count": 1, "added": ["new-skill"], "removed": []}
    assert report["connectors"]["reconnect"] == {"demo": "connected"}
    assert report["plugins"]["loaded"] == ["plugin-a"]
    assert report["plugins"]["hooks"] == ["plugin-a"]
    assert report["runtime"]["capabilities"][0]["state"] == "available"
    assert ("skills", True) in calls
    assert section_clears


@pytest.mark.asyncio
async def test_runtime_reload_rpc_is_local_only_and_syncs_route(monkeypatch):
    gateway = SimpleNamespace(
        _local_only=False,
        runtime=SimpleNamespace(reload=AsyncMock(return_value={"config": {"changed": []}})),
    )
    with pytest.raises(RpcError) as error:
        await runtime_reload(gateway, {})
    assert error.value.code == UNAUTHORIZED

    monkeypatch.delenv("MACHINA_MODEL", raising=False)
    monkeypatch.delenv("MACHINA_PROVIDER", raising=False)
    monkeypatch.setattr(config, "model", "reloaded-model")
    monkeypatch.setattr(config, "provider", "openai")
    gateway = SimpleNamespace(
        _local_only=True,
        runtime=SimpleNamespace(
            reload=AsyncMock(
                return_value={
                    "config": {"changed": ["model", "provider"]},
                    "skills": {"count": 0, "added": [], "removed": []},
                }
            )
        ),
        model="old",
        provider="openrouter",
        reload_generation=0,
    )
    report = await runtime_reload(gateway, {})
    assert report["generation"] == 1
    assert gateway.model == "reloaded-model"
    assert gateway.provider == "openai"


# ─── model/RPC restart requests and loop guard ──────────────────────────────


@pytest.mark.asyncio
async def test_restart_request_cooldown_and_rate_limit(disposable_postgres, monkeypatch):
    database = disposable_postgres
    _patch_database(monkeypatch, database)
    first = await request_runtime_restart(reason="plugin loader changed", turn_id="t1")
    assert first["status"] == "pending"
    assert first["reason"] == "plugin loader changed"
    with pytest.raises(RestartRequestError, match="cooldown"):
        await request_runtime_restart(reason="again")
    # Backdate outside the cooldown but inside the hourly window.
    await database.execute(
        "UPDATE runtime_restart_requests SET created_at = now() - interval '5 minutes'"
    )
    second = await request_runtime_restart(reason="second")
    assert second["requestId"] != first["requestId"]
    await database.execute(
        "UPDATE runtime_restart_requests SET created_at = now() - interval '5 minutes'"
    )
    await request_runtime_restart(reason="third")
    await database.execute(
        "UPDATE runtime_restart_requests SET created_at = now() - interval '5 minutes'"
    )
    with pytest.raises(RestartRequestError, match="limit"):
        await request_runtime_restart(reason="fourth")


@pytest.mark.asyncio
async def test_restart_runtime_tool_is_approval_gated_and_requests_ui_restart(
    disposable_postgres, monkeypatch
):

    import machina.tools  # noqa: F401 - loads built-in tool modules
    from machina.permissions.policy import ActionRequest, decide, normalize_request
    from machina.permissions.tools import action_for_tool
    from machina.resident.runtime import turn_gateway
    from machina.tools.agents import current_session_id
    from machina.tools.base import registry

    database = disposable_postgres
    _patch_database(monkeypatch, database)
    tool = registry.get_tool("restart_runtime")
    assert tool is not None
    assert tool.effects == ("exec",)
    spec = action_for_tool("restart_runtime", {"reason": "new native component"})
    assert spec["operation"] == "tool.restart_runtime"
    assert "mutating-tool" in spec["capabilities"]
    request = normalize_request(
        ActionRequest(
            request_id="req-restart-tool",
            session_id="s1",
            agent_id="harness",
            mode="ask",
            backend="host",
            workspace_root="/tmp/ws",
            cwd="/tmp/ws",
            operation=spec["operation"],
            tool="restart_runtime",
            targets=[],
            capabilities=list(spec["capabilities"]),
        )
    )
    assert decide(request, []).verdict == "pending"

    session_id = await _new_session(database, title="tool restart")
    frames: list[dict] = []
    gateway = Gateway(
        frames.append,
        owns_db=False,
        runtime=RuntimeServices(),
        inherit_env_token=False,
    )
    gateway.db_ready = True
    gateway._turns[str(session_id)] = SimpleNamespace(done=lambda: False)
    gateway_token = turn_gateway.set(gateway)
    session_token = current_session_id.set(session_id)
    try:
        result = json.loads(
            await registry.execute("restart_runtime", reason="new native component")
        )
        assert result["requested"] is True
        assert result["reason"] == "new native component"
        assert result["cooldownSeconds"] == 120
        events = [
            frame["params"]
            for frame in frames
            if frame.get("params", {}).get("type") == "runtime.restart.requested"
        ]
        assert len(events) == 1
        assert events[0]["reason"] == "new native component"
        assert events[0]["requestId"] == result["requestId"]

        from machina.core.exceptions import ToolError

        with pytest.raises(ToolError, match="cooldown"):
            await registry.execute("restart_runtime", reason="loop attempt")
        # Cooldown guard can be bypassed only for a genuinely new request later;
        # a delegated child turn on the same gateway is always refused.
        await database.execute(
            "UPDATE runtime_restart_requests SET created_at = now() - interval '5 minutes'"
        )
        gateway_token_reset = turn_gateway.set(gateway)
        child = await _new_session(database, parent=session_id, title="worker")
        session_token_reset = current_session_id.set(child)
        try:
            with pytest.raises(ToolError, match="top-level interactive turn"):
                await registry.execute("restart_runtime", reason="child request")
        finally:
            current_session_id.reset(session_token_reset)
            turn_gateway.reset(gateway_token_reset)
        # Non-local (HTTP embedded) gateway cannot request an in-terminal restart.
        gateway._local_only = False
        with pytest.raises(ToolError, match="interactive terminal gateway"):
            await registry.execute("restart_runtime", reason="http request")
    finally:
        current_session_id.reset(session_token)
        turn_gateway.reset(gateway_token)
        gateway._turns.clear()
        await gateway.close(timeout=0.2)

    # Outside a gateway turn the tool fails closed.
    with pytest.raises(Exception, match="interactive terminal gateway"):
        await registry.execute("restart_runtime", reason="headless")


@pytest.mark.asyncio
async def test_gateway_runtime_restart_rpc_emits_event_and_is_local_only(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _patch_database(monkeypatch, database)
    frames: list[dict] = []
    gateway = Gateway(
        frames.append,
        owns_db=False,
        runtime=RuntimeServices(),
        inherit_env_token=False,
    )
    gateway.db_ready = True
    try:
        result = await gateway.call("runtime.restart", {"reason": "rpc request"})
        assert result["status"] == "pending"
        event = next(
            frame["params"]
            for frame in frames
            if frame.get("params", {}).get("type") == "runtime.restart.requested"
        )
        assert event["reason"] == "rpc request"
        assert event["requestId"] == result["requestId"]
        with pytest.raises(RpcError) as error:
            await gateway.call("runtime.restart", {"reason": "loop"})
        assert error.value.code == OPERATION_FAILED
        http_gateway = Gateway(
            lambda _frame: None,
            owns_db=False,
            runtime=RuntimeServices(),
            inherit_env_token=False,
            local_only=False,
        )
        with pytest.raises(RpcError) as error:
            await http_gateway.call("runtime.restart", {"reason": "remote"})
        assert error.value.code == UNAUTHORIZED
        await http_gateway.close(timeout=0.1)
    finally:
        await gateway.close(timeout=0.2)
