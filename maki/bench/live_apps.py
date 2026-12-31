#!/usr/bin/env python3
"""Universal live-app control benchmarks for Maki.

Unlike the deterministic web fixtures in ``dexterity.py``, this runner talks to
real installed applications through the same ``agent-desktop`` accessibility
backend Maki's ``computer`` tool uses.  There is no per-app code path: a
benchmark is an ordered JSON spec of app-relative operations (launch, click,
focus, type, set_value, press, select, toggle, scroll, wait/verify).  Every
selector resolves against a fresh accessibility snapshot, every action is
timed, and a task passes only when its postconditions are verified from a
fresh snapshot.

Modes
-----
``list`` / ``catalog``
    Enumerate foreground running apps and (with ``--installed``) every installed
    macOS application bundle.  ``--all`` includes background processes.
``inspect <app>`` / ``discover``
    Dump an app's windows and accessible controls, and optionally write a
    starter JSON spec for it.
``smoke <app>``
    Universal no-side-effect task for any app: launch, verify a window, verify
    at least one accessible control, optionally verify visible text, screenshot.
``spec --spec PATH``
    Run an arbitrary app task from JSON (variables/templates supported).
``message --contact NAME --text TEXT``
    Send one real iMessage through Messages and verify the bubble appears.
``calculator --expression EXPR``
    Drive Calculator's real keypad and verify the displayed result.

Spec step shapes (selectors accept role, name, name_contains, name_regex,
value, value_contains, value_regex, clickable, actionable, enabled, index):
    {"op": "launch", "program": "com.apple.TextEdit", "activate": true}
    {"op": "click", "role": "button", "name": "All Clear"}
    {"op": "double_click", "name_contains": "Document"}
    {"op": "right_click", "role": "statictext", "name_contains": "file.txt"}
    {"op": "focus", "role": "textfield", "name": "Message"}
    {"op": "type", "role": "textfield", "name": "Message", "text": "hello"}
    {"op": "set_value", "role": "textfield", "name": "Search", "text": "query"}
    {"op": "clear", "role": "textfield", "name": "Search"}
    {"op": "select", "role": "combobox", "name": "Font", "text": "Arial"}
    {"op": "toggle", "role": "checkbox", "name": "Bold"}
    {"op": "check", "role": "checkbox", "name": "Bold"}
    {"op": "uncheck", "role": "checkbox", "name": "Bold"}
    {"op": "scroll", "role": "scrollarea", "direction": "down", "amount": 3}
    {"op": "press", "combo": "return"}
    {"op": "wait_for", "role": "textfield", "name": "Message"}
    {"op": "wait_gone", "role": "sheet", "name_contains": "Save"}
    {"op": "wait_text", "text": "hello", "min_count": 1}
    {"op": "verify_text", "text": "1019"}
    {"op": "verify_value", "role": "textfield", "name": "Message", "expected": "hello"}
    {"op": "assert_window", "title_contains": "Calculator"}
    {"op": "assert_controls", "min_count": 1}
    {"op": "screenshot", "path": "result.png"}
    {"op": "wait", "ms": 400}

String fields support ``{{var}}``, ``{{env:NAME}}``, ``{{uuid}}`` and
``{{timestamp}}``; pass values with repeated ``--var key=value``.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from machina.tools.fast_input import FastInput  # noqa: E402

DEFAULT_OUT = Path.home() / ".machina" / "maki-bench" / "live-apps"
DEFAULT_APP = "com.apple.MobileSMS"
DEFAULT_CALCULATOR = "com.apple.calculator"

SELECTOR_KEYS = (
    "role",
    "name",
    "name_contains",
    "name_regex",
    "value",
    "value_contains",
    "value_regex",
    "clickable",
    "actionable",
    "enabled",
    "index",
)
STEP_META_KEYS = {
    "op",
    "label",
    "text",
    "expected",
    "timeout_ms",
    "activate",
    "mode",
    "direction",
    "amount",
    "combo",
    "app",
    "ms",
    "waitMs",
    "min_count",
    "program",
    "path",
    "title_contains",
    "visible",
    "contains",
}
SIMPLE_ACTIONS = {
    "click": "click",
    "double_click": "double_click",
    "right_click": "right_click",
    "focus": "focus",
    "clear": "clear",
    "toggle": "toggle",
    "check": "check",
    "uncheck": "uncheck",
    "scroll_to": "scroll_to",
    "expand": "expand",
    "collapse": "collapse",
}
_CALCULATOR_BUTTONS = {
    "*": "Multiply",
    "/": "Divide",
    "+": "Add",
    "-": "Subtract",
    "(": "Open Parenthesis",
    ")": "Close Parenthesis",
    ".": "Point",
    "=": "Equals",
}
_TEMPLATE = re.compile(r"\{\{\s*([A-Za-z0-9_:.-]+)\s*\}\}")
_ALLOWED_BINOPS = {
    ast.Add: lambda left, right: left + right,
    ast.Sub: lambda left, right: left - right,
    ast.Mult: lambda left, right: left * right,
    ast.Div: lambda left, right: left / right,
}


class ActionFailed(RuntimeError):
    """One real app-control step failed or could not be verified."""


class LiveAppRunner:
    """Run timed native app control using agent-desktop plus the fast input helper."""

    def __init__(
        self,
        binary: str,
        *,
        headed: bool = True,
        timeout: float = 30.0,
        fast_input: bool = True,
    ) -> None:
        self.binary = binary
        self.headed = headed
        self.timeout = timeout
        self.actions: list[dict[str, Any]] = []
        self.helper_ms = 0.0
        self.fast = FastInput() if fast_input and headed else None
        self._active_app = ""
        self._window_ids: dict[str, str] = {}
        self._snapshot_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def close(self) -> None:
        if self.fast is not None:
            self.fast.close()

    def _record_fast(self, command: str, label: str, started: float) -> bool:
        elapsed = (time.perf_counter() - started) * 1000.0
        self.helper_ms += elapsed
        self.actions.append(
            {
                "label": label,
                "ms": round(elapsed, 1),
                "ok": True,
                "command": command,
                "fast": True,
            }
        )
        return True

    def _fast_ready(self) -> bool:
        return bool(self.headed and self.fast is not None and self.fast.available)

    def ensure_front(self, app: str, *, label: str = "") -> bool:
        """Bring an app forward once before physical input; cached per run."""
        app = str(app or "").strip()
        if not app or not self.headed or not self._fast_ready():
            return False
        if self._active_app == app:
            return True
        if self.fast is not None and self.fast.available and self.fast.is_frontmost(app):
            self._active_app = app
            return True
        try:
            self._run(
                ["focus-window", "--app", app],
                label=label or f"focus-window {app}",
                timeout=5.0,
            )
        except ActionFailed:
            return False
        self._active_app = app
        return True

    def _run(
        self,
        args: list[str],
        *,
        label: str = "",
        input_text: str | None = None,
        timeout: float | None = None,
        allow_error: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        argv = [self.binary, *(["--headed"] if self.headed else []), *args]
        try:
            completed = subprocess.run(
                argv,
                input=input_text,
                text=True,
                capture_output=True,
                timeout=timeout or self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            elapsed = (time.perf_counter() - started) * 1000.0
            self.helper_ms += elapsed
            self.actions.append(
                {
                    "label": label or (args[0] if args else "?"),
                    "ms": round(elapsed, 1),
                    "ok": False,
                    "command": args[0] if args else "",
                }
            )
            raise ActionFailed(
                f"{label or args[0]} timed out after {timeout or self.timeout:.1f}s"
            ) from None
        elapsed = (time.perf_counter() - started) * 1000.0
        self.helper_ms += elapsed
        try:
            envelope = json.loads(completed.stdout or "{}")
        except ValueError:
            envelope = {}
        ok = completed.returncode == 0 and envelope.get("ok") is True
        action = {
            "label": label or (args[0] if args else "?"),
            "ms": round(elapsed, 1),
            "ok": ok,
            "command": args[0] if args else "",
        }
        self.actions.append(action)
        if not ok and not allow_error:
            error = envelope.get("error") or {}
            if isinstance(error, dict):
                detail = error.get("message") or error.get("code") or ""
                suggestion = error.get("suggestion")
                if suggestion:
                    detail = f"{detail} ({suggestion})"
            else:
                detail = str(error)
            detail = detail or completed.stderr.strip()[:300] or completed.stdout.strip()[:300]
            raise ActionFailed(f"{label or args[0]} failed: {detail}")
        return envelope

    def snapshot(
        self,
        app: str,
        *,
        interactive_only: bool = True,
        skeleton: bool = False,
        label: str = "snapshot",
    ) -> dict[str, Any]:
        args = ["snapshot"]
        if interactive_only:
            args.append("--interactive-only")
        if skeleton:
            args.append("--skeleton")
        args.extend(["--compact", "--include-bounds", "--timeout-ms", "5000"])
        if app:
            args.extend(["--app", app])
        envelope = self._run(args, label=label)
        data = envelope.get("data") or {}
        if not data.get("complete", True):
            raise ActionFailed("accessibility snapshot was incomplete")
        elements: list[dict[str, Any]] = []
        _flatten(data.get("tree"), elements)
        snapshot = {
            "app": str(data.get("app") or app),
            "snapshot_id": str(data.get("snapshot_id") or ""),
            "elements": elements,
            "complete": bool(data.get("complete", True)),
        }
        if interactive_only and not skeleton:
            self._snapshot_cache[app] = (time.monotonic(), snapshot)
        return snapshot

    def list_apps(self) -> list[dict[str, Any]]:
        envelope = self._run(["list-apps", "--timeout-ms", "5000"], label="list apps")
        data = envelope.get("data") or {}
        apps = data.get("apps") if isinstance(data, dict) else []
        return [item for item in apps or [] if isinstance(item, dict)]

    def list_windows(self, app: str = "") -> list[dict[str, Any]]:
        args = ["list-windows", "--timeout-ms", "5000"]
        if app.strip():
            args.extend(["--app", app.strip()])
        envelope = self._run(args, label="list windows")
        data = envelope.get("data") or []
        if isinstance(data, dict):
            data = data.get("windows") or []
        windows = [item for item in data or [] if isinstance(item, dict)]
        if app.strip():
            for window in windows:
                if window.get("id"):
                    self._window_ids[app.strip()] = str(window["id"])
                    break
        return windows

    def launch(self, program: str, *, activate: bool = False) -> dict[str, Any]:
        args = ["launch", program, "--timeout", "30000"]
        if activate and self.headed:
            args.insert(2, "--activate")
        envelope = self._run(args, label=f"launch {program}", timeout=35.0)
        data = envelope.get("data") or {}
        window = data.get("window") if isinstance(data, dict) else None
        if isinstance(window, dict):
            if window.get("id"):
                self._window_ids[program] = str(window["id"])
            if activate and self.headed and window.get("is_focused"):
                self._active_app = program
            elif self._active_app == program:
                self._active_app = ""
        return envelope

    @staticmethod
    def _center(element: dict[str, Any] | None) -> tuple[float, float] | None:
        if not isinstance(element, dict):
            return None
        bounds = element.get("bounds")
        if not isinstance(bounds, dict):
            return None
        try:
            x = float(bounds["x"])
            y = float(bounds["y"])
            width = float(bounds["width"])
            height = float(bounds["height"])
        except (KeyError, TypeError, ValueError):
            return None
        if width <= 0 or height <= 0:
            return None
        return x + width / 2.0, y + height / 2.0

    def _fast_click(
        self,
        app: str,
        element: dict[str, Any] | None,
        label: str,
        *,
        button: str = "left",
        count: int = 1,
        command: str = "click",
    ) -> bool:
        point = self._center(element)
        if point is None or not self._fast_ready():
            return False
        if app and not self.ensure_front(app):
            return False
        started = time.perf_counter()
        if not self.fast.click(point[0], point[1], button=button, count=count):
            return False
        return self._record_fast(command, label, started)

    def _ref_action(self, command: str, ref: str, label: str) -> dict[str, Any]:
        return self._run([command, ref, "--timeout-ms", "5000"], label=label)

    def click(
        self,
        ref: str,
        label: str,
        *,
        app: str = "",
        element: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self._fast_click(app, element, label, command="click"):
            return {"ok": True}
        return self._ref_action("click", ref, label)

    def double_click(
        self,
        ref: str,
        label: str,
        *,
        app: str = "",
        element: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self._fast_click(app, element, label, count=2, command="double_click"):
            return {"ok": True}
        return self._ref_action("double-click", ref, label)

    def right_click(
        self,
        ref: str,
        label: str,
        *,
        app: str = "",
        element: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self._fast_click(app, element, label, button="right", command="right_click"):
            return {"ok": True}
        return self._ref_action("right-click", ref, label)

    def focus(
        self,
        ref: str,
        label: str,
        *,
        app: str = "",
        element: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        role = str((element or {}).get("role") or "").casefold()
        if role in {"textfield", "textarea", "text area", "searchfield", "combobox"}:
            if self._fast_click(app, element, label, command="focus"):
                return {"ok": True}
        return self._ref_action("focus", ref, label)

    def clear(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("clear", ref, label)

    def toggle(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("toggle", ref, label)

    def check(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("check", ref, label)

    def uncheck(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("uncheck", ref, label)

    def scroll_to(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("scroll-to", ref, label)

    def expand(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("expand", ref, label)

    def collapse(self, ref: str, label: str) -> dict[str, Any]:
        return self._ref_action("collapse", ref, label)

    def type_text(
        self,
        ref: str,
        text: str,
        label: str,
        *,
        app: str = "",
        element: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        point = self._center(element)
        if point is not None and self._fast_ready() and (not app or self.ensure_front(app)):
            started = time.perf_counter()
            if self.fast.click(point[0], point[1]):
                if self.fast.type_text(text):
                    self._record_fast("type", label, started)
                    return {"ok": True}
                if not text:
                    self._record_fast("type", label, started)
                    return {"ok": True}
        return self._run(["type", ref, "--stdin"], label=label, input_text=text)

    def set_value(self, ref: str, text: str, label: str) -> dict[str, Any]:
        return self._run(["set-value", ref, "--stdin"], label=label, input_text=text)

    def select(self, ref: str, value: str, label: str) -> dict[str, Any]:
        return self._run(["select", ref, value, "--timeout-ms", "5000"], label=label)

    def press(self, combo: str, app: str, label: str) -> dict[str, Any]:
        if app.strip() and self._fast_ready() and self.ensure_front(app):
            started = time.perf_counter()
            if self.fast.key(combo):
                self._record_fast("press", label, started)
                return {"ok": True}
        args = ["press", combo]
        if app.strip():
            args.extend(["--app", app.strip()])
        return self._run(args, label=label)

    def scroll(
        self, ref: str, *, direction: str = "down", amount: int = 3, label: str
    ) -> dict[str, Any]:
        return self._run(
            [
                "scroll",
                ref,
                "--direction",
                direction,
                "--amount",
                str(amount),
                "--timeout-ms",
                "5000",
            ],
            label=label,
        )

    def wait_ms(self, ms: int, label: str = "") -> dict[str, Any]:
        return self._run(["wait", str(ms)], label=label or f"wait {ms} ms")

    def screenshot(self, path: Path, app: str = "") -> dict[str, Any]:
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin" and Path("/usr/sbin/screencapture").exists():
            window_id = self._window_ids.get(app.strip()) if app.strip() else ""
            if not window_id and app.strip():
                try:
                    windows = self.list_windows(app)
                except ActionFailed:
                    windows = []
                window_id = next(
                    (str(w.get("id")) for w in windows if w.get("id") and w.get("visible")),
                    "",
                )
            if window_id:
                capture_id = window_id[2:] if window_id.startswith("w-") else window_id
                started = time.perf_counter()
                try:
                    completed = subprocess.run(
                        [
                            "/usr/sbin/screencapture",
                            "-x",
                            "-o",
                            "-T",
                            "0",
                            "-l",
                            capture_id,
                            str(path),
                        ],
                        capture_output=True,
                        timeout=5.0,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    completed = None
                if completed is not None and completed.returncode == 0 and path.is_file():
                    elapsed = (time.perf_counter() - started) * 1000.0
                    self.helper_ms += elapsed
                    self.actions.append(
                        {
                            "label": f"screenshot {path.name}",
                            "ms": round(elapsed, 1),
                            "ok": True,
                            "command": "screenshot",
                            "fast": True,
                        }
                    )
                    return {"ok": True, "data": {"path": str(path)}}
        args = ["screenshot"]
        if app.strip():
            args.extend(["--app", app.strip()])
        args.append(str(path))
        return self._run(args, label=f"screenshot {path.name}")

    @staticmethod
    def count_text(elements: list[dict[str, Any]], text: str) -> int:
        wanted = " ".join(str(text or "").casefold().split())
        if not wanted:
            return 0
        return sum(
            1
            for element in elements
            if wanted in " ".join(str(element.get("name") or "").casefold().split())
            or wanted in " ".join(str(element.get("value") or "").casefold().split())
        )


def _flatten(node: Any, out: list[dict[str, Any]]) -> None:
    if not isinstance(node, dict):
        return
    ref = str(node.get("ref_id") or "")
    name = str(node.get("name") or "")
    value = str(node.get("value") or "")
    role = str(node.get("role") or "")
    states = [str(item) for item in (node.get("states") or [])]
    actions = [str(item) for item in (node.get("available_actions") or [])]
    if ref or name or value or role:
        entry: dict[str, Any] = {
            "ref": ref,
            "role": role,
            "name": name,
            "value": value,
            "actions": actions,
            "states": states,
            "enabled": "disabled" not in {state.casefold() for state in states},
        }
        bounds = node.get("bounds")
        if isinstance(bounds, dict):
            entry["bounds"] = bounds
        out.append(entry)
    for child in node.get("children") or []:
        _flatten(child, out)


def _selector(step: dict[str, Any]) -> dict[str, Any]:
    return {key: step[key] for key in SELECTOR_KEYS if key in step and step[key] is not None}


def _matches(element: dict[str, Any], selector: dict[str, Any]) -> bool:
    role = selector.get("role")
    if role and str(element.get("role") or "").casefold() != str(role).casefold():
        return False
    name = selector.get("name")
    if (
        name is not None
        and str(element.get("name") or "").strip().casefold() != str(name).strip().casefold()
    ):
        return False
    contains = selector.get("name_contains")
    if (
        contains is not None
        and str(contains).casefold() not in str(element.get("name") or "").casefold()
    ):
        return False
    regex = selector.get("name_regex")
    if regex is not None and not re.search(str(regex), str(element.get("name") or ""), re.I):
        return False
    value = selector.get("value")
    if (
        value is not None
        and str(element.get("value") or "").strip().casefold() != str(value).strip().casefold()
    ):
        return False
    value_contains = selector.get("value_contains")
    if (
        value_contains is not None
        and str(value_contains).casefold() not in str(element.get("value") or "").casefold()
    ):
        return False
    value_regex = selector.get("value_regex")
    if value_regex is not None and not re.search(
        str(value_regex), str(element.get("value") or ""), re.I
    ):
        return False
    actions = {action.casefold() for action in (element.get("actions") or [])}
    if selector.get("clickable") and "click" not in actions:
        return False
    if selector.get("actionable") and not element.get("ref"):
        return False
    if "enabled" in selector and bool(element.get("enabled", True)) != bool(selector["enabled"]):
        return False
    return True


def _selector_label(selector: dict[str, Any]) -> str:
    return json.dumps(selector, ensure_ascii=False, sort_keys=True)


def _describe_matches(matches: list[dict[str, Any]]) -> str:
    return "; ".join(
        f"{item.get('ref')} {item.get('role')} {item.get('name')!r}" for item in matches[:4]
    )


def _matching_controls(
    elements: list[dict[str, Any]], selector: dict[str, Any]
) -> list[dict[str, Any]]:
    return [element for element in elements if element.get("ref") and _matches(element, selector)]


def _pick_match(matches: list[dict[str, Any]], selector: dict[str, Any]) -> dict[str, Any] | None:
    if not matches:
        return None
    index = int(selector.get("index", 0))
    if len(matches) == 1 and index == 0:
        return matches[0]
    if 0 <= index < len(matches):
        return matches[index]
    return None


def _resolve(
    runner: LiveAppRunner,
    app: str,
    selector: dict[str, Any],
    *,
    timeout_ms: int = 5000,
    cache: bool = False,
    cache_age: float = 2.0,
    interactive_only: bool = True,
) -> dict[str, Any]:
    if cache:
        cached = runner._snapshot_cache.get(app)
        if cached is not None and time.monotonic() - cached[0] <= cache_age:
            picked = _pick_match(_matching_controls(cached[1]["elements"], selector), selector)
            if picked is not None:
                return picked
    deadline = time.monotonic() + timeout_ms / 1000.0
    last_error = ""
    while True:
        matches: list[dict[str, Any]] = []
        try:
            snapshot = runner.snapshot(app, interactive_only=interactive_only, label="snapshot")
            matches = _matching_controls(snapshot["elements"], selector)
            picked = _pick_match(matches, selector)
            if picked is not None:
                return picked
            if matches:
                index = int(selector.get("index", 0))
                last_error = (
                    f"selector {_selector_label(selector)} matched {len(matches)} elements; "
                    f"index {index} is out of range"
                )
            else:
                last_error = f"selector not found: {_selector_label(selector)}"
        except ActionFailed as error:
            last_error = str(error)
        if time.monotonic() >= deadline:
            detail = f" ({_describe_matches(matches)})" if matches else ""
            raise ActionFailed(f"{last_error}{detail}")
        time.sleep(0.12)


def _wait_for_absence(
    runner: LiveAppRunner,
    app: str,
    selector: dict[str, Any],
    *,
    timeout_ms: int = 5000,
) -> None:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        snapshot = runner.snapshot(app, interactive_only=True, label="snapshot")
        matches = _matching_controls(snapshot["elements"], selector)
        if not matches:
            return
        if time.monotonic() >= deadline:
            raise ActionFailed(
                f"selector {_selector_label(selector)} still matched: {_describe_matches(matches)}"
            )
        time.sleep(0.12)


def _wait_for_text(
    runner: LiveAppRunner,
    app: str,
    text: str,
    *,
    min_count: int = 1,
    timeout_ms: int = 5000,
    selector: dict[str, Any] | None = None,
) -> int:
    wanted = str(text or "").strip()
    if not wanted:
        raise ActionFailed("text wait requires non-empty text")
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = 0
    while True:
        snapshot = runner.snapshot(app, interactive_only=False, label="verify snapshot")
        elements = snapshot["elements"]
        if selector:
            elements = [element for element in elements if _matches(element, selector)]
        last = runner.count_text(elements, wanted)
        if last >= min_count:
            return last
        if time.monotonic() >= deadline:
            scope = f" in {_selector_label(selector)}" if selector else ""
            raise ActionFailed(
                f"text {wanted!r} appeared {last} time(s){scope}, expected >= {min_count}"
            )
        time.sleep(0.12)


def _windows_from(runner: LiveAppRunner, app: str) -> list[dict[str, Any]]:
    return runner.list_windows(app)


def _window_matches(
    window: dict[str, Any], *, title_contains: str = "", visible: bool = False
) -> bool:
    if visible and not window.get("visible"):
        return False
    if (
        title_contains
        and str(title_contains).casefold() not in str(window.get("title") or "").casefold()
    ):
        return False
    return True


def _assert_window(
    runner: LiveAppRunner,
    app: str,
    step: dict[str, Any],
) -> dict[str, Any]:
    title_contains = str(step.get("title_contains") or "")
    require_visible = bool(step.get("visible", False))
    timeout_ms = int(step.get("timeout_ms") or 8000)
    deadline = time.monotonic() + timeout_ms / 1000.0
    last: list[dict[str, Any]] = []
    while True:
        try:
            last = _windows_from(runner, app)
        except ActionFailed:
            last = []
        matches = [
            window
            for window in last
            if _window_matches(window, title_contains=title_contains, visible=require_visible)
        ]
        if matches:
            return {"windows": len(matches), "titles": [window.get("title") for window in matches]}
        if time.monotonic() >= deadline:
            raise ActionFailed(
                f"no matching window for {app!r} after {timeout_ms} ms "
                f"(title_contains={title_contains!r}, visible={require_visible}, saw={len(last)})"
            )
        time.sleep(0.12)


def _ensure_window(
    runner: LiveAppRunner,
    app: str,
    step: dict[str, Any],
) -> dict[str, Any]:
    """Reuse an existing app window; launch only when the app is not open."""
    title_contains = str(step.get("title_contains") or "")
    require_visible = bool(step.get("visible", False))
    timeout_ms = int(step.get("timeout_ms") or 8000)
    deadline = time.monotonic() + timeout_ms / 1000.0
    activate = bool(step.get("activate", True))
    launched = False
    last: list[dict[str, Any]] = []
    while True:
        try:
            last = _windows_from(runner, app)
        except ActionFailed:
            last = []
        matches = [
            window
            for window in last
            if _window_matches(window, title_contains=title_contains, visible=require_visible)
        ]
        if matches:
            return {
                "windows": len(matches),
                "titles": [window.get("title") for window in matches],
                "launched": launched,
            }
        if not launched and not last:
            launched = True
            try:
                runner.launch(app, activate=activate)
            except ActionFailed:
                pass
            continue
        if time.monotonic() >= deadline:
            raise ActionFailed(
                f"no matching window for {app!r} after {timeout_ms} ms "
                f"(title_contains={title_contains!r}, visible={require_visible}, saw={len(last)})"
            )
        time.sleep(0.12)


def _assert_controls(
    runner: LiveAppRunner,
    app: str,
    step: dict[str, Any],
) -> dict[str, Any]:
    minimum = int(step.get("min_count") or 1)
    timeout_ms = int(step.get("timeout_ms") or 8000)
    deadline = time.monotonic() + timeout_ms / 1000.0
    skeleton = bool(step.get("skeleton", False))
    last = 0
    while True:
        try:
            snapshot = runner.snapshot(
                app, interactive_only=True, skeleton=skeleton, label="snapshot"
            )
            last = len(_matching_controls(snapshot["elements"], {}))
        except ActionFailed:
            last = 0
        if last >= minimum:
            return {"controls": last}
        if time.monotonic() >= deadline:
            raise ActionFailed(
                f"{app!r} exposed {last} interactive control(s), expected >= {minimum}"
            )
        time.sleep(0.12)


def _render_templates(value: Any, variables: dict[str, str]) -> Any:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key == "uuid":
                return variables.get("__uuid__") or str(uuid.uuid4())
            if key == "timestamp":
                return variables.get("__timestamp__") or str(int(time.time()))
            if key.startswith("env:"):
                name = key[4:]
                if name not in os.environ:
                    raise ActionFailed(f"template environment variable is unset: {name}")
                return os.environ[name]
            if key in variables:
                return str(variables[key])
            raise ActionFailed(f"unknown template variable: {key}")

        return _TEMPLATE.sub(replace, value)
    if isinstance(value, list):
        return [_render_templates(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _render_templates(item, variables) for key, item in value.items()}
    return value


def _run_step(
    runner: LiveAppRunner,
    app: str,
    step: dict[str, Any],
    *,
    out_dir: Path,
) -> dict[str, Any] | None:
    op = str(step.get("op") or "").strip().lower().replace("-", "_")
    label = str(step.get("label") or "")
    timeout_ms = int(step.get("timeout_ms") or 5000)
    if op == "launch":
        program = str(step.get("program") or app)
        activate = bool(step.get("activate", runner.headed))
        runner.launch(program, activate=activate)
        return {"program": program}
    if op in SIMPLE_ACTIONS:
        selector = _selector(step)
        if not selector:
            raise ActionFailed(f"{op} requires a selector")
        target = _resolve(
            runner,
            app,
            selector,
            timeout_ms=timeout_ms,
            cache=bool(step.get("reuse_snapshot")),
        )
        method = getattr(runner, SIMPLE_ACTIONS[op])
        action_label = label or f"{op} {target['name'][:60]}"
        if SIMPLE_ACTIONS[op] in {"click", "double_click", "right_click", "focus"}:
            method(target["ref"], action_label, app=app, element=target)
        else:
            method(target["ref"], action_label)
        return target
    if op in {"type", "set_value"}:
        selector = _selector(step)
        if not selector:
            raise ActionFailed(f"{op} requires a selector")
        target = _resolve(
            runner,
            app,
            selector,
            timeout_ms=timeout_ms,
            cache=bool(step.get("reuse_snapshot")),
        )
        text = str(step.get("text") or "")
        mode = str(step.get("mode") or "").strip().lower()
        if op == "type" and mode != "set":
            runner.type_text(
                target["ref"],
                text,
                label or f"type {target['name'][:60]}",
                app=app,
                element=target,
            )
        else:
            runner.set_value(target["ref"], text, label or f"set {target['name'][:60]}")
        return target
    if op == "select":
        selector = _selector(step)
        if not selector:
            raise ActionFailed("select requires a selector")
        target = _resolve(runner, app, selector, timeout_ms=timeout_ms)
        option = str(step.get("text") or "")
        runner.select(target["ref"], option, label or f"select {option[:60]}")
        return target
    if op == "press":
        combo = str(step.get("combo") or step.get("key") or "return")
        runner.press(
            combo,
            str(step.get("app") or app),
            label or f"press {combo}",
        )
        return None
    if op == "scroll":
        selector = _selector(step)
        if not selector:
            raise ActionFailed("scroll requires a selector")
        target = _resolve(runner, app, selector, timeout_ms=timeout_ms)
        direction = str(step.get("direction") or "down").strip().lower()
        if direction not in {"up", "down", "left", "right"}:
            raise ActionFailed("scroll direction must be up, down, left, or right")
        amount = step.get("amount", 3)
        if type(amount) is not int or not 1 <= amount <= 100:
            raise ActionFailed("scroll amount must be an integer 1..100")
        runner.scroll(
            target["ref"],
            direction=direction,
            amount=amount,
            label=label or f"scroll {direction} {amount}",
        )
        return target
    if op in {"wait_for", "verify_present"}:
        selector = _selector(step)
        if not selector:
            raise ActionFailed(f"{op} requires a selector")
        return _resolve(runner, app, selector, timeout_ms=timeout_ms)
    if op in {"wait_gone", "verify_absent"}:
        selector = _selector(step)
        if not selector:
            raise ActionFailed(f"{op} requires a selector")
        _wait_for_absence(runner, app, selector, timeout_ms=timeout_ms)
        return None
    if op in {"wait_text", "verify_text"}:
        text = str(step.get("text") or "")
        minimum = int(step.get("min_count") or 1)
        # Optional selector fields scope the text check to matching elements
        # (e.g. the Calculator display rather than a keypad button label).
        selector = _selector(step) or None
        count = _wait_for_text(
            runner,
            app,
            text,
            min_count=minimum,
            timeout_ms=timeout_ms if op == "wait_text" else 0,
            selector=selector,
        )
        return {"text": text, "count": count}
    if op == "verify_value":
        selector = _selector(step)
        if not selector:
            raise ActionFailed("verify_value requires a selector")
        target = _resolve(runner, app, selector, timeout_ms=timeout_ms)
        expected = str(step.get("expected") if "expected" in step else step.get("text") or "")
        actual = str(target.get("value") or "")
        if step.get("contains"):
            ok = expected.casefold() in actual.casefold()
        else:
            ok = actual.strip().casefold() == expected.strip().casefold()
        if not ok:
            raise ActionFailed(
                f"value mismatch for {target.get('name')!r}: expected {expected!r}, got {actual!r}"
            )
        return {"expected": expected, "actual": actual}
    if op == "ensure_window":
        return _ensure_window(runner, app, step)
    if op == "assert_window":
        return _assert_window(runner, app, step)
    if op == "assert_controls":
        return _assert_controls(runner, app, step)
    if op == "screenshot":
        raw_path = str(step.get("path") or f"{slug(app)}-screen.png")
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = out_dir / path
        runner.screenshot(path, app=app)
        return {"path": str(path)}
    if op == "wait":
        ms = step.get("ms", step.get("waitMs", 400))
        if type(ms) is not int or not 0 <= ms <= 10_000:
            raise ActionFailed("wait ms must be an integer 0..10000")
        runner.wait_ms(ms)
        return None
    if op == "noop":
        return None
    raise ActionFailed(f"unknown benchmark step: {op!r}")


def slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().casefold()).strip("-")
    return cleaned[:80] or "app-task"


def run_spec(
    spec: dict[str, Any],
    runner: LiveAppRunner,
    out_dir: Path,
    *,
    variables: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ActionFailed("spec must be a JSON object")
    raw_name = str(spec.get("name") or "app-task")
    name = slug(raw_name)
    app = str(spec.get("app") or "").strip()
    raw_steps = spec.get("steps")
    if not app or not isinstance(raw_steps, list) or not raw_steps:
        raise ActionFailed("spec requires app and a non-empty steps list")
    values = {str(key): str(value) for key, value in (spec.get("variables") or {}).items()}
    values.update(variables or {})
    values.setdefault("__uuid__", str(uuid.uuid4()))
    values.setdefault("__timestamp__", str(int(time.time())))
    steps = _render_templates(raw_steps, values)
    out_dir.mkdir(parents=True, exist_ok=True)
    actions_start = len(runner.actions)
    helper_ms_start = runner.helper_ms
    started_at = time.perf_counter()
    evidence_ms = 0.0
    error = ""
    witnesses: list[dict[str, Any]] = []
    try:
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise ActionFailed("every benchmark step must be an object")
            step_started = time.perf_counter()
            step_log_start = len(runner.actions)
            try:
                result = _run_step(runner, app, step, out_dir=out_dir)
            except ActionFailed as failure:
                witnesses.append(
                    {
                        "index": index,
                        "op": str(step.get("op") or ""),
                        "ok": False,
                        "ms": round((time.perf_counter() - step_started) * 1000.0, 1),
                        "error": str(failure),
                    }
                )
                raise
            step_ms = (time.perf_counter() - step_started) * 1000.0
            if str(step.get("op") or "").strip().lower() == "screenshot":
                evidence_ms += step_ms
            witnesses.append(
                {
                    "index": index,
                    "op": str(step.get("op") or ""),
                    "ok": True,
                    "ms": round(step_ms, 1),
                    "actions": len(runner.actions) - step_log_start,
                    "result": result,
                }
            )
        passed = True
    except Exception as failure:
        passed = False
        error = (
            str(failure)
            if isinstance(failure, ActionFailed)
            else (f"{type(failure).__name__}: {failure}")
        )
    total_wall_s = time.perf_counter() - started_at
    wall_s = max(0.0, total_wall_s - evidence_ms / 1000.0)
    actions = runner.actions[actions_start:]
    helper_ms = max(0.0, runner.helper_ms - helper_ms_start)
    report: dict[str, Any] = {
        "scenario": name,
        "app": app,
        "headed": runner.headed,
        "pass": passed,
        "first_try": passed,
        "error": error,
        "tokens": 0,
        "model_tokens": 0,
        "retries": 0,
        "actions": len(actions),
        "snapshots": sum(1 for action in actions if action["command"] == "snapshot"),
        "helper_ms": round(helper_ms, 1),
        "wall_ms": round(wall_s * 1000.0, 1),
        "wall_s": round(wall_s, 3),
        "total_wall_s": round(total_wall_s, 3),
        "evidence_ms": round(evidence_ms, 1),
        "ms_per_action": round(helper_ms / len(actions), 1) if actions else 0.0,
        "actions_per_s": round(len(actions) / wall_s, 2) if wall_s > 0 else 0.0,
        "action_log": actions,
        "steps": witnesses,
        "spec": {"name": raw_name, "app": app, "steps": raw_steps},
    }
    return report


def smoke_spec(
    app: str,
    *,
    expect_text: str = "",
    min_controls: int = 1,
    activate: bool = True,
    timeout_ms: int = 8000,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [
        {"op": "ensure_window", "timeout_ms": timeout_ms, "activate": activate},
        {
            "op": "assert_controls",
            "min_count": min_controls,
            "skeleton": True,
            "timeout_ms": timeout_ms,
        },
    ]
    if expect_text:
        steps.append({"op": "verify_text", "text": expect_text})
    steps.append({"op": "screenshot", "path": f"smoke-{slug(app)}.png"})
    return {"name": f"smoke-{app}", "app": app, "steps": steps}


def _eval_expression(expression: str) -> int | float:
    def evaluate(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            operand = evaluate(node.operand)
            return operand if isinstance(node.op, ast.UAdd) else -operand
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
            return _ALLOWED_BINOPS[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ActionFailed("expression allows only numbers, parentheses, and + - * /")

    try:
        parsed = ast.parse(expression, mode="eval")
    except SyntaxError as error:
        raise ActionFailed(f"invalid expression: {error.msg}") from None
    result = evaluate(parsed)
    if isinstance(result, float) and not result.is_integer():
        return round(result, 10)
    return int(result)


def _format_result(value: int | float) -> str:
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return format(value, ".10g")


def _display_number(text: str) -> str:
    """Format a plain integer the way macOS Calculator displays it (1,019)."""
    value = str(text or "").strip()
    if re.fullmatch(r"-?\d+", value):
        return f"{int(value):,}"
    return value


def calculator_spec(
    app: str,
    expression: str,
    *,
    expected: str = "",
) -> dict[str, Any]:
    cleaned = "".join(str(expression or "").split())
    if not cleaned:
        raise ActionFailed("calculator expression cannot be empty")
    raw_expected = expected.strip() if expected else _format_result(_eval_expression(cleaned))
    result = _display_number(raw_expected)
    steps: list[dict[str, Any]] = [
        {"op": "launch", "program": app, "activate": True},
        {
            "op": "click",
            "role": "button",
            "name_regex": "^(?:All Clear|Clear)$",
            "timeout_ms": 8000,
        },
    ]
    for char in cleaned:
        if char.isdigit():
            button = char
        elif char == "=":
            continue
        else:
            button = _CALCULATOR_BUTTONS.get(char)
            if button is None:
                raise ActionFailed(f"unsupported calculator character: {char!r}")
        steps.append({"op": "click", "role": "button", "name": button, "reuse_snapshot": True})
    steps.append({"op": "click", "role": "button", "name": "Equals", "reuse_snapshot": True})
    # Scope the text assertion to the display: a one-digit result must not
    # match a keypad button carrying the same digit.
    steps.append(
        {"op": "verify_text", "text": result, "min_count": 1, "role": "statictext"}
    )
    steps.append({"op": "screenshot", "path": f"calculator-{slug(cleaned)}.png"})
    return {
        "name": f"calculator-{cleaned}",
        "app": app,
        "expression": cleaned,
        "expected": result,
        "steps": steps,
    }


def message_spec(
    app: str,
    contact: str,
    text: str,
    *,
    composer_name: str = "Message",
) -> dict[str, Any]:
    """Build a Messages spec for inspection or reuse in ``spec`` mode."""
    return {
        "name": f"message-{slug(contact)}",
        "app": app,
        "contact": contact,
        "text": text,
        "steps": [
            {"op": "launch", "program": app, "activate": True},
            {
                "op": "click",
                "name_contains": contact,
                "clickable": True,
                "timeout_ms": 8000,
            },
            {
                "op": "wait_for",
                "role": "textfield",
                "name": composer_name,
                "timeout_ms": 5000,
            },
            {"op": "focus", "role": "textfield", "name": composer_name},
            {"op": "type", "role": "textfield", "name": composer_name, "text": text},
            {"op": "press", "combo": "return"},
            {"op": "wait_text", "text": text, "min_count": 1, "timeout_ms": 5000},
        ],
    }


def _save_screenshot(out_dir: Path, runner: LiveAppRunner, app: str, stem: str) -> tuple[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    window_png = out_dir / f"{stem}-window.png"
    try:
        runner.screenshot(window_png, app=app)
        window_shot = str(window_png)
    except ActionFailed:
        window_shot = ""
    full_screen = out_dir / f"{stem}-screen.png"
    try:
        subprocess.run(["/usr/sbin/screencapture", "-x", str(full_screen)], check=False)
    except OSError:
        pass
    screenshot = out_dir / f"{stem}.png"
    if full_screen.exists():
        try:
            from PIL import Image

            image = Image.open(full_screen)
            image.thumbnail((1600, 1000))
            image.convert("RGB").save(screenshot, quality=85)
            return str(screenshot), window_shot or str(screenshot)
        except Exception:
            return str(full_screen), window_shot or str(full_screen)
    return window_shot or str(screenshot), window_shot


def run_message(
    app: str,
    contact: str,
    text: str,
    runner: LiveAppRunner,
    out_dir: Path,
    *,
    composer_name: str = "Message",
) -> dict[str, Any]:
    """Send one real message and verify a fresh snapshot contains it."""
    out_dir.mkdir(parents=True, exist_ok=True)
    actions_start = len(runner.actions)
    helper_ms_start = runner.helper_ms
    started = time.perf_counter()
    error = ""
    verified_count = 0
    baseline = 0
    try:
        runner.launch(app, activate=True)
        row = _resolve(
            runner,
            app,
            {"name_contains": contact, "clickable": True},
            timeout_ms=8000,
        )
        runner.click(row["ref"], f"click contact {contact}", app=app, element=row)
        composer: dict[str, Any] | None = None
        deadline = time.monotonic() + 5.0
        while composer is None:
            snapshot = runner.snapshot(app, interactive_only=False, label="snapshot")
            matches = _matching_controls(
                snapshot["elements"], {"role": "textfield", "name": composer_name}
            )
            picked = _pick_match(matches, {})
            if picked is not None:
                composer = picked
                baseline = runner.count_text(snapshot["elements"], text)
                break
            if time.monotonic() >= deadline:
                raise ActionFailed(
                    f"selector not found: {_selector_label({'role': 'textfield', 'name': composer_name})}"
                )
            time.sleep(0.12)
        runner.focus(composer["ref"], "focus message composer", app=app, element=composer)
        runner.type_text(composer["ref"], text, "type message", app=app, element=composer)
        runner.press("return", app, "send message")
        verified_count = _wait_for_text(runner, app, text, min_count=baseline + 1, timeout_ms=5000)
        passed = True
    except ActionFailed as failure:
        passed = False
        error = str(failure)
    wall_s = time.perf_counter() - started
    actions = runner.actions[actions_start:]
    helper_ms = max(0.0, runner.helper_ms - helper_ms_start)
    screenshot, window_screenshot = _save_screenshot(out_dir, runner, app, "message")
    report = {
        "scenario": "message",
        "app": app,
        "contact": contact,
        "text": text,
        "headed": runner.headed,
        "pass": passed,
        "first_try": passed,
        "error": error,
        "baseline_text_count": baseline,
        "verified_text_count": verified_count,
        "tokens": 0,
        "model_tokens": 0,
        "retries": 0,
        "actions": len(actions),
        "snapshots": sum(1 for action in actions if action["command"] == "snapshot"),
        "helper_ms": round(helper_ms, 1),
        "wall_ms": round(wall_s * 1000.0, 1),
        "wall_s": round(wall_s, 3),
        "ms_per_action": round(helper_ms / len(actions), 1) if actions else 0.0,
        "actions_per_s": round(len(actions) / wall_s, 2) if wall_s > 0 else 0.0,
        "action_log": actions,
        "screenshot": screenshot,
        "window_screenshot": window_screenshot,
        "spec": message_spec(app, contact, text, composer_name=composer_name),
    }
    return report


def installed_apps() -> list[dict[str, str]]:
    """Inventory installed macOS app bundles (one level into vendor folders)."""
    roots = [
        Path("/Applications"),
        Path("/System/Applications"),
        Path.home() / "Applications",
    ]
    found: dict[str, dict[str, str]] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, _filenames in os.walk(root):
            current = Path(dirpath)
            keep: list[str] = []
            for dirname in sorted(dirnames):
                candidate = current / dirname
                if dirname.endswith(".app"):
                    info = _bundle_info(candidate)
                    if info["bundle_id"]:
                        found.setdefault(info["bundle_id"], info)
                elif current == root or len(candidate.relative_to(root).parts) == 1:
                    keep.append(dirname)
            dirnames[:] = keep
    return sorted(found.values(), key=lambda item: (item["name"].casefold(), item["bundle_id"]))


def _bundle_info(bundle: Path) -> dict[str, str]:
    name = bundle.stem.removesuffix(".app")
    bundle_id = ""
    plist = bundle / "Contents" / "Info.plist"
    if plist.is_file():
        try:
            with plist.open("rb") as handle:
                info = plistlib.load(handle)
            bundle_id = str(info.get("CFBundleIdentifier") or "")
            name = str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or name)
        except Exception:
            pass
    return {"name": name, "bundle_id": bundle_id, "path": str(bundle)}


def _report_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def write_report(out_dir: Path, name: str, report: dict[str, Any]) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = slug(name)
    stamp = _report_stamp()
    current = out_dir / f"{stem}.json"
    archived = out_dir / f"{stem}-{stamp}.json"
    encoded = json.dumps(report, indent=2) + "\n"
    current.write_text(encoded, encoding="utf-8")
    archived.write_text(encoded, encoding="utf-8")
    with (out_dir / "results.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(report) + "\n")
    return {"latest": str(current), "archive": str(archived)}


def inspect_app(runner: LiveAppRunner, app: str, *, spec_out: str = "") -> dict[str, Any]:
    """Read any app's live accessibility tree and optionally emit a starter spec."""
    try:
        windows = runner.list_windows(app)
    except ActionFailed:
        windows = []
    snapshot = runner.snapshot(app, interactive_only=True, label="inspect snapshot")
    controls = [element for element in snapshot["elements"] if element.get("ref")]
    starter = {
        "name": f"task-{slug(app)}",
        "app": app,
        "steps": [
            {"op": "launch", "program": app, "activate": True},
            {
                "op": "assert_controls",
                "min_count": 1,
                "timeout_ms": 8000,
            },
            {
                "op": "click",
                "role": controls[0]["role"] if controls else "button",
                "name_contains": (controls[0]["name"] or "button")[:60] if controls else "button",
            },
            {"op": "assert_window", "timeout_ms": 8000},
        ],
    }
    output: dict[str, Any] = {
        "app": app,
        "headed": runner.headed,
        "windows": windows,
        "snapshot_id": snapshot["snapshot_id"],
        "controls": controls[:400],
        "control_count": len(controls),
        "spec_template": starter,
    }
    if spec_out:
        path = Path(spec_out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(starter, indent=2) + "\n", encoding="utf-8")
        output["spec_out"] = str(path)
    return output


def _binary(override: str = "") -> str:
    configured = (override or os.environ.get("MACHINA_AGENT_DESKTOP_BIN", "")).strip()
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("agent-desktop")
    if not found:
        raise SystemExit("agent-desktop not found. Install it with `npm install -g agent-desktop`.")
    return found


def _parse_vars(raw_vars: list[str] | None) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in raw_vars or []:
        if "=" not in raw:
            raise SystemExit(f"--var expects KEY=VALUE, got {raw!r}")
        key, value = raw.split("=", 1)
        if not key.strip():
            raise SystemExit(f"--var has an empty key: {raw!r}")
        values[key.strip()] = value
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maki universal live-app control benchmark")
    parser.add_argument(
        "mode",
        choices=[
            "list",
            "catalog",
            "inspect",
            "discover",
            "smoke",
            "spec",
            "message",
            "calculator",
        ],
        help="Inventory an app, run its universal smoke task, or execute a task spec",
    )
    parser.add_argument("--app", default="", help="Application name or bundle ID")
    parser.add_argument("--spec", help="JSON task spec path for spec mode")
    parser.add_argument(
        "--var",
        action="append",
        required=False,
        metavar="KEY=VALUE",
        help="Template variable for spec mode (repeatable)",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output directory")
    parser.add_argument("--binary", default="", help="Override the agent-desktop binary")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Use semantic headless delivery instead of the default headed real-control mode",
    )
    parser.add_argument("--contact", default="", help="Contact/chat name for message mode")
    parser.add_argument("--text", default="", help="Message text for message mode")
    parser.add_argument(
        "--composer", default="Message", help="Composer field name for message mode"
    )
    parser.add_argument(
        "--expression",
        default="47*19+126",
        help="Arithmetic expression for calculator mode",
    )
    parser.add_argument("--expected", default="", help="Expected display text (default: evaluate)")
    parser.add_argument("--expect-text", default="", help="Optional visible text for smoke mode")
    parser.add_argument("--min-controls", type=int, default=1, help="Minimum controls for smoke")
    parser.add_argument("--timeout-ms", type=int, default=8000, help="Wait timeout for smoke")
    parser.add_argument("--no-activate", action="store_true", help="Do not activate during smoke")
    parser.add_argument("--spec-out", default="", help="Write an app starter spec for inspect")
    parser.add_argument("--installed", action="store_true", help="Include installed app bundles")
    parser.add_argument("--all", action="store_true", help="Include background running apps")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args(argv)

    binary = _binary(args.binary)
    runner = LiveAppRunner(binary, headed=not args.headless)
    out_dir = Path(args.out).expanduser()
    mode = args.mode

    if mode in {"list", "catalog"}:
        include_installed = args.installed or mode == "catalog"
        running = runner.list_apps()
        if not args.all:
            running = [
                app
                for app in running
                if str(app.get("presentation") or "").casefold() == "foreground"
            ]
        payload: dict[str, Any] = {
            "running": [
                {
                    "name": app.get("name"),
                    "bundle_id": app.get("bundle_id"),
                    "pid": app.get("pid"),
                    "presentation": app.get("presentation"),
                }
                for app in running
            ]
        }
        if include_installed:
            payload["installed"] = installed_apps()
            payload["installed_count"] = len(payload["installed"])
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            for app in payload["running"]:
                print(f"{app['name']} | {app['bundle_id']} | pid={app['pid']}")
            if include_installed:
                print(f"\ninstalled apps: {payload['installed_count']}")
                for app in payload["installed"][:120]:
                    print(f"{app['name']} | {app['bundle_id']} | {app['path']}")
        return 0

    if mode in {"inspect", "discover"}:
        if not args.app.strip():
            parser.error("inspect/discover requires --app")
        report = inspect_app(runner, args.app.strip(), spec_out=args.spec_out)
        report["mode"] = mode
        saved = write_report(out_dir, f"inspect-{args.app}", report)
        report["report"] = saved
        print(json.dumps(report, indent=2))
        return 0

    if mode == "smoke":
        if not args.app.strip():
            parser.error("smoke requires --app")
        spec = smoke_spec(
            args.app.strip(),
            expect_text=args.expect_text,
            min_controls=args.min_controls,
            activate=not args.no_activate,
            timeout_ms=args.timeout_ms,
        )
        report = run_spec(spec, runner, out_dir)
        report["mode"] = "smoke"
        report["report"] = write_report(out_dir, report["scenario"], report)
        print(json.dumps(report, indent=2))
        return 0 if report.get("pass") else 1

    if mode == "spec":
        if not args.spec:
            parser.error("spec mode requires --spec")
        spec_path = Path(args.spec).expanduser()
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"cannot read spec {spec_path}: {error}", file=sys.stderr)
            return 2
        report = run_spec(spec, runner, out_dir, variables=_parse_vars(args.var))
        report["mode"] = "spec"
        report["spec_path"] = str(spec_path)
        report["report"] = write_report(out_dir, report["scenario"], report)
        print(json.dumps(report, indent=2))
        return 0 if report.get("pass") else 1

    if mode == "message":
        app = args.app.strip() or DEFAULT_APP
        contact = args.contact.strip()
        text = args.text
        if not contact:
            parser.error("message mode requires --contact")
        if not text:
            parser.error("message mode requires --text")
        report = run_message(
            app, contact, text, runner, out_dir, composer_name=args.composer.strip() or "Message"
        )
        report["mode"] = "message"
        report["report"] = write_report(out_dir, report["scenario"], report)
        print(json.dumps(report, indent=2))
        return 0 if report.get("pass") else 1

    if mode == "calculator":
        app = args.app.strip() or DEFAULT_CALCULATOR
        try:
            spec = calculator_spec(app, args.expression, expected=args.expected)
        except ActionFailed as error:
            print(f"invalid calculator task: {error}", file=sys.stderr)
            return 2
        report = run_spec(spec, runner, out_dir)
        report["mode"] = "calculator"
        report["expression"] = spec["expression"]
        report["expected"] = spec["expected"]
        report["report"] = write_report(out_dir, report["scenario"], report)
        print(json.dumps(report, indent=2))
        return 0 if report.get("pass") else 1

    parser.error(f"unknown mode: {mode}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
