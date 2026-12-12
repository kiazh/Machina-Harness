"""Completion gate for code-repair turns that make no source change."""

from __future__ import annotations

import subprocess
import uuid
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.repair_gate import (
    REPAIR_NUDGE,
    has_verification_evidence,
    is_repair_task,
    repair_deadline_exceeded,
    should_nudge_repair,
    should_nudge_verification,
    workspace_is_clean,
)


def _git_workspace(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_implement_is_a_build_verb_not_repair_intent() -> None:
    assert is_repair_task("Implement a small portfolio website") is False
    assert is_repair_task("Resolve issue 42") is False
    assert (
        is_repair_task("Implement the sampler and print whether the test was passed or failed.")
        is False
    )
    assert is_repair_task("Fix the failing test and repair the regression") is True
    assert is_repair_task("The unit tests are failing with an ImportError") is True
    assert is_repair_task("The Linux build still fails after the dependency update") is True
    # A build brief can say "fix issues" as generic quality guidance; that must
    # not put the turn into the 600s lean repair loop and drop skills/delegation.
    assert (
        is_repair_task(
            "Build a landing page. Verify with headless Chrome at both widths and fix issues."
        )
        is False
    )
    assert is_repair_task("Fix the negative-stock bug in inventory.py") is True
    assert (
        is_repair_task("Apply via the connected account. On failure, stop and check the receipt.")
        is False
    )


def test_unchanged_repair_task_gets_one_continuation(tmp_path) -> None:
    root = _git_workspace(tmp_path)

    assert workspace_is_clean(root) is True
    assert should_nudge_repair("Fix the failing test in src/app.py", workspace=root) is True
    assert "still unchanged" in REPAIR_NUDGE


def test_changed_workspace_does_not_get_a_continuation(tmp_path) -> None:
    root = _git_workspace(tmp_path)
    (root / "app.py").write_text("fixed = True\n", encoding="utf-8")

    assert workspace_is_clean(root) is False
    assert should_nudge_repair("Fix the failing test in src/app.py", workspace=root) is False


def test_non_repair_prompt_and_second_nudge_do_not_loop(tmp_path) -> None:
    root = _git_workspace(tmp_path)

    assert should_nudge_repair("hello", workspace=root) is False
    assert (
        should_nudge_repair("Fix the failing test in src/app.py", workspace=root, nudges=1) is False
    )


def test_non_git_workspace_fails_safe(tmp_path) -> None:
    assert workspace_is_clean(tmp_path) is False
    assert should_nudge_repair("Fix the failing test in src/app.py", workspace=tmp_path) is False


def test_verification_gate_requires_a_passing_test_command() -> None:
    failed = {
        "tool": "terminal",
        "args": {"command": "python -m pytest tests/test_app.py"},
        "result_preview": "1 failed, 3 passed",
        "outcome": "completed",
        "returncode": 1,
    }
    passed = {
        "tool": "terminal",
        "args": {"command": "python -m pytest tests/test_app.py"},
        "result_preview": "....",
        "outcome": "completed",
        "returncode": 0,
    }
    read = {"tool": "read_file", "args": {}, "result_preview": "3 passed"}

    assert has_verification_evidence([failed, read]) is False
    assert has_verification_evidence([failed, passed]) is True
    assert should_nudge_verification("Fix the failing test", [failed]) is True
    assert should_nudge_verification("Fix the failing test", [passed]) is False
    assert should_nudge_verification("hello", [failed]) is False
    assert should_nudge_verification("Fix the failing test", [failed], nudges=1) is False


def test_direct_behavior_check_counts_as_verification() -> None:
    direct = {
        "tool": "terminal",
        "args": {
            "command": (
                "python - <<'EOF'\nfrom app import callequal\nassert callequal(1, 1) == []\nEOF"
            )
        },
        "result_preview": "",
        "outcome": "completed",
        "returncode": 0,
    }
    failed = {**direct, "result_preview": "AssertionError", "returncode": 1}

    assert has_verification_evidence([direct]) is True
    assert has_verification_evidence([failed]) is False


def test_terminal_exit_status_only_counts_when_it_belongs_to_verification():
    def evidence(command, preview):
        return has_verification_evidence(
            [
                {
                    "tool": "terminal",
                    "args": {"command": command},
                    "outcome": "completed",
                    "returncode": 0,
                    "result_preview": preview,
                }
            ]
        )

    assert not evidence("pytest -q | tail -20", "1 failed")
    assert not evidence("pytest -q; echo OK", "OK")
    assert not evidence("echo pytest", "pytest")
    assert not evidence("pytest --version", "pytest 9.0")
    assert evidence("pytest -q | tail -20", "3 passed in 0.2s")


def test_browser_verification_counts_as_evidence() -> None:
    passed = {
        "tool": "web_verify",
        "args": {"path": "."},
        "outcome": "completed",
        "result_preview": '{"ok": true, "status": "passed"}',
    }
    failed = {
        "tool": "browser_verify",
        "args": {"url": "http://127.0.0.1:8000"},
        "outcome": "failed",
        "result_preview": '{"ok": false, "status": "failed"}',
    }

    assert has_verification_evidence([passed]) is True
    assert has_verification_evidence([failed]) is False
    assert should_nudge_verification("Build a portfolio website", [passed]) is False
    assert should_nudge_verification("Build a portfolio website", [failed]) is True


def test_repair_deadline_is_opt_out_and_repair_only(monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_REPAIR_DEADLINE_SECONDS", "600")
    started = 10.0
    assert repair_deadline_exceeded(started, "Fix the failing test", now=610.1) is True
    assert repair_deadline_exceeded(started, "hello", now=610.1) is False
    monkeypatch.setenv("MACHINA_REPAIR_DEADLINE_SECONDS", "0")
    assert repair_deadline_exceeded(started, "Fix the failing test", now=99999) is False


@pytest.mark.asyncio
async def test_agent_guard_appends_nudge_and_persists_content(monkeypatch) -> None:
    from machina.core import turn_phases as module

    monkeypatch.setattr(module, "should_nudge_repair", lambda *args, **kwargs: True)
    append = AsyncMock()
    flush = AsyncMock()
    agent = SimpleNamespace(
        agent_id="harness",
        _append_assistant_content=append,
        _flush_pending_chunks=flush,
    )
    agent.turn_phases = module.TurnPhases(agent)
    agent._append_repair_nudge = MethodType(
        module.TurnPhases.append_repair_nudge, agent.turn_phases
    )
    messages: list[dict[str, str]] = []

    continued = await agent.turn_phases.maybe_continue_unchanged_repair(
        session_id=uuid.uuid4(),
        user_message="Fix the failing test",
        content="No change needed.",
        messages=messages,
        pending_chunks=[],
        nudges=0,
    )

    assert continued is True
    assert messages == [{"role": "user", "content": REPAIR_NUDGE}]
    append.assert_awaited_once()
