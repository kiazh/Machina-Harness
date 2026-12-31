"""Goal-driven parallel team runner: planning, fan-out, ledger, isolation."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from machina.core import meta_harness as mh
from machina.core.harness_team import (
    MemberResult,
    TeamMember,
    plan_team,
    run_team,
)

_ALL_AVAILABLE = {
    key: {"installed": True, "run_supported": True, "registered": True}
    for key in ("opencode", "codex", "hermes")
}


class _FakeRun:
    """Stands in for interop.RunResult."""

    def __init__(self, ok: bool, stdout: str = "", stderr: str = "", code: int | None = 0):
        self.ok = ok
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = code
        self.unsupported_reason = ""


def test_plan_splits_a_multi_intent_goal_across_harnesses() -> None:
    with patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE):
        mh.clear_availability_cache()
        plan = plan_team(
            "refactor the auth module, then write integration tests, then review for security"
        )
    assert len(plan.members) >= 2, [m.intent for m in plan.members]
    assert all(m.mode == "external" for m in plan.external_members)
    # Deterministic: same goal, same plan.
    with patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE):
        mh.clear_availability_cache()
        again = plan_team(
            "refactor the auth module, then write integration tests, then review for security"
        )
    assert [m.platform for m in again.members] == [m.platform for m in plan.members]


@pytest.mark.asyncio
async def test_run_team_fans_out_in_parallel_and_merges() -> None:
    def fake_run_task(platform, intent, *, timeout, cwd=None, cancel_event=None):
        return _FakeRun(ok=True, stdout=f"done by {platform}")

    with (
        patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE),
        patch("machina.interop.run_task", side_effect=fake_run_task),
    ):
        mh.clear_availability_cache()
        run = await run_team(
            "refactor the auth module, then write integration tests, then review for security"
        )
    assert run.results, "a team with available harnesses runs members"
    assert all(r.ok for r in run.results)
    assert any("done by" in r.output for r in run.results)


@pytest.mark.asyncio
async def test_one_member_failure_does_not_sink_the_team() -> None:
    def fake_run_task(platform, intent, *, timeout, cwd=None, cancel_event=None):
        if platform == "codex":
            return _FakeRun(ok=False, stderr="codex blew up", code=1)
        return _FakeRun(ok=True, stdout="fine")

    with (
        patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE),
        patch("machina.interop.run_task", side_effect=fake_run_task),
    ):
        mh.clear_availability_cache()
        run = await run_team(
            "refactor the auth module, then write integration tests, then review for security"
        )
    oks = [r.ok for r in run.results]
    assert True in oks and False in oks, "mixed results: failures are rows, not raises"
    bad = next(r for r in run.results if not r.ok)
    assert bad.error  # the failure reason is captured


@pytest.mark.asyncio
async def test_run_task_exception_is_isolated_per_member() -> None:
    def boom(platform, intent, *, timeout, cwd=None, cancel_event=None):
        raise RuntimeError("spawn exploded")

    with (
        patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE),
        patch("machina.interop.run_task", side_effect=boom),
    ):
        mh.clear_availability_cache()
        run = await run_team("refactor auth, then write tests")
    assert run.results and all(not r.ok for r in run.results)
    assert all("RuntimeError" in r.error for r in run.results)


@pytest.mark.asyncio
async def test_ledger_records_each_member_as_a_delegation() -> None:
    recorded: list[dict] = []

    class _Ledger:
        async def record_member(self, *, goal, member, result, parent_session_id):
            recorded.append(
                {"to": member.platform, "ok": result.ok, "parent": str(parent_session_id)}
            )

    def fake_run_task(platform, intent, *, timeout, cwd=None, cancel_event=None):
        return _FakeRun(ok=True, stdout="ok")

    parent = uuid.uuid4()
    with (
        patch.object(mh, "_platform_availability", return_value=_ALL_AVAILABLE),
        patch("machina.interop.run_task", side_effect=fake_run_task),
    ):
        mh.clear_availability_cache()
        run = await run_team(
            "refactor auth, then write tests, then review security",
            ledger=_Ledger(),
            parent_session_id=parent,
        )
    assert len(recorded) == len(run.results)
    assert all(row["parent"] == str(parent) for row in recorded)


@pytest.mark.asyncio
async def test_internal_only_goal_yields_no_external_team() -> None:
    # With no harnesses available, every intent stays internal: no shell-outs,
    # returned as internal_intents for the Machina agent to do itself.
    empty = {
        k: {"installed": False, "run_supported": False} for k in ("opencode", "codex", "hermes")
    }
    with patch.object(mh, "_platform_availability", return_value=empty):
        mh.clear_availability_cache()
        run = await run_team("say hello to the user")
    assert run.results == []
    assert run.internal_intents  # the agent handles it, no external member


def test_team_member_result_round_trips_to_dict() -> None:
    member = TeamMember(intent="x", platform="codex", mode="external", confidence=0.9)
    result = MemberResult(intent="x", platform="codex", ok=True, output="y")
    assert member.platform == "codex"
    assert result.to_dict()["ok"] is True
