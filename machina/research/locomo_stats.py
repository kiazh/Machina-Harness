"""Uncertainty and paired tests for LoCoMo memory runs.

A single 80-question replay cannot distinguish a two-point difference from
noise. This module adds bootstrap confidence intervals, paired bootstrap
differences, and McNemar's exact test so benchmark reports carry the sample
size and uncertainty they need.

The functions are pure and deterministic for a fixed seed; the CLI reads one
or more result JSON files produced by :mod:`machina.research.locomo_memory`.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "arm_summary",
    "bootstrap_mean_ci",
    "compare_arms",
    "extract_arms",
    "mcnemar_exact",
    "paired_bootstrap_diff",
]


def _quantile(sorted_values: Sequence[float], probability: float) -> float:
    if not sorted_values:
        raise ValueError("quantile of empty sequence")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = probability * (len(sorted_values) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(sorted_values[low])
    weight = position - low
    return float(sorted_values[low] * (1 - weight) + sorted_values[high] * weight)


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    samples: int = 2000,
    confidence: float = 0.95,
    seed: int = 0,
) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean."""
    if not values:
        raise ValueError("bootstrap requires at least one value")
    rng = random.Random(seed)
    count = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=count)) for _ in range(max(1, samples)))
    alpha = (1.0 - confidence) / 2.0
    return _quantile(means, alpha), _quantile(means, 1.0 - alpha)


def paired_bootstrap_diff(
    left: Sequence[float],
    right: Sequence[float],
    *,
    samples: int = 4000,
    confidence: float = 0.95,
    seed: int = 0,
) -> dict[str, float]:
    """Bootstrap the mean paired difference ``left - right``.

    ``p_value`` is the two-sided bootstrap tail probability, not an analytic
    test; use it as a stability check alongside McNemar for judge labels.
    """
    if len(left) != len(right):
        raise ValueError("paired bootstrap requires equal-length sequences")
    if not left:
        raise ValueError("paired bootstrap requires at least one pair")
    differences = [float(a) - float(b) for a, b in zip(left, right, strict=True)]
    rng = random.Random(seed)
    count = len(differences)
    boot = sorted(
        statistics.fmean(rng.choices(differences, k=count)) for _ in range(max(1, samples))
    )
    alpha = (1.0 - confidence) / 2.0
    low, high = _quantile(boot, alpha), _quantile(boot, 1.0 - alpha)
    at_or_below = (sum(1 for value in boot if value <= 0.0) + 1) / (len(boot) + 1)
    at_or_above = (sum(1 for value in boot if value >= 0.0) + 1) / (len(boot) + 1)
    return {
        "mean_difference": statistics.fmean(differences),
        "ci_low": low,
        "ci_high": high,
        "p_value": min(1.0, 2.0 * min(at_or_below, at_or_above)),
        "pairs": count,
    }


def mcnemar_exact(
    left_correct: Sequence[bool],
    right_correct: Sequence[bool],
) -> dict[str, Any]:
    """Exact two-sided McNemar test for paired binary outcomes."""
    if len(left_correct) != len(right_correct):
        raise ValueError("McNemar requires equal-length sequences")
    left_only = sum(
        1 for left, right in zip(left_correct, right_correct, strict=True) if left and not right
    )
    right_only = sum(
        1 for left, right in zip(left_correct, right_correct, strict=True) if right and not left
    )
    discordant = left_only + right_only
    if discordant == 0:
        p_value = 1.0
    else:
        tail = sum(math.comb(discordant, index) for index in range(min(left_only, right_only) + 1))
        p_value = min(1.0, 2.0 * tail / (2**discordant))
    return {
        "left_only": left_only,
        "right_only": right_only,
        "discordant": discordant,
        "p_value": p_value,
    }


def _correct_labels(scores: Sequence[dict[str, Any]]) -> list[bool]:
    return [score.get("judge_label") == "CORRECT" for score in scores]


def _category_summary(
    scores: Sequence[dict[str, Any]], *, seed: int, samples: int
) -> dict[str, dict[str, Any]]:
    by_category: dict[int, list[dict[str, Any]]] = {}
    for score in scores:
        category = score.get("category")
        if category is not None:
            by_category.setdefault(int(category), []).append(score)
    summary: dict[str, dict[str, Any]] = {}
    for category in sorted(by_category):
        subset = by_category[category]
        f1_values = [float(score.get("f1", 0.0)) for score in subset]
        correct = [1.0 if score.get("judge_label") == "CORRECT" else 0.0 for score in subset]
        f1_low, f1_high = bootstrap_mean_ci(f1_values, samples=samples, seed=seed + category)
        judge_low, judge_high = bootstrap_mean_ci(
            correct, samples=samples, seed=seed + category + 100
        )
        summary[str(category)] = {
            "questions": len(subset),
            "mean_f1": statistics.fmean(f1_values),
            "f1_ci_low": f1_low,
            "f1_ci_high": f1_high,
            "judge_accuracy": statistics.fmean(correct),
            "judge_ci_low": judge_low,
            "judge_ci_high": judge_high,
        }
    return summary


def arm_summary(
    scores: Sequence[dict[str, Any]],
    *,
    seed: int = 0,
    samples: int = 2000,
) -> dict[str, Any]:
    """Mean F1/accuracy with bootstrap intervals and judge coverage."""
    if not scores:
        return {"questions": 0}
    f1_values = [float(score.get("f1", 0.0)) for score in scores]
    correct = _correct_labels(scores)
    parsed = [score for score in scores if score.get("judge_label")]
    f1_low, f1_high = bootstrap_mean_ci(f1_values, samples=samples, seed=seed)
    accuracy_low, accuracy_high = bootstrap_mean_ci(
        [1.0 if value else 0.0 for value in correct], samples=samples, seed=seed + 1
    )
    return {
        "questions": len(scores),
        "mean_f1": statistics.fmean(f1_values),
        "f1_ci_low": f1_low,
        "f1_ci_high": f1_high,
        "judge_accuracy": statistics.fmean(1.0 if value else 0.0 for value in correct),
        "judge_ci_low": accuracy_low,
        "judge_ci_high": accuracy_high,
        "judge_accuracy_parsed": (
            sum(1 for score in parsed if score.get("judge_label") == "CORRECT") / len(parsed)
            if parsed
            else None
        ),
        "judge_parse_failures": len(scores) - len(parsed),
        "judge_coverage": len(parsed) / len(scores),
        "mean_evidence_tokens": statistics.fmean(
            float(score.get("evidence_tokens", 0.0)) for score in scores
        ),
        "mean_retrieval_ms": statistics.fmean(
            float(score.get("retrieval_ms", 0.0)) for score in scores
        ),
        "per_category": _category_summary(scores, seed=seed, samples=samples),
    }


def _by_question(scores: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(score.get("question")): score for score in scores}


def compare_arms(
    left_name: str,
    left_scores: Sequence[dict[str, Any]],
    right_name: str,
    right_scores: Sequence[dict[str, Any]],
    *,
    seed: int = 0,
    samples: int = 4000,
) -> dict[str, Any] | None:
    """Compare two arms on the questions they share."""
    left = _by_question(left_scores)
    right = _by_question(right_scores)
    shared = sorted(set(left) & set(right))
    if not shared:
        return None
    left_f1 = [float(left[question].get("f1", 0.0)) for question in shared]
    right_f1 = [float(right[question].get("f1", 0.0)) for question in shared]
    left_pairs = [left[question] for question in shared]
    right_pairs = [right[question] for question in shared]
    left_correct = _correct_labels(left_pairs)
    right_correct = _correct_labels(right_pairs)
    return {
        "left": left_name,
        "right": right_name,
        "shared_questions": len(shared),
        "f1": paired_bootstrap_diff(left_f1, right_f1, samples=samples, seed=seed),
        "judge": mcnemar_exact(left_correct, right_correct),
        "judge_difference": paired_bootstrap_diff(
            left_correct, right_correct, samples=samples, seed=seed + 1
        ),
        "paired_judge_coverage": sum(
            left_row.get("judge_label") in {"CORRECT", "WRONG"}
            and right_row.get("judge_label") in {"CORRECT", "WRONG"}
            for left_row, right_row in zip(left_pairs, right_pairs, strict=True)
        )
        / len(shared),
        "left_judge_accuracy": sum(left_correct) / len(shared),
        "right_judge_accuracy": sum(right_correct) / len(shared),
    }


def extract_arms(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Flatten a result file into ``name -> per-question scores``."""
    arms: dict[str, list[dict[str, Any]]] = {}
    for variant, by_fusion in (data.get("answers") or {}).items():
        for fusion_mode, metrics in (by_fusion or {}).items():
            scores = metrics.get("scores") if isinstance(metrics, dict) else None
            if scores is not None:
                arms[f"{variant}/{fusion_mode}"] = scores
    for name, metrics in (data.get("baseline") or {}).items():
        scores = metrics.get("scores") if isinstance(metrics, dict) else None
        if scores is not None:
            arms[name] = scores
    return arms


def _baseline_arm_name(arms: dict[str, list[dict[str, Any]]]) -> str | None:
    if "lexical" in arms:
        return "lexical"
    return next((name for name in arms if name.startswith("lexical")), None)


def _print_table(data: dict[str, Any], *, per_category: bool = False, samples: int = 2000) -> None:
    arms = extract_arms(data)
    if not arms:
        print("no per-question scores in result")
        return
    print(f"{'arm':28} {'n':>4} {'F1':>7} {'95% CI':>17} {'judge':>7} {'95% CI':>17} {'tok':>7}")
    for name, scores in arms.items():
        summary = arm_summary(scores, samples=samples)
        print(
            f"{name:28} {summary['questions']:>4} "
            f"{summary['mean_f1']:>7.3f} "
            f"[{summary['f1_ci_low']:.3f}, {summary['f1_ci_high']:.3f}] "
            f"{summary['judge_accuracy']:>7.3f} "
            f"[{summary['judge_ci_low']:.3f}, {summary['judge_ci_high']:.3f}] "
            f"{summary['mean_evidence_tokens']:>7.1f}"
        )
        if per_category:
            for category, values in summary.get("per_category", {}).items():
                print(
                    f"  category {category:>2} {values['questions']:>4} "
                    f"{values['mean_f1']:>7.3f} "
                    f"[{values['f1_ci_low']:.3f}, {values['f1_ci_high']:.3f}] "
                    f"{values['judge_accuracy']:>7.3f} "
                    f"[{values['judge_ci_low']:.3f}, {values['judge_ci_high']:.3f}]"
                )
    baseline_name = _baseline_arm_name(arms)
    if baseline_name is not None:
        baseline = arms[baseline_name]
        for name, scores in arms.items():
            if name == baseline_name:
                continue
            comparison = compare_arms(name, scores, baseline_name, baseline, samples=samples)
            if comparison is None:
                continue
            f1 = comparison["f1"]
            judge = comparison["judge"]
            difference = comparison["judge_difference"]
            print(
                f"\n{name} vs {baseline_name} (n={comparison['shared_questions']}): "
                f"dF1={f1['mean_difference']:+.3f} "
                f"[{f1['ci_low']:+.3f}, {f1['ci_high']:+.3f}] p={f1['p_value']:.3f}; "
                f"judge {comparison['left_judge_accuracy']:.3f} vs "
                f"{comparison['right_judge_accuracy']:.3f}, "
                f"dJudge={difference['mean_difference']:+.3f} "
                f"[{difference['ci_low']:+.3f}, {difference['ci_high']:+.3f}], "
                f"McNemar p={judge['p_value']:.3f} "
                f"(+{judge['left_only']}/-{judge['right_only']})"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Confidence intervals for LoCoMo memory results")
    parser.add_argument("results", nargs="+", help="Result JSON files")
    parser.add_argument("--bootstrap-samples", type=int, default=4000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--per-category",
        action="store_true",
        help="Print per-category intervals instead of only the headline",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable summaries")
    args = parser.parse_args()
    payload: dict[str, Any] = {}
    for path in args.results:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        print(f"\n== {path} ==")
        _print_table(data, per_category=args.per_category, samples=args.bootstrap_samples)
        payload[path] = {
            name: arm_summary(scores, seed=args.seed, samples=args.bootstrap_samples)
            for name, scores in extract_arms(data).items()
        }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
