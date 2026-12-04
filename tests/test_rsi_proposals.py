"""Lifecycle of human-gated RSI proposals (create → accept → drain → version)."""

from __future__ import annotations

import json
import uuid
from unittest.mock import patch

import pytest

from machina.memory.proposals import ProposalStore

pytestmark = pytest.mark.asyncio


class _FakeDelegation:
    def __init__(self, status: str) -> None:
        self.status = status


async def _seed_agent(database, agent_id: str) -> None:
    from machina.memory.growth import GrowthStore

    store = GrowthStore(database)
    async with database.acquire() as conn, conn.transaction():
        await store._ensure(conn, agent_id)  # creates the agent_growth FK target


async def test_create_accept_decline(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)

    created = await store.create(
        agent,
        kind="skill",
        title="Add retry step to research skill",
        rationale="web_search failed twice without a retry.",
        payload={"target": "skills/web-search/SKILL.md", "instruction": "add retry"},
        diff="+ retry once on empty result",
    )
    assert created["status"] == "pending"
    assert created["kind"] == "skill"

    pending = await store.list(agent, status="pending")
    assert len(pending) == 1

    accepted = await store.accept(agent, uuid.UUID(created["id"]))
    assert accepted is not None and accepted["status"] == "scheduled"

    # Accepting again is a no-op (already scheduled, not pending).
    assert await store.accept(agent, uuid.UUID(created["id"])) is None

    second = await store.create(agent, kind="note", title="Prefer concise summaries", rationale="x")
    assert await store.decline(agent, uuid.UUID(second["id"])) is True
    assert await store.decline(agent, uuid.UUID(second["id"])) is False  # already declined

    scheduled = await store.scheduled(agent)
    assert [row["id"] for row in scheduled] == [created["id"]]


async def test_drain_applies_completed_and_records_revision(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    created = await store.create(agent, kind="skill", title="t", rationale="r")
    await store.accept(agent, uuid.UUID(created["id"]))

    class _Orch:
        async def run_sequential(self, steps, parent_session_id=None):
            assert len(steps) == 1 and steps[0][0] == "worker"
            return [_FakeDelegation("complete")]

    with (
        patch("machina.core.orchestrator.orchestrator", _Orch()),
        patch("machina.memory.rsi.enabled", return_value=True),
    ):
        results = await store.drain_scheduled(agent)

    assert results == [{"id": created["id"], "title": "t", "ok": True, "error": ""}]
    applied = await store.list(agent, status="applied")
    assert len(applied) == 1
    assert applied[0]["applied_revision"] is not None  # rollback target recorded
    # Nothing left scheduled, so a second drain is a no-op.
    assert await store.drain_scheduled(agent) == []


async def test_drain_waiting_approval_marks_failed_not_applied(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    created = await store.create(agent, kind="harness", title="edit engine", rationale="r")
    await store.accept(agent, uuid.UUID(created["id"]))

    class _Orch:
        async def run_sequential(self, steps, parent_session_id=None):
            return [_FakeDelegation("waiting_approval")]

    with patch("machina.core.orchestrator.orchestrator", _Orch()):
        results = await store.drain_scheduled(agent)

    assert results[0]["ok"] is False
    failed = await store.list(agent, status="failed")
    assert len(failed) == 1 and "approval" in failed[0]["error"]


async def test_harness_edit_reverts_when_selfcheck_fails(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    created = await store.create(agent, kind="harness", title="risky engine edit", rationale="r")
    await store.accept(agent, uuid.UUID(created["id"]))

    class _Orch:
        async def run_sequential(self, steps, parent_session_id=None):
            return [_FakeDelegation("complete")]

    class _Snapshot:
        reverted = False

        def revert(self):
            type(self).reverted = True
            return ["machina/core/turn_engine.py"]

    snap = _Snapshot()
    with (
        patch("machina.core.orchestrator.orchestrator", _Orch()),
        patch("machina.memory.harness_guard.HarnessSnapshot.capture", return_value=snap),
        patch("machina.memory.harness_guard.selfcheck", return_value=(False, "ImportError: boom")),
    ):
        results = await store.drain_scheduled(agent)

    assert results[0]["ok"] is False
    assert _Snapshot.reverted is True, "a failed self-check must revert the edit"
    failed = await store.list(agent, status="failed")
    assert len(failed) == 1 and "self-check" in failed[0]["error"]


async def test_harness_edit_applies_when_selfcheck_passes(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    created = await store.create(agent, kind="harness", title="safe engine edit", rationale="r")
    await store.accept(agent, uuid.UUID(created["id"]))

    class _Orch:
        async def run_sequential(self, steps, parent_session_id=None):
            return [_FakeDelegation("complete")]

    class _Snapshot:
        def revert(self):  # pragma: no cover - must not be called on success
            raise AssertionError("revert must not run when the self-check passes")

    with (
        patch("machina.core.orchestrator.orchestrator", _Orch()),
        patch("machina.memory.harness_guard.HarnessSnapshot.capture", return_value=_Snapshot()),
        patch("machina.memory.harness_guard.selfcheck", return_value=(True, "ok")),
        patch("machina.memory.rsi.enabled", return_value=True),
    ):
        results = await store.drain_scheduled(agent)

    assert results[0]["ok"] is True
    applied = await store.list(agent, status="applied")
    assert len(applied) == 1


async def test_propose_autonomous_from_tool_failures(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    # Seed RSI metrics with a domain whose tool fails repeatedly.
    metrics = {
        "domains": {
            "coding": {
                "observations": 5,
                "tool_failures": {"run_tests": 3, "read_file": 1},
            }
        }
    }
    async with disposable_postgres.acquire() as conn:
        await conn.execute(
            "INSERT INTO rsi_profiles(agent_id, metrics) VALUES ($1,$2::jsonb) "
            "ON CONFLICT (agent_id) DO UPDATE SET metrics=$2::jsonb",
            agent,
            json.dumps(metrics),
        )

    with patch("machina.memory.rsi.enabled", return_value=True):
        created = await store.propose_autonomous(agent)
        # A second pass must not re-file the same idea (idempotent).
        again = await store.propose_autonomous(agent)

    assert len(created) == 1
    assert created[0]["origin"] == "autonomous"
    assert "run_tests" in created[0]["title"]  # the >=2 failure, not read_file
    assert again == []


async def test_propose_autonomous_from_poor_strategy_outcomes(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    metrics = {
        "domains": {
            "writing": {
                "observations": 6,
                "tool_failures": {},
                # 'plan' clearly beat 'direct' across past executions.
                "strategies": {"direct": 0.84, "plan": 1.02, "verify": 0.95},
            }
        }
    }
    async with disposable_postgres.acquire() as conn:
        await conn.execute(
            "INSERT INTO rsi_profiles(agent_id, metrics) VALUES ($1,$2::jsonb) "
            "ON CONFLICT (agent_id) DO UPDATE SET metrics=$2::jsonb",
            agent,
            json.dumps(metrics),
        )
    with patch("machina.memory.rsi.enabled", return_value=True):
        created = await store.propose_autonomous(agent)
        again = await store.propose_autonomous(agent)  # idempotent
    assert len(created) == 1
    assert "'plan'" in created[0]["title"]  # names the observed winner
    signal = created[0]["payload"]["signal"]["contrast"]
    assert signal["best"] == "plan" and signal["worst"] == "direct"
    assert signal["spread"] >= 0.05  # a real, non-noise gap
    assert again == []


async def test_strategy_contrast_ignores_noise_and_single_strategy(disposable_postgres):
    agent = "harness"
    await _seed_agent(disposable_postgres, agent)
    store = ProposalStore(disposable_postgres)
    metrics = {
        "domains": {
            # One strategy only — nothing to contrast.
            "coding": {"observations": 5, "tool_failures": {}, "strategies": {"verify": 0.9}},
            # Two strategies but within noise (<0.05 spread).
            "research": {
                "observations": 5,
                "tool_failures": {},
                "strategies": {"direct": 0.97, "verify": 0.99},
            },
        }
    }
    async with disposable_postgres.acquire() as conn:
        await conn.execute(
            "INSERT INTO rsi_profiles(agent_id, metrics) VALUES ($1,$2::jsonb) "
            "ON CONFLICT (agent_id) DO UPDATE SET metrics=$2::jsonb",
            agent,
            json.dumps(metrics),
        )
    with patch("machina.memory.rsi.enabled", return_value=True):
        created = await store.propose_autonomous(agent)
    # Neither domain yields a strategy proposal; no tool failures either.
    assert created == []
