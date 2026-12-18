"""Desktop approval cards can identify the missing macOS authorization."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS approval card")
def test_desktop_actions_identify_only_the_permission_they_need(tmp_path):
    compiler = shutil.which("swiftc")
    if compiler is None:
        pytest.skip("Swift compiler unavailable")
    client = Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/GatewayClient.swift"
    source = tmp_path / "main.swift"
    source.write_text(
        """
import Foundation

func approval(_ operation: String, _ preview: String) throws -> ResidentApproval {
    let row = [
        "request_id": "request", "session_id": "session", "agent_id": "harness",
        "operation": operation, "target": "", "digest": "digest", "status": "pending",
        "content_preview": preview,
    ]
    return try JSONDecoder().decode(ResidentApproval.self, from: JSONSerialization.data(withJSONObject: row))
}

let sequence = "tool.resident_desktop_run"
let launch = try approval(sequence, #"{"app":"com.google.Chrome","steps":[{"action":"open"}]}"#)
precondition(launch.missingDesktopPermission(accessibility: false, screenRecording: false) == nil)
let read = try approval(sequence, #"{"app":"com.google.Chrome","steps":[{"action":"read"}]}"#)
precondition(read.missingDesktopPermission(accessibility: false, screenRecording: false)?.label == "Screen Recording")
let input = try approval(sequence, #"{"app":"com.google.Chrome","steps":[{"action":"type","text":"query"},{"action":"read"}]}"#)
precondition(input.missingDesktopPermission(accessibility: false, screenRecording: false)?.label == "Accessibility")
precondition(input.missingDesktopPermission(accessibility: true, screenRecording: false)?.label == "Screen Recording")
precondition(input.missingDesktopPermission(accessibility: true, screenRecording: true) == nil)
let press = try approval("tool.resident_desktop_press", #"{"app":"com.google.Chrome","press":"Search"}"#)
precondition(press.missingDesktopPermission(accessibility: false, screenRecording: true)?.label == "Accessibility")
let terminal = try approval("process.exec", "fixture")
precondition(terminal.missingDesktopPermission(accessibility: false, screenRecording: false) == nil)
""",
        encoding="utf-8",
    )
    result = tmp_path / "desktop-permissions"
    subprocess.run(
        [compiler, "-swift-version", "6", str(client), str(source), "-o", str(result)],
        check=True,
        timeout=120,
    )
    subprocess.run([str(result)], check=True, timeout=10)
