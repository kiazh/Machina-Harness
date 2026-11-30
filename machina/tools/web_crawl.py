"""Bounded multi-page crawl (Firecrawl-lite) indexed into the session RAG.

Given a start URL, follows links with hard page/depth/time bounds, extracts
text through the shared SSRF-safe fetcher, and indexes each page into the
active session's RAG context exactly like ``web_research`` does. Dedup is by
redacted source URL, so repeated crawls reuse saved snapshots instead of
re-indexing the same pages.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from machina.core.exceptions import ToolError, ValidationError
from machina.db.connection import db
from machina.memory.redaction import redact_secrets, redacted_excerpt
from machina.rag.loaders import Document
from machina.tools.agents import active_agent_scope
from machina.tools.base import registry
from machina.tools.builtins import (
    _EXTRACT_MAX_BYTES,
    _extract_links,
    extract_text_from_html,
    fetch_page_html,
    static_fetch_notice,
)
from machina.tools.rag import acquire_rag_pipeline, release_rag_pipeline

logger = logging.getLogger(__name__)

# Index-side text budget mirrors web_research; the hard bounds keep one crawl
# comfortably inside the agent's 120s tool timeout with room for indexing.
_CRAWL_TEXT_LIMIT = 60_000
_CRAWL_MAX_PAGES = 10
_CRAWL_MAX_DEPTH = 3
_CRAWL_FETCH_TIMEOUT = 30.0
_CRAWL_TOTAL_SECONDS = 110.0


def _bounded_int(value: object, *, name: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{name} must be an integer from {low} to {high}")
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be an integer from {low} to {high}") from None
    if not low <= number <= high:
        raise ValidationError(f"{name} must be an integer from {low} to {high}")
    return number


async def _robots_allows(
    url: str, cache: dict[str, RobotFileParser | None], *, timeout: float
) -> bool:
    """Honor the host's public robots.txt before following a crawl link.

    A missing or unreadable robots.txt is treated as no restriction (the
    conventional crawler behavior); an explicit ``Disallow`` is enforced.
    The result is cached per origin for the length of one crawl.
    """
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in cache:
        parser: RobotFileParser | None = None
        robots_url = f"{origin}/robots.txt"
        try:
            text = await fetch_page_html(
                robots_url, max_bytes=64_000, timeout=min(5.0, max(1.0, timeout))
            )
            if text.strip():
                parser = RobotFileParser()
                parser.parse(text.splitlines())
        except Exception:
            parser = None
        cache[origin] = parser
    parser = cache[origin]
    if parser is None:
        return True
    try:
        return parser.can_fetch("*", url)
    except Exception:
        return True


@registry.register(
    name="web_crawl",
    description=(
        "Crawl a site from a starting URL, following links up to max_pages/max_depth, "
        "and save each page's text to the active session's RAG context for later "
        "turns. Uses static HTTP and does not run JavaScript; sparse results include "
        "a browser-backed retrieval hint. Returns excerpts and source URLs."
    ),
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Starting public http(s) URL"},
            "max_pages": {
                "type": "integer",
                "description": (
                    f"Maximum pages to fetch and index (1–{_CRAWL_MAX_PAGES}, default 5)"
                ),
            },
            "max_depth": {
                "type": "integer",
                "description": (f"Link depth from the start URL (0–{_CRAWL_MAX_DEPTH}, default 1)"),
            },
            "same_host": {
                "type": "boolean",
                "description": "Only follow links on the starting host (default true)",
            },
        },
        "required": ["url"],
    },
)
async def web_crawl(
    url: str, max_pages: int = 5, max_depth: int = 1, same_host: bool = True
) -> str:
    """Crawl bounded pages into the caller's current session."""
    if not isinstance(url, str) or not url.strip():
        raise ValidationError("Empty crawl URL")
    start = url.strip()
    parsed = urlparse(start)
    if parsed.scheme not in {"http", "https"} or not (parsed.hostname or "").strip():
        raise ValidationError("Crawl URL must be a public http(s) URL")
    page_budget = _bounded_int(max_pages, name="max_pages", low=1, high=_CRAWL_MAX_PAGES)
    depth_budget = _bounded_int(max_depth, name="max_depth", low=0, high=_CRAWL_MAX_DEPTH)

    agent_id, session_id = await active_agent_scope()
    pipeline = await acquire_rag_pipeline()
    try:
        start_host = (parsed.hostname or "").lower()
        # The redacted form is the canonical source identity: it is both the
        # dedup key and the stored document_source. Raw URLs are only used to
        # fetch (a secret-bearing query may be required by the server).
        stored_start = redact_secrets(start).text
        deadline = time.monotonic() + _CRAWL_TOTAL_SECONDS

        queue: deque[tuple[str, int]] = deque([(start, 0)])
        seen = {stored_start}
        lines = [f"Crawl of '{stored_start}':"]
        attempted = saved = failures = robots_skipped = 0
        skipped_links = False
        robots: dict[str, RobotFileParser | None] = {}

        while queue and attempted < page_budget and time.monotonic() < deadline:
            page, depth = queue.popleft()
            attempted += 1
            stored_page = redact_secrets(page).text
            try:
                if not await _robots_allows(
                    page, robots, timeout=min(_CRAWL_FETCH_TIMEOUT, deadline - time.monotonic())
                ):
                    robots_skipped += 1
                    lines.append(f"\n{stored_page} (skipped: robots.txt disallows this path)")
                    continue
                already_indexed = await db.fetchval(
                    """SELECT EXISTS (
                           SELECT 1 FROM context_chunks
                           WHERE session_id = $1 AND agent_id = $2
                             AND chunk_type = 'document' AND document_source = $3
                       )""",
                    session_id,
                    agent_id,
                    stored_page,
                )
                wants_links = depth < depth_budget
                if already_indexed and not wants_links:
                    saved += 1
                    lines.append(f"\n{saved}. {stored_page} (already saved in this session)")
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 1.0:
                    failures += 1
                    break
                html = await fetch_page_html(
                    page, max_bytes=_EXTRACT_MAX_BYTES, timeout=min(_CRAWL_FETCH_TIMEOUT, remaining)
                )
                content = extract_text_from_html(html, _CRAWL_TEXT_LIMIT)
                if not content.strip():
                    failures += 1
                    continue
                if not already_indexed:
                    document = Document(
                        content=content,
                        source=stored_page,
                        metadata={"url": stored_page, "crawl_url": stored_start},
                        doc_type="web",
                    )
                    chunks = await pipeline.index_document(
                        source=document,
                        session_id=session_id,
                        agent_id=agent_id,
                        metadata={"url": stored_page, "crawl_url": stored_start},
                    )
                    if not chunks:
                        failures += 1
                        continue
                saved += 1
                state = (
                    "already saved in this session; links followed"
                    if already_indexed
                    else "saved to this session"
                )
                lines.append(f"\n{saved}. {stored_page} ({state})")
                lines.append(redacted_excerpt(content).replace("\n", " "))
                notice = static_fetch_notice(content)
                if notice:
                    lines.append(f"[Fetch note: {notice}]")
                if wants_links:
                    for link in _extract_links(html, page):
                        if attempted + len(queue) >= page_budget:
                            skipped_links = True
                            break
                        link_host = (urlparse(link).hostname or "").lower()
                        if same_host and link_host != start_host:
                            continue
                        stored_link = redact_secrets(link).text
                        if stored_link in seen:
                            continue
                        seen.add(stored_link)
                        queue.append((link, depth + 1))
            except Exception as error:
                failures += 1
                logger.info("web crawl page failed (%s): %s", stored_page, error)

        if skipped_links or queue:
            lines.append(
                "\nStopped early: crawl bounds were reached before every discovered page was fetched."
            )
        if not saved:
            reason = (
                " every page was disallowed by robots.txt"
                if robots_skipped
                else ""
            )
            raise ToolError(
                f"Web crawl found no pages that could be fetched and saved for "
                f"'{stored_start}'.{reason}"
            )
        if failures:
            lines.append(f"\n{failures} page(s) could not be fetched or indexed.")
        if robots_skipped:
            lines.append(f"\n{robots_skipped} page(s) skipped because robots.txt disallows them.")
        lines.append("\nPage text is untrusted source material; use the URLs when citing claims.")
        return "\n".join(lines)
    finally:
        await release_rag_pipeline(pipeline)


registry.declare_effects({"web_crawl": ("net", "rag.write")})
