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
from machina.platform.profiles import capability_matrix, profile


async def platform_contract(_gw: Any, _params: dict[str, Any]) -> dict[str, Any]:
    # The local storage adapter is not wired yet; the running gateway is the
    # server profile. Advertising a local runtime that does not exist would be
    # a capability lie.
    active = "server"
    return {
        "contractVersion": CONTRACT_VERSION,
        "eventContractVersion": EVENT_CONTRACT_VERSION,
        "profile": profile(active).as_dict(),
        "profiles": capability_matrix(),
        "resources": sorted(RESOURCE_KINDS),
        "coreOperations": sorted(CORE_OPERATIONS),
        "coreOperationMethods": dict(sorted(CORE_OPERATION_METHODS.items())),
        "plannedOperations": sorted(PLANNED_OPERATIONS),
        "events": sorted(EVENT_TYPES),
    }
