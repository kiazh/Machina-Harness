"""Canonical platform seams: contract, profiles, policy rules, plugins."""

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATION_METHODS,
    CORE_OPERATIONS,
    EVENT_CONTRACT_VERSION,
    EVENT_TYPES,
    RESOURCE_KINDS,
    ContractError,
    resolve_operation,
)
from machina.platform.plugin_host import PluginDiscoveryError, discover_plugins, plugins_dir
from machina.platform.plugin_runtime import (
    PluginCallResult,
    PluginHost,
    PluginProcess,
    PluginRuntimeError,
    PluginTool,
    plugin_host,
)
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
    "CORE_OPERATION_METHODS",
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
    "PluginCapability",
    "PluginCallResult",
    "PluginDiscoveryError",
    "PluginHost",
    "PluginManifest",
    "PluginManifestError",
    "PluginProcess",
    "PluginRuntimeError",
    "PluginTool",
    "PolicyDecision",
    "PolicyRule",
    "PolicySet",
    "Profile",
    "RuleError",
    "active_profile",
    "capability_matrix",
    "discover_plugins",
    "plugin_host",
    "plugins_dir",
    "profile",
    "profile_for_database",
    "resolve_operation",
]
