"""Work-view plan graph: review OpenSpec changes and run their tasks."""

from __future__ import annotations

from typing import Any

from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features._common import _bool, _require_local_transport, _str
from machina.plan import service


def _error(error: Exception) -> RpcError:
    return RpcError(INVALID_PARAMS, str(error))


async def plan_list(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.list")
    gw.require_db()
    include_archived = _bool(params, "includeArchived", default=False)
    try:
        changes = await service.list_changes(include_archived=include_archived)
    except ValueError as error:
        raise _error(error) from error
    return {"changes": changes}


async def plan_detail(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "plan.detail")
    gw.require_db()
    change_id = _str(params, "changeId", max_len=80)
    try:
        return {"change": await service.detail(change_id)}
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
    try:
        return {"change": await service.approve(change_id)}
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
    from machina.resident.daemon import restore

    await restore(gw)
    return result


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
    confirm = _bool(params, "confirm", default=False)
    try:
        return await service.archive(change_id, confirm=confirm)
    except ValueError as error:
        raise _error(error) from error
