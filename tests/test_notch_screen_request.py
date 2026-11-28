import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS screen request")
def test_native_screen_request_understands_explicit_requests_only(tmp_path):
    swiftc = shutil.which("swiftc")
    if swiftc is None:
        pytest.skip("Swift compiler unavailable")
    source = Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/ScreenRequest.swift"
    fixture = tmp_path / "main.swift"
    fixture.write_text(
        """
precondition(ScreenRequest.classify("Maki, can you see my screen right now?") == .describe)
precondition(ScreenRequest.classify("What’s on my screen?") == .describe)
precondition(ScreenRequest.classify("Hey Maki, could you please read the text from my screen for me?") == .readText)
precondition(ScreenRequest.classify("Read my screen!") == .readText)
precondition(ScreenRequest.classify("Please take a look at my screen and tell me which tab is open.") == .describe)
precondition(ScreenRequest.classify("Read the text on my screen and tell me the exact error.") == .readText)
precondition(ScreenRequest.classify("Don't look at my screen.") == nil)
precondition(ScreenRequest.classify("Do not read my screen and tell me the error.") == nil)
precondition(ScreenRequest.classify("What do I say if I want to ask you to see my screen?") == nil)
precondition(ScreenRequest.classify("“Look at my screen”") == nil)
precondition(ScreenRequest.classify("Can you see my screen if I allow it?") == nil)
""",
        encoding="utf-8",
    )
    result = tmp_path / "screen-request"
    subprocess.run(
        [swiftc, str(source), str(fixture), "-o", str(result)], check=True, timeout=30
    )
    subprocess.run([str(result)], check=True, timeout=10)
