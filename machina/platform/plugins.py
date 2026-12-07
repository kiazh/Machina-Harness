"""Versioned plugin manifests and capability declarations.

Plugins are capabilities, not trust. A manifest declares what a plugin may
register; the host grants only those capabilities and runs third-party plugins
outside the core process.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

PLUGIN_API_VERSION = "1"
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?$")


class PluginCapability(StrEnum):
    AGENTS = "agents"
    COMMANDS = "commands"
    FILESYSTEM = "filesystem"
    HOOKS = "hooks"
    NETWORK = "network"
    PROVIDERS = "providers"
    STORAGE = "storage"
    TOOLS = "tools"
    UI = "ui"


class PluginManifestError(ValueError):
    """A plugin manifest is malformed or requests unsupported authority."""


@dataclass(frozen=True)
class PluginManifest:
    id: str
    version: str
    entrypoint: str
    capabilities: frozenset[PluginCapability]
    api_version: str = PLUGIN_API_VERSION
    description: str = ""

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.id):
            raise PluginManifestError(
                "plugin id must be a lowercase slug (letters, digits, '.', '_', '-')"
            )
        if not _VERSION.fullmatch(self.version):
            raise PluginManifestError("plugin version must be a semantic version")
        if self.api_version != PLUGIN_API_VERSION:
            raise PluginManifestError(
                f"plugin apiVersion must be {PLUGIN_API_VERSION!r}, got {self.api_version!r}"
            )
        if not self.entrypoint or self.entrypoint.startswith(("/", "\\")):
            raise PluginManifestError("plugin entrypoint must be a relative module path")
        parts = self.entrypoint.replace("\\", "/").split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise PluginManifestError("plugin entrypoint may not traverse directories")
        if len(self.description) > 500:
            raise PluginManifestError("plugin description is too long")

    def allows(self, capability: PluginCapability) -> bool:
        return capability in self.capabilities

    def to_dict(self) -> dict[str, Any]:
        return {
            "apiVersion": self.api_version,
            "id": self.id,
            "version": self.version,
            "entrypoint": self.entrypoint,
            "description": self.description,
            "capabilities": sorted(item.value for item in self.capabilities),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> PluginManifest:
        raw_capabilities = value.get("capabilities") or []
        if not isinstance(raw_capabilities, (list, tuple, set, frozenset)):
            raise PluginManifestError("plugin capabilities must be a list")
        capabilities = set()
        for item in raw_capabilities:
            try:
                capabilities.add(PluginCapability(str(item)))
            except ValueError:
                raise PluginManifestError(f"unknown plugin capability: {item!r}") from None
        return cls(
            id=str(value.get("id") or ""),
            version=str(value.get("version") or ""),
            entrypoint=str(value.get("entrypoint") or ""),
            capabilities=frozenset(capabilities),
            api_version=str(value.get("apiVersion") or PLUGIN_API_VERSION),
            description=str(value.get("description") or ""),
        )
