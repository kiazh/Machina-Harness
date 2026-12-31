"""Team-mode authorization helpers shared by operator REST routes.

In the default single-operator mode (and for API-key/notch principals) these
helpers are no-ops that preserve historical shared access.  When
``team_mode=team`` is enabled, OIDC principals are isolated by durable
user/team ownership and explicit session ACL rows; missing access is reported
as 404 so callers cannot probe for another user's session ids (no IDOR).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import HTTPException

from machina.api.auth import AuthContext

logger = logging.getLogger(__name__)


def route_auth(auth: Any, principal: str | None = None) -> AuthContext:
    """Normalize FastAPI's dependency placeholder during direct unit calls.

    Real requests always inject an :class:`AuthContext`. Existing route tests
    call handler coroutines directly without passing auth; treating that
    placeholder as the historical operator API-key principal preserves
    single-operator behavior without weakening real request checks.
    """
    if isinstance(auth, AuthContext):
        return auth
    return AuthContext(principal=principal or "http", scopes=frozenset(), method="api_key")


def auth_method(auth: AuthContext) -> str:
    auth = route_auth(auth)
    if auth.method == "api_key":
        return "api_key"
    if auth.method == "notch":
        return "notch"
    return "oidc"


async def session_access(auth: AuthContext, session_id: uuid.UUID | str) -> str:
    from machina.control_plane.team_store import team_store

    auth = route_auth(auth)
    try:
        return await team_store.session_access(
            session_id, principal=auth.principal, method=auth_method(auth)
        )
    except Exception as error:
        logger.warning("team session access check failed (%s)", type(error).__name__)
        return "none"


async def require_session_access(
    auth: AuthContext,
    session_id: uuid.UUID | str,
    action: str,
    *,
    status_code: int = 404,
) -> str:
    from machina.control_plane import team as team_pure

    access = await session_access(auth, session_id)
    if not team_pure.access_satisfies(access, action):
        raise HTTPException(status_code, "session not found")
    return access


async def visible_session_ids(auth: AuthContext) -> set[uuid.UUID] | None:
    from machina.control_plane.team_store import team_store

    auth = route_auth(auth)
    try:
        return await team_store.visible_session_ids(auth.principal, auth_method(auth))
    except Exception as error:
        logger.warning("team visible-session lookup failed (%s)", type(error).__name__)
        return set()


async def require_optional_session_access(
    auth: AuthContext,
    session_id: uuid.UUID | str | None,
    action: str,
    *,
    field: str = "sessionId",
) -> str | None:
    """Require access when a session is named; in team mode require naming one.

    Some legacy routes treat an omitted session as a global operator listing or
    global memory store. In single-operator mode that remains allowed; an OIDC
    team user must scope the request to a session they can access.
    """
    from machina.control_plane.team_store import team_mode_enabled

    auth = route_auth(auth)
    if session_id is not None and str(session_id).strip():
        await require_session_access(auth, str(session_id).strip(), action)
        return str(session_id).strip()
    if team_mode_enabled() and auth_method(auth) == "oidc":
        raise HTTPException(403, f"{field} is required in team mode")
    return None


async def is_session_visible(auth: AuthContext, session_id: uuid.UUID | str | None) -> bool:
    """Whether *session_id* is in the caller's visible set."""
    visible = await visible_session_ids(auth)
    if visible is None:
        return True
    if not session_id:
        return False
    try:
        return uuid.UUID(str(session_id)) in visible
    except (TypeError, ValueError):
        return False


async def filter_sessions(auth: AuthContext, sessions: list[Any]) -> list[Any]:
    visible = await visible_session_ids(auth)
    if visible is None:
        return sessions
    return [session for session in sessions if getattr(session, "id", None) in visible]


async def claim_created_session(auth: AuthContext, session_id: uuid.UUID | str) -> None:
    """Bind a newly created session to the OIDC user in team mode."""
    from machina.control_plane.team_store import team_mode_enabled, team_store

    auth = route_auth(auth)
    if not team_mode_enabled() or auth.method != "oidc":
        return
    try:
        user = await team_store.ensure_user(auth.principal)
        await team_store.set_session_owner(session_id, owner_user_id=user["id"])
    except Exception as error:
        logger.warning("team session ownership assignment failed (%s)", type(error).__name__)
