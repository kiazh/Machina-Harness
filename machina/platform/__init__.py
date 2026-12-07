"""Canonical platform seams: contract, profiles, policy rules, plugins."""

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATION_METHODS,
    CORE_OPERATIONS,
    EVENT_CONTRACT_VERSION,
    EVENT_TYPES,
    PLANNED_OPERATIONS,
    RESOURCE_KINDS,
    ContractError,
    ErrorBody,
    is_core_operation,
    is_planned_operation,
    resolve_operation,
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
    capability_matrix,
    profile,
)
from machina.platform.rules import Effect, PolicyDecision, PolicyRule, PolicySet, RuleError

__all__ = [
    "CONTRACT_VERSION",
    "CORE_OPERATION_METHODS",
    "CORE_OPERATIONS",
    "EVENT_CONTRACT_VERSION",
    "EVENT_TYPES",
    "LOCAL",
    "PLANNED_OPERATIONS",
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
    "capability_matrix",
    "discover_plugins",
    "is_core_operation",
    "is_planned_operation",
    "plugins_dir",
    "profile",
    "resolve_operation",
]
