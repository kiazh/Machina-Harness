"""Human management of learned personality and actual memory-policy feedback."""

from __future__ import annotations

from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features._common import _str, _uuid
from machina.memory.growth import growth_store, require_growth_enabled


def _require_enabled():
    try:
        require_growth_enabled()
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None


async def growth_get(gw, params):
    gw.require_db()
    session = await gw.get_session(params)
    return {
        "growth": await growth_store.get(session.agent_id),
        "episodes": await growth_store.episodes(session.agent_id, session.id),
        "rsi": await growth_store.rsi_status(session.agent_id),
    }


async def growth_teach(gw, params):
    _require_enabled()
    gw.require_db()
    session = await gw.get_session(params)
    try:
        notes = await growth_store.teach(
            session.agent_id,
            _str(params, "kind", max_len=20),
            _str(params, "key", max_len=64),
            _str(params, "content", max_len=500),
        )
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    return {"notes": notes}


async def growth_feedback(gw, params):
    _require_enabled()
    gw.require_db()
    session = await gw.get_session(params)
    try:
        accepted = await growth_store.feedback(
            session.agent_id, _uuid(params, "episodeId"), params.get("reward"), session.id
        )
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    return {"accepted": accepted}


async def growth_forget(gw, params):
    gw.require_db()
    session = await gw.get_session(params)
    return {"removed": await growth_store.forget(session.agent_id, _str(params, "key", max_len=90))}


async def growth_install_policy(gw, params):
    _require_enabled()
    gw.require_db()
    session = await gw.get_session(params)
    try:
        await growth_store.install_policy(session.agent_id, params.get("policy"))
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    return {"installed": True}


async def growth_rollback(gw, params):
    """A human can restore a retained revision, even with learning disabled."""
    gw.require_db()
    session = await gw.get_session(params)
    try:
        restored = await growth_store.rollback(session.agent_id, params.get("revision"))
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    return {"restored": restored}


async def growth_proposals(gw, params):
    """List self-improvement proposals for the Activity > RSI panel."""
    gw.require_db()
    from machina.memory.proposals import proposal_store

    session = await gw.get_session(params)
    status = params.get("status")
    if status is not None and not isinstance(status, str):
        raise RpcError(INVALID_PARAMS, "status must be a string")
    return {
        "proposals": await proposal_store.list(session.agent_id, status=status),
        "rsi": await growth_store.rsi_status(session.agent_id),
    }


async def growth_proposal_accept(gw, params):
    """Accept one proposal: schedule it to apply on next launch."""
    gw.require_db()
    from machina.memory.proposals import proposal_store

    session = await gw.get_session(params)
    try:
        accepted = await proposal_store.accept(session.agent_id, _uuid(params, "proposalId"))
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    if accepted is None:
        raise RpcError(INVALID_PARAMS, "proposal not found or not pending")
    return {"proposal": accepted}


async def growth_proposal_decline(gw, params):
    gw.require_db()
    from machina.memory.proposals import proposal_store

    session = await gw.get_session(params)
    try:
        declined = await proposal_store.decline(session.agent_id, _uuid(params, "proposalId"))
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from None
    return {"declined": declined}
