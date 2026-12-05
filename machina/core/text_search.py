"""Bounded PostgreSQL full-text query construction for conversation recall."""

from __future__ import annotations

import re

__all__ = ["FOLDED_TEXT_SEARCH_SQL", "build_or_tsquery", "normalize_for_hash"]

_SEARCH_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "did",
    "do",
    "does",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "the",
    "to",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
}


def build_or_tsquery(query: str) -> str:
    """Build a sanitized OR query with at most 16 distinct non-stopword terms."""
    words = [
        word
        for word in dict.fromkeys(re.findall(r"[a-z0-9]+", query.lower()))
        if word not in _SEARCH_STOPWORDS
    ]
    return " | ".join(words[:16])


def normalize_for_hash(text: str) -> str:
    """Normalize preview text for content-hash suppression of repeats.

    Lowercases and collapses whitespace so identical catalog/recall-echo
    chunks hash equally despite trivial formatting differences. Bounded:
    callers hash at most the 240-char preview.
    """
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# Archive and folded-live rows use the same bounded relevance ranking.
FOLDED_TEXT_SEARCH_SQL = """
WITH terms AS (
    SELECT to_tsquery('english', $2) AS query,
           tsvector_to_array(to_tsvector('english', replace($2, ' | ', ' '))) AS words
),
matches AS (
    SELECT a.chunk_id, a.agent_id, a.chunk_type, a.payload_msgpack, a.token_count,
        a.original_created_at, a.original_event_seq, a.original_order_known, a.archived_at,
        to_tsvector('english', COALESCE(a.search_text, '')) AS lexemes,
        ts_rank(to_tsvector('english', COALESCE(a.search_text, '')), t.query) AS similarity
    FROM context_archive a CROSS JOIN terms t
    WHERE a.session_id = $1
        AND to_tsvector('english', COALESCE(a.search_text, '')) @@ t.query
    UNION ALL
    SELECT c.id, c.agent_id, c.chunk_type, c.payload_msgpack, c.token_count,
        c.created_at, c.event_seq, TRUE, c.created_at,
        to_tsvector('english', c.search_text),
        ts_rank(to_tsvector('english', c.search_text), t.query)
    FROM context_chunks boundary JOIN context_chunks c ON c.session_id = boundary.session_id
    CROSS JOIN terms t
    WHERE boundary.id = $4::uuid AND boundary.session_id = $1
        AND c.chunk_type IN ('user', 'user_message', 'assistant', 'assistant_message')
        AND (COALESCE(c.created_at, 'infinity'), COALESCE(c.event_seq, 9223372036854775807), c.id)
          < (COALESCE(boundary.created_at, 'infinity'),
             COALESCE(boundary.event_seq, 9223372036854775807), boundary.id)
        AND to_tsvector('english', c.search_text) @@ t.query
        AND NOT EXISTS (
            SELECT 1 FROM context_archive a WHERE a.session_id = $1 AND a.chunk_id = c.id
        )
),
candidates AS MATERIALIZED (
    SELECT m.*, tsvector_to_array(m.lexemes) AS words
    FROM matches m
    ORDER BY similarity DESC, archived_at DESC, chunk_id LIMIT GREATEST($3, 40)
),
-- Estimate term rarity within the bounded candidate set. Common
-- terms carry less weight, while the length penalty favors compact
-- passages with the same evidence over longer boilerplate.
term_weights AS MATERIALIZED (
    SELECT term, ln(1.0 + count(*)::float /
        (1 + count(*) FILTER (WHERE term = ANY(c.words)))) AS weight
    FROM candidates c CROSS JOIN terms t CROSS JOIN unnest(t.words) AS term
    GROUP BY term
)
SELECT c.*, (similarity + 0.05 * COALESCE((
    SELECT sum(weight) FROM term_weights WHERE term = ANY(c.words)
), 0)) / (1 + 0.01 * GREATEST(cardinality(c.words) - 20, 0)) AS evidence_score
FROM candidates c
ORDER BY evidence_score DESC, similarity DESC, archived_at DESC, chunk_id
LIMIT $3
"""
