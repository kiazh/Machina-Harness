"""The human decision and its reusable grant commit as one transaction."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest


def _request(session_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        request_id=f"req-{uuid.uuid4().hex}",
        session_id=session_id,
        turn_id="turn-1",
        agent_id="harness",
        operation="tool.exec",
        network=[],
        targets=["workspace"],
        digest="digest-atomic",
        argv=["echo", "hello"],
        backend="host",
        mode="ask",
        workspace_root="/workspace",
        content_preview="echo hello",
    )


@pytest.mark.asyncio
async def test_grant_failure_leaves_the_approval_pending(disposable_postgres, monkeypatch):
    from machina.permissions import store as permissions

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    req = _request(str(session))
    await permissions.create_approval(req, "operator")

    async def fail_grant(_conn, _raw):
        raise RuntimeError("grant write failed")

    with pytest.raises(RuntimeError, match="grant write failed"):
        await permissions.resolve_decision(
            req.request_id, "approved", "operator", authorize=fail_grant
        )

    row = await disposable_postgres.fetchrow(
        "SELECT status, consumed, expires_at FROM permission_approvals WHERE request_id = $1",
        req.request_id,
    )
    assert row["status"] == "pending"
    assert row["consumed"] is False
    assert row["expires_at"] is None


@pytest.mark.asyncio
async def test_decision_and_grant_commit_together(disposable_postgres, monkeypatch):
    from machina.permissions import store as permissions

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    req = _request(str(session))
    await permissions.create_approval(req, "operator")

    async def save_grant(conn, raw):
        await permissions.save_grant(
            {
                "session_id": str(raw["session_id"]),
                "agent_id": raw["agent_id"],
                "mode": "ask",
                "capability": permissions.grant_capability(raw),
                "scope_path": "workspace",
                "scope_type": "file",
                "grant_kind": "session",
                "digest": raw["digest"],
            },
            connection=conn,
        )

    resolved = await permissions.resolve_decision(
        req.request_id, "approved", "operator", authorize=save_grant
    )
    assert resolved is not None

    approval = await disposable_postgres.fetchrow(
        "SELECT status, expires_at FROM permission_approvals WHERE request_id = $1",
        req.request_id,
    )
    assert approval["status"] == "approved"
    assert approval["expires_at"] is not None
    grant = await disposable_postgres.fetchval(
        "SELECT count(*) FROM permission_grants WHERE session_id = $1 AND digest = $2",
        session,
        req.digest,
    )
    assert grant == 1


@pytest.mark.asyncio
async def test_memory_only_grant_never_splits_across_backends(disposable_postgres, monkeypatch):
    from machina.permissions import store as permissions

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    grant_id = str(uuid.uuid4())
    await permissions.save_grant(
        {
            "id": grant_id,
            "session_id": str(uuid.uuid4()),
            "agent_id": "harness",
            "mode": "ask",
            "capability": "file.read",
            "digest": "memory-only",
        },
        memory_only=True,
    )

    durable = await disposable_postgres.fetchval(
        "SELECT count(*) FROM permission_grants WHERE id = $1", uuid.UUID(grant_id)
    )
    assert durable == 0
    assert permissions._mem.grants[grant_id]["digest"] == "memory-only"
