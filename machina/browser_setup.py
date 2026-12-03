"""Provision and verify the Harness's local browser during full Setup."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from machina.tools.browser import _verify_artifact


async def _smoke_check() -> dict[str, Any]:
    channel = os.environ.get("MACHINA_BROWSER_CHANNEL", "").strip()
    with tempfile.TemporaryDirectory(prefix="machina-browser-setup-") as directory:
        root = Path(directory)
        (root / "index.html").write_text("<h1>Machina browser ready</h1>", encoding="utf-8")
        return await _verify_artifact(
            root,
            [{"action": "assert_text", "selector": "h1", "text": "Machina browser ready"}],
            timeout_ms=8_000,
            channels=(channel or None,),
        )


async def _install_chromium() -> bool:
    args = [sys.executable, "-m", "playwright", "install", "--only-shell"]
    if sys.platform.startswith("linux"):
        args.append("--with-deps")
    args.append("chromium")
    try:
        result = await asyncio.to_thread(subprocess.run, args, timeout=420, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


async def prepare_browser() -> bool:
    report = await _smoke_check()
    if report.get("ok"):
        return True
    if (
        report.get("status") == "unavailable"
        and not os.environ.get("MACHINA_BROWSER_CHANNEL", "").strip()
    ):
        print("Installing the Playwright Chromium headless shell.", flush=True)
        if await _install_chromium():
            report = await _smoke_check()
            if report.get("ok"):
                return True
    print(
        f"Browser verification failed: {report.get('error') or report.get('status')}",
        file=sys.stderr,
    )
    return False


def main() -> int:
    if not asyncio.run(prepare_browser()):
        return 1
    print("Browser verification ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
