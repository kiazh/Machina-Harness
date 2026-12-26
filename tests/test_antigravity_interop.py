"""Antigravity (Google Antigravity CLI, ``agy``) interop: detection, MCP
registration/removal, fleet rows, ACP discovery, and headless-run boundary."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina import acp_client, interop
from machina.core import harness_inventory, meta_harness
from machina.gateway.features import control_plane
from machina.gateway.features import interop as interop_feature


@pytest.fixture(autouse=True)
def _isolated_interop(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MACHINA_HOME", str(home / ".machina"))
    monkeypatch.setenv(interop.STATE_ENV_OVERRIDE, str(tmp_path / "interop.json"))
    monkeypatch.setenv("MACHINA_HARNESS_FEATURES_FILE", str(tmp_path / "features.json"))
    interop.clear_detection_cache()
    meta_harness.clear_availability_cache()
    yield
    interop.clear_detection_cache()
    meta_harness.clear_availability_cache()


def _result(
    proc_output: str = "",
    proc_stderr: str = "",
    returncode: int | None = 0,
    timed_out: bool = False,
):
    return interop._ProcessResult(returncode, proc_output, proc_stderr, timed_out, False)


def _config_path(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"


def _write_machina_config(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "machina": {
                        "command": interop.sys.executable,
                        "args": ["-m", "machina.mcp_server"],
                        "disabled": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def test_antigravity_spec_argv_scopes_and_config(tmp_path: Path) -> None:
    spec = interop.resolve_platform("antigravity")
    assert spec.label == "Antigravity"
    assert spec.binaries == ("agy",)
    assert spec.version_args == ("--version",)
    assert spec.list_args == ("mcp", "list")
    assert spec.supports_scopes == ("global",)
    assert spec.auth_args == ()
    config = _config_path(tmp_path)
    assert interop._config_files(spec) == {"global": config}

    argv = interop.add_argv(spec, "/opt/agy/bin/agy", "global")
    assert argv[:4] == ["/opt/agy/bin/agy", "mcp", "add", "machina"]
    assert argv[4:6] == [interop.sys.executable, "-m"]
    assert argv[-1] == "machina.mcp_server"
    assert interop.remove_argv(spec, "agy") == ["agy", "mcp", "remove", "machina"]

    # Only global registration exists; project clamps to global with a note.
    scope, notes = interop._effective_scope(spec, "project")
    assert scope == "global" and notes and "user-level only" in notes[0]


def test_antigravity_config_file_evidence(tmp_path: Path) -> None:
    spec = interop.PLATFORMS["antigravity"]
    config = _config_path(tmp_path)
    assert interop._registered_in_file(spec, config) is False
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{not json", encoding="utf-8")
    assert interop._registered_in_file(spec, config) is False
    config.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    assert interop._registered_in_file(spec, config) is False
    _write_machina_config(config)
    assert interop._registered_in_file(spec, config) is True
    assert interop._file_scopes(spec) == ["global"]


def test_antigravity_list_parsing_matches_cli_output() -> None:
    table = (
        "NAME     TYPE   STATUS   COMMAND/URL\n"
        "machina  stdio  enabled  /usr/bin/python3 -m machina.mcp_server\n"
    )
    assert interop._parse_listing(interop.PLATFORMS["antigravity"], table) == [
        ("machina", "enabled")
    ]
    assert (
        interop._parse_listing(interop.PLATFORMS["antigravity"], "No MCP servers configured.") == []
    )


def test_antigravity_missing_binary_and_live_detection(monkeypatch, tmp_path: Path) -> None:
    spec = interop.PLATFORMS["antigravity"]
    monkeypatch.setattr(interop, "_which", lambda _spec: None)
    monkeypatch.setattr(
        interop, "_run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not spawn"))
    )
    missing = interop.detect_platform(spec, state={}, process_lines=[])
    assert missing.installed is False and missing.running is False and missing.registered is False
    assert any("not installed" in note for note in missing.notes)

    monkeypatch.setattr(interop, "_which", lambda _spec: "/Users/x/.local/bin/agy")
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        if argv[1:] == ["--version"]:
            return _result("1.5.25\n")
        if argv[1:] == ["mcp", "list"]:
            return _result(
                "NAME     TYPE   STATUS   COMMAND/URL\n"
                "machina  stdio  enabled  /usr/bin/python3 -m machina.mcp_server\n"
            )
        return _result("")

    monkeypatch.setattr(interop, "_run", fake_run)
    detected = interop.detect_platform(
        spec,
        state={},
        process_lines=["999 /Users/x/.local/bin/agy chat", "888 notagy worker"],
    )
    assert detected.installed and detected.running and detected.registered
    assert detected.version == "1.5.25"
    assert detected.registered_detail.startswith("listed (enabled")
    assert [item[1:] for item in seen] == [["--version"], ["mcp", "list"]]


def test_antigravity_detects_registration_from_config_when_list_empty(
    monkeypatch, tmp_path: Path
) -> None:
    spec = interop.PLATFORMS["antigravity"]
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/agy")
    monkeypatch.setattr(
        interop,
        "_run",
        lambda argv, **kwargs: (
            _result("1.5.25")
            if argv[1:] == ["--version"]
            else _result("No MCP servers configured.\n")
        ),
    )
    _write_machina_config(_config_path(tmp_path))
    detected = interop.detect_platform(spec, state={}, process_lines=[])
    assert detected.installed and detected.registered and not detected.running
    assert detected.scopes == ["global"]
    assert any("config entry in global scope" in note for note in detected.notes)


class _FakeAgy:
    """Simulated ``agy mcp add|remove|list`` backed by the temp HOME config."""

    def __init__(self, config: Path):
        self.config = config
        self.calls: list[list[str]] = []
        self.adds = 0
        self.fail_add = False

    def read(self) -> dict:
        try:
            return json.loads(self.config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"mcpServers": {}}

    def write(self, servers: dict) -> None:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        args = list(argv[1:])
        if args == ["--version"]:
            return _result("1.5.25\n")
        if args == ["mcp", "list"]:
            servers = self.read().get("mcpServers") or {}
            if not servers:
                return _result("No MCP servers configured.\n")
            lines = ["NAME     TYPE   STATUS   COMMAND/URL"]
            for name, entry in servers.items():
                status = "disabled" if entry.get("disabled") else "enabled"
                command = " ".join([entry.get("command", ""), *entry.get("args", [])]).strip()
                lines.append(f"{name}  stdio  {status}  {command}")
            return _result("\n".join(lines) + "\n")
        if args[:2] == ["mcp", "add"]:
            self.adds += 1
            if self.fail_add:
                return _result("", "Error: could not write config", returncode=1)
            name, command, *rest = args[2:]
            servers = dict(self.read().get("mcpServers") or {})
            servers[name] = {"command": command, "args": rest, "disabled": False}
            self.write(servers)
            return _result(f'Added MCP server "{name}" (stdio)\n')
        if args[:2] == ["mcp", "remove"]:
            name = args[2]
            servers = dict(self.read().get("mcpServers") or {})
            if name not in servers:
                return _result('Error: MCP server "machina" not found\n', returncode=1)
            servers.pop(name)
            self.write(servers)
            return _result(f'Removed MCP server "{name}"\n')
        return _result("")


def test_antigravity_enable_is_idempotent_persists_state_and_disable_removes(
    monkeypatch, tmp_path: Path
) -> None:
    fake = _FakeAgy(_config_path(tmp_path))
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/agy")
    monkeypatch.setattr(interop, "_run", fake.run)

    dry = interop.enable("antigravity", scope="project", dry_run=True)
    assert dry.ok and dry.changed is False and dry.argv is not None
    assert dry.argv and dry.argv[0][:4] == ["/opt/agy", "mcp", "add", "machina"]
    assert any("user-level only" in step for step in dry.steps)
    assert fake.calls == [] and not fake.config.exists()

    enabled = interop.enable("antigravity", scope="project")
    assert enabled.ok and enabled.changed is True
    assert "global scope" in enabled.message
    assert enabled.verify.get("ok") is True
    assert any("user-level only" in step for step in enabled.steps)
    stored = json.loads(fake.config.read_text(encoding="utf-8"))["mcpServers"]["machina"]
    assert stored["command"] == interop.sys.executable
    assert stored["args"] == ["-m", "machina.mcp_server"]
    assert fake.adds == 1

    again = interop.enable("antigravity", scope="global")
    assert again.ok and again.changed is False
    assert "already registered" in again.message
    assert fake.adds == 1

    summary = interop.state_summary()["platforms"]["antigravity"]
    assert summary == {
        "label": "Antigravity",
        "installed": True,
        "enabled": True,
        "scope": "global",
        "registered": True,
    }

    removed = interop.disable("antigravity")
    assert removed.ok and removed.changed is True
    assert "machina" not in (json.loads(fake.config.read_text(encoding="utf-8"))["mcpServers"])
    assert interop.state_summary()["platforms"]["antigravity"]["enabled"] is False
    absent = interop.disable("antigravity")
    assert absent.ok and absent.changed is False


def test_antigravity_enable_reports_unverified_registration(monkeypatch, tmp_path: Path) -> None:
    fake = _FakeAgy(_config_path(tmp_path))
    fake.fail_add = True
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/agy")
    monkeypatch.setattr(interop, "_run", fake.run)
    failed = interop.enable("antigravity")
    assert failed.ok is False and failed.changed is True
    assert "did not verify" in failed.message
    assert interop.state_summary()["platforms"]["antigravity"]["registered"] is False


def test_antigravity_fleet_row_meta_card_and_acp_discovery(monkeypatch, tmp_path: Path) -> None:
    row = interop.DetectResult(
        platform="antigravity",
        label="Antigravity",
        installed=True,
        binary="/opt/agy",
        version="1.5.25",
        running=False,
        registered=True,
        registered_detail="listed (enabled)",
        scopes=["global"],
        enabled=True,
        state_scope="global",
        notes=[],
    )
    monkeypatch.setattr(
        interop,
        "detect_cached",
        lambda **_kwargs: ({"antigravity": row}, {"cached": True, "checked_at": None}),
    )
    monkeypatch.setattr(interop, "supported_runs", lambda: {"opencode": "opencode run"})

    import asyncio

    fleet_rows = asyncio.run(control_plane._interop_harness_rows())
    fleet_row = next(item for item in fleet_rows if item["key"] == "antigravity")
    assert fleet_row["installed"] is True and fleet_row["registered"] is True
    assert fleet_row["scope"] == "global"
    assert fleet_row["runSupported"] is False and fleet_row["runHint"] is None

    # Meta-harness card is present, installed/registered, but never runnable.
    monkeypatch.setattr(
        meta_harness,
        "_platform_availability",
        lambda refresh=False: {
            key: {
                "installed": key == "antigravity",
                "registered": True if key == "antigravity" else None,
                "run_supported": False,
            }
            for key in meta_harness._EXTERNAL_KEYS
        },
    )
    cards = {card.name: card for card in meta_harness.harness_cards(refresh=True)}
    card = cards["antigravity"]
    assert card.label == "Antigravity" and card.installed is True
    assert card.registered is True and card.run_supported is False and card.available is False
    route = meta_harness.route_prompt("Use Antigravity to refactor this module")
    assert (
        "antigravity" in {candidate.name for candidate in route.candidates}
        or route.primary == "machina"
    )
    assert route.primary == "machina"  # no headless run adapter, so never delegated

    # ACP discovery knows `agy acp` under the shared key/vendor.
    agents = acp_client.discover_acp_agents(configured=[], which=lambda name: f"/bin/{name}")
    agent = next(item for item in agents if item["name"] == "antigravity")
    assert agent["command"] == ["agy", "acp"] and agent["vendor"] == "google"
    assert agent["found"] is True and agent["configured"] is False
    spec = acp_client.resolve_agent_spec("Antigravity")
    assert spec.name == "antigravity" and spec.command == ("agy", "acp")


def test_antigravity_inventory_probes_mcp_servers(monkeypatch, tmp_path: Path) -> None:
    detected = SimpleNamespace(
        platform="antigravity",
        label="Antigravity",
        installed=True,
        binary="/opt/agy",
        version="1.5.25",
        running=False,
        registered=True,
        notes=[],
    )
    monkeypatch.setattr(
        harness_inventory.interop, "detect", lambda platforms=None: {"antigravity": detected}
    )
    seen: list[tuple[str, ...]] = []

    def fake_probe(binary, args, *, timeout=10.0):
        seen.append(tuple(args))
        return SimpleNamespace(
            returncode=0,
            output=(
                "NAME     TYPE   STATUS   COMMAND/URL\n"
                "machina  stdio  enabled  /usr/bin/python3 -m machina.mcp_server\n"
            ),
        )

    monkeypatch.setattr(harness_inventory, "_probe", fake_probe)
    payload = harness_inventory.discover(platforms=("antigravity",), use_parallel=False)
    profile = payload["antigravity"]
    assert profile["label"] == "Antigravity" and profile["registered"] is True
    assert profile["mcp_servers"] == ["machina"]
    assert seen == [("mcp", "list")]


@pytest.mark.skipif(shutil.which("agy") is None, reason="Antigravity CLI (agy) not installed")
def test_antigravity_real_cli_enable_detect_disable_roundtrip(tmp_path: Path) -> None:
    # HOME and state are isolated by the autouse fixture; only a temp config
    # under HOME is ever written by the real `agy mcp` commands.
    detected = interop.detect(("antigravity",))["antigravity"]
    assert detected.installed is True and detected.version
    assert detected.registered is False
    enabled = interop.enable("antigravity", scope="global")
    assert enabled.ok is True and enabled.changed is True
    assert enabled.verify.get("ok") is True
    config = json.loads(_config_path(tmp_path).read_text(encoding="utf-8"))
    assert "machina" in config["mcpServers"]
    again = interop.enable("antigravity", scope="global")
    assert again.ok is True and again.changed is False
    live = interop.detect(("antigravity",))["antigravity"]
    assert live.registered is True and live.scopes == ["global"]
    removed = interop.disable("antigravity")
    assert removed.ok is True
    assert (
        "machina"
        not in (json.loads(_config_path(tmp_path).read_text(encoding="utf-8"))["mcpServers"])
    )
    assert interop.detect(("antigravity",))["antigravity"].registered is False


@pytest.mark.asyncio
async def test_antigravity_gateway_interop_list_marks_run_unsupported(monkeypatch) -> None:
    row = interop.DetectResult(
        platform="antigravity",
        label="Antigravity",
        installed=True,
        binary="/opt/agy",
        version="1.5.25",
        running=False,
        registered=True,
        registered_detail="listed (enabled)",
        scopes=["global"],
        enabled=True,
        state_scope="global",
        notes=[],
    )
    monkeypatch.setattr(interop_feature, "detect", lambda: {"antigravity": row})
    monkeypatch.setattr(interop_feature, "supported_runs", lambda: {})
    listed = await interop_feature.interop_list(object(), {})
    item = listed["harnesses"][0]
    assert item["key"] == "antigravity" and item["registered"] is True
    assert item["scope"] == "global" and item["runSupported"] is False and item["runHint"] is None
