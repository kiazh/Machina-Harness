"""Canonical platform introspection for gateway clients."""

from __future__ import annotations

import os
from typing import Any

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATIONS,
    EVENT_TYPES,
    RESOURCE_KINDS,
)
from machina.platform.profiles import capability_matrix, profile


async def platform_contract(_gw: Any, _params: dict[str, Any]) -> dict[str, Any]:
    active = os.environ.get("MACHINA_PROFILE", "server").strip().lower() or "server"
    return {
        "contractVersion": CONTRACT_VERSION,
        "profile": profile(active).as_dict(),
        "profiles": capability_matrix(),
        "resources": sorted(RESOURCE_KINDS),
        "coreOperations": sorted(CORE_OPERATIONS),
        "events": sorted(EVENT_TYPES),
    }
