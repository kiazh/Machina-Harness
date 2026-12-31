"""Gateway RPC features for the control plane (fleet, worktrees, ship, ACP
client, triggers, team identity).

All handlers validate untrusted params and return bounded, redaction-safe
views.  The Activity Fleet panel, CLI, and HTTP surfaces consume the same
contracts; future web clients can call these methods through ``/rpc`` or the
REST routes in ``machina.api.routes``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from machina.acp_client import (
    AcpClientError,
    AcpPermissionBridge,
    acp_client_manager,
    discover_acp_agents,
)
from machina.control_plane import durable_turns
from machina.control_plane.ship import ShipError, ship_service
from machina.control_plane.team import TeamError
from machina.control_plane.team_store import team_mode_enabled, team_store
from machina.control_plane.triggers import TriggerError, trigger_service, triggers_enabled
from machina.control_plane.worktrees import (
    WorktreeError,
    worktree_manager,
    worktree_public,
)
from machina.core.config import config
from machina.db.connection import db
from machina.gateway.context import current_rpc_actor
from machina.gateway.errors import INVALID_PARAMS, NOT_FOUND, OPERATION_FAILED, RpcError
from machina.gateway.features._common import _bool, _int, _require_local_transport, _str

if TYPE_CHECKING:
    from machina.gateway.server import Gateway

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _rpc_error(error: Exception, *, invalid=INVALID_PARAMS) -> RpcError:
    status = int(getattr(error, "http_status", 400) or 400)
    message = str(error)
    if status == 404:
        return RpcError(NOT_FOUND, message)
    if status >= 500:
        return RpcError(OPERATION_FAILED, message)
    return RpcError(invalid, message)


def _actor() -> dict[str, str]:
    return current_rpc_actor()


async def _git_branch(cwd: str) -> str:
    if not cwd or not os.path.isdir(cwd):
        return ""
    try:
        from machina.control_plane.worktrees import CommandResult, run_argv

        result: CommandResult = await run_argv(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], cwd, timeout=2.0
        )
        if result.returncode == 0:
            branch = result.stdout.strip()
            return "" if branch == "HEAD" else branch[:120]
    except Exception:
        return ""
    return ""


# ─── Worktrees + ship ───────────────────────────────────────────────────────


async def worktrees_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    repo_root = _str(params, "repoRoot", required=False, max_len=1000) or None
    limit = _int(params, "limit", 50, 1, 200)
    records = await worktree_manager.list_records(repo_root, limit=limit)
    return {"worktrees": [worktree_public(record) for record in records]}


async def worktrees_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    worktree_id = _str(params, "worktreeId", max_len=64)
    record = await worktree_manager.get_record(worktree_id)
    if record is None:
        raise RpcError(NOT_FOUND, "worktree not found")
    record = {**record, **(await worktree_manager.inspect(record))}
    return {"worktree": worktree_public(record)}


async def worktrees_cleanup(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "worktrees.cleanup")
    worktree_id = _str(params, "worktreeId", max_len=64)
    if not _bool(params, "confirm", default=False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to clean up a worktree")
    discard = _bool(params, "discard", default=False)
    try:
        record = await worktree_manager.cleanup(
            worktree_id,
            force_discard=discard,
            reason="cleaned up by operator" if discard else "cleanup",
        )
    except WorktreeError as error:
        raise _rpc_error(error) from error
    return {"worktree": worktree_public(record)}


def _checks_param(params: dict[str, Any]) -> Any:
    checks = params.get("checks")
    if checks is None:
        return []
    if not isinstance(checks, list) or len(checks) > 16:
        raise RpcError(INVALID_PARAMS, "checks must be a list of at most 16 argv specs")
    return checks


async def ship_plan(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "ship.plan")
    worktree_id = _str(params, "worktreeId", required=False, max_len=64) or None
    workspace = _str(params, "workspace", required=False, max_len=1000)
    if not worktree_id and not workspace:
        raise RpcError(INVALID_PARAMS, "worktreeId or workspace is required")
    actor = _actor()
    try:
        row = await ship_service.plan(
            workspace or ".",
            base_branch=_str(params, "baseBranch", required=False, max_len=100) or None,
            title=_str(params, "title", required=False, max_len=240),
            body=_str(params, "body", required=False, max_len=60_000),
            checks=_checks_param(params),
            commit=_bool(params, "commit", default=True),
            push=_bool(params, "push", default=False),
            pr=_bool(params, "pr", default=False),
            draft=_bool(params, "draft", default=True),
            repo=_str(params, "repo", required=False, max_len=200) or None,
            session_id=_str(params, "sessionId", required=False, max_len=64) or None,
            worktree_id=worktree_id,
            change_id=_str(params, "changeId", required=False, max_len=80) or None,
            task_id=_str(params, "taskId", required=False, max_len=64) or None,
            actor=actor["principal"],
        )
    except ShipError as error:
        raise _rpc_error(error) from error
    return {"ship": row}


async def ship_execute(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "ship.execute")
    ship_id = _str(params, "shipId", max_len=64)
    confirm = _bool(params, "confirm", default=False)
    digest = _str(params, "digest", required=False, max_len=128)
    try:
        ship = await ship_service.execute(
            ship_id, confirm=confirm, digest=digest, actor=_actor()["principal"]
        )
    except ShipError as error:
        raise _rpc_error(error) from error
    return {"ship": ship}


async def ship_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    ship_id = _str(params, "shipId", max_len=64)
    ship = await ship_service.get(ship_id)
    if ship is None:
        raise RpcError(NOT_FOUND, "ship run not found")
    return {"ship": ship}


async def ship_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", required=False, max_len=64) or None
    rows = await ship_service.list(session_id=session_id, limit=_int(params, "limit", 20, 1, 100))
    return {"ships": rows}


async def ship_abort(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "ship.abort")
    ship_id = _str(params, "shipId", max_len=64)
    try:
        ship = await ship_service.abort(ship_id, actor=_actor()["principal"])
    except ShipError as error:
        raise _rpc_error(error) from error
    return {"ship": ship}


# ─── ACP client ─────────────────────────────────────────────────────────────


async def acp_discover(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw, params
    return {"agents": discover_acp_agents(), "sessions": acp_client_manager.list_sessions()}


async def acp_connect(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    agent = _str(params, "agent", max_len=48)
    mode = (_str(params, "permissionMode", required=False, max_len=16) or "ask").lower()
    if mode not in ("ask", "deny"):
        raise RpcError(
            INVALID_PARAMS,
            "permissionMode must be ask or deny (auto-allow is not available over RPC)",
        )
    timeout = params.get("permissionTimeout", 120)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not (0.05 <= float(timeout) <= 3600)
    ):
        raise RpcError(INVALID_PARAMS, "permissionTimeout must be 0.05-3600 seconds")
    cwd_raw = _str(params, "cwd", required=False, max_len=1000)
    machina_session_id = _str(params, "machinaSessionId", required=False, max_len=64)
    if machina_session_id:
        try:
            session_uuid = uuid.UUID(machina_session_id)
        except ValueError:
            raise RpcError(INVALID_PARAMS, "machinaSessionId must be a UUID") from None
        session = await gw.get_session({"sessionId": str(session_uuid)})
    else:
        from machina.core.session import session_manager

        session = await session_manager.create(title=f"ACP: {agent[:60]}")
    if not cwd_raw:
        pinned = (
            session.state.get("desktop_workspace_root") if isinstance(session.state, dict) else None
        )
        cwd_raw = (
            pinned
            if isinstance(pinned, str) and pinned
            else str(config.get("workspace_root") or os.getcwd())
        )
    cwd = Path(cwd_raw).expanduser()
    if not cwd.is_dir():
        raise RpcError(INVALID_PARAMS, "cwd must be an existing directory")
    bridge = AcpPermissionBridge(
        mode=mode,
        allow_read=True,
        timeout=float(timeout),
        session_id=str(session.id),
        cwd=str(cwd.resolve()),
    )
    try:
        info = await acp_client_manager.connect(
            agent, cwd=cwd.resolve(), bridge=bridge, prompt_timeout=600.0
        )
    except AcpClientError as error:
        raise _rpc_error(error) from error
    await team_store.audit(
        None,
        actor_principal=_actor()["principal"],
        action="acp.session_connected",
        resource_type="acp_session",
        resource_id=str(info.get("id") or ""),
        detail={"agent": agent, "machinaSessionId": str(session.id), "mode": mode},
    )
    return {
        "session": info,
        "machinaSessionId": str(session.id),
        "acpSessionId": info.get("acpSessionId"),
    }


async def acp_sessions(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw, params
    return {"sessions": acp_client_manager.list_sessions()}


async def acp_session_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    try:
        status = await acp_client_manager.status(session_id)
    except AcpClientError as error:
        raise _rpc_error(error) from error
    return {**status, "untrusted": True, "external": True}


async def acp_prompt(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    text = _str(params, "text", max_len=20_000)
    acp_session_id = _str(params, "acpSessionId", required=False, max_len=256) or None
    timeout = params.get("timeout")
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not (0.05 <= float(timeout) <= 3600)
    ):
        raise RpcError(INVALID_PARAMS, "timeout must be 0.05-3600 seconds")
    try:
        result = await acp_client_manager.prompt(
            session_id, text, acp_session_id=acp_session_id, timeout=timeout
        )
    except AcpClientError as error:
        raise _rpc_error(error) from error
    return {"result": result}


async def acp_prompt_start(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    text = _str(params, "text", max_len=20_000)
    acp_session_id = _str(params, "acpSessionId", required=False, max_len=256) or None
    timeout = params.get("timeout")
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not (0.05 <= float(timeout) <= 3600)
    ):
        raise RpcError(INVALID_PARAMS, "timeout must be 0.05-3600 seconds")
    try:
        return await acp_client_manager.start_prompt(
            session_id, text, acp_session_id=acp_session_id, timeout=timeout
        )
    except AcpClientError as error:
        raise _rpc_error(error) from error


async def acp_prompt_steer(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    text = _str(params, "text", max_len=20_000)
    acp_session_id = _str(params, "acpSessionId", required=False, max_len=256) or None
    timeout = params.get("timeout")
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not (0.05 <= float(timeout) <= 3600)
    ):
        raise RpcError(INVALID_PARAMS, "timeout must be 0.05-3600 seconds")
    try:
        return await acp_client_manager.steer_prompt(
            session_id, text, acp_session_id=acp_session_id, timeout=timeout
        )
    except AcpClientError as error:
        raise _rpc_error(error) from error


async def acp_cancel(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    acp_session_id = _str(params, "acpSessionId", required=False, max_len=256) or None
    try:
        return await acp_client_manager.cancel(session_id, acp_session_id=acp_session_id)
    except AcpClientError as error:
        raise _rpc_error(error) from error


async def acp_close(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw
    session_id = _str(params, "sessionId", max_len=64)
    try:
        info = await acp_client_manager.close(session_id)
    except AcpClientError as error:
        raise _rpc_error(error) from error
    return {"closed": True, "session": info}


async def acp_resolve_permission(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    from machina.core.approval_service import ApprovalError, approval_service
    from machina.gateway.features._common import notify_approval_resolved
    from machina.gateway.features.mode import _rpc_approval_error

    request_id = _str(params, "requestId", max_len=64)
    machina_session_id = _str(params, "machinaSessionId", max_len=64)
    verdict = _str(params, "verdict", max_len=16).lower()
    if verdict not in ("approved", "denied", "cancelled", "expired"):
        raise RpcError(INVALID_PARAMS, "verdict must be approved, denied, cancelled, or expired")
    grant = _str(params, "grant", required=False, max_len=16) or "once"
    actor = _actor()
    try:
        decision = await approval_service.resolve(
            request_id,
            session_id=machina_session_id,
            verdict=verdict,
            grant=grant,
            principal=actor["principal"],
        )
    except ApprovalError as error:
        raise _rpc_approval_error(error) from error
    record = decision.record
    notify_approval_resolved(
        gw,
        request_id,
        decision.verdict,
        session_id=str(record.get("session_id") or machina_session_id),
        turn_id=str(record.get("turn_id") or ""),
    )
    await team_store.audit(
        None,
        actor_principal=actor["principal"],
        action="acp.permission_resolved",
        resource_type="approval",
        resource_id=request_id,
        detail={"verdict": decision.verdict, "sessionId": machina_session_id},
    )
    return {
        "approval": {"requestId": request_id, "status": decision.verdict},
        "event": {
            "type": "approval.resolved",
            "requestId": request_id,
            "sessionId": str(record.get("session_id") or machina_session_id),
            "turnId": str(record.get("turn_id") or ""),
            "status": decision.verdict,
        },
    }


# ─── Triggers ───────────────────────────────────────────────────────────────


def _trigger_create_params(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": _str(params, "name", max_len=120),
        "kind": _str(params, "kind", max_len=16),
        "session_id": _str(params, "sessionId", max_len=64),
        "secret_env": _str(params, "secretEnv", max_len=65),
        "prompt_template": _str(params, "promptTemplate", required=False, max_len=5000),
        "allowed_events": params.get("allowedEvents"),
        "require_approval": _bool(params, "requireApproval", default=True),
        "max_payload_bytes": _int(params, "maxPayloadBytes", 262_144, 1024, 1_048_576),
        "rate_limit_per_minute": _int(params, "rateLimitPerMinute", 30, 1, 600),
    }


async def triggers_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    values = _trigger_create_params(params)
    try:
        trigger = await trigger_service.create(**values, actor=_actor()["principal"])
    except TriggerError as error:
        raise _rpc_error(error) from error
    return {"trigger": trigger}


async def triggers_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    limit = _int(params, "limit", 100, 1, 200)
    return {"triggers": await trigger_service.list(limit=limit)}


async def triggers_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    trigger = await trigger_service.get(_str(params, "triggerId", max_len=64))
    if trigger is None:
        raise RpcError(NOT_FOUND, "trigger not found")
    return {"trigger": trigger}


async def triggers_update(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    trigger_id = _str(params, "triggerId", max_len=64)
    kwargs: dict[str, Any] = {"actor": _actor()["principal"]}
    if "enabled" in params:
        kwargs["enabled"] = _bool(params, "enabled")
    if "allowedEvents" in params:
        kwargs["allowed_events"] = params.get("allowedEvents")
    if "promptTemplate" in params:
        kwargs["prompt_template"] = _str(params, "promptTemplate", required=False, max_len=5000)
    if "requireApproval" in params:
        kwargs["require_approval"] = _bool(params, "requireApproval")
    if "rateLimitPerMinute" in params:
        kwargs["rate_limit_per_minute"] = _int(params, "rateLimitPerMinute", 30, 1, 600)
    if "secretEnv" in params:
        kwargs["secret_env"] = _str(params, "secretEnv", max_len=65)
    if "name" in params:
        kwargs["name"] = _str(params, "name", max_len=120)
    try:
        trigger = await trigger_service.update(trigger_id, **kwargs)
    except TriggerError as error:
        raise _rpc_error(error) from error
    return {"trigger": trigger}


async def triggers_delete(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    trigger_id = _str(params, "triggerId", max_len=64)
    if not await trigger_service.delete(trigger_id, actor=_actor()["principal"]):
        raise RpcError(NOT_FOUND, "trigger not found")
    return {"deleted": True, "id": trigger_id}


async def triggers_deliveries(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    trigger_id = _str(params, "triggerId", max_len=64)
    limit = _int(params, "limit", 50, 1, 200)
    return {"deliveries": await trigger_service.list_deliveries(trigger_id, limit=limit)}


async def triggers_delivery_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    delivery = await trigger_service.get_delivery(_str(params, "deliveryId", max_len=64))
    if delivery is None:
        raise RpcError(NOT_FOUND, "delivery not found")
    return {"delivery": delivery}


async def triggers_approve(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    try:
        delivery = await trigger_service.approve(
            _str(params, "deliveryId", max_len=64), actor=_actor()["principal"]
        )
    except TriggerError as error:
        raise _rpc_error(error) from error
    return {"delivery": delivery}


async def triggers_reject(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    if gw is not None:
        gw.require_db()
    try:
        delivery = await trigger_service.reject(
            _str(params, "deliveryId", max_len=64),
            actor=_actor()["principal"],
            reason=_str(params, "reason", required=False, max_len=200),
        )
    except TriggerError as error:
        raise _rpc_error(error) from error
    return {"delivery": delivery}


# ─── Team identity ──────────────────────────────────────────────────────────


async def _team_me_payload() -> dict[str, Any]:
    actor = _actor()
    principal = actor["principal"]
    method = actor["method"]
    if not db.connected:
        return {
            "principal": principal,
            "method": method,
            "teamMode": team_mode_enabled(),
            "user": None,
            "teams": [],
            "available": False,
        }
    user = await team_store.find_user(principal)
    teams_raw = await team_store.list_teams(principal)
    teams: list[dict[str, Any]] = []
    for team in teams_raw[:8]:
        members: list[dict[str, Any]] = []
        try:
            members = await team_store.list_members(team["id"], principal)
        except TeamError:
            members = []
        teams.append({**team, "members": members})
    return {
        "principal": principal,
        "method": method,
        "teamMode": team_mode_enabled(),
        "user": user,
        "teams": teams,
        "available": True,
    }


async def team_me(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del gw, params
    return await _team_me_payload()


async def team_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        team = await team_store.create_team(
            _str(params, "name", max_len=120),
            actor_principal=_actor()["principal"],
            slug=_str(params, "slug", required=False, max_len=64) or None,
        )
    except TeamError as error:
        raise _rpc_error(error) from error
    return {"team": team}


async def team_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    del params
    actor = _actor()
    if not db.connected:
        raise RpcError(OPERATION_FAILED, "database is not connected")
    gw.require_db()
    return {
        "teams": await team_store.list_teams(actor["principal"]),
        "teamMode": team_mode_enabled(),
    }


async def team_members(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return {
            "members": await team_store.list_members(
                _str(params, "teamId", max_len=64), _actor()["principal"]
            )
        }
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_invite(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        invitation = await team_store.invite_member(
            _str(params, "teamId", max_len=64),
            _actor()["principal"],
            role=_str(params, "role", max_len=16),
            email=_str(params, "email", required=False, max_len=200),
            ttl_hours=_int(params, "ttlHours", 72, 1, 720),
        )
    except TeamError as error:
        raise _rpc_error(error) from error
    return {"invitation": invitation}


async def team_accept_invitation(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.accept_invitation(
            _str(params, "token", max_len=256),
            principal=_actor()["principal"],
            display_name=_str(params, "displayName", required=False, max_len=120),
            email=_str(params, "email", required=False, max_len=200),
        )
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_list_invitations(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return {
            "invitations": await team_store.list_invitations(
                _str(params, "teamId", max_len=64), _actor()["principal"]
            )
        }
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_revoke_invitation(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        invitation = await team_store.revoke_invitation(
            _str(params, "teamId", max_len=64),
            _str(params, "invitationId", max_len=64),
            _actor()["principal"],
        )
    except TeamError as error:
        raise _rpc_error(error) from error
    return {"invitation": invitation}


async def team_change_role(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        member = await team_store.change_role(
            _str(params, "teamId", max_len=64),
            _actor()["principal"],
            _str(params, "userId", max_len=64),
            _str(params, "role", max_len=16),
        )
    except TeamError as error:
        raise _rpc_error(error) from error
    return {"member": member}


async def team_remove_member(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.remove_member(
            _str(params, "teamId", max_len=64),
            _actor()["principal"],
            _str(params, "userId", max_len=64),
        )
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_transfer(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.transfer_ownership(
            _str(params, "teamId", max_len=64),
            _actor()["principal"],
            _str(params, "userId", max_len=64),
        )
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_audit(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return {
            "events": await team_store.list_audit(
                _str(params, "teamId", max_len=64),
                _actor()["principal"],
                limit=_int(params, "limit", 100, 1, 200),
            )
        }
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_session_acl(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.list_session_acl(
            _str(params, "sessionId", max_len=64),
            _actor()["principal"],
            method=_actor()["method"],
        )
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_grant_acl(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        entry = await team_store.grant_session_access(
            _str(params, "sessionId", max_len=64),
            _actor()["principal"],
            subject_type=_str(params, "subjectType", max_len=16),
            subject_id=_str(params, "subjectId", max_len=64),
            access=_str(params, "access", max_len=16),
            method=_actor()["method"],
        )
    except TeamError as error:
        raise _rpc_error(error) from error
    return {"acl": entry}


async def team_revoke_acl(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.revoke_session_access(
            _str(params, "sessionId", max_len=64),
            _actor()["principal"],
            subject_type=_str(params, "subjectType", max_len=16),
            subject_id=_str(params, "subjectId", max_len=64),
            method=_actor()["method"],
        )
    except TeamError as error:
        raise _rpc_error(error) from error


async def team_transfer_session_owner(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    try:
        return await team_store.set_session_owner_by_actor(
            _str(params, "sessionId", max_len=64),
            _actor()["principal"],
            owner_user_id=_str(params, "ownerUserId", required=False, max_len=64) or None,
            owner_team_id=_str(params, "ownerTeamId", required=False, max_len=64) or None,
            method=_actor()["method"],
        )
    except TeamError as error:
        raise _rpc_error(error) from error


# ─── Fleet overview (aggregates every control-plane section) ─────────────────


async def _interop_harness_rows() -> list[dict[str, Any]]:
    from machina import interop

    def collect() -> list[dict[str, Any]]:
        results, meta = interop.detect_cached(refresh=False)
        runs = interop.supported_runs()
        rows: list[dict[str, Any]] = []
        for result in results.values():
            hint = runs.get(result.platform) if interop.run_supported(result.platform) else None
            rows.append(
                {
                    "key": result.platform,
                    "label": result.label,
                    "installed": bool(result.installed),
                    "version": result.version,
                    "running": bool(result.running),
                    "registered": bool(result.registered),
                    "scope": (result.scopes or [None])[0],
                    "runSupported": hint is not None,
                    "runHint": hint,
                    "cached": bool(meta.get("cached")),
                }
            )
        return rows

    return await asyncio.to_thread(collect)


async def _worktree_rows(limit: int = 20) -> list[dict[str, Any]]:
    records = await worktree_manager.list_records(limit=limit)
    parent_ids: list[uuid.UUID] = []
    for record in records:
        parent = record.get("parent_session_id")
        if parent:
            with contextlib.suppress(ValueError):
                parent_ids.append(uuid.UUID(str(parent)))
    titles: dict[str, str] = {}
    if parent_ids and db.connected:
        try:
            rows = await db.fetch(
                "SELECT id, title FROM sessions WHERE id = ANY($1::uuid[])", parent_ids
            )
            titles = {str(row["id"]): str(row["title"] or "") for row in rows}
        except Exception:
            titles = {}
    result: list[dict[str, Any]] = []
    for record in records:
        item = worktree_public(record) or {}
        parent = record.get("parent_session_id")
        item["parentTitle"] = titles.get(str(parent), "") if parent else ""
        if record.get("status") in ("active", "retained", "merged") and record.get("worktree_path"):
            try:
                live = await worktree_manager.inspect(record)
                item["dirty"] = bool(live.get("dirty"))
                item["changedFiles"] = list(
                    live.get("changedFiles") or item.get("changedFiles") or []
                )
                item["aheadCommits"] = int(live.get("aheadCommits") or 0)
                item["behindCommits"] = int(live.get("behindCommits") or 0)
                item["diffStat"] = str(live.get("diffStat") or item.get("diffStat") or "")
                item["headCommit"] = str(live.get("headCommit") or item.get("headCommit") or "")
                item["unmerged"] = bool(live.get("unmerged"))
                item["live"] = True
            except Exception as error:
                item["live"] = False
                item["liveError"] = type(error).__name__
        else:
            item["dirty"] = bool(item.get("changedFiles"))
            item["behindCommits"] = item.get("behindCommits", 0)
            item["live"] = False
        result.append(item)
    return result


def _acp_session_row(
    info: dict[str, Any], *, status: dict[str, Any] | None = None
) -> dict[str, Any]:
    status = status or {}
    pending = list(status.get("pendingApprovals") or [])
    history = list(status.get("history") or [])
    prompt_state = dict(status.get("promptState") or info.get("promptState") or {})
    preview = ""
    for event in reversed(history):
        if event.get("type") == "text" and event.get("content"):
            preview = str(event.get("content"))[:200]
            break
    return {
        "id": str(info.get("id") or ""),
        "agent": info.get("agent"),
        "vendor": info.get("vendor"),
        "cwd": info.get("cwd"),
        "state": info.get("state"),
        "processAlive": bool(info.get("processAlive")),
        "processId": info.get("processId"),
        "agentInfo": info.get("agentInfo"),
        "sessions": info.get("sessions") or [],
        "machinaSessionId": info.get("machinaSessionId"),
        "turnId": info.get("turnId"),
        "permissionMode": info.get("permissionMode"),
        "stats": info.get("stats") or {},
        "promptState": prompt_state,
        "pendingApprovals": pending,
        "pendingApprovalCount": len(pending),
        "historyTail": history[-12:],
        "preview": preview,
        "branch": info.get("branch") or "",
        "externalAuthority": True,
    }


async def _acp_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for info in acp_client_manager.list_sessions():
        status: dict[str, Any] | None = None
        try:
            status = await acp_client_manager.status(str(info.get("id") or ""))
        except Exception as error:
            logger.debug("fleet acp status failed: %s", type(error).__name__)
        row = _acp_session_row(info, status=status)
        row["branch"] = await _git_branch(str(row.get("cwd") or ""))
        rows.append(row)
    return rows


async def _trigger_rows(limit: int = 50) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    triggers = await trigger_service.list(limit=limit)
    trigger_names = {row["id"]: row["name"] for row in triggers}
    deliveries: list[dict[str, Any]] = []
    for trigger in triggers[:20]:
        try:
            rows = await trigger_service.list_deliveries(trigger["id"], limit=8)
        except Exception:
            rows = []
        pending_count = sum(1 for row in rows if row.get("status") == "pending_approval")
        trigger["pendingDeliveries"] = pending_count
        trigger["lastDelivery"] = rows[0] if rows else None
        for row in rows:
            if row.get("status") == "pending_approval" or len(deliveries) < 20:
                row["triggerName"] = trigger_names.get(trigger["id"], "")
                deliveries.append(row)
    deliveries.sort(key=lambda row: str(row.get("createdAt") or ""), reverse=True)
    return triggers, deliveries[:30]


async def fleet_overview(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """One bounded, honest snapshot for the TUI Activity Fleet panel."""
    del gw, params
    sources: list[dict[str, Any]] = []

    def mark(name: str, ok: bool, error: str = "") -> None:
        sources.append({"name": name, "ok": ok, "error": error[:200]})

    agents: list[dict[str, Any]] = []
    try:
        agents = discover_acp_agents()
        mark("agents", True)
    except Exception as error:
        mark("agents", False, type(error).__name__)

    harnesses: list[dict[str, Any]] = []
    try:
        harnesses = await _interop_harness_rows()
        mark("harnesses", True)
    except Exception as error:
        mark("harnesses", False, type(error).__name__)

    acp_sessions: list[dict[str, Any]] = []
    try:
        acp_sessions = await _acp_rows()
        mark("acp", True)
    except Exception as error:
        mark("acp", False, type(error).__name__)

    worktrees: list[dict[str, Any]] = []
    try:
        worktrees = await _worktree_rows()
        mark("worktrees", True)
    except Exception as error:
        mark("worktrees", False, type(error).__name__)

    ships: list[dict[str, Any]] = []
    try:
        ships = await ship_service.list(limit=10)
        mark("ships", True)
    except Exception as error:
        mark("ships", False, type(error).__name__)

    triggers: list[dict[str, Any]] = []
    deliveries: list[dict[str, Any]] = []
    if not triggers_enabled():
        mark("triggers", True, "disabled")
    elif not db.connected:
        mark("triggers", False, "database is not connected")
    else:
        try:
            triggers, deliveries = await _trigger_rows()
            mark("triggers", True)
        except Exception as error:
            mark("triggers", False, type(error).__name__)

    team: dict[str, Any] = {
        "principal": _actor()["principal"],
        "method": _actor()["method"],
        "teamMode": team_mode_enabled(),
        "user": None,
        "teams": [],
        "available": False,
    }
    try:
        team = await _team_me_payload()
        mark("team", True)
    except Exception as error:
        mark("team", False, type(error).__name__)

    # Worktree tag for ACP sessions whose cwd matches a worktree path.
    for row in acp_sessions:
        match = next(
            (item for item in worktrees if item.get("path") and item.get("path") == row.get("cwd")),
            None,
        )
        if match is not None:
            row["worktreeId"] = match.get("id")
            row["worktreeBranch"] = match.get("branch")
            if not row.get("branch"):
                row["branch"] = match.get("branch") or ""

    connected_names = {str(row.get("agent")) for row in acp_sessions if row.get("state") == "ready"}
    for row in agents:
        row["connected"] = str(row.get("name")) in connected_names
    harness_rows = [
        {**row, "connected": str(row.get("key")) in connected_names} for row in harnesses
    ]
    pending_approvals = sum(int(row.get("pendingApprovalCount") or 0) for row in acp_sessions)
    running_prompts = sum(
        1 for row in acp_sessions if (row.get("promptState") or {}).get("running")
    )
    active_worktrees = sum(1 for row in worktrees if row.get("status") in ("active", "creating"))
    retained_worktrees = sum(1 for row in worktrees if row.get("status") == "retained")
    pending_deliveries = sum(1 for row in deliveries if row.get("status") == "pending_approval")
    error_sessions = sum(
        1
        for row in acp_sessions
        if row.get("state") in ("failed", "closed")
        or (row.get("promptState") or {}).get("stopReason") in ("failed", "refusal")
        or (row.get("promptState") or {}).get("error")
    )
    counts = {
        "connectedAgents": len([row for row in agents if row.get("connected")]),
        "foundAgents": len([row for row in agents if row.get("found")]),
        "liveAcpSessions": len(acp_sessions),
        "runningAcpPrompts": running_prompts,
        "pendingApprovals": pending_approvals,
        "errorSessions": error_sessions,
        "activeWorktrees": active_worktrees,
        "retainedWorktrees": retained_worktrees,
        "pendingTriggers": sum(
            1 for row in triggers if row.get("enabled") and row.get("pendingDeliveries")
        ),
        "pendingDeliveries": pending_deliveries,
        "activeTriggers": sum(1 for row in triggers if row.get("enabled")),
        "teams": len(team.get("teams") or []),
    }
    return {
        "generatedAt": _now(),
        "sources": sources,
        "counts": counts,
        "agents": agents,
        "harnesses": harness_rows,
        "acpSessions": acp_sessions,
        "worktrees": worktrees,
        "ships": ships,
        "triggers": triggers,
        "triggerDeliveries": deliveries,
        "team": team,
        "settings": {
            "triggersEnabled": triggers_enabled(),
            "teamMode": team_mode_enabled(),
            "worktreeIsolation": str(config.get("delegate_worktree_isolation") or "auto"),
            "pushNotificationsEnabled": bool(config.get("push_notifications_enabled")),
        },
    }


async def triggers_status_reset(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Expire stale pending trigger approvals (operator maintenance)."""
    gw.require_db()
    del params
    expired = await trigger_service.expire_stale_pending()
    return {"expired": expired}


async def durable_turns_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    session_id = _str(params, "sessionId", required=False, max_len=64) or None
    return {
        "turns": await durable_turns.list_turns(session_id, limit=_int(params, "limit", 30, 1, 100))
    }


async def durable_turn_cancel(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    session_id = _str(params, "sessionId", max_len=64)
    turn_id = _str(params, "turnId", required=False, max_len=64) or None
    try:
        row = await durable_turns.cancel_turn(session_id, turn_id=turn_id)
    except durable_turns.DurableTurnError as error:
        raise _rpc_error(error) from error
    return {"turn": row}


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value, default=str)
        return value
    except Exception:
        return str(value)
