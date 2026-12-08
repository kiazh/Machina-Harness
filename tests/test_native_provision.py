"""Pure tests for the conservative native PostgreSQL planner.

No test here runs sudo, a package manager, Docker, or a real PostgreSQL
server. The executor is deliberately not exercised: the pure layer is the
contract the installer and the executor share.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from machina.db import native_provision as native
from machina.db.native_provision import (
    CUSTOM_URL_ACTION,
    DEFAULT_PORT,
    DOCKER_ACTION,
    INSTALLER_DEFAULT_DB_URL,
    MISSING_LOCAL_ACTION,
    NO_MANAGER_ACTION,
    Host,
    admin_psql_argv,
    bootstrap_sql,
    build_plan,
    choose_role,
    classify_target,
    cluster_init_steps,
    detect_host,
    dsn_port,
    install_steps,
    normalize_system,
    parse_os_release,
    pgvector_available,
    pgvector_control_path,
    pgvector_package,
    plan_as_dict,
    server_major,
    step_as_dict,
    write_database_url,
)


def _host(
    manager: str | None,
    *,
    system: str = "linux",
    distro: str = "",
    has_systemd: bool = True,
    is_root: bool = False,
) -> Host:
    return Host(
        system=system,
        distro=distro,
        manager=manager,
        is_root=is_root,
        has_systemd=has_systemd,
    )


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #


def test_parse_os_release_strips_quotes_and_ignores_comments() -> None:
    values = parse_os_release(
        '# comment\nID=ubuntu\nID_LIKE="debian"\nPRETTY_NAME="Ubuntu 24.04 LTS"\nmalformed\n'
    )
    assert values == {
        "ID": "ubuntu",
        "ID_LIKE": "debian",
        "PRETTY_NAME": "Ubuntu 24.04 LTS",
    }


@pytest.mark.parametrize(
    ("system", "expected"),
    [
        ("Darwin", "macos"),
        ("Linux", "linux"),
        ("MINGW64_NT-10.0", "windows"),
        ("MSYS_NT-10.0", "windows"),
        ("CYGWIN_NT-10.0", "windows"),
        ("FreeBSD", "other"),
    ],
)
def test_normalize_system(system: str, expected: str) -> None:
    assert normalize_system(system) == expected


def test_detect_host_macos_uses_homebrew() -> None:
    host = detect_host(
        system="Darwin",
        which=lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None,
        has_systemd=False,
    )
    assert host.system == "macos"
    assert host.manager == "brew"


def test_detect_host_linux_prefers_apt_then_dnf_then_pacman() -> None:
    apt = detect_host(
        system="Linux",
        os_release="ID=ubuntu\n",
        which=lambda name: f"/usr/bin/{name}" if name == "apt-get" else None,
    )
    assert apt.manager == "apt"
    assert apt.distro == "ubuntu"

    dnf = detect_host(
        system="Linux",
        os_release="ID=fedora\n",
        which=lambda name: f"/usr/bin/{name}" if name == "dnf" else None,
    )
    assert dnf.manager == "dnf"

    pacman = detect_host(
        system="Linux",
        os_release="ID=arch\n",
        which=lambda name: f"/usr/bin/{name}" if name == "pacman" else None,
    )
    assert pacman.manager == "pacman"


def test_detect_host_without_a_supported_manager_fails_closed() -> None:
    host = detect_host(system="Linux", os_release="ID=alpine\n", which=lambda _: None)
    assert host.manager is None
    plan = build_plan(
        host,
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is False
    assert plan.reason == NO_MANAGER_ACTION
    assert "Docker" in plan.reason


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("postgres (PostgreSQL) 16.4 (Ubuntu 16.4-1)", 16),
        ("PostgreSQL 15.8", 15),
        ("postgres (PostgreSQL) 9.6.24", 9),
        ("not a version", None),
        ("PostgreSQL 200.0", None),
    ],
)
def test_server_major(output: str, expected: int | None) -> None:
    assert server_major(output) == expected


def test_pgvector_available_checks_the_control_file(tmp_path: Path) -> None:
    assert pgvector_control_path(tmp_path) == tmp_path / "extension" / "vector.control"
    assert pgvector_available(str(tmp_path)) is False
    control = tmp_path / "extension" / "vector.control"
    control.parent.mkdir()
    control.write_text("comment = 'vector'\n", encoding="utf-8")
    assert pgvector_available(str(tmp_path)) is True
    assert pgvector_available(None) is False


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        ("", "default"),
        (INSTALLER_DEFAULT_DB_URL, "default"),
        ("postgresql://postgres:postgres@127.0.0.1:5432/machina", "default"),
        ("postgresql://postgres@localhost/machina", "default"),
        ("postgresql://machina:secret@localhost:5432/machina", "loopback-machina"),
        ("postgresql://machina:secret@127.0.0.1/machina", "loopback-machina"),
        ("postgresql://machina:secret@localhost:5433/machina", "custom"),
        ("postgresql://machina:secret@localhost:5432/other", "custom"),
        ("postgresql://machina:secret@db.example.com:5432/machina", "custom"),
        ("postgresql://machina:secret@/machina", "custom"),
        ("sqlite:///tmp/machina.db", "custom"),
    ],
)
def test_classify_target(dsn: str, expected: str) -> None:
    assert classify_target(dsn) == expected


def test_dsn_port() -> None:
    assert dsn_port("") == DEFAULT_PORT
    assert dsn_port("postgresql://postgres@localhost:5433/machina") == 5433
    assert dsn_port("not a dsn") == DEFAULT_PORT


# --------------------------------------------------------------------------- #
# Command planning
# --------------------------------------------------------------------------- #


def test_pgvector_package_per_manager() -> None:
    assert pgvector_package("apt", 16) == "postgresql-16-pgvector"
    assert pgvector_package("apt", None) is None
    assert pgvector_package("dnf", 16) == "pgvector"
    assert pgvector_package("pacman", 16) == "pgvector"
    assert pgvector_package("brew", 16) == "pgvector"
    assert pgvector_package("unknown", 16) is None


def test_apt_install_is_sudo_and_defers_pgvector_until_the_major_is_known() -> None:
    host = _host("apt", distro="ubuntu")
    steps = install_steps(host, need_server=True, need_pgvector=True, pg_major=None)
    assert [step.argv[0] for step in steps] == ["apt-get", "apt-get"]
    assert all(step.sudo for step in steps)
    assert steps[0].argv == ("apt-get", "update")
    assert "postgresql" in steps[1].argv
    assert "postgresql-contrib" in steps[1].argv

    after = install_steps(host, need_server=False, need_pgvector=True, pg_major=16)
    assert after[-1].argv[-1] == "postgresql-16-pgvector"
    assert after[0].argv == ("apt-get", "update")


def test_apt_existing_server_only_installs_pgvector() -> None:
    host = _host("apt")
    steps = install_steps(host, need_server=False, need_pgvector=True, pg_major=16)
    packages = [arg for step in steps for arg in step.argv]
    assert "postgresql" not in packages
    assert "postgresql-16-pgvector" in packages


def test_dnf_installs_server_and_pgvector_in_one_step() -> None:
    host = _host("dnf", distro="fedora")
    steps = install_steps(host, need_server=True, need_pgvector=True, pg_major=None)
    assert len(steps) == 1
    assert steps[0].sudo is True
    assert steps[0].argv[:3] == ("dnf", "install", "-y")
    assert {"postgresql-server", "postgresql-contrib", "pgvector"} <= set(steps[0].argv)


def test_pacman_installs_server_and_pgvector_in_one_step() -> None:
    host = _host("pacman", distro="arch")
    steps = install_steps(host, need_server=True, need_pgvector=True, pg_major=None)
    assert len(steps) == 1
    assert steps[0].argv[:4] == ("pacman", "-S", "--needed", "--noconfirm")
    assert {"postgresql", "pgvector"} <= set(steps[0].argv)


def test_homebrew_install_never_uses_sudo() -> None:
    host = _host("brew", system="macos", has_systemd=False)
    missing = install_steps(host, need_server=True, need_pgvector=True, pg_major=16)
    assert missing[0].argv == ("brew", "install", "postgresql@16", "pgvector")
    assert missing[0].sudo is False

    only_vector = install_steps(host, need_server=False, need_pgvector=True, pg_major=16)
    assert only_vector[0].argv == ("brew", "install", "pgvector")


def test_cluster_init_steps_are_manager_specific() -> None:
    assert cluster_init_steps(_host("apt"), initialized=False) == ()
    assert cluster_init_steps(_host("brew", system="macos"), initialized=False) == ()

    dnf = cluster_init_steps(_host("dnf"), initialized=False)
    assert [step.argv for step in dnf] == [("postgresql-setup", "--initdb")]

    pacman = cluster_init_steps(_host("pacman"), initialized=False)
    assert len(pacman) == 2
    assert pacman[0].argv[:4] == ("install", "-d", "-o", "postgres")
    assert pacman[1].argv == ("initdb", "-D", "/var/lib/postgres/data")
    assert pacman[1].as_postgres is True

    assert cluster_init_steps(_host("dnf"), initialized=True) == ()


def test_service_start_is_idempotent_and_never_stops() -> None:
    systemd = build_plan(
        _host("apt", has_systemd=True),
        target="default",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert [step.argv for step in systemd.start] == [("systemctl", "start", "postgresql")]
    assert systemd.start[0].sudo is True

    sysv = build_plan(
        _host("apt", has_systemd=False),
        target="default",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert [step.argv for step in sysv.start] == [("service", "postgresql", "start")]

    brew = build_plan(
        _host("brew", system="macos", has_systemd=False),
        target="default",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert [step.argv for step in brew.start] == [("brew", "services", "start", "postgresql@16")]
    assert brew.start[0].sudo is False


# --------------------------------------------------------------------------- #
# Whole plans
# --------------------------------------------------------------------------- #


def test_reachable_existing_server_is_only_started_not_reinstalled() -> None:
    plan = build_plan(
        _host("apt"),
        target="default",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert plan.supported is True
    assert plan.install == ()
    assert plan.init == ()
    assert plan.admin == "postgres-os-user"
    assert [step.argv for step in plan.start] == [("systemctl", "start", "postgresql")]


def test_missing_pgvector_installs_only_the_extension_package() -> None:
    plan = build_plan(
        _host("apt"),
        target="default",
        server_present=True,
        pgvector_present=False,
        pg_major=16,
        cluster_initialized=True,
    )
    packages = [arg for step in plan.install for arg in step.argv]
    assert "postgresql" not in packages
    assert "postgresql-16-pgvector" in packages


def test_apt_fresh_plan_defers_pgvector_until_post_install_detection() -> None:
    plan = build_plan(
        _host("apt"),
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is True
    assert plan.deferred_pgvector_major is True
    assert "postgresql" in [arg for step in plan.install for arg in step.argv]
    assert not any("pgvector" in arg for step in plan.install for arg in step.argv)


def test_dnf_fresh_plan_includes_init_and_admin_path() -> None:
    plan = build_plan(
        _host("dnf", distro="fedora"),
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is True
    assert plan.deferred_pgvector_major is False
    assert [step.argv for step in plan.init] == [("postgresql-setup", "--initdb")]
    assert plan.admin == "postgres-os-user"


def test_homebrew_plan_uses_current_user_admin() -> None:
    plan = build_plan(
        _host("brew", system="macos", has_systemd=False),
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is True
    assert plan.admin == "current-user"
    assert plan.install[0].argv == ("brew", "install", "postgresql@16", "pgvector")


def test_loopback_custom_credentials_are_started_but_never_bootstrapped() -> None:
    plan = build_plan(
        _host("apt"),
        target="loopback-machina",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert plan.supported is True
    assert plan.admin == "none"
    assert plan.install == ()
    assert plan.init == ()
    assert [step.argv for step in plan.start] == [("systemctl", "start", "postgresql")]


def test_loopback_custom_credentials_without_a_server_fail_closed() -> None:
    plan = build_plan(
        _host("apt"),
        target="loopback-machina",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is False
    assert plan.reason == MISSING_LOCAL_ACTION


def test_custom_url_plan_fails_closed_with_one_action() -> None:
    plan = build_plan(
        _host("apt"),
        target="custom",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    assert plan.supported is False
    assert plan.reason == CUSTOM_URL_ACTION
    assert plan.install == ()


def test_plan_is_json_serializable_and_keeps_command_details() -> None:
    plan = build_plan(
        _host("apt", distro="ubuntu"),
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=16,
        cluster_initialized=True,
    )
    payload = plan_as_dict(plan)
    encoded = json.dumps(payload)
    assert '"postgresql-16-pgvector"' in encoded
    assert payload["package_manager"] == "apt"
    assert payload["steps"]["install"]
    assert step_as_dict(plan.install[0])["sudo"] is True


# --------------------------------------------------------------------------- #
# Bootstrap safety and persistence
# --------------------------------------------------------------------------- #


def test_choose_role_never_resets_an_existing_machina_role() -> None:
    assert choose_role([], token="deadbeef") == "machina"
    assert choose_role(["machina"], token="deadbeef") == "machina_deadbeef"
    assert choose_role(["machina", "machina_deadbeef"], token="cafebabe") == "machina_cafebabe"


def test_bootstrap_sql_creates_a_safe_role_and_optional_database() -> None:
    sql = bootstrap_sql("machina", "a" * 32, create_database=True)
    assert "CREATE ROLE machina LOGIN SUPERUSER PASSWORD 'aaaaaaaa" in sql
    assert 'CREATE DATABASE "machina" OWNER machina;' in sql

    no_db = bootstrap_sql("machina_deadbeef", "b" * 32, create_database=False)
    assert "CREATE DATABASE" not in no_db


@pytest.mark.parametrize(
    ("role", "password"),
    [
        ("machina; DROP TABLE sessions", "a" * 32),
        ("MACHINA", "a" * 32),
        ("machina", "not-hex"),
        ("machina", "abc"),
    ],
)
def test_bootstrap_sql_rejects_unsafe_input(role: str, password: str) -> None:
    with pytest.raises(ValueError):
        bootstrap_sql(role, password, create_database=True)


def test_admin_psql_commands_use_the_platform_authentication_path() -> None:
    mac = admin_psql_argv(
        _host("brew", system="macos"),
        psql="/opt/homebrew/bin/psql",
        user="alice",
    )
    assert mac is not None
    assert mac[:2] == ("/opt/homebrew/bin/psql", "-X")
    assert "-h" in mac and "127.0.0.1" in mac
    assert mac[-2:] == ("-f", "-")

    root = admin_psql_argv(
        _host("apt", is_root=True),
        psql="/usr/bin/psql",
        user="root",
        is_root=True,
        has_runuser=True,
        has_sudo=False,
    )
    assert root is not None
    assert root[:4] == ("runuser", "-u", "postgres", "--")

    sudo = admin_psql_argv(
        _host("apt"),
        psql="/usr/bin/psql",
        user="alice",
        is_root=False,
        has_runuser=True,
        has_sudo=True,
    )
    assert sudo is not None
    assert sudo[:5] == ("sudo", "-u", "postgres", "--", "/usr/bin/psql")

    no_path = admin_psql_argv(
        _host("apt"),
        psql="/usr/bin/psql",
        user="alice",
        is_root=False,
        has_runuser=False,
        has_sudo=False,
    )
    assert no_path is None


def test_admin_query_uses_c_argument_and_never_a_password() -> None:
    argv = admin_psql_argv(
        _host("dnf"),
        psql="/usr/bin/psql",
        user="alice",
        command="SELECT current_user;",
        has_sudo=True,
    )
    assert argv is not None
    assert argv[-2:] == ("-c", "SELECT current_user;")
    assert "password" not in " ".join(argv).lower()


def test_write_database_url_preserves_other_keys_and_mode_0600(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=keep\nDATABASE_URL=old\n", encoding="utf-8")
    dsn = "postgresql://machina:secret@127.0.0.1:5432/machina"

    write_database_url(env, dsn)

    text = env.read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY=keep" in text
    assert f"DATABASE_URL={dsn}" in text
    assert "DATABASE_URL=old" not in text
    if os.name == "posix":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_write_database_url_creates_a_missing_file_at_mode_0600(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_database_url(env, INSTALLER_DEFAULT_DB_URL)
    assert env.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert env.read_text(encoding="utf-8").strip() == f"DATABASE_URL={INSTALLER_DEFAULT_DB_URL}"


def test_write_database_url_marks_native_managed_databases(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_database_url(
        env, "postgresql://machina:secret@127.0.0.1:5432/machina", native_managed=True
    )
    text = env.read_text(encoding="utf-8")
    assert "MACHINA_DB_MANAGE=0" in text
    if os.name == "posix":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_actions_are_single_sentence_style() -> None:
    assert DOCKER_ACTION.count(".") >= 1
    assert "checklist" not in DOCKER_ACTION.lower()


# --------------------------------------------------------------------------- #
# Executor policy (mocked; no subprocess, no database)
# --------------------------------------------------------------------------- #


def test_ensure_prefers_a_reachable_custom_server_without_installing(monkeypatch) -> None:
    host = _host("apt")
    finalized: list[str] = []
    monkeypatch.setattr(native, "host_now", lambda: host)
    monkeypatch.setattr(native, "_reachable", lambda dsn, timeout=5: True)
    monkeypatch.setattr(
        native,
        "_finalize_reachable",
        lambda _host, dsn, **kwargs: finalized.append(dsn) or dsn,
    )

    dsn = "postgresql://user:secret@db.example.com:5432/machina"
    assert native.ensure(dsn=dsn, env_file=None) == dsn
    assert finalized == [dsn]


def test_ensure_never_touches_an_unreachable_custom_server(monkeypatch) -> None:
    monkeypatch.setattr(native, "host_now", lambda: _host("apt"))
    monkeypatch.setattr(native, "_reachable", lambda dsn, timeout=5: False)
    monkeypatch.setattr(
        native,
        "_finalize_reachable",
        lambda *args, **kwargs: pytest.fail("must not finalize an unreachable custom URL"),
    )

    with pytest.raises(native.NativeProvisionError) as error:
        native.ensure(dsn="postgresql://user:secret@db.example.com:5432/machina")
    assert str(error.value) == CUSTOM_URL_ACTION


def test_ensure_no_install_fails_before_running_a_package_manager(monkeypatch) -> None:
    monkeypatch.setattr(native, "host_now", lambda: _host("apt"))
    monkeypatch.setattr(native, "_reachable", lambda dsn, timeout=5: False)
    monkeypatch.setattr(native, "_find_postgres", lambda host: None)
    monkeypatch.setattr(native, "_server_major", lambda host, postgres=None: None)
    monkeypatch.setattr(native, "_pgvector_present", lambda host, postgres=None: False)
    monkeypatch.setattr(native, "_cluster_initialized", lambda host: True)
    monkeypatch.setattr(native, "_port_open", lambda port, **kwargs: False)
    monkeypatch.setattr(
        native,
        "_run_step",
        lambda *args, **kwargs: pytest.fail("package/start commands must not run"),
    )

    with pytest.raises(native.NativeProvisionError) as error:
        native.ensure(dsn=INSTALLER_DEFAULT_DB_URL, allow_install=False)
    assert "disabled" in str(error.value)


def test_ensure_refuses_to_install_over_an_unreachable_local_listener(monkeypatch) -> None:
    monkeypatch.setattr(native, "host_now", lambda: _host("apt"))
    monkeypatch.setattr(native, "_reachable", lambda dsn, timeout=5: False)
    monkeypatch.setattr(native, "_find_postgres", lambda host: None)
    monkeypatch.setattr(native, "_server_major", lambda host, postgres=None: None)
    monkeypatch.setattr(native, "_pgvector_present", lambda host, postgres=None: False)
    monkeypatch.setattr(native, "_cluster_initialized", lambda host: True)
    monkeypatch.setattr(native, "_port_open", lambda port, **kwargs: True)
    monkeypatch.setattr(
        native,
        "_run_step",
        lambda *args, **kwargs: pytest.fail("must not install over a live listener"),
    )

    with pytest.raises(native.NativeProvisionError) as error:
        native.ensure(dsn=INSTALLER_DEFAULT_DB_URL)
    assert "already listening on 127.0.0.1:5432" in str(error.value)
