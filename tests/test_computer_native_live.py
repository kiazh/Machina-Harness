"""Opt-in check against a real accessibility driver and an owned macOS window."""

from __future__ import annotations

import asyncio
import os
import plistlib
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from machina.core.exceptions import ToolError
from machina.tools.agents import current_session_id
from machina.tools.computer import computer

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.getenv("MACHINA_TEST_NATIVE_DESKTOP") != "1",
    reason="requires an interactive macOS desktop, Accessibility consent, and explicit opt-in",
)


@pytest.mark.asyncio
async def test_observe_and_click_a_real_macos_control(tmp_path):
    contents = tmp_path / "MakiDesktopFixture.app" / "Contents"
    executable = contents / "MacOS" / "MakiDesktopFixture"
    executable.parent.mkdir(parents=True)
    bundle = f"com.machina.desktop-fixture.{uuid.uuid4().hex}"
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": bundle,
                "CFBundleExecutable": executable.name,
                "CFBundleName": executable.name,
                "CFBundlePackageType": "APPL",
            }
        )
    )
    source = Path(__file__).with_name("fixtures") / "MakiDesktopFixture.swift"
    subprocess.run(
        ["swiftc", "-parse-as-library", str(source), "-o", str(executable)],
        check=True,
        timeout=30,
    )
    marker = tmp_path / "clicked.txt"
    process = await asyncio.create_subprocess_exec(
        str(executable), env={**os.environ, "MAKI_FIXTURE_MARKER": str(marker)}
    )
    token = current_session_id.set(uuid.uuid4())
    try:
        async with asyncio.timeout(10):
            while True:
                try:
                    observation = await computer("observe", app=bundle)
                except ToolError:
                    observation = ""
                ref = re.search(r"^(@\S+) .*Record fixture click", observation, re.MULTILINE)
                if ref is not None:
                    break
                await asyncio.sleep(0.15)
        other_worker = current_session_id.set(uuid.uuid4())
        try:
            with pytest.raises(ToolError, match="observe.*fresh"):
                await computer("click", ref=ref.group(1))
            assert not marker.exists()
        finally:
            current_session_id.reset(other_worker)
        assert await computer("click", ref=ref.group(1)) == "clicked"
        async with asyncio.timeout(2):
            while not marker.exists():
                await asyncio.sleep(0.05)
        assert marker.read_text(encoding="utf-8") == "verified\n"
    finally:
        current_session_id.reset(token)
        if process.returncode is None:
            process.kill()
        await process.wait()
