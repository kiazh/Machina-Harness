"""Durable team identity, roles/invitations, session ACL isolation, and audit."""

from __future__ import annotations

import uuid

import httpx
import pytest
import pytest_asyncio

import machina.api.auth as auth_module
from machina.api.app import create_app
from machina.api.auth import ALL_SCOPES, AuthContext
from machina.control_plane.team import (
    ACCESS_LEVELS,
    ROLES,
    TeamError,
    access_satisfies,
    can_assign_role,
    can_change_role,
    can_grant_access,
    can_manage_member,
    can_remove_member,
    effective_session_access,
    hash_invitation_token,
    invitation_usable,
    is_invitation_token,
    max_access,
    new_invitation_token,
    normalize_email,
    role_allows,
    role_rank,
    session_action_access,
    slugify_team,
    transfer_roles,
    validate_team_slug,
)
from machina.control_plane.team_store import team_store
from machina.core.session import session_manager
from machina.db.connection import db as shared_db

OPERATOR_KEY = "isolated-team-operator-key"


# ─── Pure role / ACL kernel ─────────────────────────────────────────────────


def test_role_lattice_permissions_are_monotonic() -> None:
    order = ["viewer", "member", "admin", "owner"]
    permissions = {
        role: {
            perm
            for perm in (
                "team.read",
                "session.read",
                "session.write",
                "session.create",
                "approval.resolve",
                "device.manage",
                "trigger.manage",
                "push.manage",
                "session.share",
                "session.manage",
                "member.invite",
                "member.remove",
                "member.role",
                "invite.revoke",
                "audit.read",
                "team.manage",
                "team.transfer",
                "team.delete",
            )
            if role_allows(role, perm)
        }
        for role in order
    }
    for lower, higher in zip(order, order[1:]):
        assert permissions[lower] <= permissions[higher], (lower, higher)
    assert role_rank("owner") > role_rank("admin") > role_rank("member") > role_rank("viewer")
    assert not role_allows("owner", "bogus")
    assert not role_allows("bogus", "team.read")
    assert [role_rank(role) for role in ROLES] == [3, 2, 1, 0]
    assert ACCESS_LEVELS == ("none", "read", "write", "manage")
    assert max_access("none", "read", "write") == "write"
    assert max_access(None, "bogus", "read") == "read"
    assert session_action_access("read") == "read"
    assert session_action_access("turn") == "write"
    assert session_action_access("share") == "manage"
    assert session_action_access("delete") == "manage"
    assert access_satisfies("write", "approval")
    assert not access_satisfies("read", "write")
    assert not access_satisfies(None, "read")
    assert (
        effective_session_access(is_owner=False, team_role="viewer", user_acl=None, team_acl=None)
        == "read"
    )
    assert effective_session_access(is_owner=False, team_role="member") == "write"
    assert effective_session_access(is_owner=False, team_role="admin") == "manage"
    assert effective_session_access(is_owner=True) == "manage"
    assert effective_session_access(is_owner=False, team_role="viewer", team_acl="write") == "write"


def test_role_assignment_removal_changes_and_transfer_guards() -> None:
    assert all(can_assign_role("owner", role) for role in ROLES)
    assert can_assign_role("admin", "member") and can_assign_role("admin", "viewer")
    assert not can_assign_role("admin", "admin") and not can_assign_role("admin", "owner")
    assert not any(can_assign_role("member", role) for role in ROLES)
    assert not any(can_assign_role("viewer", role) for role in ROLES)
    assert not can_assign_role("bogus", "member")
    assert can_manage_member("owner", "admin")
    assert can_manage_member("admin", "viewer")
    assert not can_manage_member("admin", "admin")
    assert not can_manage_member("admin", "owner")
    assert not can_manage_member("owner", "owner", is_self=True)
    # Last owner can never be removed, leave, or be demoted.
    assert not can_remove_member("owner", "owner", is_self=False, owner_count=1)
    assert not can_remove_member("owner", "owner", is_self=True, owner_count=1)
    assert can_remove_member("owner", "owner", is_self=True, owner_count=2)
    assert can_remove_member("owner", "admin", is_self=False, owner_count=1)
    assert can_remove_member("admin", "member", is_self=False, owner_count=1)
    assert not can_remove_member("admin", "owner", is_self=False, owner_count=2)
    assert can_remove_member("admin", "admin", is_self=True, owner_count=1)
    assert can_remove_member("member", "member", is_self=True, owner_count=1)
    assert not can_remove_member("member", "viewer", is_self=False, owner_count=1)
    # Self role changes are always refused.
    assert not can_change_role("owner", "owner", "admin", is_self=True, owner_count=2)
    assert not can_change_role("admin", "admin", "member", is_self=True, owner_count=1)
    assert can_change_role("owner", "viewer", "member", is_self=False, owner_count=1)
    assert can_change_role("owner", "owner", "admin", is_self=False, owner_count=2)
    assert not can_change_role("owner", "owner", "admin", is_self=False, owner_count=1)
    assert not can_change_role("owner", "viewer", "owner", is_self=False, owner_count=1)
    assert can_change_role("admin", "viewer", "member", is_self=False, owner_count=1)
    assert not can_change_role("admin", "member", "admin", is_self=False, owner_count=1)
    assert not can_change_role("member", "viewer", "member", is_self=False, owner_count=1)
    # Ownership transfer preserves at least one owner and requires an owner actor.
    allowed, updates = transfer_roles("owner", "member", actor_is_target=False, owner_count=1)
    assert allowed and updates == {"actor": "admin", "target": "owner"}
    allowed_co, updates_co = transfer_roles("owner", "owner", actor_is_target=False, owner_count=2)
    assert allowed_co and updates_co == {"actor": "admin", "target": "owner"}
    assert not transfer_roles("admin", "member", actor_is_target=False, owner_count=1)[0]
    assert not transfer_roles("owner", "member", actor_is_target=True, owner_count=1)[0]
    assert not transfer_roles("owner", "bogus", actor_is_target=False, owner_count=1)[0]
    assert not transfer_roles("owner", "member", actor_is_target=False, owner_count=0)[0]
    # ACL grants require manage access and never grant beyond the grantor.
    assert can_grant_access("manage", "read")
    assert can_grant_access("manage", "manage")
    assert not can_grant_access("manage", "none")
    assert not can_grant_access("write", "read")
    assert not can_grant_access("none", "read")
    assert not can_grant_access("manage", "bogus")


def test_invitation_tokens_email_and_slug_validation() -> None:
    token, prefix, digest = new_invitation_token()
    assert is_invitation_token(token)
    assert token.startswith(f"mti_{prefix}_")
    assert len(digest) == 64 and digest == hash_invitation_token(token)
    assert not is_invitation_token("mti_short")
    assert not is_invitation_token("other")
    assert invitation_usable(accepted=False, revoked=False, expired=False)
    assert not invitation_usable(accepted=True, revoked=False, expired=False)
    assert not invitation_usable(accepted=False, revoked=True, expired=False)
    assert not invitation_usable(accepted=False, revoked=False, expired=True)
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"
    assert normalize_email("") == ""
    with pytest.raises(TeamError):
        normalize_email("not-an-email")
    assert validate_team_slug("core-team")
    assert not validate_team_slug("A")
    assert not validate_team_slug("bad slug")
    assert slugify_team("My Team!") == "my-team"
    assert slugify_team("x").startswith("x-")


# ─── Durable store + API integration ────────────────────────────────────────


@pytest_asyncio.fixture
async def api_env(disposable_postgres, monkeypatch):
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("MACHINA_TEAM_MODE", "team")

    async def fake_authenticate(authorization, x_api_key):
        if x_api_key == OPERATOR_KEY or authorization == f"Bearer {OPERATOR_KEY}":
            return AuthContext(principal="http", scopes=ALL_SCOPES, method="api_key")
        if isinstance(authorization, str) and authorization.startswith("Bearer oidc:"):
            subject = authorization.removeprefix("Bearer ")
            return AuthContext(principal=subject, scopes=ALL_SCOPES, method="oidc")
        if isinstance(authorization, str) and authorization.startswith("Bearer mdc_"):
            from machina.api.device_tokens import DeviceTokenRejected, resolve_device_token

            try:
                device = await resolve_device_token(authorization.removeprefix("Bearer "))
            except DeviceTokenRejected:
                raise auth_module.HTTPException(401, "invalid or missing credentials") from None
            return AuthContext(
                principal=device.principal,
                scopes=device.scopes,
                method="device",
                device_id=device.device_id,
            )
        raise auth_module.HTTPException(401, "invalid or missing credentials")

    monkeypatch.setattr(auth_module, "authenticate", fake_authenticate)
    try:
        yield disposable_postgres
    finally:
        shared_db._pool = previous


async def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    )


def _oidc(subject: str) -> dict[str, str]:
    return {"Authorization": f"Bearer oidc:{subject}"}


def _operator() -> dict[str, str]:
    return {"X-API-Key": OPERATOR_KEY}


@pytest.mark.asyncio
async def test_team_store_membership_invitations_roles_transfer_and_audit(api_env) -> None:
    alice = await team_store.ensure_user(
        "oidc:alice", email="alice@example.com", display_name="Alice"
    )
    bob = await team_store.ensure_user("oidc:bob", email="bob@example.com", display_name="Bob")
    carol = await team_store.ensure_user("oidc:carol", display_name="Carol")
    assert alice["principal"] == "oidc:alice" and alice["id"] != bob["id"]
    team = await team_store.create_team("Core Team", actor_principal="oidc:alice", slug="core-team")
    assert team["role"] == "owner" and team["slug"] == "core-team"
    team_id = team["id"]
    with pytest.raises(TeamError) as dup:
        await team_store.create_team("Other", actor_principal="oidc:bob", slug="core-team")
    assert dup.value.code == "team.slug_exists"
    # Bob (not a member) cannot see or invite.
    assert await team_store.list_teams("oidc:bob") == []
    with pytest.raises(TeamError) as not_found:
        await team_store.invite_member(team_id, "oidc:bob", role="member")
    assert not_found.value.http_status == 404
    # Owner invites bob as admin and carol as member; tokens are one-use.
    inv_bob = await team_store.invite_member(
        team_id, "oidc:alice", role="admin", email="bob@example.com"
    )
    assert inv_bob["token"].startswith("mti_") and "token_hash" not in inv_bob
    inv_carol = await team_store.invite_member(team_id, "oidc:alice", role="member")
    # Email mismatch is refused (does not consume the invitation).
    with pytest.raises(TeamError) as mismatch:
        await team_store.accept_invitation(
            inv_bob["token"], principal="oidc:bob", email="wrong@example.com"
        )
    assert mismatch.value.code == "team.invitation_email_mismatch"
    accepted_bob = await team_store.accept_invitation(
        inv_bob["token"], principal="oidc:bob", email="bob@example.com"
    )
    assert accepted_bob["role"] == "admin" and accepted_bob["team"]["id"] == team_id
    # Replaying a consumed invitation fails.
    with pytest.raises(TeamError) as reused:
        await team_store.accept_invitation(inv_bob["token"], principal="oidc:bob")
    assert reused.value.code == "team.invitation_unusable"
    accepted_carol = await team_store.accept_invitation(inv_carol["token"], principal="oidc:carol")
    assert accepted_carol["role"] == "member"
    # Admin bob cannot escalate: invite owner/admin, change owner, or self-promote.
    for role in ("owner", "admin"):
        with pytest.raises(TeamError) as esc:
            await team_store.invite_member(team_id, "oidc:bob", role=role)
        assert esc.value.code == "team.privilege_escalation"
    with pytest.raises(TeamError) as esc:
        await team_store.change_role(team_id, "oidc:bob", alice["id"], "viewer")
    assert esc.value.code == "team.privilege_escalation"
    with pytest.raises(TeamError) as self_change:
        await team_store.change_role(team_id, "oidc:bob", bob["id"], "owner")
    assert self_change.value.code == "team.self_role_change"
    with pytest.raises(TeamError) as promote:
        await team_store.change_role(team_id, "oidc:bob", carol["id"], "admin")
    assert promote.value.code == "team.privilege_escalation"
    # Admin may demote member->viewer; owner may not be removed by admin.
    demoted = await team_store.change_role(team_id, "oidc:bob", carol["id"], "viewer")
    assert demoted["role"] == "viewer"
    with pytest.raises(TeamError):
        await team_store.remove_member(team_id, "oidc:bob", alice["id"])
    # Owner cannot change own role or leave as last owner.
    with pytest.raises(TeamError) as self_role:
        await team_store.change_role(team_id, "oidc:alice", alice["id"], "admin")
    assert self_role.value.code == "team.self_role_change"
    with pytest.raises(TeamError):
        await team_store.remove_member(team_id, "oidc:alice", alice["id"])
    # Only owner may transfer; transfer demotes actor to admin and promotes target.
    with pytest.raises(TeamError):
        await team_store.transfer_ownership(team_id, "oidc:bob", carol["id"])
    transferred = await team_store.transfer_ownership(team_id, "oidc:alice", carol["id"])
    roles = {member["userId"]: member["role"] for member in transferred["members"]}
    assert roles[carol["id"]] == "owner" and roles[alice["id"]] == "admin"
    assert sum(1 for role in roles.values() if role == "owner") == 1
    # The last owner carol cannot change her own role or leave; transfer back to alice.
    with pytest.raises(TeamError) as last_self:
        await team_store.change_role(team_id, "oidc:carol", carol["id"], "viewer")
    assert last_self.value.code == "team.self_role_change"
    with pytest.raises(TeamError):
        await team_store.remove_member(team_id, "oidc:carol", carol["id"])
    back = await team_store.transfer_ownership(team_id, "oidc:carol", alice["id"])
    roles = {member["userId"]: member["role"] for member in back["members"]}
    assert roles[alice["id"]] == "owner" and roles[carol["id"]] == "admin"
    assert sum(1 for role in roles.values() if role == "owner") == 1
    # Owner alice may demote admin carol; carol (viewer) loses audit/member rights.
    demoted = await team_store.change_role(team_id, "oidc:alice", carol["id"], "viewer")
    assert demoted["role"] == "viewer"
    with pytest.raises(TeamError):
        await team_store.list_audit(team_id, "oidc:carol")
    with pytest.raises(TeamError):
        await team_store.invite_member(team_id, "oidc:carol", role="member")
    # Owner alice is the last owner: she cannot leave; removing carol works.
    with pytest.raises(TeamError):
        await team_store.remove_member(team_id, "oidc:alice", alice["id"])
    removed_carol = await team_store.remove_member(team_id, "oidc:alice", carol["id"])
    assert removed_carol["removed"] is True
    # Audit trail is ordered/authorized (owner alice can read).
    audit_rows = await team_store.list_audit(team_id, "oidc:alice")
    actions = {row["action"] for row in audit_rows}
    assert {
        "team.created",
        "team.invitation_created",
        "team.invitation_accepted",
        "team.member_role_changed",
        "team.member_removed",
        "team.ownership_transferred",
    } <= actions
    assert all("token" not in str(row["detail"]).lower() for row in audit_rows)
    # Revoked and expired invitations are unusable; list never returns secret tokens.
    inv = await team_store.invite_member(team_id, "oidc:alice", role="member")
    listed = await team_store.list_invitations(team_id, "oidc:alice")
    assert all("token" not in row or row.get("token") is None for row in listed)
    assert all("token_hash" not in row for row in listed)
    revoked = await team_store.revoke_invitation(team_id, inv["id"], "oidc:alice")
    assert revoked["revokedAt"] is not None
    with pytest.raises(TeamError) as dead:
        await team_store.accept_invitation(inv["token"], principal="oidc:newmember")
    assert dead.value.code == "team.invitation_unusable"
    expiring = await team_store.invite_member(team_id, "oidc:alice", role="member")
    await shared_db.execute(
        "UPDATE team_invitations SET expires_at = now() - interval '1 minute' WHERE token_prefix = $1",
        expiring["token"].split("_")[1],
    )
    with pytest.raises(TeamError) as expired:
        await team_store.accept_invitation(expiring["token"], principal="oidc:newperson")
    assert expired.value.code == "team.invitation_unusable"


@pytest.mark.asyncio
async def test_session_acl_isolation_visible_ids_and_legacy_compatibility(api_env) -> None:
    alice = await team_store.ensure_user("oidc:alice", email="alice@example.com")
    bob = await team_store.ensure_user("oidc:bob", email="bob@example.com")
    carol = await team_store.ensure_user("oidc:carol")
    team = await team_store.create_team("Eng", actor_principal="oidc:alice")
    inv_bob = await team_store.invite_member(team["id"], "oidc:alice", role="admin")
    await team_store.accept_invitation(inv_bob["token"], principal="oidc:bob")
    inv_carol = await team_store.invite_member(team["id"], "oidc:alice", role="viewer")
    await team_store.accept_invitation(inv_carol["token"], principal="oidc:carol")
    session = await session_manager.create(title="Alice private")
    await shared_db.execute(
        "UPDATE sessions SET owner_user_id = $2 WHERE id = $1", session.id, uuid.UUID(alice["id"])
    )
    # Owner has manage; other users have none in team mode.
    assert (
        await team_store.session_access(
            session.id, principal="oidc:alice", method="oidc", team_mode=True
        )
        == "manage"
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=True
        )
        == "none"
    )
    # Single-operator mode preserves historical shared access for any OIDC principal.
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=False
        )
        == "manage"
    )
    assert await team_store.visible_session_ids("oidc:bob", "oidc", team_mode=False) is None
    # Only a manager can grant; grants cannot exceed the grantor's access.
    with pytest.raises(TeamError) as forbidden:
        await team_store.grant_session_access(
            session.id,
            "oidc:bob",
            subject_type="user",
            subject_id=bob["id"],
            access="write",
            method="oidc",
        )
    assert forbidden.value.code == "team.share_forbidden"
    await team_store.grant_session_access(
        session.id,
        "oidc:alice",
        subject_type="user",
        subject_id=bob["id"],
        access="read",
        method="oidc",
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=True
        )
        == "read"
    )
    with pytest.raises(TeamError):
        await team_store.grant_session_access(
            session.id,
            "oidc:bob",
            subject_type="team",
            subject_id=team["id"],
            access="write",
            method="oidc",
        )
    # Team ACL grants access to team members (subject to max with explicit grant).
    await team_store.grant_session_access(
        session.id,
        "oidc:alice",
        subject_type="team",
        subject_id=team["id"],
        access="write",
        method="oidc",
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=True
        )
        == "write"
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:carol", method="oidc", team_mode=True
        )
        == "write"
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:nobody", method="oidc", team_mode=True
        )
        == "none"
    )
    # Visible ids and ACL listing.
    visible_bob = await team_store.visible_session_ids("oidc:bob", "oidc", team_mode=True)
    assert visible_bob is not None and session.id in visible_bob
    visible_nobody = await team_store.visible_session_ids("oidc:nobody", "oidc", team_mode=True)
    assert visible_nobody == set()
    acl = await team_store.list_session_acl(session.id, "oidc:bob", method="oidc")
    assert acl["access"] == "write" and len(acl["entries"]) == 2
    assert acl["ownerUserId"] == alice["id"]
    # Unowned sessions are operator-only in team mode.
    legacy = await session_manager.create(title="Legacy unowned")
    assert (
        await team_store.session_access(
            legacy.id, principal="oidc:alice", method="oidc", team_mode=True
        )
        == "none"
    )
    assert (
        await team_store.session_access(
            legacy.id, principal="http", method="api_key", team_mode=True
        )
        == "manage"
    )
    # Revoke ACL -> access disappears.
    removed = await team_store.revoke_session_access(
        session.id,
        "oidc:alice",
        subject_type="user",
        subject_id=bob["id"],
        method="oidc",
    )
    assert removed["removed"] is True
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=True
        )
        == "write"
    )  # team ACL remains
    # Transfer session ownership to the team; team role determines access.
    transferred = await team_store.set_session_owner_by_actor(
        session.id, "oidc:alice", owner_team_id=team["id"], method="oidc"
    )
    assert transferred["ownerTeamId"] == team["id"]
    assert (
        await team_store.session_access(
            session.id, principal="oidc:alice", method="oidc", team_mode=True
        )
        == "manage"
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:bob", method="oidc", team_mode=True
        )
        == "manage"
    )  # admin + write ACL
    assert (
        await team_store.session_access(
            session.id, principal="oidc:carol", method="oidc", team_mode=True
        )
        == "write"
    )  # viewer + write ACL
    await team_store.revoke_session_access(
        session.id, "oidc:alice", subject_type="team", subject_id=team["id"], method="oidc"
    )
    assert (
        await team_store.session_access(
            session.id, principal="oidc:carol", method="oidc", team_mode=True
        )
        == "read"
    )
    with pytest.raises(TeamError):
        await team_store.set_session_owner_by_actor(
            session.id, "oidc:carol", owner_user_id=carol["id"]
        )
    with pytest.raises(TeamError):
        await team_store.set_session_owner_by_actor(session.id, "oidc:alice")
    with pytest.raises(TeamError):
        await team_store.set_session_owner_by_actor(
            session.id,
            "oidc:alice",
            owner_user_id=bob["id"],
            owner_team_id=team["id"],
            method="oidc",
        )


@pytest.mark.asyncio
async def test_team_api_flow_and_security_negative_tests(api_env) -> None:
    app = create_app()
    async with await _client(app) as client:
        # Bootstrap: operator key creates users; alice creates a team via OIDC.
        created_user = await client.post(
            "/api/v1/users",
            headers=_operator(),
            json={"principal": "oidc:alice", "email": "alice@example.com", "displayName": "Alice"},
        )
        assert created_user.status_code == 200
        assert (await client.get("/api/v1/users", headers=_oidc("alice"))).status_code == 403
        team_resp = await client.post(
            "/api/v1/teams", headers=_oidc("alice"), json={"name": "Platform", "slug": "platform"}
        )
        assert team_resp.status_code == 200, team_resp.text
        team = team_resp.json()["team"]
        assert team["role"] == "owner"
        # Invite bob as member, accept as bob; bob cannot see invite tokens in list.
        invite = await client.post(
            f"/api/v1/teams/{team['id']}/invitations",
            headers=_oidc("alice"),
            json={"role": "member", "email": "bob@example.com", "ttlHours": 24},
        )
        assert invite.status_code == 200
        invitation = invite.json()["invitation"]
        assert invitation["token"].startswith("mti_")
        accepted = await client.post(
            "/api/v1/teams/invitations/accept",
            headers=_oidc("bob"),
            json={"token": invitation["token"], "displayName": "Bob", "email": "bob@example.com"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["role"] == "member"
        listed_invitations = await client.get(
            f"/api/v1/teams/{team['id']}/invitations", headers=_oidc("alice")
        )
        assert listed_invitations.status_code == 200
        assert all("token" not in row for row in listed_invitations.json()["invitations"])
        # Bob (member) cannot invite, change roles, transfer ownership, or view audit.
        bob_invite = await client.post(
            f"/api/v1/teams/{team['id']}/invitations",
            headers=_oidc("bob"),
            json={"role": "member"},
        )
        assert bob_invite.status_code == 403
        bob_role = await client.patch(
            f"/api/v1/teams/{team['id']}/members/{team['createdBy']}",
            headers=_oidc("bob"),
            json={"role": "viewer"},
        )
        assert bob_role.status_code == 403
        bob_transfer = await client.post(
            f"/api/v1/teams/{team['id']}/transfer",
            headers=_oidc("bob"),
            json={"userId": team["createdBy"]},
        )
        assert bob_transfer.status_code == 403
        assert (
            await client.get(f"/api/v1/teams/{team['id']}/audit", headers=_oidc("bob"))
        ).status_code == 403
        # Non-member cannot read the team (404, not an IDOR leak).
        assert (
            await client.get(f"/api/v1/teams/{team['id']}", headers=_oidc("mallory"))
        ).status_code == 404
        # me endpoint reflects identity/team membership.
        me = await client.get("/api/v1/team/me", headers=_oidc("bob"))
        assert me.status_code == 200
        assert me.json()["principal"] == "oidc:bob"
        assert me.json()["teamMode"] is True
        assert [row["id"] for row in me.json()["teams"]] == [team["id"]]
        # Session isolation: Alice creates a private session; Bob gets 404 everywhere.
        created_session = await client.post(
            "/api/v1/sessions", headers=_oidc("alice"), json={"title": "Alice private chat"}
        )
        assert created_session.status_code == 200, created_session.text
        session_id = created_session.json()["session"]["id"]
        own_row = await shared_db.fetchrow(
            "SELECT owner_user_id FROM sessions WHERE id = $1", uuid.UUID(session_id)
        )
        assert own_row["owner_user_id"] is not None
        bob_list = await client.get("/api/v1/sessions", headers=_oidc("bob"))
        assert session_id not in [row["id"] for row in bob_list.json()["sessions"]]
        assert (
            await client.get(f"/api/v1/sessions/{session_id}", headers=_oidc("bob"))
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/sessions/{session_id}", headers=_oidc("bob"), json={"title": "hijack"}
            )
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/approvals?sessionId={session_id}", headers=_oidc("bob"))
        ).status_code == 404
        # API key operator (single-operator compat) still sees the session.
        assert (
            await client.get(f"/api/v1/sessions/{session_id}", headers=_operator())
        ).status_code == 200
        # Owner shares read with Bob; Bob can read but not write or re-share.
        bob_user_id = (await client.get("/api/v1/team/me", headers=_oidc("bob"))).json()["user"][
            "id"
        ]
        grant = await client.post(
            f"/api/v1/sessions/{session_id}/acl",
            headers=_oidc("alice"),
            json={"subjectType": "user", "subjectId": bob_user_id, "access": "read"},
        )
        assert grant.status_code == 200, grant.text
        assert (
            await client.get(f"/api/v1/sessions/{session_id}", headers=_oidc("bob"))
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/sessions/{session_id}", headers=_oidc("bob"), json={"title": "nope"}
            )
        ).status_code == 404
        bob_regrant = await client.post(
            f"/api/v1/sessions/{session_id}/acl",
            headers=_oidc("bob"),
            json={"subjectType": "user", "subjectId": bob_user_id, "access": "write"},
        )
        assert bob_regrant.status_code == 403
        # Upgrade to write -> Bob can update; Bob still cannot share or delete.
        await client.post(
            f"/api/v1/sessions/{session_id}/acl",
            headers=_oidc("alice"),
            json={"subjectType": "user", "subjectId": bob_user_id, "access": "write"},
        )
        assert (
            await client.patch(
                f"/api/v1/sessions/{session_id}",
                headers=_oidc("bob"),
                json={"title": "shared edit"},
            )
        ).status_code == 200
        assert (
            await client.delete(f"/api/v1/sessions/{session_id}", headers=_oidc("bob"))
        ).status_code == 404
        acl_resp = await client.get(f"/api/v1/sessions/{session_id}/acl", headers=_oidc("bob"))
        assert acl_resp.status_code == 200 and len(acl_resp.json()["entries"]) == 1
        # Mobile device isolation: Bob's paired device sees the shared session, not Alice's private one.
        from machina.api import device_tokens

        _dev, bob_token = await device_tokens.create_device(
            label="bob phone",
            scopes=["chat", "approve"],
            principal="oidc:bob",
            owner_user_id=bob_user_id,
        )
        shared = await client.get(
            f"/api/v1/mobile/sessions/{session_id}/history",
            headers={"Authorization": f"Bearer {bob_token}"},
        )
        assert shared.status_code == 200
        alice_private = await session_manager.create(title="Another private")
        await shared_db.execute(
            "UPDATE sessions SET owner_user_id = (SELECT id FROM users WHERE principal='oidc:alice') WHERE id = $1",
            alice_private.id,
        )
        denied = await client.get(
            f"/api/v1/mobile/sessions/{alice_private.id}/history",
            headers={"Authorization": f"Bearer {bob_token}"},
        )
        assert denied.status_code == 404
        # Device pairing ownership in team mode binds owner_user_id; OIDC user only lists own devices.
        pairing = await client.post(
            "/api/v1/devices/pairing-codes", headers=_oidc("bob"), json={"label": "bob tablet"}
        )
        assert pairing.status_code == 200
        paired = await client.post("/api/v1/devices/pair", json={"code": pairing.json()["code"]})
        assert paired.status_code == 200
        bob_devices = await client.get("/api/v1/devices", headers=_oidc("bob"))
        ids = [row["id"] for row in bob_devices.json()["devices"]]
        assert paired.json()["device"]["id"] in ids
        assert _dev["id"] in ids
        alice_devices = await client.get("/api/v1/devices", headers=_oidc("alice"))
        assert paired.json()["device"]["id"] not in [
            row["id"] for row in alice_devices.json()["devices"]
        ]
        assert (
            await client.delete(
                f"/api/v1/devices/{paired.json()['device']['id']}", headers=_oidc("alice")
            )
        ).status_code == 404
        # Ownership transfer requires manage access; member Bob is refused.
        alice_user_id = (await client.get("/api/v1/team/me", headers=_oidc("alice"))).json()[
            "user"
        ]["id"]
        assert (
            await client.post(
                f"/api/v1/sessions/{session_id}/owner",
                headers=_oidc("bob"),
                json={"ownerUserId": alice_user_id},
            )
        ).status_code == 403
        # Last owner cannot leave the team (403).
        last_leave = await client.delete(
            f"/api/v1/teams/{team['id']}/members/{alice_user_id}", headers=_oidc("alice")
        )
        assert last_leave.status_code == 403
        # Team audit exists for the owner.
        audit = await client.get(f"/api/v1/teams/{team['id']}/audit", headers=_oidc("alice"))
        assert audit.status_code == 200 and audit.json()["events"]


@pytest.mark.asyncio
async def test_rpc_team_mode_enforces_session_acl_and_filters_lists(api_env) -> None:
    """OIDC team users cannot use /api/v1/rpc to read another user's session."""
    from fastapi import FastAPI

    from machina.api.routes import rpc as rpc_routes

    alice = await team_store.ensure_user("oidc:alice", email="alice@example.com")
    bob = await team_store.ensure_user("oidc:bob", email="bob@example.com")
    alice_session = await session_manager.create(title="Alice private")
    bob_session = await session_manager.create(title="Bob own")
    await team_store.set_session_owner(alice_session.id, owner_user_id=alice["id"])
    await team_store.set_session_owner(bob_session.id, owner_user_id=bob["id"])
    assert await team_store.session_access(bob_session.id, principal="oidc:bob") == "manage"
    assert await team_store.session_access(alice_session.id, principal="oidc:bob") == "none"

    calls: list[tuple[str, dict]] = []

    class _FakeGateway:
        _local_only = False

        async def call(self, method: str, params: dict | None = None):
            params = params or {}
            calls.append((method, params))
            if method == "session.list":
                return {
                    "sessions": [
                        {"id": str(alice_session.id), "title": "Alice private"},
                        {"id": str(bob_session.id), "title": "Bob own"},
                    ]
                }
            if method == "session.search":
                return {
                    "sessions": [
                        {"id": str(alice_session.id), "title": "Alice private"},
                        {"id": str(bob_session.id), "title": "Bob own"},
                    ]
                }
            if method == "memory.list":
                return {
                    "memories": [
                        {"id": "a", "sessionId": str(alice_session.id), "content": "secret"},
                        {"id": "b", "sessionId": str(bob_session.id), "content": "mine"},
                    ]
                }
            if method == "session.recall":
                return {
                    "hits": [
                        {"sessionId": str(alice_session.id), "text": "secret"},
                        {"sessionId": str(bob_session.id), "text": "mine"},
                    ]
                }
            return {"ok": True}

    app = FastAPI()
    app.router.routes.extend(rpc_routes.router.routes)
    app.state.gateway = _FakeGateway()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    ) as client:
        bob_headers = _oidc("bob")

        async def post(method: str, params: dict) -> httpx.Response:
            return await client.post(
                "/rpc",
                headers=bob_headers,
                json={"method": method, "params": params},
            )

        # Alice's session is invisible to Bob over the generic RPC bridge.
        denied = await post("session.get", {"sessionId": str(alice_session.id)})
        assert denied.status_code == 404
        assert (
            await post("session.history", {"sessionId": str(alice_session.id)})
        ).status_code == 404
        assert (
            await post("session.export", {"sessionId": str(alice_session.id)})
        ).status_code == 404
        assert (
            await post(
                "session.recall.window",
                {
                    "sessionId": str(bob_session.id),
                    "targetSessionId": str(alice_session.id),
                    "chunkId": "00000000-0000-0000-0000-000000000001",
                },
            )
        ).status_code == 404
        assert (
            await post(
                "changes.list",
                {"sessionId": str(bob_session.id), "scope": "workspace"},
            )
        ).status_code == 403
        # Global listings are refused outright in team mode.
        assert (await post("memory.list", {})).status_code == 403
        assert (await post("jobs.list", {})).status_code == 403
        assert (await post("fleet.overview", {})).status_code == 403
        assert (await post("usage.report", {})).status_code == 403
        # None of the denied calls reached the gateway.
        assert calls == []

        # Allowed lists are filtered to Bob's visible sessions.
        listed = await post("session.list", {})
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()["result"]["sessions"]] == [
            str(bob_session.id)
        ]
        searched = await post("session.search", {"query": "private"})
        assert [row["id"] for row in searched.json()["result"]["sessions"]] == [
            str(bob_session.id)
        ]
        memories = await post("memory.list", {"sessionId": str(bob_session.id)})
        assert memories.status_code == 200
        assert [row["id"] for row in memories.json()["result"]["memories"]] == ["b"]
        recall = await post("session.recall", {"sessionId": str(bob_session.id)})
        assert [row["sessionId"] for row in recall.json()["result"]["hits"]] == [
            str(bob_session.id)
        ]
        # Bob's own session remains accessible.
        own = await post("session.get", {"sessionId": str(bob_session.id)})
        assert own.status_code == 200
