"""Bounded runtime knobs for harness-evolution experiments.

A *variant* is a small, validated set of mechanism overrides for the task-run
harness. Variants are what the optimizer in :mod:`tools.harness_optimize.loop`
promotes or rejects: the model stays fixed while one deterministic mechanism
changes at a time.

Only mechanisms with a safe, bounded implementation are exposed. There is no
arbitrary code, no prompt text, and no permission path in a variant. An absent
or invalid ``MACHINA_HARNESS_VARIANT`` leaves the harness exactly as it is.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)
ENV_VAR = "MACHINA_HARNESS_VARIANT"
BASELINE_ID = "baseline"


@dataclass(frozen=True)
class Mechanism:
    """One bounded harness knob."""

    kind: str  # bool | int
    default: Any
    minimum: int | None = None
    maximum: int | None = None
    description: str = ""


# Insertion order is the proposer's exploration order. Defaults mirror the
# task-run constants in ``machina.core.task_run``; keep them in sync.
MECHANISMS: dict[str, Mechanism] = {
    "deliverable_gate": Mechanism(
        "bool",
        True,
        description="Verify named output files at completion and emit one nudge.",
    ),
    "force_edit_turns": Mechanism(
        "int",
        0,
        0,
        20,
        "Turns without a source edit before read/search tools are disabled.",
    ),
    "max_churn_writes": Mechanism(
        "int",
        4,
        2,
        12,
        "Rewrites of one source file before a reflection nudge.",
    ),
    "edit_nudge_turns": Mechanism(
        "int",
        10,
        4,
        40,
        "Turns without any edit before the first edit nudge.",
    ),
    "wrap_up_turns": Mechanism(
        "int",
        4,
        1,
        12,
        "Turns reserved at the end for convergence.",
    ),
    "wrap_up_tool_calls": Mechanism(
        "int",
        10,
        4,
        40,
        "Tool calls reserved at the end for convergence.",
    ),
    "checkpoint_turns": Mechanism(
        "int",
        60,
        10,
        120,
        "Soft reflection checkpoint (one nudge, never a stop).",
    ),
    "max_turns": Mechanism(
        "int",
        500,
        40,
        500,
        "Hard turn cap for one task-run.",
    ),
    "max_tool_calls": Mechanism(
        "int",
        1200,
        80,
        1200,
        "Hard tool-call cap for one task-run.",
    ),
    "lean_tools": Mechanism(
        "bool",
        True,
        description="Project only repair-relevant tools on repair turns.",
    ),
}


def validate_mechanism(name: str, value: Any) -> None:
    """Raise ``ValueError`` when ``value`` is not a legal override."""
    spec = MECHANISMS.get(str(name))
    if spec is None:
        raise ValueError(f"unknown harness mechanism: {name!r}")
    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean")
        return
    if spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer")
        if spec.minimum is not None and value < spec.minimum:
            raise ValueError(f"{name} must be >= {spec.minimum}")
        if spec.maximum is not None and value > spec.maximum:
            raise ValueError(f"{name} must be <= {spec.maximum}")
        return
    raise ValueError(f"{name} has an unsupported mechanism kind")


def mechanism_catalog() -> list[dict[str, Any]]:
    """JSON-friendly descriptions for proposer prompts."""
    return [
        {
            "name": name,
            "kind": spec.kind,
            "default": spec.default,
            "minimum": spec.minimum,
            "maximum": spec.maximum,
            "description": spec.description,
        }
        for name, spec in MECHANISMS.items()
    ]


@dataclass(frozen=True)
class HarnessVariant:
    """A named set of mechanism overrides with a single parent."""

    variant_id: str
    parent_id: str | None = None
    mechanisms: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        identifier = str(self.variant_id or "").strip()
        if not identifier:
            raise ValueError("variant_id is required")
        cleaned: dict[str, Any] = {}
        for name, value in dict(self.mechanisms).items():
            validate_mechanism(name, value)
            cleaned[str(name)] = value
        object.__setattr__(self, "variant_id", identifier)
        object.__setattr__(self, "mechanisms", cleaned)

    def resolved(self) -> dict[str, Any]:
        """Every mechanism value with defaults filled in."""
        values = {name: spec.default for name, spec in MECHANISMS.items()}
        values.update(self.mechanisms)
        return values

    def value(self, name: str) -> Any:
        spec = MECHANISMS.get(name)
        if spec is None:
            raise ValueError(f"unknown harness mechanism: {name!r}")
        return self.mechanisms.get(name, spec.default)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant_id": self.variant_id,
            "parent_id": self.parent_id,
            "mechanisms": dict(self.mechanisms),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> HarnessVariant:
        return cls(
            variant_id=str(value.get("variant_id") or ""),
            parent_id=(str(value["parent_id"]) if value.get("parent_id") is not None else None),
            mechanisms=dict(value.get("mechanisms") or {}),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def env(self) -> dict[str, str]:
        return {ENV_VAR: self.to_json()}

    def changed_from(self, other: HarnessVariant) -> tuple[str, ...]:
        left = self.resolved()
        right = other.resolved()
        return tuple(name for name in MECHANISMS if left[name] != right[name])

    def child(self, name: str, value: Any, variant_id: str) -> HarnessVariant:
        """Return a child that differs from this variant in exactly one knob."""
        if name not in MECHANISMS:
            raise ValueError(f"unknown harness mechanism: {name!r}")
        validate_mechanism(name, value)
        if value == self.value(name):
            raise ValueError(f"{name} already has value {value!r}")
        mechanisms = dict(self.mechanisms)
        mechanisms[name] = value
        return HarnessVariant(
            variant_id=variant_id,
            parent_id=self.variant_id,
            mechanisms=mechanisms,
        )


def baseline_variant() -> HarnessVariant:
    return HarnessVariant(BASELINE_ID)


def variant_from_env(raw: str | None = None) -> HarnessVariant | None:
    """Parse ``MACHINA_HARNESS_VARIANT`` (inline JSON or a file path)."""
    text = (os.environ.get(ENV_VAR, "") if raw is None else raw).strip()
    if not text:
        return None
    if text.startswith("{"):
        payload = json.loads(text)
    else:
        payload = json.loads(Path(text).expanduser().read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("harness variant must be a JSON object")
    return HarnessVariant.from_dict(payload)


def active_variant() -> HarnessVariant | None:
    """Return the active variant, or ``None`` when none was supplied.

    A malformed override is logged and ignored: a broken experiment config must
    never prevent the agent from running. The optimizer validates variants
    before it writes them, so this is a last-resort fallback only.
    """
    try:
        return variant_from_env()
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        LOGGER.warning("ignoring invalid %s: %s", ENV_VAR, error)
        return None


__all__ = [
    "BASELINE_ID",
    "ENV_VAR",
    "HarnessVariant",
    "MECHANISMS",
    "Mechanism",
    "active_variant",
    "baseline_variant",
    "mechanism_catalog",
    "validate_mechanism",
    "variant_from_env",
]
