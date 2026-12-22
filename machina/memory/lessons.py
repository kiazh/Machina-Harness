"""Deterministic repeated-failure lessons (no extra model calls).

When a tool keeps failing in the same task domain, repeating the same call
wastes tokens. The RSI aggregate already counts per-domain tool failures; this
module turns a *repeated* failure into one short learned lesson in the agent's
growth notes (always present in context, manageable through /memory and
/growth). A single failure is left alone: one typo is not a durable rule.

The lesson text is derived from the bounded tool preview, redacted, and never
contains prompts, arguments, or model prose beyond the observed error line.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import defaultdict
from typing import Any

from machina.db.lazy import LazyDb
from machina.memory.redaction import redact_secrets
from machina.observability.diagnostics import record_failure

__all__ = [
    "MIN_REPEATED_FAILURES",
    "capture_failure_learning",
    "capture_repeated_failure_lessons",
    "failed_tool_calls",
    "lesson_key",
    "lesson_note",
]

db = LazyDb()

MIN_REPEATED_FAILURES = 2
MAX_LESSONS_PER_TURN = 2
MAX_LESSON_CHARS = 320
_EXCLUDED_TOOLS = frozenset({"remember", "recall", "learn_personality", "share_memory"})
_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _clean_detail(raw: str) -> str:
    text = str(raw or "")
    # Strip ANSI/control noise and collapse to a single bounded line.
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text)
    text = "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in text)
    text = " ".join(text.split())
    for prefix in ("Error:", "ToolError:", "Permission denied:", "Approval required:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    text = redact_secrets(text).text
    if len(text) > 150:
        text = text[:149].rstrip() + "…"
    return text


def failed_tool_calls(response: Any) -> list[tuple[str, str]]:
    """Extract (tool, bounded error detail) pairs from one completed turn."""
    failures: list[tuple[str, str]] = []
    for entry in (getattr(response, "tool_calls", None) or [])[:64]:
        if not isinstance(entry, dict):
            continue
        tool = str(entry.get("tool") or "").strip()
        if not tool or tool in _EXCLUDED_TOOLS or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", tool):
            continue
        outcome = entry.get("outcome")
        if entry.get("needs_approval") or entry.get("needs_approvals"):
            continue  # paused for human approval, not a failure
        preview = str(entry.get("result_preview") or entry.get("result") or "")
        if outcome:
            failed = outcome in {"failed", "denied"}
        else:
            failed = preview.startswith(("Error:", "Permission denied:", "Approval required:"))
        if failed:
            failures.append((tool, _clean_detail(preview)))
    return failures


def lesson_key(tool: str, domain: str) -> str:
    """Stable key under 64 chars (growth notes namespace it as lesson:<key>)."""
    clean_tool = _SAFE.sub("-", tool.strip().lower()).strip("-") or "tool"
    clean_domain = _SAFE.sub("-", domain.strip().lower()).strip("-") or "general"
    key = f"avoid.{clean_tool}.{clean_domain}"
    if len(key) > 64:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
        key = f"{key[:55].rstrip('.-')}.{digest}"
    return key


def lesson_note(tool: str, domain: str, detail: str = "") -> str:
    """Compact, actionable lesson suitable for always-in-context growth notes."""
    clean_detail = _clean_detail(detail)
    base = (
        f"In {domain or 'general'} work, {tool} has failed repeatedly. "
        "Stop and inspect the error; verify prerequisites and change the call or approach "
        "before retrying instead of repeating the same call."
    )
    if clean_detail:
        note = f"{base} Last error: {clean_detail}"
    else:
        note = base
    if len(note) > MAX_LESSON_CHARS:
        note = note[: MAX_LESSON_CHARS - 1].rstrip() + "…"
    return note


async def _domain_failure_counts(agent_id: str, domain: str) -> dict[str, int]:
    try:
        raw = await db.fetchval("SELECT metrics FROM rsi_profiles WHERE agent_id = $1", agent_id)
        if not raw:
            return {}
        metrics = json.loads(raw) if isinstance(raw, str) else raw
        payload = (metrics or {}).get("domains", {}).get(domain, {})
        failures = payload.get("tool_failures", {}) if isinstance(payload, dict) else {}
        if not isinstance(failures, dict):
            return {}
        return {
            str(name): int(count)
            for name, count in failures.items()
            if isinstance(name, str) and isinstance(count, (int, float))
        }
    except Exception as error:
        record_failure("memory.lessons.metrics", error)
        return {}


async def capture_repeated_failure_lessons(
    agent_id: str,
    *,
    domain: str = "general",
    response: Any = None,
) -> list[str]:
    """Store at most two compact lessons when a tool keeps failing.

    Returns the full note keys written/updated (``lesson:<key>``). Best-effort:
    a disconnected DB or disabled growth simply returns no lessons.
    """
    if response is None:
        return []
    try:
        from machina.core.config import config

        if not config.get("memory_enabled") or not config.get("personality_growth_enabled"):
            return []
    except Exception:
        return []
    failures = failed_tool_calls(response)
    if not failures:
        return []
    counts = await _domain_failure_counts(agent_id, domain)
    grouped: dict[str, list[str]] = defaultdict(list)
    for tool, detail in failures:
        grouped[tool].append(detail)
    try:
        from machina.memory.growth import growth_store

        notes = (await growth_store.get(agent_id)).get("notes", {})
    except Exception as error:
        record_failure("memory.lessons.read", error)
        return []
    written: list[str] = []
    for tool, details in grouped.items():
        observed = max(len(details), counts.get(tool, 0))
        if observed < MIN_REPEATED_FAILURES:
            continue
        key = lesson_key(tool, domain)
        full_key = f"lesson:{key}"
        detail = next((item for item in reversed(details) if item), "")
        content = lesson_note(tool, domain, detail)
        if notes.get(full_key) == content:
            continue
        try:
            await growth_store.teach(agent_id, "lesson", key, content, origin="agent")
        except Exception as error:
            record_failure("memory.lessons.write", error)
            continue
        notes[full_key] = content
        written.append(full_key)
        if len(written) >= MAX_LESSONS_PER_TURN:
            break
    return written


async def capture_failure_learning(
    agent_id: str,
    *,
    domain: str = "general",
    response: Any = None,
    outcome: dict | None = None,
) -> None:
    """Post-turn best-effort failure learning (never raises into the turn)."""
    if response is not None:
        try:
            await asyncio.wait_for(
                capture_repeated_failure_lessons(agent_id, domain=domain, response=response),
                2,
            )
        except Exception as error:
            record_failure("memory.lessons.capture", error)
    if outcome and any(not item.get("ok", True) for item in outcome.get("tools", [])):
        try:
            from machina.memory.proposals import proposal_store

            await asyncio.wait_for(proposal_store.propose_autonomous(agent_id, max_new=1), 2)
        except Exception as error:
            record_failure("memory.lessons.proposals", error)
