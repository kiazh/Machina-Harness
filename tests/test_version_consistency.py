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


def test_distribution_manifests_match_reproducible_artifacts() -> None:
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    from build_distributions import build_npm_launcher, build_setup_source

    source = json.loads((ROOT / "distribution/npm/source.json").read_text(encoding="utf-8"))
    _payload, source_hash = build_setup_source(ROOT)
    assert source["sha256"] == source_hash
    assert f"v{__version__}" in source["url"]
    assert f"machina-setup-source-{__version__}.tar.gz" in source["url"]

    _launcher, launcher_hash = build_npm_launcher(ROOT)
    formula = (ROOT / "distribution/homebrew/machina-harness.rb").read_text(encoding="utf-8")
    assert launcher_hash in formula
    assert f"machina-harness-{__version__}.tgz" in formula
    assert f"/v{__version__}/" in formula


def test_installers_and_readme_pin_the_current_release() -> None:
    shell = (ROOT / "install.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert f"MACHINA_INSTALL_REF:-v{__version__}" in shell
    assert f'else {{ "v{__version__}" }}' in powershell
    assert f"Machina-Harness/v{__version__}/install.sh" in readme
    assert f"Machina-Harness/v{__version__}/install.ps1" in readme


def test_done_event_preserves_a_cancelled_terminal() -> None:
    event = canonical_http_event(
        {"type": "done", "content": "partial", "cancelled": True},
        "session-1",
        "turn-1",
    )

    assert event["type"] == "message.complete"
    assert event["cancelled"] is True
