"""Exact recipient/body review for a message-shaped external send.

The test never sends: it builds the same broker request the agent loop builds
for ``apple_mail_send``, proves full authority still stops at a pending card,
checks that the card exposes the recipient and body, denies it, and proves a
denied card cannot be claimed for execution.
"""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_message_send_card_binds_recipient_and_body_and_denial_blocks_claim(
    disposable_postgres, monkeypatch, tmp_path
):
    from machina.permissions import store as permissions
    from machina.permissions.broker import (
        NeedsApproval,
        _turn,
        clear_execution_context,
        permission_broker,
    )
    from machina.permissions.policy import build_request
    from machina.permissions.tools import action_for_tool

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await permissions.save_grant(
        {
            "session_id": str(session),
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "digest": "full-mode-session",
        }
    )
    args = {
        "to": "operator@example.test",
        "subject": "Draft only — do not send",
        "body": "Hello from the approval-path test. This body must be visible before any send.",
    }
    request = build_request(
        **action_for_tool("apple_mail_send", args),
        tool="apple_mail_send",
        mode="full",
        backend="host",
        workspace=str(tmp_path),
        session_id=str(session),
        agent_id="harness",
    )
    turn = _turn.set("worker-message-review")
    try:
        # Full authority is not sufficient for an irreversible external send.
        with pytest.raises(NeedsApproval):
            await permission_broker.guard(request)

        card = await permissions.get_approval(request.request_id)
        assert card is not None
        assert card["status"] == "pending"
        assert card["operation"] == "tool.apple_mail_send"
        assert card["target"] == "operator@example.test"
        assert "operator@example.test" in card["display"]
        assert "Draft only — do not send" in card["display"]
        assert "This body must be visible before any send." in card["display"]

        # Deny without executing. A denied card can never be claimed.
        assert await permissions.resolve_decision(request.request_id, "denied", "test")
        denied = await permissions.get_approval(request.request_id)
        assert denied is not None and denied["status"] == "denied"
        assert not await permissions.claim_execution(
            request.request_id,
            digest=request.digest,
            session_id=str(session),
            agent_id="harness",
        )
    finally:
        clear_execution_context()
        _turn.reset(turn)


@pytest.mark.asyncio
async def test_browser_send_card_binds_site_command_and_args(
    disposable_postgres, monkeypatch, tmp_path
):
    from machina.permissions import store as permissions
    from machina.permissions.broker import (
        NeedsApproval,
        _turn,
        clear_execution_context,
        permission_broker,
    )
    from machina.permissions.policy import build_request
    from machina.permissions.tools import action_for_tool

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await permissions.save_grant(
        {
            "session_id": str(session),
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "digest": "full-mode-session",
        }
    )
    args = {
        "site": "browser",
        "command": "click",
        "args": ["button#send"],
        "session": "qa-send-review",
    }
    request = build_request(
        **action_for_tool("opencli", args),
        tool="opencli",
        mode="full",
        backend="host",
        workspace=str(tmp_path),
        session_id=str(session),
        agent_id="harness",
    )
    turn = _turn.set("worker-browser-send-review")
    try:
        with pytest.raises(NeedsApproval):
            await permission_broker.guard(request)
        card = await permissions.get_approval(request.request_id)
        assert card is not None and card["status"] == "pending"
        assert card["operation"] == "tool.opencli"
        assert "browser" in card["display"]
        assert "click" in card["display"]
        assert "button#send" in card["display"]
        assert "qa-send-review" in card["display"]
        assert await permissions.resolve_decision(request.request_id, "denied", "test")
        assert not await permissions.claim_execution(
            request.request_id,
            digest=request.digest,
            session_id=str(session),
            agent_id="harness",
        )
    finally:
        clear_execution_context()
        _turn.reset(turn)
