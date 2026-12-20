#!/usr/bin/env python3
"""Fixture ``gh`` CLI for ship E2E tests.

Handles only ``gh pr create`` / ``gh pr list`` with deterministic output and
records every invocation's argv to ``$FAKE_GH_LOG`` (JSON lines) so tests can
assert fixed argv and explicit confirmation. No network is accessed.
"""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    argv = sys.argv[1:]
    log_path = os.environ.get("FAKE_GH_LOG", "")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
    if argv[:2] == ["pr", "create"]:
        if os.environ.get("FAKE_GH_FAIL") == "1":
            sys.stderr.write("simulated gh failure\n")
            return 1
        title_idx = argv.index("--title") + 1 if "--title" in argv else -1
        title = argv[title_idx] if 0 < title_idx < len(argv) else "PR"
        if title == "Existing":
            sys.stderr.write("a pull request for branch already exists\n")
            return 1
        sys.stdout.write("https://github.com/example/repo/pull/42\n")
        return 0
    if argv[:2] == ["pr", "list"]:
        sys.stdout.write("https://github.com/example/repo/pull/42\n")
        return 0
    sys.stderr.write(f"unsupported fake gh invocation: {argv}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
