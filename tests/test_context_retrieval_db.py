"""The request gate and artifact readers share scoped access to retained views."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from machina.core import artifacts, context, request_gate, session
from machina.core.assembler import PromptAssembler, get_token_count
from machina.core.context_evidence import collect_archive_evidence
from machina.core.continuity import build_context_messages, prepare_continuity
from machina.rag import pipeline
from machina.rag.loaders import Document


@pytest.mark.asyncio
async def test_batched_artifact_views_recheck_lineage_and_retention(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    root = await session.session_manager.create()
    child = await session.session_manager.create(parent_session_id=root.id)
    sibling = await session.session_manager.create(parent_session_id=root.id)
    outsider = await session.session_manager.create()

    async def store(owner, *, complete=True, summary=None):
        artifact = await artifacts.artifact_store.store(
            "terminal",
            "original output " * 100,
            session_id=owner.id,
            agent_id=owner.agent_id,
            complete=complete,
            summary=summary,
        )
        return artifact["artifact_id"]

    parent_view = await store(root, summary="authored summary")
    child_view = await store(child)
    sibling_view = await store(sibling)
    outsider_view = await store(outsider)
    partial = await store(child, complete=False)
    expires = await store(child)
    await database.execute(
        "UPDATE tool_artifacts SET expires_at = now() - interval '1 second' WHERE id = $1::text::uuid",
        expires,
    )
    handles = [
        parent_view,
        child_view,
        child_view,
        sibling_view,
        outsider_view,
        partial,
        expires,
        str(uuid4()),
        "invalid UUID",
    ]
    fetch = database.fetch
    calls = 0

    async def count_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await fetch(*args, **kwargs)

    monkeypatch.setattr(database, "fetch", count_fetch)
    views = await artifacts.artifact_store.lookup_many(handles, session_id=child.id)
    assert calls == 1
    assert set(views) == {parent_view, child_view}
    assert views[parent_view]["summary_view"] == "authored summary"
    assert "more chars in the retained original" in views[child_view]["summary_view"]
    assert views[child_view]["complete"] is True
    assert (
        await artifacts.artifact_store.lookup(
            child_view, session_id=root.id, agent_id=root.agent_id
        )
        == views[child_view]
    )
    assert await artifacts.artifact_store.lookup_many([child_view], session_id=sibling.id) == {}


@pytest.mark.asyncio
async def test_recall_recovers_exact_evidence_before_the_active_window(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr(context, "db", database)
    monkeypatch.setattr(session, "db", database)
    current = await session.session_manager.create()
    other = await session.session_manager.create()
    original = "The juniper calibration receipt records reference code JOURNEY-7462."
    filler = "Routine fixture notes about weather and tool readiness. " * 25
    transcript = [original, "Acknowledged."]
    for i in range(60):
        transcript.append(f"Entry {i} {filler}")
    assert sum(map(get_token_count, transcript)) > 8_000
    for index, content in enumerate(transcript):
        await context.context_manager.add_chunk(
            current.id,
            current.agent_id,
            "user_message" if index % 2 == 0 else "assistant_message",
            {"content": content},
            token_count=get_token_count(content),
        )
    await context.context_manager.add_chunk(
        other.id, other.agent_id, "user_message", {"content": "juniper calibration secret"}
    )

    window = SimpleNamespace(state={}, context_budget=8_000)
    active, summary, recent, boundary = await prepare_continuity(
        current.id, window, context=context.context_manager, sessions=session.session_manager
    )
    assert boundary
    assert original not in [message["content"] for message in active]
    assert await collect_archive_evidence(current.id, "juniper calibration") == []
    found = await collect_archive_evidence(current.id, "juniper calibration", boundary_id=boundary)
    assert [(chunk.session_id, chunk.payload["content"]) for chunk, _ in found] == [
        (current.id, original)
    ]
    messages = build_context_messages(
        "Use the evidence to answer.",
        summary,
        active,
        PromptAssembler(session_budget=1_000),
        None,
        recent,
        found,
        "What is the juniper calibration reference?",
        0,
        [],
        8_000,
    )
    get_setting = request_gate.config.get
    settings = {"max_tokens": 256, "request_projection_enabled": True}
    monkeypatch.setattr(request_gate.config, "get", lambda key: settings.get(key, get_setting(key)))
    gate = await request_gate.evaluate_request(
        messages,
        session=SimpleNamespace(context_window=8_000, context_window_model="fixture-model"),
        provider=SimpleNamespace(model="fixture-model"),
        tool_defs=[],
        session_id=current.id,
        agent_id=current.agent_id,
    )

    assert gate.failure is None
    assert gate.request_tokens <= gate.effective_budget == 8_000
    assert any("JOURNEY-7462" in message["content"] for message in gate.messages)


@pytest.mark.asyncio
async def test_markdown_search_finds_continuation_chunks_by_section_path(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr(pipeline, "db", database)
    monkeypatch.setattr(session, "db", database)
    current = await session.session_manager.create()
    rag = pipeline.RAGPipeline(
        config=pipeline.RAGConfig(chunk_size=64, chunk_overlap=0, enable_embeddings=False)
    )
    document = Document(
        source="operations.md",
        doc_type="markdown",
        content=(
            "# Zephyrlatch\n\n"
            + "Service initialization completes after the transport reports ready. " * 12
            + "\n\nRecovery receipt identifier is JOURNEY-7462."
        ),
    )
    chunks = await rag.index_document(document, current.id)
    receipt = next(chunk for chunk in chunks if "JOURNEY-7462" in chunk.payload["text"])
    assert "Zephyrlatch" not in receipt.payload["text"]

    hits = await rag.search("Zephyrlatch", current.id, top_k=len(chunks))
    assert receipt.id in {hit.chunk.id for hit in hits}
    assert "Zephyrlatch" not in next(
        hit.chunk.payload["text"] for hit in hits if hit.chunk.id == receipt.id
    )
