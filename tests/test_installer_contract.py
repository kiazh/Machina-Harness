"""The installer and release workflow keep their fail-closed contracts."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NPM_DIR = ROOT / "distribution" / "npm"
NPM_VERSION = json.loads((NPM_DIR / "package.json").read_text(encoding="utf-8"))["version"]
requires_node_posix = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("node"),
    reason="requires Node and POSIX",
)

_FAKE_UPDATE_INSTALL_SH = """#!/bin/sh
set -eu
printf 'install:%s\\n' "$*" >> "$MACHINA_HOME/update-calls"
mkdir -p .venv/bin
cat > .venv/bin/machina <<'MACHINA_FAKE_EOF'
#!/bin/sh
printf 'new:%s\\n' "$*" >> "$MACHINA_HOME/calls"
echo "FAKE-RUNTIME-new $*"
exit 0
MACHINA_FAKE_EOF
chmod +x .venv/bin/machina
"""


def _launcher_cmd(*args: str) -> list[str]:
    return ["node", str(NPM_DIR / "bin" / "machina.cjs"), *args]


def _launcher_env(home: Path, registry_url: str, **overrides: str) -> dict[str, str]:
    env = {
        **os.environ,
        "MACHINA_HOME": str(home),
        "MACHINA_ENV_FILE": str(home / ".env"),
        "MACHINA_UPDATE_REGISTRY_URL": registry_url,
    }
    env.pop("MACHINA_AUTO_UPDATE", None)
    env.pop("CI", None)
    env.update(overrides)
    return env


def _fake_runtime(home: Path, runtime_version: str, name: str = "old") -> Path:
    checkout = home / "package-install" / runtime_version
    executable = checkout / ".venv" / "bin" / "machina"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        "#!/bin/sh\n"
        f'printf \'{name}:%s\\n\' "$*" >> "$MACHINA_HOME/calls"\n'
        f'echo "FAKE-RUNTIME-{name} $*"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    (checkout / ".package-setup-complete").write_text("", encoding="utf-8")
    (home / ".env").write_text("MACHINA_API_KEY=test\n", encoding="utf-8")
    return checkout


@contextlib.contextmanager
def _http_registry():
    routes: dict[str, tuple[int, bytes, str]] = {}
    requests: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            entry = routes.get(self.path)
            if entry is None:
                self.send_response(404)
                self.end_headers()
                return
            status, body, content_type = entry
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}", routes, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _build_update_release(
    tmp_path: Path,
    version: str,
    base_url: str,
    *,
    bad_package_integrity: bool = False,
    bad_source_sha: bool = False,
) -> tuple[dict[str, tuple[bytes, str]], dict]:
    source_top = tmp_path / f"release-source-{version}" / f"machina-setup-source-{version}"
    source_top.mkdir(parents=True)
    install = source_top / "install.sh"
    install.write_text(_FAKE_UPDATE_INSTALL_SH, encoding="utf-8")
    install.chmod(0o755)
    source_tar = tmp_path / f"machina-setup-source-{version}.tar.gz"
    with tarfile.open(source_tar, "w:gz") as archive:
        archive.add(source_top, arcname=source_top.name)
    source_bytes = source_tar.read_bytes()
    source_route = f"/machina-setup-source-{version}.tar.gz"

    package_dir = tmp_path / f"release-npm-{version}" / "package"
    package_dir.mkdir(parents=True)
    (package_dir / "source.json").write_text(
        json.dumps(
            {
                "url": f"{base_url}{source_route}",
                "sha256": "0" * 64 if bad_source_sha else hashlib.sha256(source_bytes).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    (package_dir / "package.json").write_text(
        json.dumps({"name": "machina-harness", "version": version}),
        encoding="utf-8",
    )
    npm_tar = tmp_path / f"machina-harness-{version}.tgz"
    with tarfile.open(npm_tar, "w:gz") as archive:
        archive.add(package_dir, arcname="package")
    npm_bytes = npm_tar.read_bytes()
    npm_route = f"/machina-harness-{version}.tgz"
    digest = hashlib.sha512(b"tampered" if bad_package_integrity else npm_bytes).digest()
    latest = {
        "name": "machina-harness",
        "version": version,
        "dist": {
            "tarball": f"{base_url}{npm_route}",
            "integrity": "sha512-" + base64.b64encode(digest).decode("ascii"),
            "shasum": hashlib.sha1(npm_bytes).hexdigest(),
        },
    }
    payloads = {
        source_route: (source_bytes, "application/gzip"),
        npm_route: (npm_bytes, "application/octet-stream"),
    }
    return payloads, latest


def _publish_latest(
    routes: dict[str, tuple[int, bytes, str]],
    payloads: dict[str, tuple[bytes, str]],
    latest: dict,
) -> None:
    for path, (body, content_type) in payloads.items():
        routes[path] = (200, body, content_type)
    routes["/machina-harness/latest"] = (
        200,
        json.dumps(latest).encode("utf-8"),
        "application/json",
    )


def _run_pty(cmd: list[str], env: dict[str, str], timeout: float = 20.0) -> tuple[int, str]:
    import pty
    import select

    master, slave = pty.openpty()
    proc = subprocess.Popen(
        cmd,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        close_fds=True,
    )
    os.close(slave)
    output = bytearray()
    started = time.monotonic()
    try:
        while True:
            if proc.poll() is not None:
                while select.select([master], [], [], 0.05)[0]:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                break
            if time.monotonic() - started > timeout:
                proc.kill()
                proc.wait(timeout=5)
                raise AssertionError(f"command timed out: {cmd}\n{output.decode(errors='replace')}")
            if select.select([master], [], [], 0.1)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    chunk = b""
                if chunk:
                    output.extend(chunk)
    finally:
        os.close(master)
    return proc.wait(timeout=5), output.decode("utf-8", errors="replace")


def _run_helper_snippet(tmp_path, body: str, extra_env=None):
    """Source tools/install-helpers.sh and run a shell snippet with mocks."""
    helpers = ROOT / "tools" / "install-helpers.sh"
    script = 'set -u\n. "$1"\nlog() { :; }\nwarn() { :; }\n' + body
    return subprocess.run(
        ["bash", "-c", script, "bash", str(helpers)],
        cwd=str(tmp_path),
        env={**os.environ, **(extra_env or {})},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        start_new_session=True,
    )


def test_npm_launcher_defers_first_run_to_the_guided_wizard() -> None:
    script = (ROOT / "distribution/npm/bin/machina.cjs").read_text(encoding="utf-8")

    assert "const hadConfig = existsSync(env.MACHINA_ENV_FILE) && pendingState === null;" in script
    assert "await acquireSetupLock(lock);" in script
    assert 'args.push("--wizard")' in script
    assert "guidedArgs(setupArgs)" in script
    assert 'if (!hadConfig && args[0] !== "doctor")' in script
    assert 'installArgs.push("--skip-init")' in script
    assert "MACHINA_SKIP_INIT" in script
    assert "if (explicitSetup && !launchAfterInstall) return 0;" in script


@pytest.mark.skipif(os.name == "nt" or not shutil.which("node"), reason="requires Node and POSIX")
def test_npm_launcher_resumes_the_wizard_without_reinstalling(tmp_path) -> None:
    npm = ROOT / "distribution/npm"
    version = json.loads((npm / "package.json").read_text(encoding="utf-8"))["version"]
    checkout = tmp_path / "package-install" / version
    executable = checkout / ".venv" / "bin" / "machina"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$MACHINA_HOME/calls"\nexit "$FAKE_SETUP_STATUS"\n'
    )
    executable.chmod(0o755)
    (checkout / "install.sh").write_text(
        'printf "%s\\n" "$*" >> "$MACHINA_HOME/calls"\ntouch "$MACHINA_ENV_FILE"\n'
    )
    cmd = ["node", str(npm / "bin/machina.cjs"), "install", "--non-interactive"]
    env = {**os.environ, "MACHINA_HOME": str(tmp_path), "MACHINA_ENV_FILE": str(tmp_path / ".env")}
    first = subprocess.run(cmd, env={**env, "FAKE_SETUP_STATUS": "7"}, timeout=10)
    assert first.returncode == 7
    assert not (checkout / ".package-setup-complete").exists()
    second = subprocess.run(cmd, env={**env, "FAKE_SETUP_STATUS": "0"}, timeout=10)
    assert second.returncode == 0
    assert (checkout / ".package-setup-complete").exists()
    assert not (checkout / ".package-setup-pending").exists()
    assert (tmp_path / "calls").read_text().splitlines() == [
        "--yes --no-shell-rc --interop none --skip-init",
        "setup --non-interactive",
        "setup --non-interactive",
    ]


@pytest.mark.skipif(os.name == "nt" or not shutil.which("node"), reason="requires Node and POSIX")
def test_npm_uninstall_never_bootstraps_and_can_use_an_older_runtime(tmp_path) -> None:
    npm = ROOT / "distribution/npm"
    cmd = ["node", str(npm / "bin/machina.cjs"), "uninstall"]
    root = tmp_path / "home"
    env = {**os.environ, "MACHINA_HOME": str(root)}
    empty = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
    assert empty.returncode == 0, empty.stderr
    assert "no installed runtime" in empty.stdout
    assert not root.exists()

    checkout = root / "package-install" / "1.0.0"
    executable = checkout / ".venv" / "bin" / "machina"
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*" "$MACHINA_INSTALL_DIR"\n')
    executable.chmod(0o755)
    installed = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
    assert installed.returncode == 0, installed.stderr
    assert installed.stdout.splitlines() == ["uninstall", str(checkout)]
    assert tuple(checkout.parent.iterdir()) == (checkout,)


@requires_node_posix
def test_npm_explicit_update_installs_latest_runtime_and_reports_version(tmp_path) -> None:
    home = tmp_path / "home"
    old = _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        payloads, latest = _build_update_release(tmp_path, "2.11.0", base_url)
        _publish_latest(routes, payloads, latest)
        env = _launcher_env(home, base_url, MACHINA_AUTO_UPDATE="0")

        result = subprocess.run(
            _launcher_cmd("update"), env=env, capture_output=True, text=True, timeout=20
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"Updated Machina v{NPM_VERSION} -> v2.11.0. Run machina to use it." in result.stdout
        new_checkout = home / "package-install" / "2.11.0"
        assert (new_checkout / ".package-setup-complete").exists()
        assert (new_checkout / ".venv" / "bin" / "machina").exists()
        assert (home / "update-calls").read_text(encoding="utf-8").splitlines() == [
            "install:--yes --no-shell-rc --interop none"
        ]
        assert requests.count("/machina-harness/latest") == 1
        assert old.exists()

        version = subprocess.run(
            _launcher_cmd("--version"), env=env, capture_output=True, text=True, timeout=10
        )
        assert version.returncode == 0, version.stderr
        assert version.stdout.strip() == "Machina 2.11.0"

        launched = subprocess.run(
            _launcher_cmd(), env=env, capture_output=True, text=True, timeout=10
        )
        assert launched.returncode == 0, launched.stderr
        assert "FAKE-RUNTIME-new" in launched.stdout
        assert (home / "calls").read_text(encoding="utf-8").splitlines() == ["new:"]


@requires_node_posix
def test_npm_launcher_prunes_superseded_runtimes_on_launch(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION, name="old")
    active = _fake_runtime(home, "2.11.0", name="new")
    env = _launcher_env(home, "http://127.0.0.1:9", MACHINA_AUTO_UPDATE="0")

    launched = subprocess.run(_launcher_cmd(), env=env, capture_output=True, text=True, timeout=15)

    assert launched.returncode == 0, launched.stdout + launched.stderr
    assert "FAKE-RUNTIME-new" in launched.stdout
    assert active.exists()
    assert not (home / "package-install" / NPM_VERSION).exists()


@requires_node_posix
def test_npm_launcher_keep_old_versions_opt_out(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION, name="old")
    _fake_runtime(home, "2.11.0", name="new")
    env = _launcher_env(
        home, "http://127.0.0.1:9", MACHINA_AUTO_UPDATE="0", MACHINA_KEEP_OLD_VERSIONS="1"
    )

    launched = subprocess.run(_launcher_cmd(), env=env, capture_output=True, text=True, timeout=15)

    assert launched.returncode == 0, launched.stdout + launched.stderr
    assert (home / "package-install" / NPM_VERSION).exists()


@requires_node_posix
def test_npm_explicit_update_up_to_date_help_and_forwarded_flags(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        routes["/machina-harness/latest"] = (
            200,
            json.dumps({"version": NPM_VERSION, "dist": {}}).encode("utf-8"),
            "application/json",
        )
        env = _launcher_env(home, base_url, MACHINA_AUTO_UPDATE="0")

        result = subprocess.run(
            _launcher_cmd("upgrade"), env=env, capture_output=True, text=True, timeout=15
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == f"Machina is up to date (v{NPM_VERSION})."
        assert requests == ["/machina-harness/latest"]

        rollback = subprocess.run(
            _launcher_cmd("update", "--rollback"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert rollback.returncode == 0, rollback.stdout + rollback.stderr
        assert "FAKE-RUNTIME-old update --rollback" in rollback.stdout
        assert (home / "calls").read_text(encoding="utf-8").splitlines() == [
            "old:update --rollback"
        ]
        assert requests == ["/machina-harness/latest"]

        help_result = subprocess.run(
            _launcher_cmd("update", "--help"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert help_result.returncode == 0, help_result.stderr
        assert "Usage: machina update" in help_result.stdout
        assert requests == ["/machina-harness/latest"]

        missing = subprocess.run(
            _launcher_cmd("update"),
            env=_launcher_env(tmp_path / "empty-home", base_url),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert missing.returncode == 1
        assert "Machina needs first-run setup" in missing.stderr

        missing_help = subprocess.run(
            _launcher_cmd("update", "--help"),
            env=_launcher_env(tmp_path / "empty-home", base_url),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert missing_help.returncode == 0, missing_help.stderr
        assert "Usage: machina update" in missing_help.stdout


@requires_node_posix
@pytest.mark.parametrize(
    ("bad_integrity", "bad_source", "expected"),
    [
        (True, False, "Launcher package checksum mismatch"),
        (False, True, "Release checksum mismatch"),
    ],
)
def test_npm_explicit_update_checksum_mismatch_keeps_runtime(
    tmp_path, bad_integrity, bad_source, expected
) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        payloads, latest = _build_update_release(
            tmp_path,
            "2.11.0",
            base_url,
            bad_package_integrity=bad_integrity,
            bad_source_sha=bad_source,
        )
        _publish_latest(routes, payloads, latest)
        env = _launcher_env(home, base_url, MACHINA_AUTO_UPDATE="0")

        result = subprocess.run(
            _launcher_cmd("update"), env=env, capture_output=True, text=True, timeout=20
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert f"Machina update failed: {expected}" in result.stderr
        assert not (home / "package-install" / "2.11.0").exists()
        assert not list((home / "package-install").glob(".update-*"))
        assert not (home / "update-calls").exists()

        version = subprocess.run(
            _launcher_cmd("--version"), env=env, capture_output=True, text=True, timeout=10
        )
        assert version.returncode == 0, version.stderr
        assert version.stdout.strip() == f"Machina {NPM_VERSION}"

        launched = subprocess.run(
            _launcher_cmd(), env=env, capture_output=True, text=True, timeout=10
        )
        assert launched.returncode == 0, launched.stderr
        assert "FAKE-RUNTIME-old" in launched.stdout
        assert (home / "calls").read_text(encoding="utf-8").splitlines() == ["old:"]


@requires_node_posix
def test_npm_auto_update_on_interactive_launch_switches_to_new_runtime(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        payloads, latest = _build_update_release(tmp_path, "2.11.0", base_url)
        _publish_latest(routes, payloads, latest)
        env = _launcher_env(home, base_url, TERM="dumb", NO_COLOR="1")

        status, output = _run_pty(_launcher_cmd(), env)
        assert status == 0, output
        assert f"Update  v{NPM_VERSION} -> v2.11.0" in output
        assert "  ›  Updated to Machina 2.11.0" in output
        assert "FAKE-RUNTIME-new" in output
        assert "FAKE-RUNTIME-old" not in output
        assert (home / "package-install" / "2.11.0" / ".package-setup-complete").exists()
        assert (home / "calls").read_text(encoding="utf-8").splitlines() == ["new:"]
        assert requests[0] == "/machina-harness/latest"


@requires_node_posix
def test_npm_auto_update_failure_warns_and_continues_current_runtime(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        payloads, latest = _build_update_release(
            tmp_path, "2.11.0", base_url, bad_package_integrity=True
        )
        _publish_latest(routes, payloads, latest)
        env = _launcher_env(home, base_url, TERM="dumb", NO_COLOR="1")

        status, output = _run_pty(_launcher_cmd(), env)
        assert status == 0, output
        assert "Machina update skipped: Launcher package checksum mismatch" in output
        assert "FAKE-RUNTIME-old" in output
        assert "Updated to Machina" not in output
        assert not (home / "package-install" / "2.11.0").exists()
        assert (home / "calls").read_text(encoding="utf-8").splitlines() == ["old:"]
        assert requests[0] == "/machina-harness/latest"


@requires_node_posix
def test_npm_auto_update_skips_when_disabled_or_not_interactive(tmp_path) -> None:
    home = tmp_path / "home"
    _fake_runtime(home, NPM_VERSION)
    with _http_registry() as (base_url, routes, requests):
        payloads, latest = _build_update_release(tmp_path, "2.11.0", base_url)
        _publish_latest(routes, payloads, latest)

        non_tty = subprocess.run(
            _launcher_cmd(),
            env=_launcher_env(home, base_url),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert non_tty.returncode == 0, non_tty.stderr
        assert "FAKE-RUNTIME-old" in non_tty.stdout
        assert requests == []

        for value in ("0", "false", "no", "off"):
            status, output = _run_pty(
                _launcher_cmd(),
                _launcher_env(home, base_url, TERM="dumb", MACHINA_AUTO_UPDATE=value),
            )
            assert status == 0, output
            assert "FAKE-RUNTIME-old" in output
            assert requests == []

        status, output = _run_pty(
            _launcher_cmd(),
            _launcher_env(home, base_url, TERM="dumb", CI="1"),
        )
        assert status == 0, output
        assert "FAKE-RUNTIME-old" in output
        assert requests == []

        for args in (("doctor",), ("--help",)):
            status, output = _run_pty(
                _launcher_cmd(*args),
                _launcher_env(home, base_url, TERM="dumb"),
            )
            assert status == 0, output
            assert f"FAKE-RUNTIME-old {' '.join(args)}" in output
            assert requests == []


@requires_node_posix
def test_npm_version_and_uninstall_use_the_newer_ready_runtime(tmp_path) -> None:
    home = tmp_path / "home"
    old = _fake_runtime(home, NPM_VERSION, "old")
    incomplete = home / "package-install" / "2.12.0" / ".venv" / "bin"
    incomplete.mkdir(parents=True)
    (incomplete / "machina").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (incomplete / "machina").chmod(0o755)
    env = _launcher_env(home, "http://127.0.0.1:9")

    before = subprocess.run(
        _launcher_cmd("--version"), env=env, capture_output=True, text=True, timeout=10
    )
    assert before.returncode == 0, before.stderr
    assert before.stdout.strip() == f"Machina {NPM_VERSION}"

    newer = _fake_runtime(home, "2.11.0", "new")
    after = subprocess.run(
        _launcher_cmd("--version"), env=env, capture_output=True, text=True, timeout=10
    )
    assert after.returncode == 0, after.stderr
    assert after.stdout.strip() == "Machina 2.11.0"

    removed = subprocess.run(
        _launcher_cmd("uninstall"), env=env, capture_output=True, text=True, timeout=10
    )
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert "FAKE-RUNTIME-new uninstall" in removed.stdout
    assert (home / "calls").read_text(encoding="utf-8").splitlines() == ["new:uninstall"]
    assert old.exists()
    assert newer.exists()


def test_installer_skip_init_does_not_run_a_misleading_doctor() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")

    marker = 'if [ "$SKIP_INIT" = "1" ]; then\n  log "Skipping doctor until guided Setup'
    assert marker in script
    assert '"$MACHINA_BIN" doctor || true' in script

    windows = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "Skipping doctor until guided Setup provisions the database" in windows
    assert windows.count("& $machina doctor") == 1


def test_installer_fails_when_schema_is_not_ready() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")

    marker = 'if [ "$INIT_STATE" = "failed" ] || [ "$SETUP_STATE" = "failed" ]; then'
    assert marker in script
    block = script.split(marker, 1)[1].split("\nfi", 1)[0]
    assert "exit 1" in block
    assert "NOT created" in block


def test_windows_env_is_secured_before_secret_writes() -> None:
    script = (ROOT / "install.ps1").read_text(encoding="utf-8")
    protect = script.split("function Protect-EnvFile", 1)[1].split("function Set-EnvValue", 1)[0]
    assert "throw" in protect
    assert "Write-Warn" not in protect
    assert "/reset" in protect
    assert "S-1-5-18" in protect
    assert "S-1-5-32-544" in protect

    set_env = script.split("function Set-EnvValue", 1)[1].split("function New-HexSecret", 1)[0]
    secure = set_env.index("Protect-EnvFile $Path")
    first_write = set_env.index("Set-Content")
    assert secure < first_write
    assert set_env.index("Protect-EnvFile $temp") < first_write
    assert "Move-Item" in set_env


def test_docker_password_alignment_uses_stdin_not_psql_variables() -> None:
    shell = (ROOT / "tools/install-helpers.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")

    assert ":'pwd'" not in shell
    assert ":'pwd'" not in powershell
    assert "docker exec -i" in shell
    assert "docker exec -i" in powershell


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
@pytest.mark.parametrize(
    ("option", "calls"),
    [
        ("--no-docker-db", ["init:0", "setup:0", "doctor:0"]),
        ("--no-auto-db", ["init:0", "setup:0", "doctor:0"]),
        # --skip-init defers doctor until guided Setup owns the database.
        ("--skip-init", []),
    ],
)
def test_installer_passes_database_opt_out_to_cli(tmp_path, option, calls) -> None:
    checkout = tmp_path / "checkout"
    bin_dir = checkout / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("machina", "ui", "tools"):
        (checkout / name).mkdir()
    (checkout / "pyproject.toml").touch()
    shutil.copyfile(ROOT / "tools/install-helpers.sh", checkout / "tools/install-helpers.sh")
    (checkout / ".env.example").write_text(
        "DATABASE_URL=postgresql://localhost/machina\n"
        "MACHINA_API_KEY=test\nMACHINA_PROVENANCE_KEY=test\nMACHINA_OAUTH_MASTER_KEY=test\n"
    )
    venv_python = bin_dir / "python"
    venv_python.write_text('#!/bin/sh\nif [ "$1" = "-c" ]; then echo 1; fi\n')
    venv_python.chmod(0o755)
    machina = bin_dir / "machina"
    machina.write_text('#!/bin/sh\nprintf "%s:%s\\n" "$1" "$MACHINA_DB_MANAGE" >> "$CALLS"\n')
    machina.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    call_log = tmp_path / "calls"

    result = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--dir",
            str(checkout),
            "--no-ui",
            "--no-shell-rc",
            "--interop",
            "none",
            "--yes",
            option,
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(home),
            "MACHINA_ENV_FILE": str(checkout / ".env"),
            "MACHINA_DB_MANAGE": "auto",
            "MACHINA_NO_OPENCLI": "1",
            "CALLS": str(call_log),
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    actual = call_log.read_text().splitlines() if call_log.exists() else []
    assert actual == calls


def test_noninteractive_setup_preserves_existing_values(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    original = (
        "DATABASE_URL=postgresql://custom:secret@db.internal:5432/keep\n"
        "MACHINA_API_KEY=custom-api-key\n"
        "MACHINA_MODEL=openrouter/free\n"
    )
    env_file.write_text(original, encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))

    from machina.cli import maintenance

    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI: test")
    monkeypatch.setattr(maintenance, "reload_environment_file", lambda _target: None)
    maintenance.setup(
        force=False,
        non_interactive=True,
        interop_mode="none",
        skip_init=True,
    )

    assert env_file.read_text(encoding="utf-8") == original


def test_noninteractive_setup_fills_only_a_missing_database_url(tmp_path, monkeypatch) -> None:
    from dotenv import dotenv_values

    env_file = tmp_path / ".env"
    env_file.write_text("MACHINA_MODEL=keep-me\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))

    from machina.cli import maintenance

    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI: test")
    monkeypatch.setattr(maintenance, "reload_environment_file", lambda _target: None)
    maintenance.setup(
        force=False,
        non_interactive=True,
        interop_mode="none",
        skip_init=True,
    )

    values = dotenv_values(env_file)
    assert values["MACHINA_MODEL"] == "keep-me"
    assert values["DATABASE_URL"] == "postgresql://postgres:postgres@localhost:5432/machina"


def test_installer_autoconfigure_uses_noninteractive_setup(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$SETUP_CALLS"\nexit "${FAKE_RC:-0}"\n')
    fake.chmod(0o755)
    calls = tmp_path / "calls"

    ok = _run_helper_snippet(
        tmp_path,
        "installer_autoconfigure\n",
        {"MACHINA_BIN": str(fake), "SETUP_CALLS": str(calls)},
    )
    assert ok.returncode == 0, ok.stderr
    assert calls.read_text().strip() == "setup --non-interactive --skip-init --interop none"

    failed = _run_helper_snippet(
        tmp_path,
        "if installer_autoconfigure; then echo OK; else echo FAILED; fi\n",
        {"MACHINA_BIN": str(fake), "SETUP_CALLS": str(calls), "FAKE_RC": "1"},
    )
    assert failed.returncode == 0, failed.stderr
    assert "FAILED" in failed.stdout


def test_installer_launch_policy_requires_a_terminal_and_interactive_mode(tmp_path) -> None:
    script = (
        'check() { if installer_should_launch "$@"; then echo T; else echo F; fi; }\n'
        "check 0 0 1 1 1\n"
        "check 1 0 1 1 1\n"
        "check 0 1 1 1 1\n"
        "check 0 0 0 0 1\n"
        "check 0 0 0 0 0\n"
    )
    proc = _run_helper_snippet(tmp_path, script)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["T", "F", "F", "T", "F"]


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell fixture")
def test_installer_finish_ready_execs_only_for_interactive_tty(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text("#!/bin/sh\necho TUI-RAN\nexit 7\n")
    fake.chmod(0o755)
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    (shim_dir / "machina").write_text("#!/bin/sh\n")

    def finish(*args: str):
        return _run_helper_snippet(
            tmp_path,
            "installer_finish_ready " + " ".join(f'"{arg}"' for arg in args) + "\n",
        )

    launched = finish("0", "0", "1", "1", "1", "1", str(shim_dir), str(fake))
    assert launched.returncode == 7, launched.stderr
    assert "TUI-RAN" in launched.stdout

    for args in (
        ("1", "0", "1", "1", "1", "1", str(shim_dir), str(fake)),
        ("0", "1", "1", "1", "1", "1", str(shim_dir), str(fake)),
        ("0", "0", "0", "0", "0", "1", str(shim_dir), str(fake)),
    ):
        proc = finish(*args)
        assert proc.returncode == 0, proc.stderr
        assert "TUI-RAN" not in proc.stdout
        assert "Machina is ready. Start it with:" in proc.stdout
        assert "  machina" in proc.stdout

    path_fix = finish("0", "0", "0", "0", "0", "0", str(shim_dir), str(fake))
    assert path_fix.returncode == 0, path_fix.stderr
    assert f'export PATH="{shim_dir}:$PATH"' in path_fix.stdout
    assert "  machina" in path_fix.stdout


def test_installer_next_steps_are_one_action_for_incomplete_installs(tmp_path) -> None:
    skipped = _run_helper_snippet(tmp_path, "installer_next_steps skipped /checkout/README.md\n")
    assert skipped.returncode == 0, skipped.stderr
    assert skipped.stdout.count("Next action") == 1
    assert "machina init" in skipped.stdout
    assert "machina setup" not in skipped.stdout
    assert "machina doctor" not in skipped.stdout
    assert "machina chat" not in skipped.stdout

    failed = _run_helper_snippet(tmp_path, "installer_next_steps failed /checkout/README.md\n")
    assert failed.returncode == 0, failed.stderr
    assert failed.stdout.count("Next action") == 1
    assert "re-run this installer" in failed.stdout
    assert "machina setup" not in failed.stdout
    assert "machina doctor" not in failed.stdout


def test_installer_falls_back_from_docker_to_native_postgres() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    helpers = (ROOT / "tools/install-helpers.sh").read_text(encoding="utf-8")

    docker_at = script.index("start_docker_db || DOCKER_DB_RC=$?")
    pinned_at = script.index('elif [ "$DOCKER_DB" = "yes" ]; then')
    native_at = script.index("elif start_native_db")
    assert docker_at < pinned_at < native_at
    # The native permissions/planning layer is the shared Python helper, not a
    # second shell implementation.
    assert "machina.db.native_provision ensure" in helpers
    assert "export MACHINA_DB_MANAGE=0" in helpers
    assert "--env-file" in helpers


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
def test_native_db_shell_helper_calls_the_python_planner(tmp_path) -> None:
    helpers = ROOT / "tools/install-helpers.sh"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    env_file = checkout / ".env"
    env_file.write_text("DATABASE_URL=postgresql://postgres:postgres@localhost:5432/machina\n")
    calls = tmp_path / "calls"
    fake_python = tmp_path / "python"
    fake_python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CALLS"\nexit "${FAKE_RC:-0}"\n')
    fake_python.chmod(0o755)

    script = """
set -u
. "$1"
VENV_PY="$2"
ENV_FILE="$3"
MACHINA_DB_MANAGE=auto
log() { :; }
warn() { :; }
start_native_db
rc=$?
printf 'rc=%s manage=%s\\n' "$rc" "$MACHINA_DB_MANAGE"
"""

    def run(fake_rc: str, family: str = "linux") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", script, "bash", str(helpers), str(fake_python), str(env_file)],
            cwd=str(checkout),
            env={
                **os.environ,
                "CALLS": str(calls),
                "FAKE_RC": fake_rc,
                "OS_FAMILY": family,
            },
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    success = run("0")
    assert success.returncode == 0, success.stderr
    assert success.stdout.strip() == "rc=0 manage=0"
    assert calls.read_text().splitlines() == [
        "-m",
        "machina.db.native_provision",
        "ensure",
        "--env-file",
        str(env_file),
    ]

    calls.unlink()
    failure = run("1")
    assert failure.stdout.strip() == "rc=1 manage=auto"
    assert calls.read_text().splitlines()[-1] == str(env_file)

    calls.unlink()
    unsupported = run("0", family="windows")
    assert unsupported.stdout.strip() == "rc=1 manage=auto"
    assert not calls.exists()


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
def test_installer_native_fallback_finishes_after_init_retry(tmp_path) -> None:
    checkout = tmp_path / "checkout"
    bin_dir = checkout / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("machina", "ui", "tools"):
        (checkout / name).mkdir()
    (checkout / "pyproject.toml").touch()
    shutil.copyfile(ROOT / "tools/install-helpers.sh", checkout / "tools/install-helpers.sh")
    (checkout / ".env.example").write_text(
        "DATABASE_URL=postgresql://localhost/machina\n"
        "MACHINA_API_KEY=test\nMACHINA_PROVENANCE_KEY=test\nMACHINA_OAUTH_MASTER_KEY=test\n"
    )
    native_calls = tmp_path / "native-calls"
    fake_init_state = tmp_path / "fake-init-state"
    fake_calls = tmp_path / "fake-calls"

    # The venv python doubles as the CLI interpreter in this fixture. Record
    # the native helper invocation, then let every other -m invocation pass.
    venv_python = bin_dir / "python"
    venv_python.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then echo 1; exit 0; fi\n'
        'if [ "$1" = "-m" ] && [ "$2" = "machina.db.native_provision" ]; then\n'
        '  printf "%s\\n" "$@" > "$NATIVE_CALLS"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    venv_python.chmod(0o755)

    # First `machina init` fails (Docker/native fallback runs); the first
    # retry succeeds, as a real native provision would.
    machina = bin_dir / "machina"
    machina.write_text(
        "#!/bin/sh\n"
        'if [ "$#" -eq 0 ]; then echo tui >> "$FAKE_CALLS"; echo TUI-RAN; exit 0; fi\n'
        'printf "cmd:%s\\n" "$*" >> "$FAKE_CALLS"\n'
        'if [ "$1" = "init" ]; then\n'
        '  count=$(cat "$FAKE_INIT_STATE" 2>/dev/null || echo 0)\n'
        "  count=$((count + 1))\n"
        '  printf "%s" "$count" > "$FAKE_INIT_STATE"\n'
        '  if [ "$count" -le 1 ]; then echo "init: database unavailable" >&2; exit 1; fi\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    machina.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    # Ignore the developer's own ~/.local/bin shim so this fixture exercises
    # the normal "installer created the shim" path.
    clean_path = ":".join(
        part
        for part in os.environ.get("PATH", "").split(":")
        if part and Path(part) != Path.home() / ".local" / "bin"
    )

    result = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--dir",
            str(checkout),
            "--no-ui",
            "--no-docker-db",
            "--no-shell-rc",
            "--interop",
            "none",
            "--yes",
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": clean_path,
            "MACHINA_ENV_FILE": str(checkout / ".env"),
            "MACHINA_NO_OPENCLI": "1",
            "NATIVE_CALLS": str(native_calls),
            "FAKE_INIT_STATE": str(fake_init_state),
            "FAKE_CALLS": str(fake_calls),
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert fake_init_state.exists(), result.stdout + result.stderr
    assert fake_init_state.read_text() == "2"
    assert native_calls.read_text().splitlines() == [
        "-m",
        "machina.db.native_provision",
        "ensure",
        "--env-file",
        str(checkout / ".env"),
    ]
    assert "Schema ready (via native PostgreSQL provisioned by Setup)" in result.stdout
    calls = fake_calls.read_text().splitlines()
    assert "cmd:setup --non-interactive --skip-init --interop none" in calls
    assert calls.count("cmd:init") == 2
    assert "cmd:doctor" in calls
    assert "tui" not in calls, "--yes must never launch the TUI"
    assert "1. machina setup" not in result.stdout
    assert "machina doctor           Check" not in result.stdout
    assert "machina chat" not in result.stdout
    assert "Machina is ready. Start it with:" in result.stdout
    one_command = result.stdout.split("Start it with:", 1)[1]
    assert "machina" in one_command


def test_installer_autoconfigure_uses_the_wizard_when_requested(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$SETUP_CALLS"\necho "Storage prompt"\n')
    fake.chmod(0o755)
    calls = tmp_path / "calls"

    ok = _run_helper_snippet(
        tmp_path,
        "installer_autoconfigure\n",
        {
            "MACHINA_BIN": str(fake),
            "SETUP_CALLS": str(calls),
            "WIZARD_SETUP": "1",
            "MACHINA_DB_BACKEND": "native",
        },
    )
    assert ok.returncode == 0, ok.stderr
    assert "Storage prompt" in ok.stdout
    assert (
        calls.read_text().strip() == "setup --wizard --skip-init --interop none --db-backend native"
    )


def test_installer_provisions_the_private_browser_and_optional_opencli() -> None:
    shell = (ROOT / "install.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")

    assert "machina.browser_setup" in shell
    assert 'PYTHON_EXTRAS="browser"' in shell
    assert "MACHINA_NO_OPENCLI" in shell
    assert "npm install -g @jackwener/opencli" in shell
    assert "UV_ARGS=(export --locked" in shell
    assert "--require-hashes" in shell
    assert "refusing to fall back" in shell

    assert "machina.browser_setup" in powershell
    assert '$extras = @("browser")' in powershell
    assert "npm.cmd" in powershell
    assert "install -g @jackwener/opencli" in powershell
    assert '"export", "--locked"' in powershell
    assert "--require-hashes" in powershell
    assert "refusing to fall back" in powershell


def test_release_workflow_checks_the_tag_and_runs_tests() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert "Verify the tag matches the package version" in workflow
    assert "Run the repository smoke suite" in workflow


@requires_node_posix
def test_npm_launcher_passes_background_update_context_to_runtime(tmp_path) -> None:
    home = tmp_path / "home"
    checkout = _fake_runtime(home, NPM_VERSION)
    executable = checkout / ".venv" / "bin" / "machina"
    executable.write_text(
        "#!/bin/sh\n"
        'printf "launcher=%s\\n" "$MACHINA_LAUNCHER"\n'
        'printf "node=%s\\n" "$MACHINA_NODE"\n'
        'printf "service=%s\\n" "$MACHINA_SERVICE_AUTO_UPDATE"\n'
        'printf "child=%s\\n" "$MACHINA_AUTO_UPDATE"\n',
        encoding="utf-8",
    )
    executable.chmod(0o755)

    for user_value, expected in ((None, "1"), ("0", "0")):
        overrides = {} if user_value is None else {"MACHINA_AUTO_UPDATE": user_value}
        env = _launcher_env(home, "http://127.0.0.1:9", **overrides)
        result = subprocess.run(
            _launcher_cmd(), env=env, capture_output=True, text=True, timeout=10
        )
        assert result.returncode == 0, result.stderr
        values = dict(
            line.split("=", 1) for line in result.stdout.strip().splitlines() if "=" in line
        )
        assert Path(values["launcher"]).name == "machina.cjs"
        assert Path(values["launcher"]).is_file()
        assert Path(values["node"]).is_file()
        assert values["service"] == expected
        assert values["child"] == "0"
