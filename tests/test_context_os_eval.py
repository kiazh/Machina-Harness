"""Eval harness tests: deterministic fixture workloads, thresholds, and checked-in results."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

from machina.context_os.eval import format_summary, run_evals

ROOT = Path(__file__).resolve().parents[1]
RESULTS_PATH = ROOT / "verification" / "context_os_eval_results.json"


def _strip_latency(value):
    if isinstance(value, dict):
        return {
            key: _strip_latency(item) for key, item in value.items() if key not in ("latency_ms",)
        }
    if isinstance(value, list):
        return [_strip_latency(item) for item in value]
    return value


def test_eval_thresholds_and_metrics() -> None:
    results = run_evals()
    assert results["passed"] is True
    assert results["fixture_count"] == 4
    assert [w["workload"] for w in results["workloads"]] == [
        "incident_triage",
        "code_review",
        "research_unicode",
    ]
    assert results["memory_workload"]["workload"] == "memory_digest"
    agg = results["aggregate"]
    assert agg["token_savings_ratio"] >= 0.20
    assert agg["view_answer_quality"] >= agg["full_context_answer_quality"]
    assert agg["view_answer_quality"] == 1.0
    assert agg["baseline_truncation_answer_quality"] < agg["view_answer_quality"]
    assert agg["exact_recovery_rate"] == 1.0
    assert agg["search_read_recovery_rate"] == 1.0
    assert agg["omission_correctness"] is True
    assert agg["pointer_validity"] is True
    assert agg["adaptive_mode_ok"] is True and agg["adaptive_fallback_ok"] is True
    assert agg["edge_roundtrips_ok"] is True and agg["adaptive_dates_ok"] is True
    for workload in results["workloads"]:
        assert workload["source_artifact_exact_equal"] is True
        assert workload["omission_correct"] is True and workload["pointer_validity"] is True
        assert workload["adaptive_mode_ok"] and workload["adaptive_fallback_ok"]
        assert len(workload["budget_sweep"]) == 4 and all(
            item["ok"] for item in workload["budget_sweep"]
        )
        assert workload["latency_ms"] >= 0
        assert workload["view_answer_quality"] == 1.0
    memory = results["memory_workload"]
    assert memory["duplicates_collapsed"] == 2  # duplicate contents collapse to the same memory id
    assert memory["unique_memories"] == 14 and memory["total_remembered"] == 16
    assert memory["omission_correct"] is True and memory["omitted_disclosed"] is True
    assert memory["recall_returns_provenance"] is True
    assert memory["token_savings_ratio"] >= 0.20
    assert memory["view_answer_quality"] == 1.0
    assert all(case["ok"] for case in results["edge_roundtrips"]["cases"].values())
    assert results["edge_roundtrips"]["cases"]["empty"]["exact_chars"] == 0
    summary = format_summary(results)
    assert "Context OS evals: PASS" in summary and "token savings" in summary


def test_eval_runs_are_deterministic_except_latency() -> None:
    first = _strip_latency(run_evals())
    second = _strip_latency(run_evals())
    assert first == second


def test_eval_script_and_checked_in_results(tmp_path: Path) -> None:
    out_file = tmp_path / "eval.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "eval_context_os.py"),
            "--json",
            "--out",
            str(out_file),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["passed"] is True
    assert json.loads(out_file.read_text())["passed"] is True
    assert RESULTS_PATH.is_file(), "checked-in eval results missing"
    checked_in = json.loads(RESULTS_PATH.read_text())
    expected = _strip_latency(checked_in)
    actual = _strip_latency(run_evals())
    # Compare the deterministic fields; document/note keys are stable.
    for key in (
        "passed",
        "aggregate",
        "workloads",
        "memory_workload",
        "edge_roundtrips",
        "fixture_count",
    ):
        assert actual[key] == expected[key], key
    assert copy.deepcopy(checked_in["latency_note"])
