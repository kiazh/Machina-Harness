"""The no-subcommand path must reach the UI without importing the full CLI."""

import subprocess
import sys

from machina.entrypoint import _interactive_mode, _version_requested
from machina.ui_launcher import ui_dir


def test_no_arguments_launches_the_ui_directly() -> None:
    assert _interactive_mode([]) == (True, None)


def test_global_mode_is_part_of_the_ui_fast_path() -> None:
    assert _interactive_mode(["--mode", "sandbox"]) == (True, "sandbox")
    assert _interactive_mode(["--mode=full"]) == (True, "full")


def test_subcommands_help_and_unknown_flags_use_the_full_cli() -> None:
    assert _interactive_mode(["chat", "hello"]) == (False, None)
    assert _interactive_mode(["version"]) == (False, None)
    assert _interactive_mode(["--help"]) == (False, None)
    assert _interactive_mode(["--mode", "bogus"]) == (False, None)
    assert _interactive_mode(["--mode"]) == (False, None)


def test_version_is_handled_before_the_full_cli_import() -> None:
    assert _version_requested(["version"])
    assert _version_requested(["--version"])
    assert _version_requested(["-V"])
    assert not _version_requested([])
    assert not _version_requested(["version", "extra"])
    assert not _version_requested(["--help"])


def test_ui_dir_points_at_the_repository_ui_package() -> None:
    assert ui_dir().name == "ui"
    assert (ui_dir() / "src" / "main.ts").is_file()


def test_version_fast_path_stays_import_light() -> None:
    """`machina --version` must not pay for Typer, FastAPI, or the CLI package."""
    code = (
        "import sys\n"
        "sys.argv = ['machina', '--version']\n"
        "from machina.entrypoint import main\n"
        "main()\n"
        "loaded = set(sys.modules)\n"
        "heavy = {'typer', 'fastapi', 'machina.cli', 'machina.gateway'}\n"
        "bad = sorted(heavy & loaded)\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().startswith("Machina v")
