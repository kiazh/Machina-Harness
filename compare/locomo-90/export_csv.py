#!/usr/bin/env python3
"""Flatten the answer arms into one per-question CSV for audit."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any


def _scores(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text())
    return next(iter(next(iter(data["answers"].values())).values()))


def _digests(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text())
    return {
        row["question"]: row.get("digest_text", "")
        for row in next(iter(next(iter(data["retrieval"].values())).values()))["scores"]
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--best", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    baseline_path = Path(args.baseline)
    best_path = Path(args.best)
    baseline = _scores(baseline_path)
    best = _scores(best_path)
    digests = {"baseline-6f": _digests(baseline_path), "best-12f": _digests(best_path)}
    columns = [
        "arm",
        "question",
        "category",
        "gold_answer",
        "prediction",
        "f1",
        "exact_match",
        "judge_label",
        "judge_raw",
        "evidence_tokens",
        "retrieval_ms",
        "answer_ms",
        "judge_ms",
        "answer_prompt_tokens",
        "answer_completion_tokens",
        "judge_prompt_tokens",
        "judge_completion_tokens",
        "evidence_text",
    ]
    rows = []
    for arm, block in (("baseline-6f", baseline), ("best-12f", best)):
        for score in block["scores"]:
            answer_usage = score.get("answer_usage") or {}
            judge_usage = score.get("judge_usage") or {}
            rows.append(
                {
                    "arm": arm,
                    "question": score["question"],
                    "category": score["category"],
                    "gold_answer": score["gold_answer"],
                    "prediction": score["prediction"],
                    "f1": f"{score['f1']:.6f}",
                    "exact_match": score["exact_match"],
                    "judge_label": score["judge_label"],
                    "judge_raw": score.get("judge_raw", ""),
                    "evidence_tokens": score["evidence_tokens"],
                    "retrieval_ms": f"{score.get('retrieval_ms', 0):.2f}",
                    "answer_ms": f"{score.get('answer_ms', 0):.2f}",
                    "judge_ms": f"{score.get('judge_ms', 0):.2f}",
                    "answer_prompt_tokens": answer_usage.get("prompt_tokens", 0),
                    "answer_completion_tokens": answer_usage.get("completion_tokens", 0),
                    "judge_prompt_tokens": judge_usage.get("prompt_tokens", 0),
                    "judge_completion_tokens": judge_usage.get("completion_tokens", 0),
                    "evidence_text": (
                        score.get("digest_text") or digests[arm].get(score["question"], "")
                    ),
                }
            )
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with Path(args.output).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows to {args.output}")


if __name__ == "__main__":
    main()
