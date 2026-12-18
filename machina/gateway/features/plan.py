"""Work-view plan graph: review OpenSpec changes and run their tasks."""

from __future__ import annotations

import uuid
from typing import Any

from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features._common import _bool, _require_local_transport, _str
from machina.plan import service
from machina.resident.daemon import restore


def _error(error: Exception) -> RpcError:
    return RpcError(INVALID_PARAMS, str(error))


def _session_id(params: dict[str, Any]) -> uuid.UUID | None:
    value = _str(params, "sessionId", required=False, max_len=64)
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        raise RpcError(INVALID_PARAMS, "sessionId must be a UUID") from None


async def plan_list(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.list")
    gw.require_db()
    include_archived = _bool(params, "includeArchived", default=False)
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    try:
        changes = await service.list_changes(
            include_archived=include_archived,
            workspace_root=workspace_root,
            session_id=_session_id(params),
        )
    except ValueError as error:
        raise _error(error) from error
    return {"changes": changes}


async def plan_detail(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.detail")
    gw.require_db()
    change_id = _str(params, "changeId", max_len=80)
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    try:
        return {
            "change": await service.detail(
                change_id, workspace_root, session_id=_session_id(params)
            )
        }
    except ValueError as error:
        raise _error(error) from error


async def plan_sync(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.sync")
    gw.require_db()
    try:
        changes = await service.list_changes()
    except ValueError as error:
        raise _error(error) from error
    return {"changes": changes}


async def plan_approve(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.approve")
    gw.require_db()
    change_id = _str(params, "changeId", max_len=80)
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    try:
        return {
            "change": await service.approve(
                change_id, workspace_root, session_id=_session_id(params)
            )
        }
    except ValueError as error:
        raise _error(error) from error


async def plan_task_start(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.task.start")
    gw.require_db()
    task_id = _str(params, "taskId", max_len=64)
    try:
        result = await service.start_task(task_id)
    except ValueError as error:
        raise _error(error) from error
    await restore(gw)
    return result


async def plan_clear(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.clear")
    gw.require_db()
    if not _bool(params, "confirm", default=False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to clear plans")
    scope = _str(params, "scope", required=False, max_len=10) or "finished"
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    try:
        cleared = await service.clear_changes(scope=scope, workspace_root=workspace_root)
    except ValueError as error:
        raise _error(error) from error
    return {"cleared": cleared}


async def plan_publish(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.publish")
    gw.require_db()
    if not _bool(params, "confirm", default=False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to publish")
    change_id = _str(params, "changeId", max_len=80)
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    target = _str(params, "target", required=False, max_len=10) or "issues"
    repo = _str(params, "repo", required=False, max_len=200) or None
    try:
        return await service.publish_change(
            change_id, target=target, repo=repo, workspace_root=workspace_root
        )
    except ValueError as error:
        raise _error(error) from error


async def plan_task_cancel(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.task.cancel")
    gw.require_db()
    task_id = _str(params, "taskId", max_len=64)
    try:
        return await service.cancel_task(task_id)
    except ValueError as error:
        raise _error(error) from error


async def plan_task_retry(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.task.retry")
    gw.require_db()
    task_id = _str(params, "taskId", max_len=64)
    try:
        return await service.retry_task(task_id)
    except ValueError as error:
        raise _error(error) from error


async def plan_task_done(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.task.done")
    gw.require_db()
    task_id = _str(params, "taskId", max_len=64)
    evidence = _str(params, "evidence", required=False, max_len=2_000)
    try:
        return await service.finish_task(task_id, evidence=evidence)
    except ValueError as error:
        raise _error(error) from error


async def plan_archive(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.archive")
    gw.require_db()
    change_id = _str(params, "changeId", max_len=80)
    workspace_root = _str(params, "workspaceRoot", required=False, max_len=500) or None
    confirm = _bool(params, "confirm", default=False)
    try:
        return await service.archive(
            change_id,
            confirm=confirm,
            workspace_root=workspace_root,
            session_id=_session_id(params),
        )
    except ValueError as error:
        raise _error(error) from error
