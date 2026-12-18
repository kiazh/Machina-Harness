"""Local Notch transport for one approved focused-control press."""

from machina.gateway.errors import INVALID_PARAMS, UNAUTHORIZED, RpcError
from machina.gateway.features._common import _int, _str, _uuid
from machina.gateway.local_transport import notch_local
from machina.resident import desktop


def _require_notch(gw) -> None:
    if not notch_local():
        raise RpcError(UNAUTHORIZED, "This desktop action requires the authenticated local notch")
    gw.require_db()


async def resident_desktop_claim(gw, params: dict) -> dict:
    _require_notch(gw)
    token = await desktop.claim(_uuid(params, "id"))
    return {"token": str(token) if token else None}


async def resident_desktop_finish(gw, params: dict) -> dict:
    _require_notch(gw)
    result = _str(params, "outcome", max_len=20)
    if result not in desktop.OUTCOMES:
        raise RpcError(INVALID_PARAMS, "Invalid desktop result")
    count = _int(params, "stepsDone", 0, 0, 8) if "stepsDone" in params else None
    observation = _str(params, "observation", required=False, max_len=3000) or None
    accepted = await desktop.finish(
        _uuid(params, "id"), _uuid(params, "token"), result, count, observation
    )
    return {"accepted": accepted}


async def resident_desktop_pending(gw, params: dict) -> dict:
    _require_notch(gw)
    approval_id = _str(params, "approvalId", required=False, max_len=128) or None
    return {"actions": await desktop.pending(approval_id)}


async def resident_desktop_active(gw, params: dict) -> dict:
    _require_notch(gw)
    return {"active": await desktop.active(_uuid(params, "id"), _uuid(params, "token"))}
