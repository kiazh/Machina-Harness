"""Query-conditioned memory digest.

Memorilla compresses a whole collection into a fixed set of query-dependent
memory tokens. Machina cannot use that module directly: it needs a trained
GPU model and changes the provider interface. The transferable contract is
smaller and deterministic:

* retrieve a wider candidate set than the normal top-k,
* select complementary facts instead of near-duplicates,
* render a bounded digest with provenance,
* disclose what was omitted.

This module is pure: no database, model, provider, or network access.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from machina.memory.models import RetrievedMemory

__all__ = ["MemoryDigest", "build_memory_digest", "query_needs_dates", "select_diverse"]

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_+#.-]*", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "please",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)
_CONTENT_CHAR_LIMIT = 320
_MIN_DIGEST_CHARS = 80
# The recorded date is the session date, not necessarily the event date. It
# costs roughly eight tokens per fact, so only questions that can use a
# temporal anchor should pay for it. This trigger is deliberately high-recall:
# a false positive costs tokens, a false negative removes evidence.
_TEMPORAL_QUERY_RE = re.compile(
    r"\b(?:"
    r"when|what\s+(?:date|day|year|month)|which\s+(?:date|day|year|month)|"
    r"how\s+(?:long|old|many\s+(?:days?|weeks?|months?|years?))|"
    r"before|after|since|until|during|ago|earlier|later|"
    r"first|last|recent|recently|"
    r"date|dates|year|years|month|months|week|weeks|day|days|"
    r"january|february|march|april|june|july|august|september|october|"
    r"november|december|(?:19|20)\d{2}"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MemoryDigest:
    """A bounded, query-conditioned view of retrieved memories."""

    text: str
    selected: tuple[RetrievedMemory, ...]
    omitted: int
    char_count: int
    candidates: tuple[RetrievedMemory, ...] = ()


def query_needs_dates(query: str) -> bool:
    """Return whether *query* can use the digest's recorded dates.

    The check is lexical and conservative on purpose. It does not try to infer
    the answer type; it only decides whether to spend the per-fact date tokens.
    """
    return bool(_TEMPORAL_QUERY_RE.search(query or ""))


def _tokens(text: str) -> set[str]:
    tokens = {
        token
        for token in (match.group(0).lower().strip(".-") for match in _WORD_RE.finditer(text or ""))
        if len(token) >= 2 and token not in _STOPWORDS
    }
    return tokens


def _category_match(category: str, query_tokens: set[str]) -> bool:
    category = (category or "").lower()
    if not category:
        return False
    return any(
        token == category or token.startswith(category) or category.startswith(token)
        for token in query_tokens
    )


def _normalize(text: str) -> str:
    return " ".join((text or "").lower().split())


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _relevance(memory: RetrievedMemory, max_score: float) -> float:
    normalized = memory.score / max_score if max_score > 0 else 0.0
    entry = memory.memory
    return min(1.0, max(0.0, 0.78 * normalized + 0.22 * entry.importance))


def _query_overlap(tokens: set[str], query_tokens: set[str]) -> float:
    if not tokens or not query_tokens:
        return 0.0
    return len(tokens & query_tokens) / len(query_tokens)


def _one_line(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "…"


def _render_item(memory: RetrievedMemory, *, include_dates: bool = True) -> str:
    entry = memory.memory
    content = _one_line(entry.content, _CONTENT_CHAR_LIMIT)
    # Keep the prompt-visible wrapper compact; the caller retains the selected
    # objects for importance and score use. The date is the memory's recorded
    # time (replayed from the dialogue date in benchmarks), which temporal
    # questions need; without it the model sees "last week" with no anchor.
    label = entry.category
    if include_dates and entry.created_at is not None:
        label = f"{label} · {entry.created_at.date().isoformat()}"
    rendered = f"- [{label}] {content}"
    interpretation = memory.persona_interpretation
    if interpretation:
        rendered += f" (persona: {_one_line(interpretation, 120)})"
    return rendered


def _take_by_budget(
    memories: Sequence[RetrievedMemory],
    *,
    max_items: int,
    max_chars: int,
    include_dates: bool,
) -> tuple[RetrievedMemory, ...]:
    """Greedy relevance-only selection that still keeps whole facts."""
    budget = max_chars - len("[memory digest: 0 of 0 facts]\n")
    selected: list[RetrievedMemory] = []
    for memory in memories:
        if len(selected) >= max_items:
            break
        rendered = _render_item(memory, include_dates=include_dates)
        if selected and len(rendered) + 1 > budget:
            break
        if not selected and len(rendered) > budget:
            entry = memory.memory
            allowed = max(20, budget - 60)
            rendered = f"- [{entry.category}] {_one_line(entry.content, allowed)}"
            budget = 0
        selected.append(memory)
        budget -= len(rendered) + 1
    return tuple(selected)


def select_diverse(
    memories: Sequence[RetrievedMemory],
    query: str,
    *,
    max_items: int = 6,
    max_chars: int = 1200,
    diversity: float = 0.28,
    selection: str = "mmr",
    include_dates: bool = True,
    session_penalty: float = 0.0,
) -> tuple[RetrievedMemory, ...]:
    """Select complementary memories with maximal marginal relevance.

    Relevance is the retriever's score plus memory importance; the query
    overlap is a small tie-breaker. Duplicate contents are collapsed before
    selection so repeated facts cannot crowd out a second useful fact.
    ``selection="topk"`` bypasses the redundancy penalty for questions whose
    answer is a list of near-duplicate items. ``session_penalty`` subtracts a
    fixed utility from a fact whose source session is already represented,
    which keeps multi-session questions from spending the whole budget in one
    session.
    """
    if selection not in {"mmr", "topk"}:
        raise ValueError(f"unknown digest selection mode: {selection}")
    if max_items <= 0 or max_chars < _MIN_DIGEST_CHARS:
        return ()
    query_tokens = _tokens(query)
    unique: list[RetrievedMemory] = []
    seen: set[str] = set()
    for memory in memories:
        content = _normalize(memory.memory.content)
        if not content or content in seen:
            continue
        seen.add(content)
        unique.append(memory)
    if not unique:
        return ()
    if selection == "topk":
        ranked = sorted(
            unique,
            key=lambda memory: (-memory.score, -memory.memory.importance),
        )
        return _take_by_budget(
            ranked,
            max_items=max_items,
            max_chars=max_chars,
            include_dates=include_dates,
        )

    max_score = max(memory.score for memory in unique)
    token_sets = {id(memory): _tokens(memory.memory.content) for memory in unique}
    relevance = {id(memory): _relevance(memory, max_score) for memory in unique}
    query_overlap = {
        id(memory): _query_overlap(token_sets[id(memory)], query_tokens) for memory in unique
    }

    selected: list[RetrievedMemory] = []
    selected_tokens: list[set[str]] = []
    selected_sessions: set[Any] = set()
    remaining = list(unique)
    char_budget = max_chars - len("[memory digest: 0 of 0 facts]\n")
    while remaining and len(selected) < max_items:
        best: RetrievedMemory | None = None
        best_score = -1.0
        for memory in remaining:
            key = id(memory)
            redundancy = max(
                (_jaccard(token_sets[key], prior) for prior in selected_tokens),
                default=0.0,
            )
            category_bonus = 1.0 if _category_match(memory.memory.category, query_tokens) else 0.0
            session = memory.memory.session_id
            session_repeat = 1.0 if session is not None and session in selected_sessions else 0.0
            utility = (
                0.52 * relevance[key]
                + 0.24 * query_overlap[key]
                + 0.12 * category_bonus
                + 0.12 * memory.memory.importance
                - diversity * redundancy
                - session_penalty * session_repeat
            )
            if utility > best_score or (
                utility == best_score and best is not None and relevance[key] > relevance[id(best)]
            ):
                best, best_score = memory, utility
        if best is None:
            break
        rendered = _render_item(best, include_dates=include_dates)
        if selected and len(rendered) + 1 > char_budget:
            break
        if not selected and len(rendered) > char_budget:
            # Always keep one fact; truncate it to the caller's hard budget.
            entry = best.memory
            allowed = max(20, char_budget - 60)
            entry_content = _one_line(entry.content, allowed)
            rendered = f"- [{entry.category}] {entry_content}"
        selected.append(best)
        selected_tokens.append(token_sets[id(best)])
        if best.memory.session_id is not None:
            selected_sessions.add(best.memory.session_id)
        char_budget -= len(rendered) + 1
        remaining.remove(best)
    return tuple(selected)


def build_memory_digest(
    memories: Sequence[RetrievedMemory],
    query: str,
    *,
    max_items: int = 6,
    max_chars: int = 1200,
    diversity: float = 0.28,
    selection: str = "mmr",
    include_dates: bool = True,
    session_penalty: float = 0.0,
) -> MemoryDigest:
    """Render a bounded, query-conditioned digest with explicit omission."""
    if not memories or max_items <= 0 or max_chars < _MIN_DIGEST_CHARS:
        return MemoryDigest("", (), 0, 0, tuple(memories))
    unique_count = len(
        {_normalize(memory.memory.content) for memory in memories if memory.memory.content.strip()}
    )
    selected = select_diverse(
        memories,
        query,
        max_items=max_items,
        max_chars=max_chars,
        diversity=diversity,
        selection=selection,
        include_dates=include_dates,
        session_penalty=session_penalty,
    )
    if not selected:
        return MemoryDigest("", (), unique_count, 0, tuple(memories))
    rendered = [(memory, _render_item(memory, include_dates=include_dates)) for memory in selected]
    while rendered:
        omitted = max(0, unique_count - len(rendered))
        header = f"[memory digest: {len(rendered)} of {unique_count} facts]"
        lines = [header, *(line for _, line in rendered)]
        if omitted:
            lines.append(f"[+{omitted} omitted]")
        text = "\n".join(lines)
        if len(text) <= max_chars:
            break
        # Drop whole facts rather than slicing the last one mid-sentence. A
        # single over-budget fact is truncated only when nothing else fits.
        if len(rendered) > 1:
            rendered.pop()
            continue
        memory, line = rendered[0]
        header = f"[memory digest: 1 of {unique_count} facts]"
        allowance = max_chars - len(header) - 2
        if allowance <= 0:
            text = header[:max_chars]
            rendered = []
            break
        rendered = [(memory, _one_line(line, allowance))]
        text = "\n".join([header, rendered[0][1]])
        if unique_count > 1:
            text += f"\n[+{unique_count - 1} omitted]"
        if len(text) > max_chars:
            text = text[: max(0, max_chars - 1)].rstrip() + "…"
        break
    selected_memories = tuple(memory for memory, _ in rendered)
    return MemoryDigest(text, selected_memories, omitted, len(text), tuple(memories))
