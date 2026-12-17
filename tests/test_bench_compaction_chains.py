"""The compaction-chain benchmark proves receipts beat legacy truncation."""

from __future__ import annotations

from tools.bench_compaction_chains import run_benchmark


def test_receipts_win_on_tokens_and_long_horizon_retention() -> None:
    report = run_benchmark()
    receipts = report["strategies"]["receipts"]
    legacy = report["strategies"]["legacy_truncate"]
    comparison = report["comparison"]

    # Deterministic, provider-free, and every emitted pointer resolves.
    assert receipts["deterministic"] is True
    assert receipts["provider_calls"] == 0
    assert legacy["provider_calls"] == 0
    assert receipts["pointer_count"] > 0
    assert receipts["pointer_valid_rate"] == 1.0
    assert comparison["receipts_pointers_valid"] is True
    assert comparison["receipts_provider_calls"] == 0

    # Lower token cost at the default budget, across the whole horizon too.
    assert receipts["final_tokens"] < legacy["final_tokens"]
    assert receipts["cumulative_prompt_tokens"] < legacy["cumulative_prompt_tokens"]
    assert comparison["token_delta"] < 0
    assert comparison["receipts_deterministic"] is True

    # Better long-horizon probe retention, especially working-state facts.
    assert receipts["probe_retention"] > legacy["probe_retention"]
    assert comparison["probe_delta"] > 0
    for category in (
        "artifacts",
        "commands",
        "constraints",
        "decisions",
        "expected_artifact",
        "failures",
        "file_paths",
        "memory",
        "next_action",
        "open_questions",
        "task",
        "verification",
    ):
        assert receipts["probe_categories"][category] == 1.0, category
    assert legacy["probe_categories"]["decisions"] == 0.0
    assert legacy["probe_categories"]["memory"] == 0.0
