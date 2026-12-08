#!/usr/bin/env python3
"""Zero-cost multi-task head-to-head suite: Machina vs OpenCode.

Both harnesses run the same fixed tasks against a deterministic, loopback-only
OpenAI-compatible mock. Each task has a scripted assistant response sequence
(optional tool call, then final answer), so the suite exercises real tool loops
without a paid provider and without contacting the network.

For every harness/task it records whether the harness executed the expected
tool call and surfaced the expected tool result, workspace change, or final
answer, plus total input tokens, total output tokens, request count, and wall
time. Token counts use Machina's canonical ``tiktoken`` ``cl100k_base`` counter.

"Success" in this report means only harness/tool-loop fidelity: the harness
accepted the scripted call, ran the tool, sent its result back, and produced
the expected answer or file. It says nothing about model quality, general task
ability, or cost savings.

Both processes get a fresh temporary HOME, config directory, state directory,
workspace, and (for each Machina task) a throwaway PostgreSQL database. No
developer credential file is read and no paid provider is called.

Run from the repository root:

    P=/path/to/.venv/bin/python
    PYTHONPATH=. $P tools/bench_head_to_head_suite.py

Exit status is ``0`` only when every task succeeds for both harnesses.
``--json-out`` and ``--markdown-out`` choose the report paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.bench_head_to_head import (  # noqa: E402  (path bootstrap)
    MOCK_MODEL,
    _base_env,
    _body_from_record,
    _body_text,
    _drop_database,
    _environment_info,
    _flatten_content,
    _provision_database,
    _run_capture,
    _tail,
    _token_count,
    _write_opencode_config,
)
from tools.mock_openai_provider import (  # noqa: E402  (path bootstrap)
    MockProviderServer,
    ScriptedToolCall,
    ScriptedTurn,
)

REPORT_SCHEMA = "machina.head_to_head.suite.v1"
DEFAULT_JSON_OUT = Path("docs/platform/HEAD_TO_HEAD_SUITE.json")
DEFAULT_MARKDOWN_OUT = Path("docs/platform/HEAD_TO_HEAD_SUITE.md")
DEFAULT_OPENCODE = Path.home() / ".opencode" / "bin" / "opencode"
HARNESSES = ("machina", "opencode")
SUCCESS_DEFINITION = (
    "A task succeeds only when the harness process exits cleanly, consumes every "
    "scripted step exactly once, sends the expected tool result back, leaves the "
    "expected workspace bytes, and prints the expected final answer marker. "
    "Success is harness/tool-loop fidelity, not model quality."
)


# ---------------------------------------------------------------------------
# Fixed task suite
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolCallExpectation:
    """One tool call the harness must execute, with harness-specific aliases."""

    names: tuple[str, ...]
    argument_markers: tuple[str, ...] = ()
    label: str = ""


@dataclass(frozen=True)
class TaskSpec:
    id: str
    title: str
    marker: str
    prompt: str
    workspace: dict[str, str]
    scripts: dict[str, tuple[ScriptedTurn, ...]]
    expected_calls: tuple[ToolCallExpectation, ...]
    expected_tool_results: tuple[str, ...] = ()
    expected_final_answer: tuple[str, ...] = ()
    expected_workspace: dict[str, str] = field(default_factory=dict)


README_TEXT = """# Head-to-Head Suite Fixture

Release code: ORBIT-274
"""
WRITE_SEED = "fixture\n"
WRITE_RESULT = "loop-ok-341\n"
SHELL_TOKEN = "H2H-SHELL-9Q2\n"

READ_TASK = TaskSpec(
    id="read_answer",
    title="Read a file and answer",
    marker="H2H-SUITE-READ-ANSWER",
    prompt=(
        "Read README.md and reply with the release code exactly. "
        "(benchmark task: H2H-SUITE-READ-ANSWER)"
    ),
    workspace={"README.md": README_TEXT},
    scripts={
        "machina": (
            ScriptedTurn(tool_calls=(ScriptedToolCall("read_file", {"path": "README.md"}),)),
            ScriptedTurn(content="ORBIT-274"),
        ),
        "opencode": (
            ScriptedTurn(tool_calls=(ScriptedToolCall("read", {"path": "README.md"}),)),
            ScriptedTurn(content="ORBIT-274"),
        ),
    },
    expected_calls=(ToolCallExpectation(("read_file", "read"), ("README.md",), "read README.md"),),
    expected_tool_results=("ORBIT-274",),
    expected_final_answer=("ORBIT-274",),
    expected_workspace={"README.md": README_TEXT},
)

WRITE_TASK = TaskSpec(
    id="write_file",
    title="Create a file",
    marker="H2H-SUITE-WRITE-FILE",
    prompt=(
        'Create BENCH_NOTES.txt containing exactly the line "loop-ok-341". '
        "Then reply with the word written. (benchmark task: H2H-SUITE-WRITE-FILE)"
    ),
    workspace={"seed.txt": WRITE_SEED},
    scripts={
        "machina": (
            ScriptedTurn(
                tool_calls=(
                    ScriptedToolCall(
                        "write_file",
                        {"path": "BENCH_NOTES.txt", "content": WRITE_RESULT},
                    ),
                )
            ),
            ScriptedTurn(content="written"),
        ),
        "opencode": (
            ScriptedTurn(
                tool_calls=(
                    ScriptedToolCall(
                        "write",
                        {"path": "BENCH_NOTES.txt", "content": WRITE_RESULT},
                    ),
                )
            ),
            ScriptedTurn(content="written"),
        ),
    },
    expected_calls=(
        ToolCallExpectation(
            ("write_file", "write"),
            ("BENCH_NOTES.txt", "loop-ok-341"),
            "write BENCH_NOTES.txt",
        ),
    ),
    expected_final_answer=("written",),
    expected_workspace={"seed.txt": WRITE_SEED, "BENCH_NOTES.txt": WRITE_RESULT},
)

SHELL_TASK = TaskSpec(
    id="shell_answer",
    title="Run a shell command and use its output",
    marker="H2H-SUITE-SHELL-ANSWER",
    prompt=(
        'Run the shell command "cat RUN_TOKEN.txt" and reply with its output '
        "exactly. (benchmark task: H2H-SUITE-SHELL-ANSWER)"
    ),
    workspace={"RUN_TOKEN.txt": SHELL_TOKEN},
    scripts={
        "machina": (
            ScriptedTurn(
                tool_calls=(ScriptedToolCall("terminal", {"command": "cat RUN_TOKEN.txt"}),)
            ),
            ScriptedTurn(content="H2H-SHELL-9Q2"),
        ),
        "opencode": (
            ScriptedTurn(tool_calls=(ScriptedToolCall("shell", {"command": "cat RUN_TOKEN.txt"}),)),
            ScriptedTurn(content="H2H-SHELL-9Q2"),
        ),
    },
    expected_calls=(
        ToolCallExpectation(
            ("terminal", "shell"),
            ("cat RUN_TOKEN.txt",),
            "run cat RUN_TOKEN.txt",
        ),
    ),
    expected_tool_results=("H2H-SHELL-9Q2",),
    expected_final_answer=("H2H-SHELL-9Q2",),
    expected_workspace={"RUN_TOKEN.txt": SHELL_TOKEN},
)

TASKS: tuple[TaskSpec, ...] = (READ_TASK, WRITE_TASK, SHELL_TASK)


# ---------------------------------------------------------------------------
# Output parsing and task evaluation
# ---------------------------------------------------------------------------


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def extract_final_answer(harness: str, stdout: str) -> str:
    """Recover the final assistant text printed by each harness."""
    if harness == "opencode":
        texts: list[str] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or event.get("type") != "text":
                continue
            part = event.get("part")
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(part["text"])
        if texts:
            return "".join(texts).strip()
        return stdout.strip()
    lines = [
        line
        for line in stdout.splitlines()
        if not line.startswith("New session: ")
        and not line.startswith("Session ID: ")
        and not line.startswith("FULL HOST mode active")
    ]
    return "\n".join(lines).strip()


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return _flatten_content(content)


def collect_observed_tool_calls(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unique assistant tool calls in first-seen order.

    Harnesses replay earlier messages on every request, so calls are deduped by
    id (or name plus arguments when a harness omits ids).
    """
    observed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        body = _body_from_record(record)
        messages = body.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            calls = message.get("tool_calls")
            if not isinstance(calls, list):
                continue
            for call in calls:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                if isinstance(function, dict):
                    name = function.get("name")
                    arguments = function.get("arguments")
                else:
                    name = call.get("name")
                    arguments = call.get("arguments")
                if not isinstance(name, str) or not name:
                    continue
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, separators=(",", ":"), ensure_ascii=False)
                key = str(call.get("id") or f"{name}\x00{arguments}")
                if key in seen:
                    continue
                seen.add(key)
                observed.append(
                    {
                        "sequence": record.get("sequence"),
                        "call_id": call.get("id"),
                        "name": name,
                        "arguments": arguments,
                    }
                )
    return observed


def collect_tool_results(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool/function result messages in request history."""
    results: list[dict[str, Any]] = []
    for record in records:
        body = _body_from_record(record)
        messages = body.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role not in ("tool", "function"):
                continue
            results.append(
                {
                    "sequence": record.get("sequence"),
                    "role": role,
                    "content": _message_text(message)[:2_000],
                }
            )
    return results


def _match_expectations(
    expectations: tuple[ToolCallExpectation, ...],
    calls: list[dict[str, Any]],
) -> tuple[bool, list[dict[str, Any]], str | None]:
    """Match expected calls in order against distinct observed calls."""
    remaining = list(calls)
    matched: list[dict[str, Any]] = []
    for expectation in expectations:
        found: dict[str, Any] | None = None
        for index, call in enumerate(remaining):
            if call["name"] not in expectation.names:
                continue
            arguments = str(call.get("arguments") or "")
            if all(marker in arguments for marker in expectation.argument_markers):
                found = remaining.pop(index)
                break
        if found is None:
            return False, matched, expectation.label or ", ".join(expectation.names)
        matched.append(
            {
                "label": expectation.label,
                "name": found["name"],
                "arguments": found["arguments"],
            }
        )
    return True, matched, None


def _served_tool_calls(responses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for response in responses:
        if response.get("script_index") is None:
            continue
        for call in response.get("tool_calls") or []:
            if isinstance(call, dict):
                calls.append(call)
    return calls


def evaluate_task(
    task: TaskSpec,
    harness: str,
    *,
    records: list[dict[str, Any]],
    responses: list[dict[str, Any]],
    result: dict[str, Any] | None,
    workspace: Path,
    not_measured_reason: str | None = None,
) -> dict[str, Any]:
    """Score one harness/task run against the fixed scripted expectations."""
    count, _basis = _token_count()
    command = result["command"] if result else []
    exit_code = result["exit_code"] if result else None
    timed_out = bool(result["timed_out"]) if result else False
    wall_seconds = result["wall_seconds"] if result else None
    stdout = result["stdout"] if result else ""
    stderr = result["stderr"] if result else ""

    if result is None:
        status = "not_measured"
    else:
        status = "failure"

    script_steps_expected = len(task.scripts[harness])
    script_steps_served = sum(
        1 for response in responses if response.get("script_index") is not None
    )
    script_exhausted = sum(1 for response in responses if response.get("script_exhausted"))
    script_requests = sum(1 for response in responses if response.get("script_matched"))
    auxiliary_requests = max(0, len(responses) - script_requests)

    observed_calls = collect_observed_tool_calls(records)
    served_calls = _served_tool_calls(responses)
    observed_ok, observed_matched, missing_observed = _match_expectations(
        task.expected_calls, observed_calls
    )
    served_ok, served_matched, missing_served = _match_expectations(
        task.expected_calls, served_calls
    )
    tool_results = collect_tool_results(records)
    missing_results = [
        marker
        for marker in task.expected_tool_results
        if not any(marker in item["content"] for item in tool_results)
    ]
    tool_results_ok = not missing_results
    tool_results_present = bool(tool_results) if task.expected_calls else True

    workspace_checks: list[dict[str, Any]] = []
    if result is not None:
        for relative, expected in task.expected_workspace.items():
            path = workspace / relative
            actual_sha = _file_sha256(path)
            expected_sha = _sha256_text(expected)
            workspace_checks.append(
                {
                    "path": relative,
                    "ok": actual_sha == expected_sha,
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                }
            )
    workspace_ok = bool(result is not None and all(check["ok"] for check in workspace_checks))

    final_answer = extract_final_answer(harness, stdout)
    missing_final = [marker for marker in task.expected_final_answer if marker not in final_answer]
    final_answer_ok = bool(final_answer.strip()) and not missing_final

    process_ok = bool(result is not None and exit_code == 0 and not timed_out)
    script_ok = (
        script_steps_served == script_steps_expected
        and script_exhausted == 0
        and script_requests == script_steps_expected
    )

    checks = {
        "process_ok": process_ok,
        "script_complete": script_ok,
        "expected_tool_calls_observed": observed_ok,
        "expected_tool_calls_served": served_ok,
        "tool_result_message_present": tool_results_present,
        "expected_tool_results": tool_results_ok,
        "expected_workspace": workspace_ok,
        "expected_final_answer": final_answer_ok,
    }
    success = all(checks.values())
    if result is not None and success:
        status = "success"

    input_tokens = sum(
        int(count(_body_text(record, _body_from_record(record)))) for record in records
    )
    output_tokens = sum(
        int(count(str(response.get("output_text") or ""))) for response in responses
    )
    request_summaries: list[dict[str, Any]] = []
    for record in records:
        body = _body_from_record(record)
        request_summaries.append(
            {
                "sequence": record.get("sequence"),
                "stream": bool(body.get("stream")),
                "message_count": len(body.get("messages") or []),
                "tool_count": len(body.get("tools") or []),
                "input_tokens": int(count(_body_text(record, body))),
            }
        )

    reason = not_measured_reason
    if result is not None and not success:
        failures: list[str] = []
        if not process_ok:
            failures.append("process did not exit cleanly")
        if not script_ok:
            failures.append(
                f"script steps {script_steps_served}/{script_steps_expected}, "
                f"exhausted={script_exhausted}, script_requests={script_requests}"
            )
        if not observed_ok:
            failures.append(f"observed tool call missing: {missing_observed}")
        if not served_ok:
            failures.append(f"served tool call missing: {missing_served}")
        if not tool_results_present:
            failures.append("no tool result message observed")
        if not tool_results_ok:
            failures.append(f"tool result missing: {', '.join(missing_results)}")
        if not workspace_ok:
            failed_paths = [check["path"] for check in workspace_checks if not check["ok"]]
            failures.append(f"workspace mismatch: {', '.join(failed_paths)}")
        if not final_answer_ok:
            failures.append(
                "final answer missing: "
                + (", ".join(missing_final) if missing_final else "(empty output)")
            )
        reason = "; ".join(failures)

    return {
        "task": task.id,
        "harness": harness,
        "status": status,
        "success": success,
        "reason": reason,
        "checks": checks,
        "command": command,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "wall_seconds": wall_seconds,
        "request_count": len(records),
        "script_requests": script_requests,
        "auxiliary_requests": auxiliary_requests,
        "script_steps_expected": script_steps_expected,
        "script_steps_served": script_steps_served,
        "script_exhausted": script_exhausted,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "requests": request_summaries,
        "observed_tool_calls": observed_calls,
        "served_tool_calls": served_calls,
        "matched_observed_calls": observed_matched,
        "matched_served_calls": served_matched,
        "tool_results": tool_results,
        "workspace_checks": workspace_checks,
        "final_answer": final_answer,
        "stdout_tail": _tail(stdout),
        "stderr_tail": _tail(stderr),
    }


def _not_measured_task(
    task: TaskSpec, harness: str, reason: str, *, command: list[str] | None = None
) -> dict[str, Any]:
    return evaluate_task(
        task,
        harness,
        records=[],
        responses=[],
        result=None,
        workspace=Path(),
        not_measured_reason=reason,
    ) | {"command": command or []}


# ---------------------------------------------------------------------------
# Summaries and comparison
# ---------------------------------------------------------------------------


def _harness_summary(tasks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    measured = [result for result in tasks.values() if result["status"] != "not_measured"]
    successful = [result for result in tasks.values() if result["success"]]
    walls = [
        float(result["wall_seconds"]) for result in measured if result["wall_seconds"] is not None
    ]
    return {
        "tasks_total": len(tasks),
        "tasks_measured": len(measured),
        "tasks_successful": len(successful),
        "task_success_rate": round(len(successful) / len(tasks), 4) if tasks else 0.0,
        "total_input_tokens": sum(int(result["input_tokens"]) for result in measured),
        "total_output_tokens": sum(int(result["output_tokens"]) for result in measured),
        "total_requests": sum(int(result["request_count"]) for result in measured),
        "total_script_requests": sum(int(result["script_requests"]) for result in measured),
        "total_auxiliary_requests": sum(int(result["auxiliary_requests"]) for result in measured),
        "total_wall_seconds": round(sum(walls), 3),
        "mean_wall_seconds": round(sum(walls) / len(walls), 3) if walls else None,
    }


def suite_status(harnesses: dict[str, Any]) -> str:
    """``ok`` only when every task succeeded for every harness."""
    successful = all(
        harnesses[harness]["tasks"][task.id]["status"] == "success"
        for harness in HARNESSES
        for task in TASKS
    )
    return "ok" if successful else "failed"


def _comparison(harnesses: dict[str, Any]) -> dict[str, Any]:
    per_task: list[dict[str, Any]] = []
    comparable_input = 0
    comparable_output = 0
    comparable_requests = 0
    comparable_wall = 0.0
    compared = 0
    for task in TASKS:
        machina = harnesses["machina"]["tasks"][task.id]
        opencode = harnesses["opencode"]["tasks"][task.id]
        both = machina["status"] != "not_measured" and opencode["status"] != "not_measured"
        row: dict[str, Any] = {
            "task": task.id,
            "comparable": both,
            "machina_success": machina["success"],
            "opencode_success": opencode["success"],
        }
        if both:
            input_delta = int(machina["input_tokens"]) - int(opencode["input_tokens"])
            output_delta = int(machina["output_tokens"]) - int(opencode["output_tokens"])
            request_delta = int(machina["request_count"]) - int(opencode["request_count"])
            wall_delta = round(
                float(machina["wall_seconds"] or 0.0) - float(opencode["wall_seconds"] or 0.0),
                3,
            )
            row.update(
                {
                    "input_tokens_delta_machina_minus_opencode": input_delta,
                    "output_tokens_delta_machina_minus_opencode": output_delta,
                    "request_count_delta_machina_minus_opencode": request_delta,
                    "wall_seconds_delta_machina_minus_opencode": wall_delta,
                }
            )
            comparable_input += input_delta
            comparable_output += output_delta
            comparable_requests += request_delta
            comparable_wall += wall_delta
            compared += 1
        per_task.append(row)
    return {
        "tasks_compared": compared,
        "per_task": per_task,
        "totals": {
            "input_tokens_delta_machina_minus_opencode": comparable_input if compared else None,
            "output_tokens_delta_machina_minus_opencode": comparable_output if compared else None,
            "request_count_delta_machina_minus_opencode": comparable_requests if compared else None,
            "wall_seconds_delta_machina_minus_opencode": round(comparable_wall, 3)
            if compared
            else None,
        },
        "interpretation": (
            "Descriptive harness overhead only. Success is scripted tool-loop "
            "fidelity, not model quality, general cost savings, or a win/loss ranking."
        ),
    }


# ---------------------------------------------------------------------------
# Isolated runs
# ---------------------------------------------------------------------------


def _machina_env(base_env: dict[str, str], root: Path, mock_url: str) -> dict[str, str]:
    env = {
        **base_env,
        "MACHINA_HOME": str(root / "machina-home"),
        "MACHINA_ENV_FILE": str(root / "empty.env"),
        "MACHINA_DB_MANAGE": "0",
        "MACHINA_DB_BACKEND": "existing",
        "MACHINA_AUTO_UPDATE": "0",
        "MACHINA_DISABLE_CONNECTOR_AUTOCONNECT": "1",
        "MACHINA_WORKSPACE_ROOT": str(root / "workspace"),
        "CUSTOM_BASE_URL": f"{mock_url}/v1",
        "CUSTOM_API_KEY": "dummy",
        "PYTHONPATH": str(REPO_ROOT),
    }
    (root / "empty.env").write_text("", encoding="utf-8")
    (root / "machina-home").mkdir(parents=True, exist_ok=True)
    return env


def _opencode_env(base_env: dict[str, str], config_path: Path) -> dict[str, str]:
    return {
        **base_env,
        "MOCK_API_KEY": "dummy",
        "OPENCODE_CONFIG": str(config_path),
        "OPENCODE_CONFIG_DIR": str(config_path.parent),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
    }


def _harness_command(
    harness: str, *, python: Path, opencode_bin: Path, prompt: str, task: TaskSpec
) -> list[str]:
    if harness == "machina":
        return [
            str(python),
            "-m",
            "machina",
            "chat",
            "--provider",
            "custom",
            "--model",
            MOCK_MODEL,
            "--quiet",
            "--mode",
            "full",
            prompt,
        ]
    return [
        str(opencode_bin),
        "run",
        "--standalone",
        "--format",
        "json",
        "--model",
        f"{MOCK_MODEL}/{MOCK_MODEL}",
        "--title",
        f"Head-to-head suite: {task.id}",
        "--log-level",
        "warn",
        "--auto",
        prompt,
    ]


def _write_workspace(workspace: Path, files: dict[str, str]) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    for relative, text in files.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_task(
    task: TaskSpec,
    harness: str,
    *,
    suite_root: Path,
    args: argparse.Namespace,
) -> dict[str, Any]:
    opencode_bin = Path(args.opencode_bin).expanduser()
    python = Path(args.python)
    if harness == "machina" and args.skip_machina:
        return _not_measured_task(task, harness, "skipped by --skip-machina")
    if harness == "opencode" and args.skip_opencode:
        return _not_measured_task(task, harness, "skipped by --skip-opencode")
    if harness == "opencode" and not opencode_bin.exists():
        return _not_measured_task(task, harness, f"OpenCode binary not found: {opencode_bin}")

    run_root = suite_root / "runs" / f"{harness}-{task.id}"
    if run_root.exists():
        shutil.rmtree(run_root)
    workspace = run_root / "workspace"
    _write_workspace(workspace, task.workspace)

    mock = MockProviderServer(
        run_root / "requests.jsonl",
        model=MOCK_MODEL,
        script=task.scripts[harness],
        script_marker=task.marker,
    ).start()
    base_env = _base_env(run_root, workspace)
    database: dict[str, Any] = {"ok": True, "created": False, "mode": "not-used"}
    database_cleanup: dict[str, Any] = {"dropped": False, "reason": "not attempted"}
    result: dict[str, Any] | None = None
    not_measured_reason: str | None = None
    command: list[str] = []
    try:
        if harness == "machina":
            machina_env = _machina_env(base_env, run_root, mock.base_url)
            database = _provision_database(
                run_root,
                python=python,
                custom_url=args.database_url,
                workspace=workspace,
                env=machina_env,
                timeout=args.timeout,
            )
            database["mode"] = "supplied" if args.database_url else "throwaway"
            if not database.get("ok"):
                not_measured_reason = "database unavailable: " + str(
                    database.get("error") or "unknown error"
                )
            else:
                command = _harness_command(
                    harness,
                    python=python,
                    opencode_bin=opencode_bin,
                    prompt=task.prompt,
                    task=task,
                )
                result = _run_capture(
                    command,
                    cwd=workspace,
                    env={**machina_env, "DATABASE_URL": str(database["dsn"])},
                    timeout=args.timeout,
                )
        else:
            config_path = _write_opencode_config(run_root, mock.base_url)
            command = _harness_command(
                harness,
                python=python,
                opencode_bin=opencode_bin,
                prompt=task.prompt,
                task=task,
            )
            result = _run_capture(
                command,
                cwd=workspace,
                env=_opencode_env(base_env, config_path),
                timeout=args.timeout,
            )
    finally:
        mock.stop()

    records = list(mock.records)
    responses = list(mock.responses)
    evaluation = evaluate_task(
        task,
        harness,
        records=records,
        responses=responses,
        result=result,
        workspace=workspace,
        not_measured_reason=not_measured_reason,
    )
    evaluation["database"] = {
        "mode": database.get("mode"),
        "created": bool(database.get("created")),
        "name": database.get("name"),
        "ok": bool(database.get("ok")),
        "error": database.get("error"),
    }

    keep = bool(args.keep_temp or args.workdir) or evaluation["status"] != "success"
    if not keep:
        database_cleanup = _drop_database(run_root, database)
        if database_cleanup.get("dropped") is False and database.get("created"):
            keep = True
        else:
            shutil.rmtree(run_root, ignore_errors=True)
    evaluation["artifacts"] = {
        "run_root": str(run_root) if keep else None,
        "request_log": str(run_root / "requests.jsonl") if keep else None,
        "database_cleanup": database_cleanup,
    }
    return evaluation


def run_suite(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Path]]:
    started = time.time()
    generated_at = datetime.now(UTC).isoformat()
    suite_root = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="machina-h2h-suite-")).resolve()
    )
    if args.workdir:
        if suite_root.exists() and any(suite_root.iterdir()):
            raise SystemExit(f"--workdir must be empty (or absent): {suite_root}")
        suite_root.mkdir(parents=True, exist_ok=True)
    else:
        suite_root.mkdir(parents=True, exist_ok=True)
    (suite_root / "runs").mkdir(parents=True, exist_ok=True)
    (suite_root / "probe-workspace").mkdir(parents=True, exist_ok=True)

    _, tokenizer_basis = _token_count()
    environment = _environment_info(
        Path(args.opencode_bin).expanduser(),
        root=suite_root / "probe",
        workspace=suite_root / "probe-workspace",
        mock_url="127.0.0.1 (ephemeral port per task)",
    )
    environment.update(
        {
            "suite_tasks": len(TASKS),
            "database_mode": "supplied"
            if args.database_url
            else "throwaway PostgreSQL database per Machina task",
            "harness_timeout_seconds": args.timeout,
        }
    )

    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "status": "failed",
        "generated_at": generated_at,
        "duration_seconds": None,
        "suite": {
            "task_count": len(TASKS),
            "tasks": [
                {
                    "id": task.id,
                    "title": task.title,
                    "marker": task.marker,
                    "prompt": task.prompt,
                    "initial_workspace": {
                        name: _sha256_text(text) for name, text in task.workspace.items()
                    },
                    "expected_calls": [
                        {
                            "names": list(expectation.names),
                            "argument_markers": list(expectation.argument_markers),
                            "label": expectation.label,
                        }
                        for expectation in task.expected_calls
                    ],
                    "expected_tool_results": list(task.expected_tool_results),
                    "expected_final_answer": list(task.expected_final_answer),
                    "expected_workspace": {
                        name: _sha256_text(text) for name, text in task.expected_workspace.items()
                    },
                    "script_steps": {harness: len(task.scripts[harness]) for harness in HARNESSES},
                }
                for task in TASKS
            ],
        },
        "method": {
            "scope": "deterministic scripted multi-step tool loops",
            "provider": "local OpenAI-compatible mock (loopback only)",
            "script_selection": (
                "script steps are served only to tool-bearing requests containing "
                "the task marker; auxiliary requests receive fallback text and do "
                "not consume a step"
            ),
            "streaming": "SSE when the harness requests it; non-streaming otherwise",
            "approvals": (
                "Machina --mode full and OpenCode --auto keeps the scripted calls "
                "unblocked; approval behavior is not tested and the script touches "
                "only the isolated task workspace"
            ),
            "tokenizer": tokenizer_basis,
            "success_definition": SUCCESS_DEFINITION,
            "database": (
                "supplied PostgreSQL database"
                if args.database_url
                else "throwaway PostgreSQL database per Machina task"
            ),
            "wall_time": "harness subprocess wall time; database provisioning excluded",
            "input_tokens": (
                "sum of exact wire-body token counts for every chat request observed "
                "during the task, including tool results and auxiliary calls"
            ),
            "output_tokens": (
                "sum of scripted assistant content plus tool-call name/argument text "
                "for every response served during the task"
            ),
        },
        "environment": environment,
        "harnesses": {harness: {"tasks": {}, "summary": {}} for harness in HARNESSES},
        "comparison": None,
        "caveats": [
            "The mock is scripted, so no model reasoning, planning, or answer "
            "selection is measured. Success is harness/tool-loop fidelity only.",
            "Tool names and arguments are harness-specific even when task intent is "
            "identical (for example read_file/read and terminal/shell).",
            "Input tokens include harness system prompts, tool schemas, replayed "
            "history, tool results, and auxiliary requests such as titles or memory "
            "extraction. Auxiliary requests are counted but never consume a script "
            "step.",
            "Output tokens count the scripted assistant text and tool-call "
            "name/arguments served by the mock, not provider-native usage.",
            "Wall time is the harness subprocess only; database creation and schema "
            "initialization are excluded. It includes process startup and tool "
            "execution, varies with machine load, and is not a latency benchmark.",
            "Token counts use cl100k_base as a shared proxy, not either provider's "
            "native tokenizer.",
            "Harness versions, configuration, built-in instructions, and tool sets "
            "are part of the measured surface; compare rows within one report and "
            "rerun on the target machine.",
            "This is not a model-quality benchmark, a cost-savings claim, or a win/loss ranking.",
        ],
        "artifacts": {"suite_root": None, "runs": []},
    }

    for harness in HARNESSES:
        for task in TASKS:
            task_result = run_task(task, harness, suite_root=suite_root, args=args)
            report["harnesses"][harness]["tasks"][task.id] = task_result
            artifact = task_result.get("artifacts") or {}
            if artifact.get("run_root"):
                report["artifacts"]["runs"].append(
                    {
                        "harness": harness,
                        "task": task.id,
                        "run_root": artifact["run_root"],
                    }
                )
        report["harnesses"][harness]["summary"] = _harness_summary(
            report["harnesses"][harness]["tasks"]
        )

    report["comparison"] = _comparison(report["harnesses"])
    report["status"] = suite_status(report["harnesses"])
    report["duration_seconds"] = round(time.time() - started, 3)

    if (
        not args.keep_temp
        and not args.workdir
        and report["status"] == "ok"
        and not report["artifacts"]["runs"]
    ):
        shutil.rmtree(suite_root, ignore_errors=True)
    else:
        report["artifacts"]["suite_root"] = str(suite_root)
    return report, {
        "json_out": Path(args.json_out),
        "markdown_out": Path(args.markdown_out),
    }


# ---------------------------------------------------------------------------
# Report renderers
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.3f}"
    return str(value)


def _check_summary(result: dict[str, Any]) -> str:
    if result["status"] == "success":
        return "all checks"
    failures = [name for name, ok in result["checks"].items() if not ok]
    if not failures:
        return "—"
    return ", ".join(name.replace("_", " ") for name in failures)


def render_markdown(report: dict[str, Any], *, json_path: Path, markdown_path: Path) -> str:
    env = report["environment"]
    harnesses = report["harnesses"]
    lines: list[str] = [
        "# Head-to-head suite: scripted tool-loop fidelity",
        "",
        "This page records a reproducible, zero-cost multi-task comparison of "
        "Machina and OpenCode running identical tasks through real tool loops. "
        "Both harnesses use the same local OpenAI-compatible mock, the same task "
        "prompts, and equivalent fresh workspaces. The mock plays a deterministic "
        "scripted response sequence; no paid provider is contacted and no external "
        "network call is made.",
        "",
        f"Status: **{report['status']}**. Generated {report['generated_at']}.",
        "",
        '> **What "success" means here:** only that the harness executed the '
        "expected scripted tool call, sent the tool result back, produced the "
        "expected file or final-answer marker, and consumed the script exactly once. "
        "This is a harness/tool-loop fidelity check. It is **not** a measure of "
        "model quality, answer quality, general task ability, cost savings, or a "
        "win/loss ranking between products.",
        "",
        "For the single-request overhead benchmark, see [HEAD_TO_HEAD.md](HEAD_TO_HEAD.md).",
        "",
        "## Fixed tasks",
        "",
        "| Task | Prompt | Script steps | Expected tool call | Expected result |",
        "| --- | --- | ---: | --- | --- |",
    ]
    for task in report["suite"]["tasks"]:
        call = task["expected_calls"][0] if task["expected_calls"] else None
        call_text = (
            f"`{call['label']}` ({', '.join(f'`{name}`' for name in call['names'])})"
            if call
            else "—"
        )
        result_text = []
        if task["expected_tool_results"]:
            result_text.append("tool output")
        if task["expected_workspace"]:
            result_text.append("workspace bytes")
        if task["expected_final_answer"]:
            result_text.append("final answer")
        steps = ", ".join(f"{harness}: {count}" for harness, count in task["script_steps"].items())
        lines.append(
            f"| `{task['id']}` — {task['title']} | `{task['prompt']}` | {steps} | "
            f"{call_text} | {', '.join(result_text) or '—'} |"
        )
    lines += [
        "",
        "Each task starts in a fresh workspace with the same bytes for both "
        "harnesses. The script is one optional tool-call turn followed by one "
        "final-answer turn. Harness-specific tool names are used because the APIs "
        "differ (`read_file`/`read`, `write_file`/`write`, `terminal`/`shell`).",
        "",
        "## Method",
        "",
        f"- Provider: loopback-only mock at `{env['mock_provider_url']}`; model id `{MOCK_MODEL}`.",
        "- Script selection: a step is served only to a tool-bearing request "
        "containing the task marker. Auxiliary calls (session titles, memory "
        "extraction) receive fallback text and are counted in totals but never "
        "consume a script step.",
        "- Streaming: SSE when the harness requests it; a normal JSON completion "
        "otherwise. Both paths carry the same scripted tool calls.",
        "- Approvals: Machina runs with `--mode full`; OpenCode runs with `--auto`. "
        "This keeps the scripted tool calls unblocked; the suite does not test "
        "approval behavior, and both are scripted to touch only the isolated task "
        "workspace.",
        "- Success checks per harness/task: clean process exit, exact script "
        "consumption, expected tool call observed in history and served by the "
        "mock, expected tool result present, expected workspace bytes, and expected "
        "final-answer marker.",
        f"- Token basis: `{report['method']['tokenizer']}` via "
        "`machina.core.assembler.get_token_count`; a shared proxy, not a native "
        "tokenizer for either provider.",
        f"- Isolation: fresh HOME, XDG directories, config, workspace, and mock "
        f"per harness/task; {report['method']['database']}.",
        "- Wall time: harness subprocess wall time only; database provisioning and "
        "schema initialization are excluded.",
        "",
        "### Environment",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Platform | {env['platform']} |",
        f"| Python | {env['python']} |",
        f"| Machina | {env['machina_version']} (git `{_fmt(env['machina_git_revision'])}`) |",
        f"| OpenCode | {env['opencode_version']} |",
        f"| OpenCode binary | `{env['opencode_binary']}` |",
        f"| Suite tasks | {env['suite_tasks']} |",
        f"| Database | {env['database_mode']} |",
        f"| Per-task timeout | {_fmt(env['harness_timeout_seconds'])} s |",
        "",
        "## Per-task results",
        "",
        "| Harness | Task | Status | Input tokens | Output tokens | Requests "
        "(script/aux) | Wall (s) | Failed checks |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for harness in HARNESSES:
        for task in TASKS:
            result = harnesses[harness]["tasks"][task.id]
            lines.append(
                f"| {harness} | `{task.id}` | {result['status']} | "
                f"{_fmt(result['input_tokens'])} | {_fmt(result['output_tokens'])} | "
                f"{_fmt(result['request_count'])} "
                f"({_fmt(result['script_requests'])}/{_fmt(result['auxiliary_requests'])}) | "
                f"{_fmt(result['wall_seconds'])} | {_check_summary(result)} |"
            )
    lines += [
        "",
        "Request counts distinguish scripted tool-loop requests from auxiliary "
        "model calls. A success requires exactly one request per scripted step and "
        "zero exhausted steps; auxiliary requests are reported but allowed.",
        "",
        "## Summary",
        "",
        "| Harness | Tasks successful | Success rate | Input tokens | Output tokens | "
        "Requests | Script / auxiliary | Wall (s) | Mean task (s) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for harness in HARNESSES:
        summary = harnesses[harness]["summary"]
        lines.append(
            f"| {harness} | {summary['tasks_successful']}/{summary['tasks_total']} | "
            f"{summary['task_success_rate']:.0%} | {_fmt(summary['total_input_tokens'])} | "
            f"{_fmt(summary['total_output_tokens'])} | {_fmt(summary['total_requests'])} | "
            f"{_fmt(summary['total_script_requests'])} / "
            f"{_fmt(summary['total_auxiliary_requests'])} | "
            f"{_fmt(summary['total_wall_seconds'])} | {_fmt(summary['mean_wall_seconds'])} |"
        )
    lines += [
        "",
        "## Difference (descriptive only)",
        "",
    ]
    comparison = report.get("comparison") or {}
    totals = comparison.get("totals") or {}
    if comparison.get("tasks_compared"):
        lines += [
            f"Across {comparison['tasks_compared']} comparable task(s), Machina minus "
            f"OpenCode: input tokens {_fmt(totals.get('input_tokens_delta_machina_minus_opencode'))}, "
            f"output tokens {_fmt(totals.get('output_tokens_delta_machina_minus_opencode'))}, "
            f"requests {_fmt(totals.get('request_count_delta_machina_minus_opencode'))}, "
            f"wall time {_fmt(totals.get('wall_seconds_delta_machina_minus_opencode'))} s.",
            "",
            "These are harness-overhead deltas under a fixed script. A positive "
            "number means Machina used or took more, not that either harness is "
            "better. The scripted success columns are fidelity checks, not a score.",
        ]
    else:
        lines.append("No task was measured by both harnesses; no difference is reported.")
    lines += [
        "",
        "## What is and is not comparable",
        "",
        "Comparable:",
        "",
        "- Task prompts, initial workspace bytes, model id, mock behavior, tokenizer, "
        "and platform are identical across the two harnesses.",
        "- The scripts perform the same semantic steps in each harness; only the "
        "harness-specific tool names and argument conventions differ.",
        "- Token counts come from the actual wire request bodies and the actual "
        "responses the mock served, not estimates from harness output.",
        "",
        "Not comparable (and not claimed):",
        "",
        "- Model quality, answer correctness beyond the expected marker, reasoning, "
        "planning, or general task success.",
        "- Real-provider cost, latency, throughput, cache behavior, or native token "
        "accounting. `cl100k_base` is a shared proxy.",
        "- Native tool quality. The suite checks that the harness can execute a "
        "scripted call and carry its result forward, not that a model chose the "
        "right call.",
        "- Different harness versions, user configurations, installed "
        "skills/plugins/MCP servers, or repository instructions.",
        "- Cross-machine absolutes. Rerun on the target machine for a like-for-like comparison.",
        "",
        "## Caveats",
        "",
    ]
    lines += [f"- {caveat}" for caveat in report["caveats"]]
    lines += [
        "",
        "## Reproduce",
        "",
        "```sh",
        "cd <machina checkout>",
        "P=/path/to/.venv/bin/python",
        "PYTHONPATH=. $P tools/bench_head_to_head_suite.py",
        "```",
        "",
        "The opt-in live test is gated behind `MACHINA_H2H_LIVE=1`:",
        "",
        "```sh",
        "MACHINA_H2H_LIVE=1 PYTHONPATH=. $P -m pytest tests/test_head_to_head_suite.py -q",
        "```",
        "",
        f"Artifacts: `{json_path}` (machine-readable) and `{markdown_path}` (this page).",
        "",
    ]

    failures = [
        (harness, task.id, harnesses[harness]["tasks"][task.id])
        for harness in HARNESSES
        for task in TASKS
        if harnesses[harness]["tasks"][task.id]["status"] != "success"
    ]
    if failures:
        lines += ["## Failure detail", ""]
        for harness, task_id, result in failures:
            lines += [
                f"### {harness} / `{task_id}`",
                "",
                f"Status: **{result['status']}**. Reason: {result.get('reason') or '—'}",
                "",
                "Checks: "
                + ", ".join(
                    f"{name}={'yes' if ok else 'no'}" for name, ok in result["checks"].items()
                ),
                "",
            ]
            if result.get("stdout_tail"):
                lines += ["```text", result["stdout_tail"].strip(), "```", ""]
            if result.get("stderr_tail"):
                lines += ["```text", result["stderr_tail"].strip(), "```", ""]
            run_root = (result.get("artifacts") or {}).get("run_root")
            if run_root:
                lines += [f"Preserved run directory: `{run_root}`", ""]
    return "\n".join(lines)


def _write_reports(report: dict[str, Any], json_path: Path, markdown_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_path.write_text(
        render_markdown(report, json_path=json_path, markdown_path=markdown_path),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable, help="Python for the Machina run")
    parser.add_argument(
        "--opencode-bin",
        default=os.environ.get("OPENCODE_BIN") or str(DEFAULT_OPENCODE),
        help="OpenCode executable",
    )
    parser.add_argument("--json-out", default=str(DEFAULT_JSON_OUT))
    parser.add_argument("--markdown-out", default=str(DEFAULT_MARKDOWN_OUT))
    parser.add_argument(
        "--database-url",
        default=None,
        help="Use this disposable PostgreSQL URL for all Machina tasks",
    )
    parser.add_argument("--workdir", default=None, help="Use this empty directory (kept)")
    parser.add_argument(
        "--keep-temp", action="store_true", help="Keep temp workspaces and request logs"
    )
    parser.add_argument(
        "--timeout", type=float, default=240.0, help="Per-harness task timeout in seconds"
    )
    parser.add_argument("--skip-machina", action="store_true")
    parser.add_argument("--skip-opencode", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    report, paths = run_suite(args)
    _write_reports(report, paths["json_out"], paths["markdown_out"])

    print(f"head-to-head suite: {report['status']}")
    for harness in HARNESSES:
        summary = report["harnesses"][harness]["summary"]
        print(
            f"  {harness}: {summary['tasks_successful']}/{summary['tasks_total']} tasks, "
            f"{summary['total_input_tokens']:,} input tokens, "
            f"{summary['total_output_tokens']:,} output tokens, "
            f"{summary['total_requests']} requests, "
            f"{summary['total_wall_seconds']:.3f}s"
        )
        for task in TASKS:
            result = report["harnesses"][harness]["tasks"][task.id]
            if result["status"] != "success":
                print(f"    {task.id}: {result['status']} — {result.get('reason')}")
    print(f"  json: {paths['json_out']}")
    print(f"  markdown: {paths['markdown_out']}")
    if report["status"] != "ok":
        for run in report["artifacts"]["runs"]:
            print(f"  preserved: {run['run_root']}")
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
