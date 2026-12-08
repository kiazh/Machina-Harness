"""Tests for the zero-cost Machina-vs-OpenCode first-request benchmark.

The default suite starts the local mock provider and validates request
selection and token accounting against captured bodies. It never contacts a
paid provider and never reads a developer's OpenCode/Machina credentials.

The live end-to-end run is opt-in because it needs a local PostgreSQL server
and an installed OpenCode binary:

    MACHINA_H2H_LIVE=1 pytest tests/test_head_to_head_bench.py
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
from tools.bench_head_to_head import (
    TASK_PROMPT,
    _opencode_config,
    analyze_request,
    select_main_request,
)
from tools.mock_openai_provider import MockProviderServer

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


def test_mock_provider_serves_both_modes_and_logs_bodies(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    server = MockProviderServer(log_path).start()
    try:
        plain = {
            "model": "mock",
            "messages": [
                {"role": "system", "content": "system text"},
                {"role": "user", "content": "hello"},
            ],
            "stream": False,
        }
        response = json.loads(_post(server.base_url, plain))
        assert response["choices"][0]["message"]["content"] == "# Head-to-Head Benchmark Fixture"
        assert response["usage"]["total_tokens"] >= 1

        streamed = {
            "model": "mock",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        body = _post(server.base_url, streamed)
        assert "data: [DONE]" in body
        assert '"usage"' in body
        assert body.count("data: ") >= 4

        records = [json.loads(line) for line in log_path.read_text().splitlines()]
        assert len(records) == 2
        assert records[0]["body"] == plain
        assert json.loads(records[0]["body_text"]) == plain
        assert records[1]["stream"] is True
        assert records[1]["body"]["messages"] == [{"role": "user", "content": "hello"}]
    finally:
        server.stop()


def _record(sequence: int, body: dict) -> dict:
    text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return {
        "sequence": sequence,
        "request_id": f"chatcmpl-mock-{sequence}",
        "path": "/v1/chat/completions",
        "stream": bool(body.get("stream")),
        "body": body,
        "body_text": text,
    }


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


def test_analysis_counts_sum_to_total_and_report_components() -> None:
    record = _record(
        1,
        {
            "model": "mock",
            "stream": True,
            "messages": [
                {"role": "system", "content": "You are a benchmark agent."},
                {"role": "user", "content": TASK_PROMPT},
            ],
            "tools": [_tool()],
        },
    )
    analysis = analyze_request(record, get_token_count)
    breakdown = analysis["breakdown"]
    assert analysis["tool_count"] == 1
    assert analysis["tool_names"] == ["read_file"]
    assert analysis["message_count"] == 2
    assert analysis["system_message_count"] == 1
    assert analysis["roles"] == {"system": 1, "user": 1}
    assert analysis["contains_task_prompt"] is True
    assert analysis["input_tokens"] > 0
    assert analysis["request_bytes"] == len(record["body_text"].encode("utf-8"))
    assert breakdown["additive"] is True
    assert (
        breakdown["system_tokens"]
        + breakdown["tools_tokens"]
        + breakdown["messages_tokens"]
        + breakdown["envelope_tokens"]
        == analysis["input_tokens"]
    )


def test_selection_prefers_the_tool_bearing_task_request() -> None:
    title = _record(
        1,
        {
            "model": "mock",
            "stream": False,
            "messages": [
                {"role": "system", "content": "Generate a short title."},
                {"role": "user", "content": f"{TASK_PROMPT}\n\nGenerate a title."},
            ],
        },
    )
    main = _record(
        2,
        {
            "model": "mock",
            "stream": True,
            "messages": [
                {"role": "system", "content": "You are OpenCode."},
                {"role": "user", "content": TASK_PROMPT},
            ],
            "tools": [_tool("read"), _tool("shell")],
        },
    )
    selected, reason = select_main_request([title, main], get_token_count)
    assert selected is not None
    assert selected["sequence"] == 2
    assert "tools" in reason
    assert selected["tool_count"] == 2


def test_selection_falls_back_when_no_tools_are_advertised() -> None:
    only = _record(
        1,
        {
            "model": "mock",
            "stream": False,
            "messages": [
                {"role": "system", "content": "You are a harness."},
                {"role": "user", "content": TASK_PROMPT},
            ],
        },
    )
    selected, reason = select_main_request([only], get_token_count)
    assert selected is not None
    assert selected["sequence"] == 1
    assert "fallback" in reason


def test_selection_reports_when_no_chat_request_arrived() -> None:
    selected, reason = select_main_request([], get_token_count)
    assert selected is None
    assert "no POST /v1/chat/completions" in reason


def test_opencode_config_uses_the_v2_provider_shape() -> None:
    config = _opencode_config("http://127.0.0.1:12345")
    provider = config["providers"]["mock"]
    assert config["model"] == "mock/mock"
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["settings"]["baseURL"] == "http://127.0.0.1:12345/v1"
    assert provider["settings"]["encoding"] == "none"
    assert provider["models"]["mock"]["capabilities"]["tools"] is True
    assert provider["env"] == ["MOCK_API_KEY"]


@pytest.mark.skipif(
    os.environ.get("MACHINA_H2H_LIVE") != "1",
    reason="set MACHINA_H2H_LIVE=1 to run the live two-harness benchmark",
)
def test_live_benchmark_measures_both_harnesses(tmp_path: Path) -> None:
    """Opt-in end-to-end run; uses only loopback, a throwaway database, and temp homes."""
    json_out = tmp_path / "report.json"
    markdown_out = tmp_path / "report.md"
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(token in key.upper() for token in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env["PYTHONPATH"] = str(ROOT)
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "bench_head_to_head.py"),
            "--json-out",
            str(json_out),
            "--markdown-out",
            str(markdown_out),
            "--timeout",
            "240",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    report = json.loads(json_out.read_text())
    assert report["status"] == "ok"
    assert set(report["harnesses"]) == {"machina", "opencode"}
    for name, harness in report["harnesses"].items():
        assert harness["measured"] is True, (name, harness.get("reason"))
        selected = harness["selected_request"]
        assert selected["input_tokens"] > 0
        assert selected["tool_count"] > 0
        assert selected["contains_task_prompt"] is True
        breakdown = selected["breakdown"]
        assert (
            breakdown["system_tokens"]
            + breakdown["tools_tokens"]
            + breakdown["messages_tokens"]
            + breakdown["envelope_tokens"]
            == selected["input_tokens"]
        )
    assert markdown_out.read_text().startswith("# Head-to-head:")
