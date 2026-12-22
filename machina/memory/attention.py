"""Temporal relevance for durable memory: what matters *now*.

The store already tracks creation, last access, access count and importance.
This module turns those existing signals into a bounded attention score so
recently reinforced memories win ties without letting stale or unrelated facts
outrank relevance. The idea is borrowed from temporal-attention memory layers
(mention frequency grows, time fades); no external service or dependency is
required and nothing is deleted by attention alone.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

from machina.memory.models import MemoryEntry

__all__ = ["DEFAULT_HALF_LIFE_HOURS", "attention_score"]

# Long-term memories are not chat-turn attention: a week captures "this project
# matters this week" without erasing a decision that is still important later.
DEFAULT_HALF_LIFE_HOURS = 24.0 * 7.0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def attention_score(
    memory: MemoryEntry,
    *,
    now: datetime | None = None,
    half_life_hours: float = DEFAULT_HALF_LIFE_HOURS,
) -> float:
    """Return a bounded [0, 1.1] temporal relevance score for one memory.

    Components:
    - recency: exponential fade from last access (or creation), half-life
      ``half_life_hours``;
    - importance: static signal so high-value facts keep focus longer;
    - mentions: logarithmic boost from access_count (repeated recall), capped
      so a single popular row cannot dominate every query;
    - explicit: small boost for user-pinned/explicitly-important rows.
    """
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    reference = memory.last_accessed or memory.created_at
    recency = 0.0
    if reference is not None:
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        age_hours = max(0.0, (now - reference).total_seconds() / 3600.0)
        half_life = max(1.0, float(half_life_hours))
        recency = 0.5 ** (age_hours / half_life)
    mentions = min(1.0, math.log1p(max(0, int(memory.access_count or 0))) / 2.0)
    importance = _clamp(float(memory.importance))
    score = 0.55 * recency + 0.25 * importance + 0.20 * mentions
    if memory.explicitly_important:
        score *= 1.1
    return round(_clamp(score, 0.0, 1.1), 6)
