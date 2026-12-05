"""Doctor must remain runnable without a live database or harnesses."""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from machina import cli


def test_doctor_imports_node_version_from_the_real_launcher(monkeypatch) -> None:
    monkeypatch.setattr("machina.db.lifecycle.acquire", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("machina.db.lifecycle.release", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cli.db, "connect", AsyncMock())
    monkeypatch.setattr(cli.db, "fetchval", AsyncMock(return_value="PostgreSQL 18.4 test"))
    monkeypatch.setattr(cli.db, "close", AsyncMock())
    monkeypatch.setattr(cli.interop_mod, "detect", lambda: {})

    result = CliRunner().invoke(cli.app, ["doctor"])

    assert result.exit_code == 0, result.output
    assert "Machina Doctor" in result.output
    assert "Node.js:" in result.output
    assert "OpenCLI (optional, signed-in Chrome):" in result.output


@pytest.mark.parametrize("override_key", [None, "DATABASE_URL", "MACHINA_DATABASE_URL"])
def test_setup_initializes_the_effective_database_url(tmp_path, override_key) -> None:
    (tmp_path / "config.yaml").write_text("{}\n")
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://localhost:5432/machina\n")
    updated_dsn = "postgresql://updated.test:5432/machina"
    inherited_dsn = "postgresql://inherited.test:5432/machina"
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"DATABASE_URL", "MACHINA_DATABASE_URL"}
    }
    if override_key:
        env[override_key] = inherited_dsn
    env.update(
        MACHINA_HOME=str(tmp_path),
        MACHINA_ENV_FILE=str(env_file),
        TEST_UPDATED_DSN=updated_dsn,
        TEST_EFFECTIVE_DSN=inherited_dsn if override_key else updated_dsn,
    )

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from unittest.mock import Mock

from typer.testing import CliRunner
from machina.cli import app, maintenance
from machina.db import lifecycle

def verify_dsn(db_url):
    expected = os.environ['TEST_EFFECTIVE_DSN']
    assert db_url is None
    assert maintenance.db.dsn == expected
    assert lifecycle._database_url() == expected

maintenance.init = Mock(side_effect=verify_dsn)
maintenance.typer.prompt = lambda label, default, **_: (
    os.environ['TEST_UPDATED_DSN'] if label.startswith('DATABASE_URL ') else default
)
result = CliRunner().invoke(app, ['setup', '--interop', 'none'], catch_exceptions=False)
assert result.exit_code == 0
maintenance.init.assert_called_once()
""",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert f"DATABASE_URL={updated_dsn}" in env_file.read_text()
