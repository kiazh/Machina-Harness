"""Ordered policy rules gate the broker without replacing approval binding."""

from __future__ import annotations

import pytest

from machina.core.config import config, validate_value
from machina.permissions.broker import (
    ApprovalDenied,
    NeedsApproval,
    clear_execution_context,
    get_execution_context,
    permission_broker,
    set_approval_handler,
)
from machina.permissions.policy import build_request


@pytest.fixture(autouse=True)
def _isolated_broker(monkeypatch):
    from machina.permissions import store

    async def _no_db():
        return None

    monkeypatch.setattr(store, "_db", _no_db)
    monkeypatch.setattr(config, "policy_rules", [])
    set_approval_handler(None)
    clear_execution_context()
    yield
    clear_execution_context()
    set_approval_handler(None)


def _rules(monkeypatch, rules: list[dict[str, str]]) -> None:
    monkeypatch.setattr(config, "policy_rules", rules)


def _request(tmp_path, **overrides):
    params = {
        "operation": "process.exec",
        "argv": ["custom-linter", "--check"],
        "cwd": str(tmp_path),
        "workspace": str(tmp_path),
        "mode": "ask",
        "session_id": "00000000-0000-0000-0000-000000000001",
        "agent_id": "harness",
    }
    params.update(overrides)
    return build_request(**params)


@pytest.mark.asyncio
async def test_allow_rule_upgrades_a_pending_action(tmp_path, monkeypatch) -> None:
    _rules(
        monkeypatch,
        [{"action": "process.exec", "resource": "custom-linter *", "effect": "allow"}],
    )

    request = await permission_broker.guard(_request(tmp_path))

    assert request.digest
    assert request.approval_id == ""
    context = get_execution_context()
    assert context is not None
    assert context["digest"] == request.digest
    assert context["operation"] == "process.exec"


@pytest.mark.asyncio
async def test_allow_rule_cannot_cover_a_derived_risk_capability(tmp_path, monkeypatch) -> None:
    _rules(monkeypatch, [{"action": "process.exec", "resource": "*", "effect": "allow"}])

    with pytest.raises(NeedsApproval):
        await permission_broker.guard(_request(tmp_path, argv=["rm", "-rf", "build"]))


@pytest.mark.asyncio
async def test_explicit_capability_rule_covers_the_risk_capability(tmp_path, monkeypatch) -> None:
    _rules(
        monkeypatch,
        [
            {"action": "process.exec", "resource": "*", "effect": "allow"},
            {"action": "destructive_system", "resource": "*", "effect": "allow"},
        ],
    )

    request = await permission_broker.guard(_request(tmp_path, argv=["rm", "-rf", "build"]))

    assert request.approval_id == ""


@pytest.mark.asyncio
async def test_wildcard_allow_cannot_cover_a_risk_capability(tmp_path, monkeypatch) -> None:
    _rules(monkeypatch, [{"action": "*", "resource": "*", "effect": "allow"}])

    with pytest.raises(NeedsApproval):
        await permission_broker.guard(_request(tmp_path, argv=["rm", "-rf", "build"]))


@pytest.mark.asyncio
async def test_allow_rule_cannot_skip_irreversible_send(tmp_path, monkeypatch) -> None:
    _rules(monkeypatch, [{"action": "*", "resource": "*", "effect": "allow"}])

    with pytest.raises(NeedsApproval):
        await permission_broker.guard(
            _request(
                tmp_path,
                operation="tool.apple_mail_send",
                argv=[],
                targets=["operator@example.test"],
            )
        )


@pytest.mark.asyncio
async def test_allow_rule_cannot_activate_full_mode(tmp_path, monkeypatch) -> None:
    _rules(monkeypatch, [{"action": "process.exec", "resource": "*", "effect": "allow"}])

    with pytest.raises(NeedsApproval):
        await permission_broker.guard(_request(tmp_path, mode="full"))


@pytest.mark.asyncio
async def test_deny_rule_wins_even_over_full_authority(tmp_path, monkeypatch) -> None:
    _rules(monkeypatch, [{"action": "process.exec", "resource": "*", "effect": "deny"}])

    with pytest.raises(ApprovalDenied, match="denied by policy"):
        await permission_broker.guard(_request(tmp_path, mode="full"))


@pytest.mark.asyncio
async def test_ask_rule_forces_review_of_an_otherwise_allowed_action(tmp_path, monkeypatch) -> None:
    target = tmp_path / "src" / "app.py"
    target.parent.mkdir(parents=True)
    target.write_text("value = 1\n", encoding="utf-8")
    _rules(monkeypatch, [{"action": "read", "resource": "src/*", "effect": "ask"}])

    with pytest.raises(NeedsApproval):
        await permission_broker.guard(
            _request(tmp_path, operation="file.read", argv=[], targets=[str(target)])
        )


@pytest.mark.asyncio
async def test_deny_rule_blocks_a_routine_project_read(tmp_path, monkeypatch) -> None:
    target = tmp_path / "secrets" / "token.txt"
    target.parent.mkdir(parents=True)
    target.write_text("do not read\n", encoding="utf-8")
    _rules(monkeypatch, [{"action": "file.read", "resource": "secrets/*", "effect": "deny"}])

    with pytest.raises(ApprovalDenied, match="denied by policy"):
        await permission_broker.guard(
            _request(tmp_path, operation="file.read", argv=[], targets=[str(target)])
        )


def test_policy_rules_accept_a_json_environment_value() -> None:
    parsed = validate_value(
        "policy_rules",
        '[{"action":"shell","resource":"git status *","effect":"allow"}]',
    )

    assert parsed == [{"action": "shell", "resource": "git status *", "effect": "allow"}]


@pytest.mark.parametrize(
    "value",
    [
        "not-json",
        {"action": "shell"},
        [{"action": "", "resource": "*", "effect": "allow"}],
        [{"action": "shell", "resource": "*", "effect": "maybe"}],
        [{"action": "shell", "resource": "*", "effect": "allow"}] * 129,
    ],
)
def test_policy_rules_refuse_malformed_config(value) -> None:
    with pytest.raises(ValueError):
        validate_value("policy_rules", value)
