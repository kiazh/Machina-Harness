"""Deterministic receipt-backed compaction contracts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.assembler import PromptAssembler, get_token_count
from machina.core.checkpoint import build_checkpoint
from machina.core.compression import CompressionConfig, ContextCompressor
from machina.core.models import ContextChunk
from machina.core.receipts import (
    RECEIPTS_VERSION,
    build_receipts,
    render_compaction_payload,
    render_receipt,
)

BASE = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)
SESSION_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")


def _checkpoint() -> dict:
    return build_checkpoint(
        task_brief="Fix the parser off-by-one bug",
        objective="Make parse() stop dropping the final token",
        expected_artifact="focused parser tests green",
        constraints=["do not touch production config", "no network"],
        read_only_scope="src/parser.py",
        findings=[{"finding": "off-by-one reproduced", "count": 2}],
        unresolved_questions=["does the empty-input case still pass?"],
        next_action="run pytest tests/test_parser.py",
    )


def _chunk(
    chunk_id: int,
    chunk_type: str,
    payload: dict,
    *,
    seconds_ago: int,
    token_count: int = 100,
) -> ContextChunk:
    return ContextChunk(
        id=uuid.UUID(int=chunk_id),
        session_id=SESSION_ID,
        agent_id="harness",
        chunk_type=chunk_type,
        payload=payload,
        token_count=token_count,
        created_at=BASE - timedelta(seconds=seconds_ago),
    )


def _oldest_first_fixture() -> list[ContextChunk]:
    """Newest-first chunks (the compressor's canonical order)."""
    return [
        _chunk(
            6,
            "assistant_message",
            {"content": "Parser tests now pass."},
            seconds_ago=1,
            token_count=40,
        ),
        _chunk(
            5,
            "user_message",
            {"content": "Now summarize the change for me."},
            seconds_ago=2,
            token_count=30,
        ),
        _chunk(
            4,
            "assistant_message",
            {"content": "I found the off-by-one in parse()."},
            seconds_ago=3,
            token_count=40,
        ),
        _chunk(
            3,
            "memory",
            {"content": "User prefers focused pytest runs."},
            seconds_ago=4,
            token_count=30,
        ),
        _chunk(
            2,
            "tool_call",
            {
                "tool": "read_file",
                "args": {"path": "src/parser.py"},
                "result": "def parse(tokens): return tokens[:-1]",
                "result_preview": "def parse(tokens): return tokens[:-1]",
                "artifact_handle": "artifact-parse-001",
            },
            seconds_ago=5,
            token_count=120,
        ),
        _chunk(
            1,
            "user_message",
            {"content": ("Fix the parser bug without leaking sk-proj-abcdefghijklmnopqrstuvwx")},
            seconds_ago=6,
            token_count=60,
        ),
    ]


@pytest.mark.asyncio
async def test_receipts_mode_is_deterministic_and_never_calls_the_provider() -> None:
    chunks = _oldest_first_fixture()
    provider = AsyncMock()
    config = CompressionConfig(preserve_recent=2, target_ratio=0.5, mode="receipts")
    compressor = ContextCompressor(config)

    first = await compressor.acompress(
        list(chunks), SESSION_ID, "harness", llm_provider=provider, checkpoint=_checkpoint()
    )
    second = await compressor.acompress(
        list(chunks), SESSION_ID, "harness", llm_provider=provider, checkpoint=_checkpoint()
    )

    provider.complete.assert_not_awaited()
    assert first.method == "receipts"
    assert second.method == "receipts"
    assert first.compressed_tokens == second.compressed_tokens
    assert first.compression_ratio == second.compression_ratio

    summary = next(c for c in first.compressed_chunks if c.chunk_type == "compression_summary")
    second_summary = next(
        c for c in second.compressed_chunks if c.chunk_type == "compression_summary"
    )
    assert summary.id == second_summary.id
    assert summary.payload == second_summary.payload
    assert summary.created_at == max(c.created_at for c in chunks[2:])

    body = summary.payload["content"]
    assert body.startswith("Receipts (oldest -> newest):")
    assert "read_file(path=src/parser.py)" in body
    assert "artifact=artifact-parse-001" in body
    assert f"[chunk {uuid.UUID(int=2)}]" in body
    assert "memory: User prefers focused pytest runs." in body
    assert "sk-proj-abcdefghijklmnopqrstuvwx" not in body
    assert "[REDACTED" in body
    assert summary.payload["compaction_mode"] == "receipts"
    assert summary.payload["receipts_version"] == RECEIPTS_VERSION
    assert summary.payload["checkpoint"] == _checkpoint()
    assert "parser tests" not in body

    # The checkpoint is rendered once beside the receipts, including through
    # the prompt assembler's shared renderer.
    rendered = render_compaction_payload(summary.payload)
    assert rendered.count("task: Fix the parser off-by-one bug") == 1
    assert "constraints: do not touch production config; no network" in rendered
    assembler = PromptAssembler(session_budget=8000)
    assert assembler._render_compaction_summary(summary.payload) == rendered

    prompt = assembler.assemble(
        system_prompt="system",
        goal=None,
        recent_chunks=[{"type": "compression_summary", "payload": summary.payload}],
        retrieved_chunks=[],
        query="continue",
    )
    assert "## Compacted Context" in prompt
    assert "read_file(path=src/parser.py)" in prompt
    assert prompt.count("task: Fix the parser off-by-one bug") == 1


@pytest.mark.asyncio
async def test_receipts_merge_prior_structured_receipts_without_summarizing_them() -> None:
    first_chunks = _oldest_first_fixture()
    config = CompressionConfig(preserve_recent=2, target_ratio=0.5, mode="receipts")
    first = await ContextCompressor(config).acompress(
        list(first_chunks), SESSION_ID, "harness", checkpoint=_checkpoint()
    )
    prior_summary = next(
        c for c in first.compressed_chunks if c.chunk_type == "compression_summary"
    )
    prior_receipts = list(prior_summary.payload["receipts"])
    assert any(r.get("kind") == "user" for r in prior_receipts)

    # A second compaction sees the prior receipt summary alongside newly evicted
    # chunks; prior structured receipts must merge rather than be re-summarized.
    second_chunks = [
        _chunk(8, "assistant_message", {"content": "Docs updated."}, seconds_ago=0),
        _chunk(
            7,
            "user_message",
            {"content": "Also update the docs."},
            seconds_ago=0,
            token_count=300,
        ),
        prior_summary,
    ]
    # Keep timestamps newest-first: prior_summary is older than the new turns.
    second_chunks[0].created_at = BASE + timedelta(seconds=30)
    second_chunks[1].created_at = BASE + timedelta(seconds=20)
    second_chunks[2].created_at = max(c.created_at for c in first_chunks[2:])

    second = await ContextCompressor(
        CompressionConfig(preserve_recent=1, target_ratio=0.6, mode="receipts")
    ).acompress(second_chunks, SESSION_ID, "harness", checkpoint=_checkpoint())
    assert second.method == "receipts"
    merged = next(c for c in second.compressed_chunks if c.chunk_type == "compression_summary")
    body = merged.payload["content"]
    assert "prior summary:" not in body
    assert "- user: Fix the parser bug" in body
    assert "- user: Also update the docs." in body
    assert "- assistant: Docs updated." not in body  # preserved recent, not compacted
    keys = [(r["kind"], r["chunk_id"]) for r in merged.payload["receipts"]]
    assert len(keys) == len(set(keys))
    assert any(r["chunk_id"] == str(uuid.UUID(int=1)) for r in merged.payload["receipts"])


@pytest.mark.asyncio
async def test_receipts_include_delegated_results_legacy_summaries_and_artifact_handles() -> None:
    chunks = [
        _chunk(13, "assistant_message", {"content": "Finished."}, seconds_ago=0),
        _chunk(
            12,
            "result",
            {"agent": "researcher", "content": "child result: 7 checks passed"},
            seconds_ago=1,
        ),
        _chunk(
            11,
            "tool_call",
            {
                "tool": "terminal",
                "args": {"command": "pytest -q tests/test_parser.py"},
                "result": "1 failed, 2 passed",
                "status": "failed",
            },
            seconds_ago=2,
        ),
        _chunk(
            10,
            "compression_summary",
            {"content": "legacy free-form summary of earlier work"},
            seconds_ago=3,
        ),
    ]
    result = await ContextCompressor(
        CompressionConfig(preserve_recent=1, target_ratio=0.9, mode="receipts")
    ).acompress(chunks, SESSION_ID, "harness", checkpoint=None)
    assert result.method == "receipts"
    summary = next(c for c in result.compressed_chunks if c.chunk_type == "compression_summary")
    body = summary.payload["content"]
    assert "- prior summary: legacy free-form summary of earlier work" in body
    assert (
        "tool terminal(command=pytest -q tests/test_parser.py) -> failed: 1 failed, 2 passed"
        in body
    )
    assert "- result[researcher]: child result: 7 checks passed" in body


def test_receipt_rendering_is_compact_and_typed() -> None:
    entries = build_receipts(
        [
            _chunk(
                1,
                "tool_call",
                {
                    "tool": "read_file",
                    "args": {"path": "a.py"},
                    "result": "ok",
                    "artifact_handle": "art-1",
                },
                seconds_ago=0,
            )
        ]
    )
    assert len(entries) == 1
    rendered = render_receipt(entries[0])
    assert rendered.startswith("- tool read_file(path=a.py)")
    assert f"[chunk {uuid.UUID(int=1)}]" in rendered
    assert get_token_count(rendered) < 80


@pytest.mark.asyncio
async def test_receipts_respect_the_target_budget_and_never_grow_the_context() -> None:
    chunks = _oldest_first_fixture()
    result = await ContextCompressor(
        CompressionConfig(preserve_recent=1, target_ratio=0.25, mode="receipts")
    ).acompress(list(chunks), SESSION_ID, "harness", checkpoint=None)
    assert result.method == "receipts"
    assert result.compressed_tokens < result.original_tokens
    summary = next(c for c in result.compressed_chunks if c.chunk_type == "compression_summary")
    assert summary.payload["content"]
    # The summary must carry only the bounded subset selected for its budget.
    assert len(summary.payload["receipts"]) < len(build_receipts(chunks[1:]))


@pytest.mark.asyncio
async def test_compression_mode_selection_keeps_legacy_auto_behavior() -> None:
    from machina.core import compression as compression_module
    from machina.core.models import LLMResponse

    chunks = _oldest_first_fixture()
    calls: list[int] = []

    class _Provider:
        async def complete(self, **kwargs):
            calls.append(1)
            return LLMResponse(content="brief", model="m", usage={"total_tokens": 5})

    async def fake_complete_call(llm_provider, *args, **kwargs):
        return await llm_provider.complete(**kwargs)

    mp = pytest.MonkeyPatch()
    mp.setattr(
        compression_module.__dict__["get_token_count"].__module__
        and __import__("machina.core.usage", fromlist=["usage_store"]).usage_store,
        "complete_call",
        fake_complete_call,
    )
    try:
        llm_result = await ContextCompressor(
            CompressionConfig(preserve_recent=2, llm_summarize=True, mode="auto")
        ).acompress(list(chunks), SESSION_ID, "harness", llm_provider=_Provider())
        assert llm_result.method == "llm_summarize"
        assert calls == [1]

        trunc_result = await ContextCompressor(
            CompressionConfig(preserve_recent=2, mode="truncate")
        ).acompress(list(chunks), SESSION_ID, "harness", llm_provider=_Provider())
        assert trunc_result.method == "truncate"

        receipts_result = await ContextCompressor(
            CompressionConfig(preserve_recent=2, llm_summarize=True, mode="receipts")
        ).acompress(list(chunks), SESSION_ID, "harness", llm_provider=_Provider())
        assert receipts_result.method == "receipts"
        assert calls == [1]
    finally:
        mp.undo()


@pytest.mark.asyncio
async def test_services_receipts_mode_skips_provider_resolution(monkeypatch) -> None:
    import machina.core.provider as provider_module
    from machina import services
    from machina.core import context as context_module
    from machina.core.config import config

    chunks = _oldest_first_fixture()
    captured: dict = {}

    async def _all_chunks(session_id, **kwargs):
        return list(chunks)

    async def _replace(session_id, ids, new_chunks, archive_reason="compressed", **kwargs):
        captured["ids"] = list(ids)
        captured["new"] = list(new_chunks)
        return len(new_chunks)

    monkeypatch.setattr(context_module.context_manager, "get_all_chunks", _all_chunks)
    monkeypatch.setattr(context_module.context_manager, "replace_chunks_by_ids", _replace)
    monkeypatch.setattr(config, "compression_mode", "receipts")
    monkeypatch.setattr(config, "compression_preserve_recent", 2)

    def _forbidden_provider(*_args, **_kwargs):
        raise AssertionError("receipts mode must not resolve a provider")

    monkeypatch.setattr(provider_module, "get_provider", _forbidden_provider)
    session = SimpleNamespace(
        id=SESSION_ID,
        agent_id="harness",
        state={"constraints": ["no network"]},
        goal="Fix the parser",
    )
    outcome = await services.compress_session_with_status(session, mutation_token="mutation:tok")
    assert outcome.status == "completed"
    assert outcome.result is not None
    assert outcome.result.method == "receipts"
    assert [c.chunk_type for c in captured["new"]] == [
        "compression_summary",
        "assistant_message",
        "user_message",
    ]
    summary = captured["new"][0]
    assert summary.payload["compaction_mode"] == "receipts"
    assert summary.payload["checkpoint"]["task_brief"].startswith("Fix the parser bug")
    assert summary.payload["checkpoint"]["constraints"] == ["no network"]


def test_continuity_summary_text_keeps_receipts_and_checkpoint(monkeypatch) -> None:
    from machina.core import continuity
    from machina.core.checkpoint import build_checkpoint

    payload = {
        "content": "Receipts (oldest -> newest):\n- user: fix the parser",
        "checkpoint": build_checkpoint(
            task_brief="fix the parser",
            objective="parse every token",
            expected_artifact="tests green",
            constraints=["no network"],
            read_only_scope="src/",
            findings=[],
            unresolved_questions=[],
            next_action="run tests",
        ),
    }
    entry = {"type": "compression_summary", "payload": payload, "tokens": 20}
    text = continuity._compaction_summary_text(entry)
    assert "Receipts (oldest -> newest):" in text
    assert "task: fix the parser" in text
    assert "constraints: no network" in text

    captured: dict = {}

    def _assemble(_assembler, system, goal, recent, retrieved, query, **kwargs):
        captured["recent"] = recent
        return ""

    monkeypatch.setattr(continuity, "assemble_turn_prompt", _assemble)
    monkeypatch.setattr(continuity, "build_native_turn_messages", lambda *a, **k: [])
    continuity.build_context_messages(
        "system", text, [], object(), None, [entry], [], "query", 0, [], 8000
    )
    assert entry not in captured["recent"]


def test_compression_mode_config_validation_and_project_config() -> None:
    from machina.core.config import DEFAULTS, validate_value
    from machina.project_config import load

    assert DEFAULTS["compression_mode"] == "auto"
    assert validate_value("compression_mode", "receipts") == "receipts"
    with pytest.raises(ValueError, match="compression_mode"):
        validate_value("compression_mode", "bogus")

    import json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "machina.json"
        path.write_text(json.dumps({"compression_mode": "receipts"}), encoding="utf-8")
        assert load(path)["compression_mode"] == "receipts"
        path.write_text(json.dumps({"compression_mode": "bogus"}), encoding="utf-8")
        with pytest.raises(ValueError, match="compression_mode"):
            load(path)
