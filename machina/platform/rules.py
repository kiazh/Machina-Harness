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
from typing import Any


class Effect(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class RuleError(ValueError):
    """A policy rule is malformed."""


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

    def evaluate(self, action: str, resources: Iterable[str]) -> PolicyDecision:
        values = [str(resource) for resource in resources] or [""]
        matched: PolicyRule | None = None
        worst = Effect.ALLOW
        rank = {Effect.ALLOW: 0, Effect.ASK: 1, Effect.DENY: 2}
        for resource in values:
            selected = None
            for rule in self.rules:
                if rule.matches(action, resource):
                    selected = rule
            if selected is None:
                selected = PolicyRule(action, resource, Effect.ASK, "default")
            if rank[selected.effect] > rank[worst]:
                worst = selected.effect
            if matched is None or selected.effect is not Effect.ALLOW:
                matched = selected
        reason = (
            "no rule matched; default ask"
            if matched is not None and matched.source == "default"
            else f"{worst.value} from {matched.action} {matched.resource}"
            if matched is not None
            else "no rule matched"
        )
        return PolicyDecision(worst, matched, reason)
