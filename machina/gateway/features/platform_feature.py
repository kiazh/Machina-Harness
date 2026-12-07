"""Canonical platform introspection for gateway clients."""

from __future__ import annotations

from typing import Any

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATION_METHODS,
    CORE_OPERATIONS,
    EVENT_CONTRACT_VERSION,
    EVENT_TYPES,
    PLANNED_OPERATIONS,
    RESOURCE_KINDS,
)
from machina.platform.profiles import active_profile, capability_matrix


async def platform_contract(_gw: Any, _params: dict[str, Any]) -> dict[str, Any]:
    # Both profiles use PostgreSQL. The active profile is derived from the
    # configured database topology (loopback = local) unless MACHINA_PROFILE
    # explicitly selects one. Reporting a profile the deployment cannot
    # support would be a capability lie.
    active = active_profile()
    return {
        "contractVersion": CONTRACT_VERSION,
        "eventContractVersion": EVENT_CONTRACT_VERSION,
        "profile": active.as_dict(),
        "profiles": capability_matrix(),
        "resources": sorted(RESOURCE_KINDS),
        "coreOperations": sorted(CORE_OPERATIONS),
        "coreOperationMethods": dict(sorted(CORE_OPERATION_METHODS.items())),
        "plannedOperations": sorted(PLANNED_OPERATIONS),
        "events": sorted(EVENT_TYPES),
    }
