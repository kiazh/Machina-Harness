#!/usr/bin/env python3
"""Render docs/SELF_MODEL.md from machina/core/self_model.py.

Usage:
    python tools/render_self_model.py
    python tools/render_self_model.py --check
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "SELF_MODEL.md"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from machina.core.self_model import render_markdown

    rendered = render_markdown()
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != rendered:
            print(f"{TARGET} is stale; run python tools/render_self_model.py", file=sys.stderr)
            return 1
        print(f"{TARGET} is current")
        return 0
    TARGET.write_text(rendered, encoding="utf-8")
    print(f"wrote {TARGET} ({len(rendered)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
