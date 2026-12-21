"""Durable capture, assembly, crash/concurrency, RPC, and MCP tests for Work Receipts."""

from __future__ import annotations

import asyncio
import json
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina.receipts import assembler, capture, service, store
from machina.receipts.canonical import (
    sha256_text,
)
from machina.receipts.rules import compute_diff_hash, compute_manifest_hash, disclosure_flags
from machina.receipts.schema import validate_receipt
from machina.receipts.signing import unsigned_receipt_hash
from machina.receipts.verify import verify_bundle
from machina.workspace import snapshots

pytestmark = pytest.mark.asyncio


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": str(repo.parent),
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        },
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[:300])
    return result.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "receipts@example.test")
    _git(repo, "config", "user.name", "Receipts")
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


async def _bind_db(monkeypatch, database, tmp_path: Path, repo: Path):
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(assembler, "db", database)
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MACHINA_WORKSPACE_ROOT", str(repo))
    monkeypatch.setenv("MACHINA_SNAPSHOTS_ENABLED", "1")

    async def _workspace(_session_id: str):
        return repo, {"mode": "ask"}

    monkeypatch.setattr(capture, "_resolve_workspace", _workspace)


async def _seed_session(database, *, execution_mode: str = "ask") -> uuid.UUID:
    sid = uuid.uuid4()
    await database.execute(
        "INSERT INTO sessions (id, title, agent_id, model, provider, execution_mode, status) "
        "VALUES ($1, 'receipts test', 'harness', 'test-model', 'testprovider', $2, 'active')",
        sid,
        execution_mode,
    )
    return sid


async def _emit_action(
    sid: uuid.UUID,
    turn_id: str,
    *,
    request_id: str = "req-1",
    approval_id: str = "",
    digest: str = "",
    argv: list[str] | None = None,
    workspace: Path,
    tool: str = "terminal",
    command: str = "pytest -q",
    exit_code: int = 0,
    result_text: str = "1 passed",
    artifact_handle: str = "",
) -> None:
    argv = argv or ["pytest", "-q"]
    req = SimpleNamespace(
        session_id=str(sid),
        turn_id=turn_id,
        request_id=request_id,
        approval_id=approval_id,
        workspace_root=str(workspace),
        tool=tool,
        operation="process.exec",
        mode="ask",
        backend="host",
        argv=argv,
        shell_payload="",
        cwd=".",
        targets=[],
        capabilities=[],
        network=[],
        timeout=60,
        digest=digest,
        content_digest="",
    )
    await capture.capture_broker_action(req, reason="test direct")
    from machina.permissions.broker import approval_turn

    with approval_turn(turn_id):
        await capture.capture_tool_result(
            {
                "name": tool,
                "args": {"command": command, "workdir": "."},
                "result": result_text,
                "_exit_code": exit_code,
                "elapsed_ms": 120,
                "_request_id": request_id,
                "_approval_id": approval_id,
                "call_id": f"call-{request_id}",
                "_failed": exit_code != 0,
                **({"_artifact_handle": artifact_handle} if artifact_handle else {}),
            },
            sid,
        )


async def _insert_usage(
    database, sid: uuid.UUID, *, cost: float | None = 0.01, basis: str = "provider"
) -> None:
    await database.execute(
        """
        INSERT INTO llm_usage
            (session_id, agent_id, provider, model, requested_model, purpose, status,
             reserved_tokens, accounted_tokens, prompt_tokens, completion_tokens,
             cache_read_tokens, cache_write_tokens, usage_basis, cost_usd, price_version, accepted)
        VALUES ($1, 'harness', 'testprovider', 'test-model', 'test-model', 'agent', 'complete',
                100, 100, 80, 20, 0, 0, $2, $3, 'v1', true)
        """,
        sid,
        basis,
        cost,
    )


async def _insert_artifact(database, sid: uuid.UUID, content: str = "1 passed") -> uuid.UUID:
    row = await database.fetchrow(
        """
        INSERT INTO tool_artifacts
            (session_id, agent_id, kind, summary, content, content_bytes, token_estimate, complete)
        VALUES ($1, 'harness', 'terminal_output', 'test output', $2, $3, 2, true)
        RETURNING id
        """,
        sid,
        content,
        len(content.encode()),
    )
    return row["id"]


async def _insert_approval(
    database,
    sid: uuid.UUID,
    turn_id: str,
    workspace: Path,
    *,
    request_id: str = "req-1",
    digest: str,
    status: str = "completed",
    resolved_at: datetime,
    expires_at: datetime,
    argv: list[str] | None = None,
) -> None:
    argv = argv or ["pytest", "-q"]
    proposal = {
        "version": 2,
        "workspace_root": str(workspace),
        "operation": "process.exec",
        "tool": "terminal",
        "argv": argv,
        "shell": "",
        "cwd": str(workspace),
        "backend": "host",
        "mode": "ask",
        "targets": [],
        "capabilities": [],
        "network": [],
        "opaque_network": False,
        "timeout": 60,
        "content_digest": "",
        "content_length": 0,
        "digest": digest,
    }
    await database.execute(
        """
        INSERT INTO permission_approvals
            (request_id, session_id, turn_id, agent_id, principal, operation, target, digest,
             status, consumed, resolved_at, expires_at, proposal, display)
        VALUES ($1, $2, $3, 'harness', 'tui', 'process.exec', 'pytest -q', $4, $5, true,
                $6, $7, $8::jsonb, 'test display')
        """,
        request_id,
        sid,
        turn_id,
        digest,
        status,
        resolved_at,
        expires_at,
        json.dumps(proposal),
    )


async def test_capture_finalize_and_verify_end_to_end(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    repo, base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)
    opened = await capture.begin_turn_capture(
        sid, "turn-1", text="Fix the value; token \x73k-supersecret1234567890", workspace=repo
    )
    assert opened is not None and opened["status"] == "open"
    assert opened["base_commit"] == base
    # Redaction/minimization: raw prompt is not stored; excerpt is redacted.
    assert "sk-supersecret" not in (opened.get("prompt_excerpt") or "")
    assert "sk-supersecret" not in json.dumps(opened)

    # Workspace change through the per-turn snapshot store.
    snap = snapshots.begin_turn(
        session_id=str(sid), workspace=repo, prompt="Fix the value", turn_id="turn-1"
    )
    snapshots.record_before_write(repo / "app.py")
    (repo / "app.py").write_text("value = 2\n", encoding="utf-8")
    snapshots.end_turn(snap)

    artifact_id = await _insert_artifact(database, sid)
    await _insert_usage(database, sid)
    digest = sha256_text("approval-digest-1")
    await _insert_approval(
        database,
        sid,
        "turn-1",
        repo,
        request_id="req-1",
        digest=digest,
        resolved_at=datetime.now(UTC) - timedelta(seconds=5),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    await _emit_action(
        sid,
        "turn-1",
        request_id="req-1",
        approval_id="req-1",
        digest=digest,
        workspace=repo,
        artifact_handle=str(artifact_id),
    )
    await database.execute(
        "INSERT INTO turn_receipt_events (session_id, turn_id, event_key, kind, payload) "
        "VALUES ($1, 'turn-1', 'context:projection', 'context', $2::jsonb)",
        sid,
        json.dumps(
            {
                "mode": "wired",
                "projected": True,
                "budget": 8000,
                "protected": 2,
                "omitted": 1,
                "omission_disclosed": True,
                "omissions": [{"unit_id": "old-1", "reason": "budget"}],
            }
        ),
    )
    finalized = await capture.finalize_turn_capture(
        sid, "turn-1", final=SimpleNamespace(outcome="completed"), boundary="tests.receipts"
    )
    assert finalized is not None and finalized["status"] == "final"
    receipt = finalized["receipt"]
    assert validate_receipt(receipt) == []
    assert receipt["receipt_version"] == "work-receipt-v0.1"
    assert receipt["provenance_level"] == "runtime_bound"
    assert receipt["task"]["session_id"] == str(sid)
    assert receipt["task"]["turn_id"] == "turn-1"
    assert receipt["workspace"]["base_commit"] == base
    files = receipt["workspace"]["files"]
    assert [item["path"] for item in files] == ["app.py"]
    assert files[0]["before_sha256"] == sha256_text("value = 1\n")
    assert files[0]["after_sha256"] == sha256_text("value = 2\n")
    assert receipt["workspace"]["manifest_hash"] == compute_manifest_hash(files)
    assert receipt["workspace"]["diff_hash"] == compute_diff_hash(base, files)
    assert receipt["workspace"]["snapshot"]["snapshot_id"] == snap.snapshot_id
    # Usage/context/approval/action/check assembly.
    assert receipt["usage"]["requests"] == 1
    assert receipt["usage"]["usage_basis"] == "provider"
    assert receipt["usage"]["cost"]["known"] is True
    assert receipt["usage"]["cost"]["usd"] == pytest.approx(0.01)
    assert receipt["context"]["routes"][0]["provider"] == "testprovider"
    assert receipt["context"]["projection"]["omitted"] == 1
    assert receipt["context"]["projection"]["omission_disclosed"] is True
    assert receipt["context"]["artifacts_referenced"][0]["artifact_id"] == str(artifact_id)
    assert receipt["authority"]["approvals"][0]["approval_id"] == "req-1"
    assert receipt["authority"]["approvals"][0]["consumed"] is True
    assert len(receipt["actions"]) == 1
    action = receipt["actions"][0]
    assert action["tool"] == "terminal"
    assert action["approval_id"] == "req-1"
    assert action["approval_digest"] == digest
    assert action["status"] == "completed"
    assert action["exit_code"] == 0
    assert action["artifact"]["artifact_id"] == str(artifact_id)
    assert receipt["checks"] and receipt["checks"][0]["command"] == "pytest -q"
    assert receipt["checks"][0]["declared"] is True
    assert receipt["checks"][0]["result"] == "pass"
    # Disclosures consistency: omission disclosed -> not complete, but consistent.
    flags = disclosure_flags(receipt)
    assert flags["complete"] is False
    assert "omissions" in flags["flags"]
    assert receipt["disclosures"]["complete"] is False
    assert "omissions" in receipt["disclosures"]["flags"]
    assert len(receipt["limits_disclosed"]) >= 3
    assert all(isinstance(item, str) and item for item in receipt["limits_disclosed"])
    assert finalized["receipt_hash"] == unsigned_receipt_hash(receipt)
    # Prompt secret never reaches durable receipt rows.
    stored = await database.fetchval(
        "SELECT receipt::text FROM turn_receipts WHERE session_id = $1", sid
    )
    assert "sk-supersecret" not in stored
    # Export + verify end-to-end (local key under isolated MACHINA_HOME 0600).
    export = await service.export_turn_receipt(
        session_id=str(sid), turn_id="turn-1", out_dir=tmp_path / "bundle"
    )
    key_path = Path(export["outDir"])  # bundle exists
    assert (key_path / "receipt.json").is_file()
    assert (key_path / "receipt.html").is_file()
    assert (key_path / "attestations" / "cyclonedx-abom.json").is_file()
    key_file = tmp_path / "home" / "keys" / "receipt_ed25519.key"
    assert key_file.is_file() and (key_file.stat().st_mode & 0o777) == 0o600
    policy = {
        "name": "e2e-policy",
        "required_checks": ["pytest -q"],
        "allowed_provenance": ["runtime_bound"],
        "test_edit_policy": "forbid",
        "allowed_models": ["testprovider/*"],
        "allowed_routes": ["agent"],
        "max_unsandboxed_actions": 1,
    }
    result = verify_bundle(tmp_path / "bundle", policy=policy, repo=repo)
    assert result["status"] == "review", [row for row in result["rows"] if row["status"] != "pass"]
    assert not [row for row in result["rows"] if row["status"] == "fail"]
    # Completeness disclosure row warns (omission disclosed), not hidden, and closed action evidence passes.
    assert any(
        row["id"] == "disclosures.completeness" and row["status"] == "warn"
        for row in result["rows"]
    )
    assert any(
        row["id"] == "authority.approvals" and row["status"] == "pass" for row in result["rows"]
    )
    assert any(
        row["id"] == "artifacts.binding" and row["status"] == "pass" for row in result["rows"]
    )
    assert any(
        row["id"] == "checks.final_diff" and row["status"] == "pass" for row in result["rows"]
    )
    assert any(
        row["id"] == "policy.required_checks" and row["status"] == "pass" for row in result["rows"]
    )


async def test_missing_optional_rows_and_crash_recovery(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    repo, base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)
    # Crash before any usage/snapshot/check rows exist.
    opened = await capture.begin_turn_capture(sid, "crash-1", text="crash test", workspace=repo)
    assert opened is not None
    # Simulate process crash: no finalize at turn close; explicit export reconstructs.
    export = await service.export_turn_receipt(
        session_id=str(sid), turn_id="crash-1", out_dir=tmp_path / "crash-bundle"
    )
    receipt = export["receipt"]
    assert validate_receipt(receipt) == []
    assert receipt["provenance"]["finalization"] == "reconstructed"
    assert any("reconstructed" in item.lower() for item in receipt["limits_disclosed"])
    assert receipt["usage"]["usage_basis"] == "missing"
    assert receipt["usage"]["cost"]["known"] is False
    assert receipt["disclosures"]["complete"] is False
    assert "unknown_cost" in receipt["disclosures"]["flags"]
    assert receipt["checks"] == []
    assert receipt["actions"] == []
    assert receipt["workspace"]["base_commit"] == base
    assert receipt["workspace"]["files"] == []
    # A turn that never opened a capture row still finalizes deterministically.
    late = await capture.finalize_turn_capture(
        sid,
        "never-begun",
        final=SimpleNamespace(outcome="completed"),
        boundary="tests",
        reconstructed=True,
    )
    assert late is not None and late["status"] == "final"
    assert late["receipt"]["provenance"]["finalization"] == "reconstructed"
    assert late["receipt"]["task"]["outcome"] == "completed"
    # Verify does not crash on missing checks and reports them as warnings/review.
    result = verify_bundle(tmp_path / "crash-bundle", repo=repo)
    assert result["status"] == "review"
    assert any(
        row["id"] == "checks.final_diff" and row["status"] == "warn" for row in result["rows"]
    )
    assert any(
        row["id"] == "disclosures.completeness" and row["status"] == "warn"
        for row in result["rows"]
    )
    assert not [row for row in result["rows"] if row["status"] == "fail"]


async def test_concurrent_finalize_and_parallel_turns_are_idempotent(
    disposable_postgres, monkeypatch, tmp_path
):
    database = disposable_postgres
    repo, _base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)
    other_sid = await _seed_session(database)
    await capture.begin_turn_capture(sid, "turn-a", text="first", workspace=repo)
    await capture.begin_turn_capture(sid, "turn-b", text="second", workspace=repo)
    await capture.begin_turn_capture(other_sid, "turn-x", text="other", workspace=repo)
    await _insert_usage(database, sid)
    await _insert_usage(database, other_sid)
    results = await asyncio.gather(
        capture.finalize_turn_capture(sid, "turn-a", final=SimpleNamespace(outcome="completed")),
        capture.finalize_turn_capture(sid, "turn-a", final=SimpleNamespace(outcome="completed")),
        capture.finalize_turn_capture(sid, "turn-b", final=SimpleNamespace(outcome="completed")),
        capture.finalize_turn_capture(
            other_sid, "turn-x", final=SimpleNamespace(outcome="completed")
        ),
        return_exceptions=True,
    )
    assert all(not isinstance(item, BaseException) for item in results), results
    a1, a2, b, x = results
    assert a1 is not None and a2 is not None
    assert a1["receipt_hash"] == a2["receipt_hash"]
    assert a1["receipt"]["receipt_id"] != b["receipt"]["receipt_id"]
    assert x["receipt"]["task"]["session_id"] == str(other_sid)
    # Deterministic receipt ids per (session, turn).
    assert a1["receipt"]["receipt_id"] == a2["receipt"]["receipt_id"]
    assert b["receipt"]["receipt_id"] != a1["receipt"]["receipt_id"]
    rows = await database.fetch(
        "SELECT turn_id, status, receipt_hash FROM turn_receipts WHERE session_id = $1 ORDER BY turn_id",
        sid,
    )
    assert [(row["turn_id"], row["status"]) for row in rows] == [
        ("turn-a", "final"),
        ("turn-b", "final"),
    ]
    # Concurrent exports of different turns use separate bundle paths.
    e1 = await service.export_turn_receipt(
        session_id=str(sid), turn_id="turn-a", out_dir=tmp_path / "a"
    )
    e2 = await service.export_turn_receipt(
        session_id=str(sid), turn_id="turn-b", out_dir=tmp_path / "b"
    )
    assert e1["receiptId"] != e2["receiptId"]
    listed = await service.receipt_status(session_id=str(sid))
    assert listed["count"] == 2
    assert {row["turnId"] for row in listed["receipts"]} == {"turn-a", "turn-b"}
    latest = await service.receipt_status(session_id=str(sid), turn_id="turn-a")
    assert latest["receipts"][0]["turnId"] == "turn-a"
    # A second finalize after completion returns the stored row unchanged.
    again = await capture.finalize_turn_capture(
        sid, "turn-a", final=SimpleNamespace(outcome="failed")
    )
    assert again["receipt_hash"] == a1["receipt_hash"]
    assert again["receipt"]["task"]["outcome"] == "completed"


async def test_gateway_receipt_rpcs(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    repo, base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)
    await capture.begin_turn_capture(sid, "rpc-turn", text="rpc test", workspace=repo)
    await _insert_usage(database, sid)
    # Create a snapshot bound to the turn so snapshotId resolution works.
    snap = snapshots.begin_turn(
        session_id=str(sid), workspace=repo, prompt="rpc test", turn_id="rpc-turn"
    )
    snapshots.record_before_write(repo / "app.py")
    (repo / "app.py").write_text("value = 4\n", encoding="utf-8")
    snapshots.end_turn(snap)
    await capture.finalize_turn_capture(sid, "rpc-turn", final=SimpleNamespace(outcome="completed"))

    from machina.gateway.errors import RpcError
    from machina.gateway.features import receipts as rpc

    class FakeGateway:
        _local_only = True
        db_ready = True

        def require_db(self):
            return None

        async def get_session(self, params):
            return SimpleNamespace(id=sid, state={})

    gw = FakeGateway()
    got = await rpc.receipt_get(gw, {"sessionId": str(sid), "snapshotId": snap.snapshot_id})
    assert got["available"] is True
    assert got["summary"]["receiptId"] == got["receipt"]["receipt_id"]
    assert got["summary"]["filesCount"] == 1
    missing = await rpc.receipt_get(gw, {"sessionId": str(sid), "turnId": "unknown-turn"})
    assert missing["available"] is False and missing["status"] == "missing"
    exported = await rpc.receipt_export(
        gw,
        {
            "sessionId": str(sid),
            "snapshotId": snap.snapshot_id,
            "outDir": str(tmp_path / "rpc-bundle"),
        },
    )
    assert Path(exported["outDir"], "receipt.json").is_file()
    assert exported["signatureLabels"][0]["label"] == "unsigned-local"
    verified = await rpc.receipt_verify(
        gw,
        {
            "sessionId": str(sid),
            "snapshotId": snap.snapshot_id,
            "bundlePath": exported["outDir"],
            "repo": str(repo),
        },
    )
    assert verified["status"] in ("pass", "review")
    assert not [row for row in verified["rows"] if row["status"] == "fail"]
    # Non-local transport is refused for export and verify.
    gw._local_only = False
    with pytest.raises(RpcError):
        await rpc.receipt_export(gw, {"sessionId": str(sid), "turnId": "rpc-turn"})
    with pytest.raises(RpcError):
        await rpc.receipt_verify(gw, {"bundlePath": exported["outDir"]})


async def test_mcp_receipt_tools(disposable_postgres, monkeypatch, tmp_path):
    database = disposable_postgres
    repo, base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)
    await capture.begin_turn_capture(sid, "mcp-turn", text="mcp receipt", workspace=repo)
    await capture.finalize_turn_capture(sid, "mcp-turn", final=SimpleNamespace(outcome="completed"))
    from machina.mcp_server import build_server, receipt_emit, receipt_status, receipt_verify

    server = build_server()
    tools = None
    # MCPServer exposes its registered tools via the tool manager/internal map;
    # tolerate either implementation shape across MCP SDK versions.
    for attr in ("_tool_manager", "_tools"):
        candidate = getattr(server, attr, None)
        if candidate is not None:
            try:
                tools = set(candidate._tools) if hasattr(candidate, "_tools") else set(candidate)
            except Exception:
                tools = None
            if tools:
                break
    if tools:
        assert {"receipt_status", "receipt_verify", "receipt_emit"} <= tools
    # Monkeypatch DB access for tools: the MCP helpers use _db_section which
    # reads the connection singleton; bind it to the disposable database before
    # the first tool call (otherwise this depends on ambient DB state).
    from contextlib import asynccontextmanager

    import machina.mcp_server as mcp_mod

    @asynccontextmanager
    async def _db_section():
        yield database

    monkeypatch.setattr(mcp_mod, "_db_section", _db_section)
    status_payload = json.loads(await receipt_status(session_id=str(sid)))
    assert status_payload["count"] == 1
    assert status_payload["receipts"][0]["turnId"] == "mcp-turn"
    invalid = json.loads(await receipt_emit(session_id="not-a-uuid"))
    assert invalid["status"] == "invalid_request"
    emitted = json.loads(await receipt_emit(session_id=str(sid), turn_id="mcp-turn"))
    assert emitted["status"] == "emitted"
    assert Path(emitted["out_dir"], "receipt.json").is_file()
    verified = json.loads(await receipt_verify(emitted["out_dir"], repo=str(repo)))
    assert verified["status"] in ("pass", "review")
    assert verified["receipt_id"]
    missing = json.loads(await receipt_verify(str(tmp_path / "missing-bundle"), repo=str(repo)))
    assert missing["status"] == "fail"


async def test_turn_lifecycle_hooks_capture_and_finalize_receipt(
    disposable_postgres, monkeypatch, tmp_path
):
    """The shared turn lifecycle opens capture before streaming and finalizes at close."""
    from machina.core.turn_engine import TurnClose, TurnEvent
    from machina.core.turn_lifecycle import TurnLifecycle

    database = disposable_postgres
    repo, base = _repo(tmp_path)
    await _bind_db(monkeypatch, database, tmp_path, repo)
    sid = await _seed_session(database)

    class StubEngine:
        def __init__(self):
            self.spec = SimpleNamespace(text="Lifecycle hook prompt", text_len=21)
            self.final = SimpleNamespace(outcome="completed")

        async def stream(self):
            yield TurnEvent(kind="delta", payload={"text": "done"})

        async def run(self, prompt=None):
            return self.final

        async def close(self, **kwargs):
            return TurnClose(cancelled=bool(kwargs.get("cancelled")), final=self.final)

        def start_renewal(self, **kwargs):
            return None

    lifecycle = TurnLifecycle(
        session_id=sid,
        turn_id="lifecycle-turn",
        text="Lifecycle hook prompt",
        boundary="server._run_turn",
        engine=StubEngine(),
    )
    events = [event async for event in lifecycle.stream()]
    assert events and events[0].kind == "delta"
    close = await lifecycle.close()
    assert close.cancelled is False
    capture_row = await store.get_capture(sid, "lifecycle-turn")
    assert capture_row is not None
    assert capture_row["status"] == "final"
    receipt = capture_row["receipt"]
    assert receipt["producer"]["surface"] == "gateway"
    assert receipt["task"]["outcome"] == "completed"
    assert receipt["workspace"]["base_commit"] == base
    assert receipt["task"]["excerpt"] == "Lifecycle hook prompt"
    assert validate_receipt(receipt) == []
