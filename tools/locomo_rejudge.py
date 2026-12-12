"""Re-judge saved predictions with the published rubric plus a blank-answer guard.

The published LoCoMo judge rubric is deliberately generous on paraphrase and
partial answers. The investigation found one defect: a blank answer was scored
CORRECT on 7/7 gold-evidence questions. This script keeps the published rubric
(so numbers stay comparable to the 2026-12-05 audit) and adds only the blank /
refusal rule. It is the compatibility judge, not the stricter shipped default.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("MACHINA_REASONING_EFFORT", "max")

from machina.core.provider import get_provider  # noqa: E402
from machina.research.locomo_memory import _complete_timed, _parse_judge  # noqa: E402

PROMPT = """Your task is to label an answer to a question as 'CORRECT' or 'WRONG'. You will be given the following data:
    (1) a question (posed by one user to another user),
    (2) a 'gold' (ground truth) answer,
    (3) a generated answer
which you will score as CORRECT/WRONG.

The point of the question is to ask about something one user should know about the other user based on their prior conversations.
The gold answer will usually be a concise and short answer that includes the referenced topic, for example:
Question: Do you remember what I got the last time I went to Hawaii?
Gold answer: A shell necklace
The generated answer might be much longer, but you should be generous with your grading - as long as it touches on the same topic as the gold answer, it should be counted as CORRECT.

For time related questions, the gold answer will be a specific date, month, year, etc. The generated answer might be much longer or use relative time references (like "last Tuesday" or "next month"), but you should be generous with your grading - as long as it refers to the same date or time period as the gold answer, it should be counted as CORRECT. Even if the format differs (e.g., "May 7th" vs "7 May"), consider it CORRECT if it's the same date.

If the generated answer is blank, refuses, says it does not know, or says the information is not mentioned/available, it is WRONG.

Question: {question}
Gold answer: {gold_answer}
Generated answer: {generated_answer}

Return a JSON object with the key "label" and value "CORRECT" or "WRONG".
"""


def _rows(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text())
    if "questions" in data:
        return data["questions"]
    return next(iter(next(iter(data["answers"].values())).values()))["scores"]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("results", nargs="+", help="Answer or oracle result JSON files")
    parser.add_argument("--judge-provider", default="copilot")
    parser.add_argument("--judge-model", default="gpt-4.1")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    provider = get_provider(provider=args.judge_provider, model=args.judge_model)
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    output: dict[str, Any] = {}

    for path_text in args.results:
        path = Path(path_text)
        rows = _rows(path)
        labels: list[str | None] = [None] * len(rows)

        async def one(position: int, row: dict[str, Any]) -> None:
            answer = (row.get("prediction") or "").strip()
            if not answer:
                labels[position] = "WRONG"
                return
            async with semaphore:
                try:
                    raw, usage, elapsed = await _complete_timed(
                        provider,
                        PROMPT.format(
                            question=row["question"],
                            gold_answer=row.get("gold_answer", row.get("gold", "")),
                            generated_answer=answer,
                        ),
                        max_tokens=128,
                        timeout=args.timeout,
                    )
                except Exception:
                    labels[position] = None
                    return
            labels[position] = _parse_judge(raw)

        started = time.perf_counter()
        await asyncio.gather(*(one(index, row) for index, row in enumerate(rows)))
        accuracy = sum(label == "CORRECT" for label in labels) / len(labels)
        per_category = {}
        for category in sorted({str(row.get("category")) for row in rows}):
            subset = [
                label for label, row in zip(labels, rows) if str(row.get("category")) == category
            ]
            per_category[category] = {
                "questions": len(subset),
                "judge_accuracy": sum(label == "CORRECT" for label in subset) / len(subset),
            }
        output[path.name] = {
            "questions": len(rows),
            "judge_accuracy": accuracy,
            "judge_parse_failures": sum(1 for label in labels if label is None),
            "per_category": per_category,
            "wall_seconds": time.perf_counter() - started,
            "labels": dict(
                zip(
                    [str(row["question"]) for row in rows],
                    labels,
                    strict=True,
                )
            ),
        }
        print(path.name, json.dumps(output[path.name]["per_category"], sort_keys=True))
    await provider.close()
    Path(args.output).write_text(json.dumps(output, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
