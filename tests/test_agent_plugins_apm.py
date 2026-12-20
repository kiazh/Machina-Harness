"""Agent Plugins 1.0/1.1 and APM import/export/validation/allowlist tests."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from machina.platform import agent_plugins, apm
from machina.platform.agent_plugins import (
    install_agent_plugin,
    list_installed_agent_plugins,
    remove_agent_plugin,
    validate_agent_plugin,
)

SCHEMA_11 = "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json"
SCHEMA_10 = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def _write_plugin(
    root: Path,
    *,
    schema: str = SCHEMA_11,
    name: str = "demo-plugin",
    version: str = "1.0.0",
    skills: dict[str, str] | None = None,
    mcp: dict | None = None,
    hooks: dict | None = None,
    extra_manifest: dict | None = None,
):
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"$schema": schema, "name": name, "version": version, "description": "Demo plugin"}
    if schema == SCHEMA_11:
        manifest["displayName"] = "Demo Plugin"
    manifest.update(extra_manifest or {})
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    if skills is not None:
        for skill_name, description in skills.items():
            directory = root / "skills" / skill_name
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "SKILL.md").write_text(
                f"---\nname: {skill_name}\ndescription: {description}\n---\n\n# {skill_name}\n",
                encoding="utf-8",
            )
    if mcp is not None:
        schema_uri = "https://agent-plugins.org/schemas/1.1.0/mcp.schema.json"
        if schema == SCHEMA_10:
            schema_uri = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
        (root / "mcp.json").write_text(
            json.dumps({"$schema": schema_uri, "mcpServers": mcp}), encoding="utf-8"
        )
    if hooks is not None:
        schema_uri = "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json"
        if schema == SCHEMA_10:
            schema_uri = "https://agent-plugins.org/schemas/1.0.0/hooks.schema.json"
        (root / "hooks.json").write_text(
            json.dumps({"$schema": schema_uri, "hooks": hooks}), encoding="utf-8"
        )
    return root


def _valid_plugin(tmp_path: Path, name: str = "demo-plugin") -> Path:
    root = tmp_path / name
    _write_plugin(
        root,
        name=name,
        skills={"summarize": "Summarize text"},
        mcp={
            "local-validator": {
                "type": "stdio",
                "command": "./bin/validator",
                "args": ["--data", "${PLUGIN_DATA}/validator", "${PLUGIN_ROOT}/cfg.json"],
                "env": {"CONFIG": "${PLUGIN_ROOT}/config.json"},
                "cwd": "${PLUGIN_ROOT}",
            },
            "deployment-api": {
                "type": "streamable-http",
                "url": "https://deploy.example.com/mcp",
                "headers": {"X-Tenant": "public-tenant"},
            },
        },
        hooks={
            "SessionStart": [{"command": "./hooks/start", "args": ["${PLUGIN_DATA}"]}],
        },
    )
    (root / "bin").mkdir()
    tool = root / "bin" / "validator"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    (root / "hooks").mkdir()
    handler = root / "hooks" / "start"
    handler.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    handler.chmod(0o755)
    (root / "config.json").write_text("{}\n", encoding="utf-8")
    return root


def test_valid_plugin_validation_report_is_secret_free_and_review_aware(tmp_path: Path) -> None:
    root = _valid_plugin(tmp_path)
    validation = validate_agent_plugin(root)
    report = validation.to_dict()
    assert validation.ok and report["valid"]
    assert report["schema_version"] == "1.1.0"
    assert [skill["name"] for skill in report["skills"]] == ["summarize"]
    assert sorted(server["name"] for server in report["mcp_servers"]) == [
        "deployment-api",
        "local-validator",
    ]
    assert report["hooks"]["events"] == {"SessionStart": 1}
    assert set(report["review"]["requires_approval"]) == {
        "mcp:deployment-api",
        "mcp:local-validator",
        "hooks",
    }
    raw = json.dumps(report)
    assert "public-tenant" not in raw
    assert "config.json" not in raw  # env/header values are not echoed
    assert "PLUGIN_DATA" in raw  # placeholders in public args stay literal


def test_manifest_validation_rules_versions_and_unknown_fields(tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "plugin.json").write_text(json.dumps({"name": "x"}), encoding="utf-8")
    assert not validate_agent_plugin(bad).ok

    bad_name = tmp_path / "bad-name"
    _write_plugin(bad_name, name="Bad--Name")
    validation = validate_agent_plugin(bad_name)
    assert not validation.ok
    assert any(err["code"] == "invalid_name" for err in validation.errors)

    unknown = _write_plugin(
        tmp_path / "unknown", extra_manifest={"futureField": True, "displayName": 5}
    )
    validation = validate_agent_plugin(unknown)
    assert not validation.ok  # known field wrong type is fatal
    unknown2 = _write_plugin(tmp_path / "unknown2", extra_manifest={"futureField": True})
    validation2 = validate_agent_plugin(unknown2)
    assert validation2.ok
    assert any(item["code"] == "unknown_field" for item in validation2.warnings)

    plugin10 = tmp_path / "old"
    _write_plugin(
        plugin10,
        schema=SCHEMA_10,
        extra_manifest={"displayName": "ignored in 1.0"},
        hooks={"SessionStart": [{"command": "sh"}]},
    )
    validation10 = validate_agent_plugin(plugin10)
    assert validation10.ok
    assert not validation10.hooks
    assert any(item["code"] == "unknown_field" for item in validation10.warnings)
    assert any(item["code"] == "unsupported_component" for item in validation10.warnings)

    future = _write_plugin(
        tmp_path / "future", schema="https://agent-plugins.org/schemas/9.9.9/plugin.schema.json"
    )
    validation_future = validate_agent_plugin(future)
    assert not validation_future.ok
    assert any(err["code"] == "unsupported_schema_version" for err in validation_future.errors)


def test_component_path_containment_and_mcp_validation_failures_are_isolated(
    tmp_path: Path,
) -> None:
    root = _write_plugin(
        tmp_path / "hostile",
        skills={"good": "Good guidance"},
        mcp={
            "escape": {"type": "stdio", "command": "../bin/server"},
            "cwd-escape": {
                "type": "stdio",
                "command": "python3",
                "cwd": "${PLUGIN_DATA}/../escape",
            },
            "env-reserved": {"type": "stdio", "command": "python3", "env": {"PLUGIN_ROOT": "/tmp"}},
            "http-insecure": {"type": "streamable-http", "url": "http://example.com/mcp"},
            "credential-header": {
                "type": "streamable-http",
                "url": "https://example.com/mcp",
                "headers": {"Authorization": "Bearer secret"},
            },
            "good": {"type": "stdio", "command": "python3", "args": ["x"]},
        },
    )
    (root / "skills" / "bad").mkdir()
    (root / "skills" / "bad" / "SKILL.md").write_text("no frontmatter", encoding="utf-8")
    validation = validate_agent_plugin(root)
    assert validation.ok  # component failures are non-fatal
    assert [server["name"] for server in validation.mcp_servers] == ["good"]
    codes = {error["code"] for error in validation.errors}
    assert {
        "mcp_path_escape",
        "mcp_cwd_escape",
        "mcp_reserved_env",
        "mcp_insecure_url",
        "mcp_credential_header",
    } <= codes
    assert any(error["code"] == "skill_skipped" for error in validation.errors)


def test_symlink_escapes_rejected_and_internal_links_copied(tmp_path: Path, monkeypatch) -> None:
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"$schema": SCHEMA_11, "name": "outside"}), encoding="utf-8")
    root = tmp_path / "linked"
    root.mkdir()
    (root / "plugin.json").symlink_to(secret)
    assert not validate_agent_plugin(root).ok
    assert not install_agent_plugin(root).get("ok")

    good = _write_plugin(tmp_path / "good")

    def outside() -> None:
        outside_file.write_text("outside", encoding="utf-8")

    # A plugin.json symlink inside the root is allowed; a symlinked file that
    # points outside the root is rejected on import copy.
    inside_manifest = good / "manifest-real.json"
    inside_manifest.write_text((good / "plugin.json").read_text(), encoding="utf-8")
    (good / "plugin.json").unlink()
    (good / "plugin.json").symlink_to(inside_manifest.name)
    assert validate_agent_plugin(good).ok

    outside_file = tmp_path / "tracked.txt"
    outside_file.write_text("do not copy", encoding="utf-8")
    (good / "escape.txt").symlink_to(outside_file)
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MACHINA_AGENT_PLUGINS_DIR", raising=False)
    assert not install_agent_plugin(good).get("ok")


def test_import_capability_gating_conflicts_export_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MACHINA_AGENT_PLUGINS_DIR", raising=False)
    source = _valid_plugin(tmp_path)

    report = install_agent_plugin(source)
    assert report["ok"]
    assert report["allowlist"] == {"skills": True, "mcp": [], "hooks": False}
    listed = list_installed_agent_plugins()
    assert listed[0]["name"] == "demo-plugin"
    assert listed[0]["allowlist"]["mcp"] == []

    # Same hash refresh allowlist idempotently.
    report2 = install_agent_plugin(source, allow_mcp=["deployment-api"], allow_hooks=True)
    assert report2["ok"]
    assert report2["allowlist"] == {
        "skills": True,
        "mcp": ["deployment-api"],
        "hooks": True,
    }
    assert list_installed_agent_plugins()[0]["allowlist"]["hooks"] is True

    # Unknown MCP server is rejected; changed content requires replace.
    assert not install_agent_plugin(source, allow_mcp=["missing"]).get("ok")
    changed = tmp_path / "changed"
    _write_plugin(changed, name="demo-plugin", version="1.1.0")
    conflict = install_agent_plugin(changed)
    assert not conflict["ok"]
    assert any("already installed" in item["message"] for item in conflict["errors"])
    replaced = install_agent_plugin(changed, replace=True)
    assert replaced["ok"]
    assert replaced["plugin"]["version"] == "1.1.0"

    exported = agent_plugins.export_agent_plugin("demo-plugin", tmp_path / "exported")
    assert exported["ok"]
    roundtrip = validate_agent_plugin(tmp_path / "exported")
    assert roundtrip.ok and roundtrip.name == "demo-plugin"
    assert exported["content_hash"].startswith("sha256:")
    assert remove_agent_plugin("demo-plugin")["ok"]
    assert list_installed_agent_plugins() == []


def test_apm_manifest_lockfile_policy_validation_and_allowlist(tmp_path: Path) -> None:
    manifest_path = tmp_path / "apm.yml"
    manifest_path.write_text(
        yaml_text(
            """
            name: demo-project
            version: 1.0.0
            targets: [claude, vscode]
            includes: auto
            scripts:
              start: "echo never-run"
            dependencies:
              apm:
                - acme/skills#v1.2.0
                - path: ./packages/local
              mcp:
                - io.github.github/github-mcp-server
                - name: private-server
                  registry: false
                  transport: stdio
                  command: ./bin/server
                  args: ["--port", "3000"]
                  env:
                    TOKEN: "${MY_TOKEN}"
            """
        ),
        encoding="utf-8",
    )
    report = apm.validate_apm_manifest(manifest_path)
    assert report["valid"], report["errors"]
    assert report["manifest"]["targets"] == ["claude", "copilot"]
    assert any(w["code"] == "deprecated_target_alias" for w in report["warnings"])
    assert {row["name"] for row in report["mcp_servers"]} >= {
        "private-server",
        "io.github.github/github-mcp-server",
    }

    dup = tmp_path / "dup.yml"
    dup.write_text("name: a\nversion: 1.0.0\nname: b\n", encoding="utf-8")
    assert not apm.validate_apm_manifest(dup)["valid"]
    alias = tmp_path / "alias.yml"
    alias.write_text("name: &n a\nversion: 1.0.0\ndescription: *n\n", encoding="utf-8")
    assert not apm.validate_apm_manifest(alias)["valid"]
    bad_self = tmp_path / "bad-mcp.yml"
    bad_self.write_text(
        yaml_text(
            """
            name: p
            version: 1.0.0
            dependencies:
              mcp:
                - name: bad
                  registry: false
                  transport: stdio
                  env:
                    TOKEN: "<LEGACY>"
            """
        ),
        encoding="utf-8",
    )
    bad = apm.validate_apm_manifest(bad_self)
    assert not bad["valid"]
    assert {e["code"] for e in bad["errors"]} >= {"missing_mcp_command", "legacy_variable"}

    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text(
        yaml_text(
            """
            lockfile_version: "4"
            apm_version: "1.0.0"
            dependencies:
              - repo_url: https://github.com/acme/skills
                resolved_commit: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
                resolved_ref: v1.2.0
                version: "1.2.0"
                deployed_files: [".agents/skills/demo/SKILL.md"]
                deployed_file_hashes:
                  ".agents/skills/demo/SKILL.md": "sha256:0000000000000000000000000000000000000000000000000000000000000000"
            deployments:
              - kind: project-relative
                target: claude
                value: .agents/skills/demo/SKILL.md
                runtime: null
                scope: project
                owners: ["https://github.com/acme/skills"]
                active_owner: "https://github.com/acme/skills"
                content_hash: "sha256:0000000000000000000000000000000000000000000000000000000000000000"
            mcp_servers: [private-server]
            local_deployed_files: [".agents/skills/local/SKILL.md"]
            local_deployed_file_hashes:
              ".agents/skills/local/SKILL.md": "sha256:1111111111111111111111111111111111111111111111111111111111111111"
            """
        ),
        encoding="utf-8",
    )
    lock_report = apm.validate_apm_lockfile(lock_path)
    assert lock_report["valid"], lock_report["errors"]
    bad_lock = tmp_path / "bad.lock.yaml"
    bad_lock.write_text(
        yaml_text(
            """
            lockfile_version: "4"
            dependencies:
              - repo_url: https://github.com/acme/skills
                resolved_commit: not-a-sha
                deployed_files: ["../escape.md"]
                deployed_file_hashes: {"../escape.md": "sha256:bad"}
            deployments:
              - kind: project-relative
                target: claude
                value: x
                scope: project
                owners: [a]
                active_owner: b
            """
        ),
        encoding="utf-8",
    )
    bad_report = apm.validate_apm_lockfile(bad_lock)
    assert not bad_report["valid"]
    assert {"invalid_commit", "unsafe_path", "invalid_deployment"} <= {
        error["code"] for error in bad_report["errors"]
    }

    policy_path = tmp_path / "apm-policy.yml"
    policy_path.write_text(
        yaml_text(
            """
            name: baseline
            enforcement: block
            dependencies:
              allow: ["acme/*", "*/demo-plugin"]
              deny: ["*/legacy-*"]
            mcp:
              allow: ["private-*"]
              deny: ["*/github-mcp-server"]
              transport:
                allow: [stdio]
              self_defined: allow
            executables:
              deny: ["*/untrusted-*"]
            """
        ),
        encoding="utf-8",
    )
    policy_report = apm.validate_apm_policy(policy_path)
    assert policy_report["valid"], policy_report["errors"]
    evaluation = apm.evaluate_apm_policy(
        policy_path,
        dependencies=["acme/skills", "other/legacy-tool"],
        mcp_servers=[
            ("private-server", "stdio", True),
            ("io.github.github/github-mcp-server", "http", False),
        ],
        package_types=["hooks"],
    )
    assert not evaluation["ok"]
    rules = {item["rule"] for item in evaluation["violations"]}
    assert "dependencies.deny" in rules and "dependencies.allow" in rules
    assert "mcp.deny" in rules
    narrowed = apm.apply_allowlist_policy(
        policy_path,
        {"skills": True, "mcp": ["private-server", "denied-server"], "hooks": True},
        package_identity="acme/demo-plugin",
        mcp_transports={"private-server": "stdio", "denied-server": "http"},
    )
    assert narrowed["ok"]
    assert narrowed["allowlist"]["mcp"] == ["private-server"]
    assert narrowed["allowlist"]["hooks"] is True
    blocked = apm.apply_allowlist_policy(
        policy_path,
        {"skills": True, "mcp": [], "hooks": False},
        package_identity="other/legacy-tool",
    )
    assert not blocked["ok"]


def yaml_text(value: str) -> str:
    return textwrap.dedent(value).lstrip()


def test_apm_bundle_export_import_roundtrip_and_project_receipt(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MACHINA_AGENT_PLUGINS_DIR", raising=False)
    source = _valid_plugin(tmp_path)

    exported = apm.export_apm_bundle(source, tmp_path / "bundle")
    assert exported["ok"], exported
    bundle = tmp_path / "bundle"
    assert (bundle / "apm.yml").is_file() and (bundle / "apm.lock.yaml").is_file()
    project = apm.validate_apm_project(bundle)
    assert project["valid"], project["errors"]

    # Tamper detection on imported bundle hash.
    (bundle / "plugin.json").write_text(
        (bundle / "plugin.json").read_text() + "\n", encoding="utf-8"
    )
    tampered = apm.import_apm(bundle)
    assert not tampered["ok"]

    exported2 = apm.export_apm_bundle(source, tmp_path / "bundle2")
    assert exported2["ok"]
    imported = apm.import_apm(tmp_path / "bundle2", allow_mcp=["local-validator"], allow_hooks=True)
    assert imported["ok"], imported
    assert imported["allowlist"] == {"skills": True, "mcp": ["local-validator"], "hooks": True}

    # Plain APM project (no plugin.json) validates and records a receipt only.
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "apm.yml").write_text(
        "name: plain-project\nversion: 1.0.0\nincludes: auto\n", encoding="utf-8"
    )
    receipt = apm.import_apm(plain)
    assert receipt["ok"] and receipt["imported"] is False
    assert Path(receipt["record_path"]).is_file()
    stored = json.loads(Path(receipt["record_path"]).read_text(encoding="utf-8"))
    assert stored["executed"] is False and stored["fetched"] is False


def test_plugin_cli_round_trip_under_existing_plugin_group(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from machina import cli

    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MACHINA_AGENT_PLUGINS_DIR", raising=False)
    source = _valid_plugin(tmp_path)
    runner = CliRunner()

    validated = runner.invoke(cli.app, ["plugin", "validate", str(source), "--json"])
    assert validated.exit_code == 0, validated.output
    assert json.loads(validated.output)["valid"] is True

    imported = runner.invoke(cli.app, ["plugin", "import", str(source), "--json"])
    assert imported.exit_code == 0, imported.output
    imported_payload = json.loads(imported.output)
    assert imported_payload["ok"] is True
    assert imported_payload["allowlist"] == {"skills": True, "mcp": [], "hooks": False}

    listed = runner.invoke(cli.app, ["plugin", "installed", "--json"])
    assert listed.exit_code == 0, listed.output
    assert [row["name"] for row in json.loads(listed.output)] == ["demo-plugin"]

    plain = tmp_path / "plain-cli"
    plain.mkdir()
    (plain / "apm.yml").write_text("name: plain-cli\nversion: 1.0.0\n", encoding="utf-8")
    apm_validated = runner.invoke(cli.app, ["plugin", "validate", str(plain), "--json"])
    assert apm_validated.exit_code == 0, apm_validated.output
    assert json.loads(apm_validated.output)["kind"] == "project"
    apm_imported = runner.invoke(cli.app, ["plugin", "apm-import", str(plain), "--json"])
    assert apm_imported.exit_code == 0, apm_imported.output
    assert json.loads(apm_imported.output)["imported"] is False

    exported = runner.invoke(
        cli.app, ["plugin", "export", "demo-plugin", str(tmp_path / "exported"), "--json"]
    )
    assert exported.exit_code == 0, exported.output
    assert json.loads(exported.output)["ok"] is True
    apm_exported = runner.invoke(
        cli.app, ["plugin", "apm-export", "demo-plugin", str(tmp_path / "bundle"), "--json"]
    )
    assert apm_exported.exit_code == 0, apm_exported.output
    assert json.loads(apm_exported.output)["ok"] is True
    assert (tmp_path / "bundle" / "apm.lock.yaml").is_file()

    removed = runner.invoke(cli.app, ["plugin", "remove", "demo-plugin", "--json"])
    assert removed.exit_code == 0, removed.output
    assert json.loads(removed.output)["ok"] is True
