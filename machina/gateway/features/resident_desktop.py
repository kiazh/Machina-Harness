"""Local Notch transport for one approved focused-control press."""

from machina.gateway.errors import INVALID_PARAMS, UNAUTHORIZED, RpcError
from machina.gateway.features._common import _str, _uuid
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
    accepted = await desktop.finish(_uuid(params, "id"), _uuid(params, "token"), result)
    return {"accepted": accepted}
