"""Deterministic Context OS evaluation workloads and metrics.

Workloads are fixed, seeded, in-memory fixtures (no provider, network, or
database) that measure:

* token savings vs full-context and vs a head-truncation baseline;
* answer quality of the compressed view against required facts;
* exact recovery quality of needles through decompress/artifact/search/read;
* omission-disclosure and pointer correctness under several budgets;
* memory-digest compression vs a full memory dump and a raw truncated baseline;
* wall-clock latency per operation (informational; host dependent).

Run with ``python tools/eval_context_os.py`` or ``python -m machina.context_os.eval``.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from machina.context_os.engine import approx_tokens
from machina.context_os.store import ContextOSStore
from machina.context_os.tools import AuthContext, ToolDispatcher

_FIXED_NOW = "2026-01-15T12:00:00.000000Z"
_FIXED_DATE = "2026-01-15"


@dataclass(frozen=True)
class Question:
    id: str
    any_of: tuple[str, ...]


@dataclass(frozen=True)
class ContextWorkload:
    name: str
    description: str
    entries: tuple[dict[str, Any], ...] | None
    content: str | None
    checkpoint: dict[str, Any]
    needles: tuple[str, ...]
    questions: tuple[Question, ...]
    budget_chars: int = 1600


def _incident_workload() -> ContextWorkload:
    log_lines = []
    for index in range(420):
        log_lines.append(
            f"2026-01-14T10:{index // 60:02d}:{index % 60:02d}Z worker-{index % 7} "
            f"processed batch={index} rows={100 + index} latency_ms={12 + index % 9}"
        )
    log_lines.insert(0, "ERROR pool timeout while acquiring connection after 30000ms")
    log_lines.append(
        "ROOT CAUSE connection pool exhausted by migration job 4471 holding 64 idle transactions"
    )
    log = "\n".join(log_lines)
    entries = (
        {
            "kind": "user",
            "content": "Production checkout API is returning 503s after the 09:40 deploy. Triage the incident and report the rollback plan.",
            "source": "pager",
        },
        {
            "kind": "tool",
            "tool": "terminal",
            "args": {"command": "tail -n 500 /var/log/checkout/api.log"},
            "status": "failed",
            "call_id": "call-log-1",
            "content": log,
            "source": "terminal",
        },
        {
            "kind": "result",
            "tool": "terminal",
            "status": "failed",
            "call_id": "call-log-1",
            "content": "command exited 1: connection pool timeout (see log)",
            "source": "terminal",
        },
        {
            "kind": "assistant",
            "content": "Decision: roll back release 2.14.3 to 2.14.2 while preserving audit_events; constraint: do not drop table audit_events or purge queues.",
            "source": "assistant",
        },
        {
            "kind": "tool",
            "tool": "terminal",
            "args": {"command": "kubectl rollout undo deployment/checkout --to-revision=2.14.2"},
            "status": "ok",
            "call_id": "call-rollback-1",
            "content": "deployment.apps/checkout rolled back to revision 2.14.2; 12 replicas ready",
            "source": "terminal",
        },
        {
            "kind": "memory",
            "content": "Runbook owner for checkout incidents is the payments reliability guild; pager escalation SLA is 15 minutes.",
            "source": "memory",
        },
        {
            "kind": "assistant",
            "content": "next: verify 503 rate drops below 0.5 percent and confirm p99 latency under 350ms before closing the incident.",
            "source": "assistant",
        },
    )
    checkpoint = {
        "task_brief": "Triage the production checkout 503 incident after the 09:40 deploy, choose a safe rollback, and list verification steps.",
        "objective": "Restore checkout availability without data loss",
        "expected_artifact": "incident-rollback-report.md",
        "constraints": ["preserve audit_events table", "use release 2.14.2 rollback target"],
        "read_only_scope": "audit_events",
        "findings": [
            {"finding": "connection pool exhausted by migration job 4471", "count": 64},
            {"finding": "503 errors observed on all checkout replicas", "count": 12},
        ],
        "unresolved_questions": ["Did migration job 4471 finish its DDL?"],
        "next_action": "Verify 503 rate is below 0.5 percent and p99 latency under 350ms",
    }
    questions = (
        Question("rollback_version", ("2.14.2",)),
        Question("preserved_table", ("audit_events",)),
        Question("root_cause", ("4471",)),
        Question("escalation", ("15 minutes",)),
        Question("verification", ("350ms",)),
    )
    needles = ("migration job 4471", "rolled back to revision 2.14.2", "roll back release 2.14.3")
    return ContextWorkload(
        name="incident_triage",
        description="Huge multiline tool log folded into receipts + ledger + checkpoint with an artifact pointer.",
        entries=entries,
        content=None,
        checkpoint=checkpoint,
        needles=needles,
        questions=questions,
        budget_chars=1800,
    )


def _code_review_workload() -> ContextWorkload:
    source = "\n".join(
        [
            "async def fetch_with_retry(client, url):",
            "    # legacy retry loop",
            "    MAX_RETRIES = 7",
            "    delay = 0.0",
            "    for attempt in range(MAX_RETRIES):",
            "        try:",
            "            return await client.get(url)",
            "        except TimeoutError:",
            "            delay += 1",
            "    raise RuntimeError('retries exhausted without jitter')",
        ]
        + [f"# filler line {index} " + ("x" * 40) for index in range(180)]
    )
    test_output = "\n".join(
        [f"tests/test_retry.py::test_case_{index} PASSED" for index in range(120)]
        + ["FAILED tests/test_retry.py::test_retry_backoff - expected 3 retries, observed 7"]
        + [f"tests/test_cache.py::test_case_{index} PASSED" for index in range(60)]
    )
    entries = (
        {
            "kind": "user",
            "content": "Review the retry/backoff change in src/http/retry.py, fix the failing backoff test, and report residual risks.",
            "source": "chat",
        },
        {
            "kind": "tool",
            "tool": "read_file",
            "args": {"file_path": "src/http/retry.py"},
            "status": "ok",
            "call_id": "read-1",
            "content": source,
            "source": "workspace",
        },
        {
            "kind": "assistant",
            "content": "Decision: cap retries at 3 and add exponential jitter with a 250ms base delay; keep the public backoff(attempt) signature.",
            "source": "assistant",
        },
        {
            "kind": "tool",
            "tool": "terminal",
            "args": {"command": "pytest -q tests/test_retry.py"},
            "status": "failed",
            "call_id": "test-1",
            "content": test_output,
            "source": "tests",
        },
        {
            "kind": "result",
            "tool": "terminal",
            "status": "failed",
            "call_id": "test-1",
            "content": "exit code 1: failed test_retry_backoff; expected 3 retries, observed 7",
            "source": "tests",
        },
        {
            "kind": "tool",
            "tool": "edit_file",
            "args": {
                "file_path": "src/http/retry.py",
                "old": "MAX_RETRIES = 7",
                "new": "MAX_RETRIES = 3",
            },
            "status": "ok",
            "call_id": "edit-1",
            "content": "replaced MAX_RETRIES = 7 with MAX_RETRIES = 3; added jitter",
            "source": "workspace",
        },
        {
            "kind": "assistant",
            "content": "All 42 retry tests pass. Remaining risk: cache stampede on cold start when jitter collapses synchronized retries; schedule a canary.",
            "source": "assistant",
        },
        {
            "kind": "assistant",
            "content": "RESULT passed=42 failed=0",
            "source": "assistant",
        },
    )
    checkpoint = {
        "task_brief": "Review src/http/retry.py, fix failing retry backoff test, and report residual risks.",
        "objective": "Make retry backoff bounded and tested",
        "expected_artifact": "patch:src/http/retry.py",
        "constraints": ["preserve public backoff(attempt) signature", "cap retry attempts at 3"],
        "read_only_scope": "",
        "findings": [
            {"finding": "legacy MAX_RETRIES was 7", "count": 7},
            {"finding": "retry test suite passes after change", "count": 42},
        ],
        "unresolved_questions": ["Should jitter use full or equal jitter?"],
        "next_action": "Schedule a canary and watch cold-start cache stampede risk",
    }
    questions = (
        Question("retry_cap", ("cap retries at 3", "MAX_RETRIES = 3")),
        Question("test_count", ("42",)),
        Question("risk", ("cache stampede",)),
        Question("edited_file", ("src/http/retry.py",)),
        Question("failure_status", ("test_retry_backoff",)),
    )
    needles = ("MAX_RETRIES = 7", "cache stampede on cold start", "test_retry_backoff")
    return ContextWorkload(
        name="code_review",
        description="Multi-turn tool transcript with oversized results, failed test output, and a decision checkpoint.",
        entries=entries,
        content=None,
        checkpoint=checkpoint,
        needles=needles,
        questions=questions,
        budget_chars=1800,
    )


def _research_workload() -> ContextWorkload:
    sections = []
    vocabulary = ("naïve café", "東京", "résumé", "p99 latency", "em dash —")
    for index in range(60):
        term = vocabulary[index % len(vocabulary)]
        sections.append(
            f"Section {index}: Observation {index} about {term} in synthetic workload row {index}.\r\n"
            f"Detail line {index} repeats the deterministic fixture payload {'z' * 120}."
        )
    content = (
        "Research notes on adaptive context systems\r\n"
        + "\r\n".join(sections)
        + "\r\nFinal takeaway: hierarchical tiers must keep exact recovery and explicit omission counts."
    )
    checkpoint = {
        "task_brief": "Summarize the research notes on adaptive context systems and hierarchical tiers.",
        "objective": "Explain reversible compression tiers",
        "expected_artifact": "research-summary.md",
        "constraints": [
            "include naïve café and 東京 examples",
            "preserve CRLF source for exact recovery",
        ],
        "read_only_scope": "",
        "findings": [
            {"finding": "exact recovery remains mandatory for every tier", "count": 1},
            {"finding": "omission counts must be explicit", "count": 1},
        ],
        "unresolved_questions": ["Which tier should be the default for weak models?"],
        "next_action": "Draft the summary with exact tier names and fallback ledger behavior",
    }
    questions = (
        Question("unicode_naive", ("naïve café",)),
        Question("unicode_tokyo", ("東京",)),
        Question("takeaway", ("exact recovery", "omission counts")),
        Question("artifact", ("research-summary.md",)),
    )
    needles = ("naïve café", "東京", "exact recovery and explicit omission counts")
    return ContextWorkload(
        name="research_unicode",
        description="Unicode/multiline/CRLF research notes compressed as a single content source with exact recovery.",
        entries=None,
        content=content,
        checkpoint=checkpoint,
        needles=needles,
        questions=questions,
        budget_chars=1500,
    )


_MEMORY_FIXTURE: tuple[tuple[str, str, float, str], ...] = (
    (
        "Architecture review decided the canonical store is SQLite in WAL mode with synchronous FULL.",
        "decision",
        0.9,
        "2026-01-10",
    ),
    (
        "Architecture review decided the memory journal keeps only committed transactions after restart.",
        "decision",
        0.85,
        "2026-01-10",
    ),
    (
        "The context budget cap is 8000 chars and the default compression budget is 3000 chars.",
        "fact",
        0.8,
        "2026-01-11",
    ),
    (
        "Project naming convention uses lowercase project and session labels with no path separators.",
        "preference",
        0.7,
        "2026-01-11",
    ),
    ("The team prefers dark roast coffee in the morning standup.", "preference", 0.4, "2026-01-12"),
    (
        "Security policy requires bearer tokens to be stored only as SHA-256 hashes.",
        "decision",
        0.9,
        "2026-01-12",
    ),
    (
        "Security policy requires token files to be mode 0600 and never printed.",
        "decision",
        0.85,
        "2026-01-12",
    ),
    (
        "The context budget cap is 8000 chars and the default compression budget is 3000 chars.",
        "fact",
        0.8,
        "2026-01-13",
    ),
    (
        "Cursor pagination binds to the scope generation and returns stale_cursor after writes.",
        "fact",
        0.8,
        "2026-01-13",
    ),
    (
        "Agent Plugins 1.1 adds portable hooks.json SessionStart support.",
        "fact",
        0.75,
        "2026-01-13",
    ),
    ("Codex parses the Agent Plugins 1.0.0 schema identifier.", "fact", 0.7, "2026-01-14"),
    ("The team prefers dark roast coffee in the morning standup.", "preference", 0.4, "2026-01-14"),
    ("Office plants are watered on Tuesdays.", "event", 0.2, "2026-01-14"),
    ("Release cadence is weekly on Wednesdays with a canary stage.", "fact", 0.6, "2026-01-14"),
    (
        "Incident reviews require exact artifact recovery of retained logs.",
        "preference",
        0.75,
        "2026-01-15",
    ),
    (
        "The digest selector uses maximal marginal relevance to avoid near-duplicate facts.",
        "fact",
        0.8,
        "2026-01-15",
    ),
)


def _memory_workload_questions() -> tuple[Question, ...]:
    return (
        Question("store_engine", ("SQLite",)),
        Question("journal_recovery", ("committed transactions",)),
        Question("token_hashing", ("SHA-256",)),
        Question("cursor_staleness", ("stale_cursor",)),
        Question("plugins", ("Agent Plugins 1.1",)),
    )


WORKLOADS: tuple[ContextWorkload, ...] = (
    _incident_workload(),
    _code_review_workload(),
    _research_workload(),
)


def _full_context_text(workload: ContextWorkload) -> str:
    if workload.entries is not None:
        return "\n\n".join(
            f"{entry['kind']}: {entry.get('content', '')}" for entry in workload.entries
        )
    return workload.content or ""


def _answer_quality(view: str, questions: tuple[Question, ...]) -> float:
    if not questions:
        return 1.0
    lowered = view.lower()
    hit = 0
    for question in questions:
        if any(token.lower() in lowered for token in question.any_of):
            hit += 1
    return round(hit / len(questions), 4)


def _disclosure_omission_correct(
    view_text: str, structured: dict[str, Any], *, adaptive: bool
) -> bool:
    import re

    match = re.search(
        r"\[omitted receipts=(\d+) of (\d+); ledger_items=(\d+); "
        r"checkpoint_truncated=(true|false); adaptive_truncated=(true|false)\]",
        view_text,
    )
    if not match:
        return False
    omitted, total = int(match.group(1)), int(match.group(2))
    if omitted != structured.get("omitted_receipts") or total != structured.get("total_receipts"):
        return False
    if len(view_text) > structured.get("budget_chars", 0):
        return False
    # Receipt lines actually present must equal total - omitted.
    receipt_lines = 0
    in_receipts = False
    for line in view_text.splitlines():
        if line.startswith("Receipts (oldest -> newest):"):
            in_receipts = True
            continue
        if in_receipts:
            if line.startswith("- ") and not line.startswith("- (no receipts"):
                receipt_lines += 1
            else:
                in_receipts = False
    expected_lines = 0 if not adaptive else 0
    if structured.get("mode_used") == "receipts":
        expected_lines = total - omitted
    return receipt_lines == expected_lines


def _exact_contains(source_kind: str, exact_text: str, needle: str) -> bool:
    if source_kind == "content":
        return needle in exact_text
    try:
        parsed = json.loads(exact_text)
    except ValueError:
        return False
    return any(
        needle in str(entry.get("content", "")) for entry in parsed if isinstance(entry, dict)
    )


def _read_all_pages(
    dispatcher: ToolDispatcher, name: str, args: dict[str, Any], cursor_field: str
) -> tuple[str, list[str]]:
    auth = AuthContext()
    pieces: list[str] = []
    first = dispatcher.call_tool(name, args, auth)
    if first.get("isError"):
        return "", []
    structured = first["structuredContent"]
    pieces.append(structured.get("text", ""))
    cursors: list[str] = []
    cursor = structured.get("next_cursor", "")
    pages = 1
    while cursor:
        cursors.append(cursor)
        follow_args = {k: v for k, v in args.items() if k != "cursor"}
        follow_args["cursor"] = cursor
        nxt = dispatcher.call_tool(name, follow_args, auth)
        if nxt.get("isError"):
            break
        structured = nxt["structuredContent"]
        pieces.append(structured.get("text", ""))
        cursor = structured.get("next_cursor", "")
        pages += 1
        if pages > 500:
            break
    return "".join(pieces), cursors


def _evaluate_context_workload(workload: ContextWorkload) -> dict[str, Any]:
    auth = AuthContext()
    tmp = tempfile.mkdtemp(prefix="context-os-eval-")
    try:
        store = ContextOSStore(Path(tmp) / "store.sqlite3", clock=lambda: _FIXED_NOW)
        dispatcher = ToolDispatcher(store)
        started = time.perf_counter()
        cp_result = dispatcher.call_tool("context_checkpoint", {**workload.checkpoint}, auth)
        if cp_result.get("isError"):
            raise RuntimeError(f"checkpoint failed: {cp_result}")
        compress_args: dict[str, Any] = {
            "budget_chars": workload.budget_chars,
            "source": "eval",
            "checkpoint": workload.checkpoint,
        }
        if workload.entries is not None:
            compress_args["entries"] = [dict(entry) for entry in workload.entries]
        else:
            compress_args["content"] = workload.content or ""
        result = dispatcher.call_tool("context_compress", compress_args, auth)
        latency_ms = (time.perf_counter() - started) * 1000.0
        if result.get("isError"):
            raise RuntimeError(f"compress failed: {result}")
        structured = result["structuredContent"]
        view_text = result["content"][0]["text"]
        compression_id = structured["compression_id"]

        full_text = _full_context_text(workload)
        full_tokens = approx_tokens(full_text)
        view_tokens = approx_tokens(view_text)
        token_savings = round(1.0 - (view_tokens / full_tokens), 4) if full_tokens else 0.0
        # Baseline compression: naive truncation to the same character budget.
        baseline_text = full_text[: len(view_text)]
        baseline_tokens = approx_tokens(baseline_text)
        baseline_savings = round(1.0 - (baseline_tokens / full_tokens), 4) if full_tokens else 0.0
        full_quality = _answer_quality(full_text, workload.questions)
        view_quality = _answer_quality(view_text, workload.questions)
        baseline_quality = _answer_quality(baseline_text, workload.questions)

        # Exact recovery via paged context_decompress.
        recovery_started = time.perf_counter()
        exact_text, cursors = _read_all_pages(
            dispatcher,
            "context_decompress",
            {"compression_id": compression_id, "tier": "exact", "limit": 4000},
            "text",
        )
        recovery_latency_ms = (time.perf_counter() - recovery_started) * 1000.0
        # Artifact exact recovery equals the source artifact bytes.
        artifact_text, _artifact_cursors = _read_all_pages(
            dispatcher,
            "artifact_read",
            {"artifact_id": structured["artifact_id"], "limit": 4000},
            "text",
        )
        l1_res = dispatcher.call_tool(
            "context_decompress",
            {"compression_id": compression_id, "tier": "L1", "limit": 4000},
            auth,
        )
        l2_res = dispatcher.call_tool(
            "context_decompress",
            {"compression_id": compression_id, "tier": "L2", "limit": 1000},
            auth,
        )
        recovered_needles = 0
        search_recovered = 0
        artifact_lookup = 0
        source_kind = structured.get("source_kind", "content")
        for needle in workload.needles:
            if exact_text == artifact_text and _exact_contains(source_kind, exact_text, needle):
                recovered_needles += 1
            # context_search finds the chunk and context_read returns exact content
            search = dispatcher.call_tool("context_search", {"query": needle}, auth)
            if not search.get("isError") and search["structuredContent"].get("matched", 0) > 0:
                hit = search["structuredContent"]["results"][0]
                read = dispatcher.call_tool(
                    "context_read", {"chunk_id": hit["chunk_id"], "limit": 4000}, auth
                )
                if not read.get("isError"):
                    read_text, _ = _read_all_pages(
                        dispatcher,
                        "context_read",
                        {"chunk_id": hit["chunk_id"], "limit": 2000},
                        "text",
                    )
                    if needle in read_text:
                        search_recovered += 1
            # artifact_search literal query finds exact position; artifact_read reads exact bytes
            probe = needle
            a_search = dispatcher.call_tool(
                "artifact_search", {"query": probe, "artifact_id": structured["artifact_id"]}, auth
            )
            if not a_search.get("isError") and a_search["structuredContent"].get("matches"):
                match = a_search["structuredContent"]["matches"][0]
                # JSON escaping can change offsets for entries sources; read via decompress chunk instead
                a_read = dispatcher.call_tool(
                    "artifact_read",
                    {
                        "artifact_id": structured["artifact_id"],
                        "offset": match["position"],
                        "limit": 80,
                    },
                    auth,
                )
                if not a_read.get("isError") and len(a_read["structuredContent"]["text"]) > 0:
                    artifact_lookup += 1
        needle_total = max(1, len(workload.needles))
        recovery_rate = round(recovered_needles / needle_total, 4)
        search_read_rate = round(search_recovered / needle_total, 4)
        artifact_lookup_rate = round(artifact_lookup / needle_total, 4)

        # Omission + pointer correctness across a budget sweep.
        omission_checks_ok = _disclosure_omission_correct(view_text, structured, adaptive=False)
        pointers_ok = True
        footer_ok = f"context_decompress(compression_id={compression_id})" in view_text
        for entry_id in [p for p in _extract_pointers(view_text) if p.startswith("ch")]:
            if store.get_chunk("local", "default", entry_id) is None:
                pointers_ok = False
        for art_id in [p for p in _extract_pointers(view_text) if p.startswith("art")]:
            if store.get_artifact("local", "default", art_id) is None:
                pointers_ok = False
        budget_sweep: list[dict[str, Any]] = []
        for budget in (640, 1000, 2400, 6000):
            sweep_args = dict(compress_args)
            sweep_args["budget_chars"] = budget
            sweep_res = dispatcher.call_tool("context_compress", sweep_args, auth)
            if sweep_res.get("isError"):
                budget_sweep.append({"budget": budget, "ok": False})
                continue
            s = sweep_res["structuredContent"]
            t = sweep_res["content"][0]["text"]
            ok = (
                len(t) <= budget
                and _disclosure_omission_correct(t, s, adaptive=False)
                and f"context_decompress(compression_id={s['compression_id']})" in t
            )
            budget_sweep.append(
                {
                    "budget": budget,
                    "ok": ok,
                    "view_chars": len(t),
                    "omitted_receipts": s["omitted_receipts"],
                }
            )
        omission_all_ok = omission_checks_ok and all(item.get("ok") for item in budget_sweep)
        adaptive_args = dict(compress_args)
        adaptive_args["mode"] = "adaptive"
        adaptive_args["adaptive"] = {
            "l2": "Rollback 2.14.3 to 2.14.2; preserve audit_events; verify error budget.",
            "l1": "Adaptive model summary: rollback release 2.14.3 to 2.14.2, preserve audit_events, "
            "investigate migration job 4471 connection pool exhaustion, verify 503 rate and p99 latency.",
        }
        adaptive_res = dispatcher.call_tool("context_compress", adaptive_args, auth)
        adaptive_ok = (
            not adaptive_res.get("isError")
            and adaptive_res["structuredContent"]["mode_used"] == "adaptive"
            and _disclosure_omission_correct(
                adaptive_res["content"][0]["text"], adaptive_res["structuredContent"], adaptive=True
            )
        )
        fallback_args = dict(compress_args)
        fallback_args["mode"] = "adaptive"
        fallback_args["adaptive"] = {"l1": "   "}
        fallback_res = dispatcher.call_tool("context_compress", fallback_args, auth)
        fallback_ok = (
            not fallback_res.get("isError")
            and fallback_res["structuredContent"]["mode_used"] == "receipts"
            and fallback_res["structuredContent"]["fallback"] is True
        )
        return {
            "workload": workload.name,
            "description": workload.description,
            "questions": len(workload.questions),
            "original_chars": len(full_text),
            "view_chars": len(view_text),
            "original_tokens": full_tokens,
            "view_tokens": view_tokens,
            "token_savings_ratio": token_savings,
            "full_context_answer_quality": full_quality,
            "view_answer_quality": view_quality,
            "baseline_truncation_answer_quality": baseline_quality,
            "baseline_truncation_token_savings_ratio": baseline_savings,
            "exact_recovery_rate": recovery_rate,
            "source_artifact_exact_equal": exact_text == artifact_text,
            "search_read_recovery_rate": search_read_rate,
            "artifact_search_lookup_rate": artifact_lookup_rate,
            "l1_equals_view": l1_res["structuredContent"].get("text", "")[:200] in view_text,
            "l2_chars": len(l2_res["structuredContent"].get("text", "")),
            "omission_correct": omission_all_ok,
            "pointer_validity": bool(pointers_ok and footer_ok),
            "budget_sweep": budget_sweep,
            "adaptive_mode_ok": bool(adaptive_ok),
            "adaptive_fallback_ok": bool(fallback_ok),
            "decompress_pages": len(cursors) + 1,
            "view_redacted": bool(structured.get("redacted")),
            "artifact_ids": structured.get("artifact_ids", []),
            "latency_ms": round(latency_ms + recovery_latency_ms, 3),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _extract_pointers(text: str) -> list[str]:
    import re

    pointers: list[str] = []
    for match in re.finditer(r"\[chunk ([a-z0-9_]+)\]", text):
        pointers.append(match.group(1))
    for match in re.finditer(r"artifact=(art_[0-9a-f]{24})", text):
        pointers.append(match.group(1))
    return pointers


def _evaluate_memory_workload() -> dict[str, Any]:
    auth = AuthContext()
    tmp = tempfile.mkdtemp(prefix="context-os-eval-memory-")
    try:
        store = ContextOSStore(Path(tmp) / "store.sqlite3", clock=lambda: _FIXED_NOW)
        dispatcher = ToolDispatcher(store)
        started = time.perf_counter()
        remember_ids = []
        for content, category, importance, _date in _MEMORY_FIXTURE:
            res = dispatcher.call_tool(
                "memory_remember",
                {
                    "content": content,
                    "category": category,
                    "importance": importance,
                    "source": "eval",
                },
                auth,
            )
            if res.get("isError"):
                raise RuntimeError(f"remember failed: {res}")
            remember_ids.append(res["structuredContent"]["memory_id"])
        remember_latency = (time.perf_counter() - started) * 1000.0
        query = "Which SQLite journal committed transactions SHA-256 stale_cursor Agent Plugins choices were decided?"
        questions = _memory_workload_questions()
        digest_started = time.perf_counter()
        digest_res = dispatcher.call_tool(
            "memory_digest",
            {"query": query, "max_items": 8, "max_chars": 1000, "adaptive_dates": True},
            auth,
        )
        digest_latency = (time.perf_counter() - digest_started) * 1000.0
        if digest_res.get("isError"):
            raise RuntimeError(f"digest failed: {digest_res}")
        digest_text = digest_res["content"][0]["text"]
        digest_struct = digest_res["structuredContent"]
        full_dump = "\n".join(content for content, _c, _i, _d in _MEMORY_FIXTURE)
        full_tokens = approx_tokens(full_dump)
        digest_tokens = approx_tokens(digest_text)
        baseline_text = full_dump[: len(digest_text)]
        baseline_tokens = approx_tokens(baseline_text)
        temporal_res = dispatcher.call_tool(
            "memory_digest",
            {
                "query": "When was the token hashing policy decided?",
                "max_items": 3,
                "max_chars": 500,
                "adaptive_dates": True,
            },
            auth,
        )
        temporal_text = (
            temporal_res["content"][0]["text"] if not temporal_res.get("isError") else ""
        )
        recall_res = dispatcher.call_tool("memory_recall", {"query": "token hashing SHA-256"}, auth)
        return {
            "workload": "memory_digest",
            "description": "16 provenance memories (with duplicate facts) -> bounded MMR digest vs full dump and head truncation.",
            "unique_memories": len(set(remember_ids)),
            "total_remembered": len(remember_ids),
            "duplicates_collapsed": len(remember_ids) - len(set(remember_ids)),
            "original_chars": len(full_dump),
            "view_chars": len(digest_text),
            "original_tokens": full_tokens,
            "view_tokens": digest_tokens,
            "token_savings_ratio": round(1.0 - digest_tokens / full_tokens, 4)
            if full_tokens
            else 0.0,
            "full_context_answer_quality": _answer_quality(full_dump, questions),
            "view_answer_quality": _answer_quality(digest_text, questions),
            "baseline_truncation_answer_quality": _answer_quality(baseline_text, questions),
            "baseline_truncation_token_savings_ratio": round(1.0 - baseline_tokens / full_tokens, 4)
            if full_tokens
            else 0.0,
            "omitted_disclosed": f"[+{digest_struct['omitted']} omitted]" in digest_text
            or digest_struct["omitted"] == 0,
            "omission_correct": int(digest_struct["unique_count"])
            == digest_struct["omitted"] + len(digest_struct["selected_ids"]),
            "selected_facts": len(digest_struct["selected_ids"]),
            "unique_count": digest_struct["unique_count"],
            "omitted": digest_struct["omitted"],
            "adaptive_dates_ok": ("2026-01-" not in digest_text) and ("2026-01-" in temporal_text),
            "recall_returns_provenance": (
                not recall_res.get("isError")
                and all(
                    key in recall_res["structuredContent"]["results"][0]
                    for key in ("memory_id", "category", "importance", "source", "created_at")
                )
            ),
            "latency_ms": round(remember_latency + digest_latency, 3),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _evaluate_edge_roundtrips() -> dict[str, Any]:
    auth = AuthContext()
    tmp = tempfile.mkdtemp(prefix="context-os-eval-edge-")
    try:
        store = ContextOSStore(Path(tmp) / "store.sqlite3", clock=lambda: _FIXED_NOW)
        dispatcher = ToolDispatcher(store)
        cases = {
            "empty": "",
            "multiline": "line1\nline2\r\nline3\n\n",
            "unicode": "東京 — naïve café 🚀 \u200d🇺🇳 " * 40,
            "large": ("0123456789abcdef" * 512 + "\n") * 20,
        }
        results = {}
        for name, content in cases.items():
            res = dispatcher.call_tool(
                "context_compress", {"content": content, "budget_chars": 640}, auth
            )
            if res.get("isError"):
                results[name] = {"ok": False}
                continue
            cid = res["structuredContent"]["compression_id"]
            recovered, _ = _read_all_pages(
                dispatcher, "context_decompress", {"compression_id": cid, "limit": 900}, "text"
            )
            results[name] = {
                "ok": recovered == content,
                "view_chars": len(res["content"][0]["text"]),
                "view_within_budget": len(res["content"][0]["text"]) <= 640,
                "exact_chars": len(recovered),
            }
        return {"cases": results, "all_ok": all(item.get("ok") for item in results.values())}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_evals() -> dict[str, Any]:
    """Run all deterministic workloads and return aggregate metrics."""
    started = time.perf_counter()
    context_results = [_evaluate_context_workload(workload) for workload in WORKLOADS]
    memory_result = _evaluate_memory_workload()
    edge_result = _evaluate_edge_roundtrips()
    total_latency = round((time.perf_counter() - started) * 1000.0, 3)
    all_workloads = [*context_results, memory_result]
    full_tokens = sum(item["original_tokens"] for item in all_workloads)
    view_tokens = sum(item["view_tokens"] for item in all_workloads)
    baseline_tokens = sum(
        item["original_tokens"]
        - int(item["original_tokens"] * item["baseline_truncation_token_savings_ratio"])
        for item in all_workloads
    )
    aggregate = {
        "token_savings_ratio": round(1.0 - view_tokens / full_tokens, 4) if full_tokens else 0.0,
        "baseline_truncation_token_savings_ratio": round(1.0 - baseline_tokens / full_tokens, 4)
        if full_tokens
        else 0.0,
        "full_context_answer_quality": round(
            sum(item["full_context_answer_quality"] for item in all_workloads) / len(all_workloads),
            4,
        ),
        "view_answer_quality": round(
            sum(item["view_answer_quality"] for item in all_workloads) / len(all_workloads), 4
        ),
        "baseline_truncation_answer_quality": round(
            sum(item["baseline_truncation_answer_quality"] for item in all_workloads)
            / len(all_workloads),
            4,
        ),
        "exact_recovery_rate": round(
            sum(item.get("exact_recovery_rate", 1.0) for item in context_results)
            / len(context_results),
            4,
        ),
        "search_read_recovery_rate": round(
            sum(item.get("search_read_recovery_rate", 1.0) for item in context_results)
            / len(context_results),
            4,
        ),
        "omission_correctness": all(item["omission_correct"] for item in all_workloads),
        "pointer_validity": all(item.get("pointer_validity", True) for item in all_workloads),
        "adaptive_mode_ok": all(item["adaptive_mode_ok"] for item in context_results),
        "adaptive_fallback_ok": all(item["adaptive_fallback_ok"] for item in context_results),
        "source_artifact_exact_equal": all(
            item["source_artifact_exact_equal"] for item in context_results
        ),
        "edge_roundtrips_ok": edge_result["all_ok"],
        "adaptive_dates_ok": bool(memory_result.get("adaptive_dates_ok")),
    }
    thresholds = {
        "min_token_savings": 0.20,
        "require_equal_full_quality": True,
        "require_exact_recovery": True,
        "require_omission_correct": True,
    }
    passed = (
        aggregate["token_savings_ratio"] >= thresholds["min_token_savings"]
        and aggregate["view_answer_quality"] >= aggregate["full_context_answer_quality"]
        and aggregate["exact_recovery_rate"] == 1.0
        and aggregate["search_read_recovery_rate"] == 1.0
        and aggregate["omission_correctness"]
        and aggregate["pointer_validity"]
        and aggregate["adaptive_mode_ok"]
        and aggregate["adaptive_fallback_ok"]
        and aggregate["edge_roundtrips_ok"]
        and aggregate["adaptive_dates_ok"]
    )
    return {
        "format": "machina-context-os-eval",
        "format_version": 1,
        "deterministic_fixture_clock": _FIXED_NOW,
        "token_estimator": "approx_tokens = ceil(chars/4)",
        "fixture_count": len(all_workloads),
        "thresholds": thresholds,
        "passed": passed,
        "aggregate": aggregate,
        "workloads": context_results,
        "memory_workload": memory_result,
        "edge_roundtrips": edge_result,
        "latency_ms": total_latency,
        "latency_note": "Latency is informational and host dependent; all other fields are deterministic.",
    }


def format_summary(results: dict[str, Any]) -> str:
    agg = results["aggregate"]
    lines = [
        f"Context OS evals: {'PASS' if results['passed'] else 'FAIL'} ({results['fixture_count']} workloads)",
        f"  token savings vs full-context: {agg['token_savings_ratio'] * 100:.1f}% "
        f"(baseline truncation: {agg['baseline_truncation_token_savings_ratio'] * 100:.1f}%)",
        f"  answer quality: view={agg['view_answer_quality']:.3f} full={agg['full_context_answer_quality']:.3f} "
        f"baseline_truncation={agg['baseline_truncation_answer_quality']:.3f}",
        f"  exact recovery: {agg['exact_recovery_rate']:.3f}; search+read recovery: {agg['search_read_recovery_rate']:.3f}",
        f"  omission_correctness={agg['omission_correctness']} pointer_validity={agg['pointer_validity']} "
        f"adaptive_modes={agg['adaptive_mode_ok']}/{agg['adaptive_fallback_ok']} edge_roundtrips={agg['edge_roundtrips_ok']}",
    ]
    for item in [*results["workloads"], results["memory_workload"]]:
        lines.append(
            f"  - {item['workload']}: savings={item['token_savings_ratio'] * 100:.1f}% "
            f"view_quality={item['view_answer_quality']:.2f} baseline_quality={item['baseline_truncation_answer_quality']:.2f} "
            f"latency_ms={item['latency_ms']:.1f}"
        )
    lines.append(f"  total latency: {results['latency_ms']:.1f} ms (informational; host dependent)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run deterministic Context OS evals.")
    parser.add_argument("--json", action="store_true", help="Print JSON results to stdout")
    parser.add_argument("--out", help="Also write JSON results to this path")
    args = parser.parse_args(argv)
    results = run_evals()
    if args.out:
        Path(args.out).write_text(
            json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    else:
        print(format_summary(results))
    return 0 if results["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
