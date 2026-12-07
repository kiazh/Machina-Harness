"""Canonical platform seams: contract, profiles, policy rules, plugins."""

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATIONS,
    EVENT_CONTRACT_VERSION,
    EVENT_TYPES,
    RESOURCE_KINDS,
    ContractError,
    ErrorBody,
    is_core_operation,
)
from machina.platform.plugin_host import PluginDiscoveryError, discover_plugins, plugins_dir
from machina.platform.plugins import (
    PLUGIN_API_VERSION,
    PluginCapability,
    PluginManifest,
    PluginManifestError,
)
from machina.platform.profiles import (
    LOCAL,
    PROFILES,
    SERVER,
    Capability,
    CapabilityError,
    Profile,
    active_profile,
    capability_matrix,
    profile,
    profile_for_database,
)
from machina.platform.rules import Effect, PolicyDecision, PolicyRule, PolicySet, RuleError

__all__ = [
    "CONTRACT_VERSION",
    "CORE_OPERATIONS",
    "EVENT_CONTRACT_VERSION",
    "EVENT_TYPES",
    "LOCAL",
    "PLUGIN_API_VERSION",
    "PROFILES",
    "RESOURCE_KINDS",
    "SERVER",
    "Capability",
    "CapabilityError",
    "ContractError",
    "Effect",
    "ErrorBody",
    "PluginCapability",
    "PluginDiscoveryError",
    "PluginManifest",
    "PluginManifestError",
    "PolicyDecision",
    "PolicyRule",
    "PolicySet",
    "Profile",
    "RuleError",
    "active_profile",
    "capability_matrix",
    "discover_plugins",
    "is_core_operation",
    "plugins_dir",
    "profile",
    "profile_for_database",
]
