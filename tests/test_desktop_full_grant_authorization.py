"""Desktop sequences under a live full grant authorize without a card."""

from __future__ import annotations

import json

import pytest


async def _setup(database, monkeypatch, *, grant=True, delegation=True):
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request
    from machina.resident import store as resident
    from machina.resident.desktop import SEQUENCE_OPERATION

    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(resident, "db", database)
    permissions.clear_grant_cache()

    coordinator = await database.fetchval(
        "INSERT INTO sessions (agent_id, execution_mode) VALUES ('harness','full') RETURNING id"
    )
    worker = await database.fetchval(
        """INSERT INTO sessions (agent_id, execution_mode, parent_session_id,
                                 claim_kind, claim_owner, claim_expires_at)
           VALUES ('harness','full',$1,'turn','fixture',now()+interval '5 minutes')
           RETURNING id""",
        coordinator,
    )
    await database.execute(
        "INSERT INTO resident_profile (profile_key, session_id, autonomy_mode) "
        "VALUES ('default',$1,'full')",
        coordinator,
    )
    if delegation:
        await database.execute(
            """INSERT INTO agent_messages
                   (session_id, child_session_id, from_agent, to_agent, status, task)
               VALUES ($1,$2,'harness','harness','running','Open Chrome and read the window')""",
            coordinator,
            worker,
        )
    if grant:
        await permissions.save_grant(
            {
                "session_id": str(worker),
                "agent_id": "harness",
                "mode": "full",
                "capability": "session",
                "scope_path": None,
                "scope_type": "file",
                "grant_kind": "session",
                "digest": "full-mode-session",
            }
        )
    request = build_request(
        operation=SEQUENCE_OPERATION,
        mode="full",
        tool="resident_desktop_run",
        agent_id="harness",
        session_id=str(worker),
    )
    return coordinator, worker, request


@pytest.mark.asyncio
async def test_full_grant_authorizes_and_claims_desktop_without_a_card(
    disposable_postgres, monkeypatch
):
    from machina.resident import store as resident

    _, worker, request = await _setup(disposable_postgres, monkeypatch)

    approval_id = await resident.approve_worker_desktop(request)

    assert approval_id
    row = await disposable_postgres.fetchrow(
        "SELECT status, principal, session_id::text AS session FROM permission_approvals "
        "WHERE request_id=$1",
        approval_id,
    )
    assert row["status"] == "claimed"
    assert row["principal"] == "policy:full-grant"
    assert row["session"] == str(worker)
    action = await disposable_postgres.fetchrow(
        "SELECT detail FROM resident_actions WHERE approval_id=$1", approval_id
    )
    detail = action["detail"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    assert detail["authority"] == "full_grant"


@pytest.mark.asyncio
async def test_desktop_authorization_requires_a_live_full_grant(disposable_postgres, monkeypatch):
    from machina.resident import store as resident

    _, _, request = await _setup(disposable_postgres, monkeypatch, grant=False)

    assert await resident.approve_worker_desktop(request) is None


@pytest.mark.asyncio
async def test_never_setting_authorizes_without_a_grant(disposable_postgres, monkeypatch):
    from machina.core.config import config
    from machina.resident import store as resident

    _, _, request = await _setup(disposable_postgres, monkeypatch, grant=False)
    monkeypatch.setattr(config, "desktop_confirmation", "never")

    approval_id = await resident.approve_worker_desktop(request)

    assert approval_id
    action = await disposable_postgres.fetchrow(
        "SELECT detail FROM resident_actions WHERE approval_id=$1", approval_id
    )
    detail = action["detail"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    assert detail["authority"] == "desktop_confirmation_never"


@pytest.mark.asyncio
async def test_desktop_authorization_requires_an_owned_worker(disposable_postgres, monkeypatch):
    from machina.resident import store as resident

    _, _, request = await _setup(disposable_postgres, monkeypatch, delegation=False)

    assert await resident.approve_worker_desktop(request) is None
