"""Planned operations become live without weakening their ownership checks."""

from __future__ import annotations

import pytest

from machina.gateway.errors import RpcError


class _Gateway:
    def require_db(self) -> None:
        return None


def _agent(name: str):
    class _Definition:
        def to_dict(self):
            return {
                "name": name,
                "description": "test agent",
                "system_prompt": "",
                "tools": [],
                "model": None,
                "provider": None,
            }

    return _Definition()


@pytest.mark.asyncio
async def test_agent_get_returns_one_definition(monkeypatch) -> None:
    from machina.core.agent_def import agent_registry
    from machina.gateway.features.agents import agent_get

    async def get(name: str):
        return _agent(name) if name == "tester" else None

    monkeypatch.setattr(agent_registry, "get", get)

    payload = await agent_get(_Gateway(), {"name": "tester"})
    assert payload["agent"]["name"] == "tester"

    with pytest.raises(RpcError, match="unknown agent"):
        await agent_get(_Gateway(), {"name": "missing"})


@pytest.mark.asyncio
async def test_artifact_list_and_get_are_session_scoped(monkeypatch) -> None:
    import uuid

    from machina.core.artifacts import ArtifactError
    from machina.gateway.features import artifacts as artifact_feature

    session_id = uuid.uuid4()

    class _Session:
        id = session_id
        agent_id = "harness"

    class _ArtifactGateway(_Gateway):
        async def get_session(self, _params):
            return _Session()

    async def list_artifacts(*, session_id: uuid.UUID, limit: int = 50):
        assert session_id == _Session.id
        assert limit == 10
        return [{"artifact_id": "a-1", "kind": "tool_output", "content_bytes": 12}]

    async def describe(artifact_id, *, session_id: uuid.UUID, agent_id: str):
        if artifact_id != "a-1":
            raise ArtifactError("artifact not found or not accessible", code="denied")
        return {"artifact_id": artifact_id, "kind": "tool_output"}

    monkeypatch.setattr(artifact_feature.artifact_store, "list", list_artifacts)
    monkeypatch.setattr(artifact_feature.artifact_store, "describe", describe)

    listed = await artifact_feature.artifact_list(
        _ArtifactGateway(), {"sessionId": "s", "limit": 10}
    )
    assert listed["artifacts"][0]["artifact_id"] == "a-1"

    fetched = await artifact_feature.artifact_get(
        _ArtifactGateway(), {"sessionId": "s", "artifactId": "a-1"}
    )
    assert fetched["artifact"]["kind"] == "tool_output"

    with pytest.raises(RpcError, match="not accessible"):
        await artifact_feature.artifact_get(
            _ArtifactGateway(), {"sessionId": "s", "artifactId": "missing"}
        )


@pytest.mark.asyncio
async def test_workspace_get_returns_truth_only_facts(monkeypatch) -> None:
    from machina.gateway.features import workspace as workspace_feature

    class _Service:
        workspace_id = "ws-1"

        def status_facts(self):
            return {"root": "repo", "trust": "trusted", "openFiles": 2}

    monkeypatch.setattr(workspace_feature, "_service", lambda _gw: _Service())

    payload = await workspace_feature.workspace_get(_Gateway(), {"workspaceId": "ws-1"})
    assert payload["workspace"]["root"] == "repo"
    assert "content" not in payload["workspace"]

    with pytest.raises(RpcError, match="not open"):
        await workspace_feature.workspace_get(_Gateway(), {"workspaceId": "wrong"})


@pytest.mark.asyncio
async def test_approval_get_scopes_the_card_to_its_session(monkeypatch) -> None:
    from machina.gateway.features.mode import approval_get
    from machina.permissions import store

    record = {
        "request_id": "req-1",
        "session_id": "session-1",
        "turn_id": "turn-1",
        "status": "pending",
        "proposal": {"operation": "file.write", "targets": ["notes.txt"]},
    }

    async def get(request_id: str):
        return record if request_id == "req-1" else None

    monkeypatch.setattr(store, "get_approval", get)

    payload = await approval_get(_Gateway(), {"requestId": "req-1", "sessionId": "session-1"})
    assert payload["approval"]["requestId"] == "req-1"
    assert payload["approval"]["operation"] == "file.write"

    with pytest.raises(RpcError, match="belong"):
        await approval_get(_Gateway(), {"requestId": "req-1", "sessionId": "session-2"})

    with pytest.raises(RpcError, match="sessionId"):
        await approval_get(_Gateway(), {"requestId": "req-1"})

    with pytest.raises(RpcError, match="unknown approval"):
        await approval_get(_Gateway(), {"requestId": "missing", "sessionId": "session-1"})
