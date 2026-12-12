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
from datetime import UTC, datetime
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

#: Concise extractive answer prompt. It asks for the shortest supported span
#: instead of the Memori prompt's multi-step reasoning, which matters for a
#: reasoning model that bills thinking tokens before the answer. Used in the
#: LoCoMo answer-prompt ablation; the published prompt remains the default.
ANSWER_PROMPT_CONCISE = """Answer the question using only the evidence.

Rules:
- Reply with a short phrase of 1-5 words.
- Copy the exact wording, date, or number from the evidence that answers the question.
- Do not explain, do not add a sentence, do not say "based on the evidence".
- If the evidence does not contain the answer, reply exactly: unknown

Evidence:
{memories}

Question: {question}
Answer:"""

ANSWER_PROMPT_EVIDENCE_FIRST = """Evidence:
{memories}

Question: {question}

Write the shortest answer that is directly supported by the evidence. Use the
exact words, date, or number from the evidence. No explanation. If the
evidence does not contain the answer, write: unknown

Answer:"""

ANSWER_PROMPT_ADAPTIVE = """Answer the question using only the evidence.

Rules:
- If the question asks why or how, give the reason in one short sentence.
- Otherwise reply with a short phrase of 1-5 words.
- Copy the exact wording, date, or number from the evidence whenever possible.
- Do not add filler or explain your reasoning.
- If the evidence does not contain the answer, reply exactly: unknown

Evidence:
{memories}

Question: {question}
Answer:"""

ANSWER_PROMPTS = {
    "memori": ANSWER_PROMPT,
    "concise": ANSWER_PROMPT_CONCISE,
    "evidence_first": ANSWER_PROMPT_EVIDENCE_FIRST,
    "adaptive": ANSWER_PROMPT_ADAPTIVE,
}


def answer_prompt_template(name: str) -> str:
    """Resolve an answer-prompt arm name, rejecting unknown arms loudly."""
    try:
        return ANSWER_PROMPTS[name]
    except KeyError:
        raise ValueError(
            f"unknown answer prompt {name!r}; choose one of {', '.join(sorted(ANSWER_PROMPTS))}"
        ) from None


#: Memori's published judge prompt (CORRECT/WRONG, generous on paraphrase/date),
#: hardened with two strict rules. The published prompt scored a blank answer
#: CORRECT on 7 of 7 gold-evidence questions: an empty answer has no content to
#: contradict the gold, so a purely generous grader drifts to CORRECT. The
#: blank/refusal rule and the different-fact rule close that hole without
#: narrowing the paraphrase and date-format tolerance the published rubric
#: depends on.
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

Strict rules (these override the generosity above):
- If the generated answer is blank, refuses, says it does not know, or says the information is not mentioned/available, it is WRONG.
- If the generated answer gives a different person, place, object, or date than the gold answer, it is WRONG. Being on the same broad topic is not enough when the specific fact differs.

Question: {question}
Gold answer: {gold_answer}
Generated answer: {generated_answer}

Return a JSON object with the key "label" and value "CORRECT" or "WRONG".
"""

_DATE_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*|\s*```", re.IGNORECASE)
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _parse_locomo_date(value: str | None) -> datetime | None:
    """Parse the date forms used by LoCoMo ("10:04 am on 19 June, 2023")."""
    if not value:
        return None
    text = value.strip()
    match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if match:
        try:
            return datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=UTC)
        except ValueError:
            return None
    match = re.search(
        r"\b(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})\b",
        text,
    )
    if match and match[2].lower() in _MONTHS:
        try:
            return datetime(int(match[3]), _MONTHS[match[2].lower()], int(match[1]), tzinfo=UTC)
        except ValueError:
            return None
    match = re.search(r"\b([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})\b", text)
    if match and match[1].lower() in _MONTHS:
        try:
            return datetime(int(match[3]), _MONTHS[match[1].lower()], int(match[2]), tzinfo=UTC)
        except ValueError:
            return None
    match = re.search(r"\b([A-Za-z]+)\s+(\d{4})\b", text)
    if match and match[1].lower() in _MONTHS:
        return datetime(int(match[2]), _MONTHS[match[1].lower()], 1, tzinfo=UTC)
    match = re.search(r"\b(\d{4})\b", text)
    if match:
        return datetime(int(match[1]), 1, 1, tzinfo=UTC)
    return None


def _content_tokens(text: str) -> set[str]:
    return {
        token
        for token in _TOKEN_RE.findall((text or "").lower())
        if len(token) > 2 and token not in {"the", "and", "for", "with", "that", "this", "from"}
    }


def _best_dialogue_turn(content: str, turns: Sequence[DialogueTurn]) -> tuple[str | None, float]:
    """Map an extracted fact to the dialogue turn it overlaps most.

    Extraction does not return turn IDs, so provenance is a deterministic
    token-overlap proxy. The score is the fraction of fact tokens found in the
    turn; the caller reports mapping coverage so the proxy is never mistaken
    for exact provenance.
    """
    fact_tokens = _content_tokens(content)
    if not fact_tokens:
        return None, 0.0
    best_id: str | None = None
    best_score = 0.0
    for turn in turns:
        score = len(fact_tokens & _content_tokens(turn.text)) / len(fact_tokens)
        if score > best_score:
            best_id, best_score = turn.dia_id, score
    if best_score < 0.2:
        return None, best_score
    return best_id, best_score


def _index_fingerprint(
    dataset_path: str,
    conversations: Sequence[Conversation],
    *,
    variant: str,
    sessions: int | None,
    extraction_prompt: str | None,
    ingestion: str,
) -> str:
    """Fingerprint everything that changes the contents of a replay index."""
    import hashlib

    from machina.memory.consolidator import EXTRACTION_SYSTEM_PROMPT
    from machina.memory.embeddings import embedding_status

    payload = {
        "dataset_sha256": hashlib.sha256(Path(dataset_path).read_bytes()).hexdigest(),
        "conversation_turns": [len(conversation.turns) for conversation in conversations],
        "conversation_questions": [len(conversation.questions) for conversation in conversations],
        "variant": variant,
        "sessions": sessions,
        "extraction_prompt_sha256": hashlib.sha256(
            (extraction_prompt or EXTRACTION_SYSTEM_PROMPT).encode("utf-8")
        ).hexdigest(),
        "ingestion": ingestion,
        "embedding": embedding_status(),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
    ingestion: str | None = None
    config_fingerprint: str | None = None
    fact_turns: dict[str, str] = field(default_factory=dict)

    @property
    def turn_mapping_coverage(self) -> float:
        if not self.total_facts:
            return 0.0
        return min(1.0, len(self.fact_turns) / self.total_facts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": self.variant,
            "extraction_provider": self.extraction_provider,
            "extraction_model": self.extraction_model,
            "ingestion": self.ingestion,
            "config_fingerprint": self.config_fingerprint,
            "conversations": len(self.agent_ids),
            "sessions": len(self.session_ids),
            "sessions_without_facts": self.empty_sessions,
            "facts": self.total_facts,
            "turn_mapping_coverage": round(self.turn_mapping_coverage, 4),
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
            "ingestion": self.ingestion,
            "config_fingerprint": self.config_fingerprint,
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
            "fact_turns": dict(self.fact_turns),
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
            ingestion=state.get("ingestion"),
            config_fingerprint=state.get("config_fingerprint"),
            fact_turns=dict(state.get("fact_turns", {})),
        )


@dataclass(frozen=True)
class SessionRetrievalMetrics:
    """Retrieval recall for consolidated facts.

    Gold dialogue IDs are mapped to their source session and, through the
    deterministic fact -> turn proxy, to the selected fact. Session-level
    recall is forgiving (any fact from the right session counts); turn-level
    recall and candidate recall separate candidate generation from digest
    selection. Turn numbers are proxies, not extraction provenance.
    """

    questions: int
    skipped_questions: int
    evidence_session_recall: float
    hit_rate: float
    mean_reciprocal_rank: float
    evidence_turn_recall: float
    turn_hit_rate: float
    turn_mean_reciprocal_rank: float
    candidate_session_recall: float
    candidate_turn_recall: float
    turn_mapping_coverage: float
    k: int
    max_items: int
    candidate_limit: int
    mean_selected_facts: float
    mean_candidates: float
    mean_evidence_tokens: float
    mean_retrieval_ms: float
    wall_ms: float = 0.0
    scores: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, include_scores: bool = False) -> dict[str, Any]:
        result = asdict(self)
        if not include_scores:
            result.pop("scores", None)
        return result


@dataclass(frozen=True)
class MemoryAnswerMetrics:
    """Answer accuracy from retrieved memories.

    ``judge_accuracy`` uses every question as the denominator and treats an
    unparseable judge response as not correct. ``judge_accuracy_parsed`` is the
    old parsed-only rate, kept for continuity; ``judge_coverage`` makes the
    difference visible.
    """

    questions: int
    skipped_questions: int
    mean_f1: float
    exact_match_rate: float
    judge_accuracy: float | None
    judge_accuracy_parsed: float | None
    judge_parse_failures: int
    judge_coverage: float | None
    mean_evidence_tokens: float
    mean_evidence_chars: float
    mean_retrieval_ms: float
    per_category: dict[int, dict[str, Any]]
    wall_ms: float = 0.0
    evidence_token_limit: int | None = None
    mean_answer_ms: float = 0.0
    mean_judge_ms: float = 0.0
    answer_prompt_tokens: int = 0
    answer_completion_tokens: int = 0
    judge_prompt_tokens: int = 0
    judge_completion_tokens: int = 0
    scores: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, include_scores: bool = False) -> dict[str, Any]:
        result = asdict(self)
        if not include_scores:
            result.pop("scores", None)
        return result


def _judge_stats(scores: Sequence[dict[str, Any]], *, judge: bool) -> dict[str, Any]:
    total = len(scores)
    has_labels = any(score.get("judge_label") for score in scores)
    if not judge and not has_labels:
        return {
            "judge_accuracy": None,
            "judge_accuracy_parsed": None,
            "judge_parse_failures": 0,
            "judge_coverage": None,
        }
    labels = [score.get("judge_label") for score in scores]
    parsed = [label for label in labels if label]
    failures = total - len(parsed)
    return {
        "judge_accuracy": sum(label == "CORRECT" for label in labels) / total if total else None,
        "judge_accuracy_parsed": (
            sum(label == "CORRECT" for label in parsed) / len(parsed) if parsed else None
        ),
        "judge_parse_failures": failures,
        "judge_coverage": len(parsed) / total if total else None,
    }


def _answer_metrics(
    scores: Sequence[dict[str, Any]],
    *,
    judge: bool,
    wall_ms: float,
    evidence_token_limit: int | None = None,
) -> MemoryAnswerMetrics:
    per_category: dict[int, dict[str, Any]] = {}
    for category_value in sorted({score["category"] for score in scores if score["category"]}):
        subset = [score for score in scores if score["category"] == category_value]
        per_category[category_value] = {
            "questions": len(subset),
            "mean_f1": statistics.mean(score["f1"] for score in subset),
            "exact_match_rate": statistics.mean(score["exact_match"] for score in subset),
            **_judge_stats(subset, judge=judge),
        }
    return MemoryAnswerMetrics(
        questions=len(scores),
        skipped_questions=0,
        mean_f1=statistics.mean(score["f1"] for score in scores),
        exact_match_rate=statistics.mean(score["exact_match"] for score in scores),
        mean_evidence_tokens=statistics.mean(score["evidence_tokens"] for score in scores),
        mean_evidence_chars=statistics.mean(score["evidence_chars"] for score in scores),
        mean_retrieval_ms=statistics.mean(score["retrieval_ms"] for score in scores),
        mean_answer_ms=statistics.mean(float(score.get("answer_ms", 0.0)) for score in scores),
        mean_judge_ms=statistics.mean(float(score.get("judge_ms", 0.0)) for score in scores),
        answer_prompt_tokens=sum(
            int((score.get("answer_usage") or {}).get("prompt_tokens") or 0) for score in scores
        ),
        answer_completion_tokens=sum(
            int((score.get("answer_usage") or {}).get("completion_tokens") or 0) for score in scores
        ),
        judge_prompt_tokens=sum(
            int((score.get("judge_usage") or {}).get("prompt_tokens") or 0) for score in scores
        ),
        judge_completion_tokens=sum(
            int((score.get("judge_usage") or {}).get("completion_tokens") or 0) for score in scores
        ),
        per_category=per_category,
        wall_ms=wall_ms,
        evidence_token_limit=evidence_token_limit,
        scores=list(scores),
        **_judge_stats(scores, judge=judge),
    )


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
    """Select non-adversarial questions, stratified by category and conversation.

    A global category budget alone lets one long conversation dominate the
    split: the previous held-out sample drew 59 of 80 questions from
    conversation 1, and categories 2 and 4 came entirely from that
    conversation. Selection therefore uses a greedy fair scheduler: each pick
    goes to the category with the fewest selected questions, then to the
    conversation with the fewest selected questions inside that category.
    Availability can still force an imbalance (a category that exists in only
    one conversation), but it cannot silently skew the rest of the split.
    """
    pools: dict[int, dict[int, list[tuple[int, int, Question]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    total = 0
    for conversation_index, conversation in enumerate(conversations):
        for question_index, question in enumerate(conversation.questions):
            if question.category == 5:
                continue
            if category is not None and question.category != category:
                continue
            if require_evidence and not question.evidence:
                continue
            pools[question.category][conversation_index].append(
                (conversation_index, question_index, question)
            )
            total += 1
    if max_questions is None or total <= max_questions:
        return [
            (conversation_index, question)
            for conversation_index, conversation in enumerate(conversations)
            for question in conversation.questions
            if question.category != 5
            and (category is None or question.category == category)
            and (not require_evidence or question.evidence)
        ]

    category_counts: dict[int, int] = defaultdict(int)
    conversation_counts: dict[int, int] = defaultdict(int)
    queues: dict[int, dict[int, list[tuple[int, int, Question]]]] = {
        key: {index: list(items) for index, items in by_conversation.items()}
        for key, by_conversation in pools.items()
    }
    chosen: list[tuple[int, int, Question]] = []
    all_conversations = sorted(
        {
            conversation_index
            for by_conversation in pools.values()
            for conversation_index in by_conversation
        }
    )
    while len(chosen) < max_questions:
        available_conversations = [
            index for index in all_conversations if any(queues[key].get(index) for key in queues)
        ]
        if not available_conversations:
            break
        # Balance conversations first: the original split drew 59 of 80
        # questions from one conversation. Within the least-sampled
        # conversation, balance categories globally.
        conversation_index = min(
            available_conversations,
            key=lambda index: (conversation_counts[index], index),
        )
        available_categories = [key for key in queues if queues[key].get(conversation_index)]
        category_key = min(
            available_categories,
            key=lambda key: (category_counts[key], key is None, key),
        )
        item = queues[category_key][conversation_index].pop(0)
        chosen.append(item)
        category_counts[category_key] += 1
        conversation_counts[conversation_index] += 1
    chosen.sort(key=lambda item: (item[0], item[1]))
    return [(conversation_index, question) for conversation_index, _, question in chosen]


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


async def _hydrate_fact_turns(index: MemoryIndex, conversations: Sequence[Conversation]) -> None:
    """Recompute the fact -> turn proxy for an index created before it existed."""
    from machina.db.connection import db

    if not index.agent_ids:
        return
    rows = await db.fetch(
        "SELECT id, session_id, content FROM memories WHERE agent_id = ANY($1)",
        list(index.agent_ids.values()),
    )
    if not rows:
        return
    turns_by_session: dict[uuid.UUID, list[DialogueTurn]] = defaultdict(list)
    for (conversation_index, _), session_id in index.dialogue_sessions.items():
        if conversation_index >= len(conversations):
            continue
        conversation = conversations[conversation_index]
        wanted = {
            dia_id
            for (candidate_index, dia_id), candidate_session in index.dialogue_sessions.items()
            if candidate_index == conversation_index and candidate_session == session_id
        }
        turns_by_session[session_id].extend(
            turn for turn in conversation.turns if turn.dia_id in wanted
        )
    for row in rows:
        dia_id, _ = _best_dialogue_turn(row["content"], turns_by_session.get(row["session_id"], []))
        if dia_id is not None:
            index.fact_turns[str(row["id"])] = dia_id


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
    ingestion: str = "session",
    config_fingerprint: str | None = None,
    concurrency: int = 2,
) -> MemoryIndex:
    """Replay each conversation session through the production consolidator.

    ``ingestion="session"`` exercises the real path: turns become context
    chunks and consolidation runs through ``consolidate_session`` (chunking,
    watermark, retry semantics). ``ingestion="text"`` keeps the older direct
    text injection for A/B comparison. Sessions within one conversation run
    sequentially so normalized-content dedup sees the facts written earlier;
    different conversations run in parallel because they use separate agent
    scopes.
    """
    from machina.core.context import context_manager
    from machina.core.exceptions import RateLimitError
    from machina.core.session import session_manager
    from machina.db.connection import db
    from machina.memory.consolidator import MemoryConsolidator

    await db.connect()
    await _cleanup_agents(prefix)
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def set_session_date(session_id: uuid.UUID, recorded_at: str) -> datetime | None:
        recorded = _parse_locomo_date(recorded_at)
        if recorded is not None:
            await db.execute(
                "UPDATE sessions SET created_at = $2 WHERE id = $1",
                session_id,
                recorded,
            )
        return recorded

    async def extract_session(
        consolidator: MemoryConsolidator,
        session_id: uuid.UUID,
        agent_id: str,
        turns: Sequence[DialogueTurn],
        text: str,
    ) -> list[Any]:
        if ingestion == "text":
            return await consolidator.consolidate_from_text(
                text,
                session_id=session_id,
                agent_id=agent_id,
                strict=True,
            )
        result = await consolidator.consolidate_session(session_id, agent_id)
        if result.status in {"failed", "partial"}:
            # ``consolidate_session`` converts provider/parse failures into a
            # status so the caller can retry without advancing the watermark.
            # The benchmark must not treat that as an empty success.
            raise RuntimeError(
                f"consolidation {result.status}: {getattr(result, 'error', '') or 'no detail'}"
            )
        return list(result.entries or [])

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
            fact_turns: dict[str, str] = {}
            empty_sessions = 0
            for session_key, turns in groups:
                session = await session_manager.create(
                    title=f"LoCoMo {conversation_index} {session_key}",
                    agent_id=agent_id,
                )
                session_ids.append(session.id)
                for turn in turns:
                    dialogue_sessions[(conversation_index, turn.dia_id)] = session.id
                recorded = await set_session_date(session.id, turns[0].recorded_at)
                text = format_session(turns, turns[0].recorded_at)
                if ingestion != "text":
                    # Insert the turns once, before the retry loop; a
                    # consolidation retry must not duplicate context chunks or
                    # count the same text twice. The date update follows the
                    # insert so the chunks carry the replayed date.
                    await context_manager.add_chunks_batch(
                        [
                            {
                                "session_id": session.id,
                                "agent_id": agent_id,
                                "chunk_type": "user_message",
                                "payload": {"content": turn.text, "speaker": turn.speaker},
                                "token_count": get_token_count(turn.text),
                            }
                            for turn in turns
                        ]
                    )
                    if recorded is not None:
                        await db.execute(
                            "UPDATE context_chunks SET created_at = $2 WHERE session_id = $1",
                            session.id,
                            recorded,
                        )
                session_facts: list[Any] = []
                for attempt in range(3):
                    try:
                        session_facts = await extract_session(
                            consolidator,
                            session.id,
                            agent_id,
                            turns,
                            text,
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
                if recorded is not None:
                    ids = [entry.id for entry in session_facts if getattr(entry, "id", None)]
                    if ids:
                        await db.execute(
                            "UPDATE memories SET created_at = $2 WHERE id = ANY($1)",
                            ids,
                            recorded,
                        )
                for entry in session_facts:
                    dia_id, _ = _best_dialogue_turn(entry.content, turns)
                    if dia_id is not None:
                        fact_turns[str(entry.id)] = dia_id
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
                fact_turns,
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
    fact_turns: dict[str, str] = {}
    examples: list[str] = []
    total_facts = date_facts = attributed = empty_sessions = 0
    for (
        conversation_index,
        agent_id,
        conversation_sessions,
        conversation_dialogues,
        facts,
        conversation_fact_turns,
        conversation_date_facts,
        conversation_attributed,
        conversation_empty_sessions,
    ) in results:
        agent_ids[conversation_index] = agent_id
        session_ids.extend(conversation_sessions)
        dialogue_sessions.update(conversation_dialogues)
        fact_counts[conversation_index] = len(facts)
        total_facts += len(facts)
        fact_turns.update(conversation_fact_turns)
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
        ingestion=ingestion,
        config_fingerprint=config_fingerprint,
        fact_turns=fact_turns,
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
    diversity: float = 0.28,
    selection: str = "mmr",
    include_dates: bool = True,
    adaptive_dates: bool = False,
    session_penalty: float = 0.0,
    update_access: bool = False,
    category: int | None = None,
    max_questions: int | None = None,
    concurrency: int = 4,
) -> SessionRetrievalMetrics:
    """Score retrieval at session, turn-proxy, and candidate granularity."""
    from machina.memory.digest import query_needs_dates
    from machina.memory.embeddings import embed_query

    retriever = _retriever(fusion_mode)
    questions = _select_questions(
        conversations,
        category=category,
        max_questions=max_questions,
        require_evidence=True,
    )
    # A limited index (--sessions) can leave gold evidence outside the replay.
    # Those questions are not retrieval failures; exclude them and report the
    # count instead of silently lowering recall.
    eligible: list[tuple[int, Question, tuple[str, ...], set[uuid.UUID]]] = []
    skipped = 0
    for conversation_index, question in questions:
        gold_turns = tuple(
            dialogue_id
            for dialogue_id in question.evidence
            if (conversation_index, dialogue_id) in index.dialogue_sessions
        )
        if not gold_turns:
            skipped += 1
            continue
        gold_sessions = {
            index.dialogue_sessions[(conversation_index, dialogue_id)] for dialogue_id in gold_turns
        }
        eligible.append((conversation_index, question, gold_turns, gold_sessions))
    if not eligible:
        raise ValueError("no questions with indexed evidence")
    semaphore = asyncio.Semaphore(max(1, concurrency))
    started_all = time.perf_counter()

    async def score_one(
        conversation_index: int,
        question: Question,
        gold_turns: tuple[str, ...],
        gold_sessions: set[uuid.UUID],
    ) -> tuple:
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
                diversity=diversity,
                selection=selection,
                include_dates=include_dates
                and (not adaptive_dates or query_needs_dates(question.text)),
                session_penalty=session_penalty,
                update_access=update_access,
            )
            elapsed = (time.perf_counter() - started) * 1000

            def session_rank(memories: Sequence[Any]) -> list[uuid.UUID]:
                ranked: list[uuid.UUID] = []
                for memory in memories:
                    session_id = memory.memory.session_id
                    if session_id is not None and session_id not in ranked:
                        ranked.append(session_id)
                return ranked

            def turn_rank(memories: Sequence[Any]) -> list[str]:
                ranked: list[str] = []
                for memory in memories:
                    dia_id = index.fact_turns.get(str(memory.memory.id))
                    if dia_id is not None and dia_id not in ranked:
                        ranked.append(dia_id)
                return ranked

            selected_sessions = session_rank(digest.selected)
            candidate_sessions = session_rank(digest.candidates)
            selected_turns = turn_rank(digest.selected)
            candidate_turns = turn_rank(digest.candidates)
            found_sessions = gold_sessions.intersection(selected_sessions)
            found_turns = set(gold_turns).intersection(selected_turns)
            candidate_sessions_found = gold_sessions.intersection(candidate_sessions)
            candidate_turns_found = set(gold_turns).intersection(candidate_turns)
            reciprocal = next(
                (
                    1 / rank
                    for rank, session_id in enumerate(selected_sessions, 1)
                    if session_id in gold_sessions
                ),
                0.0,
            )
            turn_reciprocal = next(
                (1 / rank for rank, dia_id in enumerate(selected_turns, 1) if dia_id in gold_turns),
                0.0,
            )
            mapped_selected = sum(
                1 for memory in digest.selected if str(memory.memory.id) in index.fact_turns
            )
            score_row = {
                "question": question.text,
                "category": question.category,
                "evidence_sessions": len(gold_sessions),
                "evidence_turns": len(gold_turns),
                "session_recall": len(found_sessions) / len(gold_sessions),
                "session_hit": bool(found_sessions),
                "session_mrr": reciprocal,
                "turn_recall": len(found_turns) / len(gold_turns),
                "turn_hit": bool(found_turns),
                "turn_mrr": turn_reciprocal,
                "candidate_session_recall": len(candidate_sessions_found) / len(gold_sessions),
                "candidate_turn_recall": len(candidate_turns_found) / len(gold_turns),
                "mapped_selected": mapped_selected,
                "selected_facts": len(digest.selected),
                "candidates": len(digest.candidates),
                "evidence_tokens": get_token_count(digest.text),
                "digest_text": digest.text,
                "retrieval_ms": elapsed,
            }
            return (
                len(found_sessions) / len(gold_sessions),
                bool(found_sessions),
                reciprocal,
                len(found_turns) / len(gold_turns),
                bool(found_turns),
                turn_reciprocal,
                len(candidate_sessions_found) / len(gold_sessions),
                len(candidate_turns_found) / len(gold_turns),
                mapped_selected,
                len(digest.selected),
                len(digest.selected),
                len(digest.candidates),
                get_token_count(digest.text),
                elapsed,
                score_row,
            )

    rows = await asyncio.gather(
        *(
            score_one(conversation_index, question, gold_turns, gold_sessions)
            for conversation_index, question, gold_turns, gold_sessions in eligible
        )
    )
    wall_ms = (time.perf_counter() - started_all) * 1000
    total_selected = sum(row[9] for row in rows)
    return SessionRetrievalMetrics(
        questions=len(rows),
        skipped_questions=skipped,
        evidence_session_recall=statistics.mean(row[0] for row in rows),
        hit_rate=statistics.mean(row[1] for row in rows),
        mean_reciprocal_rank=statistics.mean(row[2] for row in rows),
        evidence_turn_recall=statistics.mean(row[3] for row in rows),
        turn_hit_rate=statistics.mean(row[4] for row in rows),
        turn_mean_reciprocal_rank=statistics.mean(row[5] for row in rows),
        candidate_session_recall=statistics.mean(row[6] for row in rows),
        candidate_turn_recall=statistics.mean(row[7] for row in rows),
        turn_mapping_coverage=(
            sum(row[8] for row in rows) / total_selected if total_selected else 0.0
        ),
        k=max_items,
        max_items=max_items,
        candidate_limit=candidate_limit,
        mean_selected_facts=statistics.mean(row[9] for row in rows),
        mean_candidates=statistics.mean(row[11] for row in rows),
        mean_evidence_tokens=statistics.mean(row[12] for row in rows),
        mean_retrieval_ms=statistics.mean(row[13] for row in rows),
        wall_ms=wall_ms,
        scores=[row[14] for row in rows],
    )


def _set_phase(provider: Any, phase: str) -> None:
    """Tag a counting provider's phase without requiring the attribute."""
    if hasattr(provider, "phase"):
        provider.phase = phase


async def _complete_timed(
    provider: Any,
    prompt: str,
    *,
    max_tokens: int = 256,
    retries: int = 3,
    timeout: float | None = None,
) -> tuple[str, dict[str, Any], float]:
    """Complete with retries, returning content, token usage, and latency.

    ``timeout`` is a hard wall-clock cap per attempt. A streaming gateway can
    keep a connection alive with tiny keepalive chunks while making no
    progress; a socket read timeout alone never fires. The cap turns that into
    a retry instead of a multi-hour stall.
    """
    from machina.core.exceptions import RateLimitError

    started = time.perf_counter()
    for attempt in range(max(1, retries)):
        try:
            call = provider.complete(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=max_tokens,
            )
            response = await (asyncio.wait_for(call, timeout) if timeout else call)
            usage = dict(getattr(response, "usage", None) or {})
            return (response.content or "").strip(), usage, (time.perf_counter() - started) * 1000
        except RateLimitError:
            # A quota limit is not transient on the timescale of a benchmark
            # retry; abort so the per-question checkpoint is preserved.
            raise
        except Exception:
            if attempt + 1 >= max(1, retries):
                raise
            await asyncio.sleep(2**attempt)
    return "", {}, (time.perf_counter() - started) * 1000


async def _complete(
    provider: Any,
    prompt: str,
    *,
    max_tokens: int = 256,
    retries: int = 3,
) -> str:
    content, _, _ = await _complete_timed(provider, prompt, max_tokens=max_tokens, retries=retries)
    return content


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


async def judge_answer(
    judge_provider: Any,
    question: str,
    gold_answer: Any,
    generated_answer: str,
    *,
    timeout: float | None = 120.0,
) -> tuple[str | None, str, dict[str, Any], float]:
    """Judge one answer with a deterministic blank-answer guard.

    A blank generation is not a judgement call: it contains no fact that could
    match the gold answer, so it is WRONG without spending a model call. The
    published rubric was generous enough to score blanks CORRECT on 7 of 7
    gold-evidence questions, which inflated every arm that had empty answers.
    Returns ``(label, raw_response, usage, latency_ms)``.
    """
    answer = (generated_answer or "").strip()
    if not answer:
        return "WRONG", "", {}, 0.0
    raw, usage, elapsed_ms = await _complete_timed(
        judge_provider,
        JUDGE_PROMPT.format(
            question=question,
            gold_answer=gold_answer,
            generated_answer=answer,
        ),
        timeout=timeout,
    )
    return _parse_judge(raw), raw, usage, elapsed_ms


async def evaluate_memory_answers(
    conversations: Sequence[Conversation],
    index: MemoryIndex,
    provider: Any,
    *,
    fusion_mode: str,
    max_items: int = 6,
    max_chars: int = 1200,
    candidate_limit: int = 16,
    diversity: float = 0.28,
    selection: str = "mmr",
    include_dates: bool = True,
    adaptive_dates: bool = False,
    session_penalty: float = 0.0,
    update_access: bool = False,
    answer_prompt: str = "memori",
    answer_timeout: float = 180.0,
    judge_timeout: float = 120.0,
    category: int | None = None,
    max_questions: int | None = None,
    judge: bool = False,
    judge_provider: Any | None = None,
    answer_max_tokens: int = 256,
    concurrency: int = 4,
    prior_scores: Sequence[dict[str, Any]] = (),
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> MemoryAnswerMetrics:
    """Answer LoCoMo questions from retrieved memory digests and score them.

    ``prior_scores`` resumes a partially completed arm without repeating model
    calls, and ``checkpoint`` is invoked as each question finishes so a later
    provider failure cannot discard completed answers.
    """
    from machina.memory.digest import query_needs_dates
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
    started_all = time.perf_counter()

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
                diversity=diversity,
                selection=selection,
                include_dates=include_dates
                and (not adaptive_dates or query_needs_dates(question.text)),
                session_penalty=session_penalty,
                update_access=update_access,
            )
            retrieval_ms = (time.perf_counter() - started) * 1000
            memories = digest.text or "No relevant memories were found."
            _set_phase(provider, "answer")
            answer, answer_usage, answer_ms = await _complete_timed(
                provider,
                answer_prompt_template(answer_prompt).format(
                    memories=memories, question=question.text
                ),
                max_tokens=answer_max_tokens,
                timeout=answer_timeout,
            )
            label = None
            judge_raw = ""
            judge_usage: dict[str, Any] = {}
            judge_ms = 0.0
            if judge:
                _set_phase(judge_provider or provider, "judge")
                label, judge_raw, judge_usage, judge_ms = await judge_answer(
                    judge_provider or provider,
                    question.text,
                    question.answer,
                    answer,
                    timeout=judge_timeout,
                )
            result = {
                "question": question.text,
                "category": question.category,
                "gold_answer": question.answer,
                "prediction": answer,
                "f1": token_f1(answer, question.answer),
                "exact_match": normalize_answer(answer) == normalize_answer(question.answer),
                "judge_label": label,
                "judge_raw": judge_raw,
                "answer_ms": answer_ms,
                "judge_ms": judge_ms,
                "answer_usage": answer_usage,
                "judge_usage": judge_usage,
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
    return _answer_metrics(
        scores,
        judge=judge,
        wall_ms=(time.perf_counter() - started_all) * 1000,
    )


def _fit_evidence_to_tokens(lines: Sequence[str], max_tokens: int | None) -> list[str]:
    """Keep whole retrieved turns until the evidence token budget is spent."""
    if max_tokens is None:
        return list(lines)
    kept: list[str] = []
    for line in lines:
        candidate = [*kept, line]
        rendered = "\n".join(f"- {text}" for text in candidate)
        if get_token_count(rendered) <= max_tokens:
            kept.append(line)
            continue
        if not kept:
            words = line.split()
            while words and get_token_count("- " + " ".join(words)) > max_tokens:
                words.pop()
            if words:
                kept.append(" ".join(words) + "…")
        break
    return kept


async def evaluate_lexical_answers(
    conversations: Sequence[Conversation],
    provider: Any,
    *,
    k: int = 8,
    max_tokens: int | None = None,
    category: int | None = None,
    max_questions: int | None = None,
    judge: bool = False,
    judge_provider: Any | None = None,
    answer_max_tokens: int = 256,
    source_metadata: bool = True,
    answer_prompt: str = "memori",
    answer_timeout: float = 180.0,
    judge_timeout: float = 120.0,
    concurrency: int = 4,
    prior_scores: Sequence[dict[str, Any]] = (),
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> MemoryAnswerMetrics:
    """Raw-turn lexical baseline scored with the same answer prompt and judge.

    ``max_tokens`` truncates whole retrieved turns so the baseline can be
    matched to the memory digest's evidence budget instead of winning on 3x
    more context. Without it the baseline keeps all ``k`` turns.
    """
    from machina.research.locomo import lexical_retrieve

    questions = _select_questions(
        conversations,
        category=category,
        max_questions=max_questions,
        require_evidence=False,
    )
    prior_by_question = {str(score.get("question")): score for score in prior_scores}
    semaphore = asyncio.Semaphore(max(1, concurrency))
    started_all = time.perf_counter()

    async def answer_one(conversation_index: int, question: Question) -> dict[str, Any]:
        async with semaphore:
            cached = prior_by_question.get(question.text)
            if cached is not None:
                return cached
            conversation = conversations[conversation_index]
            turns = {turn.dia_id: turn for turn in conversation.turns}
            started = time.perf_counter()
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
            evidence = _fit_evidence_to_tokens(evidence, max_tokens)
            memories = (
                "\n".join(f"- {text}" for text in evidence) or "No relevant memories were found."
            )
            retrieval_ms = (time.perf_counter() - started) * 1000
            _set_phase(provider, "answer")
            answer, answer_usage, answer_ms = await _complete_timed(
                provider,
                answer_prompt_template(answer_prompt).format(
                    memories=memories, question=question.text
                ),
                max_tokens=answer_max_tokens,
                timeout=answer_timeout,
            )
            label = None
            judge_raw = ""
            judge_usage: dict[str, Any] = {}
            judge_ms = 0.0
            if judge:
                _set_phase(judge_provider or provider, "judge")
                label, judge_raw, judge_usage, judge_ms = await judge_answer(
                    judge_provider or provider,
                    question.text,
                    question.answer,
                    answer,
                    timeout=judge_timeout,
                )
            result = {
                "question": question.text,
                "category": question.category,
                "gold_answer": question.answer,
                "prediction": answer,
                "f1": token_f1(answer, question.answer),
                "exact_match": normalize_answer(answer) == normalize_answer(question.answer),
                "judge_label": label,
                "judge_raw": judge_raw,
                "answer_ms": answer_ms,
                "judge_ms": judge_ms,
                "answer_usage": answer_usage,
                "judge_usage": judge_usage,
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
    return _answer_metrics(
        scores,
        judge=judge,
        wall_ms=(time.perf_counter() - started_all) * 1000,
        evidence_token_limit=max_tokens,
    )


class _CountingProvider:
    """Delegate to a provider while counting model calls for the manifest."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider
        self.calls = 0
        self.phase = "answer"
        self.calls_by_phase: dict[str, int] = defaultdict(int)
        self.tokens_by_phase: dict[str, dict[str, int]] = defaultdict(
            lambda: {
                "prompt": 0,
                "completion": 0,
                "total": 0,
                "cache_read": 0,
                "cache_reported": 0,
            }
        )

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.calls_by_phase[self.phase] += 1
        response = await self._provider.complete(*args, **kwargs)
        usage = dict(getattr(response, "usage", None) or {})
        bucket = self.tokens_by_phase[self.phase]
        bucket["prompt"] += int(usage.get("prompt_tokens") or 0)
        bucket["completion"] += int(usage.get("completion_tokens") or 0)
        bucket["total"] += int(usage.get("total_tokens") or 0)
        cache_read = usage.get("cache_read_tokens")
        if cache_read is not None:
            bucket["cache_read"] += int(cache_read or 0)
            bucket["cache_reported"] += 1
        return response

    async def __aenter__(self) -> _CountingProvider:
        await self._provider.__aenter__()
        return self

    async def __aexit__(self, *args: Any) -> Any:
        return await self._provider.__aexit__(*args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    async def close(self) -> Any:
        return await self._provider.close()


def _git_commit() -> str | None:
    import subprocess

    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[2],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    import hashlib
    import sys

    from machina.core.provider import get_provider
    from machina.db.connection import db
    from machina.memory.embeddings import embedding_status
    from machina.research.locomo_stats import compare_arms, extract_arms

    started_at = datetime.now(UTC)
    started_clock = time.perf_counter()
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
    answer_provider = _CountingProvider(
        get_provider(
            provider=args.provider,
            model=args.model,
            read_timeout=args.provider_read_timeout,
        )
    )
    answer_model = getattr(answer_provider, "model", None) or args.model
    if args.judge_provider or args.judge_model:
        judge_provider = _CountingProvider(
            get_provider(
                provider=args.judge_provider or args.provider,
                model=args.judge_model,
                read_timeout=args.provider_read_timeout,
            )
        )
    else:
        judge_provider = answer_provider
    judge_model = getattr(judge_provider, "model", None) or args.model
    output: dict[str, Any] = {
        "dataset": str(Path(args.dataset)),
        "dataset_sha256": hashlib.sha256(Path(args.dataset).read_bytes()).hexdigest(),
        "provider": args.provider,
        "model": answer_model,
        "judge_provider": args.judge_provider or args.provider,
        "judge_model": judge_model,
        "conversations": len(conversations),
        "conversation_slice": {
            "skip": args.skip_conversations,
            "count": len(conversations),
        },
        "ingestion": args.ingestion,
        "index": {},
        "index_state": {},
        "retrieval": {},
        "answers": {},
        "baseline": {},
        "partial": {},
        "timings": {},
        "comparisons": {},
        "status": "running",
    }
    await db.connect()
    reused: set[str] = set()
    prior: dict[str, Any] = {}
    if args.reuse_index:
        prior = json.loads(Path(args.reuse_index).read_text(encoding="utf-8"))
        output["index"] = prior.get("index", {})
        output["index_state"] = prior.get("index_state", {})
        output["retrieval"] = prior.get("retrieval", {})
        if args.refresh_retrieval:
            output["retrieval"] = {}
        output["answers"] = prior.get("answers", {}) if args.answers else {}
        output["baseline"] = prior.get("baseline", {})
        output["partial"] = prior.get("partial", {})
        output["timings"] = prior.get("timings", {})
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
            or entry.get("model") != answer_model
            or entry.get("judge_model") != judge_model
            or entry.get("config") != config
        ):
            entry = {
                "provider": args.provider,
                "model": answer_model,
                "judge_model": judge_model,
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
            fingerprint = _index_fingerprint(
                args.dataset,
                conversations,
                variant=variant,
                sessions=args.sessions,
                extraction_prompt=prompt,
                ingestion=args.ingestion,
            )
            if args.reuse_index and variant in output["index_state"]:
                index = MemoryIndex.from_state(output["index_state"][variant])
                if index.config_fingerprint is None:
                    if not args.allow_unverified_index:
                        raise ValueError(
                            f"reused index {variant!r} has no config fingerprint; "
                            "pass --allow-unverified-index only if you accept that "
                            "its extraction config cannot be verified"
                        )
                elif index.config_fingerprint != fingerprint:
                    raise ValueError(
                        f"reused index {variant!r} was built with a different config "
                        f"({index.config_fingerprint[:12]} != {fingerprint[:12]}); "
                        "rebuild it instead of mixing retrieval and answers"
                    )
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
                if not index.fact_turns:
                    await _hydrate_fact_turns(index, conversations)
                reused.add(variant)
                output["index"][variant] = index.to_dict()
            else:
                answer_provider.phase = "extraction"
                try:
                    index = await build_memory_index(
                        conversations,
                        answer_provider,
                        variant=variant,
                        prefix=variant_prefix,
                        max_sessions=args.sessions,
                        extraction_prompt=prompt,
                        extraction_provider=args.provider,
                        extraction_model=answer_model,
                        ingestion=args.ingestion,
                        config_fingerprint=fingerprint,
                        concurrency=args.concurrency,
                    )
                finally:
                    answer_provider.phase = "answer"
                output["index"][variant] = index.to_dict()
                output["index_state"][variant] = index.to_state()
            output["retrieval"].setdefault(variant, {})
            if args.answers:
                output["answers"].setdefault(variant, {})
            persist()
            for fusion_mode in fusion_modes:
                if fusion_mode not in output["retrieval"][variant]:
                    await _reset_access(variant_prefix)
                    started = time.perf_counter()
                    retrieval = await evaluate_session_retrieval(
                        conversations,
                        index,
                        fusion_mode=fusion_mode,
                        max_items=args.max_items,
                        max_chars=args.max_chars,
                        candidate_limit=args.candidate_limit,
                        diversity=args.digest_diversity,
                        selection=args.digest_selection,
                        include_dates=not args.no_digest_dates,
                        adaptive_dates=args.digest_adaptive_dates,
                        session_penalty=args.session_penalty,
                        update_access=not args.no_access_updates,
                        category=args.category,
                        max_questions=args.max_questions,
                        concurrency=args.concurrency,
                    )
                    output["retrieval"][variant][fusion_mode] = retrieval.to_dict(
                        include_scores=True
                    )
                    output["timings"][f"{variant}|{fusion_mode}|retrieval"] = (
                        time.perf_counter() - started
                    )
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
                            "diversity": args.digest_diversity,
                            "selection": args.digest_selection,
                            "include_dates": not args.no_digest_dates,
                            "adaptive_dates": args.digest_adaptive_dates,
                            "session_penalty": args.session_penalty,
                            "update_access": not args.no_access_updates,
                            "answer_prompt": args.answer_prompt,
                            "answer_timeout": args.answer_timeout,
                            "judge_timeout": args.judge_timeout,
                            "category": args.category,
                            "max_questions": args.max_questions,
                            "judge": args.judge,
                            "judge_model": judge_model,
                            "answer_max_tokens": args.answer_max_tokens,
                        },
                    )
                    await _reset_access(variant_prefix)
                    started = time.perf_counter()
                    answer_provider.phase = "answer"
                    answers = await evaluate_memory_answers(
                        conversations,
                        index,
                        answer_provider,
                        judge_provider=judge_provider,
                        fusion_mode=fusion_mode,
                        max_items=args.max_items,
                        max_chars=args.max_chars,
                        candidate_limit=args.candidate_limit,
                        diversity=args.digest_diversity,
                        selection=args.digest_selection,
                        include_dates=not args.no_digest_dates,
                        adaptive_dates=args.digest_adaptive_dates,
                        session_penalty=args.session_penalty,
                        update_access=not args.no_access_updates,
                        answer_prompt=args.answer_prompt,
                        answer_timeout=args.answer_timeout,
                        judge_timeout=args.judge_timeout,
                        category=args.category,
                        max_questions=args.max_questions,
                        judge=args.judge,
                        answer_max_tokens=args.answer_max_tokens,
                        concurrency=args.concurrency,
                        prior_scores=partial["scores"],
                        checkpoint=arm_checkpoint(partial),
                    )
                    output["answers"][variant][fusion_mode] = answers.to_dict(include_scores=True)
                    output["timings"][f"{variant}|{fusion_mode}|answers"] = (
                        time.perf_counter() - started
                    )
                    output["partial"].pop(partial_key, None)
                    persist()
        if args.baseline_lexical and args.baseline_label not in output["baseline"]:
            partial_key = f"{args.baseline_label}|answers"
            partial = arm_state(
                partial_key,
                {
                    "k": args.baseline_k,
                    "max_tokens": args.baseline_max_tokens,
                    "category": args.category,
                    "max_questions": args.max_questions,
                    "judge": args.judge,
                    "judge_model": judge_model,
                    "answer_max_tokens": args.answer_max_tokens,
                },
            )
            started = time.perf_counter()
            answer_provider.phase = "answer"
            baseline = await evaluate_lexical_answers(
                conversations,
                answer_provider,
                k=args.baseline_k,
                max_tokens=args.baseline_max_tokens,
                category=args.category,
                max_questions=args.max_questions,
                judge=args.judge,
                judge_provider=judge_provider,
                answer_max_tokens=args.answer_max_tokens,
                source_metadata=True,
                answer_prompt=args.answer_prompt,
                answer_timeout=args.answer_timeout,
                judge_timeout=args.judge_timeout,
                concurrency=args.concurrency,
                prior_scores=partial["scores"],
                checkpoint=arm_checkpoint(partial),
            )
            output["baseline"][args.baseline_label] = baseline.to_dict(include_scores=True)
            output["timings"][f"{args.baseline_label}|answers"] = time.perf_counter() - started
            output["partial"].pop(partial_key, None)
            persist()
        arms = extract_arms(output)
        for name, scores in arms.items():
            if name.startswith("lexical"):
                continue
            comparison = compare_arms(
                name, scores, args.baseline_label, arms.get(args.baseline_label, [])
            )
            if comparison is not None:
                output["comparisons"][f"{name} vs {args.baseline_label}"] = comparison
        succeeded = True
        output["status"] = "complete"
        return output
    except BaseException:
        output["status"] = "failed"
        raise
    finally:
        finished_at = datetime.now(UTC)
        output["manifest"] = {
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "wall_seconds": time.perf_counter() - started_clock,
            "git_commit": _git_commit(),
            "argv": sys.argv,
            "embedding": embedding_status(),
            "answer_provider": args.provider,
            "answer_model": answer_model,
            "judge_provider": args.judge_provider or args.provider,
            "judge_model": judge_model,
            "model_calls": {
                "total": answer_provider.calls
                + (judge_provider.calls if judge_provider is not answer_provider else 0),
                "answer": answer_provider.calls_by_phase.get("answer", 0),
                "judge": judge_provider.calls_by_phase.get("judge", 0),
                "extraction": answer_provider.calls_by_phase.get("extraction", 0),
            },
            "tokens": {
                "answer": answer_provider.tokens_by_phase.get("answer", {}),
                "extraction": answer_provider.tokens_by_phase.get("extraction", {}),
                "judge": (
                    judge_provider.tokens_by_phase.get("judge", {})
                    if judge_provider is not answer_provider
                    else answer_provider.tokens_by_phase.get("judge", {})
                ),
            },
        }
        await answer_provider.close()
        if judge_provider is not answer_provider:
            await judge_provider.close()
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
    parser.add_argument(
        "--judge-provider",
        help="Provider used only for judging (defaults to --provider)",
    )
    parser.add_argument(
        "--judge-model",
        help="Model used only for judging (defaults to the answer provider's model)",
    )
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
    parser.add_argument(
        "--session-penalty",
        type=float,
        default=0.0,
        help="Utility penalty for a second fact from an already-selected session",
    )
    parser.add_argument("--digest-diversity", type=float, default=0.28)
    parser.add_argument(
        "--digest-selection",
        choices=("mmr", "topk"),
        default="mmr",
        help="MMR complements facts; topk keeps near-duplicate list items",
    )
    parser.add_argument(
        "--no-digest-dates",
        action="store_true",
        help="Omit the per-fact recorded date from the digest",
    )
    parser.add_argument(
        "--digest-adaptive-dates",
        action="store_true",
        help="Include recorded dates only when the question has a temporal cue",
    )
    parser.add_argument(
        "--ingestion",
        choices=("session", "text"),
        default="session",
        help="Use the production chunk/watermark path or direct text injection",
    )
    parser.add_argument("--fusion-modes", default="rrf,weighted")
    parser.add_argument("--prompt-variants", default="new")
    parser.add_argument("--answers", action="store_true", help="Generate and score answers")
    parser.add_argument("--judge", action="store_true", help="Add LLM-judge accuracy")
    parser.add_argument(
        "--answer-max-tokens",
        type=int,
        default=256,
        help="Answer generation cap (list answers need more than the old 64)",
    )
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
    parser.add_argument(
        "--baseline-max-tokens",
        type=int,
        help="Truncate lexical evidence to this token budget (token-matched comparison)",
    )
    parser.add_argument(
        "--baseline-label",
        default="lexical",
        help="Name of the lexical arm in the output (use distinct labels for caps)",
    )
    parser.add_argument(
        "--answer-prompt",
        choices=("memori", "concise", "evidence_first", "adaptive"),
        default="memori",
        help="Answer prompt arm (see ANSWER_PROMPTS)",
    )
    parser.add_argument(
        "--no-access-updates",
        action="store_true",
        help="Do not mutate memory access stats during retrieval evaluation",
    )
    parser.add_argument(
        "--answer-timeout",
        type=float,
        default=180.0,
        help="Hard wall-clock cap per answer attempt (seconds)",
    )
    parser.add_argument(
        "--judge-timeout",
        type=float,
        default=120.0,
        help="Hard wall-clock cap per judge attempt (seconds)",
    )
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument(
        "--provider-read-timeout",
        type=float,
        help="Socket read budget in seconds for reasoning-heavy providers "
        "(default: the provider spec's value)",
    )
    parser.add_argument("--agent-prefix", help="Reuse a stable agent prefix")
    parser.add_argument(
        "--reuse-index",
        metavar="PATH",
        help="Resume from a prior output file (same --agent-prefix), skipping finished arms",
    )
    parser.add_argument(
        "--allow-unverified-index",
        action="store_true",
        help="Permit resuming a legacy index that has no config fingerprint",
    )
    parser.add_argument(
        "--refresh-retrieval",
        action="store_true",
        help="Recompute retrieval arms when resuming (cheap; no model calls)",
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
    if (args.judge_provider or args.judge_model) and not args.judge:
        parser.error("--judge-provider/--judge-model require --judge")
    if args.baseline_lexical and not args.answers:
        parser.error("--baseline-lexical requires --answers")
    if args.baseline_k < 1:
        parser.error("--baseline-k must be positive")
    if args.baseline_max_tokens is not None and args.baseline_max_tokens < 1:
        parser.error("--baseline-max-tokens must be positive")
    if args.answer_max_tokens < 1:
        parser.error("--answer-max-tokens must be positive")
    if args.provider_read_timeout is not None and args.provider_read_timeout <= 0:
        parser.error("--provider-read-timeout must be positive")
    if args.answer_timeout <= 0 or args.judge_timeout <= 0:
        parser.error("--answer-timeout and --judge-timeout must be positive")
    if not 0.0 <= args.digest_diversity <= 1.0:
        parser.error("--digest-diversity must be between 0 and 1")
    if not 0.0 <= args.session_penalty <= 1.0:
        parser.error("--session-penalty must be between 0 and 1")
    if not args.baseline_label.strip():
        parser.error("--baseline-label must not be empty")
    result = asyncio.run(_run(args))
    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
