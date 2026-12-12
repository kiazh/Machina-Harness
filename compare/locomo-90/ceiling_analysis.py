#!/usr/bin/env python3
"""Deterministic ceilings and loss decomposition for the LoCoMo 90 report.

Reads the committed artifacts and the replay index, then writes a single
``ceiling.json`` with:

* the frozen split and per-category counts,
* the index's absolute turn-coverage ceiling (perfect selection, any budget),
* the ideal turn/session recall at a fixed evidence budget,
* candidate recall ceilings from a retrieval arm,
* oracle answer/judge/F1 ceilings,
* baseline-vs-best per-category loss decomposition with bootstrap intervals.

No model calls. The only external dependency is PostgreSQL for the
fact -> conversation mapping, which the replay index does not store.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from machina.research.locomo import load_locomo
from machina.research.locomo_memory import _select_questions
from machina.research.locomo_stats import arm_summary, bootstrap_mean_ci


def _per_category(rows: list[dict[str, Any]], keys: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for category in sorted({int(row["category"]) for row in rows}):
        subset = [row for row in rows if int(row["category"]) == category]
        result[str(category)] = {
            "questions": len(subset),
            **{key: statistics.mean(float(row.get(key) or 0.0) for row in subset) for key in keys},
        }
    return result


async def _index_ceilings(
    index_state: dict[str, Any], conversations: list[Any], selected: list[tuple[int, Any]]
) -> dict[str, Any]:
    from machina.db.connection import db

    fact_turns: dict[str, str] = index_state["fact_turns"]
    session_to_conversation: dict[str, int] = {}
    for key, session_id in index_state["dialogue_sessions"].items():
        conversation, _ = key.split("|", 1)
        session_to_conversation[session_id] = int(conversation)
    await db.connect()
    try:
        rows = await db.fetch(
            "SELECT id, session_id FROM memories WHERE agent_id = ANY($1)",
            list(index_state["agent_ids"].values()),
        )
    finally:
        await db.close()
    facts_by_conversation: dict[int, list[str]] = defaultdict(list)
    for row in rows:
        conversation = session_to_conversation.get(str(row["session_id"]))
        if conversation is not None:
            facts_by_conversation[conversation].append(str(row["id"]))

    per_question = []
    for conversation_index, question in selected:
        gold_turns = list(dict.fromkeys(question.evidence))
        mapped = {
            fact_turns[fact_id]
            for fact_id in facts_by_conversation.get(conversation_index, ())
            if fact_id in fact_turns
        }
        covered = [dia_id for dia_id in gold_turns if dia_id in mapped]
        gold_sessions = {
            index_state["dialogue_sessions"][f"{conversation_index}|{dia_id}"]
            for dia_id in gold_turns
            if f"{conversation_index}|{dia_id}" in index_state["dialogue_sessions"]
        }
        per_question.append(
            {
                "category": question.category,
                "gold_turns": len(gold_turns),
                "covered_gold_turns": len(covered),
                "gold_sessions": len(gold_sessions),
            }
        )

    def ceiling(budget: int) -> dict[str, float]:
        return {
            "turn_recall": statistics.mean(
                min(row["covered_gold_turns"], budget) / row["gold_turns"] for row in per_question
            ),
            "session_recall": statistics.mean(
                min(row["gold_sessions"], budget) / row["gold_sessions"] for row in per_question
            ),
        }

    return {
        "facts": len(rows),
        "mapped_facts": len(fact_turns),
        "all_facts_turn_coverage": statistics.mean(
            row["covered_gold_turns"] / row["gold_turns"] for row in per_question
        ),
        "questions_with_all_gold_turns_covered": sum(
            1 for row in per_question if row["covered_gold_turns"] == row["gold_turns"]
        ),
        "ideal_budget": {str(budget): ceiling(budget) for budget in (6, 8, 10, 12, 16)},
        "per_category_all_facts_turn_coverage": {
            str(category): statistics.mean(
                row["covered_gold_turns"] / row["gold_turns"]
                for row in per_question
                if row["category"] == category
            )
            for category in sorted({row["category"] for row in per_question})
        },
        "statistics": {
            "evidence_turn_counts": dict(
                sorted(
                    {
                        str(count): sum(1 for row in per_question if row["gold_turns"] == count)
                        for count in {row["gold_turns"] for row in per_question}
                    }.items()
                )
            )
        },
    }


def _candidate_ceiling(retrieval: dict[str, Any], budget: int) -> dict[str, Any]:
    scores = retrieval["scores"]
    turn = []
    session = []
    for row in scores:
        turn.append(
            min(row["candidate_turn_recall"] * row["evidence_turns"], budget)
            / row["evidence_turns"]
        )
        session.append(
            min(row["candidate_session_recall"] * row["evidence_sessions"], budget)
            / row["evidence_sessions"]
        )
    by_category = defaultdict(list)
    for row, turn_value, session_value in zip(scores, turn, session):
        by_category[row["category"]].append((turn_value, session_value))
    return {
        "candidate_session_recall": retrieval["candidate_session_recall"],
        "candidate_turn_recall": retrieval["candidate_turn_recall"],
        "perfect_selection_session_recall": statistics.mean(session),
        "perfect_selection_turn_recall": statistics.mean(turn),
        "per_category_perfect_selection_turn_recall": {
            str(category): statistics.mean(value[0] for value in values)
            for category, values in sorted(by_category.items())
        },
    }


def _arm_block(arm: dict[str, Any]) -> dict[str, Any]:
    scores = arm["scores"]
    summary = arm_summary(scores)
    categories = {}
    for category in sorted({int(score["category"]) for score in scores}):
        subset = [score for score in scores if int(score["category"]) == category]
        correct = [1.0 if score.get("judge_label") == "CORRECT" else 0.0 for score in subset]
        f1 = [float(score.get("f1") or 0.0) for score in subset]
        judge_low, judge_high = bootstrap_mean_ci(correct, seed=category)
        f1_low, f1_high = bootstrap_mean_ci(f1, seed=category + 100)
        categories[str(category)] = {
            "questions": len(subset),
            "judge_accuracy": statistics.mean(correct),
            "judge_ci": [judge_low, judge_high],
            "mean_f1": statistics.mean(f1),
            "f1_ci": [f1_low, f1_high],
        }
    return {
        "questions": len(scores),
        "judge_accuracy": summary["judge_accuracy"],
        "judge_ci": [summary["judge_ci_low"], summary["judge_ci_high"]],
        "mean_f1": summary["mean_f1"],
        "f1_ci": [summary["f1_ci_low"], summary["f1_ci_high"]],
        "mean_evidence_tokens": summary["mean_evidence_tokens"],
        "per_category": categories,
    }


def _oracle_block(oracle: dict[str, Any]) -> dict[str, Any]:
    rows = oracle["questions"]
    summary = oracle["summary"]
    return {
        "questions": len(rows),
        "judge_accuracy": summary["judge_accuracy"],
        "gold_judge_accuracy": summary["gold_judge_accuracy"],
        "mean_f1": summary["mean_f1"],
        "empty_answers": summary["empty_answers"],
        "per_category": summary["per_category"],
    }


def _loss_decomposition(
    baseline: dict[str, Any], best: dict[str, Any], oracle: dict[str, Any]
) -> dict[str, Any]:
    decomposition = {}
    for category in sorted(oracle["per_category"]):
        oracle_value = oracle["per_category"][category]["judge_accuracy"]
        baseline_value = baseline["per_category"][category]["judge_accuracy"]
        best_value = best["per_category"][category]["judge_accuracy"]
        decomposition[category] = {
            "oracle": oracle_value,
            "best_retrieval": best_value,
            "baseline": baseline_value,
            "retrieval_gap_best": oracle_value - best_value,
            "retrieval_gap_baseline": oracle_value - baseline_value,
        }
    return decomposition


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--skip-conversations", type=int, default=1)
    parser.add_argument("--conversations", type=int, default=2)
    parser.add_argument("--max-questions", type=int, default=80)
    parser.add_argument("--index", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--best", required=True)
    parser.add_argument("--oracle-turns", required=True)
    parser.add_argument("--f1-ceiling", required=True)
    parser.add_argument("--retrieval-candidates", nargs="*", default=[])
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    conversations = list(load_locomo(args.dataset))
    conversations = conversations[
        args.skip_conversations : args.skip_conversations + args.conversations
    ]
    selected = _select_questions(
        conversations, max_questions=args.max_questions, require_evidence=True
    )
    index_state = json.loads(Path(args.index).read_text())["index_state"]["new"]
    baseline = json.loads(Path(args.baseline).read_text())["answers"]["new"]["weighted"]
    best_data = json.loads(Path(args.best).read_text())
    best_arm = next(iter(next(iter(best_data["answers"].values())).values()))
    oracle = json.loads(Path(args.oracle_turns).read_text())
    f1_ceiling = json.loads(Path(args.f1_ceiling).read_text())

    candidate_ceilings = {}
    for path in args.retrieval_candidates:
        data = json.loads(Path(path).read_text())
        retrieval = next(iter(next(iter(data["retrieval"].values())).values()))
        candidate_ceilings[Path(path).name] = _candidate_ceiling(retrieval, 6)

    result = {
        "split": {
            "dataset": args.dataset,
            "skip_conversations": args.skip_conversations,
            "conversations": args.conversations,
            "questions": len(selected),
            "by_category": {
                str(category): sum(1 for _, question in selected if question.category == category)
                for category in sorted({question.category for _, question in selected})
            },
        },
        "index": asyncio.run(_index_ceilings(index_state, conversations, selected)),
        "candidate_ceilings": candidate_ceilings,
        "oracle_turns": _oracle_block(oracle),
        "f1_ceiling": f1_ceiling["summary"],
        "baseline": _arm_block(baseline),
        "best": _arm_block(best_arm),
        "loss_decomposition": _loss_decomposition(
            _arm_block(baseline), _arm_block(best_arm), _oracle_block(oracle)
        ),
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
