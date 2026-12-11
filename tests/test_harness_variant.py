"""Bounded harness variants and their TaskRunPolicy application."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from machina.core.harness_variant import (
    ENV_VAR,
    HarnessVariant,
    active_variant,
    baseline_variant,
    mechanism_catalog,
    validate_mechanism,
    variant_from_env,
)
from machina.core.task_run import TaskRunPolicy


def test_unknown_mechanism_and_bad_types_are_rejected() -> None:
    with pytest.raises(ValueError):
        HarnessVariant("v1", mechanisms={"nope": 1})
    with pytest.raises(ValueError):
        validate_mechanism("deliverable_gate", 1)
    with pytest.raises(ValueError):
        validate_mechanism("max_turns", True)
    with pytest.raises(ValueError):
        validate_mechanism("max_turns", 39)
    with pytest.raises(ValueError):
        validate_mechanism("max_turns", 501)


def test_resolved_defaults_and_catalog() -> None:
    variant = baseline_variant()
    values = variant.resolved()
    assert values["deliverable_gate"] is True
    assert values["wrap_up_turns"] == 4
    assert values["max_turns"] == 500
    names = [item["name"] for item in mechanism_catalog()]
    assert names[0] == "deliverable_gate"
    assert "force_edit_turns" in names


def test_child_changes_exactly_one_mechanism() -> None:
    parent = HarnessVariant("v1", mechanisms={"wrap_up_turns": 6})
    child = parent.child("force_edit_turns", 5, "v2")
    assert child.parent_id == "v1"
    assert child.changed_from(parent) == ("force_edit_turns",)
    assert child.value("wrap_up_turns") == 6
    with pytest.raises(ValueError):
        parent.child("wrap_up_turns", 6, "v3")


def test_env_parses_inline_json_and_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"variant_id": "v7", "parent_id": "v1", "mechanisms": {"wrap_up_turns": 3}}
    monkeypatch.setenv(ENV_VAR, json.dumps(payload))
    assert active_variant().variant_id == "v7"

    path = tmp_path / "variant.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv(ENV_VAR, str(path))
    assert variant_from_env().value("wrap_up_turns") == 3


def test_invalid_env_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "{not json")
    assert active_variant() is None
    monkeypatch.setenv(
        ENV_VAR, json.dumps({"variant_id": "v1", "mechanisms": {"wrap_up_turns": 99}})
    )
    assert active_variant() is None


def test_policy_applies_variant_gate_and_budgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = HarnessVariant(
        "v1",
        mechanisms={
            "deliverable_gate": False,
            "wrap_up_turns": 2,
            "wrap_up_tool_calls": 4,
            "max_turns": 40,
            "max_tool_calls": 80,
            "checkpoint_turns": 10,
            "max_churn_writes": 2,
            "edit_nudge_turns": 4,
            "force_edit_turns": 5,
            "lean_tools": False,
        },
    )
    monkeypatch.setenv(ENV_VAR, variant.to_json())
    policy = TaskRunPolicy("Save the report to output/report.md", workspace_root=tmp_path)
    assert policy.deliverables.active is False
    assert policy.wrap_up_turns == 2
    assert policy.wrap_up_tool_calls == 4
    assert policy.max_turns == 40
    assert policy.max_tool_calls == 80
    assert policy.checkpoint_turns == 10
    assert policy.max_churn_writes == 2
    assert policy.edit_nudge_turns == 4
    assert policy.force_edit_turns == 5
    assert policy.lean_tools is False


def test_explicit_arguments_win_over_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = HarnessVariant(
        "v1",
        mechanisms={"max_turns": 40, "wrap_up_turns": 2, "force_edit_turns": 5},
    )
    monkeypatch.setenv(ENV_VAR, variant.to_json())
    policy = TaskRunPolicy(
        "Fix the bug",
        max_turns=7,
        wrap_up_turns=3,
        force_edit_turns=1,
        workspace_root=tmp_path,
    )
    assert policy.max_turns == 7
    assert policy.wrap_up_turns == 3
    assert policy.force_edit_turns == 1


def test_no_variant_keeps_existing_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    policy = TaskRunPolicy("Save the report to output/report.md", workspace_root=tmp_path)
    assert policy.deliverables.active is True
    assert policy.max_turns == 500
    assert policy.wrap_up_turns == 4
    assert policy.lean_tools is True
