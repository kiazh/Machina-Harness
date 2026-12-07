"""Discover and validate plugin manifests without executing plugin code."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from machina.platform.plugins import PluginManifest, PluginManifestError

MAX_PLUGINS = 128
MAX_MANIFEST_BYTES = 64 * 1024
MANIFEST_NAMES = ("plugin.json", "manifest.json")


class PluginDiscoveryError(ValueError):
    """A plugin directory contains an invalid or ambiguous manifest."""


def plugins_dir() -> Path:
    override = os.environ.get("MACHINA_PLUGINS_DIR", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".machina" / "plugins"


def discover_plugin_entries(
    directory: Path | None = None,
) -> list[tuple[PluginManifest, Path]]:
    """Return validated manifests paired with the directory that owns them."""
    root = (directory or plugins_dir()).expanduser()
    if not root.exists():
        return []
    if not root.is_dir():
        raise PluginDiscoveryError(f"plugin directory is not a directory: {root}")
    entries: dict[str, tuple[PluginManifest, Path]] = {}
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if len(entries) >= MAX_PLUGINS:
            raise PluginDiscoveryError(f"plugin directory exceeds {MAX_PLUGINS} entries")
        if entry.is_symlink() or not entry.is_dir():
            continue
        manifest_path = next(
            (entry / name for name in MANIFEST_NAMES if (entry / name).is_file()), None
        )
        if manifest_path is None:
            continue
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise PluginDiscoveryError(f"plugin manifest is too large: {manifest_path}")
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = PluginManifest.from_mapping(payload)
        except (OSError, ValueError, PluginManifestError) as error:
            raise PluginDiscoveryError(
                f"invalid plugin manifest {manifest_path}: {error}"
            ) from error
        if manifest.id in entries:
            raise PluginDiscoveryError(f"duplicate plugin id: {manifest.id}")
        entries[manifest.id] = (manifest, entry)
    return [entries[key] for key in sorted(entries)]


def discover_plugins(directory: Path | None = None) -> list[PluginManifest]:
    return [manifest for manifest, _dir in discover_plugin_entries(directory)]


def plugin_entry(
    plugin_id: str, directory: Path | None = None
) -> tuple[PluginManifest, Path] | None:
    wanted = str(plugin_id or "").strip()
    for manifest, entry in discover_plugin_entries(directory):
        if manifest.id == wanted:
            return manifest, entry
    return None


async def platform_plugins(_gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    directory = plugins_dir()
    return {
        "directory": str(directory),
        "plugins": [manifest.to_dict() for manifest in discover_plugins(directory)],
    }
