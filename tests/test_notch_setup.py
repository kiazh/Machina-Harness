"""The normal Setup path installs and verifies the native companion."""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from typer.testing import CliRunner

from machina.resident import setup as desktop

STABLE_REQUIREMENT = (
    'designated => identifier "com.machina.notch" and certificate root = '
    'H"abcdef0123456789abcdef0123456789abcdef01"'
)


def _candidate(app: Path, content: str, **info) -> None:
    (app / desktop.EXECUTABLE).parent.mkdir(parents=True)
    (app / desktop.EXECUTABLE).write_text(content, encoding="utf-8")
    (app / desktop.PLIST).write_bytes(
        plistlib.dumps({"CFBundleIdentifier": desktop.APP_ID, **info})
    )


@pytest.fixture
def installation(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "notch"
    home = tmp_path / "machina home"
    target = tmp_path / "Applications" / desktop.APP_NAME
    env_file = tmp_path / ".env"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(home / "notch.token"))
    # These tests exercise the macOS provisioning state machine on every CI
    # host; the real host-OS gate is covered by the portability suite.
    monkeypatch.setattr(desktop, "supported", lambda: True)
    monkeypatch.setattr("machina.core.config.config.get", lambda _key: str(home))
    monkeypatch.setattr(desktop, "_wait_for_swift", Mock())
    monkeypatch.setattr(desktop, "_ensure_signing_identity", Mock(return_value="FIXTURE-IDENTITY"))
    monkeypatch.setattr(desktop, "_retire_source_build", Mock())
    return source, home, target, env_file


def test_setup_builds_once_and_reuses_installed_app(installation, monkeypatch):
    source, home, target, env_file = installation
    events = []
    running = False

    def build(args, *, cwd, env, stdout, stderr, check, timeout):
        assert args[0] == "/bin/bash"
        assert cwd.parent == target.parent
        assert (cwd / "Package.swift").is_file()
        assert env["MACHINA_NOTCH_SETUP_TOKEN"] == str(home / "notch.token")
        assert env["MACHINA_NOTCH_SETUP_ENV"] == str(env_file)
        assert env["MACHINA_NOTCH_SIGN_IDENTITY"] == "FIXTURE-IDENTITY"
        _candidate(
            cwd / "build" / desktop.APP_NAME,
            "new release",
            MachinaHome=env["MACHINA_NOTCH_SETUP_HOME"],
            MachinaEnvFile=env["MACHINA_NOTCH_SETUP_ENV"],
            MachinaTokenFile=env["MACHINA_NOTCH_SETUP_TOKEN"],
            MachinaLauncher=env["MACHINA_NOTCH_SETUP_LAUNCHER"],
        )
        events.append("compiled")
        return subprocess.CompletedProcess(args, 0)

    def command(*args, timeout=10):
        nonlocal running
        out = ""
        if args[0] == "/usr/bin/codesign":
            if "-dr" in args:
                out = STABLE_REQUIREMENT
            else:
                events.append("signed bundle verified")
        elif args[0] == "/usr/bin/open":
            assert args[-1] == str(target)
            events.append("opened")
            running = True
        elif args[0] == "/bin/ps" and running:
            out = str(target / desktop.EXECUTABLE) + "\n"
        return subprocess.CompletedProcess(args, 0, stdout=out)

    monkeypatch.setattr(
        desktop, "_ensure_gateway", lambda token: events.append("resident verified")
    )
    monkeypatch.setattr(desktop, "_command", command)
    monkeypatch.setattr(desktop.subprocess, "run", build)
    assert (
        desktop.setup_desktop(env_file, allow_consent=True, source=source, destination=target)
        == target
    )
    assert events == [
        "resident verified",
        "compiled",
        "signed bundle verified",
        "opened",
        "resident verified",
    ]
    assert (target / desktop.EXECUTABLE).read_text() == "new release"
    assert (target / desktop.PLIST).is_file()
    assert list((home / "logs").glob("notch-setup-*.log"))
    installed = (target / desktop.EXECUTABLE).stat().st_ino
    desktop.setup_desktop(env_file, allow_consent=False, source=source, destination=target)
    assert events.count("compiled") == 1
    assert events.count("opened") == 1
    assert (target / desktop.EXECUTABLE).stat().st_ino == installed
    desktop._ensure_signing_identity.assert_called_once_with(source)


def test_ad_hoc_install_is_rebuilt_with_a_certificate_requirement(installation, monkeypatch):
    source, home, target, env_file = installation
    from machina.resident.token import notch_token_path

    _candidate(
        target,
        "old ad hoc",
        MachinaHome=str(home),
        MachinaEnvFile=str(env_file),
        MachinaTokenFile=str(notch_token_path()),
        MachinaLauncher=str(Path(sys.executable).parent / "machina"),
    )
    events = []
    running = False

    def build(args, *, cwd, env, stdout, stderr, check, timeout):
        _candidate(
            cwd / "build" / desktop.APP_NAME,
            "new release",
            MachinaHome=env["MACHINA_NOTCH_SETUP_HOME"],
            MachinaEnvFile=env["MACHINA_NOTCH_SETUP_ENV"],
            MachinaTokenFile=env["MACHINA_NOTCH_SETUP_TOKEN"],
            MachinaLauncher=env["MACHINA_NOTCH_SETUP_LAUNCHER"],
        )
        events.append("compiled")
        return subprocess.CompletedProcess(args, 0)

    def command(*args, timeout=10):
        nonlocal running
        out = ""
        if args[0] == "/usr/bin/codesign" and "-dr" in args:
            ad_hoc = Path(args[-1]) == target and (
                (target / desktop.EXECUTABLE).read_text() == "old ad hoc"
            )
            out = (
                'designated => cdhash H"1111111111111111111111111111111111111111"'
                if ad_hoc
                else STABLE_REQUIREMENT
            )
        elif args[0] == "/usr/bin/open":
            events.append("opened")
            running = True
        elif args[0] == "/bin/ps" and running:
            out = str(target / desktop.EXECUTABLE) + "\n"
        return subprocess.CompletedProcess(args, 0, stdout=out)

    monkeypatch.setattr(desktop, "_ensure_gateway", Mock())
    monkeypatch.setattr(desktop, "_command", command)
    monkeypatch.setattr(desktop.subprocess, "run", build)
    desktop.setup_desktop(env_file, allow_consent=True, source=source, destination=target)
    assert events.count("compiled") == 1
    assert (target / desktop.EXECUTABLE).read_text() == "new release"

    desktop.setup_desktop(env_file, allow_consent=False, source=source, destination=target)
    assert events.count("compiled") == 1
    assert events.count("opened") == 1


def test_setup_restores_previous_bundle_if_new_app_does_not_launch(installation, monkeypatch):
    source, _home, target, env_file = installation
    _candidate(target, "previous release", MachinaHome="/old/install")
    monkeypatch.setattr(desktop, "_ensure_gateway", Mock())

    def command(*args, **_kwargs):
        requirement = STABLE_REQUIREMENT if args[:3] == ("/usr/bin/codesign", "-dr", "-") else ""
        return subprocess.CompletedProcess(args, 0, stdout=requirement)

    monkeypatch.setattr(desktop, "_command", command)

    def build(*_args, cwd, **_kwargs):
        _candidate(cwd / "build" / desktop.APP_NAME, "replacement")
        return subprocess.CompletedProcess([], 0)

    monkeypatch.setattr(desktop.subprocess, "run", build)
    monkeypatch.setattr(
        desktop, "_open", Mock(side_effect=desktop.DesktopSetupError("Launch failed"))
    )
    with pytest.raises(desktop.DesktopSetupError, match="Launch failed"):
        desktop.setup_desktop(env_file, allow_consent=True, source=source, destination=target)
    assert (target / desktop.EXECUTABLE).read_text() == "previous release"


def test_signing_identity_failure_keeps_the_installed_app(installation, monkeypatch):
    source, _home, target, env_file = installation
    _candidate(target, "previous release")
    built = Mock()
    monkeypatch.setattr(desktop, "_ensure_gateway", Mock())
    monkeypatch.setattr(
        desktop,
        "_ensure_signing_identity",
        Mock(side_effect=desktop.DesktopSetupError("Could not trust the signing identity.")),
    )
    monkeypatch.setattr(
        desktop,
        "_command",
        lambda *args, **_kwargs: subprocess.CompletedProcess(args, 0, stdout=""),
    )
    monkeypatch.setattr(desktop.subprocess, "run", built)

    with pytest.raises(desktop.DesktopSetupError, match="signing identity"):
        desktop.setup_desktop(env_file, allow_consent=True, source=source, destination=target)
    built.assert_not_called()
    assert (target / desktop.EXECUTABLE).read_text() == "previous release"


def test_setup_retires_the_second_launchable_build_app(monkeypatch, tmp_path):
    source = tmp_path / "notch"
    target = tmp_path / "Applications" / desktop.APP_NAME
    dev = source / "build" / desktop.APP_NAME
    _candidate(dev, "dev release")
    monkeypatch.setattr(
        desktop,
        "_command",
        lambda *args, **_kwargs: subprocess.CompletedProcess(args, 0, stdout=""),
    )
    desktop._retire_source_build(source, target)
    retired = list((source / "build").glob(f"{desktop.APP_NAME}.retired-*"))
    assert len(retired) == 1
    assert not dev.exists()
    assert (retired[0] / desktop.EXECUTABLE).read_text() == "dev release"


def test_setup_asks_apple_only_when_the_tools_are_missing(monkeypatch):
    found = iter([False, True])
    monkeypatch.setattr(desktop, "_has_swift", lambda: next(found))
    request = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(desktop, "_command", request)
    desktop._wait_for_swift(allow_consent=True)
    request.assert_called_once_with("/usr/bin/xcode-select", "--install")
    request.reset_mock()
    monkeypatch.setattr(desktop, "_has_swift", lambda: False)
    with pytest.raises(desktop.DesktopSetupError, match="Apple"):
        desktop._wait_for_swift(allow_consent=False)
    request.assert_not_called()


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
