"""The normal Setup path installs and verifies the Maki desktop app."""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from typer.testing import CliRunner

from machina.resident import setup as desktop


def _ok(*args, **kwargs):
    return subprocess.CompletedProcess(args if args else [""], 0, "", "")


def _maki_source(tmp_path: Path) -> Path:
    source = tmp_path / "maki"
    native = source / "native" / "macos"
    native.mkdir(parents=True)
    (native / "MakiInput.swift").write_text("// input", encoding="utf-8")
    (native / "MakiVoice.swift").write_text("// voice", encoding="utf-8")
    (source / "assets").mkdir()
    (source / "assets" / "trayTemplate.png").write_bytes(b"png")
    (source / "Cargo.toml").write_text('[package]\nname = "maki"\n', encoding="utf-8")
    binary = tmp_path / "maki-bin"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    return source


@pytest.fixture
def installation(tmp_path, monkeypatch):
    source = _maki_source(tmp_path)
    binary = tmp_path / "maki-bin"
    home = tmp_path / "machina home"
    target = tmp_path / "Applications" / desktop.APP_NAME
    env_file = tmp_path / ".env"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(home / "notch.token"))
    monkeypatch.setattr(desktop, "supported", lambda: True)
    monkeypatch.setattr(desktop, "_command", _ok)
    monkeypatch.setattr(desktop, "_ensure_gateway", Mock())
    monkeypatch.setattr(desktop, "_retire_legacy", Mock())
    monkeypatch.setattr(desktop, "_maki_binary", Mock(return_value=binary))
    opened = []
    monkeypatch.setattr(desktop, "_open", lambda app: opened.append(app))
    return source, home, target, env_file, opened


def test_setup_installs_maki_app_once_and_reuses_it(installation):
    source, _home, target, env_file, opened = installation
    app = desktop.setup_desktop(env_file, allow_consent=False, source=source, destination=target)
    assert app == target
    assert (target / desktop.EXECUTABLE).is_file()
    assert (target / "Contents" / "Resources" / "native" / "macos" / "MakiInput.swift").is_file()
    info = plistlib.loads((target / desktop.PLIST).read_bytes())
    assert info["CFBundleIdentifier"] == desktop.APP_ID
    assert info["CFBundleExecutable"] == "maki"
    assert opened == [target]
    # Same-version complete app is reused without re-composing.
    (target / desktop.EXECUTABLE).write_text("kept", encoding="utf-8")
    desktop.setup_desktop(env_file, allow_consent=False, source=source, destination=target)
    assert (target / desktop.EXECUTABLE).read_text(encoding="utf-8") == "kept"
    assert opened == [target, target]

    # When Maki sources are newer than the installed binary, Setup rebuilds & replaces it.
    import os

    newer = (target / desktop.EXECUTABLE).stat().st_mtime + 10
    renderer = source / "renderer"
    renderer.mkdir(exist_ok=True)
    js = renderer / "presence.js"
    js.write_text("// updated", encoding="utf-8")
    os.utime(js, (newer, newer))
    desktop.setup_desktop(env_file, allow_consent=False, source=source, destination=target)
    assert (target / desktop.EXECUTABLE).read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert opened == [target, target, target]


def test_setup_restores_previous_bundle_if_new_app_does_not_launch(tmp_path, monkeypatch):
    source = _maki_source(tmp_path)
    binary = tmp_path / "maki-bin"
    target = tmp_path / "Applications" / desktop.APP_NAME
    (target / "Contents" / "MacOS").mkdir(parents=True)
    (target / desktop.EXECUTABLE).write_text("previous release", encoding="utf-8")
    monkeypatch.setattr(desktop, "_command", _ok)
    monkeypatch.setattr(
        desktop,
        "shutil",
        Mock(
            which=Mock(return_value=None),
            copy2=__import__("shutil").copy2,
            copytree=__import__("shutil").copytree,
            rmtree=__import__("shutil").rmtree,
        ),
    )
    monkeypatch.setattr(desktop, "_maki_binary", Mock(return_value=binary))
    monkeypatch.setattr(
        desktop,
        "_compose_bundle",
        lambda maki, bin, app: (
            (app / "Contents" / "MacOS").mkdir(parents=True)
            or (app / desktop.EXECUTABLE).write_text("new release", encoding="utf-8")
        ),
    )

    def fail_open(app):
        raise desktop.DesktopSetupError("new app did not stay running")

    monkeypatch.setattr(desktop, "_open", fail_open)
    with pytest.raises(desktop.DesktopSetupError, match="did not stay running"):
        desktop._install_candidate(source, target, allow_consent=False)
    assert (target / desktop.EXECUTABLE).read_text(encoding="utf-8") == "previous release"


def test_maki_binary_reuses_fresh_prebuilt_binary(tmp_path, monkeypatch):
    source = _maki_source(tmp_path)
    release = source / "target" / "release"
    release.mkdir(parents=True)
    binary = release / "maki"
    binary.write_text("binary", encoding="utf-8")
    assert desktop._maki_binary(source, allow_consent=False) == binary


def test_maki_binary_requires_cargo_when_not_prebuilt(tmp_path, monkeypatch):
    source = _maki_source(tmp_path)
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    with pytest.raises(desktop.DesktopSetupError, match="Rust"):
        desktop._maki_binary(source, allow_consent=False)


def test_readiness_requires_the_authenticated_resident_status(monkeypatch):
    real_client = httpx.Client

    def router(request):
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "ready"})
        if request.headers.get("X-Machina-Notch") == "local-fixture-token":
            return httpx.Response(200, json={"result": {"sessionId": "fixture-resident"}})
        return httpx.Response(401)

    def client(**options):
        assert options["base_url"] == "http://127.0.0.1:8000"
        assert not options["trust_env"] and not options["follow_redirects"]
        return real_client(**options, transport=httpx.MockTransport(router))

    monkeypatch.setattr(httpx, "Client", client)
    assert desktop._gateway_ready("local-fixture-token")
    assert not desktop._gateway_ready("wrong-fixture-token")


@pytest.mark.parametrize("verified", [True, False])
def test_cli_setup_reports_native_readiness_only_after_verification(
    tmp_path, monkeypatch, verified
):
    from machina.cli import app, maintenance

    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://localhost:5432/machina\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.setattr(maintenance, "init", Mock())
    monkeypatch.setattr(desktop, "supported", lambda: True)
    native = Mock(
        return_value=tmp_path / "Applications" / desktop.APP_NAME,
        side_effect=None if verified else desktop.DesktopSetupError("Native health check failed"),
    )
    monkeypatch.setattr(desktop, "setup_desktop", native)
    result = CliRunner().invoke(app, ["setup", "--non-interactive", "--interop", "none"])
    native.assert_called_once_with(env_file, allow_consent=False)
    assert (result.exit_code == 0) is verified, result.output
    assert ("Maki is running and connected" in result.output) is verified
    assert ("Native health check failed" in result.output) is not verified


@pytest.mark.parametrize(("schema_ready", "called"), [("1", True), ("", False)])
def test_cli_setup_skip_init_runs_desktop_only_when_schema_ready(
    tmp_path, monkeypatch, schema_ready, called
):
    from machina.cli import app

    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://localhost:5432/machina\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    if schema_ready:
        monkeypatch.setenv("MACHINA_SCHEMA_READY", schema_ready)
    else:
        monkeypatch.delenv("MACHINA_SCHEMA_READY", raising=False)
    monkeypatch.setattr(desktop, "supported", lambda: True)
    native = Mock(return_value=tmp_path / "Applications" / desktop.APP_NAME)
    monkeypatch.setattr(desktop, "setup_desktop", native)
    result = CliRunner().invoke(
        app, ["setup", "--non-interactive", "--skip-init", "--interop", "none"]
    )
    assert result.exit_code == 0, result.output
    assert native.called is called
