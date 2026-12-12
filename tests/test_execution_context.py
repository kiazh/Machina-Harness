"""Tool workspace resolution: machina_home is state, not the user's project."""

from __future__ import annotations

from pathlib import Path

from machina.core.config import config
from machina.core.execution_context import configured_workspace


def test_configured_workspace_ignores_machina_home(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setattr(
        config,
        "get",
        lambda key: {
            "workspace_root": "",
            "machina_home": str(home),
        }.get(key, ""),
    )
    monkeypatch.chdir(repo)

    assert configured_workspace() == repo.resolve()


def test_explicit_workspace_root_still_wins(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    pinned = tmp_path / "pinned"
    for path in (home, repo, pinned):
        path.mkdir()
    monkeypatch.setattr(
        config,
        "get",
        lambda key: {
            "workspace_root": str(pinned),
            "machina_home": str(home),
        }.get(key, ""),
    )
    monkeypatch.chdir(repo)

    assert configured_workspace() == pinned.resolve()
