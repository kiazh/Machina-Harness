"""Canonical platform seams: contract, profiles, policy rules, plugins."""

from machina.platform.contract import (
    CONTRACT_VERSION,
    CORE_OPERATIONS,
    EVENT_TYPES,
    RESOURCE_KINDS,
    ContractError,
    ErrorBody,
    EventEnvelope,
    event_envelope,
    is_core_operation,
    validate_event,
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
    "CORE_OPERATIONS",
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
    "EventEnvelope",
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
    "event_envelope",
    "is_core_operation",
    "plugins_dir",
    "profile",
    "validate_event",
]
