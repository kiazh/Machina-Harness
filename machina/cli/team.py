"""Local-first team identity CLI: teams, invitations, roles, ACLs, audit."""

from __future__ import annotations

import json
import os
from typing import Any

import typer

from machina.cli.common import _db_connected, _run
from machina.db.connection import db

app = typer.Typer(help="Manage durable teams, members, roles, invitations, and session ACLs.")


def _principal(override: str | None = None) -> str:
    if override and override.strip():
        return override.strip()
    return os.environ.get("MACHINA_OPERATOR_PRINCIPAL", "http").strip() or "http"


def _print(payload: Any, json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    else:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))


@app.command("whoami")
def whoami(
    principal: str | None = typer.Option(None, "--principal", help="Operator principal override"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show the local operator identity, user row, and team memberships."""

    async def run():
        actor = _principal(principal)
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_mode_enabled, team_store

            user = await team_store.find_user(actor)
            teams = await team_store.list_teams(actor)
            return {
                "principal": actor,
                "teamMode": team_mode_enabled(),
                "user": user,
                "teams": teams,
            }

    _print(_run(run()), json_output)


@app.command("create")
def create_team(
    name: str = typer.Argument(...),
    slug: str | None = typer.Option(None, "--slug"),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Create a team and make the operator its owner."""

    async def run():
        actor = _principal(principal)
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {"team": await team_store.create_team(name, actor_principal=actor, slug=slug)}

    _print(_run(run()), json_output)


@app.command("list")
def list_teams(
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List teams the principal belongs to."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {"teams": await team_store.list_teams(_principal(principal))}

    _print(_run(run()), json_output)


@app.command("members")
def members(
    team_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List team members and roles."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {"members": await team_store.list_members(team_id, _principal(principal))}

    _print(_run(run()), json_output)


@app.command("invite")
def invite(
    team_id: str = typer.Argument(...),
    role: str = typer.Option(..., "--role"),
    email: str = typer.Option("", "--email"),
    ttl_hours: int = typer.Option(72, "--ttl-hours", min=1, max=720),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Mint a one-time invitation token (shown once; only its hash is stored)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "invitation": await team_store.invite_member(
                    team_id,
                    _principal(principal),
                    role=role,
                    email=email,
                    ttl_hours=ttl_hours,
                )
            }

    _print(_run(run()), json_output)


@app.command("accept")
def accept(
    token: str = typer.Argument(...),
    display_name: str = typer.Option("", "--display-name"),
    email: str = typer.Option("", "--email"),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Accept an invitation as the authenticated principal."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.accept_invitation(
                token,
                principal=_principal(principal),
                display_name=display_name,
                email=email,
            )

    _print(_run(run()), json_output)


@app.command("invitations")
def invitations(
    team_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List team invitations (never token secrets)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "invitations": await team_store.list_invitations(team_id, _principal(principal))
            }

    _print(_run(run()), json_output)


@app.command("revoke-invitation")
def revoke_invitation(
    team_id: str = typer.Argument(...),
    invitation_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Revoke an unused invitation."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "invitation": await team_store.revoke_invitation(
                    team_id, invitation_id, _principal(principal)
                )
            }

    _print(_run(run()), False)


@app.command("role")
def change_role(
    team_id: str = typer.Argument(...),
    user_id: str = typer.Argument(...),
    role: str = typer.Option(..., "--role"),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Change a member's role (last-owner and privilege-escalation guards apply)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "member": await team_store.change_role(
                    team_id, _principal(principal), user_id, role
                )
            }

    _print(_run(run()), False)


@app.command("remove")
def remove_member(
    team_id: str = typer.Argument(...),
    user_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Remove a member or leave a team (last owner cannot be removed)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.remove_member(team_id, _principal(principal), user_id)

    _print(_run(run()), False)


@app.command("leave")
def leave_team(
    team_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Leave a team as the current principal."""

    async def run():
        actor = _principal(principal)
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            user = await team_store.find_user(actor)
            if user is None:
                raise typer.BadParameter("principal has no user account")
            return await team_store.remove_member(team_id, actor, user["id"])

    _print(_run(run()), False)


@app.command("transfer")
def transfer(
    team_id: str = typer.Argument(...),
    user_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Transfer team ownership to another member."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.transfer_ownership(team_id, _principal(principal), user_id)

    _print(_run(run()), False)


@app.command("audit")
def audit(
    team_id: str = typer.Argument(...),
    limit: int = typer.Option(100, "--limit", min=1, max=200),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show team audit events (admin/owner only)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "events": await team_store.list_audit(team_id, _principal(principal), limit=limit)
            }

    _print(_run(run()), json_output)


@app.command("acl")
def acl(
    session_id: str = typer.Argument(...),
    principal: str | None = typer.Option(None, "--principal"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show one session's ownership and ACL entries."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.list_session_acl(
                session_id, _principal(principal), method="api_key"
            )

    _print(_run(run()), json_output)


@app.command("grant-acl")
def grant_acl(
    session_id: str = typer.Argument(...),
    subject_type: str = typer.Option(..., "--subject-type", help="user or team"),
    subject_id: str = typer.Option(..., "--subject-id"),
    access: str = typer.Option(..., "--access", help="read, write, or manage"),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Grant a user/team session access (requires manage access)."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "acl": await team_store.grant_session_access(
                    session_id,
                    _principal(principal),
                    subject_type=subject_type,
                    subject_id=subject_id,
                    access=access,
                    method="api_key",
                )
            }

    _print(_run(run()), False)


@app.command("revoke-acl")
def revoke_acl(
    session_id: str = typer.Argument(...),
    subject_type: str = typer.Option(..., "--subject-type"),
    subject_id: str = typer.Option(..., "--subject-id"),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Revoke a session ACL entry."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.revoke_session_access(
                session_id,
                _principal(principal),
                subject_type=subject_type,
                subject_id=subject_id,
                method="api_key",
            )

    _print(_run(run()), False)


@app.command("owner")
def session_owner(
    session_id: str = typer.Argument(...),
    user_id: str | None = typer.Option(None, "--user-id"),
    team_id: str | None = typer.Option(None, "--team-id"),
    principal: str | None = typer.Option(None, "--principal"),
) -> None:
    """Transfer session ownership to a user or team."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return await team_store.set_session_owner_by_actor(
                session_id,
                _principal(principal),
                owner_user_id=user_id,
                owner_team_id=team_id,
                method="api_key",
            )

    _print(_run(run()), False)


@app.command("users")
def list_users(
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List durable user rows."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {"users": await team_store.list_users()}

    _print(_run(run()), json_output)


@app.command("create-user")
def create_user(
    principal: str = typer.Argument(...),
    email: str = typer.Option("", "--email"),
    display_name: str = typer.Option("", "--display-name"),
    actor: str | None = typer.Option(None, "--actor"),
) -> None:
    """Pre-provision a durable user row for an OIDC subject/principal."""

    async def run():
        async with _db_connected():
            await db.initialize_runtime_schema()
            from machina.control_plane.team_store import team_store

            return {
                "user": await team_store.create_user(
                    _principal(actor),
                    principal=principal,
                    email=email,
                    display_name=display_name,
                )
            }

    _print(_run(run()), False)
