"""Request projection runs off the event loop and copies each message once."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from machina.core import request_gate as gate_module
from machina.core import request_projection as projection_module
from machina.core.request_projection import ProjectionInput, ProjectionResult


def _result(tokens: int = 1) -> ProjectionResult:
    return ProjectionResult(
        retained=(),
        projected=(),
        omitted=(),
        retained_pins=(),
        planned_messages=(),
        pinned_survived=True,
        estimated_tokens=tokens,
        basis="test",
        passes=1,
        refusal=None,
        input_revision="revision",
    )


def _input() -> ProjectionInput:
    return ProjectionInput(
        messages=(),
        budget_tokens=100,
        count_tokens=lambda _messages: 1,
    )


@pytest.mark.asyncio
async def test_harness_working_set_preserves_instructions_and_recent_tool_batch(monkeypatch):
    monkeypatch.setattr(
        gate_module.config,
        "get",
        lambda key: {
            "request_projection_enabled": True,
            "request_working_set_tokens": 400,
        }.get(key),
    )
    monkeypatch.setattr(gate_module, "_effective_turn_budget", lambda *_: 4000)
    monkeypatch.setattr(
        gate_module,
        "_request_context_tokens",
        lambda messages, *_: sum(len(message.get("content") or "") for message in messages),
    )
    messages = [
        {"role": "system", "content": "Follow the workspace instructions."},
        {"role": "user", "content": "Build and verify the evaluator."},
    ]
    for index in range(20):
        call = {
            "id": str(index),
            "type": "function",
            "function": {"name": "terminal", "arguments": "{}"},
        }
        messages.extend(
            [
                {"role": "assistant", "content": "", "tool_calls": [call]},
                {
                    "role": "tool",
                    "content": f"Result {index}: " + "x" * 35,
                    "tool_call_id": str(index),
                },
            ]
        )
    messages.insert(4, {"role": "user", "content": "Keep support for closures."})
    gate = await gate_module.evaluate_request(
        messages,
        session=SimpleNamespace(),
        provider=object(),
        tool_defs=[],
        session_id="session",
        agent_id="harness",
        user_message=messages[1]["content"],
    )
    assert gate.failure is None
    assert gate.effective_budget == 4000
    assert gate.request_tokens <= 400
    assert all(message in gate.messages for message in (messages[0], messages[1], messages[4]))
    assert gate.messages[-2:] == messages[-2:]
    assert len(messages) == 43
    assert [m["tool_call_id"] for m in gate.messages if m["role"] == "tool"] == [
        m["tool_calls"][0]["id"] for m in gate.messages if m.get("tool_calls")
    ]

    # A new tool round that fits in the space freed by a batch trim should
    # extend the previous provider prefix instead of shifting it forward.
    extra = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "20",
                    "type": "function",
                    "function": {"name": "terminal", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "content": "Result 20: " + "x" * 35, "tool_call_id": "20"},
    ]
    next_gate = await gate_module.evaluate_request(
        messages + extra,
        session=SimpleNamespace(),
        provider=object(),
        tool_defs=[],
        session_id="session",
        agent_id="harness",
        user_message=messages[1]["content"],
    )
    assert next_gate.request_tokens <= 400
    assert next_gate.messages == gate.messages + extra

    # A required recent result larger than the soft target can still use
    # the model's hard window.
    messages[-1]["content"] = "required output " * 40
    gate = await gate_module.evaluate_request(
        messages,
        session=SimpleNamespace(),
        provider=object(),
        tool_defs=[],
        session_id="session",
        agent_id="harness",
        user_message=messages[1]["content"],
    )
    assert gate.failure is None
    assert gate.messages[-2:] == messages[-2:]


@pytest.mark.asyncio
async def test_wired_projection_runs_in_a_worker_thread(monkeypatch) -> None:
    main_thread = threading.get_ident()
    seen: list[int] = []

    async def fake_build_input(*_args, **_kwargs):
        return _input()

    def fake_project(_inp):
        seen.append(threading.get_ident())
        return _result()

    monkeypatch.setattr(gate_module, "_build_input", fake_build_input)
    monkeypatch.setattr(gate_module, "project_request", fake_project)
    monkeypatch.setattr(gate_module, "audit_log", lambda *_args, **_kwargs: None)

    gate = await gate_module._wired_gate(
        [],
        session=object(),
        provider=object(),
        tool_defs=[],
        session_id="session",
        agent_id="harness",
        user_message="",
        total_tokens=0,
        iterations=0,
        tool_calls_made=None,
        effective_budget=100,
    )

    assert gate is not None
    assert gate.projected is True
    assert seen and seen[0] != main_thread


@pytest.mark.asyncio
async def test_shadow_projection_runs_in_a_worker_thread(monkeypatch) -> None:
    main_thread = threading.get_ident()
    seen: list[int] = []

    async def fake_build_input(*_args, **_kwargs):
        return _input()

    def fake_shadow(_inp, *, baseline=None):
        seen.append(threading.get_ident())
        assert baseline == []
        return {
            "would_fit": True,
            "refusal": None,
            "estimated_tokens": 1,
            "effective_budget_tokens": 100,
            "passes": 1,
            "retained": (),
            "projected": (),
            "omitted": (),
            "retained_pins": (),
            "pinned_survived": True,
            "basis": "test",
            "input_revision": "revision",
            "baseline": {"messages": 0, "sha256": "0" * 64},
        }

    monkeypatch.setattr(gate_module, "_build_input", fake_build_input)
    monkeypatch.setattr(gate_module, "shadow_report", fake_shadow)

    report = await gate_module._shadow_note(
        [],
        session=object(),
        provider=object(),
        tool_defs=[],
        session_id="session",
        agent_id="harness",
        user_message="",
    )

    assert report is not None and report["would_fit"] is True
    assert seen and seen[0] != main_thread


def test_provider_messages_to_units_copies_each_message_once(monkeypatch) -> None:
    real_deepcopy = projection_module.copy.deepcopy
    copies: list[object] = []

    def counting_deepcopy(value):
        copies.append(value)
        return real_deepcopy(value)

    monkeypatch.setattr(projection_module.copy, "deepcopy", counting_deepcopy)
    message = {
        "role": "assistant",
        "content": "working",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }
        ],
        "_native_blocks": [{"type": "text", "text": "signed"}],
    }

    units = projection_module.provider_messages_to_units(
        [message],
        native_key="_native_blocks",
    )

    assert len(copies) == 1
    assert units[0].raw is not message
    assert units[0].tool_calls[0]["id"] == "call-1"
    assert units[0].native_blocks == [{"type": "text", "text": "signed"}]
