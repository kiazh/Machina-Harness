"""Prompt-matched archive evidence (read-only, bounded, deduplicated).

A single archive search over the whole user message is brittle: a long prompt
is mostly instructions, and the one old decision or error string it refers to
may not be the highest-scoring phrase. This module derives a few focused
queries (quoted phrases, identifiers, and content-word bigrams), searches the
existing archive path, and merges the hits by agreement and score.

It is deliberately not a journal: nothing is written, no state is created, and
the durable transcript remains the only source of truth. Results feed the
existing retrieved-evidence list, so projection dedupes them against memory,
RAG, and the live recent window before the prompt is assembled.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

__all__ = ["archive_queries", "merge_archive_hits"]

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "me",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "please",
        "should",
        "so",
        "some",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "up",
        "use",
        "using",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][\w./:-]{2,}")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}")
_QUOTED_RE = re.compile(r"[\"'`]([^\"'`\n]{4,160})[\"'`]")


def archive_queries(prompt: str, limit: int = 4) -> list[str]:
    """Focused search phrases derived from *prompt* (deterministic, no model)."""
    if not isinstance(prompt, str) or not prompt.strip():
        return []
    text = prompt.strip()
    queries: list[str] = []

    def add(value: str) -> None:
        cleaned = " ".join(value.split())
        if 3 <= len(cleaned) <= 200 and cleaned not in queries:
            queries.append(cleaned)

    for match in _QUOTED_RE.finditer(text):
        add(match.group(1))
    # Code identifiers and paths carry the highest signal and often appear
    # verbatim in an older tool result.
    identifiers = [
        token.rstrip(".,:")
        for token in _IDENTIFIER_RE.findall(text)
        if any(marker in token for marker in ("_", "/", ".", ":", "-")) and not token.isdigit()
    ]
    for token in identifiers[:2]:
        add(token)
    words = [
        word
        for word in _WORD_RE.findall(text.casefold())
        if word not in _STOPWORDS and not word.isdigit()
    ]
    for first, second in zip(words, words[1:]):
        add(f"{first} {second}")
        if len(queries) >= limit - 1:
            break
    if len(queries) < limit:
        add(text[:200])
    return queries[: max(1, limit)]


def _chunk_id(hit: Any) -> str:
    chunk = hit[0] if isinstance(hit, tuple) and hit else hit
    return str(getattr(chunk, "id", ""))


def _chunk_text(hit: Any) -> str:
    chunk = hit[0] if isinstance(hit, tuple) and hit else hit
    payload = getattr(chunk, "payload", None)
    if isinstance(payload, dict):
        for key in ("content", "text", "result", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return str(payload or "")


def text_digest(value: str) -> str:
    """Whitespace-normalized identity used to skip evidence already in-window."""
    return hashlib.sha256(" ".join(value.split()).encode("utf-8", "replace")).hexdigest()


def merge_archive_hits(
    result_groups: Iterable[Iterable[Any]],
    *,
    excluded_ids: set[str] | None = None,
    excluded_digests: set[str] | None = None,
    max_items: int = 8,
    max_chars: int = 6_000,
) -> list[tuple[Any, float]]:
    """Merge per-query hits by agreement + score, bounded and deduplicated.

    A chunk that several focused queries return outranks a one-query near hit;
    exact duplicates and evidence already present in the live window are
    dropped. At least one item is kept when anything matched.
    """
    excluded_ids = excluded_ids or set()
    excluded_digests = excluded_digests or set()
    merged: dict[str, dict[str, Any]] = {}
    for group in result_groups:
        for hit in group or ():
            key = _chunk_id(hit)
            if not key or key in excluded_ids:
                continue
            digest = text_digest(_chunk_text(hit))
            if digest in excluded_digests:
                continue
            entry = merged.setdefault(
                key,
                {"hit": hit, "matches": 0, "score": 0.0, "digest": digest},
            )
            entry["matches"] += 1
            entry["score"] += float(hit[1]) if isinstance(hit, tuple) and len(hit) > 1 else 0.0
    ordered = sorted(
        merged.values(),
        key=lambda entry: (-entry["matches"], -entry["score"], str(entry["hit"])),
    )
    selected: list[tuple[Any, float]] = []
    seen_digests: set[str] = set()
    used = 0
    for entry in ordered:
        digest = str(entry.get("digest") or "")
        if digest in seen_digests:
            continue
        size = len(_chunk_text(entry["hit"]))
        if selected and used + size > max_chars:
            continue
        chunk = entry["hit"][0] if isinstance(entry["hit"], tuple) else entry["hit"]
        score = entry["score"] + 0.05 * (entry["matches"] - 1)
        selected.append((chunk, score))
        seen_digests.add(digest)
        used += size
        if len(selected) >= max_items:
            break
    return selected
