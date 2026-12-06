"""Tests for LoCoMo uncertainty and paired comparisons."""

from __future__ import annotations

from machina.research.locomo_stats import (
    arm_summary,
    bootstrap_mean_ci,
    compare_arms,
    mcnemar_exact,
    paired_bootstrap_diff,
)


def test_bootstrap_interval_brackets_the_mean_and_is_seeded() -> None:
    values = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]

    first = bootstrap_mean_ci(values, samples=500, seed=7)
    second = bootstrap_mean_ci(values, samples=500, seed=7)

    assert first == second
    assert first[0] <= sum(values) / len(values) <= first[1]


def test_paired_bootstrap_detects_a_consistent_difference() -> None:
    left = [1.0] * 20
    right = [0.5] * 20

    result = paired_bootstrap_diff(left, right, samples=500, seed=3)

    assert result["mean_difference"] == 0.5
    assert result["ci_low"] > 0
    assert result["p_value"] < 0.05


def test_mcnemar_exact_uses_only_discordant_pairs() -> None:
    left = [True] * 10 + [False] * 2
    right = [False] * 10 + [True] * 2

    result = mcnemar_exact(left, right)

    assert result["left_only"] == 10
    assert result["right_only"] == 2
    assert result["p_value"] < 0.05


def test_mcnemar_is_one_when_both_arms_agree() -> None:
    result = mcnemar_exact([True, False, True], [True, False, True])

    assert result == {
        "left_only": 0,
        "right_only": 0,
        "discordant": 0,
        "p_value": 1.0,
    }


def _score(question: str, f1: float, label: str | None) -> dict:
    return {
        "question": question,
        "category": 1,
        "gold_answer": "a",
        "prediction": "a",
        "f1": f1,
        "exact_match": False,
        "judge_label": label,
        "evidence_tokens": 10,
        "evidence_chars": 40,
        "retrieval_ms": 1.0,
    }


def test_arm_summary_counts_judge_failures_in_the_denominator() -> None:
    summary = arm_summary(
        [_score("q1", 1.0, "CORRECT"), _score("q2", 0.0, None)],
    )

    assert summary["judge_accuracy"] == 0.5
    assert summary["judge_accuracy_parsed"] == 1.0
    assert summary["judge_parse_failures"] == 1
    assert summary["judge_coverage"] == 0.5


def test_arm_summary_reports_per_category_counts_and_intervals() -> None:
    scores = [
        _score("q1", 1.0, "CORRECT"),
        _score("q2", 0.0, "WRONG"),
        {**_score("q3", 0.5, "CORRECT"), "category": 3},
    ]

    summary = arm_summary(scores, samples=200)

    assert set(summary["per_category"]) == {"1", "3"}
    category_one = summary["per_category"]["1"]
    assert category_one["questions"] == 2
    assert category_one["f1_ci_low"] <= category_one["mean_f1"] <= category_one["f1_ci_high"]
    assert summary["per_category"]["3"]["questions"] == 1
    assert summary["per_category"]["3"]["mean_f1"] == 0.5


def test_compare_arms_only_uses_shared_questions() -> None:
    left = [_score("q1", 1.0, "CORRECT"), _score("q2", 0.0, "WRONG")]
    right = [_score("q1", 0.0, "WRONG"), _score("q3", 1.0, "CORRECT")]

    comparison = compare_arms("memory", left, "lexical", right)

    assert comparison is not None
    assert comparison["shared_questions"] == 1
    assert comparison["left_judge_accuracy"] == 1.0
    assert comparison["right_judge_accuracy"] == 0.0
    assert comparison["judge_difference"]["mean_difference"] == 1.0
    assert comparison["judge_difference"]["ci_low"] == 1.0
    assert comparison["paired_judge_coverage"] == 1.0


def test_baseline_arm_accepts_a_token_matched_label() -> None:
    from machina.research.locomo_stats import _baseline_arm_name

    assert _baseline_arm_name({"new/weighted": [], "lexical-208": []}) == "lexical-208"
    assert _baseline_arm_name({"new/weighted": [], "lexical": [], "lexical-208": []}) == "lexical"
    assert _baseline_arm_name({"new/weighted": []}) is None
