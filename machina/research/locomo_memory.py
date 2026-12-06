"""LoCoMo evaluation for the production memory pipeline.

The raw-turn benchmark in :mod:`machina.research.locomo` measures archive/RAG
retrieval. This module measures the other half: sessions are consolidated into
durable facts with the production consolidator, retrieved with the production
hybrid retriever, and answered from a bounded memory digest.

The module also exposes the controlled seams needed for an honest A/B replay:

* ``--prompt-variants new,old`` compares the current extraction prompt with the
  pre-attribution prompt on the same session text.
* ``--fusion-modes rrf,weighted`` compares rank fusion with the historical
  weighted-sum merge over the same index.
* ``--answers`` adds token-F1 and optional LLM-judge accuracy; without it only
  retrieval is scored, so ranking changes can be evaluated without paying for
  answer inference.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from machina.core.assembler import get_token_count
from machina.research.locomo import (
    Conversation,
    DialogueTurn,
    Question,
    load_locomo,
    normalize_answer,
    token_f1,
)

__all__ = [
    "MemoryAnswerMetrics",
    "MemoryIndex",
    "SessionRetrievalMetrics",
    "build_memory_index",
    "evaluate_memory_answers",
    "evaluate_session_retrieval",
    "format_session",
    "main",
]

#: Pre-attribution extraction prompt (commit 914d85ce) used only for A/B runs.
LEGACY_EXTRACTION_PROMPT = """You are a memory extraction system. Given a conversation, extract durable memories that would be useful in future conversations.

Extract:
- User preferences ("user prefers concise responses")
- Decisions ("chose PostgreSQL over MongoDB for the project")
- Facts ("user's account ID is 4782, subscription tier: Pro")
- Task outcomes ("deployment failed due to port conflict")

Do NOT extract:
- Small talk and greetings
- Redundant confirmations ("ok", "thanks")
- Ephemeral state (weather readings, stock prices)

Return a JSON array of objects with these fields:
- content: the memory content (string)
- category: one of "preference", "decision", "fact", "event", "transient"
- importance: float between 0 and 1
- explicitly_important: boolean (true if user explicitly said "remember this")

Return ONLY the JSON array, no other text."""

#: Memori's published answer prompt (same task framing and date instructions).
ANSWER_PROMPT = """You are an intelligent memory assistant tasked with retrieving accurate information from conversation memories.

# CONTEXT:
You have access to timestamped factual memories extracted from conversations.
They are the only evidence you may use to answer the benchmark question.

# INSTRUCTIONS:
1. Carefully analyze all provided memories.
2. Pay special attention to the timestamps to determine the answer.
3. If the question asks about a specific event or fact, look for direct evidence.
4. If the memories contain contradictory information, prioritize the most recent memory.
5. If there is a question about time references (like "last year", "two months ago", etc.),
   calculate the actual date based on the memory timestamp. For example, if a memory from
   4 May 2022 mentions "went to India last year," then the trip occurred in 2021.
6. Always convert relative time references to specific dates, months, or years.
7. Focus only on the content of the memories. Do not confuse character
   names mentioned in memories with the actual users who created those memories.
8. The answer should be less than 5-6 words.

# APPROACH (Think step by step):
1. First, examine all memories that contain information related to the question.
2. Examine the timestamps and content carefully.
3. Look for explicit mentions of dates, times, locations, or events that answer the question.
4. If the answer requires calculation, show your work.
5. Formulate a precise, concise answer based solely on the evidence in the memories.
6. Double-check that your answer directly addresses the question asked.

{memories}

Question: {question}
Answer:"""

#: Memori's published judge prompt (CORRECT/WRONG, generous on paraphrase/date).
JUDGE_PROMPT = """Your task is to label an answer to a question as 'CORRECT' or 'WRONG'. You will be given the following data:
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

Question: {question}
Gold answer: {gold_answer}
Generated answer: {generated_answer}

Return a JSON object with the key "label" and value "CORRECT" or "WRONG".
"""

_DATE_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*|\s*```", re.IGNORECASE)


@dataclass
class MemoryIndex:
    """A replay index: one agent per conversation, one session per dialogue session."""

    variant: str
    agent_ids: dict[int, str]
    session_ids: list[uuid.UUID]
    dialogue_sessions: dict[tuple[int, str], uuid.UUID]
    fact_counts: dict[int, int]
    total_facts: int
    date_facts: int
    attributed_facts: int
    examples: list[str] = field(default_factory=list)
    empty_sessions: int = 0
    extraction_provider: str | None = None
    extraction_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": self.variant,
            "extraction_provider": self.extraction_provider,
            "extraction_model": self.extraction_model,
            "conversations": len(self.agent_ids),
            "sessions": len(self.session_ids),
            "sessions_without_facts": self.empty_sessions,
            "facts": self.total_facts,
            "facts_per_conversation": dict(sorted(self.fact_counts.items())),
            "date_coverage": round(self.date_facts / self.total_facts, 4)
            if self.total_facts
            else 0.0,
            "attribution_coverage": round(self.attributed_facts / self.total_facts, 4)
            if self.total_facts
            else 0.0,
            "examples": self.examples[:8],
        }

    def to_state(self) -> dict[str, Any]:
        """JSON-safe index identity for resuming a failed benchmark run."""
        return {
            "variant": self.variant,
            "extraction_provider": self.extraction_provider,
            "extraction_model": self.extraction_model,
            "agent_ids": {str(key): value for key, value in self.agent_ids.items()},
            "session_ids": [str(value) for value in self.session_ids],
            "dialogue_sessions": {
                f"{conversation}|{dia_id}": str(session_id)
                for (conversation, dia_id), session_id in self.dialogue_sessions.items()
            },
            "fact_counts": {str(key): value for key, value in self.fact_counts.items()},
            "total_facts": self.total_facts,
            "date_facts": self.date_facts,
            "attributed_facts": self.attributed_facts,
            "empty_sessions": self.empty_sessions,
            "examples": list(self.examples),
        }

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> MemoryIndex:
        """Rebuild an index from :meth:`to_state` output."""
        return cls(
            variant=str(state["variant"]),
            agent_ids={int(key): value for key, value in state["agent_ids"].items()},
            session_ids=[uuid.UUID(value) for value in state["session_ids"]],
            dialogue_sessions={
                (int(key.split("|", 1)[0]), key.split("|", 1)[1]): uuid.UUID(value)
                for key, value in state["dialogue_sessions"].items()
            },
            fact_counts={int(key): value for key, value in state["fact_counts"].items()},
            total_facts=int(state["total_facts"]),
            date_facts=int(state["date_facts"]),
            attributed_facts=int(state["attributed_facts"]),
            examples=list(state.get("examples", [])),
            empty_sessions=int(state.get("empty_sessions", 0)),
            extraction_provider=state.get("extraction_provider"),
            extraction_model=state.get("extraction_model"),
        )


@dataclass(frozen=True)
class SessionRetrievalMetrics:
    """Session-level recall for consolidated facts.

    Gold dialogue IDs are mapped to their source session; a retrieved memory
    counts as a hit when its stored session is one of the sessions that holds
    annotated evidence. This is the memory-pipeline analogue of turn recall.
    """

    questions: int
    evidence_session_recall: float
    hit_rate: float
    mean_reciprocal_rank: float
    k: int
    max_items: int
    mean_selected_facts: float
    mean_evidence_tokens: float
    mean_retrieval_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MemoryAnswerMetrics:
    """Answer accuracy from retrieved memories."""

    questions: int
    skipped_questions: int
    mean_f1: float
    exact_match_rate: float
    judge_accuracy: float | None
    mean_evidence_tokens: float
    mean_evidence_chars: float
    mean_retrieval_ms: float
    per_category: dict[int, dict[str, Any]]
    scores: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, include_scores: bool = False) -> dict[str, Any]:
        result = asdict(self)
        if not include_scores:
            result.pop("scores", None)
        return result


def _session_groups(turns: Sequence[DialogueTurn]) -> list[tuple[str, list[DialogueTurn]]]:
    """Group contiguous turns by their source session key."""
    groups: list[tuple[str, list[DialogueTurn]]] = []
    for turn in turns:
        key = turn.session_key or turn.recorded_at or "session_0"
        if not groups or groups[-1][0] != key:
            groups.append((key, []))
        groups[-1][1].append(turn)
    return groups


def format_session(turns: Sequence[DialogueTurn], recorded_at: str) -> str:
    """Render one session with its recorded date and speaker attribution."""
    lines = [f"[Recorded date: {recorded_at or 'unknown'}]"]
    lines.extend(f"{turn.speaker} [{turn.dia_id}]: {turn.text}" for turn in turns)
    return "\n".join(lines)


def _select_questions(
    conversations: Sequence[Conversation],
    *,
    category: int | None = None,
    max_questions: int | None = None,
    require_evidence: bool,
) -> list[tuple[int, Question]]:
    """Select non-adversarial questions, optionally balanced across categories."""
    selected: list[tuple[int, Question]] = []
    for conversation_index, conversation in enumerate(conversations):
        for question in conversation.questions:
            if question.category == 5:
                continue
            if category is not None and question.category != category:
                continue
            if require_evidence and not question.evidence:
                continue
            selected.append((conversation_index, question))
    if max_questions is None or len(selected) <= max_questions:
        return selected
    buckets: dict[int | None, list[tuple[int, Question]]] = defaultdict(list)
    for item in selected:
        buckets[item[1].category].append(item)
    balanced: list[tuple[int, Question]] = []
    keys = sorted(buckets, key=lambda value: (value is None, value))
    while len(balanced) < max_questions:
        progressed = False
        for key in keys:
            if buckets[key] and len(balanced) < max_questions:
                balanced.append(buckets[key].pop(0))
                progressed = True
        if not progressed:
            break
    return balanced


async def _cleanup_agents(prefix: str) -> None:
    from machina.db.connection import db

    await db.execute("DELETE FROM memories WHERE agent_id LIKE $1", f"{prefix}%")
    await db.execute("DELETE FROM sessions WHERE agent_id LIKE $1", f"{prefix}%")
    await db.execute(
        "DELETE FROM memory_entities WHERE id NOT IN "
        "(SELECT DISTINCT entity_id FROM memory_entity_mentions)"
    )


async def _reset_access(prefix: str) -> None:
    from machina.db.connection import db

    await db.execute(
        "UPDATE memories SET last_accessed = NULL, access_count = 0 WHERE agent_id LIKE $1",
        f"{prefix}%",
    )


async def _count_empty_sessions(prefix: str) -> int:
    """Count sessions whose extraction produced no stored facts."""
    from machina.db.connection import db

    row = await db.fetchrow(
        "SELECT count(*) AS count FROM sessions s "
        "WHERE s.agent_id LIKE $1 "
        "AND NOT EXISTS (SELECT 1 FROM memories m WHERE m.session_id = s.id)",
        f"{prefix}%",
    )
    return int(row["count"]) if row is not None else 0


async def build_memory_index(
    conversations: Sequence[Conversation],
    provider: Any,
    *,
    variant: str,
    prefix: str,
    max_sessions: int | None = None,
    extraction_prompt: str | None = None,
    extraction_provider: str | None = None,
    extraction_model: str | None = None,
    concurrency: int = 2,
) -> MemoryIndex:
    """Replay each conversation session through the production consolidator.

    Sessions within one conversation run sequentially so normalized-content
    dedup sees the facts written earlier; different conversations run in
    parallel because they use separate agent scopes.
    """
    from machina.core.exceptions import RateLimitError
    from machina.core.session import session_manager
    from machina.db.connection import db
    from machina.memory.consolidator import MemoryConsolidator

    await db.connect()
    await _cleanup_agents(prefix)
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def ingest(conversation_index: int, conversation: Conversation) -> tuple:
        async with semaphore:
            agent_id = f"{prefix}-c{conversation_index}"
            consolidator = MemoryConsolidator(
                llm_provider=provider,
                extraction_prompt=extraction_prompt,
            )
            speakers = {turn.speaker for turn in conversation.turns if turn.speaker}
            groups = _session_groups(conversation.turns)
            if max_sessions is not None:
                groups = groups[:max_sessions]
            session_ids: list[uuid.UUID] = []
            dialogue_sessions: dict[tuple[int, str], uuid.UUID] = {}
            facts: list[Any] = []
            empty_sessions = 0
            for session_key, turns in groups:
                session = await session_manager.create(
                    title=f"LoCoMo {conversation_index} {session_key}",
                    agent_id=agent_id,
                )
                session_ids.append(session.id)
                for turn in turns:
                    dialogue_sessions[(conversation_index, turn.dia_id)] = session.id
                text = format_session(turns, turns[0].recorded_at)
                session_facts: list[Any] = []
                for attempt in range(3):
                    try:
                        session_facts = await consolidator.consolidate_from_text(
                            text,
                            session_id=session.id,
                            agent_id=agent_id,
                            strict=True,
                        )
                        break
                    except RateLimitError:
                        raise
                    except Exception:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(2**attempt)
                if not session_facts:
                    empty_sessions += 1
                facts.extend(session_facts)
            date_facts = sum(bool(_DATE_RE.search(entry.content)) for entry in facts)
            attributed = sum(
                any(speaker.lower() in entry.content.lower() for speaker in speakers)
                for entry in facts
            )
            return (
                conversation_index,
                agent_id,
                session_ids,
                dialogue_sessions,
                facts,
                date_facts,
                attributed,
                empty_sessions,
            )

    results = await asyncio.gather(
        *(ingest(index, conversation) for index, conversation in enumerate(conversations))
    )
    agent_ids: dict[int, str] = {}
    session_ids: list[uuid.UUID] = []
    dialogue_sessions: dict[tuple[int, str], uuid.UUID] = {}
    fact_counts: dict[int, int] = {}
    examples: list[str] = []
    total_facts = date_facts = attributed = empty_sessions = 0
    for (
        conversation_index,
        agent_id,
        conversation_sessions,
        conversation_dialogues,
        facts,
        conversation_date_facts,
        conversation_attributed,
        conversation_empty_sessions,
    ) in results:
        agent_ids[conversation_index] = agent_id
        session_ids.extend(conversation_sessions)
        dialogue_sessions.update(conversation_dialogues)
        fact_counts[conversation_index] = len(facts)
        total_facts += len(facts)
        date_facts += conversation_date_facts
        attributed += conversation_attributed
        empty_sessions += conversation_empty_sessions
        examples.extend(entry.content for entry in facts[:4])
    return MemoryIndex(
        variant=variant,
        agent_ids=agent_ids,
        session_ids=session_ids,
        dialogue_sessions=dialogue_sessions,
        fact_counts=fact_counts,
        total_facts=total_facts,
        date_facts=date_facts,
        attributed_facts=attributed,
        examples=examples,
        empty_sessions=empty_sessions,
        extraction_provider=extraction_provider,
        extraction_model=extraction_model,
    )


def _retriever(fusion_mode: str):
    from machina.memory.retriever import MemoryRetriever

    return MemoryRetriever(
        fusion_mode=fusion_mode,
        rerank=False,
        persona_enabled=False,
    )


async def evaluate_session_retrieval(
    conversations: Sequence[Conversation],
    index: MemoryIndex,
    *,
    fusion_mode: str,
    max_items: int = 6,
    max_chars: int = 1200,
    candidate_limit: int = 16,
    category: int | None = None,
    max_questions: int | None = None,
    concurrency: int = 4,
) -> SessionRetrievalMetrics:
    """Score whether retrieved facts come from sessions that hold gold evidence."""
    from machina.memory.embeddings import embed_query

    retriever = _retriever(fusion_mode)
    questions = _select_questions(
        conversations,
        category=category,
        max_questions=max_questions,
        require_evidence=True,
    )
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def score_one(conversation_index: int, question: Question) -> tuple:
        async with semaphore:
            agent_id = index.agent_ids[conversation_index]
            query_embedding = await embed_query(question.text)
            started = time.perf_counter()
            digest = await retriever.retrieve_digest(
                question.text,
                agent_id=agent_id,
                query_embedding=query_embedding,
                max_items=max_items,
                max_chars=max_chars,
                candidate_limit=candidate_limit,
                persona_enabled=False,
            )
            elapsed = (time.perf_counter() - started) * 1000
            gold_sessions = {
                index.dialogue_sessions[(conversation_index, dialogue_id)]
                for dialogue_id in question.evidence
                if (conversation_index, dialogue_id) in index.dialogue_sessions
            }
            ranked_sessions: list[uuid.UUID] = []
            for memory in digest.selected:
                session_id = memory.memory.session_id
                if session_id is not None and session_id not in ranked_sessions:
                    ranked_sessions.append(session_id)
            found = gold_sessions.intersection(ranked_sessions)
            reciprocal = next(
                (
                    1 / rank
                    for rank, session_id in enumerate(ranked_sessions, 1)
                    if session_id in gold_sessions
                ),
                0.0,
            )
            return (
                len(found) / len(gold_sessions) if gold_sessions else 0.0,
                bool(found),
                reciprocal,
                len(digest.selected),
                get_token_count(digest.text),
                elapsed,
            )

    rows = await asyncio.gather(
        *(score_one(conversation_index, question) for conversation_index, question in questions)
    )
    if not rows:
        raise ValueError("no questions with annotated evidence")
    return SessionRetrievalMetrics(
        questions=len(rows),
        evidence_session_recall=statistics.mean(row[0] for row in rows),
        hit_rate=statistics.mean(row[1] for row in rows),
        mean_reciprocal_rank=statistics.mean(row[2] for row in rows),
        k=max_items,
        max_items=max_items,
        mean_selected_facts=statistics.mean(row[3] for row in rows),
        mean_evidence_tokens=statistics.mean(row[4] for row in rows),
        mean_retrieval_ms=statistics.mean(row[5] for row in rows),
    )


async def _complete(provider: Any, prompt: str, *, max_tokens: int = 64, retries: int = 3) -> str:
    for attempt in range(max(1, retries)):
        try:
            response = await provider.complete(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=max_tokens,
            )
            return (response.content or "").strip()
        except Exception:
            if attempt + 1 >= max(1, retries):
                raise
            await asyncio.sleep(2**attempt)
    return ""


def _parse_judge(response: str) -> str | None:
    cleaned = _JSON_FENCE_RE.sub("", response or "").strip()
    try:
        parsed = json.loads(cleaned)
        label = str(parsed.get("label", "")).upper()
        if label in {"CORRECT", "WRONG"}:
            return label
    except (json.JSONDecodeError, AttributeError):
        pass
    upper = (response or "").upper()
    has_correct = "CORRECT" in upper
    has_wrong = "WRONG" in upper
    if has_correct and not has_wrong:
        return "CORRECT"
    if has_wrong and not has_correct:
        return "WRONG"
    return None


async def evaluate_memory_answers(
    conversations: Sequence[Conversation],
    index: MemoryIndex,
    provider: Any,
    *,
    fusion_mode: str,
    max_items: int = 6,
    max_chars: int = 1200,
    candidate_limit: int = 16,
    category: int | None = None,
    max_questions: int | None = None,
    judge: bool = False,
    concurrency: int = 4,
    prior_scores: Sequence[dict[str, Any]] = (),
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> MemoryAnswerMetrics:
    """Answer LoCoMo questions from retrieved memory digests and score them.

    ``prior_scores`` resumes a partially completed arm without repeating model
    calls, and ``checkpoint`` is invoked as each question finishes so a later
    provider failure cannot discard completed answers.
    """
    from machina.memory.embeddings import embed_query

    retriever = _retriever(fusion_mode)
    questions = _select_questions(
        conversations,
        category=category,
        max_questions=max_questions,
        require_evidence=False,
    )
    prior_by_question = {str(score.get("question")): score for score in prior_scores}
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def answer_one(conversation_index: int, question: Question) -> dict[str, Any]:
        async with semaphore:
            cached = prior_by_question.get(question.text)
            if cached is not None:
                return cached
            agent_id = index.agent_ids[conversation_index]
            query_embedding = await embed_query(question.text)
            started = time.perf_counter()
            digest = await retriever.retrieve_digest(
                question.text,
                agent_id=agent_id,
                query_embedding=query_embedding,
                max_items=max_items,
                max_chars=max_chars,
                candidate_limit=candidate_limit,
                persona_enabled=False,
            )
            retrieval_ms = (time.perf_counter() - started) * 1000
            memories = digest.text or "No relevant memories were found."
            answer = await _complete(
                provider,
                ANSWER_PROMPT.format(memories=memories, question=question.text),
            )
            label = None
            if judge:
                judged = await _complete(
                    provider,
                    JUDGE_PROMPT.format(
                        question=question.text,
                        gold_answer=question.answer,
                        generated_answer=answer,
                    ),
                )
                label = _parse_judge(judged)
            result = {
                "question": question.text,
                "category": question.category,
                "gold_answer": question.answer,
                "prediction": answer,
                "f1": token_f1(answer, question.answer),
                "exact_match": normalize_answer(answer) == normalize_answer(question.answer),
                "judge_label": label,
                "evidence_tokens": get_token_count(memories),
                "evidence_chars": len(memories),
                "retrieval_ms": retrieval_ms,
            }
            if checkpoint is not None:
                checkpoint(result)
            return result

    scores = await asyncio.gather(
        *(answer_one(conversation_index, question) for conversation_index, question in questions)
    )
    if not scores:
        raise ValueError("no questions to answer")
    per_category: dict[int, dict[str, Any]] = {}
    for category_value in sorted({score["category"] for score in scores if score["category"]}):
        subset = [score for score in scores if score["category"] == category_value]
        labels = [score["judge_label"] for score in subset if score["judge_label"]]
        per_category[category_value] = {
            "questions": len(subset),
            "mean_f1": statistics.mean(score["f1"] for score in subset),
            "exact_match_rate": statistics.mean(score["exact_match"] for score in subset),
            "judge_accuracy": (
                statistics.mean(label == "CORRECT" for label in labels) if labels else None
            ),
        }
    labels = [score["judge_label"] for score in scores if score["judge_label"]]
    return MemoryAnswerMetrics(
        questions=len(scores),
        skipped_questions=0,
        mean_f1=statistics.mean(score["f1"] for score in scores),
        exact_match_rate=statistics.mean(score["exact_match"] for score in scores),
        judge_accuracy=statistics.mean(label == "CORRECT" for label in labels) if labels else None,
        mean_evidence_tokens=statistics.mean(score["evidence_tokens"] for score in scores),
        mean_evidence_chars=statistics.mean(score["evidence_chars"] for score in scores),
        mean_retrieval_ms=statistics.mean(score["retrieval_ms"] for score in scores),
        per_category=per_category,
        scores=list(scores),
    )


async def evaluate_lexical_answers(
    conversations: Sequence[Conversation],
    provider: Any,
    *,
    k: int = 8,
    category: int | None = None,
    max_questions: int | None = None,
    judge: bool = False,
    source_metadata: bool = True,
    concurrency: int = 4,
    prior_scores: Sequence[dict[str, Any]] = (),
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> MemoryAnswerMetrics:
    """Raw-turn lexical baseline scored with the same answer prompt and judge."""
    from machina.research.locomo import lexical_retrieve

    questions = _select_questions(
        conversations,
        category=category,
        max_questions=max_questions,
        require_evidence=False,
    )
    prior_by_question = {str(score.get("question")): score for score in prior_scores}
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def answer_one(conversation_index: int, question: Question) -> dict[str, Any]:
        async with semaphore:
            cached = prior_by_question.get(question.text)
            if cached is not None:
                return cached
            conversation = conversations[conversation_index]
            turns = {turn.dia_id: turn for turn in conversation.turns}
            identifiers = lexical_retrieve(question.text, conversation.turns, k)
            evidence: list[str] = []
            for dia_id in identifiers:
                turn = turns.get(dia_id)
                if turn is None:
                    continue
                if source_metadata:
                    source = " · ".join(part for part in (turn.recorded_at, turn.speaker) if part)
                    evidence.append(f"[{source}] {turn.text}" if source else turn.text)
                else:
                    evidence.append(turn.text)
            memories = (
                "\n".join(f"- {text}" for text in evidence) or "No relevant memories were found."
            )
            started = time.perf_counter()
            answer = await _complete(
                provider,
                ANSWER_PROMPT.format(memories=memories, question=question.text),
            )
            retrieval_ms = (time.perf_counter() - started) * 1000
            label = None
            if judge:
                judged = await _complete(
                    provider,
                    JUDGE_PROMPT.format(
                        question=question.text,
                        gold_answer=question.answer,
                        generated_answer=answer,
                    ),
                )
                label = _parse_judge(judged)
            result = {
                "question": question.text,
                "category": question.category,
                "gold_answer": question.answer,
                "prediction": answer,
                "f1": token_f1(answer, question.answer),
                "exact_match": normalize_answer(answer) == normalize_answer(question.answer),
                "judge_label": label,
                "evidence_tokens": get_token_count(memories),
                "evidence_chars": len(memories),
                "retrieval_ms": retrieval_ms,
            }
            if checkpoint is not None:
                checkpoint(result)
            return result

    scores = await asyncio.gather(
        *(answer_one(conversation_index, question) for conversation_index, question in questions)
    )
    if not scores:
        raise ValueError("no questions to answer")
    per_category: dict[int, dict[str, Any]] = {}
    for category_value in sorted({score["category"] for score in scores if score["category"]}):
        subset = [score for score in scores if score["category"] == category_value]
        labels = [score["judge_label"] for score in subset if score["judge_label"]]
        per_category[category_value] = {
            "questions": len(subset),
            "mean_f1": statistics.mean(score["f1"] for score in subset),
            "exact_match_rate": statistics.mean(score["exact_match"] for score in subset),
            "judge_accuracy": (
                statistics.mean(label == "CORRECT" for label in labels) if labels else None
            ),
        }
    labels = [score["judge_label"] for score in scores if score["judge_label"]]
    return MemoryAnswerMetrics(
        questions=len(scores),
        skipped_questions=0,
        mean_f1=statistics.mean(score["f1"] for score in scores),
        exact_match_rate=statistics.mean(score["exact_match"] for score in scores),
        judge_accuracy=statistics.mean(label == "CORRECT" for label in labels) if labels else None,
        mean_evidence_tokens=statistics.mean(score["evidence_tokens"] for score in scores),
        mean_evidence_chars=statistics.mean(score["evidence_chars"] for score in scores),
        mean_retrieval_ms=statistics.mean(score["retrieval_ms"] for score in scores),
        per_category=per_category,
        scores=list(scores),
    )


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    from machina.core.provider import get_provider
    from machina.db.connection import db

    conversations = load_locomo(args.dataset)
    if args.skip_conversations:
        conversations = conversations[args.skip_conversations :]
    if args.conversations is not None:
        conversations = conversations[: args.conversations]
    variants = [
        value.strip()
        for value in args.prompt_variants.split(",")
        if value.strip() and value.strip() != "none"
    ]
    fusion_modes = [value.strip() for value in args.fusion_modes.split(",") if value.strip()]
    if not fusion_modes:
        raise ValueError("at least one fusion mode is required")
    if not variants and not args.baseline_lexical:
        raise ValueError("at least one prompt variant or --baseline-lexical is required")
    prefix = args.agent_prefix or f"locomo-memory-{uuid.uuid4().hex[:10]}"
    provider = get_provider(provider=args.provider, model=args.model)
    output: dict[str, Any] = {
        "dataset": str(Path(args.dataset)),
        "provider": args.provider,
        "model": getattr(provider, "model", None) or args.model,
        "conversations": len(conversations),
        "index": {},
        "index_state": {},
        "retrieval": {},
        "answers": {},
        "baseline": {},
        "partial": {},
        "status": "running",
    }
    model_name = getattr(provider, "model", None) or args.model
    await db.connect()
    reused: set[str] = set()
    if args.reuse_index:
        prior = json.loads(Path(args.reuse_index).read_text(encoding="utf-8"))
        output["index"] = prior.get("index", {})
        output["index_state"] = prior.get("index_state", {})
        output["retrieval"] = prior.get("retrieval", {})
        output["answers"] = prior.get("answers", {}) if args.answers else {}
        output["baseline"] = prior.get("baseline", {})
        output["partial"] = prior.get("partial", {})
    succeeded = False

    def persist() -> None:
        if args.output:
            path = Path(args.output)
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(
                json.dumps(output, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            temporary.replace(path)

    def arm_state(key: str, config: dict[str, Any]) -> dict[str, Any]:
        entry = output["partial"].get(key)
        if (
            not isinstance(entry, dict)
            or entry.get("provider") != args.provider
            or entry.get("model") != model_name
            or entry.get("config") != config
        ):
            entry = {
                "provider": args.provider,
                "model": model_name,
                "config": config,
                "scores": [],
            }
            output["partial"][key] = entry
        return entry

    def arm_checkpoint(entry: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
        def save(score: dict[str, Any]) -> None:
            entry["scores"].append(score)
            persist()

        return save

    try:
        for variant in variants:
            variant_prefix = f"{prefix}-{variant}"
            prompt = LEGACY_EXTRACTION_PROMPT if variant == "old" else None
            if args.reuse_index and variant in output["index_state"]:
                index = MemoryIndex.from_state(output["index_state"][variant])
                prior_index = output["index"].get(variant, {})
                index.extraction_provider = (
                    index.extraction_provider
                    or prior_index.get("extraction_provider")
                    or prior.get("provider")
                )
                index.extraction_model = (
                    index.extraction_model
                    or prior_index.get("extraction_model")
                    or prior.get("model")
                )
                index.empty_sessions = await _count_empty_sessions(variant_prefix)
                reused.add(variant)
                output["index"][variant] = index.to_dict()
            else:
                index = await build_memory_index(
                    conversations,
                    provider,
                    variant=variant,
                    prefix=variant_prefix,
                    max_sessions=args.sessions,
                    extraction_prompt=prompt,
                    extraction_provider=args.provider,
                    extraction_model=getattr(provider, "model", None) or args.model,
                    concurrency=args.concurrency,
                )
                output["index"][variant] = index.to_dict()
                output["index_state"][variant] = index.to_state()
            output["retrieval"].setdefault(variant, {})
            if args.answers:
                output["answers"].setdefault(variant, {})
            persist()
            for fusion_mode in fusion_modes:
                if fusion_mode not in output["retrieval"][variant]:
                    await _reset_access(variant_prefix)
                    retrieval = await evaluate_session_retrieval(
                        conversations,
                        index,
                        fusion_mode=fusion_mode,
                        max_items=args.max_items,
                        max_chars=args.max_chars,
                        candidate_limit=args.candidate_limit,
                        category=args.category,
                        max_questions=args.max_questions,
                        concurrency=args.concurrency,
                    )
                    output["retrieval"][variant][fusion_mode] = retrieval.to_dict()
                    persist()
                if args.answers and fusion_mode not in output["answers"][variant]:
                    partial_key = f"{variant}|{fusion_mode}|answers"
                    partial = arm_state(
                        partial_key,
                        {
                            "fusion_mode": fusion_mode,
                            "max_items": args.max_items,
                            "max_chars": args.max_chars,
                            "candidate_limit": args.candidate_limit,
                            "category": args.category,
                            "max_questions": args.max_questions,
                            "judge": args.judge,
                        },
                    )
                    await _reset_access(variant_prefix)
                    answers = await evaluate_memory_answers(
                        conversations,
                        index,
                        provider,
                        fusion_mode=fusion_mode,
                        max_items=args.max_items,
                        max_chars=args.max_chars,
                        candidate_limit=args.candidate_limit,
                        category=args.category,
                        max_questions=args.max_questions,
                        judge=args.judge,
                        concurrency=args.concurrency,
                        prior_scores=partial["scores"],
                        checkpoint=arm_checkpoint(partial),
                    )
                    output["answers"][variant][fusion_mode] = answers.to_dict(include_scores=True)
                    output["partial"].pop(partial_key, None)
                    persist()
        if args.baseline_lexical and "lexical" not in output["baseline"]:
            partial_key = "lexical|answers"
            partial = arm_state(
                partial_key,
                {
                    "k": args.baseline_k,
                    "category": args.category,
                    "max_questions": args.max_questions,
                    "judge": args.judge,
                },
            )
            baseline = await evaluate_lexical_answers(
                conversations,
                provider,
                k=args.baseline_k,
                category=args.category,
                max_questions=args.max_questions,
                judge=args.judge,
                source_metadata=True,
                concurrency=args.concurrency,
                prior_scores=partial["scores"],
                checkpoint=arm_checkpoint(partial),
            )
            output["baseline"]["lexical"] = baseline.to_dict(include_scores=True)
            output["partial"].pop(partial_key, None)
            persist()
        succeeded = True
        output["status"] = "complete"
        return output
    except BaseException:
        output["status"] = "failed"
        raise
    finally:
        await provider.close()
        # Keep extraction on failure: re-running the model calls is the
        # expensive part, and a rate limit should not discard the index.
        if succeeded and not args.keep:
            for variant in variants:
                if variant not in reused:
                    await _cleanup_agents(f"{prefix}-{variant}")
        persist()
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Machina memory on LoCoMo")
    parser.add_argument("dataset", help="Path to official locomo10.json")
    parser.add_argument("--provider", default="chatgpt", help="Answer/extraction provider")
    parser.add_argument("--model", help="Model identifier")
    parser.add_argument("--conversations", type=int, help="Limit conversations")
    parser.add_argument(
        "--skip-conversations",
        type=int,
        default=0,
        help="Skip leading conversations (hold-out split)",
    )
    parser.add_argument("--sessions", type=int, help="Limit sessions per conversation")
    parser.add_argument("--category", type=int, choices=(1, 2, 3, 4), help="Restrict category")
    parser.add_argument("--max-questions", type=int, help="Limit questions (balanced)")
    parser.add_argument("--max-items", type=int, default=6, help="Digest fact budget")
    parser.add_argument("--max-chars", type=int, default=1200, help="Digest character budget")
    parser.add_argument("--candidate-limit", type=int, default=16)
    parser.add_argument("--fusion-modes", default="rrf,weighted")
    parser.add_argument("--prompt-variants", default="new")
    parser.add_argument("--answers", action="store_true", help="Generate and score answers")
    parser.add_argument("--judge", action="store_true", help="Add LLM-judge accuracy")
    parser.add_argument(
        "--baseline-lexical",
        action="store_true",
        help="Add the raw-turn lexical baseline using the same answer prompt and judge",
    )
    parser.add_argument(
        "--baseline-k",
        type=int,
        default=8,
        help="Turns retrieved per question for the lexical baseline",
    )
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--agent-prefix", help="Reuse a stable agent prefix")
    parser.add_argument(
        "--reuse-index",
        metavar="PATH",
        help="Resume from a prior output file (same --agent-prefix), skipping finished arms",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Keep the replayed memory index after success (failures always keep it)",
    )
    parser.add_argument("--output", help="Write JSON results to this path")
    args = parser.parse_args()
    if args.conversations is not None and args.conversations < 1:
        parser.error("--conversations must be positive")
    if args.skip_conversations < 0:
        parser.error("--skip-conversations must be non-negative")
    if args.sessions is not None and args.sessions < 1:
        parser.error("--sessions must be positive")
    if args.max_questions is not None and args.max_questions < 1:
        parser.error("--max-questions must be positive")
    if args.judge and not args.answers:
        parser.error("--judge requires --answers")
    if args.baseline_lexical and not args.answers:
        parser.error("--baseline-lexical requires --answers")
    if args.baseline_k < 1:
        parser.error("--baseline-k must be positive")
    result = asyncio.run(_run(args))
    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
