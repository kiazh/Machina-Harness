"""Canonical operations must resolve to methods the gateway actually serves."""

from __future__ import annotations

import pytest

from machina.platform.contract import (
    CORE_OPERATION_METHODS,
    CORE_OPERATIONS,
    PLANNED_OPERATIONS,
    resolve_operation,
)
from tools.contracts.export_contracts import registered_methods


def test_every_core_operation_resolves_to_a_live_gateway_method() -> None:
    live = set(registered_methods())

    assert CORE_OPERATIONS == frozenset(CORE_OPERATION_METHODS)
    missing = {
        operation: method
        for operation, method in CORE_OPERATION_METHODS.items()
        if method not in live
    }
    assert not missing, f"core operations point at absent methods: {missing}"


def test_planned_operations_are_not_advertised_as_core() -> None:
    assert not (CORE_OPERATIONS & PLANNED_OPERATIONS)
    assert "permission.evaluate" in CORE_OPERATIONS
    assert "artifact.list" in CORE_OPERATIONS
    assert not PLANNED_OPERATIONS


def test_resolve_operation_maps_canonical_names_and_passes_unknowns() -> None:
    assert resolve_operation("session.prompt") == "prompt.submit"
    assert resolve_operation("session.compact") == "context.compress"
    assert resolve_operation("approval.reply") == "approvals.resolve"
    assert resolve_operation("prompt.submit") == "prompt.submit"
    assert resolve_operation("made.up") == "made.up"


@pytest.mark.asyncio
async def test_gateway_dispatches_a_canonical_operation_name() -> None:
    from machina.gateway.server import Gateway

    gateway = Gateway(lambda _: None, owns_db=False)
    seen: list[dict] = []

    async def handler(params):
        seen.append(params)
        return {"ok": True}

    gateway._methods["prompt.submit"] = handler

    assert await gateway.call("session.prompt", {"text": "hi"}) == {"ok": True}
    assert seen == [{"text": "hi"}]


@pytest.mark.asyncio
async def test_tool_list_is_a_first_class_operation() -> None:
    from machina.gateway.server import Gateway

    gateway = Gateway(lambda _: None, owns_db=False)
    payload = await gateway.call("tool.list", {})

    names = {row["name"] for row in payload["tools"]}
    assert {"read_file", "terminal"} <= names
    row = next(item for item in payload["tools"] if item["name"] == "read_file")
    assert "parameters" not in row

    with_schema = await gateway.call("tool.list", {"includeSchema": True})
    schema_row = next(item for item in with_schema["tools"] if item["name"] == "read_file")
    assert schema_row["parameters"]["type"] == "object"


@pytest.mark.asyncio
async def test_permission_evaluate_is_a_side_effect_free_dry_run(monkeypatch) -> None:
    from machina.core.config import config
    from machina.gateway.server import Gateway

    monkeypatch.setattr(
        config,
        "policy_rules",
        [{"action": "read", "resource": "README.md", "effect": "ask"}],
    )
    gateway = Gateway(lambda _: None, owns_db=False)

    payload = await gateway.call(
        "permission.evaluate",
        {"operation": "file.read", "targets": ["README.md"], "mode": "ask"},
    )

    assert payload["verdict"] == "pending"
    assert payload["approvalRequired"] is True
    assert payload["digest"]
    assert "policy requires review" in payload["reason"]


def test_http_guard_resolves_canonical_turn_aliases() -> None:
    from fastapi import HTTPException

    from machina.api.routes.rpc import reject_http_turn_methods

    for method in (
        "session.prompt",
        "session.interrupt",
        "prompt.submit",
        "prompt.cancel",
        "shutdown",
        "initialize",
    ):
        with pytest.raises(HTTPException):
            reject_http_turn_methods(method)
    reject_http_turn_methods("session.list")
