"""Read-only engine discovery and local runtime reload/restart control."""

from typing import TYPE_CHECKING, Any

from machina import __version__
from machina.protocol import PROTOCOL_VERSION

if TYPE_CHECKING:
    from machina.gateway.server import Gateway


async def runtime_capabilities(gw: "Gateway", params: dict[str, Any]) -> dict[str, Any]:
    return {
        "engineVersion": __version__,
        "protocolVersion": PROTOCOL_VERSION,
        "supportedProtocolVersions": [1, PROTOCOL_VERSION],
        "storageProfile": "postgres",
        "database": "ready" if gw._db_ready else "not-initialized",
        "methods": sorted(gw._methods),
    }


async def tools_list(gw: "Gateway", params: dict[str, Any]) -> dict[str, Any]:
    """Return the live tool registry as first-class API data."""
    from machina.tools.base import registry

    include_schema = bool(params.get("includeSchema"))
    rows = []
    for name in sorted(registry.visible_tools):
        tool = registry._tools[name]
        row: dict[str, Any] = {
            "name": name,
            "description": tool.description,
            "effects": list(tool.effects),
        }
        if include_schema:
            row["parameters"] = tool.parameters
        rows.append(row)
    return {"tools": rows}


async def runtime_reload(gw: "Gateway", params: dict[str, Any]) -> dict[str, Any]:
    """Reload config/secrets/skills/connectors/plugins in place (local only)."""
    from machina.core.provider.aliases import canonical_provider
    from machina.gateway.errors import OPERATION_FAILED, RpcError
    from machina.gateway.features._common import _require_local_transport

    _require_local_transport(gw, "runtime.reload")
    try:
        report = await gw.runtime.reload()
    except Exception as error:
        raise RpcError(OPERATION_FAILED, f"runtime reload failed: {type(error).__name__}") from None
    from machina.core.config import config

    changed = list((report.get("config") or {}).get("changed") or [])
    if "model" in changed:
        gw.model = str(config.get("model") or gw.model)
    if "provider" in changed:
        gw.provider = canonical_provider(config.get("provider") or gw.provider)
    gw.reload_generation = int(getattr(gw, "reload_generation", 0)) + 1
    report["generation"] = gw.reload_generation
    report["model"] = gw.model
    report["provider"] = gw.provider
    return report


async def runtime_restart(gw: "Gateway", params: dict[str, Any]) -> dict[str, Any]:
    """Queue a local restart request and notify the terminal UI."""
    from machina.core.recovery import RestartRequestError, request_runtime_restart
    from machina.gateway.errors import INVALID_PARAMS, OPERATION_FAILED, RpcError
    from machina.gateway.features._common import _require_local_transport, _str, _uuid

    _require_local_transport(gw, "runtime.restart")
    reason = _str(params, "reason", required=False, max_len=500) or "requested via local gateway"
    session_id = None
    if params.get("sessionId") is not None:
        session_id = str(_uuid(params, "sessionId"))
        await gw.get_session({"sessionId": session_id})
    turn_id = _str(params, "turnId", required=False, max_len=64)
    try:
        report = await request_runtime_restart(
            session_id=session_id,
            turn_id=turn_id,
            reason=reason,
        )
    except RestartRequestError as error:
        code = (
            OPERATION_FAILED
            if "cooldown" in str(error) or "limit" in str(error)
            else INVALID_PARAMS
        )
        raise RpcError(code, str(error)) from None
    gw.notify_runtime_restart_requested(report)
    return report
