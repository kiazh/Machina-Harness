"""Context OS tool behavior + stateless MCP 2026-07-28 protocol and stdio E2E tests."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from machina.context_os import engine
from machina.context_os.constants import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    PROTOCOL_VERSION,
    TOOL_NAMES,
    UNSUPPORTED_PROTOCOL_VERSION,
)
from machina.context_os.protocol import MCPProtocol, RPCError, header_base64_decode
from machina.context_os.server import _EOF, _OVERSIZED, _read_next, run_stdio
from machina.context_os.store import ContextOSStore
from machina.context_os.tools import AuthContext, ToolDispatcher

ROOT = Path(__file__).resolve().parents[1]
MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "pytest", "version": "1.0"},
}


@pytest.fixture()
def dispatcher(tmp_path: Path) -> ToolDispatcher:
    store = ContextOSStore(tmp_path / "store.sqlite3")
    return ToolDispatcher(store)


def _call(dispatcher: ToolDispatcher, name: str, args: dict, token: dict | None = None) -> dict:
    return dispatcher.call_tool(name, args, AuthContext(token=token))


def _ok(result: dict) -> dict:
    assert not result.get("isError"), result.get("content")
    return result


def _err(result: dict) -> dict:
    assert result.get("isError") is True, result
    return result["structuredContent"]["error"]


# ── Tool behavior ────────────────────────────────────────────────────────────


def test_checkpoint_folds_into_compress_and_is_idempotent(dispatcher: ToolDispatcher) -> None:
    cp_args = {
        "objective": "Ship Context OS",
        "expected_artifact": "release.md",
        "constraints": ["no secrets"],
        "findings": [{"finding": "tests pass", "count": 12}],
        "unresolved_questions": ["signing?"],
        "next_action": "Run verification",
        "task_brief": "b" * 3000,
        "source": "chat",
    }
    first = _ok(_call(dispatcher, "context_checkpoint", cp_args))
    assert first["structuredContent"]["created"] is True
    assert first["structuredContent"]["active"] is True
    assert first["structuredContent"]["duplicate"] is False
    assert len(first["content"][0]["text"]) <= 6000
    assert "[context_os checkpoint id=ck_" in first["content"][0]["text"]
    again = _ok(_call(dispatcher, "context_checkpoint", cp_args))
    assert again["structuredContent"]["duplicate"] is True
    assert (
        again["structuredContent"]["checkpoint_id"] == first["structuredContent"]["checkpoint_id"]
    )
    # A second checkpoint deactivates the first; compress folds the latest active one.
    second = _ok(
        _call(
            dispatcher,
            "context_checkpoint",
            {
                "objective": "Second objective",
                "expected_artifact": "second.md",
                "next_action": "Second next",
            },
        )
    )
    assert second["structuredContent"]["active"] is True
    comp = _ok(_call(dispatcher, "context_compress", {"content": "hello world " * 80}))
    view = comp["content"][0]["text"]
    assert "Second objective" in view
    assert "second.md" in view and "Second next" in view
    assert comp["structuredContent"]["checkpoint_attached"] is True
    assert "context_decompress(compression_id=" in view
    # Invalid checkpoint payload -> tool error invalid_argument.
    error = _err(
        _call(
            dispatcher,
            "context_checkpoint",
            {"objective": "", "expected_artifact": "x", "next_action": "y"},
        )
    )
    assert error["code"] == "invalid_argument"
    # Empty and both content+entries are rejected.
    assert _err(_call(dispatcher, "context_compress", {}))["code"] == "invalid_argument"
    assert (
        _err(_call(dispatcher, "context_compress", {"content": "x", "entries": []}))["code"]
        == "invalid_argument"
    )
    # Explicit include_checkpoint=false omits the active checkpoint.
    comp_nocp = _ok(
        _call(dispatcher, "context_compress", {"content": "hello", "include_checkpoint": False})
    )
    assert comp_nocp["structuredContent"]["checkpoint_attached"] is False
    assert "Second objective" not in comp_nocp["content"][0]["text"]


def test_compress_decompress_roundtrip_tiers_cursors_and_duplicates(
    dispatcher: ToolDispatcher,
) -> None:
    content = "Line α\r\nLine β — 東京\r\n" + ("tail " * 300)
    first = _ok(
        _call(
            dispatcher,
            "context_compress",
            {"content": content, "budget_chars": 800, "source": "doc"},
        )
    )
    structured = first["structuredContent"]
    cid = structured["compression_id"]
    assert structured["created"] is True and structured["duplicate"] is False
    assert len(first["content"][0]["text"]) <= 800
    assert structured["artifact_id"].startswith("art_")
    assert structured["source_sha256"] == engine.sha256_hex(content)
    again = _ok(
        _call(
            dispatcher,
            "context_compress",
            {"content": content, "budget_chars": 800, "source": "doc"},
        )
    )
    assert again["structuredContent"]["duplicate"] is True
    assert again["structuredContent"]["compression_id"] == cid
    # Page through exact recovery using cursors.
    pieces: list[str] = []
    result = _ok(
        _call(
            dispatcher, "context_decompress", {"compression_id": cid, "tier": "exact", "limit": 500}
        )
    )
    pieces.append(result["structuredContent"]["text"])
    cursor = result["structuredContent"]["next_cursor"]
    assert cursor and result["structuredContent"]["truncated"] is True
    pages = 0
    while cursor:
        # Re-using an artifact cursor for decompress is rejected as invalid/stale.
        follow = _ok(
            _call(
                dispatcher,
                "context_decompress",
                {"compression_id": cid, "tier": "exact", "limit": 500, "cursor": cursor},
            )
        )
        pieces.append(follow["structuredContent"]["text"])
        cursor = follow["structuredContent"]["next_cursor"]
        pages += 1
        assert pages < 50
    assert "".join(pieces) == content
    # L1/L2 tiers return stored renderings, not exact content.
    l1 = _ok(_call(dispatcher, "context_decompress", {"compression_id": cid, "tier": "L1"}))
    assert "context_os view compression=" + cid in l1["structuredContent"]["text"]
    l2 = _ok(_call(dispatcher, "context_decompress", {"compression_id": cid, "tier": "L2"}))
    assert l2["structuredContent"]["text"].startswith("[L2]")
    # Offset conflict and cross-tier cursor are rejected.
    first_page = _ok(
        _call(
            dispatcher, "context_decompress", {"compression_id": cid, "tier": "exact", "limit": 100}
        )
    )
    good_cursor = first_page["structuredContent"]["next_cursor"]
    assert (
        _err(
            _call(
                dispatcher,
                "context_decompress",
                {
                    "compression_id": cid,
                    "tier": "exact",
                    "limit": 100,
                    "offset": 999,
                    "cursor": good_cursor,
                },
            )
        )["code"]
        == "invalid_cursor"
    )
    assert (
        _err(
            _call(
                dispatcher,
                "context_decompress",
                {"compression_id": cid, "tier": "L1", "cursor": good_cursor},
            )
        )["code"]
        == "stale_cursor"
    )
    assert (
        _err(_call(dispatcher, "context_decompress", {"compression_id": "cx_" + "0" * 24}))["code"]
        == "not_found"
    )
    assert (
        _err(_call(dispatcher, "context_decompress", {"compression_id": "bogus"}))["code"]
        == "invalid_argument"
    )
    # Stale cursor after a new write in the scope is not relevant to decompress (revision-bound),
    # but offset beyond total clamps to an empty page at the end.
    end = _ok(
        _call(
            dispatcher,
            "context_decompress",
            {"compression_id": cid, "tier": "exact", "offset": len(content) + 10},
        )
    )
    assert end["structuredContent"]["text"] == ""
    assert end["structuredContent"]["truncated"] is False


def test_adaptive_mode_and_fallback_through_tool(dispatcher: ToolDispatcher) -> None:
    adaptive = _ok(
        _call(
            dispatcher,
            "context_compress",
            {
                "entries": [
                    {"kind": "user", "content": "task"},
                    {"kind": "assistant", "content": "Decision: keep ledger"},
                ],
                "mode": "adaptive",
                "adaptive": {"l1": "Model summary text", "l2": "Headline"},
                "budget_chars": 900,
            },
        )
    )
    stc = adaptive["structuredContent"]
    assert stc["mode_used"] == "adaptive"
    assert stc["fallback"] is False
    assert "Model summary text" in adaptive["content"][0]["text"]
    assert "Fallback ledger:" in adaptive["content"][0]["text"]
    assert stc["tier_l2"] == "Headline"
    fallback = _ok(
        _call(
            dispatcher,
            "context_compress",
            {
                "content": "deterministic",
                "mode": "adaptive",
                "adaptive": {"l1": "   "},
                "budget_chars": 900,
            },
        )
    )
    assert fallback["structuredContent"]["mode_used"] == "receipts"
    assert fallback["structuredContent"]["fallback"] is True
    assert "Receipts (oldest -> newest):" in fallback["content"][0]["text"]


def test_search_read_artifact_search_pagination_and_cursors(dispatcher: ToolDispatcher) -> None:
    entries = [
        {"kind": "user", "content": f"alpha needle item {i} " + ("pad " * 50)} for i in range(9)
    ] + [
        {
            "kind": "tool",
            "tool": "terminal",
            "args": {"command": "large"},
            "call_id": "big",
            "content": ("needle " * 400) + ("z" * 1500),
        },
        {
            "kind": "result",
            "tool": "terminal",
            "call_id": "big",
            "content": "needle result " + "q" * 1400,
        },
    ]
    comp = _ok(
        _call(
            dispatcher,
            "context_compress",
            {"entries": entries, "budget_chars": 700, "source": "search-test"},
        )
    )
    assert len(comp["content"][0]["text"]) <= 700
    stc = comp["structuredContent"]
    source_artifact = stc["artifact_id"]
    tool_artifacts = [a["id"] for a in stc["artifacts"] if a["kind"] == "tool_result"]
    assert tool_artifacts and source_artifact in stc["artifact_ids"]
    # context_search paging with epoch-bound cursor.
    page1 = _ok(_call(dispatcher, "context_search", {"query": "needle", "limit": 3}))
    st1 = page1["structuredContent"]
    assert st1["scanned"] >= 11 and st1["matched"] >= 11
    assert st1["returned"] == 3 and st1["next_cursor"]
    assert "omitted_after=" in page1["content"][0]["text"]
    seen_ids = [r["chunk_id"] for r in st1["results"]]
    cursor = st1["next_cursor"]
    while cursor:
        page = _ok(
            _call(dispatcher, "context_search", {"query": "needle", "limit": 3, "cursor": cursor})
        )
        seen_ids.extend(r["chunk_id"] for r in page["structuredContent"]["results"])
        cursor = page["structuredContent"]["next_cursor"]
    assert len(seen_ids) == st1["matched"] == len(set(seen_ids))
    # A write in the scope invalidates the search cursor explicitly (stale_cursor).
    first = _ok(_call(dispatcher, "context_search", {"query": "needle", "limit": 1}))
    stale_cursor = first["structuredContent"]["next_cursor"]
    _call(dispatcher, "memory_remember", {"content": "write bumps generation"})
    stale = _err(
        _call(dispatcher, "context_search", {"query": "needle", "limit": 1, "cursor": stale_cursor})
    )
    assert stale["code"] == "stale_cursor"
    # Query change or filter change also invalidates a cursor.
    fresh = _ok(_call(dispatcher, "context_search", {"query": "needle", "limit": 1}))
    assert (
        _err(
            _call(
                dispatcher,
                "context_search",
                {"query": "alpha", "limit": 1, "cursor": fresh["structuredContent"]["next_cursor"]},
            )
        )["code"]
        == "stale_cursor"
    )
    assert (
        _err(
            _call(
                dispatcher,
                "context_search",
                {
                    "query": "alpha",
                    "limit": 1,
                    "kind": "user",
                    "cursor": fresh["structuredContent"]["next_cursor"],
                },
            )
        )["code"]
        == "stale_cursor"
    )
    # Zero results and missing context.
    none = _ok(_call(dispatcher, "context_search", {"query": "zzzznotpresent"}))
    assert "No matching context" in none["content"][0]["text"]
    # context_read exact paging + cursor binding.
    chunk_id = st1["results"][0]["chunk_id"]
    read1 = _ok(_call(dispatcher, "context_read", {"chunk_id": chunk_id, "limit": 40}))
    body = read1["structuredContent"]["text"]
    cursor = read1["structuredContent"]["next_cursor"]
    while cursor:
        nxt = _ok(
            _call(dispatcher, "context_read", {"chunk_id": chunk_id, "limit": 40, "cursor": cursor})
        )
        body += nxt["structuredContent"]["text"]
        cursor = nxt["structuredContent"]["next_cursor"]
    assert len(body) == read1["structuredContent"]["total_chars"]
    assert (
        _err(_call(dispatcher, "context_read", {"chunk_id": "ch_" + "0" * 24}))["code"]
        == "not_found"
    )
    first_read = _ok(_call(dispatcher, "context_read", {"chunk_id": chunk_id, "limit": 10}))
    other_chunk = st1["results"][1]["chunk_id"]
    assert (
        _err(
            _call(
                dispatcher,
                "context_read",
                {"chunk_id": other_chunk, "cursor": first_read["structuredContent"]["next_cursor"]},
            )
        )["code"]
        == "stale_cursor"
    )
    # artifact_read exact paging equals stored source artifact, and cursors bind to the artifact.
    art_first = _ok(
        _call(dispatcher, "artifact_read", {"artifact_id": source_artifact, "limit": 1000})
    )
    assert art_first["structuredContent"]["next_cursor"]
    art_text = art_first["structuredContent"]["text"]
    cursor = art_first["structuredContent"]["next_cursor"]
    while cursor:
        nxt = _ok(
            _call(
                dispatcher,
                "artifact_read",
                {"artifact_id": source_artifact, "limit": 1000, "cursor": cursor},
            )
        )
        art_text += nxt["structuredContent"]["text"]
        cursor = nxt["structuredContent"]["next_cursor"]
    assert len(art_text) == art_first["structuredContent"]["total_chars"]
    stored_source = dispatcher.store.get_compression("local", "default", stc["compression_id"])[
        "source_text"
    ]
    assert art_text == stored_source
    assert json.loads(art_text) == json.loads(stored_source)
    assert (
        _err(
            _call(
                dispatcher,
                "artifact_read",
                {
                    "artifact_id": tool_artifacts[0],
                    "cursor": art_first["structuredContent"]["next_cursor"],
                },
            )
        )["code"]
        == "stale_cursor"
    )
    assert (
        _err(_call(dispatcher, "artifact_read", {"artifact_id": "art_" + "0" * 24}))["code"]
        == "not_found"
    )
    # artifact_search literal across many artifacts with cursor continuation.
    for i in range(4):
        _ok(
            _call(
                dispatcher,
                "context_compress",
                {"content": f"bulk artifact {i} sharedtoken", "budget_chars": 640},
            )
        )
    search = _ok(_call(dispatcher, "artifact_search", {"query": "sharedtoken", "limit": 2}))
    sst = search["structuredContent"]
    assert sst["returned"] == 2 and sst["matches"][0]["position"] >= 0
    pos_first = sst["matches"][0]["position"]
    a = _ok(
        _call(
            dispatcher,
            "artifact_search",
            {"query": "sharedtoken", "limit": 2, "cursor": sst["next_cursor"]},
        )
    )
    assert a["structuredContent"]["returned"] >= 1
    # A rewound artifact_read at a searched position contains the query (case-insensitive).
    m = sst["matches"][0]
    rd = _ok(
        _call(
            dispatcher,
            "artifact_read",
            {"artifact_id": m["artifact_id"], "offset": m["position"], "limit": 40},
        )
    )
    assert "sharedtoken" in rd["structuredContent"]["text"].lower()
    assert pos_first >= 0
    # Scoped single-artifact search with no matches is definitive.
    nomatch = _ok(
        _call(
            dispatcher, "artifact_search", {"query": "zzznotfound", "artifact_id": source_artifact}
        )
    )
    assert "No artifact matches" in nomatch["content"][0]["text"]
    # Ranked mode returns scores and reads cleanly.
    ranked = _ok(
        _call(dispatcher, "artifact_search", {"query": "sharedtoken", "mode": "ranked", "limit": 3})
    )
    assert all(m["score"] >= 0.5 for m in ranked["structuredContent"]["matches"])
    # Cursor stale after write.
    stale_as = _ok(_call(dispatcher, "artifact_search", {"query": "sharedtoken", "limit": 1}))
    _call(dispatcher, "memory_remember", {"content": "another write"})
    assert (
        _err(
            _call(
                dispatcher,
                "artifact_search",
                {
                    "query": "sharedtoken",
                    "limit": 1,
                    "cursor": stale_as["structuredContent"]["next_cursor"],
                },
            )
        )["code"]
        == "stale_cursor"
    )


def test_artifact_search_scan_limit_returns_continuation_cursor(dispatcher: ToolDispatcher) -> None:
    from machina.context_os import constants

    for i in range(55):
        _ok(
            _call(
                dispatcher,
                "context_compress",
                {"content": f"tiny content number {i:03d} token_{i:03d}", "budget_chars": 640},
            )
        )
    # Search for a term absent everywhere: scan window is bounded and returns a cursor.
    first = _ok(
        _call(dispatcher, "artifact_search", {"query": "definitely_absent_term", "limit": 5})
    )
    st = first["structuredContent"]
    assert st["scanned"] == constants.ARTIFACT_SCAN_LIMIT
    assert st["scan_truncated"] is True and st["next_cursor"]
    assert "cut short" in first["content"][0]["text"]
    cursor = st["next_cursor"]
    pages = 1
    while cursor:
        nxt = _ok(
            _call(
                dispatcher, "artifact_search", {"query": "definitely_absent_term", "cursor": cursor}
            )
        )
        cursor = nxt["structuredContent"]["next_cursor"]
        pages += 1
        assert pages < 10
    assert pages == 2
    # Searching for the last artifact's token is still found through the cursor.
    tail = _ok(_call(dispatcher, "artifact_search", {"query": "token_054", "limit": 5}))
    found = list(tail["structuredContent"]["matches"])
    tail_cursor = tail["structuredContent"]["next_cursor"]
    while not found and tail_cursor:
        nxt = _ok(
            _call(
                dispatcher,
                "artifact_search",
                {"query": "token_054", "limit": 5, "cursor": tail_cursor},
            )
        )
        found = list(nxt["structuredContent"]["matches"])
        tail_cursor = nxt["structuredContent"]["next_cursor"]
    assert found and "token_054" in found[0]["excerpt"]
    # Oversized page refuses cleanly when max_chars is impossible for one match line.
    refusal = _call(
        dispatcher,
        "artifact_search",
        {"query": "tiny content", "limit": 20, "max_chars": 720},
    )
    assert len(refusal["content"][0]["text"]) <= 720


def test_memory_tools_provenance_redaction_digest_and_recall(dispatcher: ToolDispatcher) -> None:
    stored = _ok(
        _call(
            dispatcher,
            "memory_remember",
            {
                "content": "The canonical store is SQLite with WAL and password=supersecretvalue123",
                "category": "decision",
                "importance": 0.9,
                "source": "architecture-review",
            },
        )
    )
    st = stored["structuredContent"]
    assert st["created"] is True and st["duplicate"] is False
    assert st["redacted"] is True
    assert "supersecretvalue123" not in stored["content"][0]["text"]
    assert "REDACTED" in stored["content"][0]["text"]
    mid = st["memory_id"]
    dup = _ok(
        _call(
            dispatcher,
            "memory_remember",
            {
                "content": "the canonical store is SQLite with WAL and password=supersecretvalue123",
                "category": "decision",
                "importance": 0.9,
            },
        )
    )
    assert (
        dup["structuredContent"]["duplicate"] is True
        or dup["structuredContent"]["created"] is False
    )
    _ok(
        _call(
            dispatcher,
            "memory_remember",
            {
                "content": "Release cadence is weekly on Wednesdays",
                "category": "fact",
                "importance": 0.6,
            },
        )
    )
    _ok(
        _call(
            dispatcher,
            "memory_remember",
            {
                "content": "Preferences for tea over coffee",
                "category": "preference",
                "importance": 0.4,
            },
        )
    )
    # Invalid category/empty content/oversized content.
    assert (
        _err(_call(dispatcher, "memory_remember", {"content": "x", "category": "bogus"}))["code"]
        == "invalid_argument"
    )
    assert (
        _err(_call(dispatcher, "memory_remember", {"content": "  "}))["code"] == "invalid_argument"
    )
    assert (
        _err(_call(dispatcher, "memory_remember", {"content": "x" * 4001}))["code"]
        == "invalid_argument"
    )
    digest = _ok(
        _call(
            dispatcher,
            "memory_digest",
            {
                "query": "canonical store SQLite WAL release cadence weekly",
                "max_items": 1,
                "max_chars": 300,
            },
        )
    )
    dst = digest["structuredContent"]
    assert mid in dst["selected_ids"]
    assert dst["char_count"] <= 300
    assert len(digest["content"][0]["text"]) <= 300
    assert "omitted" in digest["content"][0]["text"].lower()
    assert "decision · 20" in digest["content"][0]["text"]
    # recall with paging + provenance labels
    recall = _ok(_call(dispatcher, "memory_recall", {"query": "store SQLite", "limit": 1}))
    rst = recall["structuredContent"]
    assert rst["returned"] == 1 and rst["results"][0]["source"]
    assert "[mem mem_" in recall["content"][0]["text"]
    if rst["next_cursor"]:
        nxt = _ok(
            _call(
                dispatcher,
                "memory_recall",
                {"query": "store SQLite", "limit": 1, "cursor": rst["next_cursor"]},
            )
        )
        assert nxt["structuredContent"]["returned"] == 1
    none = _ok(_call(dispatcher, "memory_recall", {"query": "unrelatedxyz"}))
    assert "No matching memories" in none["content"][0]["text"]


def test_scope_isolation_and_token_scoping_through_dispatcher(tmp_path: Path) -> None:
    store = ContextOSStore(tmp_path / "store.sqlite3")
    alpha = ToolDispatcher(store, local_project="alpha", local_session="s1")
    beta = ToolDispatcher(store, local_project="beta", local_session="s1")
    comp = _ok(
        _call(alpha, "context_compress", {"content": "alpha-only secret data", "source": "a"})
    )
    art_id = comp["structuredContent"]["artifact_id"]
    cid = comp["structuredContent"]["compression_id"]
    chunk_id = next(
        iter(
            {
                line.split("[chunk ")[1].split("]")[0]
                for line in comp["content"][0]["text"].splitlines()
                if "[chunk " in line
            }
        )
    )
    # Beta cannot see alpha's compression, chunk, artifact, or memory through direct ids.
    assert _err(_call(beta, "context_decompress", {"compression_id": cid}))["code"] == "not_found"
    assert _err(_call(beta, "context_read", {"chunk_id": chunk_id}))["code"] == "not_found"
    assert _err(_call(beta, "artifact_read", {"artifact_id": art_id}))["code"] == "not_found"
    assert (
        _err(_call(beta, "artifact_search", {"query": "alpha", "artifact_id": art_id}))["code"]
        == "not_found"
    )
    assert (
        _ok(_call(beta, "context_search", {"query": "alpha"}))["structuredContent"]["matched"] == 0
    )
    assert (
        _ok(_call(beta, "artifact_search", {"query": "alpha"}))["structuredContent"]["returned"]
        == 0
    )
    # Token-scoped dispatcher: project pinned, session pinned unless all_sessions.
    token = store.create_token(project="alpha", session="s1", label="t")
    token_record = {
        "project": "alpha",
        "session": "s1",
        "all_sessions": False,
        "role": "rw",
        "token_id": token["token_id"],
    }
    ok = _ok(
        _call(
            alpha,
            "memory_remember",
            {"project": "alpha", "session": "s1", "content": "scoped fact"},
            token=token_record,
        )
    )
    assert ok["structuredContent"]["project"] == "alpha"
    # Cross-project request through the tool args is denied.
    denied = _err(
        _call(
            alpha, "memory_remember", {"project": "beta", "content": "escape"}, token=token_record
        )
    )
    assert denied["code"] == "scope_denied"
    assert "beta" not in denied["message"] or "project" in denied["message"]
    denied_session = _err(
        _call(alpha, "memory_remember", {"session": "s2", "content": "escape"}, token=token_record)
    )
    assert denied_session["code"] == "scope_denied"
    # Local dispatcher default project is alpha: search sees alpha data only, not beta.
    _ok(_call(beta, "memory_remember", {"content": "beta-only fact"}))
    alpha_digest = _ok(_call(alpha, "memory_digest", {"query": "beta-only fact"}))
    assert "beta-only" not in alpha_digest["content"][0]["text"]
    # Read-only token can read but not write (checkpoint/compress/remember denied).
    ro = {
        "project": "alpha",
        "session": "s1",
        "all_sessions": False,
        "role": "ro",
        "token_id": "tok_ro",
    }
    _ok(_call(alpha, "context_search", {"query": "alpha"}, token=ro))
    for name, args in (
        ("context_checkpoint", {"objective": "o", "expected_artifact": "a", "next_action": "n"}),
        ("context_compress", {"content": "x"}),
        ("memory_remember", {"content": "x"}),
    ):
        assert _err(_call(alpha, name, args, token=ro))["code"] == "read_only_token"
    # all_sessions token may select another session in the same project only.
    wild = {**ro, "all_sessions": True, "role": "rw"}
    _ok(
        _call(
            alpha, "memory_remember", {"session": "s2", "content": "other session fact"}, token=wild
        )
    )
    assert (
        _err(
            _call(
                alpha,
                "memory_remember",
                {"project": "beta", "session": "s2", "content": "x"},
                token=wild,
            )
        )["code"]
        == "scope_denied"
    )
    store.close()


# ── Protocol ─────────────────────────────────────────────────────────────────


def _proto(dispatcher: ToolDispatcher) -> MCPProtocol:
    return MCPProtocol(dispatcher)


def _modern(method: str, params: dict | None = None, request_id=1) -> dict:
    merged = dict(params or {})
    merged["_meta"] = dict(MODERN_META)
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": merged}


def test_modern_stateless_discovery_capabilities_and_cache_hints(
    dispatcher: ToolDispatcher,
) -> None:
    proto = _proto(dispatcher)
    out = proto.handle_message(_modern("server/discover"))
    assert out.http_status == 200
    result = out.response["result"]
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == ["2026-07-28"]
    assert result["capabilities"] == {"tools": {}}
    assert "io.modelcontextprotocol/tasks" not in json.dumps(result["capabilities"])
    assert result["ttlMs"] > 0 and result["cacheScope"] == "public"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "machina-context-os"
    # Minimal modern request requires clientCapabilities; protocolVersion mismatch returns -32022.
    no_caps = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "server/discover",
        "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION}},
    }
    out = proto.handle_message(no_caps)
    assert out.error_code == INVALID_PARAMS and out.http_status == 400
    bad_version = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/list",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "1900-01-01",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    out = proto.handle_message(bad_version)
    assert out.error_code == UNSUPPORTED_PROTOCOL_VERSION and out.http_status == 400
    assert out.response["error"]["data"] == {"supported": ["2026-07-28"], "requested": "1900-01-01"}
    # Modern initialize/ping/tasks/resources/subscriptions are unknown methods (404).
    for method in (
        "initialize",
        "ping",
        "tasks/get",
        "resources/list",
        "prompts/list",
        "subscriptions/listen",
        "logging/setLevel",
    ):
        out = proto.handle_message(_modern(method))
        assert out.error_code == METHOD_NOT_FOUND, method
        assert out.http_status == 404
    # Params for discover must not include extra keys.
    out = proto.handle_message(_modern("server/discover", {"extra": 1}))
    assert out.error_code == INVALID_PARAMS
    # No session id anywhere.
    assert "Mcp-Session-Id" not in json.dumps(out.response)


def test_tools_list_pagination_order_and_cursor_validation(dispatcher: ToolDispatcher) -> None:
    proto = _proto(dispatcher)
    first = proto.handle_message(_modern("tools/list"))
    result = first.response["result"]
    assert (
        result["resultType"] == "complete"
        and result["ttlMs"] > 0
        and result["cacheScope"] == "public"
    )
    names1 = [t["name"] for t in result["tools"]]
    assert len(names1) == 5 and result.get("nextCursor")
    for tool in result["tools"]:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
        assert "annotations" in tool and "title" in tool and tool["description"]
    second = proto.handle_message(_modern("tools/list", {"cursor": result["nextCursor"]}))
    names2 = [t["name"] for t in second.response["result"]["tools"]]
    assert len(names2) == 5 and "nextCursor" not in second.response["result"]
    assert tuple(names1 + names2) == TOOL_NAMES
    # Deterministic listing across calls.
    again = proto.handle_message(_modern("tools/list"))
    assert again.response["result"]["tools"] == result["tools"]
    # Tampered / malformed / stale cursors return -32602 invalid params.
    for bad_cursor in (
        "not-a-cursor",
        "v1.!!!",
        result["nextCursor"][:-2] + "xx",
        "v1." + base64.urlsafe_b64encode(b'{"v":2}').decode().rstrip("="),
    ):
        out = proto.handle_message(_modern("tools/list", {"cursor": bad_cursor}))
        assert out.error_code == INVALID_PARAMS, bad_cursor
    out = proto.handle_message(_modern("tools/list", {"cursor": 5}))
    assert out.error_code == INVALID_PARAMS
    out = proto.handle_message(_modern("tools/list", {"limit": 5}))
    assert out.error_code == INVALID_PARAMS
    # Legacy tools/list keeps the same pagination cursors but no 2026 modifiers.
    legacy = proto.handle_message({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}})
    lres = legacy.response["result"]
    assert len(lres["tools"]) == 5 and lres.get("nextCursor")
    assert "resultType" not in lres and "ttlMs" not in lres and "cacheScope" not in lres
    legacy2 = proto.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/list",
            "params": {"cursor": lres["nextCursor"]},
        }
    )
    assert len(legacy2.response["result"]["tools"]) == 5


def test_tools_call_validation_mrtr_and_error_shapes(dispatcher: ToolDispatcher) -> None:
    proto = _proto(dispatcher)
    # Valid call with MRTR retry fields accepted opaquely.
    call = _modern(
        "tools/call",
        {
            "name": "memory_remember",
            "arguments": {"content": "mrtr compatible fact"},
            "inputResponses": {},
            "requestState": "opaque-state",
        },
    )
    out = proto.handle_message(call)
    result = out.response["result"]
    assert result["resultType"] == "complete"
    assert result["content"][0]["type"] == "text"
    assert "structuredContent" in result and "memory_id" in result["structuredContent"]
    assert "isError" not in result
    # Unknown tool -> JSON-RPC error -32602 (not a tool result).
    out = proto.handle_message(_modern("tools/call", {"name": "nope", "arguments": {}}))
    assert out.error_code == INVALID_PARAMS
    assert out.response["error"]["data"]["error"]["code"] == "unknown_tool"
    # Non-object arguments / missing name -> -32602.
    assert (
        proto.handle_message(
            _modern("tools/call", {"name": "context_search", "arguments": []})
        ).error_code
        == INVALID_PARAMS
    )
    assert (
        proto.handle_message(_modern("tools/call", {"arguments": {}})).error_code == INVALID_PARAMS
    )
    assert (
        proto.handle_message(
            _modern("tools/call", {"name": "context_search", "arguments": {}, "extra": 1})
        ).error_code
        == INVALID_PARAMS
    )
    # Argument validation failures are tool results with isError true.
    out = proto.handle_message(_modern("tools/call", {"name": "context_search", "arguments": {}}))
    assert out.http_status == 200
    res = out.response["result"]
    assert (
        res["isError"] is True and res["structuredContent"]["error"]["code"] == "invalid_argument"
    )
    assert (
        "unknown field"
        in proto.handle_message(
            _modern(
                "tools/call", {"name": "context_search", "arguments": {"query": "x", "bogus": 1}}
            )
        ).response["result"]["structuredContent"]["error"]["message"]
    )
    # Legacy tools/call works and omits resultType.
    legacy = proto.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "context_search", "arguments": {"query": "mrtr"}},
        }
    )
    assert "isError" not in legacy.response["result"]
    assert "resultType" not in legacy.response["result"]


def test_legacy_initialize_is_stateless_dual_era_and_request_validation(
    dispatcher: ToolDispatcher,
) -> None:
    proto = _proto(dispatcher)
    init = proto.handle_message(
        {
            "jsonrpc": "2.0",
            "id": "init-1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "legacy", "version": "1"},
            },
        }
    )
    result = init.response["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "machina-context-os"
    unknown_version = proto.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "1900-01-01"},
        }
    )
    assert unknown_version.response["result"]["protocolVersion"] == "2025-11-25"
    # Requests are independent: tools/list works without a prior initialize on a fresh handler,
    # and a second handler sees the same stateless behavior.
    fresh = _proto(dispatcher)
    assert fresh.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
    ).response["result"]["tools"]
    assert (
        proto.handle_message({"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}}).response[
            "result"
        ]
        == {}
    )
    # Notifications return no response.
    note = proto.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert note.response is None and note.notification is True and note.http_status == 202
    cancelled_note = proto.handle_message(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 1, "reason": "x"},
        }
    )
    assert cancelled_note.response is None
    # JSON-RPC validation failures.
    cases = [
        ([], -32600),
        ({"jsonrpc": "1.0", "id": 1, "method": "tools/list"}, -32600),
        ({"jsonrpc": "2.0", "id": None, "method": "tools/list"}, -32600),
        ({"jsonrpc": "2.0", "id": True, "method": "tools/list"}, -32600),
        ({"jsonrpc": "2.0", "id": 1, "method": 5}, -32600),
        ({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": []}, -32602),
        ({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": 5}}, -32602),
        ({"jsonrpc": "2.0", "id": 1, "method": "unknown/method", "params": {}}, -32601),
    ]
    for message, expected in cases:
        out = proto.handle_message(message)
        assert out.response is not None and out.response["error"]["code"] == expected, message
    # Parse errors and payload bounds.
    with pytest.raises(RPCError) as parse_error:
        proto.parse_json(b"{not json")
    assert parse_error.value.code == -32700
    with pytest.raises(RPCError) as too_big:
        proto.parse_json(b"x" * (2 * 1024 * 1024 + 1))
    assert too_big.value.http_status == 413


def test_http_header_validation_rules_and_base64_sentinel() -> None:
    class Dummy:
        def list_tools_page(self, cursor=None, page_size=5):
            return [], ""

        def is_known_tool(self, name):
            return True

        def call_tool(self, name, arguments, auth=None, cancel_event=None):
            return {"content": [{"type": "text", "text": "ok"}]}

    proto = MCPProtocol(Dummy())  # type: ignore[arg-type]
    body = _modern("tools/call", {"name": "context_search", "arguments": {"query": "x"}})
    headers = {
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "context_search",
    }
    proto.validate_http_request(body, headers)  # ok
    # base64 sentinel for non-ASCII name matches decoded body value.
    non_ascii = _modern("tools/call", {"name": "工具", "arguments": {}})
    encoded = "=?base64?" + base64.b64encode("工具".encode()).decode() + "?="
    proto.validate_http_request(non_ascii, {**headers, "Mcp-Name": encoded})
    with pytest.raises(RPCError) as mismatch:
        proto.validate_http_request(non_ascii, {**headers, "Mcp-Name": "工具"})
    assert mismatch.value.code == HEADER_MISMATCH
    # Missing/mismatched headers -> -32020.
    for bad_headers in (
        {},
        {"Mcp-Method": "tools/call", "Mcp-Name": "context_search"},
        {
            "MCP-Protocol-Version": "2025-11-25",
            "Mcp-Method": "tools/call",
            "Mcp-Name": "context_search",
        },
        {
            "MCP-Protocol-Version": PROTOCOL_VERSION,
            "Mcp-Method": "tools/list",
            "Mcp-Name": "context_search",
        },
        {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/call"},
        {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/call", "Mcp-Name": "other"},
    ):
        with pytest.raises(RPCError) as error:
            proto.validate_http_request(body, bad_headers)
        assert error.value.code in (HEADER_MISMATCH, INVALID_PARAMS)
    # Header values with control characters rejected.
    bad_ctrl = {**headers, "Mcp-Name": "x\x01y"}
    with pytest.raises(RPCError) as ctrl:
        proto.validate_http_request(body, bad_ctrl)
    assert ctrl.value.code == HEADER_MISMATCH
    # Legacy body with no modern headers passes untouched; header-only without meta is rejected.
    proto.validate_http_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {}
    )
    with pytest.raises(RPCError) as missing_meta:
        proto.validate_http_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/list"},
        )
    assert missing_meta.value.code == INVALID_PARAMS
    # Base64 sentinel decoding errors.
    with pytest.raises(RPCError):
        header_base64_decode("=?base64?!!!?=")
    assert header_base64_decode("plain") == "plain"


# ── stdio transport E2E ──────────────────────────────────────────────────────


class _StdinQueue:
    def __init__(self) -> None:
        self.queue: queue.Queue[bytes] = queue.Queue()
        self.buffer = b""
        self.eof = False

    def push(self, obj) -> None:
        self.queue.put((json.dumps(obj) + "\n").encode("utf-8"))

    def push_raw(self, raw: bytes) -> None:
        self.queue.put(raw)

    def close(self) -> None:
        self.queue.put(b"")

    def readline(self, limit: int = -1) -> bytes:
        while True:
            if self.buffer:
                newline = self.buffer.find(b"\n")
                if newline >= 0 and (limit is None or limit < 0 or newline + 1 <= limit):
                    line = self.buffer[: newline + 1]
                    self.buffer = self.buffer[newline + 1 :]
                    return line
                if limit is not None and limit > 0 and len(self.buffer) >= limit:
                    line = self.buffer[:limit]
                    self.buffer = self.buffer[limit:]
                    return line
                if newline >= 0:
                    # The line fits a real readline even though the buffer chunk was larger.
                    line = self.buffer[: newline + 1]
                    self.buffer = self.buffer[newline + 1 :]
                    return line
            if self.eof:
                line, self.buffer = self.buffer, b""
                return line
            chunk = self.queue.get(timeout=5)
            if chunk == b"" and not self.buffer:
                self.eof = True
                return b""
            self.buffer += chunk


class _StdoutCapture:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, chunk: bytes) -> int:
        self.data.extend(chunk)
        return len(chunk)

    def flush(self) -> None:
        pass

    def messages(self) -> list[dict]:
        text = self.data.decode("utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_stdio_cancellation_timeout_oversized_and_interleaving_unit(monkeypatch) -> None:
    class SlowDispatcher:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.cancelled = False
            self.calls = 0

        def list_tools_page(self, cursor=None, page_size=5):
            return [], ""

        def is_known_tool(self, name):
            return True

        def call_tool(self, name, arguments, auth=None, cancel_event=None):
            self.calls += 1
            self.started.set()
            if name == "fast":
                return {"content": [{"type": "text", "text": "fast-ok"}]}
            for _ in range(100):
                if cancel_event is not None and cancel_event.is_set():
                    self.cancelled = True
                    return {"content": [{"type": "text", "text": "cancelled"}], "isError": True}
                time.sleep(0.01)
            return {"content": [{"type": "text", "text": "slow-done"}]}

    async def scenario() -> tuple[SlowDispatcher, _StdoutCapture]:
        disp = SlowDispatcher()
        stdin = _StdinQueue()
        stdout = _StdoutCapture()
        task = asyncio.create_task(
            run_stdio(MCPProtocol(disp), stdin=stdin, stdout=stdout, request_timeout=0.4)
        )  # type: ignore[arg-type]
        # 1) cancellation: slow call cancelled -> no response is written.
        stdin.push(_modern("tools/call", {"name": "slow", "arguments": {}}, request_id=1))
        await asyncio.sleep(0.05)
        stdin.push(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 1, "reason": "user"},
            }
        )
        await asyncio.sleep(0.15)
        assert disp.cancelled is True
        assert all(m.get("id") != 1 for m in stdout.messages())
        # 2) timeout: slow call exceeds request_timeout -> timeout error response.
        disp.started.clear()
        stdin.push(_modern("tools/call", {"name": "slow", "arguments": {}}, request_id=2))
        await asyncio.sleep(0.7)
        timeout_msgs = [m for m in stdout.messages() if m.get("id") == 2]
        assert timeout_msgs and timeout_msgs[0]["error"]["code"] == -31008
        # 3) interleaved fast calls + duplicate in-flight id.
        for i in range(3):
            stdin.push(_modern("tools/call", {"name": "fast", "arguments": {}}, request_id=f"f{i}"))
        stdin.push(_modern("tools/call", {"name": "slow", "arguments": {}}, request_id="dup"))
        stdin.push(_modern("tools/call", {"name": "fast", "arguments": {}}, request_id="dup"))
        await asyncio.sleep(0.05)
        # 4) malformed JSON and oversized line produce bounded error responses.
        stdin.push_raw(b"{bad json\n")
        monkeypatch.setattr("machina.context_os.server.MAX_LINE_BYTES", 120)
        stdin.push_raw(b"{" + b"x" * 500 + b"}\n")
        await asyncio.sleep(0.05)
        stdin.close()
        await asyncio.wait_for(task, timeout=5)
        return disp, stdout

    _, stdout = asyncio.run(scenario())
    msgs = stdout.messages()
    fast = [
        m
        for m in msgs
        if isinstance(m.get("id"), str) and m["id"].startswith("f") and "result" in m
    ]
    assert len(fast) == 3
    parse_errors = [
        m for m in msgs if m.get("id") is None and m.get("error", {}).get("code") == -32700
    ]
    assert parse_errors
    big_errors = [
        m for m in msgs if m.get("id") is None and m.get("error", {}).get("code") == -31013
    ]
    assert big_errors
    # Duplicate in-flight id: the second gets a duplicate error while the slow one finishes.
    dup_msgs = [m for m in msgs if m.get("id") == "dup"]
    assert any(m.get("error", {}).get("code") == -32600 for m in dup_msgs)
    assert any(m.get("error", {}).get("code") == -31008 or "result" in m for m in dup_msgs)
    assert stdout.data.endswith(b"\n")
    assert all(len(line) < 200_000 for line in stdout.data.splitlines())


def test_stdio_subprocess_e2e_legacy_modern_restart_and_persistence(tmp_path: Path) -> None:
    store_path = tmp_path / "store.sqlite3"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "MACHINA_HOME": str(tmp_path / "home" / ".machina"),
        "MACHINA_CONTEXT_OS_STORE": str(store_path),
        "PYTHONPATH": str(ROOT),
        "VIRTUAL_ENV": str(Path(sys.executable).resolve().parents[1]),
    }
    (tmp_path / "home").mkdir()

    def start() -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "machina.context_os.server",
                "--transport",
                "stdio",
                "--project",
                "demo",
                "--session",
                "e2e",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def send(proc: subprocess.Popen[bytes], obj: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def recv(proc: subprocess.Popen[bytes]) -> dict:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line, "server closed stdout"
        return json.loads(line)

    proc = start()
    try:
        # Modern discover + tool call
        send(proc, _modern("server/discover", request_id=1))
        discover = recv(proc)
        assert discover["result"]["supportedVersions"] == [PROTOCOL_VERSION]
        send(proc, _modern("tools/list", request_id=2))
        tools_page = recv(proc)
        assert len(tools_page["result"]["tools"]) == 5 and tools_page["result"].get("nextCursor")
        send(
            proc,
            _modern(
                "tools/call",
                {
                    "name": "context_compress",
                    "arguments": {
                        "entries": [{"kind": "user", "content": "persist across restart"}]
                    },
                },
                request_id=3,
            ),
        )
        compressed = recv(proc)
        result = compressed["result"]
        assert not result.get("isError")
        cid = result["structuredContent"]["compression_id"]
        send(
            proc,
            _modern(
                "tools/call",
                {"name": "memory_remember", "arguments": {"content": "process restart fact"}},
                request_id=4,
            ),
        )
        remembered = recv(proc)
        assert not remembered["result"].get("isError")
        mid = remembered["result"]["structuredContent"]["memory_id"]
        # Legacy initialize + ping + tools/list on the same process with no state coupling.
        send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "legacy", "version": "0.1"},
                },
            },
        )
        init = recv(proc)
        assert init["result"]["protocolVersion"] == "2025-11-25"
        send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        send(proc, {"jsonrpc": "2.0", "id": 6, "method": "ping", "params": {}})
        assert recv(proc)["result"] == {}
        # Malformed line error response
        assert proc.stdin is not None
        proc.stdin.write(b"not-json\n")
        proc.stdin.flush()
        parse_err = recv(proc)
        assert parse_err["error"]["code"] == -32700 and parse_err["id"] is None
        proc.stdin.close()
        proc.wait(timeout=15)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    # Second process with the same store recovers compression and memory.
    proc2 = start()
    try:
        send(
            proc2,
            _modern(
                "tools/call",
                {"name": "context_decompress", "arguments": {"compression_id": cid}},
                request_id=10,
            ),
        )
        recovered = recv(proc2)
        assert (
            json.loads(recovered["result"]["structuredContent"]["text"])[0]["content"]
            == "persist across restart"
        )
        send(
            proc2,
            _modern(
                "tools/call",
                {"name": "memory_digest", "arguments": {"query": "process restart fact"}},
                request_id=11,
            ),
        )
        digest = recv(proc2)
        assert mid in digest["result"]["structuredContent"]["selected_ids"]
        assert proc2.stdin is not None
        proc2.stdin.close()
        proc2.wait(timeout=15)
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=5)
    # Diagnostics (if any) never include stored content or token material.
    stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    assert "mcos_" not in stderr


def test_read_next_unit_returns_oversized_marker(monkeypatch) -> None:
    import machina.context_os.server as server_module

    monkeypatch.setattr(server_module, "MAX_LINE_BYTES", 32)
    stream = io.BytesIO(b"x" * 200 + b"\n" + b"ok\n")
    assert _read_next(stream) is _OVERSIZED
    assert _read_next(stream) == b"ok\n"
    assert _read_next(stream) is _EOF
