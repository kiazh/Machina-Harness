"""Tool result persistence applies secret redaction."""

from __future__ import annotations

import uuid

import pytest

from machina.core.tool_results import ToolResultRecorder


class _Host:
    def __init__(self):
        self.agent_id = "harness"
        self.recorder = ToolResultRecorder(self)

    async def _ensure_artifact_view(self, item, session_id):
        return await self.recorder.ensure_artifact_view(item, session_id)


@pytest.mark.asyncio
async def test_record_action_redacts_secret_in_durable_chunk():
    host = _Host()
    session_id = uuid.uuid4()
    pending: list[dict] = []
    item = {
        "name": "read_file",
        "args": {"path": "x"},
        "result": "token sk-abcdefghijklmnopqrstuvwxyz0123456789",
    }
    await host.recorder.record_action(item, session_id, pending, [])
    assert pending
    payload = pending[0]["payload"]
    assert "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in payload["result"]
    assert "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in payload["result_preview"]
    assert "[REDACTED" in payload["result"]


@pytest.mark.asyncio
async def test_record_action_redacts_secret_in_arguments():
    host = _Host()
    session_id = uuid.uuid4()
    pending: list[dict] = []
    secret = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    item = {
        "name": "terminal",
        "args": {"command": f"curl -H 'Authorization: Bearer {secret}' https://example.test"},
        "result": "ok",
    }
    await host.recorder.record_action(item, session_id, pending, [])
    assert pending
    payload = pending[0]["payload"]
    assert secret not in str(payload["args"])
    assert "[REDACTED" in str(payload["args"])


@pytest.mark.asyncio
async def test_oversized_secret_result_is_not_retained_as_an_artifact(monkeypatch):
    from machina.core import tool_views

    stored: list[object] = []

    async def store(*args, **kwargs):
        stored.append((args, kwargs))
        return {"artifact_id": "must-not-be-used"}

    monkeypatch.setattr(tool_views.artifact_store, "store", store)
    secret = "sk-ant-" + "A" * 48
    result = "prefix\n" + secret + "\n" + ("safe filler line\n" * 1000)

    view, artifact_id = await tool_views.bounded_tool_view(
        "read_file",
        result,
        session_id=uuid.uuid4(),
        agent_id="harness",
    )

    assert stored == []
    assert artifact_id is None
    assert secret not in view
    assert "no_artifact" in view


@pytest.mark.asyncio
async def test_record_action_leaves_normal_output_unchanged():
    host = _Host()
    session_id = uuid.uuid4()
    pending: list[dict] = []
    item = {
        "name": "read_file",
        "args": {"path": "x"},
        "result": "read ok",
    }
    await host.recorder.record_action(item, session_id, pending, [])
    assert pending[0]["payload"]["result"] == "read ok"
    assert pending[0]["payload"]["result_preview"] == "read ok"
