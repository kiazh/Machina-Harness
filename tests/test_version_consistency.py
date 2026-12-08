"""Release metadata and protocol fields stay consistent."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from machina import __version__
from machina.protocol import canonical_http_event

ROOT = Path(__file__).resolve().parents[1]


def test_version_is_identical_across_release_surfaces() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ui = json.loads((ROOT / "ui/package.json").read_text(encoding="utf-8"))
    npm = json.loads((ROOT / "distribution/npm/package.json").read_text(encoding="utf-8"))

    assert project["project"]["version"] == __version__
    assert ui["version"] == __version__
    assert npm["version"] == __version__


def test_distribution_manifests_pin_the_published_release() -> None:
    import re

    source = json.loads((ROOT / "distribution/npm/source.json").read_text(encoding="utf-8"))
    assert f"v{__version__}" in source["url"]
    assert f"machina-setup-source-{__version__}.tar.gz" in source["url"]
    assert re.fullmatch(r"[0-9a-f]{64}", source["sha256"])

    formula = (ROOT / "distribution/homebrew/machina.rb").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}", re.search(r'sha256 "([0-9a-f]{64})"', formula).group(1))
    assert f"machina-harness-{__version__}.tgz" in formula
    assert f"/v{__version__}/" in formula
    assert "class Machina < Formula" in formula


def test_source_installers_track_main_for_everyone() -> None:
    shell = (ROOT / "install.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert 'MACHINA_INSTALL_REF:-main' in shell
    assert 'else { "main" }' in powershell
    assert "Machina-Harness/main/install.sh" in readme
    assert "Machina-Harness/main/install.ps1" in readme
    # Main installs must not keep a stale release pin, or launch-time
    # auto-update would refuse every new commit.
    assert "MACHINA_UPDATE_ALLOW_UNPINNED" in shell
    assert "MACHINA_UPDATE_ALLOW_UNPINNED" in powershell


def test_done_event_preserves_a_cancelled_terminal() -> None:
    event = canonical_http_event(
        {"type": "done", "content": "partial", "cancelled": True},
        "session-1",
        "turn-1",
    )

    assert event["type"] == "message.complete"
    assert event["cancelled"] is True
