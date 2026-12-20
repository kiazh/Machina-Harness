"""Team identity and ACL pure kernel (modeled in ``ControlPlane.lean``).

Roles form a strict lattice ``owner > admin > member > viewer`` with cumulative
permissions.  Session access levels ``none < read < write < manage`` are
monotone.  The rules here are deliberately conservative:

* only an owner may assign ``admin``/``owner``; admins manage member/viewer;
* no actor can change their own role (uses leave or transfer instead);
* the last owner of a team can never be removed, demoted, or leave;
* ownership transfer requires an owner and a different existing member and
  leaves at least one owner (the target becomes owner, the actor becomes
  admin);
* an explicit session ACL grant requires manage access on the session and
  cannot exceed the grantor's own access;
* in single-operator mode (the default, and for API-key/notch principals),
  historical full access is preserved; in team mode unowned sessions are
  operator-only unless explicitly shared.

PostgreSQL storage and HTTP/RPC enforcement live in ``team_store.py`` and the
API/gateway layers; this module has no imports outside the standard library.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Any

ROLES = ("owner", "admin", "member", "viewer")
ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}
ACCESS_LEVELS = ("none", "read", "write", "manage")
ACCESS_RANK = {"none": 0, "read": 1, "write": 2, "manage": 3}
TEAM_MODES = ("single", "team")
INVITATION_TOKEN_PREFIX = "mti_"
INVITATION_TTL_HOURS = 72
MAX_TEAM_NAME = 120
MAX_EMAIL = 200
MAX_SLUG = 64
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_TOKEN_RE = re.compile(r"^mti_([0-9a-f]{16})_([A-Za-z0-9_-]{32,128})$")

#: Cumulative role permissions. Every viewer permission is held by member,
#: every member permission by admin, every admin permission by owner.
_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"team.read", "session.read"}),
    "member": frozenset(
        {
            "team.read",
            "session.read",
            "session.create",
            "session.write",
            "approval.resolve",
            "device.manage",
            "trigger.manage",
            "push.manage",
        }
    ),
    "admin": frozenset(
        {
            "team.read",
            "session.read",
            "session.create",
            "session.write",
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
        }
    ),
    "owner": frozenset(
        {
            "team.read",
            "session.read",
            "session.create",
            "session.write",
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
        }
    ),
}

#: Session action -> minimum access level.
_ACTION_ACCESS: dict[str, str] = {
    "list": "read",
    "read": "read",
    "history": "read",
    "events": "read",
    "write": "write",
    "turn": "write",
    "cancel": "write",
    "steer": "write",
    "approval": "write",
    "approve": "write",
    "resume": "write",
    "share": "manage",
    "acl": "manage",
    "manage": "manage",
    "delete": "manage",
    "ship": "manage",
}


class TeamError(ValueError):
    """A team/identity operation was refused."""

    def __init__(self, message: str, *, code: str = "team.error", http_status: int = 400):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


# ─── Pure kernels ───────────────────────────────────────────────────────────


def valid_role(role: Any) -> bool:
    return isinstance(role, str) and role in ROLE_RANK


def role_allows(role: str, permission: str) -> bool:
    """True iff *role* grants *permission* (unknown role/permission false)."""
    if role not in _ROLE_PERMISSIONS:
        return False
    return permission in _ROLE_PERMISSIONS[role]


def role_rank(role: str) -> int:
    return ROLE_RANK.get(str(role), -1)


def access_rank(level: str) -> int:
    return ACCESS_RANK.get(str(level), 0)


def max_access(*levels: str | None) -> str:
    """Highest access level among inputs (``none`` when all absent)."""
    best = "none"
    best_rank = 0
    for level in levels:
        if not isinstance(level, str):
            continue
        rank = ACCESS_RANK.get(level, 0)
        if rank > best_rank:
            best = level
            best_rank = rank
    return best


def session_action_access(action: str) -> str:
    """Minimum access level required for a session action."""
    return _ACTION_ACCESS.get(str(action), "manage")


def access_satisfies(access: str | None, action: str) -> bool:
    """True when *access* meets the level required for *action*."""
    return access_rank(str(access or "none")) >= access_rank(session_action_access(action))


def team_role_session_access(role: str) -> str:
    """Baseline access a team role has to a session owned by that team."""
    if role in ("owner", "admin"):
        return "manage"
    if role == "member":
        return "write"
    if role == "viewer":
        return "read"
    return "none"


def effective_session_access(
    *,
    is_owner: bool = False,
    team_role: str | None = None,
    user_acl: str | None = None,
    team_acl: str | None = None,
) -> str:
    """Effective session access from ownership, team role, and explicit ACLs."""
    baseline = "manage" if is_owner else "none"
    from_team_role = team_role_session_access(team_role) if team_role else "none"
    return max_access(baseline, from_team_role, user_acl, team_acl)


def can_assign_role(actor_role: str, requested_role: str) -> bool:
    """Role-assignment matrix: no actor can grant above their own tier.

    Owners may assign owner/admin/member/viewer (owner invites still require an
    existing owner to have minted the invitation). Admins may assign only
    member/viewer; members and viewers cannot assign roles.
    """
    if actor_role not in ROLE_RANK or requested_role not in ROLE_RANK:
        return False
    if actor_role == "owner":
        return True
    if actor_role == "admin":
        return requested_role in ("member", "viewer")
    return False


def can_manage_member(actor_role: str, target_role: str, *, is_self: bool = False) -> bool:
    """Whether *actor_role* may administer *target_role* (non-leave action)."""
    if not valid_role(actor_role) or not valid_role(target_role):
        return False
    if is_self:
        return False
    if actor_role == "owner":
        return True
    if actor_role == "admin":
        return target_role in ("member", "viewer")
    return False


def can_remove_member(
    actor_role: str,
    target_role: str,
    *,
    is_self: bool,
    owner_count: int,
) -> bool:
    """Removal/leave decision with last-owner protection."""
    if not valid_role(actor_role) or not valid_role(target_role):
        return False
    if target_role == "owner" and owner_count <= 1:
        return False
    if is_self:
        # Leaving is allowed for any non-last owner (actor acts on own role).
        return actor_role == target_role or actor_role == "owner"
    if actor_role == "owner":
        return True
    if actor_role == "admin":
        return target_role in ("member", "viewer")
    return False


def can_change_role(
    actor_role: str,
    target_role: str,
    new_role: str,
    *,
    is_self: bool,
    owner_count: int,
) -> bool:
    """Role change decision; promotion to owner only via ownership transfer."""
    if not (valid_role(actor_role) and valid_role(target_role) and valid_role(new_role)):
        return False
    if is_self:
        return False
    if new_role == target_role:
        return False
    if new_role == "owner":
        return False
    if actor_role == "owner":
        if target_role == "owner" and owner_count <= 1:
            return False
        return True
    if actor_role == "admin":
        return target_role in ("member", "viewer") and new_role in ("member", "viewer")
    return False


def transfer_roles(
    actor_role: str,
    target_role: str,
    *,
    actor_is_target: bool,
    owner_count: int,
) -> tuple[bool, dict[str, str]]:
    """Compute ownership-transfer role updates.

    Returns ``(allowed, updates)`` where ``updates`` maps ``{"actor": role,
    "target": role}`` on success.  At least one owner exists before and after.
    """
    if actor_is_target or actor_role != "owner" or not valid_role(target_role):
        return False, {}
    if owner_count < 1:
        return False, {}
    if target_role == "owner":
        # Already an owner: normalize the actor to admin (co-owner handoff).
        return True, {"actor": "admin", "target": "owner"}
    return True, {"actor": "admin", "target": "owner"}


def can_grant_access(grantor_access: str, requested_access: str) -> bool:
    """ACL grant requires manage access and may not exceed the grantor's level."""
    if not isinstance(requested_access, str) or requested_access not in ACCESS_RANK:
        return False
    if requested_access == "none":
        return False
    if grantor_access != "manage":
        return False
    return ACCESS_RANK[requested_access] <= ACCESS_RANK[grantor_access]


def validate_team_slug(slug: str) -> bool:
    return isinstance(slug, str) and bool(_SLUG_RE.fullmatch(slug))


def normalize_team_name(value: Any, limit: int = MAX_TEAM_NAME) -> str:
    text = " ".join(str(value or "").replace("\x00", "").split()).strip()
    if not text:
        raise TeamError("team name is required", code="team.name_required", http_status=400)
    return text[:limit]


def normalize_email(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if len(text) > MAX_EMAIL or not re.fullmatch(
        r"[^@\s]{1,120}@[^@\s]{1,120}\.[A-Za-z]{2,24}", text
    ):
        raise TeamError("invalid email address", code="team.invalid_email", http_status=400)
    return text


def slugify_team(name: str, suffix: str = "") -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:48] or "team"
    combined = f"{base}-{suffix}" if suffix else base
    combined = combined[:MAX_SLUG].strip("-")
    if len(combined) < 2:
        combined = (combined + "-team")[:MAX_SLUG]
    return combined


def hash_invitation_token(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def new_invitation_token() -> tuple[str, str, str]:
    """Return ``(token, prefix, sha256_hash)`` for a one-time invitation."""
    prefix = secrets.token_hex(8)
    token = f"{INVITATION_TOKEN_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
    return token, prefix, hash_invitation_token(token)


def is_invitation_token(token: str | None) -> bool:
    return bool(token and _TOKEN_RE.fullmatch(str(token).strip()))


def invitation_prefix(token: str | None) -> str | None:
    match = _TOKEN_RE.fullmatch(str(token or "").strip())
    return match.group(1) if match else None


def invitation_usable(
    *,
    accepted: bool,
    revoked: bool,
    expired: bool,
) -> bool:
    """An invitation can be accepted only while unaccepted, unrevoked, unexpired."""
    return not accepted and not revoked and not expired
