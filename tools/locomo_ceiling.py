#!/usr/bin/env python3
"""Oracle-evidence ceilings for the LoCoMo memory replay.

The report needs to separate retrieval loss from answer-model loss. This tool
feeds gold evidence to the same answer model and judge used by the pipeline:

* ``turns``  — the annotated dialogue turns for each question.
* ``facts``  — facts extracted from the annotated sessions, ranked by lexical
  overlap with the question (``--max-items``) or all of them.
* ``f1``     — deterministic lexical ceilings computed without any model call:
  the best contiguous span of the gold evidence and the best grounded
  bag-of-tokens answer.

Gold evidence is oracle input. It is never fed to a non-oracle arm.

Examples::

    PYTHONPATH=. .venv/bin/python tools/locomo_ceiling.py f1 \
        --dataset ~/.machina/locomo/locomo10.json --skip-conversations 1 \
        --conversations 2 --max-questions 80 --output compare/locomo-90/f1-ceiling.json

    PYTHONPATH=. .venv/bin/python tools/locomo_ceiling.py turns \
        --dataset ~/.machina/locomo/locomo10.json --skip-conversations 1 \
        --conversations 2 --max-questions 80 \
        --index compare/locomo-90/baseline-index.json \
        --output compare/locomo-90/oracle-turns.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from machina.research.locomo import (
    Conversation,
    Question,
    load_locomo,
    normalize_answer,
    token_f1,
)
from machina.research.locomo_memory import (
    ANSWER_PROMPTS,
    MemoryIndex,
    _select_questions,
    answer_prompt_template,
    judge_answer,
)
from machina.research.locomo_memory import (
    normalize_answer as _normalize,  # noqa: F401 - re-exported for scripts
)


def _gold_turns(conversation: Conversation, question: Question) -> list[Any]:
    turns = {turn.dia_id: turn for turn in conversation.turns}
    return [turns[dia_id] for dia_id in question.evidence if dia_id in turns]


def _render_turns(turns: list[Any]) -> str:
    lines = []
    for turn in turns:
        source = " · ".join(part for part in (turn.recorded_at, turn.speaker) if part)
        lines.append(f"- [{source}] {turn.text}" if source else f"- {turn.text}")
    return "\n".join(lines) or "No relevant memories were found."


def _render_facts(rows: list[dict[str, Any]]) -> str:
    lines = []
    for row in rows:
        label = row.get("category") or "fact"
        created = row.get("created_at")
        if created is not None:
            label = f"{label} · {created.date().isoformat()}"
        lines.append(f"- [{label}] {row['content']}")
    return "\n".join(lines) or "No relevant memories were found."


def _content_tokens(text: str) -> set[str]:
    import re

    return {
        token
        for token in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(token) > 2
        and token not in {"the", "and", "for", "with", "that", "this", "from", "was", "were", "had"}
    }


async def _facts_for_question(
    index: MemoryIndex,
    conversation_index: int,
    question: Question,
    *,
    max_items: int | None,
) -> list[dict[str, Any]]:
    from machina.db.connection import db

    gold_sessions = {
        index.dialogue_sessions[(conversation_index, dia_id)]
        for dia_id in question.evidence
        if (conversation_index, dia_id) in index.dialogue_sessions
    }
    if not gold_sessions:
        return []
    rows = await db.fetch(
        "SELECT id, content, category, created_at FROM memories WHERE session_id = ANY($1)",
        list(gold_sessions),
    )
    candidates = [dict(row) for row in rows]
    query = _content_tokens(question.text)
    for row in candidates:
        fact_tokens = _content_tokens(row["content"])
        row["overlap"] = len(fact_tokens & query) / len(query) if query else 0.0
    candidates.sort(key=lambda row: (-row["overlap"], str(row["id"])))
    if max_items is not None:
        candidates = candidates[:max_items]
    return candidates


async def _answer_and_judge(
    *,
    provider: Any,
    judge_provider: Any,
    question: Question,
    evidence: str,
    answer_prompt: str,
    answer_max_tokens: int,
    semaphore: asyncio.Semaphore,
    judge_semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    from machina.research.locomo_memory import _complete_timed

    async with semaphore:
        answer, answer_usage, answer_ms = await _complete_timed(
            provider,
            answer_prompt_template(answer_prompt).format(memories=evidence, question=question.text),
            max_tokens=answer_max_tokens,
            timeout=180.0,
        )
    async with judge_semaphore:
        label, judge_raw, judge_usage, judge_ms = await judge_answer(
            judge_provider, question.text, question.answer, answer, timeout=60.0
        )
    return {
        "prediction": answer,
        "f1": token_f1(answer, question.answer),
        "exact_match": normalize_answer(answer) == normalize_answer(question.answer),
        "judge_label": label,
        "judge_raw": judge_raw,
        "answer_ms": answer_ms,
        "judge_ms": judge_ms,
        "answer_usage": answer_usage,
        "judge_usage": judge_usage,
    }


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def mean(key: str) -> float:
        return statistics.mean(float(row.get(key) or 0.0) for row in rows)

    summary: dict[str, Any] = {
        "questions": len(rows),
        "mean_f1": mean("f1"),
        "exact_match_rate": mean("exact_match"),
        "judge_accuracy": (
            sum(1 for row in rows if row.get("judge_label") == "CORRECT") / len(rows)
        ),
        "judge_parse_failures": sum(1 for row in rows if row.get("judge_label") is None),
        "empty_answers": sum(1 for row in rows if not (row.get("prediction") or "").strip()),
        "gold_judge_accuracy": (
            sum(1 for row in rows if row.get("gold_judge_label") == "CORRECT") / len(rows)
            if any(row.get("gold_judge_label") for row in rows)
            else None
        ),
        "mean_answer_ms": mean("answer_ms"),
        "mean_judge_ms": mean("judge_ms"),
        "answer_prompt_tokens": sum(
            int((row.get("answer_usage") or {}).get("prompt_tokens") or 0) for row in rows
        ),
        "answer_completion_tokens": sum(
            int((row.get("answer_usage") or {}).get("completion_tokens") or 0) for row in rows
        ),
        "judge_prompt_tokens": sum(
            int((row.get("judge_usage") or {}).get("prompt_tokens") or 0) for row in rows
        ),
        "judge_completion_tokens": sum(
            int((row.get("judge_usage") or {}).get("completion_tokens") or 0) for row in rows
        ),
    }
    by_category: dict[str, Any] = {}
    for category in sorted({row["category"] for row in rows}):
        subset = [row for row in rows if row["category"] == category]
        by_category[str(category)] = {
            "questions": len(subset),
            "mean_f1": statistics.mean(row["f1"] for row in subset),
            "judge_accuracy": (
                sum(1 for row in subset if row.get("judge_label") == "CORRECT") / len(subset)
            ),
        }
    summary["per_category"] = by_category
    return summary


async def run_turns(args: argparse.Namespace, conversations: list[Conversation]) -> dict[str, Any]:
    from machina.core.provider import get_provider

    selected = _select_questions(
        conversations, max_questions=args.max_questions, require_evidence=True
    )
    provider = get_provider(
        provider=args.provider, model=args.model, read_timeout=args.provider_read_timeout
    )
    judge_provider = get_provider(
        provider=args.judge_provider,
        model=args.judge_model,
        read_timeout=args.provider_read_timeout,
    )
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    judge_semaphore = asyncio.Semaphore(max(1, args.judge_concurrency))
    rows: list[dict[str, Any]] = []

    async def one(conversation_index: int, question: Question) -> dict[str, Any]:
        conversation = conversations[conversation_index]
        turns = _gold_turns(conversation, question)
        evidence = _render_turns(turns)
        outcome = await _answer_and_judge(
            provider=provider,
            judge_provider=judge_provider,
            question=question,
            evidence=evidence,
            answer_prompt=args.answer_prompt,
            answer_max_tokens=args.answer_max_tokens,
            semaphore=semaphore,
            judge_semaphore=judge_semaphore,
        )
        gold_label, gold_raw, gold_usage, gold_ms = await judge_answer(
            judge_provider, question.text, question.answer, str(question.answer)
        )
        return {
            "question": question.text,
            "category": question.category,
            "gold_answer": question.answer,
            "evidence_turns": len(turns),
            "evidence_text": evidence,
            "gold_judge_label": gold_label,
            "gold_judge_raw": gold_raw,
            "gold_judge_usage": gold_usage,
            "gold_judge_ms": gold_ms,
            **outcome,
        }

    for index, (conversation_index, question) in enumerate(selected, 1):
        rows.append(await one(conversation_index, question))
        print(f"\r{index}/{len(selected)}", end="", flush=True)
    print()
    await provider.close()
    await judge_provider.close()
    return {
        "mode": "oracle-turns",
        "answer_prompt": args.answer_prompt,
        "answer_model": f"{args.provider}/{args.model}",
        "judge_model": f"{args.judge_provider}/{args.judge_model}",
        "summary": _summary(rows),
        "questions": rows,
    }


async def run_facts(args: argparse.Namespace, conversations: list[Conversation]) -> dict[str, Any]:
    from machina.core.provider import get_provider
    from machina.db.connection import db

    if not args.index:
        raise SystemExit("--index is required for the facts mode")
    index = MemoryIndex.from_state(
        json.loads(Path(args.index).read_text(encoding="utf-8"))["index_state"]["new"]
    )
    selected = _select_questions(
        conversations, max_questions=args.max_questions, require_evidence=True
    )
    provider = get_provider(
        provider=args.provider, model=args.model, read_timeout=args.provider_read_timeout
    )
    judge_provider = get_provider(
        provider=args.judge_provider,
        model=args.judge_model,
        read_timeout=args.provider_read_timeout,
    )
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    judge_semaphore = asyncio.Semaphore(max(1, args.judge_concurrency))
    rows: list[dict[str, Any]] = []
    await db.connect()
    try:
        for position, (conversation_index, question) in enumerate(selected, 1):
            facts = await _facts_for_question(
                index,
                conversation_index,
                question,
                max_items=args.max_items,
            )
            evidence = _render_facts(facts)
            outcome = await _answer_and_judge(
                provider=provider,
                judge_provider=judge_provider,
                question=question,
                evidence=evidence,
                answer_prompt=args.answer_prompt,
                answer_max_tokens=args.answer_max_tokens,
                semaphore=semaphore,
                judge_semaphore=judge_semaphore,
            )
            rows.append(
                {
                    "question": question.text,
                    "category": question.category,
                    "gold_answer": question.answer,
                    "facts": len(facts),
                    "evidence_text": evidence,
                    **outcome,
                }
            )
            print(f"\r{position}/{len(selected)}", end="", flush=True)
    finally:
        await db.close()
    print()
    await provider.close()
    await judge_provider.close()
    return {
        "mode": "oracle-facts",
        "max_items": args.max_items,
        "answer_prompt": args.answer_prompt,
        "answer_model": f"{args.provider}/{args.model}",
        "judge_model": f"{args.judge_provider}/{args.judge_model}",
        "summary": _summary(rows),
        "questions": rows,
    }


def run_f1(args: argparse.Namespace, conversations: list[Conversation]) -> dict[str, Any]:
    selected = _select_questions(
        conversations, max_questions=args.max_questions, require_evidence=True
    )
    rows: list[dict[str, Any]] = []
    for conversation_index, question in selected:
        conversation = conversations[conversation_index]
        turns = _gold_turns(conversation, question)
        evidence = " ".join(turn.text for turn in turns)
        gold_tokens = _normalize(question.answer).split()
        evidence_tokens = _normalize(evidence).split()
        gold_counter = Counter(gold_tokens)
        evidence_counter = Counter(evidence_tokens)
        intersection = gold_counter & evidence_counter
        overlap = sum(intersection.values())
        grounded_bag_f1 = 0.0 if overlap == 0 else 2 * overlap / (overlap + len(gold_tokens))

        best_span = 0.0
        max_span = min(30, len(evidence_tokens))
        for length in range(1, max_span + 1):
            for start in range(0, len(evidence_tokens) - length + 1):
                span = " ".join(evidence_tokens[start : start + length])
                best_span = max(best_span, token_f1(span, question.answer))

        rows.append(
            {
                "question": question.text,
                "category": question.category,
                "gold_answer": question.answer,
                "gold_tokens": len(gold_tokens),
                "gold_token_coverage_in_evidence": (
                    overlap / len(gold_tokens) if gold_tokens else 0.0
                ),
                "grounded_bag_f1": grounded_bag_f1,
                "best_contiguous_span_f1": best_span,
            }
        )
    summary = {
        "questions": len(rows),
        "grounded_bag_f1_mean": statistics.mean(row["grounded_bag_f1"] for row in rows),
        "best_contiguous_span_f1_mean": statistics.mean(
            row["best_contiguous_span_f1"] for row in rows
        ),
        "gold_token_coverage_mean": statistics.mean(
            row["gold_token_coverage_in_evidence"] for row in rows
        ),
        "questions_with_grounded_bag_f1_ge_090": sum(
            1 for row in rows if row["grounded_bag_f1"] >= 0.90
        ),
        "questions_with_span_f1_ge_090": sum(
            1 for row in rows if row["best_contiguous_span_f1"] >= 0.90
        ),
    }
    by_category = {}
    for category in sorted({row["category"] for row in rows}):
        subset = [row for row in rows if row["category"] == category]
        by_category[str(category)] = {
            "questions": len(subset),
            "grounded_bag_f1_mean": statistics.mean(row["grounded_bag_f1"] for row in subset),
            "best_contiguous_span_f1_mean": statistics.mean(
                row["best_contiguous_span_f1"] for row in subset
            ),
            "ge_090": sum(1 for row in subset if row["grounded_bag_f1"] >= 0.90),
        }
    return {
        "mode": "f1-ceiling",
        "summary": {**summary, "per_category": by_category},
        "questions": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("turns", "facts", "f1"))
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--skip-conversations", type=int, default=0)
    parser.add_argument("--conversations", type=int)
    parser.add_argument("--max-questions", type=int)
    parser.add_argument("--index", help="Index JSON for facts mode")
    parser.add_argument("--max-items", type=int, default=12, help="Facts per question")
    parser.add_argument("--answer-prompt", choices=tuple(ANSWER_PROMPTS), default="memori")
    parser.add_argument("--provider", default="opencode-go")
    parser.add_argument("--model", default="muse-ember-1.1-free")
    parser.add_argument("--judge-provider", default="copilot")
    parser.add_argument("--judge-model", default="gpt-4.1")
    parser.add_argument("--answer-max-tokens", type=int, default=4096)
    parser.add_argument("--provider-read-timeout", type=float, default=300.0)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--judge-concurrency", type=int, default=8)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    os.environ.setdefault("MACHINA_REASONING_EFFORT", "max")
    os.environ.setdefault("MACHINA_EMBEDDING_BACKEND", "local")
    conversations = list(load_locomo(args.dataset))
    if args.skip_conversations:
        conversations = conversations[args.skip_conversations :]
    if args.conversations is not None:
        conversations = conversations[: args.conversations]
    started = time.perf_counter()
    if args.mode == "f1":
        result = run_f1(args, conversations)
    else:
        result = asyncio.run(
            run_turns(args, conversations)
            if args.mode == "turns"
            else run_facts(args, conversations)
        )
    result["wall_seconds"] = time.perf_counter() - started
    result["dataset"] = str(Path(args.dataset))
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result["summary"], indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
