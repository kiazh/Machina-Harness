"""Canonical platform introspection for clients and SDK generators."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends

from machina.api.auth import require_api_key
from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATIONS,
    EVENT_TYPES,
    RESOURCE_KINDS,
)
from machina.platform.profiles import capability_matrix, profile

router = APIRouter()


@router.get("/api/v1/platform", dependencies=[Depends(require_api_key)])
async def platform_contract() -> dict[str, object]:
    """Return the canonical contract and the active deployment capability map."""
    active = os.environ.get("MACHINA_PROFILE", "server").strip().lower() or "server"
    return {
        "contractVersion": CONTRACT_VERSION,
        "profile": profile(active).as_dict(),
        "profiles": capability_matrix(),
        "resources": sorted(RESOURCE_KINDS),
        "coreOperations": sorted(CORE_OPERATIONS),
        "events": sorted(EVENT_TYPES),
    }
