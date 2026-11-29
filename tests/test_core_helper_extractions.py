"""Focused contracts for helpers extracted from the core hot files.

Each test pins a decision that used to be inline: stop precedence, the
``tool_calls_made`` entry shape, typed approval events, auto-parallel
presentation, evidence-failure fallbacks, and the additive snapshot path.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.core.context_evidence import collect_archive_evidence, collect_rag_context
from machina.core.react_lifecycle import begin_turn_snapshot
from machina.core.react_presentation import auto_response_events
from machina.core.tool_entries import build_tool_entry
from machina.core.tool_events import approval_pause_events
from machina.core.turn_rails import STOP_REPAIR_DEADLINE, STOP_REPAIR_TOKEN_BUDGET, select_stop


def test_select_stop_prefers_deadline_then_budget_then_task_run() -> None:
    class Budget:
        def __init__(self, deadline: bool, tokens: bool) -> None:
            self.deadline = deadline
            self.tokens = tokens

        def deadline_exceeded(self) -> bool:
            return self.deadline

        def token_budget_exceeded(self, _total: int) -> bool:
            return self.tokens

    class TaskRun:
        def stop_reason(self, *, turns: int, tool_calls: int) -> str | None:
            return f"task:{turns}:{tool_calls}"

    class Exploration:
        def stop_reason(self) -> str | None:
            return "exploration"

    deadline = select_stop(
        budget=Budget(True, True),
        task_run=TaskRun(),
        exploration=Exploration(),
        total_tokens=0,
        iteration=0,
        tool_calls=0,
    )
    assert deadline is not None and deadline.kind == STOP_REPAIR_DEADLINE

    tokens = select_stop(
        budget=Budget(False, True),
        task_run=TaskRun(),
        exploration=Exploration(),
        total_tokens=0,
        iteration=0,
        tool_calls=0,
    )
    assert tokens is not None and tokens.kind == STOP_REPAIR_TOKEN_BUDGET

    task = select_stop(
        budget=Budget(False, False),
        task_run=TaskRun(),
        exploration=Exploration(),
        total_tokens=0,
        iteration=2,
        tool_calls=3,
    )
    assert task is not None and task.text == "task:2:3"


def test_tool_entry_preserves_typed_side_channels() -> None:
    class Result(str):
        returncode = 2

    result = Result("failed output")
    entry = build_tool_entry(
        {
            "name": "delegate",
            "args": {"task": "x"},
            "result": result,
            "_needs_approvals": [{"request_id": "a"}, {"request_id": "b"}],
            "_delegated_tokens": 7,
            "_delegation_status": "queued",
            "_parent_question_tokens": 11,
        }
    )

    assert entry["tool"] == "delegate"
    assert entry["result_preview"] == "failed output"[:200]
    assert entry["returncode"] == 2
    assert entry["needs_approvals"] == [{"request_id": "a"}, {"request_id": "b"}]
    assert entry["needs_approval"] == {"request_id": "a"}
    assert entry["delegated_tokens"] == 7
    assert entry["worker_queued"] is True
    assert entry["parent_question_tokens"] == 11


def test_approval_pause_events_skip_untyped_and_trace_valid() -> None:
    traced: list[dict] = []

    events = list(
        approval_pause_events(
            [None, {"request_id": ""}, {"request_id": "r1", "operation": "write"}],
            tool_name="write_file",
            call_id="call-1",
            trace=SimpleNamespace(record_approval_pause=traced.append),
        )
    )

    assert len(events) == 1
    assert events[0].type == "needs_approval"
    assert events[0].content == "r1"
    assert events[0].tool_args["operation"] == "write"
    assert events[0].tool_call_id == "call-1"
    assert traced == [{"request_id": "r1", "operation": "write"}]


def test_auto_response_events_skip_empty_text() -> None:
    from machina.core.models import AgentResponse

    empty = auto_response_events(AgentResponse(content="", tokens_used=3))
    assert [event.type for event in empty] == ["token_usage"]

    text = auto_response_events(AgentResponse(content="done", tokens_used=3))
    assert [event.type for event in text] == ["text", "token_usage"]
    assert text[0].content == "done"
    assert text[1].tokens_used == 3


@pytest.mark.asyncio
async def test_archive_evidence_failure_preserves_the_turn(monkeypatch) -> None:
    from machina.core import context_evidence

    def fail(*_args, **_kwargs):
        raise RuntimeError("archive unavailable")

    monkeypatch.setattr(context_evidence.context_manager, "search_archive_text", fail)

    assert await collect_archive_evidence(uuid.uuid4(), "query") == []


@pytest.mark.asyncio
async def test_rag_context_records_disabled_and_empty_modes() -> None:
    disabled = SimpleNamespace(rag_pipeline=None, _last_rag_mode="stale")
    assert await collect_rag_context(disabled, uuid.uuid4(), "query") == []
    assert disabled._last_rag_mode == "disabled"

    class Pipeline:
        async def search(self, **_kwargs):
            return []

    ready = SimpleNamespace(rag_pipeline=Pipeline(), _last_rag_mode="")
    assert await collect_rag_context(ready, uuid.uuid4(), "query") == []
    assert ready._last_rag_mode == "empty-index"


@pytest.mark.asyncio
async def test_snapshot_failure_is_additive_and_audited(monkeypatch) -> None:
    from machina.core import execution_context

    async def fail(*_args, **_kwargs):
        raise RuntimeError("snapshot store down")

    monkeypatch.setattr(execution_context, "resolve_execution_context", fail)
    state = SimpleNamespace(session_id=uuid.uuid4(), turn_snapshot="unchanged")
    audits: list[tuple[str, dict]] = []

    await begin_turn_snapshot(
        object(),
        state,
        SimpleNamespace(provider="p", model="m"),
        "prompt",
        audit=lambda event, **fields: audits.append((event, fields)),
    )

    assert state.turn_snapshot is None
    assert audits[0][0] == "agent_snapshot_error"
    assert audits[0][1]["error"] == "snapshot store down"
