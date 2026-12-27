"""Universal live-app benchmark contracts: selectors, specs, receipts, and CLI."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "maki" / "bench" / "live_apps.py"
_spec = importlib.util.spec_from_file_location("maki_live_apps_bench", MODULE_PATH)
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


FAKE_DRIVER = r"""#!__PYTHON__
import ast
import json
import os
import sys
from pathlib import Path

raw = sys.argv[1:]
headed = "--headed" in raw
if headed:
    raw.remove("--headed")
session = None
if "--session" in raw:
    idx = raw.index("--session")
    del raw[idx:idx + 2]
stdin = sys.stdin.read() if "--stdin" in raw else ""
state_path = Path(os.environ["LIVE_FAKE_STATE"])
log_path = Path(os.environ["LIVE_FAKE_LOG"])
state = json.loads(state_path.read_text()) if state_path.exists() else {}


def get(name, default=""):
    if name in raw:
        idx = raw.index(name)
        if idx + 1 < len(raw):
            return raw[idx + 1]
    return default


def save():
    state_path.write_text(json.dumps(state))


def log(command, args, stdin_text=""):
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "command": command,
            "args": args,
            "stdin": stdin_text,
            "headed": headed,
        }) + "\n")


def ok(data=None):
    print(json.dumps({"ok": True, "data": data if data is not None else {}}))


def fail(message):
    print(json.dumps({"ok": False, "error": {"code": "TEST_FAILURE", "message": message}}))


command = raw[0] if raw else ""
args = raw[1:]
log(command, args, stdin)
state.setdefault("launch", 0)
state.setdefault("calc", "")
state.setdefault("display", "0")
state.setdefault("message", "")
state.setdefault("sent", [])
state.setdefault("font", "Helvetica")
state.setdefault("bold", "0")
state.setdefault("scroll", 0)
state.setdefault("windows", False)
state.setdefault("snap", 0)
state.setdefault("refs", {})
state.setdefault("focus", "")

DIGITS = set("0123456789")
OPS = {
    "Multiply": "*",
    "Divide": "/",
    "Add": "+",
    "Subtract": "-",
    "Point": ".",
}

if command == "launch":
    state["launch"] += 1
    state["windows"] = True
    if args and args[0] == "com.apple.MobileSMS":
        state["window_title"] = "Messages"
    elif args and "Discord" in args[0]:
        state["window_title"] = "@Jordan - Discord"
    else:
        state["window_title"] = "FakeApp"
    save()
    ok({"app": args[0] if args else "FakeApp"})
elif command == "list-apps":
    save()
    ok({"apps": [
        {"name": "FakeApp", "bundle_id": "com.example.FakeApp", "pid": 123, "presentation": "foreground"},
        {"name": "Helper", "bundle_id": "com.example.helper", "pid": 124, "presentation": "background"},
    ]})
elif command == "list-windows":
    save()
    if not state["windows"]:
        ok([])
    else:
        ok([{
            "app_name": "FakeApp",
            "title": state["window_title"],
            "visible": True,
            "is_focused": True,
            "bounds": {"x": 1, "y": 2, "width": 300, "height": 200},
        }])
elif command == "snapshot":
    snap = state["snap"] + 1
    state["snap"] = snap
    prefix = f"@s{snap}:e"
    controls = []

    def add(role, label, value="", actions=None):
        ref = f"{prefix}{len(controls) + 1}"
        item = {
            "role": role,
            "name": label,
            "value": value,
            "ref_id": ref,
            "available_actions": list(actions or []),
        }
        controls.append(item)
        state["refs"][ref] = label

    buttons = ["All Clear", "7", "8", "9", "4", "5", "6", "1", "2", "3", "0", "Point"]
    buttons += ["Divide", "Multiply", "Add", "Subtract", "Equals"]
    for label in buttons:
        add("button", label, "", ["Click", "SetFocus"])
    add("statictext", state["display"], state["display"], [])
    add("statictext", "Alex❤️, Unread, Pinned", "", ["Click", "Scroll"])
    add("textfield", "Message", state["message"], ["Click", "SetValue", "SetFocus"])
    add("textfield", "Message @Jordan", state["message"], ["Click", "SetValue", "SetFocus"])
    add("combobox", "Font", state["font"], ["Click", "Select", "SetFocus"])
    add("checkbox", "Bold", state["bold"], ["Click", "Toggle", "SetFocus"])
    add("scrollarea", "Scroll Area", "", ["Scroll"])
    add("button", "Open conversation with Jordan", "", ["Click", "SetFocus"])
    for sent in state["sent"]:
        add("statictext", sent, sent, [])
    tree = {"role": "window", "name": state["window_title"], "children": controls}
    save()
    ok({
        "app": get("--app", "FakeApp"),
        "snapshot_id": f"s{snap}",
        "ref_count": len(controls),
        "complete": True,
        "tree": tree,
    })
elif command in {"click", "focus", "clear", "toggle", "check", "uncheck", "scroll-to", "double-click", "right-click"}:
    ref = args[0]
    label = state["refs"].get(ref)
    if label is None:
        save()
        fail(f"stale ref {ref}")
    elif command == "click":
        if label == "All Clear":
            state["calc"] = ""
            state["display"] = "0"
        elif label == "Equals":
            node = ast.parse(state["calc"], mode="eval")
            def ev(expr):
                if isinstance(expr, ast.Expression):
                    return ev(expr.body)
                if isinstance(expr, ast.Constant):
                    return expr.value
                if isinstance(expr, ast.UnaryOp):
                    val = ev(expr.operand)
                    return val if isinstance(expr.op, ast.UAdd) else -val
                left, right = ev(expr.left), ev(expr.right)
                if isinstance(expr.op, ast.Add):
                    return left + right
                if isinstance(expr.op, ast.Sub):
                    return left - right
                if isinstance(expr.op, ast.Mult):
                    return left * right
                return left / right
            value = ev(node)
            text = str(int(value)) if float(value).is_integer() else str(value)
            state["display"] = bench_display(text)
            state["calc"] = ""
        elif label in DIGITS or label in OPS:
            char = label if label in DIGITS else OPS[label]
            state["calc"] += char
            state["display"] = state["calc"]
        elif label.startswith("Alex"):
            state["focus"] = "Alex"
        elif label.startswith("Open conversation"):
            state["window_title"] = "@Jordan - Discord"
    elif command == "toggle":
        if label == "Bold":
            state["bold"] = "0" if state["bold"] == "1" else "1"
    elif command == "check":
        if label == "Bold":
            state["bold"] = "1"
    elif command == "uncheck":
        if label == "Bold":
            state["bold"] = "0"
    elif command == "focus":
        state["focus"] = label
    save()
    ok()
elif command in {"type", "set-value"}:
    ref = args[0]
    label = state["refs"].get(ref)
    if label is None:
        save()
        fail(f"stale ref {ref}")
    else:
        if command == "set-value":
            state["message"] = stdin
        else:
            state["message"] = state.get("message", "") + stdin
        save()
        ok()
elif command == "select":
    ref, option = args[0], args[1]
    label = state["refs"].get(ref)
    if label is None:
        save()
        fail(f"stale ref {ref}")
    else:
        if label == "Font":
            state["font"] = option
        save()
        ok()
elif command == "scroll":
    state["scroll"] += int(get("--amount", "3")) * (-1 if get("--direction", "down") == "up" else 1)
    save()
    ok()
elif command == "press":
    if args and args[0] == "return" and state["message"]:
        state["sent"].append(state["message"])
        state["message"] = ""
    save()
    ok()
elif command == "wait":
    save()
    ok()
elif command == "screenshot":
    path = Path(args[-1])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    save()
    ok({"path": str(path)})
else:
    save()
    ok()
"""


def bench_display(text: str) -> str:
    value = str(text or "").strip()
    if value.lstrip("-").isdigit():
        return f"{int(value):,}"
    return value


def _install_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    executable = tmp_path / "agent-desktop"
    script = FAKE_DRIVER.replace("__PYTHON__", sys.executable)
    # The fake driver embeds a tiny display helper so it needs no imports from the test.
    helper = (
        "\ndef bench_display(text):\n"
        "    value = str(text or '').strip()\n"
        "    if value.lstrip('-').isdigit():\n"
        "        return f'{int(value):,}'\n"
        "    return value\n"
    )
    script = script.replace("\nraw = sys.argv[1:]", helper + "\nraw = sys.argv[1:]")
    executable.write_text(script, encoding="utf-8")
    executable.chmod(0o755)
    state = tmp_path / "state.json"
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("LIVE_FAKE_STATE", str(state))
    monkeypatch.setenv("LIVE_FAKE_LOG", str(log))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "0")
    return executable, state, log


def _calls(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def test_selector_matching_templates_and_number_display(monkeypatch):
    element = {
        "role": "button",
        "name": "All Clear",
        "value": "",
        "actions": ["Click", "SetFocus"],
        "ref": "@s1:e1",
        "enabled": True,
    }
    assert bench._matches(element, {"role": "button", "name": "all clear", "clickable": True})
    assert bench._matches(element, {"name_regex": "clear$", "actionable": True})
    assert not bench._matches(element, {"role": "textfield"})
    assert not bench._matches(element, {"name": "Clear"})
    assert not bench._matches(element, {"clickable": True, "enabled": False})
    assert bench._matches(element, {"enabled": True})
    monkeypatch.setenv("LIVE_APP_TEST_SUFFIX", "world")
    rendered = bench._render_templates(
        {"text": "hello {{who}} {{env:LIVE_APP_TEST_SUFFIX}} {{timestamp}} {{uuid}}"},
        {"who": "there", "__timestamp__": "123", "__uuid__": "fixed"},
    )
    assert rendered == {"text": "hello there world 123 fixed"}
    with pytest.raises(bench.ActionFailed, match="unknown template variable"):
        bench._render_templates("{{missing}}", {})
    assert bench._display_number("1019") == "1,019"
    assert bench._display_number("1,019") == "1,019"
    assert bench._display_number("2.5") == "2.5"
    assert bench.slug("Calculator / 47*19") == "calculator-47-19"
    assert bench._eval_expression("47*19+126") == 1019
    assert bench._format_result(bench._eval_expression("5/2")) == "2.5"
    for unsafe in ("__import__('os').system('true')", "2**10", "open('/etc/passwd')"):
        with pytest.raises(bench.ActionFailed):
            bench._eval_expression(unsafe)


def test_calculator_spec_runs_through_headed_real_control(tmp_path, monkeypatch):
    binary, _state, log = _install_fake(tmp_path, monkeypatch)
    runner = bench.LiveAppRunner(str(binary), headed=True)
    spec = bench.calculator_spec("com.apple.calculator", "47*19+126")
    assert spec["expected"] == "1,019"
    out_dir = tmp_path / "out"
    report = bench.run_spec(spec, runner, out_dir)
    assert report["pass"] is True, report["error"]
    assert report["first_try"] is True
    assert report["headed"] is True
    assert report["tokens"] == report["model_tokens"] == report["retries"] == 0
    assert report["actions"] >= 15 and report["snapshots"] >= 1
    assert all(step["ok"] for step in report["steps"])
    assert len(report["steps"]) == len(spec["steps"])
    screenshot = out_dir / "calculator-47-19-126.png"
    assert screenshot.exists()
    calls = _calls(log)
    assert calls and all(call["headed"] for call in calls)
    assert any(call["command"] == "click" for call in calls)
    assert any(call["command"] == "screenshot" for call in calls)
    assert report["spec"]["name"] == "calculator-47*19+126"


def test_generic_spec_drives_arbitrary_controls_and_verifies(tmp_path, monkeypatch):
    binary, _state, log = _install_fake(tmp_path, monkeypatch)
    runner = bench.LiveAppRunner(str(binary), headed=True)
    spec = {
        "name": "Generic / Controls",
        "app": "com.example.FakeApp",
        "variables": {"greeting": "hello"},
        "steps": [
            {"op": "launch", "program": "com.example.FakeApp", "activate": True},
            {"op": "assert_window", "title_contains": "FakeApp", "timeout_ms": 1000},
            {"op": "assert_controls", "min_count": 5, "timeout_ms": 1000},
            {
                "op": "set_value",
                "role": "textfield",
                "name": "Message",
                "text": "{{greeting}} {{suffix}}",
            },
            {
                "op": "verify_value",
                "role": "textfield",
                "name": "Message",
                "expected": "hello world",
            },
            {"op": "wait_text", "text": "hello world", "min_count": 1, "timeout_ms": 1000},
            {"op": "select", "role": "combobox", "name": "Font", "text": "Arial"},
            {"op": "verify_value", "role": "combobox", "name": "Font", "expected": "Arial"},
            {"op": "check", "role": "checkbox", "name": "Bold"},
            {"op": "verify_value", "role": "checkbox", "name": "Bold", "expected": "1"},
            {"op": "uncheck", "role": "checkbox", "name": "Bold"},
            {"op": "verify_value", "role": "checkbox", "name": "Bold", "expected": "0"},
            {
                "op": "scroll",
                "role": "scrollarea",
                "name": "Scroll Area",
                "direction": "up",
                "amount": 4,
            },
            {"op": "press", "combo": "return"},
            {"op": "screenshot", "path": "generic.png"},
        ],
    }
    out_dir = tmp_path / "out"
    report = bench.run_spec(spec, runner, out_dir, variables={"suffix": "world"})
    assert report["pass"] is True, report["error"]
    assert report["scenario"] == "generic-controls"
    assert report["error"] == ""
    assert report["tokens"] == 0 and report["retries"] == 0
    assert (out_dir / "generic.png").exists()
    assert all(step["ok"] for step in report["steps"])
    calls = _calls(log)
    by_command: dict[str, list[dict]] = {}
    for call in calls:
        by_command.setdefault(call["command"], []).append(call)
    assert by_command["set-value"][0]["stdin"] == "hello world"
    assert by_command["select"][0]["args"][1] == "Arial"
    assert len(by_command["check"]) == 1 and len(by_command["uncheck"]) == 1
    scroll_args = by_command["scroll"][0]["args"]
    assert "--direction" in scroll_args and "up" in scroll_args
    assert "--amount" in scroll_args and "4" in scroll_args
    assert by_command["press"][0]["args"][:2] == ["return", "--app"]
    assert "com.example.FakeApp" in by_command["press"][0]["args"]


def test_message_mode_sends_and_verifies_a_real_bubble(tmp_path, monkeypatch):
    binary, _state, log = _install_fake(tmp_path, monkeypatch)
    runner = bench.LiveAppRunner(str(binary), headed=True)
    out_dir = tmp_path / "out"
    report = bench.run_message("com.apple.MobileSMS", "Alex", "hi from bench", runner, out_dir)
    assert report["pass"] is True, report["error"]
    assert report["verified_text_count"] > report["baseline_text_count"]
    assert report["headed"] is True
    assert Path(report["screenshot"]).exists()
    assert report["spec"]["name"] == "message-alex"
    calls = _calls(log)
    assert any(call["command"] == "type" and call["stdin"] == "hi from bench" for call in calls)
    assert any(
        call["command"] == "press" and call["args"][:2] == ["return", "--app"] for call in calls
    )


def test_failed_spec_reports_the_step_and_selector(tmp_path, monkeypatch):
    binary, _state, _log = _install_fake(tmp_path, monkeypatch)
    runner = bench.LiveAppRunner(str(binary), headed=True)
    report = bench.run_spec(
        {
            "name": "broken",
            "app": "com.example.FakeApp",
            "steps": [
                {"op": "launch", "program": "com.example.FakeApp"},
                {"op": "click", "role": "button", "name": "Does Not Exist", "timeout_ms": 150},
            ],
        },
        runner,
        tmp_path / "out",
    )
    assert report["pass"] is False
    assert "selector not found" in report["error"]
    assert report["steps"][-1]["ok"] is False
    assert report["steps"][-1]["op"] == "click"


def test_cli_smoke_inspect_list_and_spec_are_app_agnostic(tmp_path, monkeypatch, capsys):
    binary, _state, _log = _install_fake(tmp_path, monkeypatch)
    out_dir = tmp_path / "out"

    assert (
        bench.main(
            [
                "smoke",
                "--app",
                "com.example.AnyApp",
                "--binary",
                str(binary),
                "--out",
                str(out_dir),
                "--timeout-ms",
                "1000",
            ]
        )
        == 0
    )
    smoke = json.loads(capsys.readouterr().out)
    assert smoke["pass"] is True and smoke["mode"] == "smoke"
    assert Path(smoke["report"]["latest"]).exists()
    assert any(step["op"] == "screenshot" for step in smoke["steps"])

    assert (
        bench.main(
            [
                "inspect",
                "--app",
                "com.example.AnyApp",
                "--binary",
                str(binary),
                "--out",
                str(out_dir),
                "--spec-out",
                str(tmp_path / "starter.json"),
            ]
        )
        == 0
    )
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["control_count"] > 0
    assert inspected["spec_template"]["app"] == "com.example.AnyApp"
    assert json.loads((tmp_path / "starter.json").read_text())["steps"][0]["op"] == "launch"

    assert (
        bench.main(
            [
                "list",
                "--json",
                "--binary",
                str(binary),
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )
    listed = json.loads(capsys.readouterr().out)
    assert [app["bundle_id"] for app in listed["running"]] == ["com.example.FakeApp"]

    spec_path = tmp_path / "task.json"
    spec_path.write_text(
        json.dumps(
            {
                "name": "cli-spec",
                "app": "com.example.FakeApp",
                "steps": [
                    {"op": "launch", "program": "com.example.FakeApp"},
                    {
                        "op": "click",
                        "role": "button",
                        "name_contains": "Open conversation with Jordan",
                    },
                    {"op": "assert_window", "title_contains": "Jordan", "timeout_ms": 1000},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        bench.main(
            [
                "spec",
                "--spec",
                str(spec_path),
                "--binary",
                str(binary),
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )
    ran = json.loads(capsys.readouterr().out)
    assert ran["pass"] is True and ran["mode"] == "spec"
