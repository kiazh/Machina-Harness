"""Pure deterministic engine tests for Context OS (no DB, network, or clock)."""

from __future__ import annotations

import re

import pytest

from machina.context_os import engine
from machina.context_os.constants import (
    DEFAULT_BUDGET_CHARS,
    MAX_BUDGET_CHARS,
    MIN_BUDGET_CHARS,
    TOOL_NAMES,
)
from machina.context_os.tools import build_schemas
from machina.context_os.validation import (
    SchemaError,
    ValidationError,
    _check_schema,
    validate_arguments,
)


def _entries(n: int = 12) -> list[dict]:
    out = []
    for i in range(n):
        if i % 4 == 0:
            out.append(
                {
                    "kind": "tool",
                    "tool": "read_file",
                    "args": {"path": f"src/module_{i}.py", "token": "sk-" + "a" * 30},
                    "call_id": f"call-{i}",
                    "status": "ok" if i % 8 else "failed",
                    "content": f"content of module {i} " + "x" * (300 if i == 4 else 30),
                }
            )
        elif i % 4 == 1:
            out.append(
                {
                    "kind": "result",
                    "tool": "read_file",
                    "call_id": f"call-{i - 1}",
                    "status": "ok" if (i - 1) % 8 else "failed",
                    "content": f"result for module {i - 1}",
                }
            )
        elif i % 4 == 2:
            out.append({"kind": "user", "content": f"User asks about module {i} 東京 café"})
        else:
            out.append({"kind": "assistant", "content": f"Decision: keep module {i}; next: verify"})
    return out


def _norm(entries, project="proj", session="sess"):
    return engine.normalize_entries(entries, project=project, session=session)


def test_ids_hashes_and_tokens_are_deterministic_and_scope_bound() -> None:
    assert engine.sha256_hex("abc") == engine.sha256_hex("abc")
    assert engine.approx_tokens("") == 0
    assert engine.approx_tokens("a") == 1
    assert engine.approx_tokens("abcd") == 1
    assert engine.approx_tokens("abcde") == 2
    assert engine.canonical_json({"b": 1, "a": "東京"}) == '{"a":"東京","b":1}'
    a = engine.make_artifact_id("p", "s", "tool_result", "x")
    assert a == engine.make_artifact_id("p", "s", "tool_result", "x")
    assert a != engine.make_artifact_id("p2", "s", "tool_result", "x")
    assert engine.make_memory_id("p", "s", "Hello  World") == engine.make_memory_id(
        "p", "s", "hello world"
    )
    span = engine.make_span_id("p", "s", "same source")
    assert engine.make_compression_id(span, "receipts", 1000) == engine.make_compression_id(
        span, "receipts", 1000
    )
    assert engine.make_compression_id(span, "receipts", 1000) != engine.make_compression_id(
        span, "receipts", 1001
    )
    assert engine.make_compression_id(span, "receipts", 1000, checkpoint_digest="x") != (
        engine.make_compression_id(span, "receipts", 1000)
    )


def test_redaction_patterns_are_idempotent_and_cover_common_credentials() -> None:
    samples = [
        "sk-" + "A" * 24,
        "sk-ant-" + "b" * 24,
        "ghp_" + "c" * 24,
        "Bearer " + "d" * 30,
        "password=supersecretvalue",
        "postgres://user:pass12345@db.example/app",
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "\x2d----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
    ]
    for sample in samples:
        redacted = engine.redact_text(sample)
        assert redacted != sample
        assert "REDACTED" in redacted
        assert engine.redact_text(redacted) == redacted
    assert engine.redact_text("task-012345678901234567890123 ordinary") == (
        "task-012345678901234567890123 ordinary"
    )


def test_scope_authorization_and_label_validation() -> None:
    assert engine.valid_scope_name("proj-1.a_b")
    for bad in (
        "",
        "../other",
        "a/b",
        "a\\b",
        ".hidden",
        "-x",
        "x" * 65,
        "proj\n",
        "proj\x00",
        None,
        3,
    ):
        assert not engine.valid_scope_name(bad), bad
    with pytest.raises(engine.ToolValidationError):
        engine.authorize_scope(
            None,
            requested_project="../escape",
            requested_session="s",
            local_project="p",
            local_session="s",
        )
    scope = engine.authorize_scope(
        None, requested_project=None, requested_session=None, local_project="p", local_session="s"
    )
    assert (scope.project, scope.session) == ("p", "s")
    token = {"project": "alpha", "session": "chat", "all_sessions": False}
    scope = engine.authorize_scope(
        token,
        requested_project=None,
        requested_session=None,
        local_project="ignored",
        local_session="ignored",
    )
    assert (scope.project, scope.session) == ("alpha", "chat")
    with pytest.raises(engine.ScopeDenied):
        engine.authorize_scope(
            token,
            requested_project="beta",
            requested_session=None,
            local_project="p",
            local_session="s",
        )
    with pytest.raises(engine.ScopeDenied):
        engine.authorize_scope(
            token,
            requested_project="alpha",
            requested_session="other",
            local_project="p",
            local_session="s",
        )
    wild = {**token, "all_sessions": True}
    scope = engine.authorize_scope(
        wild,
        requested_project="alpha",
        requested_session="other",
        local_project="p",
        local_session="s",
    )
    assert scope.session == "other"
    with pytest.raises(engine.ScopeDenied):
        engine.authorize_scope(
            wild,
            requested_project="beta",
            requested_session="other",
            local_project="p",
            local_session="s",
        )


def test_cursor_encoding_rejects_malformed_and_mismatched_tokens() -> None:
    token = engine.encode_cursor({"v": 1, "op": "cs", "sid": "sc_1", "gen": 3, "off": 4})
    assert len(token) <= 512
    decoded = engine.decode_cursor(token, expected_op="cs")
    assert decoded["off"] == 4
    assert engine.cursor_matches(
        decoded, op="cs", scope_id="sc_1", generation=3, bindings={"off": 4}
    )
    assert not engine.cursor_matches(decoded, op="cs", scope_id="sc_2", generation=3)
    assert not engine.cursor_matches(decoded, op="cs", scope_id="sc_1", generation=4)
    assert not engine.cursor_matches(
        decoded, op="cs", scope_id="sc_1", generation=3, bindings={"k": "x"}
    )
    assert not engine.cursor_matches(decoded, op="as", scope_id="sc_1", generation=3)
    for bad in ("", "v2.abc", "v1.!!!", "v1." + "A" * 600, None, 5):
        with pytest.raises(engine.CursorError):
            engine.decode_cursor(bad, expected_op="cs")
    with pytest.raises(engine.CursorError):
        engine.decode_cursor(token, expected_op="mr")


def test_checkpoint_validation_render_and_instruction_precedence() -> None:
    raw = {
        "objective": "Fix retry logic",
        "expected_artifact": "patch:retry.py",
        "constraints": ["keep signature"],
        "read_only_scope": "",
        "findings": [{"finding": "max retries was 7", "count": 7}],
        "unresolved_questions": ["full or equal jitter?"],
        "next_action": "Run tests",
        "task_brief": "x" * 5000,
    }
    validated = engine.validate_checkpoint(raw)
    assert len(validated["task_brief"]) == 1600
    assert "task truncated" in validated["task_brief"]
    assert validated["task_brief"].startswith("x")
    assert validated["task_brief"].endswith("x")
    digest = engine.checkpoint_digest(validated)
    assert digest == engine.checkpoint_digest(engine.validate_checkpoint(validated))
    lines = engine.render_checkpoint_lines(validated)
    assert any(line.startswith("finding (7):") for line in lines)
    assert lines[-1].startswith("Latest explicit user instruction")
    assert engine.effective_instruction(validated, "latest") == "latest"
    assert engine.effective_instruction(validated, "   ") == "Run tests"
    assert engine.effective_instruction(None, None) is None
    block, truncated = engine.render_checkpoint_block(validated, 120)
    assert truncated and len(block) <= 120 and "[checkpoint truncated]" in block
    full, truncated = engine.render_checkpoint_block(validated, 10_000)
    assert not truncated and full == "\n".join(lines)

    invalid_cases = [
        "nope",
        {k: v for k, v in raw.items() if k != "objective"},
        {**raw, "objective": "  "},
        {**raw, "objective": "x" * 501},
        {**raw, "expected_artifact": ""},
        {**raw, "constraints": "not-a-list"},
        {**raw, "constraints": [1]},
        {**raw, "constraints": ["x"] * 21},
        {**raw, "constraints": ["x" * 301]},
        {**raw, "read_only_scope": 5},
        {**raw, "findings": [{"finding": "f", "count": -1}]},
        {**raw, "findings": [{"finding": "f", "count": True}]},
        {**raw, "findings": [{"finding": "f", "count": 1, "extra": 2}]},
        {**raw, "findings": [{"finding": "", "count": 1}]},
        {**raw, "findings": "x"},
        {**raw, "unresolved_questions": [1]},
        {**raw, "next_action": ""},
        {**raw, "task_brief": 5},
    ]
    for case in invalid_cases:
        with pytest.raises(ValueError):
            engine.validate_checkpoint(case)


def test_entries_validation_redaction_and_oversized_bounds() -> None:
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries("not-list", project="p", session="s")
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries([{"kind": "bogus"}], project="p", session="s")
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries([{"kind": "user", "content": 5}], project="p", session="s")
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries(
            [{"kind": "user", "content": "x", "extra": 1}], project="p", session="s"
        )
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries(
            [{"kind": "user", "content": "x" * 400_001}], project="p", session="s"
        )
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_entries([{"kind": "user", "content": "x"}] * 201, project="p", session="s")
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_single_content("x" * 400_001, project="p", session="s")
    entries = _norm(
        [
            {
                "kind": "tool",
                "tool": "terminal",
                "args": {"command": "echo sk-" + "z" * 24},
                "content": "ok",
            },
            {"kind": "user", "content": "token sk-" + "q" * 24},
        ]
    )
    assert entries[0]["redacted"] is True
    assert "sk-zzzz" not in engine.canonical_json(entries[0]["args"])
    assert entries[1]["redacted"] is True
    assert "REDACTED" in entries[1]["content"]
    # Same normalized input in another scope gets a distinct chunk id.
    other = engine.normalize_entries(
        [{"kind": "user", "content": "same"}], project="p", session="s2"
    )
    same = engine.normalize_entries([{"kind": "user", "content": "same"}], project="p", session="s")
    assert other[0]["id"] != same[0]["id"]


def test_receipts_pair_tool_results_dedupe_and_render_pointers() -> None:
    entries = _norm(_entries(12))
    receipts = engine.build_receipts(entries)
    kinds = [r["kind"] for r in receipts]
    assert "result" not in kinds  # all results paired by call_id
    tool_receipts = [r for r in receipts if r["kind"] == "tool"]
    assert all(r["result_chunk_id"] for r in tool_receipts)
    # Duplicate entries collapse to one receipt key.
    dup_entries = _norm(
        [{"kind": "user", "content": "hello"}, {"kind": "user", "content": "hello"}]
    )
    assert len(engine.build_receipts(dup_entries)) == 1
    # Empty content yields no receipts.
    assert engine.build_receipts(_norm([{"kind": "user", "content": "   "}])) == []
    line = engine.render_receipt(tool_receipts[0])
    assert tool_receipts[0]["result_chunk_id"] in line
    assert re.search(r"\[chunk ch_[0-9a-f]{24}\]", line)
    # Cap 64 receipts keeping newest.
    many = _norm([{"kind": "user", "content": f"message {i}"} for i in range(90)])
    capped = engine.build_receipts(many)
    assert len(capped) == 64
    assert capped[-1]["chunk_id"] == many[-1]["id"]
    # Positional pairing fallback when call_id absent.
    positional = _norm(
        [
            {"kind": "tool", "tool": "terminal", "content": "call"},
            {"kind": "result", "tool": "terminal", "content": "result"},
        ]
    )
    pair = engine.build_receipts(positional)
    assert (
        len(pair) == 1
        and pair[0]["kind"] == "tool"
        and pair[0]["result_chunk_id"] == positional[1]["id"]
    )


def test_ledger_bounds_failures_outcomes_notes_and_folding() -> None:
    entries = _norm(_entries(20))
    receipts = engine.build_receipts(entries)
    ledger = engine.build_ledger(receipts)
    assert len(ledger.get("artifacts", [])) <= 12
    assert len(ledger.get("targets", [])) <= 12
    assert len(ledger.get("failures", [])) <= 6
    assert len(ledger.get("outcomes", [])) <= 12
    assert len(ledger.get("notes", [])) <= 12
    assert ledger.get("tool_count", 0) >= 1
    lines = engine.render_ledger_lines(ledger)
    assert all(line.startswith("- ") for line in lines)
    # Covered receipts hide their ledger duplicates from rendered lines.
    covered = engine.render_ledger_lines(ledger, covered_by=receipts)
    assert len(covered) <= len(lines)
    # Oversized tool result gets a deterministic artifact id.
    big = _norm([{"kind": "result", "tool": "terminal", "content": "y" * 1300}])
    assert big[0]["artifact"].startswith("art_")
    assert big[0]["artifact"] == engine.make_artifact_id(
        "proj", "sess", "tool_result", "y" * 1300, ""
    )


def _view(
    entries,
    *,
    budget=1600,
    mode="receipts",
    adaptive=None,
    checkpoint=None,
    compression_id="cx_" + "1" * 24,
):
    norm = _norm(entries)
    cp = engine.validate_checkpoint(checkpoint) if checkpoint else None
    span = engine.make_span_id("proj", "sess", engine.canonical_json(norm))
    return norm, engine.pack_view(
        norm,
        checkpoint=cp,
        compression_id=compression_id,
        span_id=span,
        source_sha256=engine.sha256_hex("source"),
        original_chars=1234,
        project="proj",
        session="sess",
        budget_chars=budget,
        timestamp="2026-01-01T00:00:00Z",
        mode_requested=mode,
        adaptive_text=adaptive,
    )


def test_pack_view_budget_disclosure_pointers_and_determinism() -> None:
    entries = _entries(24)
    cp = {
        "objective": "Keep context small",
        "expected_artifact": "report.md",
        "constraints": ["c1"],
        "read_only_scope": "",
        "findings": [{"finding": "f", "count": 2}],
        "unresolved_questions": ["q?"],
        "next_action": "Verify",
    }
    for budget in (MIN_BUDGET_CHARS, 800, 1200, 3000, MAX_BUDGET_CHARS):
        _, view = _view(entries, budget=budget, checkpoint=cp)
        text = view["view_text"]
        assert len(text) <= budget, (budget, len(text))
        assert text.startswith("[context_os view compression=cx_" + "1" * 24)
        assert "context_decompress(compression_id=cx_" + "1" * 24 + ")" in text
        disclosure = re.search(
            r"\[omitted receipts=(\d+) of (\d+); ledger_items=(\d+); "
            r"checkpoint_truncated=(true|false); adaptive_truncated=(false)\]",
            text,
        )
        assert disclosure, text[-400:]
        omitted = int(disclosure.group(1))
        total = int(disclosure.group(2))
        assert omitted == view["omitted_receipts"]
        assert total == view["total_receipts"] == len(view["receipts"])
        # Receipt lines actually present equal total - omitted and every pointer exists.
        selected_lines = []
        in_receipts = False
        for line in text.splitlines():
            if line.startswith("Receipts (oldest -> newest):"):
                in_receipts = True
                continue
            if in_receipts:
                if line.startswith("- ") and not line.startswith("- (no receipts"):
                    selected_lines.append(line)
                else:
                    in_receipts = False
        assert len(selected_lines) == total - omitted
        valid_chunks = {entry["id"] for entry in _norm(entries)}
        for line in selected_lines:
            for chunk_id in re.findall(r"\[chunk (ch_[0-9a-f]{24})\]", line):
                assert chunk_id in valid_chunks
    # Determinism: identical inputs and ids yield byte-identical views.
    _, first = _view(entries, budget=1400, checkpoint=cp)
    _, second = _view(entries, budget=1400, checkpoint=cp)
    assert first["view_text"] == second["view_text"]
    assert first["tier_l2"] == second["tier_l2"]
    assert first["ledger"] == second["ledger"]
    assert len(first["tier_l2"]) <= 600


def test_pack_view_adaptive_mode_and_fallback() -> None:
    entries = _entries(8)
    cp = None
    _, view = _view(
        entries, mode="adaptive", adaptive="Model summary: keep module 4 decision.", checkpoint=cp
    )
    assert view["mode_used"] == "adaptive"
    assert view["fallback"] is False
    assert "Adaptive summary (model-supplied):" in view["view_text"]
    assert "Model summary: keep module 4 decision." in view["view_text"]
    assert "Fallback ledger:" in view["view_text"] or not view["ledger_lines"]
    assert len(view["view_text"]) <= 1600
    total = view["total_receipts"]
    assert total >= 1
    assert f"[omitted receipts={total} of {total};" in view["view_text"]
    # Empty/whitespace adaptive summary falls back to deterministic receipts.
    _, fallback = _view(entries, mode="adaptive", adaptive="   ")
    assert fallback["mode_used"] == "receipts"
    assert fallback["fallback"] is True
    assert "Receipts (oldest -> newest):" in fallback["view_text"]
    # Tiny budget truncates adaptive summary but keeps disclosure/pointer.
    _, tiny = _view(entries, budget=MIN_BUDGET_CHARS, mode="adaptive", adaptive="A" * 5000)
    assert len(tiny["view_text"]) <= MIN_BUDGET_CHARS
    assert tiny["adaptive_truncated"] is True
    assert "adaptive_truncated=true" in tiny["view_text"]
    assert "context_decompress(compression_id=" in tiny["view_text"]


def test_pack_view_handles_empty_multiline_unicode_and_huge_content() -> None:
    for entries in (
        [],
        [{"kind": "user", "content": ""}],
        [{"kind": "user", "content": "line1\nline2\r\nline3"}],
        [{"kind": "user", "content": "東京 café 🚀 " * 50}],
    ):
        _, view = _view(entries, budget=MIN_BUDGET_CHARS)
        assert len(view["view_text"]) <= MIN_BUDGET_CHARS
        assert "omitted receipts=" in view["view_text"]
        assert "context_decompress(compression_id=" in view["view_text"]
    huge = "abcde" * 80_000  # 400,000 chars, the exact upper bound
    norm = engine.normalize_single_content(huge, project="proj", session="sess")
    assert len(norm) == 1 and len(norm[0]["content"]) == 400_000
    entries = [{"kind": "chunk", "content": "z" * 1500}]
    norm = _norm(entries)
    assert len(engine.build_receipts(norm)[0]["text"]) <= 220


def test_search_scoring_snippets_and_query_tokens() -> None:
    assert engine.query_tokens("The and of for") == []
    assert engine.query_tokens("alpha Alpha beta gamma", limit=2) == ["alpha", "beta"]
    assert engine.query_tokens("x " + " ".join(f"w{i}" for i in range(30))) == [
        "w0",
        "w1",
        "w2",
        "w3",
        "w4",
        "w5",
        "w6",
        "w7",
        "w8",
        "w9",
        "w10",
        "w11",
        "w12",
        "w13",
        "w14",
        "w15",
    ]
    assert engine.score_text("retry backoff", "the retry backoff test failed") > 0
    assert engine.score_text("retry backoff", "retry only") < engine.score_text(
        "retry backoff", "retry backoff"
    )
    assert engine.score_text("retry", "unrelated text") == 0.0
    assert engine.score_text("", "anything") == 0.0
    long_text = ("prefix " * 100) + "needle in the middle " + ("suffix " * 100)
    snippet = engine.snippet_around(long_text, "needle", width=100)
    assert "needle" in snippet and len(snippet) <= 106
    assert engine.snippet_around("short", "x") == "short"
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_query("   ")
    with pytest.raises(engine.ToolValidationError):
        engine.normalize_query("q" * 2001)


def test_memory_digest_dedupe_mmr_budget_and_omission() -> None:
    candidates = [
        {
            "id": "m1",
            "content": "User likes high-protein breakfast.",
            "category": "preference",
            "importance": 0.6,
            "score": 0.95,
            "created_at": "2026-01-01T00:00:00Z",
        },
        {
            "id": "m2",
            "content": "User likes high-protein breakfast.",
            "category": "preference",
            "importance": 0.6,
            "score": 0.94,
            "created_at": "2026-01-01T00:00:00Z",
        },
        {
            "id": "m3",
            "content": "User has family history of type 2 diabetes.",
            "category": "fact",
            "importance": 0.8,
            "score": 0.82,
            "created_at": "2026-01-02T00:00:00Z",
        },
        {
            "id": "m4",
            "content": "User prefers Greek yogurt with chia seeds.",
            "category": "preference",
            "importance": 0.7,
            "score": 0.78,
            "created_at": "2026-01-03T00:00:00Z",
        },
        {
            "id": "m5",
            "content": "The weather is warm today.",
            "category": "event",
            "importance": 0.2,
            "score": 0.30,
            "created_at": "2026-01-04T00:00:00Z",
        },
    ]
    digest = engine.build_memory_digest(
        candidates, "What breakfast does the user like?", max_items=2, max_chars=300
    )
    assert digest["text"].startswith("[memory digest: 2 of 4 facts]")
    assert "[+2 omitted]" in digest["text"]
    assert len(digest["text"]) <= 300
    assert digest["omitted"] == 2 and digest["unique_count"] == 4
    assert len(set(digest["selected_ids"])) == 2
    assert "2026-01-01" in digest["text"]
    no_dates = engine.build_memory_digest(
        candidates, "breakfast", max_items=2, max_chars=300, include_dates=False
    )
    assert "2026-01-01" not in no_dates["text"]
    topk = engine.build_memory_digest(
        candidates, "breakfast", max_items=2, max_chars=300, selection="topk"
    )
    assert "m1" in topk["selected_ids"] and "m2" not in topk["selected_ids"]
    tiny = engine.build_memory_digest(candidates, "breakfast", max_items=10, max_chars=90)
    assert len(tiny["text"]) <= 90
    assert engine.build_memory_digest([], "q")["text"] == ""
    assert engine.build_memory_digest(candidates, "q", max_chars=50)["text"] == ""
    with pytest.raises(ValueError):
        engine.build_memory_digest(candidates, "q", selection="bogus")
    assert engine.query_needs_dates("When did that happen?")
    assert not engine.query_needs_dates("What is the retry cap?")
    assert engine.memory_digest_relevant("coffee", "dark roast coffee", importance=0.8) > 0
    assert engine.memory_digest_relevant("zzz", "dark roast coffee") == 0.0


def test_tool_schemas_are_closed_bounded_and_validated() -> None:
    schemas = build_schemas()
    assert tuple(schemas) == TOOL_NAMES
    for name, schema in schemas.items():
        _check_schema(schema, name)
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        for prop_name, prop in schema["properties"].items():
            if prop.get("type") == "string" and prop_name in ("query", "content", "compression_id"):
                assert "maxLength" in prop, (name, prop_name)
    # Validation helpers
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": "ok", "unknown": 1})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": "ok", "limit": True})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": "ok", "limit": 21})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": ""})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": "x" * 2001})
    with pytest.raises(ValidationError):
        validate_arguments(schemas["context_search"], {"query": "ok", "project": "../evil"})
    with pytest.raises(ValidationError):
        validate_arguments(
            schemas["context_compress"],
            {"content": "x", "entries": [], "budget_chars": 100},
        )
    with pytest.raises(ValidationError):
        validate_arguments(schemas["memory_remember"], {"content": "x", "importance": 2})
    ok = validate_arguments(
        schemas["context_checkpoint"],
        {
            "objective": "o",
            "expected_artifact": "a",
            "next_action": "n",
            "findings": [{"finding": "f", "count": 2}],
        },
    )
    assert ok["findings"][0]["count"] == 2
    with pytest.raises(ValidationError):
        validate_arguments(
            schemas["context_checkpoint"],
            {"objective": "o", "expected_artifact": "a", "next_action": "n", "unknown": 1},
        )
    assert DEFAULT_BUDGET_CHARS == 3000


def test_schema_builder_rejects_unsupported_or_broken_schemas() -> None:
    with pytest.raises(SchemaError):
        _check_schema(
            {
                "type": "object",
                "properties": {"a": {"type": "string", "minLength": 1}},
                "required": ["b"],
            },
            "x",
        )
    with pytest.raises(SchemaError):
        _check_schema({"type": "object", "patternProperties": {}}, "x")
    with pytest.raises(SchemaError):
        _check_schema(
            {"type": "object", "properties": {"a": {"type": "string", "pattern": "["}}}, "x"
        )
    with pytest.raises(ValidationError):
        validate_arguments(
            {
                "type": "object",
                "properties": {"a": {"type": "integer", "minimum": 1}},
                "additionalProperties": False,
            },
            {"a": 0},
        )
    with pytest.raises(ValidationError):
        validate_arguments(
            {
                "type": "object",
                "properties": {"a": {"type": "number"}},
                "additionalProperties": False,
            },
            {"a": float("nan")},
        )
