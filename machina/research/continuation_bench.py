"""Replay continuation checkpoints through the PostgreSQL-backed prompt path."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from machina.core.assembler import PromptAssembler, get_token_count
from machina.core.context import context_manager
from machina.core.continuity import build_context_messages, prepare_continuity
from machina.core.session import session_manager
from machina.db.connection import db
from machina.research.locomo import token_f1

_BUDGET = 2400
_SYSTEM = "Answer from this conversation. Use the exact identifier or say 'unknown'."
_FILLER = (
    "We completed an unrelated review of formatting and documentation. "
    "The examples illustrate ordinary implementation notes. "
    "There is no change to any operator instruction in this update. "
)


@dataclass(frozen=True)
class Checkpoint:
    name: str
    question: str
    expected: str
    stale: str = ""


async def _append(session_id: uuid.UUID, role: str, text: str, *, agent_id="harness") -> None:
    await context_manager.add_chunk(
        session_id,
        agent_id,
        f"{role}_message",
        {"content": text},
        token_count=get_token_count(text),
    )


async def _checkpoint(session_id: uuid.UUID, step: Checkpoint, provider, judge) -> dict:
    # Reload the durable session at every checkpoint. Keep question and
    # prediction out of storage so an answer cannot seed a later checkpoint.
    started = time.perf_counter()
    session = await session_manager.get_fresh(session_id)
    if session is None:
        raise RuntimeError("benchmark session disappeared")
    history, summary, recent, boundary = await prepare_continuity(
        session_id, session, context=context_manager, sessions=session_manager
    )
    messages = build_context_messages(
        _SYSTEM,
        summary,
        history,
        PromptAssembler(600),
        session.goal,
        recent,
        [],
        step.question,
        0,
        [],
        _BUDGET,
    )
    prompt = "\n".join(message["content"] for message in messages)
    row = {
        "checkpoint": step.name,
        "question": step.question,
        "expected": step.expected,
        "stale": step.stale or None,
        "expected_visible": step.expected in prompt if step.expected != "unknown" else None,
        "stale_visible": step.stale in prompt if step.stale else None,
        "native_history_visible": any(step.expected in m["content"] for m in history),
        "compacted": boundary is not None,
        "history_messages": len(history),
        "prompt_text_tokens": sum(get_token_count(message["content"]) for message in messages),
        "assembly_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    if provider is not None:
        response = await provider.complete(messages, temperature=0.0, max_tokens=64)
        answer = (response.content or "").strip()
        row.update(
            prediction=answer,
            token_f1=token_f1(answer, step.expected),
            stale_answer=bool(step.stale and step.stale.casefold() in answer.casefold()),
        )
        if judge is not None:
            from machina.research.locomo_memory import JUDGE_PROMPT, _complete, _parse_judge

            row["judge_label"] = _parse_judge(
                await _complete(
                    judge,
                    JUDGE_PROMPT.format(
                        question=step.question,
                        gold_answer=step.expected,
                        generated_answer=answer,
                    ),
                )
            )
    row["wall_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return row


async def _run_scenario(name: str, steps, *, goal=None, provider=None, judge=None) -> list[dict]:
    session = await session_manager.create(
        title=f"Continuation benchmark {name}",
        goal=goal,
        context_budget=_BUDGET,
        execution_mode="ask",
    )
    rows = []
    try:
        for step in steps:
            if isinstance(step, Checkpoint):
                rows.append(
                    {
                        "scenario": name,
                        **await _checkpoint(session.id, step, provider, judge),
                    }
                )
            else:
                role, text = step
                await _append(session.id, role, text)
    finally:
        await session_manager.delete(session.id)
    return rows


async def _cross_session_updates(provider, judge) -> dict:
    from machina.memory.consolidator import MemoryConsolidator
    from machina.memory.embeddings import embed_query, embedding_status
    from machina.memory.retriever import MemoryRetriever
    from machina.research.locomo_memory import ANSWER_PROMPT, JUDGE_PROMPT, _complete, _parse_judge

    agent_id = f"continuation-{uuid.uuid4().hex}"
    sessions = []
    scores = []
    ingested = []
    consolidator = MemoryConsolidator(llm_provider=provider)
    retriever = MemoryRetriever(rerank=False)
    timeline = (
        (
            "On 2025-02-01, I set the deployment ring to cedar-427.",
            (Checkpoint("before_update", "What is the current deployment ring?", "cedar-427"),),
        ),
        (
            "On 2025-03-02, I changed the deployment ring to quartz-614. It replaced cedar-427.",
            (
                Checkpoint(
                    "after_update",
                    "What is the current deployment ring?",
                    "quartz-614",
                    "cedar-427",
                ),
                Checkpoint(
                    "historical_value", "What was the original deployment ring?", "cedar-427"
                ),
                Checkpoint("abstention", "What is the rollback ring?", "unknown"),
            ),
        ),
    )
    try:
        for message, checkpoints in timeline:
            source = await session_manager.create(
                title="Continuation source", agent_id=agent_id, execution_mode="ask"
            )
            sessions.append(source.id)
            await _append(source.id, "user", message, agent_id=agent_id)
            result = await consolidator.consolidate_session(source.id, agent_id)
            if result.status != "complete" or not result.entries:
                raise RuntimeError(
                    f"cross-session ingestion produced no durable facts ({result.status})"
                )
            ingested.append(len(result.entries))

            # The question arrives in a fresh session with no source turns.
            # Only scoped memory retrieved through the production digest is shown.
            target = await session_manager.create(
                title="Continuation checkpoint", agent_id=agent_id, execution_mode="ask"
            )
            sessions.append(target.id)
            for step in checkpoints:
                started = time.perf_counter()
                vector = await embed_query(step.question)
                digest = await retriever.retrieve_digest(
                    step.question,
                    agent_id=agent_id,
                    session_id=target.id,
                    query_embedding=vector,
                    persona_enabled=False,
                    adaptive_dates=True,
                )
                retrieval_ms = (time.perf_counter() - started) * 1000
                prediction = await _complete(
                    provider,
                    ANSWER_PROMPT.format(memories=digest.text, question=step.question),
                    max_tokens=64,
                )
                assessed = await _complete(
                    judge,
                    JUDGE_PROMPT.format(
                        question=step.question,
                        gold_answer=step.expected,
                        generated_answer=prediction,
                    ),
                )
                scores.append(
                    {
                        "checkpoint": step.name,
                        "question": step.question,
                        "expected": step.expected,
                        "prediction": prediction,
                        "token_f1": token_f1(prediction, step.expected),
                        "judge_label": _parse_judge(assessed),
                        "stale_answer": bool(
                            step.stale and step.stale.casefold() in prediction.casefold()
                        ),
                        "expected_visible": step.expected in digest.text
                        if step.expected != "unknown"
                        else None,
                        "stale_visible": step.stale in digest.text if step.stale else None,
                        "evidence_tokens": get_token_count(digest.text),
                        "digest_text": digest.text,
                        "retrieval_ms": round(retrieval_ms, 2),
                        "wall_ms": round((time.perf_counter() - started) * 1000, 2),
                    }
                )
    finally:
        await db.execute("DELETE FROM memories WHERE agent_id = $1", agent_id)
        for session_id in sessions:
            await session_manager.delete(session_id)
    return {
        "ingested_facts_by_session": ingested,
        "embedding": embedding_status(),
        "scores": scores,
    }


async def evaluate_continuation(provider=None, judge=None) -> dict:
    """Measure update answers and compaction visibility in separate suites."""
    began = time.perf_counter()
    update = [
        ("user", "The deployment ring is cedar-427."),
        Checkpoint("before_update", "What is the current deployment ring?", "cedar-427"),
        ("user", "Change the deployment ring to quartz-614. This supersedes cedar-427."),
        Checkpoint(
            "after_update", "What is the current deployment ring?", "quartz-614", "cedar-427"
        ),
        Checkpoint("historical_value", "What was the original deployment ring?", "cedar-427"),
        Checkpoint("abstention", "What is the rollback ring?", "unknown"),
    ]
    updates = await _run_scenario("knowledge_update", update, provider=provider, judge=judge)

    constraint = "opal-819"
    instruction = f"The release task must target the {constraint} workspace."
    question = "Which workspace must this release task target?"
    compaction = [
        ("user", instruction),
        Checkpoint("before_compaction", question, constraint),
        *[
            (role, text)
            for index in range(18)
            for role, text in (
                ("user", f"Unrelated progress update {index}. {_FILLER * 3}"),
                ("assistant", "Progress acknowledged."),
            )
        ],
        Checkpoint("after_compaction", question, constraint),
        Checkpoint("after_reload", question, constraint),
    ]
    rendered = []
    for name, goal in (("history_only", None), ("explicit_goal", instruction)):
        rendered += await _run_scenario(name, compaction, goal=goal, provider=provider, judge=judge)
    cross_session = await _cross_session_updates(provider, judge) if judge is not None else None
    return {
        "mode": "continuation",
        "answer_mode": "live" if provider is not None else "prompt_inspection",
        "judge_mode": "live" if judge is not None else None,
        "oracle_evidence": False,
        "context_budget": _BUDGET,
        "same_session_knowledge_update": updates,
        "cross_session_knowledge_update": cross_session,
        "compaction_survival": rendered,
        "wall_seconds": round(time.perf_counter() - began, 3),
    }


async def _run(args) -> dict:
    from machina.core.provider import get_provider

    db.dsn = args.db_url
    await db.connect()
    provider = judge = None
    try:
        await db.initialize_schema()
        if args.answers:
            provider = get_provider(provider="chatgpt", model="gpt-6.1-sol")
            judge = get_provider(provider="copilot", model="gpt-4.1")
        report = await evaluate_continuation(provider, judge)
        if args.answers:
            report["answer_route"] = "chatgpt/gpt-6.1-sol"
            report["judge_route"] = "copilot/gpt-4.1"
        return report
    finally:
        try:
            for client in (judge, provider):
                if client is not None:
                    await client.close()
        finally:
            await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-url", required=True, help="Disposable local PostgreSQL DSN")
    parser.add_argument(
        "--answers", action="store_true", help="Run sequential answer and judge calls"
    )
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    target = urlsplit(args.db_url)
    if target.hostname not in {"localhost", "127.0.0.1", "::1"} or not re.fullmatch(
        r"/machina_(?:continuation|desktop)_test_[0-9a-f]{32}", target.path
    ):
        parser.error("a disposable localhost Machina continuation test database is required")
    output = json.dumps(asyncio.run(_run(args)), indent=2) + "\n"
    if args.report:
        args.report.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
