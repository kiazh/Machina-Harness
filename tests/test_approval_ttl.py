"""Approved approvals are executable only for a short window.

An approval that is resolved but never claimed (headless resume after a
restart, a caller that dies before execution) must not authorize a destructive
action days later. The TTL starts at the human decision, not at card creation.
"""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace

import pytest


def _request(*, digest: str = "digest-1") -> SimpleNamespace:
    return SimpleNamespace(
        request_id=f"req-{uuid.uuid4().hex}",
        session_id=str(uuid.uuid4()),
        turn_id="turn-1",
        agent_id="harness",
        operation="tool.exec",
        network=[],
        targets=["workspace"],
        digest=digest,
        argv=["echo", "hello"],
        backend="host",
        mode="ask",
        workspace_root="/workspace",
        content_preview="echo hello",
    )


@pytest.mark.asyncio
async def test_memory_approval_expires_before_claim(monkeypatch):
    from machina.permissions import store as permissions

    async def no_db():
        return None

    monkeypatch.setattr(permissions, "_db", no_db)
    req = _request()
    await permissions.create_approval(req, "operator")
    assert await permissions.resolve_decision(req.request_id, "approved", "operator")

    card = await permissions.get_approval(req.request_id)
    assert card is not None
    assert card["expires_at"] > time.time()
    unclaimed = await permissions.find_approved_unclaimed(
        req.session_id, req.digest, agent_id=req.agent_id
    )
    assert unclaimed is not None

    async with permissions._mem.lock:
        permissions._mem.approvals[req.request_id]["expires_at"] = time.time() - 1

    assert (
        await permissions.find_approved_unclaimed(req.session_id, req.digest, agent_id=req.agent_id)
        is None
    )
    assert not await permissions.claim_execution(
        req.request_id,
        digest=req.digest,
        session_id=req.session_id,
        agent_id=req.agent_id,
    )


@pytest.mark.asyncio
async def test_denied_approval_has_no_execution_window(monkeypatch):
    from machina.permissions import store as permissions

    async def no_db():
        return None

    monkeypatch.setattr(permissions, "_db", no_db)
    req = _request()
    await permissions.create_approval(req, "operator")
    assert await permissions.resolve_decision(req.request_id, "denied", "operator")

    card = await permissions.get_approval(req.request_id)
    assert card is not None
    assert card["expires_at"] is None


@pytest.mark.asyncio
async def test_durable_approval_ttl_is_persisted_and_enforced(disposable_postgres, monkeypatch):
    from machina.permissions import store as permissions

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    req = _request()
    req.session_id = str(session)
    await permissions.create_approval(req, "operator")

    assert await permissions.resolve_decision(req.request_id, "approved", "operator")
    expires_at = await disposable_postgres.fetchval(
        "SELECT expires_at FROM permission_approvals WHERE request_id = $1",
        req.request_id,
    )
    assert expires_at is not None
    assert expires_at.timestamp() > time.time()

    resumed = await permissions.find_approved_unclaimed(
        str(session), req.digest, agent_id=req.agent_id
    )
    assert resumed is not None

    # Simulate a stale row that survived past its window.
    await disposable_postgres.execute(
        "UPDATE permission_approvals SET expires_at = now() - interval '1 second' "
        "WHERE request_id = $1",
        req.request_id,
    )
    assert (
        await permissions.find_approved_unclaimed(str(session), req.digest, agent_id=req.agent_id)
        is None
    )
    assert not await permissions.claim_execution(
        req.request_id,
        digest=req.digest,
        session_id=str(session),
        agent_id=req.agent_id,
    )
