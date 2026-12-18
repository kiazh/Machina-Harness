"""Structured interactive questions for a running agent turn."""

from __future__ import annotations

import asyncio
import importlib
from unittest.mock import AsyncMock

import pytest

from machina.core.questions import QuestionBroker, QuestionOption


@pytest.mark.asyncio
async def test_question_broker_emits_options_and_resumes_with_answer():
    broker = QuestionBroker()
    emitted: list[dict] = []
    broker.bind("session", emitted.append)
    task = asyncio.create_task(
        broker.ask(
            "session",
            "Which stack?",
            [
                QuestionOption("option-1", "Next.js + React (recommended)"),
                QuestionOption("option-2", "Plain HTML"),
            ],
        )
    )
    await asyncio.sleep(0)
    assert emitted[0]["question"] == "Which stack?"
    assert [option["label"] for option in emitted[0]["options"]] == [
        "Next.js + React (recommended)",
        "Plain HTML",
    ]
    assert broker.answer("session", emitted[0]["requestId"], "Next.js + React (recommended)")
    assert await task == "Next.js + React (recommended)"


@pytest.mark.asyncio
async def test_question_broker_refuses_without_interactive_client():
    broker = QuestionBroker()
    result = await broker.ask(
        "session", "Which stack?", [QuestionOption("a", "A"), QuestionOption("b", "B")]
    )
    assert "No interactive client" in result


@pytest.mark.asyncio
async def test_question_broker_cancel_unblocks_pending_tool():
    broker = QuestionBroker()
    broker.bind("session", lambda _payload: None)
    task = asyncio.create_task(
        broker.ask("session", "Which stack?", [QuestionOption("a", "A"), QuestionOption("b", "B")])
    )
    await asyncio.sleep(0)
    broker.cancel_session("session")
    assert "cancelled" in (await task).lower()


@pytest.mark.asyncio
async def test_resident_worker_question_is_visible_only_to_its_owner():
    broker = QuestionBroker()
    broker.bind("worker", None, owner_session_id="maki")
    task = asyncio.create_task(
        broker.ask("worker", "Which profile?", ["Work", "Personal"], allow_other=False)
    )
    await asyncio.sleep(0)
    assert not task.done()
    assert broker.pending_for("unrelated") == []
    (question,) = broker.pending_for("maki")
    assert question["sessionId"] == "worker"
    assert question["allowOther"] is False
    request = question["requestId"]
    assert not broker.can_answer("unrelated", "worker", request)
    assert not broker.can_answer("maki", "maki", request)
    assert broker.can_answer("maki", "worker", request)
    assert not broker.answer("worker", request, "Some other profile")
    assert "already waiting" in await broker.ask("worker", "One more?", ["Yes", "No"])
    assert broker.answer("worker", request, "Work")
    assert await task == "Work"
    assert not broker.can_answer("maki", "worker", request)
    assert broker.pending_for("maki") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True])
async def test_notch_question_resumes_only_its_delegated_worker(
    disposable_postgres, monkeypatch, nested
):
    import httpx
    from fastapi import FastAPI

    from machina.api.routes.rpc import router
    from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
    from machina.core.models import AgentResponse
    from machina.core.orchestrator import Orchestrator
    from machina.core.questions import question_broker
    from machina.core.session import session_manager
    from machina.gateway.server import Gateway
    from machina.resident import store
    from machina.tools.agents import current_session_id
    from machina.tools.questions import ask_user

    database = disposable_postgres
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.orchestrator",
        "machina.core.session",
        "machina.core.usage",
        "machina.gateway.server",
        "machina.resident.batches",
        "machina.resident.initiative",
        "machina.resident.life",
        "machina.resident.presence",
        "machina.resident.reflection",
        "machina.resident.review",
        "machina.resident.rsi",
        "machina.resident.self_model",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN", "isolated-notch-question")
    monkeypatch.setattr("machina.api.auth.configured_key", lambda: "isolated-api-key")
    monkeypatch.setattr(agent_registry, "get", AsyncMock(return_value=BUILTIN_AGENTS["harness"]))
    parent = await session_manager.create(title="Resident test")
    unrelated = await session_manager.create(title="Harness test")
    await store.update_profile(session_id=str(parent.id))

    asking_worker = None

    class Child:
        async def run(self, session_id, task, **_kwargs):
            nonlocal asking_worker
            session = current_session_id.set(session_id)
            try:
                if nested and "\n## Assignment\nDelegate the question\n" in task:
                    result = await orchestration.delegate(
                        "harness",
                        "Ask which fixture profile to use",
                        parent_session_id=session_id,
                        _hop_count=2,
                    )
                    return AgentResponse(content=result.response, tokens_used=0)
                asking_worker = session_id
                answer = await ask_user(
                    "Which fixture profile should I use?",
                    [{"label": "Work"}, {"label": "Personal"}],
                    allow_other=False,
                )
                return AgentResponse(content=answer, tokens_used=0)
            finally:
                current_session_id.reset(session)

    app = FastAPI()
    app.include_router(router)
    gateway = Gateway(lambda _: None, owns_db=False, local_only=False, inherit_env_token=False)
    gateway.db_ready = True
    app.state.gateway = gateway
    orchestration = Orchestrator(agent_factory=lambda _: Child())
    worker = asyncio.create_task(
        orchestration.delegate(
            "harness",
            "Delegate the question" if nested else "Use the chosen fixture profile",
            parent_session_id=parent.id,
            _hop_count=1,
        )
    )
    question_broker.bind(unrelated.id, lambda _payload: None)
    other_question = asyncio.create_task(
        question_broker.ask(unrelated.id, "Another session?", ["Yes", "No"])
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://127.0.0.1",
            headers={"X-Machina-Notch": "isolated-notch-question"},
        ) as client:

            async def rpc(method, **params):
                return await client.post("/rpc", json={"method": method, "params": params})

            async with asyncio.timeout(5):
                while True:
                    pending = (
                        (await rpc("resident.status", includeQuestions=True))
                        .raise_for_status()
                        .json()["result"]["questions"]
                    )
                    if pending:
                        break
                    if worker.done():
                        pytest.fail(
                            f"Worker finished without a question: {worker.result().response}"
                        )
                    await asyncio.sleep(0.01)
            (question,) = pending
            (other,) = question_broker.pending_for(unrelated.id)
            assert question["question"] == "Which fixture profile should I use?"
            assert not worker.done()
            assert (await rpc("resident.status")).json()["result"].get("questions") is None
            assert (
                await rpc(
                    "question.answer",
                    sessionId=other["sessionId"],
                    requestId=other["requestId"],
                    answer="Yes",
                )
            ).status_code == 403
            options = {"sessionId": question["sessionId"], "requestId": question["requestId"]}
            assert (await rpc("question.answer", **options, answer="Unknown")).is_error
            assert (await rpc("question.answer", **options, answer="Work")).json() == {
                "result": {"answered": True}
            }
            result = await asyncio.wait_for(worker, 5)
            assert str(asking_worker) == question["sessionId"]
            assert (result.session_id != asking_worker) is nested
            assert result.status == "complete" and result.response == "User answered: Work"
            assert (await rpc("question.answer", **options, answer="Work")).status_code == 403
            assert not other_question.done()
    finally:
        worker.cancel()
        other_question.cancel()
        await asyncio.gather(worker, other_question, return_exceptions=True)
        question_broker.unbind(unrelated.id)
