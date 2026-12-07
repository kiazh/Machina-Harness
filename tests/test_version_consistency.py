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


def test_done_event_preserves_a_cancelled_terminal() -> None:
    event = canonical_http_event(
        {"type": "done", "content": "partial", "cancelled": True},
        "session-1",
        "turn-1",
    )

    assert event["type"] == "message.complete"
    assert event["cancelled"] is True
