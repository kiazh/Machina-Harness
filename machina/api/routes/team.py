"""Durable team identity, invitations, roles, session ACLs, and audit routes.

Every route authenticates an operator credential (API key/OIDC; device tokens
are rejected).  The decision rules live in ``machina.control_plane.team`` and
PostgreSQL transactions in ``team_store``; these handlers only translate HTTP
payloads and map refusals (403 for privilege escalation/insufficient role, 404
for unknown/unreadable resources, 409 for conflicts) without leaking whether
another team's resource exists.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from machina.api.auth import AuthContext, require_operator
from machina.api.team_guard import auth_method, visible_session_ids
from machina.control_plane.team import TeamError
from machina.control_plane.team_store import team_mode_enabled, team_store

router = APIRouter()


class CreateTeamRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=64)


class InviteRequest(BaseModel):
    role: str = Field(..., min_length=1, max_length=16)
    email: str = Field(default="", max_length=200)
    ttlHours: int = Field(default=72, ge=1, le=720)


class AcceptInvitationRequest(BaseModel):
    token: str = Field(..., min_length=8, max_length=256)
    displayName: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=200)


class RoleChangeRequest(BaseModel):
    role: str = Field(..., min_length=1, max_length=16)


class TransferRequest(BaseModel):
    userId: str = Field(..., min_length=1, max_length=64)


class SessionAclGrantRequest(BaseModel):
    subjectType: str = Field(..., min_length=1, max_length=16)
    subjectId: str = Field(..., min_length=1, max_length=64)
    access: str = Field(..., min_length=1, max_length=16)


class SessionOwnerRequest(BaseModel):
    ownerUserId: str | None = Field(default=None, max_length=64)
    ownerTeamId: str | None = Field(default=None, max_length=64)


class CreateUserRequest(BaseModel):
    principal: str = Field(..., min_length=1, max_length=200)
    email: str = Field(default="", max_length=200)
    displayName: str = Field(default="", max_length=120)


def _team_http_error(error: TeamError) -> HTTPException:
    return HTTPException(error.http_status, {"type": error.code, "message": str(error)})


@router.post("/api/v1/teams")
async def create_team(
    req: CreateTeamRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        team = await team_store.create_team(req.name, actor_principal=auth.principal, slug=req.slug)
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"team": team}


@router.get("/api/v1/teams")
async def list_teams(auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    return {"teams": await team_store.list_teams(auth.principal), "teamMode": team_mode_enabled()}


@router.get("/api/v1/teams/{team_id}")
async def get_team(team_id: str, auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    try:
        return {"team": await team_store.get_team(team_id, auth.principal)}
    except TeamError as error:
        raise _team_http_error(error) from None


@router.get("/api/v1/teams/{team_id}/members")
async def list_members(
    team_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        return {"members": await team_store.list_members(team_id, auth.principal)}
    except TeamError as error:
        raise _team_http_error(error) from None


@router.post("/api/v1/teams/{team_id}/invitations")
async def create_invitation(
    team_id: str, req: InviteRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        invitation = await team_store.invite_member(
            team_id,
            auth.principal,
            role=req.role,
            email=req.email,
            ttl_hours=req.ttlHours,
        )
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"invitation": invitation}


@router.get("/api/v1/teams/{team_id}/invitations")
async def list_invitations(
    team_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        return {"invitations": await team_store.list_invitations(team_id, auth.principal)}
    except TeamError as error:
        raise _team_http_error(error) from None


@router.delete("/api/v1/teams/{team_id}/invitations/{invitation_id}")
async def revoke_invitation(
    team_id: str, invitation_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        invitation = await team_store.revoke_invitation(team_id, invitation_id, auth.principal)
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"invitation": invitation}


@router.post("/api/v1/teams/invitations/accept")
async def accept_invitation(
    req: AcceptInvitationRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        result = await team_store.accept_invitation(
            req.token,
            principal=auth.principal,
            display_name=req.displayName,
            email=req.email,
        )
    except TeamError as error:
        raise _team_http_error(error) from None
    return result


@router.patch("/api/v1/teams/{team_id}/members/{user_id}")
async def change_member_role(
    team_id: str,
    user_id: str,
    req: RoleChangeRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        member = await team_store.change_role(team_id, auth.principal, user_id, req.role)
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"member": member}


@router.delete("/api/v1/teams/{team_id}/members/{user_id}")
async def remove_member(
    team_id: str, user_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        return await team_store.remove_member(team_id, auth.principal, user_id)
    except TeamError as error:
        raise _team_http_error(error) from None


@router.post("/api/v1/teams/{team_id}/transfer")
async def transfer_team_ownership(
    team_id: str, req: TransferRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        return await team_store.transfer_ownership(team_id, auth.principal, req.userId)
    except TeamError as error:
        raise _team_http_error(error) from None


@router.get("/api/v1/teams/{team_id}/audit")
async def team_audit(
    team_id: str,
    limit: int = 100,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        return {"events": await team_store.list_audit(team_id, auth.principal, limit=limit)}
    except TeamError as error:
        raise _team_http_error(error) from None


@router.get("/api/v1/users")
async def list_users(auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    if auth.method != "api_key":
        raise HTTPException(403, "user administration requires the local operator API key")
    return {"users": await team_store.list_users()}


@router.post("/api/v1/users")
async def create_user(
    req: CreateUserRequest, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    if auth.method != "api_key":
        raise HTTPException(403, "user administration requires the local operator API key")
    try:
        user = await team_store.create_user(
            auth.principal,
            principal=req.principal,
            email=req.email,
            display_name=req.displayName,
        )
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"user": user}


@router.get("/api/v1/sessions/{session_id}/acl")
async def get_session_acl(
    session_id: str, auth: AuthContext = Depends(require_operator)
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    try:
        return await team_store.list_session_acl(sid, auth.principal, method=auth_method(auth))
    except TeamError as error:
        raise _team_http_error(error) from None


@router.post("/api/v1/sessions/{session_id}/acl")
async def grant_session_acl(
    session_id: str,
    req: SessionAclGrantRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    try:
        entry = await team_store.grant_session_access(
            sid,
            auth.principal,
            subject_type=req.subjectType,
            subject_id=req.subjectId,
            access=req.access,
            method=auth_method(auth),
        )
    except TeamError as error:
        raise _team_http_error(error) from None
    return {"acl": entry}


@router.delete("/api/v1/sessions/{session_id}/acl/{subject_type}/{subject_id}")
async def revoke_session_acl(
    session_id: str,
    subject_type: str,
    subject_id: str,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    try:
        return await team_store.revoke_session_access(
            sid,
            auth.principal,
            subject_type=subject_type,
            subject_id=subject_id,
            method=auth_method(auth),
        )
    except TeamError as error:
        raise _team_http_error(error) from None


@router.post("/api/v1/sessions/{session_id}/owner")
async def transfer_session_owner(
    session_id: str,
    req: SessionOwnerRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    try:
        return await team_store.set_session_owner_by_actor(
            sid,
            auth.principal,
            owner_user_id=req.ownerUserId,
            owner_team_id=req.ownerTeamId,
            method=auth_method(auth),
        )
    except TeamError as error:
        raise _team_http_error(error) from None


@router.get("/api/v1/team/me")
async def team_me(auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    """Identity summary for the calling principal (local-first orientation)."""
    user = await team_store.find_user(auth.principal) if auth.principal else None
    teams = await team_store.list_teams(auth.principal)
    visible = await visible_session_ids(auth)
    return {
        "principal": auth.principal,
        "method": auth.method,
        "teamMode": team_mode_enabled(),
        "user": user,
        "teams": teams,
        "visibleSessionsRestricted": visible is not None,
    }
