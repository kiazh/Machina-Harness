"""Persistent MakiInput helper client and fast live-app action paths."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "maki" / "bench" / "live_apps.py"
_spec = importlib.util.spec_from_file_location("maki_live_apps_fast_test", MODULE_PATH)
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

from machina.tools.fast_input import FastInput, default_fast_input  # noqa: E402

FAKE_HELPER = r"""#!__PYTHON__
import json
import os
import sys
from pathlib import Path

log = Path(os.environ["FAKE_FAST_LOG"])
log.parent.mkdir(parents=True, exist_ok=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    request = json.loads(line)
    entry = {"pid": os.getpid(), "request": request}
    if request.get("action") == "frontmost":
        entry["outcome"] = "ok"
        reply = {"outcome": "ok", "name": "FakeApp", "bundle_id": "com.example.FakeApp"}
    elif request.get("chord") == "boguskey":
        entry["outcome"] = "unavailable"
        reply = {"outcome": "unavailable", "detail": "unknown key"}
    else:
        entry["outcome"] = "ok"
        reply = {"outcome": "ok"}
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
    print(json.dumps(reply), flush=True)
"""

FAKE_AGENT_DESKTOP = r"""#!__PYTHON__
import json
import os
import sys
from pathlib import Path

raw = sys.argv[1:]
if "--headed" in raw:
    raw.remove("--headed")
cmd = raw[0] if raw else ""
log = Path(os.environ["LIVE_FAST_DRIVER_LOG"])
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"cmd": cmd, "argv": raw}) + "\n")
if cmd == "launch":
    print(json.dumps({"ok": True, "data": {
        "app": "FakeApp",
        "window": {"id": "w-fake-1", "app_name": "FakeApp", "title": "FakeApp",
                   "visible": True, "is_focused": True,
                   "bounds": {"x": 0, "y": 0, "width": 400, "height": 300}},
    }}))
elif cmd == "list-windows":
    print(json.dumps({"ok": True, "data": [{
        "id": "w-fake-1", "app_name": "FakeApp", "title": "FakeApp",
        "visible": True, "is_focused": True,
        "bounds": {"x": 0, "y": 0, "width": 400, "height": 300},
    }]}))
elif cmd == "snapshot":
    tree = {"role": "window", "name": "FakeApp", "children": [
        {"role": "button", "name": "Go", "ref_id": "@s1:e1",
         "available_actions": ["Click"],
         "bounds": {"x": 100, "y": 100, "width": 20, "height": 20}},
        {"role": "textfield", "name": "Name", "ref_id": "@s1:e2",
         "available_actions": ["SetValue", "SetFocus"], "value": "",
         "bounds": {"x": 10, "y": 10, "width": 100, "height": 20}},
        {"role": "statictext", "name": "Ready", "value": "Ready"},
    ]}
    print(json.dumps({"ok": True, "data": {
        "app": "FakeApp", "snapshot_id": "s1", "ref_count": 2,
        "complete": True, "tree": tree,
    }}))
else:
    print(json.dumps({"ok": True, "data": {}}))
"""


def _write_executable(path: Path, source: str) -> Path:
    if sys.platform == "win32":
        py_path = path.with_suffix(".py")
        py_path.write_text(source.replace("__PYTHON__", sys.executable), encoding="utf-8")
        cmd_path = path.with_suffix(".cmd")
        cmd_path.write_text(f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n', encoding="utf-8")
        return cmd_path
    path.write_text(source.replace("__PYTHON__", sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


def _json_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_fast_input_reuses_one_persistent_helper(tmp_path, monkeypatch):
    helper = _write_executable(tmp_path / "MakiInput", FAKE_HELPER)
    log = tmp_path / "fast.jsonl"
    monkeypatch.setenv("FAKE_FAST_LOG", str(log))
    monkeypatch.setenv("MACHINA_MAKI_INPUT", str(helper))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    client = FastInput()
    assert client.available is True
    assert client.click(10.0, 20.0) is True
    assert client.type_text("hello") is True
    assert client.key("return") is True
    assert client.key("boguskey") is False
    assert client.move(5, 6) is True
    assert client.is_frontmost("FakeApp") is True
    assert client.is_frontmost("com.example.FakeApp") is True
    assert client.is_frontmost("OtherApp") is False
    client.close()
    rows = _json_lines(log)
    assert [row["outcome"] for row in rows] == [
        "ok",
        "ok",
        "ok",
        "unavailable",
        "ok",
        "ok",
        "ok",
        "ok",
    ]
    assert len({row["pid"] for row in rows}) == 1, "all calls must reuse one helper process"
    assert rows[0]["request"] == {"action": "global_click", "x": 10.0, "y": 20.0, "count": 1}
    assert rows[1]["request"] == {"action": "global_type", "text": "hello"}
    assert rows[2]["request"] == {"action": "global_key", "chord": "return"}
    assert rows[4]["request"]["action"] == "global_move"
    assert [row["request"] for row in rows[5:]] == [{"action": "frontmost"}] * 3


def test_fast_input_honors_disable_switch_and_default_singleton(tmp_path, monkeypatch):
    helper = _write_executable(tmp_path / "MakiInput", FAKE_HELPER)
    monkeypatch.setenv("FAKE_FAST_LOG", str(tmp_path / "fast.jsonl"))
    monkeypatch.setenv("MACHINA_MAKI_INPUT", str(helper))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "0")
    disabled = FastInput()
    assert disabled.available is False
    assert disabled.key("return") is False
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    first = default_fast_input()
    assert first.key("return") is True
    second = default_fast_input()
    assert first is second
    first.close()


def test_live_apps_uses_fast_bounds_actions_and_skips_slow_driver_calls(tmp_path, monkeypatch):
    helper = _write_executable(tmp_path / "MakiInput", FAKE_HELPER)
    driver = _write_executable(tmp_path / "agent-desktop", FAKE_AGENT_DESKTOP)
    fast_log = tmp_path / "fast.jsonl"
    driver_log = tmp_path / "driver.jsonl"
    monkeypatch.setenv("FAKE_FAST_LOG", str(fast_log))
    monkeypatch.setenv("LIVE_FAST_DRIVER_LOG", str(driver_log))
    monkeypatch.setenv("MACHINA_MAKI_INPUT", str(helper))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    runner = bench.LiveAppRunner(str(driver), headed=True)
    try:
        report = bench.run_spec(
            {
                "name": "fast-app",
                "app": "FakeApp",
                "steps": [
                    {"op": "launch", "program": "FakeApp", "activate": True},
                    {"op": "ensure_window", "timeout_ms": 1000},
                    {"op": "click", "role": "button", "name": "Go"},
                    {
                        "op": "type",
                        "role": "textfield",
                        "name": "Name",
                        "text": "hello",
                        "reuse_snapshot": True,
                    },
                    {"op": "press", "combo": "return"},
                    {"op": "assert_controls", "min_count": 2, "skeleton": True},
                ],
            },
            runner,
            tmp_path / "out",
        )
    finally:
        runner.close()
    assert report["pass"] is True, report["error"]
    driver_cmds = [row["cmd"] for row in _json_lines(driver_log)]
    assert "click" not in driver_cmds
    assert "type" not in driver_cmds
    assert "press" not in driver_cmds
    snapshot_calls = [row["argv"] for row in _json_lines(driver_log) if row["cmd"] == "snapshot"]
    assert all("--include-bounds" in argv for argv in snapshot_calls)
    # One fresh snapshot for click, one cached lookup (no snapshot) for type,
    # then one snapshot for assert_controls.
    assert len(snapshot_calls) == 2
    assert any("--skeleton" in argv for argv in snapshot_calls)
    fast_rows = [row["request"] for row in _json_lines(fast_log)]
    clicks = [row for row in fast_rows if row["action"] == "global_click"]
    assert [(row["x"], row["y"]) for row in clicks] == [(110.0, 110.0), (60.0, 20.0)]
    assert {"action": "global_type", "text": "hello"} in fast_rows
    assert {"action": "global_key", "chord": "return"} in fast_rows
    fast_actions = [action for action in report["action_log"] if action.get("fast")]
    assert [action["command"] for action in fast_actions] == ["click", "type", "press"]


def test_fast_input_windows_ps1_discovery_and_argv(tmp_path, monkeypatch):
    import machina.tools.fast_input as fi

    monkeypatch.delenv("MACHINA_MAKI_INPUT", raising=False)
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(fi.sys, "platform", "win32")

    assert fi.fast_input_enabled() is True
    discovered = fi._helper_path()
    assert discovered is not None
    assert discovered.name == "MakiInput.ps1"
    assert discovered.is_file()

    monkeypatch.setattr(
        fi.shutil,
        "which",
        lambda name: (
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            if name == "powershell.exe"
            else None
        ),
    )
    argv = fi._helper_argv(discovered)
    assert argv[-3:] == ["-File", str(discovered), "-Server"]
    assert "-NoProfile" in argv
    assert "-NonInteractive" in argv

    # Non-executable .ps1 file must still be recognized as usable on Windows.
    ps1 = tmp_path / "MakiInput.ps1"
    ps1.write_text("# stub\n", encoding="utf-8")
    ps1.chmod(0o644)
    client = fi.FastInput(ps1)
    assert client.available is True


def test_fast_input_timeout_recovers_cleanly_without_select(tmp_path, monkeypatch):
    hanging = _write_executable(
        tmp_path / "HangingInput",
        "#!__PYTHON__\nimport sys, time\nfor _ in sys.stdin:\n    time.sleep(5)\n",
    )
    monkeypatch.setenv("MACHINA_MAKI_INPUT", str(hanging))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    client = FastInput(hanging, timeout=0.15)
    try:
        assert client.click(1.0, 2.0) is False
        assert client._proc is None  # timed-out helper was killed and cleared
    finally:
        client.close()


def test_windows_maki_input_ps1_supports_full_maki_action_contract():
    ps1 = (ROOT / "maki" / "native" / "windows" / "MakiInput.ps1").read_text(encoding="utf-8")
    for required_action in (
        '"open"',
        '"navigate"',
        '"key"',
        '"type"',
        '"move"',
        '"click"',
        '"scroll"',
        '"read"',
        '"frontmost"',
        '"global_move"',
        '"global_click"',
        '"global_type"',
        '"global_key"',
        '"global_scroll"',
        '"capture_bmp"',
        '"capture_jpeg"',
        '"paint_batch"',
    ):
        assert required_action in ps1, f"MakiInput.ps1 missing {required_action}"
    assert "RIGHTDOWN" in ps1 and "RIGHTUP" in ps1 and "HWHEEL" in ps1
    assert "SetProcessDpiAwarenessContext" in ps1 and "SetProcessDPIAware" in ps1
    assert "$request.actions" in ps1 and "elapsedMs" in ps1 and "count = $done" in ps1
    assert ps1.count("{") == ps1.count("}"), "unbalanced braces in MakiInput.ps1"
