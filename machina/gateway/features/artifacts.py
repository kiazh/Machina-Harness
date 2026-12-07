"""Session-scoped artifact metadata for first-class API clients."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from machina.core.artifacts import ArtifactError, artifact_store
from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features._common import _int, _str

if TYPE_CHECKING:
    from machina.gateway.server import Gateway


async def artifact_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """List retained artifact metadata for the active session (never content)."""
    gw.require_db()
    session = await gw.get_session(params)
    limit = _int(params, "limit", 50, 1, 200)
    try:
        rows = await artifact_store.list(session_id=session.id, limit=limit)
    except ArtifactError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    return {"artifacts": rows}


async def artifact_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Return one artifact's metadata, scoped to the active session."""
    gw.require_db()
    session = await gw.get_session(params)
    artifact_id = _str(params, "artifactId", max_len=64)
    try:
        metadata = await artifact_store.describe(
            artifact_id, session_id=session.id, agent_id=session.agent_id
        )
    except ArtifactError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    return {"artifact": metadata}
