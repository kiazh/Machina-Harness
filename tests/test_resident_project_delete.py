"""Project deletion is explicit, local, and returns the refreshed life state."""

from __future__ import annotations

import uuid

import pytest

from machina.gateway.errors import NOT_FOUND, RpcError
from machina.gateway.features.resident import resident_project_delete


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        return None


@pytest.mark.asyncio
async def test_delete_unknown_project_is_not_found(monkeypatch) -> None:
    from machina.resident import life

    async def missing(_project_id: str) -> bool:
        return False

    monkeypatch.setattr(life, "delete_project", missing)
    with pytest.raises(RpcError) as caught:
        await resident_project_delete(_Gateway(), {"id": str(uuid.uuid4())})
    assert caught.value.code == NOT_FOUND


@pytest.mark.asyncio
async def test_delete_project_returns_fresh_life(monkeypatch) -> None:
    from machina.resident import life

    project_id = str(uuid.uuid4())
    seen: list[str] = []

    async def deleted(identifier: str) -> bool:
        seen.append(identifier)
        return True

    async def status() -> dict:
        return {"projects": [], "enabled": False}

    monkeypatch.setattr(life, "delete_project", deleted)
    monkeypatch.setattr(life, "status", status)
    result = await resident_project_delete(_Gateway(), {"id": project_id})
    assert result["deleted"] is True
    assert result["id"] == project_id
    assert result["life"]["projects"] == []
    assert seen == [project_id]
