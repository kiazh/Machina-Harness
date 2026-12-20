#!/usr/bin/env python3
"""Deterministic Context OS evaluation runner (no provider, DB, or network).

Usage:
    python tools/eval_context_os.py
    python tools/eval_context_os.py --json
    python tools/eval_context_os.py --out verification/context_os_eval_results.json
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from machina.context_os.eval import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
