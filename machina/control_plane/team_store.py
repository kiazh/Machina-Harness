"""Durable team/user/role/invitation/session-ACL store.

The pure decision rules live in :mod:`machina.control_plane.team`.  This module
owns PostgreSQL transactions, one-time invitation tokens (only a SHA-256 hash
is stored), audit rows, and session ownership queries used by API/RPC/CLI
enforcement.  Single-operator mode is the default and preserves the historical
shared-operator behavior; ``team_mode=team`` enables isolation.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from machina.control_plane import team as pure
from machina.control_plane.team import TeamError
from machina.core.config import config
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

_OPERATOR_METHODS = frozenset({"api_key", "notch", "local"})
_PRINCIPAL_RE = re.compile(r"^[A-Za-z0-9_.:@/-]{1,200}$")
MAX_AUDIT_LIMIT = 200


def team_mode_enabled() -> bool:
    """True only when operator configuration explicitly enables team mode."""
    try:
        return str(config.get("team_mode") or "single").strip().lower() == "team"
    except Exception:
        return False


def _require_db() -> None:
    if not db.connected:
        raise TeamError("database is not connected", code="team.db", http_status=503)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _clean_principal(principal: Any) -> str:
    text = str(principal or "").strip()
    if not text or len(text) > 200 or "\x00" in text:
        raise TeamError("invalid principal", code="team.invalid_principal", http_status=400)
    if text in {"http", "notch", "local"} or _PRINCIPAL_RE.fullmatch(text):
        return text
    raise TeamError("invalid principal", code="team.invalid_principal", http_status=400)


def user_view(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "principal": str(row["principal"]),
        "email": str(row["email"] or ""),
        "displayName": str(row["display_name"] or ""),
        "status": str(row["status"] or "active"),
        "createdAt": _iso(row["created_at"]),
    }


def team_view(row: Any, *, role: str | None = None) -> dict[str, Any]:
    data = {
        "id": str(row["id"]),
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "createdBy": str(row["created_by"]) if row["created_by"] else None,
        "createdAt": _iso(row["created_at"]),
    }
    if role is not None:
        data["role"] = role
    if "member_count" in dict(row):
        data["memberCount"] = int(row["member_count"] or 0)
    return data


def member_view(row: Any) -> dict[str, Any]:
    return {
        "userId": str(row["user_id"]),
        "principal": str(row["principal"]),
        "email": str(row["email"] or ""),
        "displayName": str(row["display_name"] or ""),
        "role": str(row["role"]),
        "joinedAt": _iso(row["joined_at"]),
    }


def invitation_view(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "teamId": str(row["team_id"]),
        "email": str(row["email"] or ""),
        "role": str(row["role"]),
        "invitedBy": str(row["invited_by"]) if row["invited_by"] else None,
        "expiresAt": _iso(row["expires_at"]),
        "acceptedAt": _iso(row["accepted_at"]),
        "acceptedBy": str(row["accepted_by"]) if row["accepted_by"] else None,
        "revokedAt": _iso(row["revoked_at"]),
        "createdAt": _iso(row["created_at"]),
    }


def _parse_uuid(value: Any, label: str = "id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise TeamError(f"invalid {label}", code="team.invalid_id", http_status=400) from None


class TeamStore:
    """Transactional team membership, invitations, ACLs, and audit events."""

    # ── users ────────────────────────────────────────────────────────────
    async def ensure_user(
        self, principal: str, *, email: str = "", display_name: str = ""
    ) -> dict[str, Any]:
        _require_db()
        clean = _clean_principal(principal)
        clean_email = pure.normalize_email(email) if email else ""
        name = str(display_name or "").strip()[:120]
        row = await db.fetchrow(
            """
            INSERT INTO users (principal, email, display_name)
            VALUES ($1, $2, $3)
            ON CONFLICT (principal) DO UPDATE SET
                email = CASE WHEN EXCLUDED.email <> '' THEN EXCLUDED.email ELSE users.email END,
                display_name = CASE WHEN EXCLUDED.display_name <> ''
                    THEN EXCLUDED.display_name ELSE users.display_name END,
                updated_at = now()
            RETURNING *
            """,
            clean,
            clean_email,
            name,
        )
        return user_view(row)

    async def find_user(self, principal: str) -> dict[str, Any] | None:
        if not db.connected:
            return None
        try:
            row = await db.fetchrow(
                "SELECT * FROM users WHERE principal = $1", str(principal or "")
            )
        except Exception as error:
            record_failure("team.find_user", error)
            return None
        return user_view(row) if row else None

    async def get_user(self, user_id: str | uuid.UUID) -> dict[str, Any] | None:
        _require_db()
        uid = _parse_uuid(user_id, "userId")
        row = await db.fetchrow("SELECT * FROM users WHERE id = $1", uid)
        return user_view(row) if row else None

    async def list_users(self, *, limit: int = 200) -> list[dict[str, Any]]:
        _require_db()
        rows = await db.fetch(
            "SELECT * FROM users ORDER BY created_at ASC LIMIT $1",
            max(1, min(int(limit), 500)),
        )
        return [user_view(row) for row in rows]

    async def create_user(
        self, actor_principal: str, *, principal: str, email: str = "", display_name: str = ""
    ) -> dict[str, Any]:
        """Operator/admin flow to pre-provision a durable user row."""
        user = await self.ensure_user(principal, email=email, display_name=display_name)
        await self.audit(
            None,
            actor_principal=actor_principal,
            action="user.created",
            resource_type="user",
            resource_id=user["id"],
        )
        return user

    # ── audit ────────────────────────────────────────────────────────────
    async def audit(
        self,
        team_id: str | uuid.UUID | None,
        *,
        actor_user_id: str | uuid.UUID | None = None,
        actor_principal: str = "",
        action: str,
        resource_type: str = "",
        resource_id: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        if not db.connected:
            return
        try:
            tid = _parse_uuid(team_id, "teamId") if team_id else None
        except TeamError:
            tid = None
        try:
            aid = _parse_uuid(actor_user_id, "actor") if actor_user_id else None
        except TeamError:
            aid = None
        safe_detail: dict[str, Any] = {}
        for key, value in (detail or {}).items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                safe_detail[str(key)[:64]] = str(value)[:300] if isinstance(value, str) else value
            elif isinstance(value, (list, tuple)):
                safe_detail[str(key)[:64]] = [str(item)[:120] for item in list(value)[:20]]
        with contextlib.suppress(Exception):
            await db.execute(
                """
                INSERT INTO team_audit_events
                    (team_id, actor_user_id, actor_principal, action, resource_type,
                     resource_id, detail)
                VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
                """,
                tid,
                aid,
                str(actor_principal or "")[:200],
                str(action)[:100],
                str(resource_type or "")[:60],
                str(resource_id or "")[:120],
                json.dumps(safe_detail),
            )

    async def _actor(self, conn: Any, actor_principal: str) -> dict[str, Any]:
        clean = _clean_principal(actor_principal)
        row = await conn.fetchrow("SELECT * FROM users WHERE principal = $1", clean)
        if row is None:
            # An unprovisioned OIDC principal is indistinguishable from a
            # non-member: both get 404 so team ids cannot be probed.
            raise TeamError("team not found", code="team.not_found", http_status=404)
        if row["status"] != "active":
            raise TeamError(
                "an active user account is required", code="team.actor_required", http_status=403
            )
        return user_view(row)

    async def _membership(self, conn: Any, team_id: uuid.UUID, user_id: uuid.UUID) -> Any:
        return await conn.fetchrow(
            "SELECT * FROM team_members WHERE team_id = $1 AND user_id = $2",
            team_id,
            user_id,
        )

    async def _audit_on(
        self,
        conn: Any,
        team_id: uuid.UUID | None,
        *,
        actor_user_id: uuid.UUID | None,
        actor_principal: str,
        action: str,
        resource_type: str = "",
        resource_id: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        with contextlib.suppress(Exception):
            await conn.execute(
                """
                INSERT INTO team_audit_events
                    (team_id, actor_user_id, actor_principal, action, resource_type,
                     resource_id, detail)
                VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
                """,
                team_id,
                actor_user_id,
                str(actor_principal or "")[:200],
                str(action)[:100],
                str(resource_type or "")[:60],
                str(resource_id or "")[:120],
                json.dumps(detail or {}),
            )

    # ── teams ────────────────────────────────────────────────────────────
    async def create_team(
        self,
        name: str,
        *,
        actor_principal: str,
        slug: str | None = None,
        email: str = "",
        display_name: str = "",
    ) -> dict[str, Any]:
        _require_db()
        clean_name = pure.normalize_team_name(name)
        actor = await self.ensure_user(actor_principal, email=email, display_name=display_name)
        actor_uid = uuid.UUID(actor["id"])
        if slug is not None and not pure.validate_team_slug(slug):
            raise TeamError(
                "slug must be 2-63 lowercase letters, digits, or hyphens",
                code="team.invalid_slug",
                http_status=400,
            )
        async with db.acquire() as conn, conn.transaction():
            chosen = slug
            if not chosen:
                for attempt in range(5):
                    suffix = uuid.uuid4().hex[:6]
                    candidate = pure.slugify_team(clean_name, suffix if attempt else "")
                    exists = await conn.fetchval("SELECT 1 FROM teams WHERE slug = $1", candidate)
                    if not exists:
                        chosen = candidate
                        break
                if not chosen:
                    raise TeamError("could not allocate a unique team slug", http_status=409)
            try:
                row = await conn.fetchrow(
                    """INSERT INTO teams (slug, name, created_by)
                       VALUES ($1, $2, $3) RETURNING *""",
                    chosen,
                    clean_name,
                    actor_uid,
                )
            except Exception as error:
                if "teams_slug_key" in str(error):
                    raise TeamError(
                        "team slug already exists", code="team.slug_exists", http_status=409
                    ) from None
                raise
            await conn.execute(
                """INSERT INTO team_members (team_id, user_id, role)
                   VALUES ($1, $2, 'owner')""",
                row["id"],
                actor_uid,
            )
            await self._audit_on(
                conn,
                row["id"],
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.created",
                resource_type="team",
                resource_id=str(row["id"]),
                detail={"slug": chosen, "name": clean_name},
            )
        return team_view(row, role="owner")

    async def list_teams(self, actor_principal: str) -> list[dict[str, Any]]:
        _require_db()
        rows = await db.fetch(
            """SELECT t.*, m.role, count(*) OVER (PARTITION BY t.id) AS member_count
               FROM team_members m JOIN teams t ON t.id = m.team_id
               JOIN users u ON u.id = m.user_id
               WHERE u.principal = $1 AND u.status = 'active'
               ORDER BY t.created_at ASC""",
            str(actor_principal or ""),
        )
        return [team_view(row, role=str(row["role"])) for row in rows]

    async def get_team(self, team_id: str | uuid.UUID, actor_principal: str) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        async with db.acquire() as conn:
            actor = await self._actor(conn, actor_principal)
            membership = await self._membership(conn, tid, uuid.UUID(actor["id"]))
            if membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            row = await conn.fetchrow(
                """SELECT t.*, (SELECT count(*) FROM team_members WHERE team_id = t.id)
                          AS member_count FROM teams t WHERE t.id = $1""",
                tid,
            )
        if row is None:
            raise TeamError("team not found", code="team.not_found", http_status=404)
        return team_view(row, role=str(membership["role"]))

    async def list_members(
        self, team_id: str | uuid.UUID, actor_principal: str
    ) -> list[dict[str, Any]]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        async with db.acquire() as conn:
            actor = await self._actor(conn, actor_principal)
            membership = await self._membership(conn, tid, uuid.UUID(actor["id"]))
            if membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            rows = await conn.fetch(
                """SELECT m.*, u.principal, u.email, u.display_name
                   FROM team_members m JOIN users u ON u.id = m.user_id
                   WHERE m.team_id = $1 ORDER BY m.joined_at ASC""",
                tid,
            )
        return [member_view(row) for row in rows]

    async def invite_member(
        self,
        team_id: str | uuid.UUID,
        actor_principal: str,
        *,
        role: str,
        email: str = "",
        ttl_hours: int = pure.INVITATION_TTL_HOURS,
    ) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        if not pure.valid_role(role):
            raise TeamError(
                "role must be owner, admin, member, or viewer", code="team.invalid_role"
            )
        clean_email = pure.normalize_email(email) if email else ""
        try:
            ttl = max(1, min(int(ttl_hours), 24 * 30))
        except (TypeError, ValueError):
            ttl = pure.INVITATION_TTL_HOURS
        async with db.acquire() as conn, conn.transaction():
            actor = await self._actor(conn, actor_principal)
            actor_uid = uuid.UUID(actor["id"])
            memberships = await conn.fetch(
                "SELECT team_id, role FROM team_members WHERE user_id = $1", actor_uid
            )
            actor_role = next(
                (str(row["role"]) for row in memberships if row["team_id"] == tid), None
            )
            if actor_role is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            if not pure.role_allows(actor_role, "member.invite") or not pure.can_assign_role(
                actor_role, role
            ):
                raise TeamError(
                    "your team role cannot invite that role",
                    code="team.privilege_escalation",
                    http_status=403,
                )
            token, prefix, token_hash = pure.new_invitation_token()
            expires_at = _now() + timedelta(hours=ttl)
            row = await conn.fetchrow(
                """INSERT INTO team_invitations
                       (team_id, email, role, token_hash, token_prefix, invited_by, expires_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   RETURNING *""",
                tid,
                clean_email,
                role,
                token_hash,
                prefix,
                actor_uid,
                expires_at,
            )
            await self._audit_on(
                conn,
                tid,
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.invitation_created",
                resource_type="invitation",
                resource_id=str(row["id"]),
                detail={"role": role, "email": clean_email, "ttlHours": ttl},
            )
        view = invitation_view(row)
        view["token"] = token  # shown once; only the hash is stored
        view["expiresInHours"] = ttl
        return view

    async def accept_invitation(
        self,
        token: str,
        *,
        principal: str,
        display_name: str = "",
        email: str = "",
    ) -> dict[str, Any]:
        _require_db()
        if not pure.is_invitation_token(token):
            raise TeamError(
                "invitation token is invalid", code="team.invitation_invalid", http_status=404
            )
        prefix = pure.invitation_prefix(token)
        digest = pure.hash_invitation_token(token)
        clean_principal = _clean_principal(principal)
        clean_email = pure.normalize_email(email) if email else ""
        name = str(display_name or "").strip()[:120]
        async with db.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM team_invitations WHERE token_prefix = $1 FOR UPDATE", prefix
            )
            if row is None or not hmac.compare_digest(str(row["token_hash"]), digest):
                raise TeamError(
                    "invitation token is invalid", code="team.invitation_invalid", http_status=404
                )
            now = await conn.fetchval("SELECT now()")
            usable = pure.invitation_usable(
                accepted=row["accepted_at"] is not None,
                revoked=row["revoked_at"] is not None,
                expired=row["expires_at"] <= now,
            )
            if not usable:
                raise TeamError(
                    "invitation is already used, revoked, or expired",
                    code="team.invitation_unusable",
                    http_status=409,
                )
            if row["email"] and clean_email and row["email"] != clean_email:
                raise TeamError(
                    "invitation email does not match",
                    code="team.invitation_email_mismatch",
                    http_status=403,
                )
            user = await conn.fetchrow(
                """INSERT INTO users (principal, email, display_name)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (principal) DO UPDATE SET
                       email = CASE WHEN EXCLUDED.email <> '' THEN EXCLUDED.email ELSE users.email END,
                       display_name = CASE WHEN EXCLUDED.display_name <> ''
                           THEN EXCLUDED.display_name ELSE users.display_name END,
                       updated_at = now()
                   RETURNING *""",
                clean_principal,
                clean_email or str(row["email"] or ""),
                name,
            )
            if user["status"] != "active":
                raise TeamError(
                    "user account is disabled", code="team.user_disabled", http_status=403
                )
            user_uid = uuid.UUID(str(user["id"]))
            existing = await self._membership(conn, row["team_id"], user_uid)
            invited_role = str(row["role"])
            if existing is None:
                await conn.execute(
                    "INSERT INTO team_members (team_id, user_id, role) VALUES ($1, $2, $3)",
                    row["team_id"],
                    user_uid,
                    invited_role,
                )
                final_role = invited_role
            else:
                # Accepting a higher-role invitation applies it; lower never demotes.
                if pure.role_rank(invited_role) > pure.role_rank(str(existing["role"])):
                    await conn.execute(
                        """UPDATE team_members SET role = $3, updated_at = now()
                           WHERE team_id = $1 AND user_id = $2""",
                        row["team_id"],
                        user_uid,
                        invited_role,
                    )
                    final_role = invited_role
                else:
                    final_role = str(existing["role"])
            await conn.execute(
                """UPDATE team_invitations
                   SET accepted_at = now(), accepted_by = $2 WHERE id = $1""",
                row["id"],
                user_uid,
            )
            team_row = await conn.fetchrow("SELECT * FROM teams WHERE id = $1", row["team_id"])
            await self._audit_on(
                conn,
                row["team_id"],
                actor_user_id=user_uid,
                actor_principal=clean_principal,
                action="team.invitation_accepted",
                resource_type="invitation",
                resource_id=str(row["id"]),
                detail={"role": final_role},
            )
        return {
            "team": team_view(team_row, role=final_role),
            "user": user_view(user),
            "role": final_role,
        }

    async def revoke_invitation(
        self, team_id: str | uuid.UUID, invitation_id: str | uuid.UUID, actor_principal: str
    ) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        iid = _parse_uuid(invitation_id, "invitationId")
        async with db.acquire() as conn, conn.transaction():
            actor = await self._actor(conn, actor_principal)
            actor_uid = uuid.UUID(actor["id"])
            membership = await self._membership(conn, tid, actor_uid)
            if membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            if not pure.role_allows(str(membership["role"]), "invite.revoke"):
                raise TeamError("insufficient role", code="team.forbidden", http_status=403)
            row = await conn.fetchrow(
                """UPDATE team_invitations SET revoked_at = now()
                   WHERE id = $1 AND team_id = $2 AND accepted_at IS NULL AND revoked_at IS NULL
                   RETURNING *""",
                iid,
                tid,
            )
            if row is None:
                raise TeamError(
                    "invitation not found or already resolved",
                    code="team.invitation_not_found",
                    http_status=404,
                )
            await self._audit_on(
                conn,
                tid,
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.invitation_revoked",
                resource_type="invitation",
                resource_id=str(iid),
            )
        return invitation_view(row)

    async def list_invitations(
        self, team_id: str | uuid.UUID, actor_principal: str
    ) -> list[dict[str, Any]]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        async with db.acquire() as conn:
            actor = await self._actor(conn, actor_principal)
            membership = await self._membership(conn, tid, uuid.UUID(actor["id"]))
            if membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            if not pure.role_allows(str(membership["role"]), "member.invite"):
                raise TeamError("insufficient role", code="team.forbidden", http_status=403)
            rows = await conn.fetch(
                """SELECT * FROM team_invitations WHERE team_id = $1
                   ORDER BY created_at DESC LIMIT 200""",
                tid,
            )
        return [invitation_view(row) for row in rows]

    async def change_role(
        self,
        team_id: str | uuid.UUID,
        actor_principal: str,
        target_user_id: str | uuid.UUID,
        new_role: str,
    ) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        target_uid = _parse_uuid(target_user_id, "userId")
        if not pure.valid_role(new_role):
            raise TeamError(
                "role must be owner, admin, member, or viewer", code="team.invalid_role"
            )
        async with db.acquire() as conn, conn.transaction():
            actor = await self._actor(conn, actor_principal)
            actor_uid = uuid.UUID(actor["id"])
            if actor_uid == target_uid:
                raise TeamError(
                    "you cannot change your own role; use ownership transfer or leave",
                    code="team.self_role_change",
                    http_status=400,
                )
            actor_membership = await self._membership(conn, tid, actor_uid)
            if actor_membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            target_row = await conn.fetchrow(
                """SELECT m.*, u.principal, u.email, u.display_name
                   FROM team_members m JOIN users u ON u.id = m.user_id
                   WHERE m.team_id = $1 AND m.user_id = $2 FOR UPDATE""",
                tid,
                target_uid,
            )
            if target_row is None:
                raise TeamError("member not found", code="team.member_not_found", http_status=404)
            owner_count = int(
                await conn.fetchval(
                    "SELECT count(*) FROM team_members WHERE team_id = $1 AND role = 'owner'",
                    tid,
                )
                or 0
            )
            actor_role = str(actor_membership["role"])
            target_role = str(target_row["role"])
            if not pure.role_allows(actor_role, "member.role") or not pure.can_change_role(
                actor_role,
                target_role,
                new_role,
                is_self=False,
                owner_count=owner_count,
            ):
                raise TeamError(
                    "role change is not permitted (privilege escalation or last owner)",
                    code="team.privilege_escalation",
                    http_status=403,
                )
            await conn.execute(
                """UPDATE team_members SET role = $3, updated_at = now()
                   WHERE team_id = $1 AND user_id = $2""",
                tid,
                target_uid,
                new_role,
            )
            await self._audit_on(
                conn,
                tid,
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.member_role_changed",
                resource_type="user",
                resource_id=str(target_uid),
                detail={"from": target_role, "to": new_role},
            )
        target_row = dict(target_row)
        target_row["role"] = new_role
        return member_view(target_row) | {"role": new_role}

    async def remove_member(
        self,
        team_id: str | uuid.UUID,
        actor_principal: str,
        target_user_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        target_uid = _parse_uuid(target_user_id, "userId")
        async with db.acquire() as conn, conn.transaction():
            actor = await self._actor(conn, actor_principal)
            actor_uid = uuid.UUID(actor["id"])
            actor_membership = await self._membership(conn, tid, actor_uid)
            if actor_membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            target_row = await conn.fetchrow(
                """SELECT m.*, u.principal FROM team_members m
                   JOIN users u ON u.id = m.user_id
                   WHERE m.team_id = $1 AND m.user_id = $2 FOR UPDATE""",
                tid,
                target_uid,
            )
            if target_row is None:
                raise TeamError("member not found", code="team.member_not_found", http_status=404)
            owner_count = int(
                await conn.fetchval(
                    "SELECT count(*) FROM team_members WHERE team_id = $1 AND role = 'owner'",
                    tid,
                )
                or 0
            )
            actor_role = str(actor_membership["role"])
            target_role = str(target_row["role"])
            is_self = actor_uid == target_uid
            if not pure.can_remove_member(
                actor_role, target_role, is_self=is_self, owner_count=owner_count
            ):
                raise TeamError(
                    "member removal is not permitted (insufficient role or last owner)",
                    code="team.privilege_escalation",
                    http_status=403,
                )
            await conn.execute(
                "DELETE FROM team_members WHERE team_id = $1 AND user_id = $2", tid, target_uid
            )
            await self._audit_on(
                conn,
                tid,
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.member_removed",
                resource_type="user",
                resource_id=str(target_uid),
                detail={"role": target_role, "self": is_self},
            )
        return {"removed": True, "userId": str(target_uid), "teamId": str(tid)}

    async def transfer_ownership(
        self,
        team_id: str | uuid.UUID,
        actor_principal: str,
        target_user_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        target_uid = _parse_uuid(target_user_id, "userId")
        async with db.acquire() as conn, conn.transaction():
            actor = await self._actor(conn, actor_principal)
            actor_uid = uuid.UUID(actor["id"])
            memberships = await conn.fetch(
                """SELECT * FROM team_members WHERE team_id = $1 AND user_id = ANY($2::uuid[])
                   FOR UPDATE""",
                tid,
                [actor_uid, target_uid],
            )
            by_user = {uuid.UUID(str(row["user_id"])): row for row in memberships}
            actor_membership = by_user.get(actor_uid)
            target_membership = by_user.get(target_uid)
            if actor_membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            if target_membership is None:
                raise TeamError(
                    "target member not found", code="team.member_not_found", http_status=404
                )
            owner_count = int(
                await conn.fetchval(
                    "SELECT count(*) FROM team_members WHERE team_id = $1 AND role = 'owner'",
                    tid,
                )
                or 0
            )
            allowed, updates = pure.transfer_roles(
                str(actor_membership["role"]),
                str(target_membership["role"]),
                actor_is_target=actor_uid == target_uid,
                owner_count=owner_count,
            )
            if not allowed:
                raise TeamError(
                    "only an owner can transfer ownership to another member",
                    code="team.privilege_escalation",
                    http_status=403,
                )
            await conn.execute(
                "UPDATE team_members SET role = $3, updated_at = now() WHERE team_id = $1 AND user_id = $2",
                tid,
                actor_uid,
                updates["actor"],
            )
            if target_uid != actor_uid:
                await conn.execute(
                    "UPDATE team_members SET role = $3, updated_at = now() WHERE team_id = $1 AND user_id = $2",
                    tid,
                    target_uid,
                    updates["target"],
                )
            await self._audit_on(
                conn,
                tid,
                actor_user_id=actor_uid,
                actor_principal=actor["principal"],
                action="team.ownership_transferred",
                resource_type="user",
                resource_id=str(target_uid),
                detail={"from": str(actor_membership["role"]), "to": updates["target"]},
            )
            rows = await conn.fetch(
                """SELECT m.*, u.principal, u.email, u.display_name
                   FROM team_members m JOIN users u ON u.id = m.user_id
                   WHERE m.team_id = $1 ORDER BY m.joined_at ASC""",
                tid,
            )
        return {"teamId": str(tid), "members": [member_view(row) for row in rows]}

    async def list_audit(
        self, team_id: str | uuid.UUID, actor_principal: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        _require_db()
        tid = _parse_uuid(team_id, "teamId")
        async with db.acquire() as conn:
            actor = await self._actor(conn, actor_principal)
            membership = await self._membership(conn, tid, uuid.UUID(actor["id"]))
            if membership is None:
                raise TeamError("team not found", code="team.not_found", http_status=404)
            if not pure.role_allows(str(membership["role"]), "audit.read"):
                raise TeamError("insufficient role", code="team.forbidden", http_status=403)
            rows = await conn.fetch(
                """SELECT * FROM team_audit_events WHERE team_id = $1
                   ORDER BY id DESC LIMIT $2""",
                tid,
                max(1, min(int(limit), MAX_AUDIT_LIMIT)),
            )
        return [
            {
                "id": int(row["id"]),
                "teamId": str(row["team_id"]) if row["team_id"] else None,
                "actorUserId": str(row["actor_user_id"]) if row["actor_user_id"] else None,
                "actorPrincipal": str(row["actor_principal"] or ""),
                "action": str(row["action"]),
                "resourceType": str(row["resource_type"] or ""),
                "resourceId": str(row["resource_id"] or ""),
                "detail": row["detail"] if isinstance(row["detail"], dict) else {},
                "createdAt": _iso(row["created_at"]),
            }
            for row in rows
        ]

    # ── session ownership and ACL ────────────────────────────────────────
    async def set_session_owner(
        self,
        session_id: str | uuid.UUID,
        *,
        owner_user_id: str | uuid.UUID | None = None,
        owner_team_id: str | uuid.UUID | None = None,
    ) -> None:
        if not db.connected:
            return
        sid = _parse_uuid(session_id, "sessionId")
        ouid = _parse_uuid(owner_user_id, "userId") if owner_user_id else None
        otid = _parse_uuid(owner_team_id, "teamId") if owner_team_id else None
        with contextlib.suppress(Exception):
            await db.execute(
                "UPDATE sessions SET owner_user_id = $2, owner_team_id = $3 WHERE id = $1",
                sid,
                ouid,
                otid,
            )

    async def session_access(
        self,
        session_id: str | uuid.UUID,
        *,
        principal: str,
        method: str = "oidc",
        team_mode: bool | None = None,
        user_id: str | uuid.UUID | None = None,
    ) -> str:
        """Resolve effective access (``none|read|write|manage``) for a principal."""
        mode = team_mode_enabled() if team_mode is None else bool(team_mode)
        if method in _OPERATOR_METHODS or not mode:
            return "manage"
        if not db.connected:
            return "none"
        sid = _parse_uuid(session_id, "sessionId")
        try:
            session = await db.fetchrow(
                "SELECT owner_user_id, owner_team_id FROM sessions WHERE id = $1", sid
            )
        except Exception as error:
            record_failure("team.session_access", error)
            return "none"
        if session is None:
            return "none"
        uid: uuid.UUID | None = None
        if user_id is not None:
            uid = _parse_uuid(user_id, "userId")
        else:
            user = await self.find_user(principal)
            if user is not None and user["status"] == "active":
                uid = uuid.UUID(user["id"])
        if uid is None:
            return "none"
        owner_user = session["owner_user_id"]
        owner_team = session["owner_team_id"]
        is_owner = owner_user is not None and str(owner_user) == str(uid)
        team_role: str | None = None
        team_ids: list[uuid.UUID] = []
        if owner_team is not None:
            membership = await db.fetchrow(
                "SELECT role FROM team_members WHERE team_id = $1 AND user_id = $2",
                owner_team,
                uid,
            )
            if membership is not None:
                team_role = str(membership["role"])
                team_ids.append(owner_team)
        all_team_ids = [
            row["team_id"]
            for row in await db.fetch("SELECT team_id FROM team_members WHERE user_id = $1", uid)
        ]
        for team_id in all_team_ids:
            if team_id not in team_ids:
                team_ids.append(team_id)
        user_acl: str | None = None
        team_acl: str | None = None
        if uid is not None:
            rows = await db.fetch(
                "SELECT subject_type, subject_id, access FROM session_acl WHERE session_id = $1",
                sid,
            )
            for row in rows:
                subject_type = str(row["subject_type"])
                subject_id = str(row["subject_id"])
                if subject_type == "user" and subject_id == str(uid):
                    user_acl = pure.max_access(user_acl, str(row["access"]))
                elif subject_type == "team" and subject_id in {str(t) for t in team_ids}:
                    team_acl = pure.max_access(team_acl, str(row["access"]))
        return pure.effective_session_access(
            is_owner=is_owner,
            team_role=team_role,
            user_acl=user_acl,
            team_acl=team_acl,
        )

    async def session_access_for(
        self, session_id: str | uuid.UUID, principal: str, method: str = "oidc"
    ) -> str:
        return await self.session_access(session_id, principal=principal, method=method)

    async def visible_session_ids(
        self, principal: str, method: str = "oidc", *, team_mode: bool | None = None
    ) -> set[uuid.UUID] | None:
        """Return visible session ids in team mode, or None when unrestricted."""
        mode = team_mode_enabled() if team_mode is None else bool(team_mode)
        if method in _OPERATOR_METHODS or not mode:
            return None
        if not db.connected:
            return set()
        user = await self.find_user(principal)
        if user is None or user["status"] != "active":
            return set()
        uid = uuid.UUID(user["id"])
        team_rows = await db.fetch("SELECT team_id, role FROM team_members WHERE user_id = $1", uid)
        team_ids = [row["team_id"] for row in team_rows]
        visible: set[uuid.UUID] = set()
        owned = await db.fetch("SELECT id FROM sessions WHERE owner_user_id = $1", uid)
        visible.update(row["id"] for row in owned)
        if team_ids:
            from_teams = await db.fetch(
                "SELECT id FROM sessions WHERE owner_team_id = ANY($1::uuid[])", team_ids
            )
            visible.update(row["id"] for row in from_teams)
        acl_rows = await db.fetch(
            """SELECT session_id FROM session_acl
               WHERE (subject_type = 'user' AND subject_id = $1)
                  OR (subject_type = 'team' AND subject_id = ANY($2::uuid[]))""",
            uid,
            team_ids,
        )
        visible.update(row["session_id"] for row in acl_rows)
        return visible

    async def set_session_owner_by_actor(
        self,
        session_id: str | uuid.UUID,
        actor_principal: str,
        *,
        owner_user_id: str | uuid.UUID | None = None,
        owner_team_id: str | uuid.UUID | None = None,
        method: str = "oidc",
    ) -> dict[str, Any]:
        """Transfer a session's owner user/team (manage access required)."""
        _require_db()
        sid = _parse_uuid(session_id, "sessionId")
        ouid = _parse_uuid(owner_user_id, "userId") if owner_user_id else None
        otid = _parse_uuid(owner_team_id, "teamId") if owner_team_id else None
        if ouid is None and otid is None:
            raise TeamError("an ownerUserId or ownerTeamId is required", code="team.owner_required")
        if ouid is not None and otid is not None:
            raise TeamError(
                "set either ownerUserId or ownerTeamId, not both", code="team.owner_ambiguous"
            )
        actor_access = await self.session_access(sid, principal=actor_principal, method=method)
        if not pure.access_satisfies(actor_access, "share"):
            raise TeamError(
                "ownership transfer requires manage access on this session",
                code="team.owner_forbidden",
                http_status=403,
            )
        async with db.acquire() as conn, conn.transaction():
            session = await conn.fetchrow("SELECT id FROM sessions WHERE id = $1", sid)
            if session is None:
                raise TeamError("session not found", code="team.session_not_found", http_status=404)
            if ouid is not None:
                exists = await conn.fetchval("SELECT 1 FROM users WHERE id = $1", ouid)
                if not exists:
                    raise TeamError("user not found", code="team.user_not_found", http_status=404)
            if otid is not None:
                exists = await conn.fetchval("SELECT 1 FROM teams WHERE id = $1", otid)
                if not exists:
                    raise TeamError("team not found", code="team.not_found", http_status=404)
            await conn.execute(
                "UPDATE sessions SET owner_user_id = $2, owner_team_id = $3 WHERE id = $1",
                sid,
                ouid,
                otid,
            )
        await self.audit(
            otid,
            actor_principal=actor_principal,
            action="session.ownership_transferred",
            resource_type="session",
            resource_id=str(sid),
            detail={
                "ownerUserId": str(ouid) if ouid else None,
                "ownerTeamId": str(otid) if otid else None,
            },
        )
        return {
            "sessionId": str(sid),
            "ownerUserId": str(ouid) if ouid else None,
            "ownerTeamId": str(otid) if otid else None,
        }

    async def grant_session_access(
        self,
        session_id: str | uuid.UUID,
        actor_principal: str,
        *,
        subject_type: str,
        subject_id: str | uuid.UUID,
        access: str,
        method: str = "oidc",
    ) -> dict[str, Any]:
        _require_db()
        sid = _parse_uuid(session_id, "sessionId")
        subject_uid = _parse_uuid(subject_id, "subjectId")
        if subject_type not in ("user", "team"):
            raise TeamError("subjectType must be user or team", code="team.invalid_subject")
        if access not in ("read", "write", "manage"):
            raise TeamError("access must be read, write, or manage", code="team.invalid_access")
        actor_access = await self.session_access(sid, principal=actor_principal, method=method)
        if not pure.can_grant_access(actor_access, access):
            raise TeamError(
                "sharing requires manage access on this session",
                code="team.share_forbidden",
                http_status=403,
            )
        async with db.acquire() as conn, conn.transaction():
            if subject_type == "user":
                exists = await conn.fetchval("SELECT 1 FROM users WHERE id = $1", subject_uid)
            else:
                exists = await conn.fetchval("SELECT 1 FROM teams WHERE id = $1", subject_uid)
            if not exists:
                raise TeamError(
                    f"{subject_type} not found", code="team.subject_not_found", http_status=404
                )
            await conn.execute(
                """INSERT INTO session_acl (session_id, subject_type, subject_id, access)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (session_id, subject_type, subject_id)
                   DO UPDATE SET access = EXCLUDED.access, updated_at = now()""",
                sid,
                subject_type,
                subject_uid,
                access,
            )
            session = await conn.fetchrow("SELECT owner_team_id FROM sessions WHERE id = $1", sid)
            team_id = (
                session["owner_team_id"]
                if session is not None and session["owner_team_id"]
                else (subject_uid if subject_type == "team" else None)
            )
        await self.audit(
            team_id,
            actor_principal=actor_principal,
            action="session.acl_granted",
            resource_type="session",
            resource_id=str(sid),
            detail={"subjectType": subject_type, "subjectId": str(subject_uid), "access": access},
        )
        return {
            "sessionId": str(sid),
            "subjectType": subject_type,
            "subjectId": str(subject_uid),
            "access": access,
        }

    async def revoke_session_access(
        self,
        session_id: str | uuid.UUID,
        actor_principal: str,
        *,
        subject_type: str,
        subject_id: str | uuid.UUID,
        method: str = "oidc",
    ) -> dict[str, Any]:
        _require_db()
        sid = _parse_uuid(session_id, "sessionId")
        subject_uid = _parse_uuid(subject_id, "subjectId")
        if subject_type not in ("user", "team"):
            raise TeamError("subjectType must be user or team", code="team.invalid_subject")
        actor_access = await self.session_access(sid, principal=actor_principal, method=method)
        if not pure.access_satisfies(actor_access, "share"):
            raise TeamError(
                "sharing requires manage access on this session",
                code="team.share_forbidden",
                http_status=403,
            )
        async with db.acquire() as conn:
            result = await conn.execute(
                """DELETE FROM session_acl
                   WHERE session_id = $1 AND subject_type = $2 AND subject_id = $3""",
                sid,
                subject_type,
                subject_uid,
            )
        removed = result.endswith("1") if isinstance(result, str) else bool(result)
        await self.audit(
            None,
            actor_principal=actor_principal,
            action="session.acl_revoked",
            resource_type="session",
            resource_id=str(sid),
            detail={"subjectType": subject_type, "subjectId": str(subject_uid), "removed": removed},
        )
        return {"removed": removed, "sessionId": str(sid)}

    async def list_session_acl(
        self, session_id: str | uuid.UUID, actor_principal: str, *, method: str = "oidc"
    ) -> dict[str, Any]:
        _require_db()
        sid = _parse_uuid(session_id, "sessionId")
        access = await self.session_access(sid, principal=actor_principal, method=method)
        if not pure.access_satisfies(access, "read"):
            raise TeamError("session not found", code="team.session_not_found", http_status=404)
        session = await db.fetchrow(
            "SELECT owner_user_id, owner_team_id FROM sessions WHERE id = $1", sid
        )
        if session is None:
            raise TeamError("session not found", code="team.session_not_found", http_status=404)
        rows = await db.fetch(
            """SELECT subject_type, subject_id, access, created_at, updated_at
               FROM session_acl WHERE session_id = $1 ORDER BY subject_type, subject_id""",
            sid,
        )
        return {
            "sessionId": str(sid),
            "ownerUserId": str(session["owner_user_id"]) if session["owner_user_id"] else None,
            "ownerTeamId": str(session["owner_team_id"]) if session["owner_team_id"] else None,
            "access": access,
            "entries": [
                {
                    "subjectType": str(row["subject_type"]),
                    "subjectId": str(row["subject_id"]),
                    "access": str(row["access"]),
                    "createdAt": _iso(row["created_at"]),
                    "updatedAt": _iso(row["updated_at"]),
                }
                for row in rows
            ],
        }


def session_access_denied(access: str, action: str) -> bool:
    return not pure.access_satisfies(access, action)


def device_owner_binding(principal: str) -> str:
    """Stable ownership label for a device bound to an operator principal."""
    return principal


team_store = TeamStore()
