"""Focused regressions for the remaining tool-side P1 residuals."""

from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest

from machina.core.background_tasks import TURN_JOIN_TIMEOUT_SECONDS
from machina.resident import desktop
from machina.tools import agents, repo
from machina.tools import resident as resident_module


@pytest.mark.asyncio
async def test_resident_interrupt_join_uses_turn_deadline_and_label(monkeypatch) -> None:
    session = uuid.uuid4()
    token = desktop.worker_turn.set((session, "worker"))
    seen: dict = {}

    async def scope():
        return "harness", session

    async def enqueue(*args, **kwargs):
        return "action"

    async def never_outcome(action):
        await asyncio.sleep(10)
        return None

    async def interrupt(action):
        return None

    async def fake_join(operation, *, timeout=None, label=None):
        seen.update(timeout=timeout, label=label)
        await operation
        return None

    try:
        monkeypatch.setattr(agents, "active_agent_scope", scope)
        monkeypatch.setattr(
            "machina.permissions.broker.get_execution_context",
            lambda: {
                "approval_id": "approval",
                "session_id": str(session),
                "workspace_root": ".",
                "mode": "ask",
                "backend": "host",
                "digest": "digest",
            },
        )
        monkeypatch.setattr(
            "machina.permissions.policy.build_request",
            lambda **kwargs: SimpleNamespace(digest="digest"),
        )
        monkeypatch.setattr(desktop, "action_spec", lambda args: {})
        monkeypatch.setattr(desktop, "enqueue", enqueue)
        monkeypatch.setattr(desktop, "outcome", never_outcome)
        monkeypatch.setattr(desktop, "interrupt", interrupt)
        monkeypatch.setattr("machina.core.background_tasks.await_joined", fake_join)

        task = asyncio.create_task(resident_module._run_desktop_action("bundle", "label"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        desktop.worker_turn.reset(token)

    assert seen == {
        "timeout": TURN_JOIN_TIMEOUT_SECONDS,
        "label": "resident_desktop_interrupt",
    }


def test_repo_metadata_deadline_returns_pending_outcome(monkeypatch) -> None:
    skill = SimpleNamespace(name="slow-skill", file_path="/tmp/skill", skill_metadata=None)
    monkeypatch.setattr(repo, "_METADATA_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(repo.skill_registry, "get", lambda name: skill)
    monkeypatch.setattr(repo.enrich, "default_agent_seam", lambda: object())

    def slow_generate(skill, *, agent_seam, registry):
        time.sleep(0.3)
        return True

    monkeypatch.setattr(repo.enrich, "ensure_skill_metadata_sync", slow_generate)
    outcomes = repo._generate_installed_metadata(["slow-skill"])

    assert outcomes[0]["usable"] is False
    assert outcomes[0]["metadataGenerated"] is False
    assert outcomes[0]["metadataPending"] is True
    assert "0.05s" in outcomes[0]["metadataError"]
    assert "budget" in outcomes[0]["metadataError"]
    for future in list(repo._pending_metadata_futures):
        future.result(timeout=1)
