"""Pin the deterministic token benchmark and enforce its checked-in ceilings."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "bench_token_budget.py"
BUDGET = ROOT / "tools" / "token_budget.json"


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """Run the benchmark without reading a developer's Machina config."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("MACHINA_")}
    env["MACHINA_HOME"] = str(tmp_path / "home")
    env["MACHINA_ENV_FILE"] = str(tmp_path / "isolated.env")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{existing}" if existing else str(ROOT)
    return env


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--format", "json", *args],
        cwd=ROOT,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=180,
    )


def _budget() -> dict:
    return json.loads(BUDGET.read_text(encoding="utf-8"))


def test_benchmark_matches_checked_in_baseline(tmp_path: Path) -> None:
    external = tmp_path / "external.json"
    external.write_text('{"harness": "example", "total_tokens": 123}', encoding="utf-8")

    completed = _run(tmp_path, "--check", "--external-json", str(external))
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    budget = _budget()

    # Exact pin: any prompt/catalog/tool/compaction change must be deliberate.
    expected = {name: entry["baseline"] for name, entry in budget["metrics"].items()}
    assert report["metrics"] == expected
    assert report["tokenizer"] == budget["tokenizer"]
    assert report["budget"]["passed"] is True

    # The optional external hook is attached but never presented as a result.
    assert report["external_comparison"]["reported_total_tokens"] == 123
    assert report["external_comparison"]["comparable"] is False
    assert "no head-to-head" in report["external_comparison"]["note"]


def test_ceilings_are_complete_and_have_little_headroom(tmp_path: Path) -> None:
    completed = _run(tmp_path, "--check")
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    budget = _budget()

    assert set(budget["metrics"]) == set(report["metrics"])
    for name, entry in budget["metrics"].items():
        assert type(entry["baseline"]) is int, name
        assert type(entry["ceiling"]) is int, name
        headroom = entry["ceiling"] - entry["baseline"]
        assert headroom >= 0, name
        # A ceiling must stay a regression rail, not a broad allowance.
        assert headroom <= max(16, math.ceil(entry["baseline"] * 0.05)), name


def test_check_exits_nonzero_on_a_ceiling_breach(tmp_path: Path) -> None:
    budget = _budget()
    budget["metrics"]["core_system_prompt"]["ceiling"] = 1
    broken = tmp_path / "broken-budget.json"
    broken.write_text(json.dumps(budget), encoding="utf-8")

    completed = _run(tmp_path, "--check", "--budget", str(broken))
    assert completed.returncode == 1
    report = json.loads(completed.stdout)
    assert report["budget"]["passed"] is False
    assert any("core_system_prompt" in failure for failure in report["budget"]["failures"])
    assert "core_system_prompt" in completed.stderr


def test_check_rejects_a_different_tokenizer_basis(tmp_path: Path) -> None:
    budget = _budget()
    budget["tokenizer"] = "fallback:documented-heuristic"
    mismatched = tmp_path / "mismatched-budget.json"
    mismatched.write_text(json.dumps(budget), encoding="utf-8")

    completed = _run(tmp_path, "--check", "--budget", str(mismatched))
    assert completed.returncode == 1
    assert "tokenizer basis" in completed.stderr
