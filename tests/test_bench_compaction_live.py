"""Offline contracts for the live compaction benchmark (no provider calls)."""

from __future__ import annotations

import asyncio
import json

import pytest

from machina.core.models import LLMResponse
from tools.bench_compaction_live import (
    COMPACTION_AFTER,
    STRATEGIES,
    TASK_BUILDERS,
    _grader_for_expected,
    _parse_json_object,
    grade_code_answer,
    run_arm,
)


def test_task_fixtures_have_complete_phases_and_strategies() -> None:
    assert STRATEGIES == (
        "full_context",
        "receipts",
        "legacy_truncate",
        "legacy_llm_summary",
    )
    for builder in TASK_BUILDERS.values():
        task = builder()
        assert len(task.phases) == 8
        assert task.phases
        assert all(phase for phase in task.phases)
        assert task.final_prompt
        assert COMPACTION_AFTER <= set(range(len(task.phases)))


def test_json_grader_requires_all_expected_fields() -> None:
    grader = _grader_for_expected({"alpha": "REL-1", "beta": "CACHE_RACE"})
    good = grader('{"alpha": "REL-1", "beta": "CACHE_RACE"}')
    assert good["passed"] is True and good["score"] == 1.0
    partial = grader('{"alpha": "`REL-1`", "beta": "WRONG"}')
    assert partial["passed"] is False and partial["score"] == 0.5
    assert grader("not json")["passed"] is False
    assert _parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}


def test_code_grader_runs_hidden_retry_tests() -> None:
    good = """```python
import time

def retry_call(fn, sleep=time.sleep):
    for attempt in range(3):
        try:
            return fn()
        except RuntimeError:
            if attempt == 2:
                raise RuntimeError("RETRY_EXHAUSTED")
            sleep(0.1 if attempt == 0 else 0.2)
```"""
    result = grade_code_answer(good)
    assert result["passed"] is True and result["score"] == 1.0

    bad = """```python
def retry_call(fn, sleep=time.sleep):
    return fn()
```"""
    result = grade_code_answer(bad)
    assert result["passed"] is False and result["score"] == 0.0
    assert grade_code_answer("no code here")["passed"] is False


class _FakeProvider:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        return LLMResponse(
            content=self.content,
            model="fake",
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )

    async def close(self) -> None:
        pass


@pytest.mark.asyncio
async def test_run_arm_uses_real_compaction_without_network() -> None:
    task = TASK_BUILDERS["runbook"]()
    expected = {
        "blocked_release": "REL-2026-11-42",
        "root_cause": "CACHE_FLUSH_RACE",
        "forbidden_action": "NO_PRIMARY_DB_RESTART",
        "failed_artifact": "artifact-rb-01",
        "rollback_command": "rollback --to REL-2026-11-41 --keep-cache",
        "cache_policy": "CACHE_DISABLED_UNTIL_VERIFY",
        "verification": "VERIFY-RB-07",
    }
    for strategy in STRATEGIES:
        provider = _FakeProvider(json.dumps(expected))
        result = await run_arm(
            task,
            strategy,
            provider=provider,
            model="fake",
            max_answer_tokens=200,
        )
        assert result["passed"] is True, (strategy, result["grade_detail"])
        assert result["score"] == 1.0
        if strategy == "legacy_llm_summary":
            # Two compactions + one final answer call.
            assert provider.calls == 3
            assert result["provider_calls"] == 3
            assert result["compaction_prompt_tokens"] > 0
        else:
            assert provider.calls == 1
            assert result["provider_calls"] == 1
            assert result["compaction_prompt_tokens"] == 0


@pytest.mark.asyncio
async def test_run_arm_code_task_fake_provider() -> None:
    task = TASK_BUILDERS["code_spec"]()
    code = """```python
import time

def retry_call(fn, sleep=time.sleep):
    for attempt in range(3):
        try:
            return fn()
        except RuntimeError:
            if attempt == 2:
                raise RuntimeError("RETRY_EXHAUSTED")
            sleep(0.1 if attempt == 0 else 0.2)
```"""
    provider = _FakeProvider(code)
    result = await run_arm(
        task,
        "receipts",
        provider=provider,
        model="fake",
        max_answer_tokens=400,
    )
    assert result["passed"] is True
    assert result["score"] == 1.0
    assert provider.calls == 1
    assert asyncio.iscoroutinefunction(provider.complete)
