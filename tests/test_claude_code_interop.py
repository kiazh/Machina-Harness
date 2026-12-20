"""Claude Code interop: detection, auth status, delegation, isolation, no auth-file touch."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina import interop
from machina.core import harness_inventory
from machina.gateway.features import interop as interop_feature


@pytest.fixture(autouse=True)
def _isolated_interop(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home" / ".machina"))
    monkeypatch.setenv(interop.STATE_ENV_OVERRIDE, str(tmp_path / "interop.json"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / "home").mkdir(parents=True, exist_ok=True)
    interop.clear_detection_cache()
    yield
    interop.clear_detection_cache()


def _result(
    proc_output: str = "",
    proc_stderr: str = "",
    returncode: int | None = 0,
    timed_out: bool = False,
):
    return interop._ProcessResult(returncode, proc_output, proc_stderr, timed_out, False)


def test_claude_registration_argv_scopes_and_config_files(tmp_path: Path, monkeypatch) -> None:
    spec = interop.resolve_platform("claude")
    assert spec.label == "Claude Code"
    assert spec.supports_scopes == ("project", "global")
    project = interop.add_argv(spec, "claude", "project")
    assert project[:5] == ["claude", "mcp", "add", "--scope", "project"]
    assert project[5] == "machina" and project[6] == "--"
    assert project[7:9] == [interop.sys.executable, "-m"]
    assert project[-1] == "machina.mcp_server"
    user = interop.add_argv(spec, "claude", "global")
    assert user[3:5] == ["--scope", "user"]
    assert interop.remove_argv(spec, "claude") == ["claude", "mcp", "remove", "machina"]

    config_dir = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    files = interop._config_files(spec)
    assert files["project"] == interop._repo_root() / ".mcp.json"
    assert files["global"] == config_dir / ".claude.json"
    # No auth files are ever part of config-file evidence.
    assert all("credential" not in str(path) and "auth" not in path.name for path in files.values())


def test_claude_missing_installed_running_registered_and_auth_required(
    monkeypatch, tmp_path: Path
) -> None:
    spec = interop.PLATFORMS["claude"]
    # Missing binary: no probes or spawns.
    monkeypatch.setattr(interop, "_which", lambda _spec: None)
    monkeypatch.setattr(
        interop, "_run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not spawn"))
    )
    missing = interop.detect_platform(spec, state={}, process_lines=[])
    assert missing.installed is False and missing.running is False
    assert missing.authenticated is None and missing.auth_required is None
    assert any("not installed" in note for note in missing.notes)

    # Installed, running, registered via project .mcp.json, logged in via CLI status.
    home = tmp_path / "home"
    (home / "repo-placeholder").mkdir(exist_ok=True)
    project_file = tmp_path / "project.json"
    monkeypatch.setattr(
        interop,
        "_config_files",
        lambda _spec: {"project": project_file, "global": home / ".claude.json"},
    )
    project_file.write_text(
        json.dumps({"mcpServers": {"machina": {"type": "stdio"}}}), encoding="utf-8"
    )
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/claude/bin/claude")
    seen: list[tuple[list[str], dict]] = []

    def fake_run(argv, **kwargs):
        seen.append((list(argv), kwargs))
        if argv[1:3] == ["--version"]:
            return _result("2.1.353 (Claude Code)\n")
        if argv[1:4] == ["mcp", "list"]:
            return _result("machina: python -m machina.mcp_server - ✔ Connected\n")
        if argv[1:4] == ["auth", "status"]:
            return _result(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
        return _result("")

    monkeypatch.setattr(interop, "_run", fake_run)
    project_file.unlink()  # exercise detection via list output too
    result = interop.detect_platform(
        spec,
        state={},
        process_lines=["123 /opt/claude/bin/claude --model sonnet"],
    )
    assert result.installed and result.running and result.registered
    assert result.version == "2.1.353 (Claude Code)"
    assert result.registered_detail.startswith("listed (connected")
    assert result.authenticated is True
    assert result.auth_method == "claude.ai"
    assert result.auth_required is False
    assert [item[0][1:] for item in seen] == [
        ["--version"],
        ["mcp", "list"],
        ["auth", "status"],
    ]

    # Auth required: CLI says loggedIn false and MCP list reports needs auth.
    project_file.unlink(missing_ok=True)

    def auth_required_run(argv, **kwargs):
        if argv[1:3] == ["--version"]:
            return _result("2.1.353")
        if argv[1:4] == ["mcp", "list"]:
            return _result("machina: python -m machina.mcp_server - ! Needs authentication\n")
        if argv[1:4] == ["auth", "status"]:
            return _result(json.dumps({"loggedIn": False, "authMethod": "none"}), returncode=1)
        return _result("")

    monkeypatch.setattr(interop, "_run", auth_required_run)
    required = interop.detect_platform(spec, state={}, process_lines=[])
    assert required.registered is True  # listed even if unauthenticated
    assert required.authenticated is False
    assert required.auth_required is True
    assert any("authentication required" in note for note in required.notes)
    assert any("MCP server needs authentication" in note for note in required.notes)


def test_claude_auth_error_and_timeout_isolated_without_crashing(monkeypatch) -> None:
    spec = interop.PLATFORMS["claude"]
    monkeypatch.setattr(interop, "_which", lambda _spec: "claude")
    monkeypatch.setattr(
        interop,
        "_config_files",
        lambda _spec: {
            "project": Path("/nonexistent/.mcp.json"),
            "global": Path("/nonexistent/.claude.json"),
        },
    )

    def timeout_run(argv, **kwargs):
        if argv[1:3] == ["--version"]:
            return _result("2.1.353")
        if argv[1:4] == ["mcp", "list"]:
            return _result("", "list command timed out", returncode=None, timed_out=True)
        if argv[1:4] == ["auth", "status"]:
            return _result("", "", returncode=None, timed_out=True)
        return _result("")

    monkeypatch.setattr(interop, "_run", timeout_run)
    timed = interop.detect_platform(spec, state={}, process_lines=[])
    assert timed.installed and not timed.registered
    assert timed.authenticated is None and timed.auth_method is None
    assert any("auth probe timed out" in note for note in timed.notes)
    assert "timed out" in timed.registered_detail

    def failing_run(argv, **kwargs):
        if argv[1:3] == ["--version"]:
            return _result("2.1.353")
        if argv[1:4] == ["mcp", "list"]:
            return _result("machina: y - ✘ Failed to connect\n")
        if argv[1:4] == ["auth", "status"]:
            return _result("", "permission denied reading config", returncode=2)
        return _result("")

    monkeypatch.setattr(interop, "_run", failing_run)
    failed = interop.detect_platform(spec, state={}, process_lines=[])
    assert failed.registered is True and failed.registered_detail.startswith("listed (failed")
    assert any("auth probe failed" in note for note in failed.notes)
    assert any("failed to connect" in note for note in failed.notes)

    # `claude auth status` exit 1 with no parseable JSON still means logged out.
    def exit_one_run(argv, **kwargs):
        if argv[1:3] == ["--version"]:
            return _result("2.1.353")
        if argv[1:4] == ["mcp", "list"]:
            return _result("machina: y - ✔ Connected\n")
        if argv[1:4] == ["auth", "status"]:
            return _result("", "", returncode=1)
        return _result("")

    monkeypatch.setattr(interop, "_run", exit_one_run)
    logged_out = interop.detect_platform(spec, state={}, process_lines=[])
    assert logged_out.authenticated is False
    assert logged_out.auth_required is True


def test_claude_never_reads_or_mutates_auth_files(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    auth_dir = home / ".claude"
    auth_dir.mkdir(parents=True)
    sentinels = {
        auth_dir / ".credentials.json": '{"claudeAiOauth": {"accessToken": "sentinel-auth"}}',
        auth_dir / "auth.json": '{"token": "sentinel-secret"}',
        auth_dir / "settings.json": '{"apiKey": "sentinel-key"}',
    }
    for path, text in sentinels.items():
        path.write_text(text, encoding="utf-8")
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sentinels}

    monkeypatch.setattr(interop, "_which", lambda _spec: "claude")
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if argv[1:3] == ["--version"]:
            return _result("2.1.353")
        if argv[1:4] == ["mcp", "list"]:
            return _result("machina: python -m machina.mcp_server - ✔ Connected\n")
        if argv[1:4] == ["auth", "status"]:
            return _result(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
        return _result("")

    monkeypatch.setattr(interop, "_run", fake_run)
    monkeypatch.setattr(interop, "_process_lines", lambda: [])
    monkeypatch.setattr(interop, "_file_scopes", lambda _spec: [])
    results = interop.detect(platforms=["claude"])
    assert results["claude"].authenticated is True
    assert all(
        not any(part in arg for part in ("credentials", "auth.json", "settings.json"))
        for argv in calls
        for arg in argv
    )
    summary = interop.state_summary()
    assert summary["platforms"]["claude"]["installed"] is True
    # Dry-run enable/disable must not spawn or write any auth file.
    dry = interop.enable("claude", scope="project", dry_run=True)
    assert dry.ok and dry.changed is False
    assert dry.argv and dry.argv[0][1:5] == ["mcp", "add", "--scope", "project"]
    assert len(calls) == 3
    after = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sentinels}
    assert after == before
    assert "sentinel-auth" not in json.dumps(results["claude"].__dict__, default=str)


def test_claude_inventory_profile_reports_auth_state(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MACHINA_HARNESS_FEATURES_FILE", str(tmp_path / "features.json"))
    detected = SimpleNamespace(
        platform="claude",
        label="Claude Code",
        installed=True,
        binary="claude",
        version="2.1.353",
        running=False,
        registered=True,
        notes=[],
    )
    monkeypatch.setattr(
        harness_inventory.interop, "detect", lambda platforms=None: {"claude": detected}
    )

    def fake_probe(binary, args, *, timeout=10.0):
        if args == ("mcp", "list"):
            return SimpleNamespace(returncode=0, output="machina: y - ! Needs authentication\n")
        if args == ("plugin", "list"):
            return SimpleNamespace(returncode=0, output="plugin-a\n")
        if args == ("auth", "status"):
            return SimpleNamespace(
                returncode=1,
                output=json.dumps({"loggedIn": False, "authMethod": "none"}),
            )
        return SimpleNamespace(returncode=0, output="")

    monkeypatch.setattr(harness_inventory, "_probe", fake_probe)
    payload = harness_inventory.discover(platforms=("claude",), use_parallel=False)
    profile = payload["claude"]
    assert profile["installed"] is True
    assert profile["authenticated"] is False
    assert profile["auth_method"] == "none"
    assert any("authentication required" in note.lower() for note in profile["notes"])
    assert any("needs authentication" in note.lower() for note in profile["notes"])
    cached = harness_inventory.cached()
    assert cached["profiles"]["claude"]["authenticated"] is False
    assert "sentinel" not in (tmp_path / "features.json").read_text(encoding="utf-8").lower()


def test_claude_headless_run_literal_prompt_json_output_model_and_failures(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/claude/bin/claude")
    seen: list[dict] = []
    session_ids: list[str] = []

    def fake_run(argv, **kwargs):
        seen.append({"argv": list(argv), "kwargs": kwargs})
        return _result(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": "done by claude",
                    "session_id": "claude-sess-1",
                }
            )
        )

    monkeypatch.setattr(interop, "_run", fake_run)
    result = interop.run_task(
        "claude",
        "-starts-with-dash; echo nope",
        timeout=30.0,
        cwd=tmp_path,
        on_session_id=session_ids.append,
    )
    assert result.ok is True
    assert result.stdout == "done by claude"
    assert session_ids == ["claude-sess-1"]
    argv = seen[0]["argv"]
    assert argv[:2] == ["/opt/claude/bin/claude", "-p"]
    assert "--output-format" in argv and "json" in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--") + 1] == "-starts-with-dash; echo nope"
    assert seen[0]["kwargs"].get("stdin_text") is None
    assert seen[0]["kwargs"]["cwd"] == tmp_path
    assert "claude" in interop.supported_runs()

    # Model override inserts --model before the option terminator.
    monkeypatch.setenv("MACHINA_HARNESS_MODEL_CLAUDE", "sonnet")
    seen.clear()
    result_model = interop.run_task("claude", "hello", timeout=30.0)
    assert result_model.ok
    model_argv = seen[0]["argv"]
    assert model_argv[model_argv.index("--model") + 1] == "sonnet"
    assert model_argv.index("--model") < model_argv.index("--")

    # Auth-required / is_error JSON is a failure with an explicit hint.
    monkeypatch.delenv("MACHINA_HARNESS_MODEL_CLAUDE", raising=False)
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *a, **k: _result(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": True,
                    "result": "Please log in with /login",
                }
            )
        ),
    )
    auth_failed = interop.run_task("claude", "hello", timeout=30.0)
    assert auth_failed.ok is False
    assert "authentication required" in auth_failed.stderr.lower()
    assert auth_failed.stdout == ""

    # Nonzero CLI error keeps diagnostic text bounded and not ok.
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *a, **k: _result("", "Error: invalid flag --bad", returncode=2),
    )
    errored = interop.run_task("claude", "hello", timeout=30.0)
    assert errored.ok is False and "invalid flag" in errored.stderr

    # Timeout note and killed process.
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *a, **k: _result("", "", returncode=None, timed_out=True),
    )
    timed = interop.run_task("claude", "hello", timeout=1.0)
    assert timed.ok is False and "timed out" in timed.stderr

    # Missing binary.
    monkeypatch.setattr(interop, "_which", lambda _spec: None)
    missing = interop.run_task("claude", "hello", timeout=1.0)
    assert missing.ok is False
    assert "not installed" in missing.stderr


@pytest.mark.asyncio
async def test_claude_delegate_team_job_and_gateway_status_paths(
    monkeypatch, tmp_path: Path
) -> None:
    from machina.core import meta_harness
    from machina.core.harness_team import run_team
    from machina.tools import meta_harness as meta_tool

    # Approval-gated tool schema accepts claude; delegate path calls bounded run_task.
    from machina.tools.base import registry

    tool = registry.get_tool("harness_delegate")
    assert tool.effects == ("exec", "delegate")
    assert "claude" in json.dumps(tool.parameters)
    seen: dict = {}

    def fake_run(platform, task, *, timeout, cwd=None, cancel_event=None):
        seen.update(platform=platform, task=task, timeout=timeout, cwd=cwd)
        return interop.RunResult(
            platform=platform,
            command=["claude", "-p"],
            exit_code=0,
            stdout="ok",
            stderr="",
            ok=True,
        )

    monkeypatch.setattr("machina.tools.meta_harness.interop.run_task", fake_run)
    monkeypatch.setattr(
        "machina.tools.meta_harness.active_workspace_service",
        lambda: SimpleNamespace(identity=SimpleNamespace(resolved_root=str(tmp_path))),
    )
    payload = json.loads(
        await meta_tool.harness_delegate(
            "Fix the bug", platform="claude", timeout=30, background=False
        )
    )
    assert payload["ok"] is True and seen["platform"] == "claude" and seen["task"] == "Fix the bug"

    # Team path can include Claude Code when available and routed.
    monkeypatch.setattr(
        meta_harness,
        "_platform_availability",
        lambda refresh=False: {
            key: {
                "installed": key == "claude",
                "registered": True,
                "run_supported": key == "claude",
            }
            for key in ("opencode", "codex", "hermes", "claude")
        },
    )
    meta_harness.clear_availability_cache()
    cards = {card.name: card for card in meta_harness.harness_cards()}
    assert "claude" in cards and cards["claude"].installed is True
    route = meta_harness.route_prompt("Use Claude Code to refactor the module and add tests")
    assert route.primary == "claude"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "machina.interop.run_task",
            lambda platform, task, **kw: fake_run(platform, task, timeout=kw.get("timeout", 30)),
        )
        team = await run_team("Use Claude Code to refactor auth and add tests")
    assert any(member.platform == "claude" for member in team.results)

    # Gateway interop status/list keep additive auth fields only when present.
    row = interop.DetectResult(
        platform="claude",
        label="Claude Code",
        installed=True,
        binary="/opt/claude/bin/claude",
        version="2.1.353",
        running=False,
        registered=False,
        registered_detail="not listed",
        scopes=[],
        enabled=None,
        state_scope=None,
        notes=["authentication required (not logged in)"],
        authenticated=False,
        auth_method="none",
        auth_required=True,
    )
    monkeypatch.setattr(interop_feature, "detect", lambda: {"claude": row})
    monkeypatch.setattr(
        interop_feature,
        "detect_cached",
        lambda **kw: ({"claude": row}, {"cached": True, "checked_at": None, "refreshing": False}),
    )
    monkeypatch.setattr(interop_feature, "supported_runs", lambda: interop.supported_runs())
    monkeypatch.setattr(interop_feature, "state_path", lambda: tmp_path / "interop.json")
    listed = await interop_feature.interop_list(object(), {})
    status = await interop_feature.interop_status(object(), {})
    claude_row = next(item for item in listed["harnesses"] if item["key"] == "claude")
    assert claude_row["authenticated"] is False
    assert claude_row["authMethod"] == "none"
    assert claude_row["authRequired"] is True
    assert claude_row["runSupported"] is True
    status_row = next(item for item in status["platforms"] if item["platform"] == "claude")
    assert status_row["authenticated"] is False and status_row["authRequired"] is True
