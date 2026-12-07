"""Foundation contracts for the one-service, two-profile platform."""

from __future__ import annotations

import json

import pytest

from machina.platform.contract import (
    CONTRACT_VERSION,
    EVENT_CONTRACT_VERSION,
    EVENT_TYPES,
    ErrorBody,
    is_core_operation,
    is_planned_operation,
)
from machina.platform.plugins import (
    PluginCapability,
    PluginManifest,
    PluginManifestError,
)
from machina.platform.profiles import (
    LOCAL,
    SERVER,
    Capability,
    CapabilityError,
    active_profile,
    capability_matrix,
    profile,
    profile_for_database,
)
from machina.platform.rules import Effect, PolicyRule, PolicySet, RuleError


def test_platform_event_vocabulary_is_the_live_protocol_schema() -> None:
    from machina.protocol import SCHEMA, wire_event

    assert EVENT_TYPES == frozenset(SCHEMA["events"])
    wire = wire_event("message.delta", "session-1", "turn-1", text="hello")
    assert wire["type"] in EVENT_TYPES
    assert EVENT_CONTRACT_VERSION == SCHEMA["version"]


def test_http_stream_events_validate_against_the_shared_schema() -> None:
    from machina.protocol import canonical_http_event, validate_event

    raw_events = (
        {"type": "text", "content": "hello"},
        {"type": "tool_call", "tool": "read_file", "args": {"path": "README.md"}},
        {"type": "tool_result", "tool": "read_file", "result": "ok"},
        {"type": "token_usage", "tokens": 3},
        {
            "type": "done",
            "content": "hello",
            "tokens": 3,
            "iterations": 1,
            "toolCalls": 1,
        },
    )
    for raw in raw_events:
        wire = canonical_http_event(raw, "session-1", "turn-1")
        validate_event(wire)
        assert wire["type"] in EVENT_TYPES


def test_error_body_keeps_machine_and_human_fields() -> None:
    body = ErrorBody("approval.expired", "request a fresh review", retryable=False).to_wire()

    assert body["error"]["code"] == "approval.expired"
    assert body["error"]["message"] == "request a fresh review"
    assert body["error"]["retryable"] is False


def test_profiles_make_durability_explicit() -> None:
    local = profile(LOCAL)
    server = profile(SERVER)

    assert local.supports(Capability.SESSIONS)
    # Both profiles use PostgreSQL: vector retrieval and fenced claims are
    # real guarantees locally, not server-only promises.
    local.require(Capability.VECTOR_SEARCH)
    local.require(Capability.FENCED_CLAIMS)
    assert not local.supports(Capability.MULTI_WORKER)
    assert not local.supports(Capability.OIDC)
    with pytest.raises(CapabilityError, match="server profile"):
        local.require(Capability.MULTI_WORKER)
    server.require(Capability.MULTI_WORKER)
    server.require(Capability.OIDC)
    assert set(capability_matrix()) == {LOCAL, SERVER}


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        ("postgresql://user:pass@127.0.0.1:5432/machina", LOCAL),
        ("postgresql://user:pass@localhost/machina", LOCAL),
        ("postgresql://user:pass@[::1]:5432/machina", LOCAL),
        ("postgresql://user:pass@db.internal:5432/machina", SERVER),
        ("", LOCAL),
        ("not a dsn", LOCAL),
    ],
)
def test_profile_for_database_derives_topology(dsn: str, expected: str) -> None:
    assert profile_for_database(dsn).name == expected


def test_active_profile_honors_explicit_override(monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_PROFILE", "server")
    assert active_profile().name == SERVER
    monkeypatch.setenv("MACHINA_PROFILE", "edge-database")
    with pytest.raises(CapabilityError):
        active_profile()


def test_unknown_profile_fails_closed() -> None:
    with pytest.raises(CapabilityError):
        profile("edge-database")


def test_policy_last_match_wins_and_wildcards_match_paths() -> None:
    policy = PolicySet(
        (
            PolicyRule("shell", "*", Effect.DENY),
            PolicyRule("shell", "git status *", Effect.ALLOW),
            PolicyRule("edit", "*.env", Effect.DENY),
        )
    )

    assert policy.evaluate("shell", ["git status --short"]).effect is Effect.ALLOW
    assert policy.evaluate("shell", ["rm -rf /"]).effect is Effect.DENY
    assert policy.evaluate("edit", ["src/main.py"]).effect is Effect.ASK
    assert policy.evaluate("edit", ["config/production.env"]).effect is Effect.DENY


def test_policy_deny_wins_across_multiple_resources() -> None:
    policy = PolicySet(
        (
            PolicyRule("edit", "*", Effect.ALLOW),
            PolicyRule("edit", "secrets/*", Effect.DENY),
        )
    )

    decision = policy.evaluate("edit", ["src/main.py", "secrets/token"])
    assert decision.effect is Effect.DENY


def test_policy_resolve_is_none_when_no_rule_matches() -> None:
    policy = PolicySet((PolicyRule("edit", "*.env", Effect.DENY),))

    assert policy.resolve(["edit"], ["src/main.py"]) is None
    assert policy.resolve([], ["src/main.py"]) is None
    assert policy.allows("edit", ["src/main.py"]) is False


def test_policy_resolve_accepts_multiple_action_identities() -> None:
    policy = PolicySet(
        (
            PolicyRule("shell", "*", Effect.DENY),
            PolicyRule("process.exec", "git status *", Effect.ALLOW),
        )
    )

    # The canonical allow cannot erase a deny stated for the alias family:
    # strictest effect across every identity wins.
    decision = policy.resolve(["process.exec", "shell"], ["git status --short"])
    assert decision is not None
    assert decision.effect is Effect.DENY


def test_policy_from_mappings_rejects_unknown_effect() -> None:
    with pytest.raises(RuleError):
        PolicySet.from_mappings([{"action": "edit", "resource": "*", "effect": "maybe"}])


def test_plugin_manifest_requires_explicit_capabilities() -> None:
    manifest = PluginManifest.from_mapping(
        {
            "id": "acme.reviewer",
            "version": "1.2.0",
            "entrypoint": "acme_reviewer/index.js",
            "capabilities": ["tools", "hooks"],
        }
    )

    assert manifest.allows(PluginCapability.TOOLS)
    assert not manifest.allows(PluginCapability.NETWORK)
    assert manifest.to_dict()["capabilities"] == ["hooks", "tools"]


@pytest.mark.parametrize(
    "mapping",
    [
        {"id": "Bad ID", "version": "1.0.0", "entrypoint": "index.js"},
        {"id": "acme", "version": "one", "entrypoint": "index.js"},
        {"id": "acme", "version": "1.0.0", "entrypoint": "../escape.js"},
        {
            "id": "acme",
            "version": "1.0.0",
            "entrypoint": "index.js",
            "capabilities": ["root"],
        },
        {
            "id": "acme",
            "version": "1.0.0",
            "entrypoint": "index.js",
            "apiVersion": "99",
        },
    ],
)
def test_plugin_manifest_rejects_unsafe_or_unknown_values(mapping: dict) -> None:
    with pytest.raises(PluginManifestError):
        PluginManifest.from_mapping(mapping)


def test_core_operations_are_explicit() -> None:
    assert is_core_operation("session.prompt")
    assert is_core_operation("permission.evaluate")
    assert not is_planned_operation("permission.evaluate")
    assert is_core_operation("artifact.list")
    assert not is_planned_operation("artifact.list")
    assert not is_planned_operation("session.prompt")
    assert not is_core_operation("host.setup")


@pytest.mark.asyncio
async def test_platform_gateway_reports_the_canonical_contract(monkeypatch) -> None:
    from machina.gateway.features.platform_feature import platform_contract

    monkeypatch.setenv("MACHINA_PROFILE", "server")
    payload = await platform_contract(None, {})

    assert payload["contractVersion"] == CONTRACT_VERSION
    assert payload["eventContractVersion"] == EVENT_CONTRACT_VERSION
    assert payload["profile"]["name"] == "server"
    assert "session.prompt" in payload["coreOperations"]
    assert payload["coreOperationMethods"]["session.prompt"] == "prompt.submit"
    assert payload["coreOperationMethods"]["permission.evaluate"] == "permissions.evaluate"
    assert "artifact.list" in payload["coreOperations"]
    assert payload["plannedOperations"] == []
    assert "message.delta" in payload["events"]
    assert set(payload["profiles"]) == {LOCAL, SERVER}


@pytest.mark.asyncio
async def test_platform_gateway_reports_a_real_local_profile(monkeypatch) -> None:
    from machina.gateway.features.platform_feature import platform_contract

    monkeypatch.setenv("MACHINA_PROFILE", "local")
    payload = await platform_contract(None, {})

    assert payload["profile"]["name"] == LOCAL
    capabilities = set(payload["profile"]["capabilities"])
    assert {"vector_search", "fenced_claims", "approvals"} <= capabilities
    assert "multi_worker" not in capabilities
    assert "oidc" not in capabilities


def test_generated_typescript_contract_is_current() -> None:
    from pathlib import Path

    from tools.generate_platform_contract import render

    generated = Path("ui/src/platformContract.ts").read_text(encoding="utf-8")
    assert generated == render()


def test_plugin_discovery_reads_valid_manifests(tmp_path, monkeypatch) -> None:
    from machina.platform.plugin_host import discover_plugins

    plugin = tmp_path / "acme"
    plugin.mkdir()
    (plugin / "plugin.json").write_text(
        json.dumps(
            {
                "id": "acme.reviewer",
                "version": "1.2.0",
                "entrypoint": "index.js",
                "capabilities": ["tools"],
            }
        ),
        encoding="utf-8",
    )

    manifests = discover_plugins(tmp_path)

    assert [manifest.id for manifest in manifests] == ["acme.reviewer"]


def test_plugin_discovery_rejects_duplicate_ids(tmp_path) -> None:
    from machina.platform.plugin_host import PluginDiscoveryError, discover_plugins

    for name in ("one", "two"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "plugin.json").write_text(
            json.dumps(
                {
                    "id": "acme.duplicate",
                    "version": "1.0.0",
                    "entrypoint": "index.js",
                }
            ),
            encoding="utf-8",
        )

    with pytest.raises(PluginDiscoveryError, match="duplicate"):
        discover_plugins(tmp_path)
