"""Bundled static assets for the hosted browser client.

The frontend source lives in ``web/`` at the repository root and builds into
``machina/web/static`` with Vite. The wheel ships the built files so an
installed Machina serves the app with no Node.js runtime dependency.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["STATIC_DIR", "static_dir"]


def static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


STATIC_DIR = static_dir()
