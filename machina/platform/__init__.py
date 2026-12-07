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
from machina.platform.events import from_gateway_event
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
    "PluginManifest",
    "PluginManifestError",
    "PolicyDecision",
    "PolicyRule",
    "PolicySet",
    "Profile",
    "RuleError",
    "capability_matrix",
    "event_envelope",
    "from_gateway_event",
    "is_core_operation",
    "profile",
    "validate_event",
]
