"""Ordered policy rules: intent, before exact approval binding.

A rule answers allow/ask/deny for an action and resource. The permission
broker still binds the exact reviewed action with a digest and durable claim;
rules never replace that execution boundary.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Any


class Effect(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class RuleError(ValueError):
    """A policy rule is malformed."""


@lru_cache(maxsize=2048)
def _pattern(pattern: str) -> re.Pattern[str]:
    pieces = []
    for char in pattern:
        if char == "*":
            pieces.append(".*")
        elif char == "?":
            pieces.append(".")
        else:
            pieces.append(re.escape(char))
    return re.compile("^" + "".join(pieces) + "$", re.IGNORECASE)


@dataclass(frozen=True)
class PolicyRule:
    action: str
    resource: str
    effect: Effect
    source: str = ""

    def __post_init__(self) -> None:
        if not str(self.action or "").strip():
            raise RuleError("policy action is required")
        if self.resource is None:
            raise RuleError("policy resource is required")
        if not isinstance(self.effect, Effect):
            raise RuleError("policy effect must be allow, ask, or deny")

    def matches(self, action: str, resource: str) -> bool:
        return bool(_pattern(self.action).match(action)) and bool(
            _pattern(self.resource).match(resource)
        )

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], *, source: str = "") -> PolicyRule:
        effect = str(value.get("effect") or "ask").lower()
        try:
            parsed = Effect(effect)
        except ValueError:
            raise RuleError(f"unknown policy effect: {effect!r}") from None
        return cls(
            action=str(value.get("action") or ""),
            resource=str(value.get("resource") or ""),
            effect=parsed,
            source=source or str(value.get("source") or ""),
        )


@dataclass(frozen=True)
class PolicyDecision:
    effect: Effect
    matched: PolicyRule | None
    reason: str


@dataclass(frozen=True)
class PolicySet:
    """Rules evaluated in order; the last matching rule wins."""

    rules: tuple[PolicyRule, ...] = ()

    @classmethod
    def from_mappings(cls, values: Iterable[Mapping[str, Any]], *, source: str = "") -> PolicySet:
        return cls(tuple(PolicyRule.from_mapping(value, source=source) for value in values))

    def extended(self, rules: Iterable[PolicyRule], *, source: str = "") -> PolicySet:
        appended = tuple(
            PolicyRule(rule.action, rule.resource, rule.effect, rule.source or source)
            for rule in rules
        )
        return PolicySet(self.rules + appended)

    def resolve(self, actions: Iterable[str], resources: Iterable[str]) -> PolicyDecision | None:
        """Evaluate every action/resource identity, or None when nothing matches.

        The last matching rule decides each pair; the strictest effect across
        all pairs wins. ``None`` is distinct from ``ask``: callers keep their
        existing default when the operator configured no matching rule.
        """
        action_values = [str(action) for action in actions if str(action or "")]
        if not action_values:
            return None
        resource_values = [str(resource) for resource in resources] or [""]
        rank = {Effect.ALLOW: 0, Effect.ASK: 1, Effect.DENY: 2}
        matched: PolicyRule | None = None
        worst: Effect | None = None
        for action in action_values:
            for resource in resource_values:
                selected = None
                for rule in self.rules:
                    if rule.matches(action, resource):
                        selected = rule
                if selected is None:
                    continue
                if worst is None or rank[selected.effect] > rank[worst]:
                    worst = selected.effect
                    matched = selected
        if worst is None or matched is None:
            return None
        source = matched.source or "policy"
        return PolicyDecision(
            worst, matched, f"{worst.value} from {source}: {matched.action} {matched.resource}"
        )

    def allows(self, action: str, resources: Iterable[str]) -> bool:
        """True only when the last matching rule for *action* is an allow."""
        decision = self.resolve([action], resources)
        return decision is not None and decision.effect is Effect.ALLOW

    def evaluate(self, action: str, resources: Iterable[str]) -> PolicyDecision:
        """Evaluate one action, defaulting to ask when no rule matches."""
        values = [str(resource) for resource in resources] or [""]
        decision = self.resolve([action], values)
        if decision is not None:
            return decision
        fallback = PolicyRule(action, values[0], Effect.ASK, "default")
        return PolicyDecision(Effect.ASK, fallback, "no rule matched; default ask")
