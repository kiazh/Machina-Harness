"""Deployment profiles and their explicit capability matrix.

The same product serves a zero-ops local install and a durable server
deployment. Both use PostgreSQL; the local profile manages a loopback instance
automatically, while the server profile points at an external database and adds
multi-worker execution and OIDC. A profile changes topology and guarantees,
never the API shape. Absent capabilities fail explicitly instead of degrading
silently.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit


class Capability(StrEnum):
    SESSIONS = "sessions"
    EVENTS = "events"
    APPROVALS = "approvals"
    GRANTS = "grants"
    ARTIFACTS = "artifacts"
    JOBS = "jobs"
    MEMORY = "memory"
    USAGE = "usage"
    AUDIT = "audit"
    VECTOR_SEARCH = "vector_search"
    FENCED_CLAIMS = "fenced_claims"
    MULTI_WORKER = "multi_worker"
    OIDC = "oidc"


LOCAL = "local"
SERVER = "server"

#: Database hosts that identify a single-machine install. An empty/unparseable
#: DSN reports local: the gateway must never advertise multi-worker guarantees
#: it cannot prove.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class Profile:
    name: str
    capabilities: frozenset[Capability]
    description: str

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def require(self, capability: Capability) -> None:
        if not self.supports(capability):
            raise CapabilityError(
                f"{capability.value} is not available in the {self.name} profile; "
                "run the server profile for durable multi-worker guarantees"
            )

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "capabilities": sorted(item.value for item in self.capabilities),
        }


PROFILES: dict[str, Profile] = {
    LOCAL: Profile(
        name=LOCAL,
        capabilities=frozenset(
            {
                Capability.SESSIONS,
                Capability.EVENTS,
                Capability.APPROVALS,
                Capability.GRANTS,
                Capability.ARTIFACTS,
                Capability.JOBS,
                Capability.MEMORY,
                Capability.USAGE,
                Capability.AUDIT,
                # The local profile uses the same PostgreSQL store, so vector
                # retrieval and fenced crash recovery are real guarantees.
                Capability.VECTOR_SEARCH,
                Capability.FENCED_CLAIMS,
            }
        ),
        description="Single process with an automatically managed local PostgreSQL.",
    ),
    SERVER: Profile(
        name=SERVER,
        capabilities=frozenset(Capability),
        description="External PostgreSQL with fenced multi-worker execution and OIDC.",
    ),
}


class CapabilityError(RuntimeError):
    """A caller requested a guarantee the active profile does not provide."""


def profile(name: str) -> Profile:
    key = str(name or "").strip().lower()
    try:
        return PROFILES[key]
    except KeyError:
        raise CapabilityError(f"unknown profile: {name!r}") from None


def profile_for_database(dsn: str) -> Profile:
    """Derive the profile from the database host.

    A loopback database is a single-process local install; any network
    database is the server profile. Both profiles use the canonical
    PostgreSQL schema, so this is a topology decision, not a storage fork.
    """
    try:
        host = (urlsplit(str(dsn or "")).hostname or "").strip().lower()
    except ValueError:
        host = ""
    if host and host not in LOOPBACK_HOSTS:
        return PROFILES[SERVER]
    return PROFILES[LOCAL]


def active_profile() -> Profile:
    """Resolve the running profile: explicit override, else database topology."""
    override = os.environ.get("MACHINA_PROFILE", "").strip().lower()
    if override:
        return profile(override)
    try:
        from machina.core.config import config

        dsn = str(config.get("database_url") or "")
    except Exception:
        dsn = ""
    return profile_for_database(dsn)


def capability_matrix() -> dict[str, dict[str, object]]:
    return {name: item.as_dict() for name, item in PROFILES.items()}
