"""Mode + approval feature handlers (Phase D/E)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from machina.core.config import config
from machina.gateway.errors import INVALID_PARAMS, TURN_IN_PROGRESS, RpcError

if TYPE_CHECKING:
    from machina.gateway.server import Gateway

from machina.gateway.features._common import _bool, _int, _str

logger = logging.getLogger(__name__)

_EXECUTION_MODE_ENV = "MACHINA_EXECUTION_MODE"


def sync_execution_mode_env(mode: str, *, persist: bool) -> None:
    """Keep the ``MACHINA_EXECUTION_MODE`` shadow in step with a mode write.

    ``Config.get`` reads ``MACHINA_<KEY>`` (env / ``.env``) *before* the
    in-memory attribute, so a global mode write that only calls ``Config.set``
    is silently shadowed by a pre-existing ``MACHINA_EXECUTION_MODE`` — e.g.
    the ``.env`` line ``machina mode X`` leaves behind — and a requested
    downgrade is ignored while ``grant_full_default`` keeps granting.

    Mirror the CLI's ``_sync_env_shadow``: always update the process
    environment so ``config.get`` reflects the request immediately, and mirror
    it into ``.env`` for the durable path so a saved default survives
    restarts. A failed ``.env`` write only warns (the in-process value already
    took effect).
    """
    try:
        from machina.security.env_file import sync_env_shadow

        sync_env_shadow(_EXECUTION_MODE_ENV, mode, persist=persist)
    except (OSError, ValueError) as error:
        logger.warning(
            "execution_mode: .env sync failed for %s (%s)",
            _EXECUTION_MODE_ENV,
            type(error).__name__,
        )


async def mode_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    from machina.core.session_mode import get_session_mode, resolve_effective_mode

    session_id = params.get("sessionId", params.get("session_id"))
    if session_id:
        effective = await resolve_effective_mode(str(session_id))
        return {
            "mode": effective,
            "session_mode": get_session_mode(str(session_id)),
            "default": config.get("execution_mode"),
            "backend": _backend(str(session_id)),
        }
    return {"mode": config.get("execution_mode"), "backend": _backend()}


async def policy_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Return the ordered operator rules that gate pending actions.

    Read-only and side-effect free: the broker evaluates the same config list
    on every guard. A malformed list is reported instead of guessed at, which
    is also why the broker fails closed when parsing raises.
    """
    from machina.platform.rules import PolicySet, RuleError

    try:
        policy = PolicySet.from_mappings(config.get("policy_rules") or ())
    except RuleError as error:
        raise RpcError(INVALID_PARAMS, f"policy_rules is invalid: {error}") from error
    return {
        "rules": [
            {
                "action": rule.action,
                "resource": rule.resource,
                "effect": rule.effect.value,
                "source": rule.source,
            }
            for rule in policy.rules
        ],
        "count": len(policy.rules),
    }


async def permission_evaluate(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Dry-run the broker decision for one proposed action.

    Uses the exact request builder, risk policy, grants, and ordered rules the
    broker uses, but never creates an approval row or an execution claim.
    """
    from machina.permissions.broker import permission_broker
    from machina.permissions.policy import MODES, build_request

    operation = _str(params, "operation", max_len=80)
    mode = _str(params, "mode", required=False, max_len=20).lower()
    if mode and mode not in MODES:
        raise RpcError(INVALID_PARAMS, "mode must be ask|workspace|sandbox|full")
    backend = _str(params, "backend", required=False, max_len=20).lower() or "host"
    if backend not in ("host", "sandbox"):
        raise RpcError(INVALID_PARAMS, "backend must be host|sandbox")

    def _strings(key: str, *, limit: int = 32, max_len: int = 500) -> list[str]:
        raw = params.get(key) or []
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise RpcError(INVALID_PARAMS, f"{key} must be a list of strings")
        if len(raw) > limit:
            raise RpcError(INVALID_PARAMS, f"{key} may contain at most {limit} items")
        if any(len(item) > max_len for item in raw):
            raise RpcError(INVALID_PARAMS, f"{key} items must be at most {max_len} characters")
        return raw

    def _raw(key: str, *, max_len: int) -> str:
        value = params.get(key) or ""
        if not isinstance(value, str):
            raise RpcError(INVALID_PARAMS, f"{key} must be a string")
        if len(value) > max_len:
            raise RpcError(INVALID_PARAMS, f"{key} is too long (max {max_len} characters)")
        return value

    capabilities = _strings("capabilities", limit=32, max_len=80)
    session_id = params.get("sessionId") or params.get("session_id")
    if session_id:
        session = await gw.get_session(params)
        session_id = str(session.id)
    try:
        request = build_request(
            operation=operation,
            targets=_strings("targets"),
            argv=_strings("argv", limit=64),
            shell_payload=_raw("shell", max_len=20_000),
            cwd=_str(params, "cwd", required=False, max_len=2_000),
            content=_raw("content", max_len=200_000),
            mode=mode or None,
            backend=backend,
            agent_id=_str(params, "agentId", required=False, max_len=80),
            session_id=str(session_id or ""),
            capabilities=capabilities,
            network=_strings("network", limit=16, max_len=2_000),
            tool=_str(params, "tool", required=False, max_len=80),
            timeout=_int(params, "timeout", 60, 1, 3600),
        )
    except (ValueError, OSError) as error:
        raise RpcError(INVALID_PARAMS, f"invalid action: {error}") from None
    decision = await permission_broker.preview(request)
    return {
        "verdict": decision.verdict,
        "reason": decision.reason,
        "operation": request.operation,
        "mode": request.mode,
        "backend": request.backend,
        "digest": request.digest,
        "sensitive": list(decision.sensitive),
        "approvalRequired": decision.verdict == "pending",
    }


async def mode_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Explicit mode activation (AH-AUDIT-001).

    scope=session (default): session-local only — never mutates the global
    default, so future sessions are unaffected. Full activation records a
    session-scoped grant AFTER the session override is staged; a grant-write
    failure leaves no partial elevation (override is rolled back).
    scope=global: explicit persistent-default change affecting subsequently
    created sessions only.
    """
    gw.require_db()
    from machina.core.session_mode import (
        clear_session_mode,
        get_effective_mode,
        set_session_mode,
    )

    mode = _str(params, "mode", max_len=20).lower()
    if mode not in ("ask", "workspace", "sandbox", "full"):
        raise RpcError(INVALID_PARAMS, "mode must be ask|workspace|sandbox|full")
    scope = str(params.get("scope") or "session").lower()
    if scope not in ("session", "global"):
        raise RpcError(INVALID_PARAMS, "scope must be session|global")
    if mode == "sandbox":
        from machina.core.runtime import runtime_services

        report = runtime_services.status()
        if report.get("sandbox") == "unavailable":
            raise RpcError(
                INVALID_PARAMS,
                "sandbox isolation unavailable (no Docker); staying in ask mode. "
                "Approve host ask mode instead — never a silent downgrade.",
            )
    if scope == "global":
        # Explicit future-session default: global mutation is the point.
        # Existing sessions keep their explicit session overrides.
        persist = _bool(params, "persist")
        config.set("execution_mode", mode, persist=persist)
        # F1: mirror the CLI's env/.env shadow, or a pre-existing
        # MACHINA_EXECUTION_MODE silently wins in Config.get and the
        # downgrade is ignored (grant_full_default keeps granting).
        sync_execution_mode_env(mode, persist=persist)
        return {"mode": mode, "scope": scope, "backend": _backend()}

    # Session-local activation: never touch the global default.
    from machina.permissions import store as _store

    session = (
        await gw.get_session(params)
        if params.get("sessionId") or params.get("session_id")
        else None
    )
    if session is None:
        raise RpcError(INVALID_PARAMS, "sessionId is required for session-scoped mode")
    from machina.core.turns import mutation_scope

    async with mutation_scope(session.id) as token:
        if token is None:
            raise RpcError(TURN_IN_PROGRESS, "stop the running reply before changing this session")
        sid = str(session.id)
        from machina.db.connection import db

        if db.connected:
            from machina.core.session_mode import activate_durable_mode

            await activate_durable_mode(sid, session.agent_id, mode)
            return {"mode": mode, "scope": scope, "backend": _backend(sid)}
        previous = get_effective_mode(sid)
        if mode == "full":
            # Stage the override first so policy sees the intended mode, then
            # persist the grant that actually authorizes it. Roll back the
            # override when the grant write fails: no partial elevation.
            set_session_mode(sid, mode)
            try:
                await _store.save_grant(
                    {
                        "session_id": sid,
                        "agent_id": session.agent_id,
                        "mode": "full",
                        "capability": "session",
                        "scope_path": None,
                        "scope_type": "file",
                        "grant_kind": "session",
                        "digest": "full-mode-session",
                    }
                )
            except Exception:
                # Atomicity: failure leaves no elevation behind.
                try:
                    if previous == config.get("execution_mode"):
                        clear_session_mode(sid)
                    else:
                        set_session_mode(sid, previous)
                except Exception:
                    clear_session_mode(sid)
                raise
        else:
            # Leaving full (or switching ask/workspace/sandbox): revoke the
            # session's full-mode grant, then record the session override.
            # Revocation failure must not leave full authority active under a
            # non-full label: keep the full override and surface the error.
            from machina.permissions.broker import permission_broker

            try:
                await permission_broker.revoke(sid)
            except Exception:
                set_session_mode(sid, "full")
                raise
            set_session_mode(sid, mode)
        return {"mode": mode, "scope": scope, "backend": _backend(sid)}


async def mode_revoke(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Revoke SESSION grants only (LP-07); the global default is untouched.

    Pass scope=global (CLI durable reset) to also reset the persistent default.
    Session scope explicitly selects ask, regardless of the global default.
    """
    gw.require_db()
    from machina.core.session_mode import set_session_mode
    from machina.permissions.broker import permission_broker

    session = await gw.get_session(params)
    from machina.core.turns import mutation_scope

    async with mutation_scope(session.id) as token:
        if token is None:
            raise RpcError(TURN_IN_PROGRESS, "stop the running reply before changing this session")
        from machina.db.connection import db

        if db.connected:
            from machina.core.session_mode import activate_durable_mode

            n = await activate_durable_mode(str(session.id), session.agent_id, "ask")
            if params.get("scope") == "global":
                # F6: durable reset — persist the default (CLI parity) and sync
                # the env/.env shadow (F1) so it is not silently shadowed.
                config.set("execution_mode", "ask", persist=True)
                sync_execution_mode_env("ask", persist=True)
            return {"revoked": n, "mode": "ask", "scope": params.get("scope", "session")}
        n = await permission_broker.revoke(str(session.id))
        if str(params.get("scope") or "session") == "global":
            config.set("execution_mode", "ask", persist=True)
            sync_execution_mode_env("ask", persist=True)
            return {"revoked": n, "mode": "ask", "scope": "global"}
        set_session_mode(str(session.id), "ask")
        return {"revoked": n, "mode": "ask", "scope": "session"}


async def approvals_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    gw.require_db()
    from machina.permissions import store as _store

    session = await gw.get_session(params)
    return {"approvals": await _store.list_pending(str(session.id))}


async def approval_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Return one approval card, scoped to its owning session."""
    gw.require_db()
    from machina.permissions import store as _store
    from machina.protocol import approval_fields

    request_id = _str(params, "requestId", max_len=64)
    record = await _store.get_approval(request_id)
    if record is None:
        raise RpcError(INVALID_PARAMS, "unknown approval")
    bound_session = params.get("sessionId", params.get("session_id"))
    if bound_session is None or not str(bound_session).strip():
        raise RpcError(INVALID_PARAMS, "sessionId is required to prove approval ownership")
    if str(bound_session) != str(record.get("session_id") or ""):
        raise RpcError(INVALID_PARAMS, "approval does not belong to this session")
    return {"approval": approval_fields(record)}


async def approvals_resolve(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Human principal resolves a pending approval (agents cannot self-approve).

    grant: once (default, exact action, single execution, nothing saved) or
    session (explicit reusable authority for the same operation+scope; content
    changes still re-approve). Saved immediately and durably on explicit choice.
    """
    gw.require_db()
    from machina.permissions import store as _store

    request_id = _str(params, "requestId", max_len=64)
    verdict = _str(params, "verdict", max_len=16).lower()
    if verdict not in ("approved", "denied", "cancelled", "expired"):
        raise RpcError(INVALID_PARAMS, "verdict must be approved|denied|cancelled|expired")
    grant = str(params.get("grant") or "once").lower()
    if grant not in ("once", "session"):
        raise RpcError(INVALID_PARAMS, "grant must be once|session")
    rec = await _store.get_approval(request_id)
    if rec is None:
        raise RpcError(INVALID_PARAMS, "unknown approval")
    # C4: the stored binding must be proven. A missing sessionId used to skip
    # the comparison entirely, so any request_id holder could resolve another
    # session's approval. Requiring it keeps HTTP and gateway transports equal.
    bound_session = params.get("sessionId", params.get("session_id"))
    if bound_session is None or not str(bound_session).strip():
        raise RpcError(INVALID_PARAMS, "sessionId is required to prove approval ownership")
    if str(bound_session) != str(rec.get("session_id") or ""):
        raise RpcError(INVALID_PARAMS, "approval does not belong to this session")

    # Authenticated principal: gateway token holder (human transport), never agent.
    async def _grant_in_transaction(conn: Any, raw: dict[str, Any]) -> None:
        # Explicit reusable authority (LP-03): exact reviewed capability set
        # (declared + policy-derived sensitive identities + operation) bound
        # to scope, with the exact digest so changed content re-approves.
        targets = [t for t in str(raw.get("target", "")).split("|") if t]
        await _store.save_grant(
            {
                "session_id": str(raw.get("session_id") or ""),
                "agent_id": raw.get("agent_id", ""),
                "mode": "ask",
                "capability": _store.grant_capability(raw),
                "scope_path": targets[0] if targets else None,
                "scope_type": "file",
                "grant_kind": "session",
                "digest": raw.get("digest", ""),
            },
            connection=conn,
            memory_only=conn is None,
        )

    resolved = await _store.resolve_decision(
        request_id,
        verdict,
        principal="tui",
        **(
            {"authorize": _grant_in_transaction}
            if verdict == "approved" and grant == "session"
            else {}
        ),
    )
    if resolved is None:
        raise RpcError(INVALID_PARAMS, "approval already consumed or not permitted")
    # Wake the awaiting turn (same process) and notify the UI.
    from machina.gateway.features._common import notify_approval_resolved

    notify_approval_resolved(
        gw,
        request_id,
        verdict,
        session_id=str(rec.get("session_id") or ""),
        turn_id=str(rec.get("turn_id") or ""),
        wake_label="mode.approvals_resolve",
        notify_label="mode.approvals_resolve",
    )
    return {"approval": {"requestId": request_id, "status": verdict}}


def _backend(session_id: str | None = None) -> str:
    try:
        from machina.core.session_mode import get_effective_mode

        if get_effective_mode(session_id) == "sandbox":
            return "sandbox"
        return "host"
    except Exception:
        return "host"


async def grant_full_default(session) -> bool:
    """Compatibility re-export of :func:`machina.core.session_mode.grant_full_default`."""
    from machina.core.session_mode import grant_full_default as _grant

    return await _grant(session)
