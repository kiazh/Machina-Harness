"""Deployment profiles and their explicit capability matrix.

The same product serves a zero-ops local install and a durable server
deployment. A profile changes available guarantees, never the API shape.
Absent capabilities must fail explicitly instead of degrading silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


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
            }
        ),
        description="Single-process, zero external services, one writer.",
    ),
    SERVER: Profile(
        name=SERVER,
        capabilities=frozenset(Capability),
        description="PostgreSQL-backed, fenced multi-worker execution.",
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


def capability_matrix() -> dict[str, dict[str, object]]:
    return {name: item.as_dict() for name, item in PROFILES.items()}
