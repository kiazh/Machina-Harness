"""Tests for the zero-cost multi-task Machina-vs-OpenCode suite.

The default tests start the loopback mock, validate scripted response
selection and SSE tool-call reassembly, exercise task scoring on synthetic
request history, and check summary calculation. They never contact a paid
provider and never read developer credentials.

The live end-to-end suite needs a local PostgreSQL server and an installed
OpenCode binary, so it is opt-in:

    MACHINA_H2H_LIVE=1 pytest tests/test_head_to_head_suite.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from machina.core.assembler import get_token_count
from tools.bench_head_to_head_suite import (
    READ_TASK,
    TASKS,
    _comparison,
    _harness_summary,
    _match_expectations,
    evaluate_task,
    extract_final_answer,
    suite_status,
)
from tools.mock_openai_provider import (
    MockProviderServer,
    ScriptedToolCall,
    ScriptedTurn,
)

ROOT = Path(__file__).resolve().parents[1]


def _post(base_url: str, payload: dict) -> str:
    request = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (loopback)
        return response.read().decode("utf-8")


def _tool(name: str = "read_file") -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "Read one file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }


def _events(sse: str) -> list[dict]:
    events: list[dict] = []
    for line in sse.splitlines():
        if not line.startswith("data: "):
            continue
        data = line[len("data: ") :]
        if data == "[DONE]":
            continue
        events.append(json.loads(data))
    return events


def _streamed_tool_calls(sse: str) -> list[dict]:
    calls: dict[int, dict] = {}
    for event in _events(sse):
        for choice in event.get("choices") or []:
            for call in (choice.get("delta") or {}).get("tool_calls") or []:
                index = int(call.get("index", 0))
                entry = calls.setdefault(
                    index, {"name": "", "arguments": "", "id": None, "type": None}
                )
                if call.get("id"):
                    entry["id"] = call["id"]
                if call.get("type"):
                    entry["type"] = call["type"]
                function = call.get("function") or {}
                if function.get("name"):
                    entry["name"] = function["name"]
                if function.get("arguments"):
                    entry["arguments"] += function["arguments"]
    return [calls[index] for index in sorted(calls)]


def test_scripted_selection_ignores_auxiliary_and_consumes_steps_in_order(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "requests.jsonl"
    server = MockProviderServer(
        log_path,
        script=[
            ScriptedTurn(tool_calls=(ScriptedToolCall("read_file", {"path": "README.md"}),)),
            ScriptedTurn(content="ORBIT-274"),
        ],
        script_marker="SUITE-MARKER",
    ).start()
    try:
        tool_bearing = {
            "model": "mock",
            "messages": [{"role": "user", "content": "SUITE-MARKER"}],
            "tools": [_tool()],
            "stream": False,
        }
        auxiliary = {
            "model": "mock",
            "messages": [{"role": "user", "content": "SUITE-MARKER"}],
            "stream": False,
        }
        unrelated = {
            "model": "mock",
            "messages": [{"role": "user", "content": "something else"}],
            "tools": [_tool()],
            "stream": False,
        }

        auxiliary_response = json.loads(_post(server.base_url, auxiliary))
        assert auxiliary_response["choices"][0]["message"]["content"] == (
            "Mock auxiliary response."
        )
        assert server.script_progress == 0

        unrelated_response = json.loads(_post(server.base_url, unrelated))
        assert unrelated_response["choices"][0]["message"]["content"] == (
            "Mock auxiliary response."
        )
        assert server.script_progress == 0

        first = json.loads(_post(server.base_url, tool_bearing))
        choice = first["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        call = choice["message"]["tool_calls"][0]
        assert call["function"]["name"] == "read_file"
        assert json.loads(call["function"]["arguments"]) == {"path": "README.md"}
        assert server.script_progress == 1

        second = json.loads(_post(server.base_url, tool_bearing))
        assert second["choices"][0]["message"]["content"] == "ORBIT-274"
        assert second["choices"][0]["finish_reason"] == "stop"
        assert server.script_progress == 2

        exhausted = json.loads(_post(server.base_url, tool_bearing))
        assert exhausted["choices"][0]["message"]["content"] == "Mock auxiliary response."
        assert server.script_exhausted == 1

        assert [response["script_index"] for response in server.responses] == [
            None,
            None,
            0,
            1,
            None,
        ]
        assert [response["script_exhausted"] for response in server.responses] == [
            False,
            False,
            False,
            False,
            True,
        ]
    finally:
        server.stop()

    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert len(records) == 5
    assert records[2]["body"] == tool_bearing


def test_scripted_stream_reassembles_tool_call_and_reports_usage(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    server = MockProviderServer(
        log_path,
        script=[
            ScriptedTurn(
                tool_calls=(
                    ScriptedToolCall(
                        "write_file",
                        {"path": "BENCH_NOTES.txt", "content": "loop-ok-341\n"},
                    ),
                )
            ),
            ScriptedTurn(content="written"),
        ],
        script_marker="SUITE-MARKER",
    ).start()
    try:
        request = {
            "model": "mock",
            "messages": [{"role": "user", "content": "SUITE-MARKER"}],
            "tools": [_tool("write_file")],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        body = _post(server.base_url, request)
        events = _events(body)
        calls = _streamed_tool_calls(body)
        assert any(
            choice.get("finish_reason") == "tool_calls"
            for event in events
            for choice in event.get("choices") or []
        )
        assert any(event.get("usage") for event in events)
        assert calls[0]["name"] == "write_file"
        assert json.loads(calls[0]["arguments"]) == {
            "path": "BENCH_NOTES.txt",
            "content": "loop-ok-341\n",
        }

        final_events = _events(_post(server.base_url, request))
        text = "".join(
            (choice.get("delta") or {}).get("content") or ""
            for event in final_events
            for choice in event.get("choices") or []
        )
        assert text == "written"
        assert server.script_progress == 2
    finally:
        server.stop()


def _record(sequence: int, body: dict) -> dict:
    return {
        "sequence": sequence,
        "request_id": f"chatcmpl-mock-{sequence}",
        "path": "/v1/chat/completions",
        "stream": bool(body.get("stream")),
        "body": body,
        "body_text": json.dumps(body, separators=(",", ":"), ensure_ascii=False),
    }


def _read_records() -> list[dict]:
    initial = {
        "model": "mock",
        "stream": True,
        "messages": [
            {"role": "system", "content": "You are a harness."},
            {"role": "user", "content": READ_TASK.prompt},
        ],
        "tools": [_tool()],
    }
    with_call = {
        **initial,
        "messages": [
            *initial["messages"],
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_mock_1_0",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "README.md"}),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_mock_1_0",
                "content": READ_TASK.workspace["README.md"],
            },
        ],
    }
    return [_record(1, initial), _record(2, with_call)]


def _responses() -> list[dict]:
    return [
        {
            "sequence": 1,
            "script_index": 0,
            "script_matched": True,
            "script_exhausted": False,
            "finish_reason": "tool_calls",
            "content": None,
            "tool_calls": [{"name": "read_file", "arguments": '{"path":"README.md"}'}],
            "output_text": '\nread_file\n{"path":"README.md"}',
        },
        {
            "sequence": 2,
            "script_index": 1,
            "script_matched": True,
            "script_exhausted": False,
            "finish_reason": "stop",
            "content": "ORBIT-274",
            "tool_calls": [],
            "output_text": "ORBIT-274",
        },
    ]


def _result() -> dict:
    return {
        "command": ["machina", "chat"],
        "exit_code": 0,
        "timed_out": False,
        "wall_seconds": 1.25,
        "stdout": "New session: abc\n\nORBIT-274\n",
        "stderr": "",
    }


def test_evaluate_task_passes_when_tool_loop_and_answer_are_intact(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text(READ_TASK.workspace["README.md"], encoding="utf-8")

    result = evaluate_task(
        READ_TASK,
        "machina",
        records=_read_records(),
        responses=_responses(),
        result=_result(),
        workspace=workspace,
    )

    assert result["status"] == "success"
    assert result["success"] is True
    assert result["reason"] is None
    assert all(result["checks"].values())
    assert result["request_count"] == 2
    assert result["script_requests"] == 2
    assert result["auxiliary_requests"] == 0
    assert result["final_answer"] == "ORBIT-274"
    assert result["input_tokens"] > 0
    assert result["output_tokens"] == sum(
        get_token_count(response["output_text"]) for response in _responses()
    )
    assert result["observed_tool_calls"][0]["name"] == "read_file"
    assert result["tool_results"][0]["content"] == READ_TASK.workspace["README.md"]


def test_evaluate_task_fails_on_missing_tool_result(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text(READ_TASK.workspace["README.md"], encoding="utf-8")
    records = _read_records()
    records[1]["body"]["messages"][-1]["content"] = "permission denied"
    records[1]["body_text"] = json.dumps(records[1]["body"], separators=(",", ":"))

    result = evaluate_task(
        READ_TASK,
        "machina",
        records=records,
        responses=_responses(),
        result=_result(),
        workspace=workspace,
    )

    assert result["status"] == "failure"
    assert result["success"] is False
    assert result["checks"]["expected_tool_results"] is False
    assert "ORBIT-274" in result["reason"]


def test_evaluate_task_fails_on_workspace_and_answer_mismatches(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text("wrong bytes", encoding="utf-8")
    result = evaluate_task(
        READ_TASK,
        "machina",
        records=_read_records(),
        responses=_responses(),
        result={**_result(), "stdout": "New session: abc\n\nWRONG-ANSWER\n"},
        workspace=workspace,
    )
    assert result["success"] is False
    assert result["checks"]["expected_workspace"] is False
    assert result["checks"]["expected_final_answer"] is False
    assert "workspace mismatch" in result["reason"]
    assert "ORBIT-274" in result["reason"]


def test_evaluate_task_fails_when_a_script_step_is_exhausted(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text(READ_TASK.workspace["README.md"], encoding="utf-8")
    responses = _responses()
    responses[0] = {**responses[0], "script_exhausted": True}

    result = evaluate_task(
        READ_TASK,
        "machina",
        records=_read_records(),
        responses=responses,
        result=_result(),
        workspace=workspace,
    )

    assert result["success"] is False
    assert result["checks"]["script_complete"] is False
    assert "exhausted=1" in result["reason"]


def test_evaluate_task_fails_when_the_expected_call_was_not_observed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text(READ_TASK.workspace["README.md"], encoding="utf-8")
    records = _read_records()
    records[1]["body"]["messages"][2]["tool_calls"][0]["function"]["name"] = "write_file"
    records[1]["body_text"] = json.dumps(records[1]["body"], separators=(",", ":"))

    result = evaluate_task(
        READ_TASK,
        "machina",
        records=records,
        responses=_responses(),
        result=_result(),
        workspace=workspace,
    )

    assert result["success"] is False
    assert result["checks"]["expected_tool_calls_observed"] is False
    assert result["checks"]["expected_tool_calls_served"] is True
    assert "observed tool call missing" in result["reason"]


def test_match_expectations_accepts_harness_aliases_and_argument_markers() -> None:
    ok, matched, missing = _match_expectations(
        READ_TASK.expected_calls,
        [{"name": "read", "arguments": '{"path":"README.md"}'}],
    )
    assert ok is True
    assert missing is None
    assert matched[0]["name"] == "read"

    ok, matched, missing = _match_expectations(
        READ_TASK.expected_calls,
        [{"name": "read", "arguments": '{"path":"OTHER.md"}'}],
    )
    assert ok is False
    assert matched == []
    assert missing == "read README.md"


def test_extract_final_answer_handles_both_harness_output_formats() -> None:
    opencode_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "step_start",
                    "part": {"type": "step-start"},
                }
            ),
            json.dumps(
                {
                    "type": "text",
                    "part": {"type": "text", "text": "ORBIT-"},
                }
            ),
            json.dumps(
                {
                    "type": "text",
                    "part": {"type": "text", "text": "274"},
                }
            ),
        ]
    )
    assert extract_final_answer("opencode", opencode_stdout) == "ORBIT-274"
    assert (
        extract_final_answer(
            "machina",
            "New session: abc\nFULL HOST mode active for this session.\n\nORBIT-274\n",
        )
        == "ORBIT-274"
    )


def _task_result(
    *, success: bool, input_tokens: int, output_tokens: int, requests: int, wall: float
) -> dict:
    return {
        "status": "success" if success else "failure",
        "success": success,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "request_count": requests,
        "script_requests": requests - 1,
        "auxiliary_requests": 1,
        "wall_seconds": wall,
    }


def _harnesses(machina_success: bool = True) -> dict:
    machina = {
        task.id: _task_result(
            success=machina_success,
            input_tokens=10,
            output_tokens=2,
            requests=3,
            wall=1.0,
        )
        for task in TASKS
    }
    opencode = {
        task.id: _task_result(
            success=True,
            input_tokens=20,
            output_tokens=1,
            requests=2,
            wall=2.0,
        )
        for task in TASKS
    }
    return {
        "machina": {"tasks": machina, "summary": _harness_summary(machina)},
        "opencode": {"tasks": opencode, "summary": _harness_summary(opencode)},
    }


def test_harness_summary_and_comparison_are_descriptive_totals() -> None:
    harnesses = _harnesses()
    summary = harnesses["machina"]["summary"]
    assert summary["tasks_total"] == len(TASKS)
    assert summary["tasks_successful"] == len(TASKS)
    assert summary["task_success_rate"] == 1.0
    assert summary["total_input_tokens"] == 10 * len(TASKS)
    assert summary["total_output_tokens"] == 2 * len(TASKS)
    assert summary["total_requests"] == 3 * len(TASKS)
    assert summary["total_wall_seconds"] == float(len(TASKS))

    comparison = _comparison(harnesses)
    assert comparison["tasks_compared"] == len(TASKS)
    assert comparison["totals"]["input_tokens_delta_machina_minus_opencode"] == (
        (10 - 20) * len(TASKS)
    )
    assert comparison["totals"]["output_tokens_delta_machina_minus_opencode"] == (
        (2 - 1) * len(TASKS)
    )
    assert comparison["totals"]["request_count_delta_machina_minus_opencode"] == (
        (3 - 2) * len(TASKS)
    )
    assert comparison["totals"]["wall_seconds_delta_machina_minus_opencode"] == (
        (1.0 - 2.0) * len(TASKS)
    )
    assert "not model quality" in comparison["interpretation"]


def test_suite_status_requires_every_task_to_succeed() -> None:
    assert suite_status(_harnesses()) == "ok"
    assert suite_status(_harnesses(machina_success=False)) == "failed"

    harnesses = _harnesses()
    harnesses["opencode"]["tasks"][TASKS[0].id]["status"] = "not_measured"
    harnesses["opencode"]["tasks"][TASKS[0].id]["success"] = False
    assert suite_status(harnesses) == "failed"


@pytest.mark.skipif(
    os.environ.get("MACHINA_H2H_LIVE") != "1",
    reason="set MACHINA_H2H_LIVE=1 to run the live two-harness suite",
)
def test_live_suite_measures_both_harnesses(tmp_path: Path) -> None:
    """Opt-in end-to-end run; loopback mock, throwaway databases, temp homes."""
    json_out = tmp_path / "suite.json"
    markdown_out = tmp_path / "suite.md"
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(token in key.upper() for token in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env["PYTHONPATH"] = str(ROOT)
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "bench_head_to_head_suite.py"),
            "--json-out",
            str(json_out),
            "--markdown-out",
            str(markdown_out),
            "--timeout",
            "120",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    report = json.loads(json_out.read_text())
    assert report["schema"] == "machina.head_to_head.suite.v1"
    assert report["status"] == "ok"
    assert report["suite"]["task_count"] == len(TASKS)
    for harness in ("machina", "opencode"):
        summary = report["harnesses"][harness]["summary"]
        assert summary["tasks_successful"] == len(TASKS), (
            harness,
            summary,
            report["harnesses"][harness]["tasks"],
        )
        for task in TASKS:
            result = report["harnesses"][harness]["tasks"][task.id]
            assert result["status"] == "success", (harness, task.id, result.get("reason"))
            assert all(result["checks"].values())
            assert result["request_count"] >= result["script_steps_expected"]
            assert result["input_tokens"] > 0
            assert result["output_tokens"] > 0
            assert result["wall_seconds"] > 0
    markdown = markdown_out.read_text()
    assert markdown.startswith("# Head-to-head suite:")
    assert "harness/tool-loop fidelity" in markdown
    assert "model quality" in markdown
    assert "win/loss ranking" in markdown
