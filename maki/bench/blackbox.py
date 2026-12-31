#!/usr/bin/env python3
"""Black-box real-world benchmarks for Maki.

Every task is submitted to the running Maki resident as a plain-language request
through the normal local RPC interface.  The prompts never contain coordinates,
accessibility refs, selectors, or other location hints.  Pass/fail is decided
from external evidence: the Calculator display or Finder window accessibility
text, an osascript dialog's real return value, the system appearance setting,
the set of visible app windows, page-title facts, or private-browser cookie
state.  Worker transcripts are inspected afterwards only for diagnostics.

Examples
--------
List the catalog::

    python -m maki.bench.blackbox --list

Run a quick subset::

    python -m maki.bench.blackbox --categories calculator,dialog --max-per-category 3

Run the complete real-world suite against a fresh private-browser profile::

    MACHINA_PRIVATE_BROWSER_PROFILE=/tmp/maki-bench-profile \\
        machina service restart
    python -m maki.bench.blackbox --private-profile /tmp/maki-bench-profile
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_RPC = os.environ.get("MACHINA_BENCH_RPC", "http://127.0.0.1:8000/rpc")
DEFAULT_OUT_DIR = Path.home() / ".machina" / "maki-bench"
ACTIVE_WORKER_STATES = {"running", "queued", "pending", "waiting_approval"}

FAILURE_PHRASES = (
    "couldn't",
    "could not",
    "unable to",
    "failed to",
    "can't ",
    "cannot ",
    "was not able",
)


@dataclass
class Task:
    id: str
    category: str
    prompt: str
    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    timeout: float = 90.0


@dataclass
class TurnResult:
    prompt: str
    turn_id: str = ""
    final: str = ""
    delegated: bool = False
    timeout: bool = False
    error: str = ""
    latency_s: float = 0.0
    wall_s: float = 0.0
    worker_ids: list[str] = field(default_factory=list)
    worker_tool_results: list[dict[str, str]] = field(default_factory=list)
    worker_tool_calls: int = 0
    worker_errors: list[str] = field(default_factory=list)
    assistant_replies: list[str] = field(default_factory=list)


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _token() -> str:
    env = os.environ.get("MACHINA_NOTCH_TOKEN", "").strip()
    if env:
        return env
    home = Path(os.environ.get("MACHINA_HOME", "") or Path.home() / ".machina")
    for candidate in (home / "notch.token", Path.home() / ".machina" / "notch.token"):
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    raise RuntimeError("Maki notch token not found; set MACHINA_NOTCH_TOKEN")


class MakiBenchClient:
    """Small JSON-RPC client for the live resident."""

    def __init__(self, rpc_url: str = DEFAULT_RPC, token: str = "") -> None:
        self.rpc_url = rpc_url
        self.token = token or _token()
        self.session_id: str = ""

    def rpc(self, method: str, params: dict[str, Any], *, timeout: float = 20.0) -> dict[str, Any]:
        body = json.dumps({"method": method, "params": params}).encode()
        request = urllib.request.Request(
            self.rpc_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Machina-Notch": self.token,
            },
        )
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    payload = json.load(response)
                break
            except urllib.error.HTTPError as error:
                if error.code != 429 or attempt >= 3:
                    raise
                retry_after = 1.0
                try:
                    retry_after = float(error.headers.get("Retry-After") or 1.0)
                except (TypeError, ValueError):
                    pass
                time.sleep(max(0.2, min(retry_after, 4.0)))
        else:
            raise RuntimeError(f"RPC {method} kept returning 429")
        if not isinstance(payload, dict) or "result" not in payload:
            raise RuntimeError(f"unexpected RPC response for {method}: {str(payload)[:200]}")
        return payload["result"]

    def status(self) -> dict[str, Any]:
        state = self.rpc("resident.status", {})
        if not self.session_id:
            self.session_id = str(state.get("sessionId") or "")
        return state

    def clear_chat(self) -> tuple[bool, str]:
        """Clear the resident conversation between independent benchmark tasks."""
        if not self.session_id:
            self.status()
        try:
            self.rpc(
                "resident.chat.clear",
                {"confirm": True, "sessionId": self.session_id},
            )
            return True, ""
        except urllib.error.HTTPError as error:
            try:
                body = error.read().decode("utf-8", "replace")[:200]
            except Exception:
                body = ""
            return False, f"HTTP {error.code}: {body}"
        except Exception as error:  # noqa: BLE001
            return False, f"{type(error).__name__}: {error}"

    def cancel_prompt(self, turn_id: str) -> tuple[bool, str]:
        """Cancel a timed-out resident turn/worker so the next task starts clean."""
        if not turn_id:
            return False, "missing turn id"
        if not self.session_id:
            self.status()
        try:
            self.rpc(
                "resident.prompt.cancel",
                {"sessionId": self.session_id, "turnId": turn_id},
            )
            return True, ""
        except Exception as error:  # noqa: BLE001
            return False, f"{type(error).__name__}: {error}"

    def history(self, session_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        if not session_id and not self.session_id:
            self.status()
        result = self.rpc(
            "session.history",
            {"sessionId": session_id or self.session_id, "limit": limit},
        )
        entries = result.get("entries") or []
        return list(entries)

    def _active_workers(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            worker
            for worker in state.get("workers") or []
            if str(worker.get("status") or "").lower() in ACTIVE_WORKER_STATES
        ]

    def wait_idle(self, timeout: float = 45.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.status()
            if not state.get("turnRunning") and not self._active_workers(state):
                return True
            time.sleep(0.35)
        return False

    def _turn_entries(self, before: set[str]) -> list[dict[str, Any]]:
        entries = list(reversed(self.history(limit=100)))
        return [entry for entry in entries if entry.get("id") not in before]

    @staticmethod
    def _assistants(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            entry
            for entry in entries
            if entry.get("role") == "assistant"
            and not entry.get("internal")
            and str(entry.get("content") or "").strip()
        ]

    @staticmethod
    def _queued_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            entry
            for entry in entries
            if entry.get("role") == "tool" and "[harness queued]" in str(entry.get("content") or "")
        ]

    @staticmethod
    def _report_indexes(entries: list[dict[str, Any]]) -> list[int]:
        return [
            index
            for index, entry in enumerate(entries)
            if entry.get("role") == "system"
            and entry.get("internal")
            and "worker-report" in str(entry.get("content") or "")
        ]

    @staticmethod
    def _has_corrective(entries: list[dict[str, Any]]) -> bool:
        return any(
            entry.get("role") == "user"
            and "did not call the delegate tool" in str(entry.get("content") or "")
            for entry in entries
        )

    def submit(self, prompt: str, *, timeout: float = 90.0) -> TurnResult:
        """Submit a prompt and wait for the resident's settled answer."""
        self.wait_idle(45.0)
        before = {str(entry.get("id")) for entry in self.history(limit=100)}
        submitted_dt = datetime.now(UTC)
        started = time.monotonic()
        submit_error = ""
        submitted_turn_id = ""
        for attempt in range(3):
            try:
                response = self.rpc("resident.prompt", {"text": prompt}, timeout=30.0)
                submitted_turn_id = str(response.get("turnId") or "")
                submit_error = ""
                break
            except urllib.error.HTTPError as error:
                body = ""
                try:
                    body = error.read().decode("utf-8", "replace")[:200]
                except Exception:
                    pass
                submit_error = f"HTTP {error.code}: {body}"
                if error.code == 409 and attempt < 2:
                    time.sleep(1.0)
                    self.wait_idle(45.0)
                    continue
                break
            except Exception as error:  # noqa: BLE001
                submit_error = f"{type(error).__name__}: {error}"
                break
        if submit_error:
            return TurnResult(
                prompt=prompt,
                error=submit_error,
                wall_s=round(time.monotonic() - started, 2),
            )

        final_entry: dict[str, Any] | None = None
        entries: list[dict[str, Any]] = []
        workers: list[str] = []
        delegated = False
        timeout_hit = False
        deadline = started + timeout
        poll_count = 0
        while time.monotonic() < deadline:
            time.sleep(0.35)
            poll_count += 1
            state = self.status()
            active = self._active_workers(state)
            turn_running = bool(state.get("turnRunning"))
            # While the turn is active, fetch history about once a second;
            # when it settles, check every loop. Final latency is measured
            # from entry timestamps, so the polling cadence adds no skew.
            should_read = (
                poll_count == 1 or poll_count % 3 == 0 or (not turn_running and not active)
            )
            if should_read:
                entries = self._turn_entries(before)
                queued = self._queued_entries(entries)
                if queued:
                    delegated = True
                    for entry in queued:
                        for worker_id in re.findall(
                            r"Child session:\s*([0-9a-f-]{36})", str(entry.get("content") or "")
                        ):
                            if worker_id not in workers:
                                workers.append(worker_id)
            assistants = self._assistants(entries)
            reports = self._report_indexes(entries)

            if delegated:
                if reports and not active and not turn_running:
                    after_report = self._assistants(entries[reports[-1] + 1 :])
                    if after_report:
                        final_entry = after_report[-1]
                        break
                continue

            if assistants and not active and not turn_running and not self._has_corrective(entries):
                candidate: dict[str, Any] | None = assistants[-1]
                grace_end = time.monotonic() + 0.45
                while time.monotonic() < grace_end:
                    time.sleep(0.18)
                    state_after = self.status()
                    entries_after = self._turn_entries(before)
                    if (
                        self._queued_entries(entries_after)
                        or self._has_corrective(entries_after)
                        or state_after.get("turnRunning")
                        or self._active_workers(state_after)
                    ):
                        candidate = None
                        break
                if candidate is not None:
                    final_entry = candidate
                    break
        else:
            timeout_hit = True

        # Refresh the latest view for diagnostics.
        try:
            entries = self._turn_entries(before)
        except Exception:
            pass
        if final_entry is None:
            assistants = self._assistants(entries)
            final_entry = assistants[-1] if assistants else None
        assistants = self._assistants(entries)
        wall_s = round(time.monotonic() - started, 2)
        if final_entry is not None and not timeout_hit:
            final_ts = _parse_ts(final_entry.get("createdAt"))
            latency_s = (
                round(max(0.0, (final_ts - submitted_dt).total_seconds()), 2)
                if final_ts
                else wall_s
            )
        else:
            latency_s = wall_s
        if timeout_hit and submitted_turn_id:
            self.cancel_prompt(submitted_turn_id)
        result = TurnResult(
            prompt=prompt,
            turn_id=submitted_turn_id,
            final=str((final_entry or {}).get("content") or ""),
            delegated=delegated,
            timeout=timeout_hit,
            error="timeout" if timeout_hit else "",
            latency_s=latency_s,
            wall_s=wall_s,
            worker_ids=workers,
            assistant_replies=[str(entry.get("content") or "") for entry in assistants],
        )
        self._attach_worker_stats(result, submitted_dt)
        return result

    def _attach_worker_stats(self, result: TurnResult, since: datetime) -> None:
        cutoff = since - timedelta(seconds=1.0)
        tool_results: list[dict[str, str]] = []
        errors: list[str] = []
        for worker_id in result.worker_ids:
            try:
                entries = self.history(session_id=worker_id, limit=100)
            except Exception:
                continue
            for entry in reversed(entries):
                if entry.get("role") != "tool":
                    continue
                created = _parse_ts(entry.get("createdAt"))
                if created is not None and created < cutoff:
                    continue
                content = str(entry.get("content") or "")
                tool_results.append({"worker": worker_id, "content": content[:2000]})
                if _tool_result_is_error(content):
                    errors.append(content[:300].replace("\n", " "))
        result.worker_tool_results = tool_results
        result.worker_tool_calls = len(tool_results)
        result.worker_errors = errors


def _tool_result_is_error(content: str) -> bool:
    text = (content or "").lstrip()
    if text.startswith("Error:") or text.startswith("Error "):
        return True
    head = text[:500]
    return '"ok": false' in head or '"ok":false' in head


# ---------------------------------------------------------------------------
# Runtime accessibility / system helpers used as black-box oracles


def _agent_desktop(*args: str, timeout: float = 10.0) -> dict[str, Any]:
    proc = subprocess.run(
        ["agent-desktop", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _list_windows() -> list[dict[str, Any]]:
    try:
        payload = _agent_desktop("list-windows", "--timeout-ms", "3000")
    except Exception:
        return []
    data = payload.get("data")
    return [item for item in data or [] if isinstance(item, dict)]


def _visible_windows() -> list[dict[str, Any]]:
    windows = []
    for window in _list_windows():
        if not window.get("visible", True):
            continue
        bounds = window.get("bounds") or {}
        try:
            width = float(bounds.get("width") or 0)
            height = float(bounds.get("height") or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width > 0 and height > 0:
            windows.append(window)
    return windows


def _app_running(name: str) -> bool:
    try:
        proc = subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=5, check=False)
        if proc.returncode == 0:
            return True
    except Exception:
        pass
    try:
        payload = _agent_desktop("list-apps", "--timeout-ms", "3000")
        for app in (payload.get("data") or {}).get("apps") or []:
            if app.get("name") == name and str(app.get("presentation") or "") == "foreground":
                return True
    except Exception:
        pass
    return False


def _quit_app(name: str) -> None:
    script = f"tell application {json.dumps(name)} to quit"
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=6, check=False)
    except Exception:
        pass
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not _app_running(name):
            return
        time.sleep(0.15)
    try:
        subprocess.run(["pkill", "-x", name], capture_output=True, timeout=4, check=False)
    except Exception:
        pass


def _collect_texts(node: Any, out: list[str]) -> None:
    if not isinstance(node, dict):
        return
    role = str(node.get("role") or "").casefold()
    if role == "statictext":
        for key in ("name", "value"):
            text = str(node.get(key) or "").strip()
            if text:
                out.append(text)
    for child in node.get("children") or []:
        _collect_texts(child, out)


def _collect_all_text(node: Any, out: list[str]) -> None:
    if not isinstance(node, dict):
        return
    for key in ("name", "value"):
        text = str(node.get(key) or "").strip()
        if text:
            out.append(text)
    for child in node.get("children") or []:
        _collect_all_text(child, out)


def _app_snapshot_texts(app: str) -> list[str]:
    for candidate in (app, app.casefold()):
        try:
            payload = _agent_desktop(
                "snapshot", "--app", candidate, "--compact", "--timeout-ms", "4000"
            )
        except Exception:
            continue
        tree = (payload.get("data") or {}).get("tree")
        if not isinstance(tree, dict):
            continue
        texts: list[str] = []
        _collect_all_text(tree, texts)
        if texts:
            return texts
    return []


def _reset_calculator() -> bool:
    """Clear a running Calculator's display so a task cannot inherit its answer."""
    if not _app_running("Calculator"):
        return False
    try:
        import asyncio

        from machina.tools.computer import computer

        async def clear() -> None:
            await computer("press", app="Calculator", key="Escape", headed=True)
            await computer("press", app="Calculator", key="Escape", headed=True)

        asyncio.run(clear())
        return True
    except Exception:
        return False


def _calculator_texts() -> list[str]:
    for app in ("Calculator", "com.apple.calculator"):
        try:
            payload = _agent_desktop(
                "snapshot",
                "--app",
                app,
                "--compact",
                "--timeout-ms",
                "4000",
            )
        except Exception:
            continue
        data = payload.get("data") or {}
        tree = data.get("tree") if isinstance(data, dict) else None
        if not isinstance(tree, dict):
            continue
        texts: list[str] = []
        _collect_texts(tree, texts)
        if texts:
            return texts
    return []


def _appearance_mode() -> str:
    try:
        proc = subprocess.run(
            ["defaults", "read", "-g", "AppleInterfaceStyle"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return "Light"
    if proc.returncode == 0 and "dark" in (proc.stdout or "").lower():
        return "Dark"
    return "Light"


def _downloads_count() -> int | None:
    directory = Path.home() / "Downloads"
    if not directory.is_dir():
        return None
    try:
        return sum(1 for item in directory.iterdir() if not item.name.startswith("."))
    except OSError:
        return None


def _cookie_rows(profile: Path) -> list[tuple[str, str, int]]:
    if not profile.exists():
        return []
    rows: list[tuple[str, str, int]] = []
    for cookie_file in profile.rglob("Cookies"):
        if not cookie_file.is_file():
            continue
        temp_dir = Path(tempfile.mkdtemp(prefix="maki-bench-cookies-"))
        try:
            for sibling in cookie_file.parent.glob(cookie_file.name + "*"):
                try:
                    shutil.copy2(sibling, temp_dir / sibling.name)
                except OSError:
                    pass
            database = temp_dir / cookie_file.name
            if not database.exists():
                continue
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
            try:
                for host_key, name, last_update in connection.execute(
                    "SELECT host_key, name, last_update_utc FROM cookies"
                ):
                    try:
                        updated = int(last_update or 0)
                    except (TypeError, ValueError):
                        updated = 0
                    rows.append((str(host_key or ""), str(name or ""), updated))
            finally:
                connection.close()
        except Exception:
            pass
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
    return rows


def _cookie_snapshot(profile: Path) -> dict[tuple[str, str], int]:
    return {(host, name): updated for host, name, updated in _cookie_rows(profile)}


def _cookie_updated(
    before: dict[tuple[str, str], int], after: dict[tuple[str, str], int], domains: list[str]
) -> list[str]:
    lowered = [domain.casefold() for domain in domains]
    changed: list[str] = []
    for (host, name), updated in after.items():
        host_key = host.casefold()
        if not any(host_key == domain or host_key.endswith("." + domain) for domain in lowered):
            continue
        previous = before.get((host, name))
        if previous is None or updated > previous:
            changed.append(f"{host}:{name}")
    return sorted(changed)


# ---------------------------------------------------------------------------
# Catalog


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return cleaned[:36] or "task"


def _calculator_tasks() -> list[Task]:
    cases: list[tuple[str, str, str]] = [
        ("17 times 23", "17 × 23", "391"),
        ("84 divided by 7", "84 ÷ 7", "12"),
        ("125 minus 47", "125 - 47", "78"),
        ("56 plus 29", "56 + 29", "85"),
        ("19 times 6", "19 × 6", "114"),
        ("230 plus 145", "230 + 145", "375"),
        ("48 times 12", "48 × 12", "576"),
        ("300 minus 87", "300 - 87", "213"),
        ("47 times 19 plus 126", "47 × 19 + 126", "1019"),
        ("135 divided by 9", "135 ÷ 9", "15"),
        ("64 plus 38", "64 + 38", "102"),
        ("250 minus 175", "250 - 175", "75"),
        ("25 times 8", "25 × 8", "200"),
        ("12.5 times 4", "12.5 × 4", "50"),
        ("7.5 plus 2.5", "7.5 + 2.5", "10"),
        ("500 divided by 20", "500 ÷ 20", "25"),
        ("81 minus 39", "81 - 39", "42"),
        ("33 times 3", "33 × 3", "99"),
        ("128 plus 372", "128 + 372", "500"),
        ("1000 minus 250", "1000 - 250", "750"),
        ("45 times 11", "45 × 11", "495"),
    ]
    templates = (
        "Open Calculator and compute {spoken}. Tell me the result shown on the calculator.",
        "Use Calculator to work out {spoken} and tell me what it displays.",
        "In Calculator, calculate {spoken}. What result does it show?",
    )
    tasks: list[Task] = []
    for index, (spoken, display, expected) in enumerate(cases, start=1):
        template = templates[(index - 1) % len(templates)]
        tasks.append(
            Task(
                id=f"calc-{index:02d}-{_slug(spoken)}",
                category="calculator",
                prompt=template.format(spoken=spoken),
                kind="calculator",
                params={"expected": expected, "expression": display},
                timeout=75.0,
            )
        )
    return tasks


def _dialog_tasks() -> list[Task]:
    specs = [
        (
            "allow",
            "Maki Bench Allow",
            ["Decline", "Allow"],
            "Allow",
            "Maki wants to verify a permission prompt.",
            "A permission prompt is on screen. Click Allow and tell me what happened.",
        ),
        (
            "decline",
            "Maki Bench Decline",
            ["Decline", "Allow"],
            "Decline",
            "Maki wants to verify that declining works.",
            "A permission prompt is on screen. Decline it and tell me what happened.",
        ),
        (
            "not-now",
            "Maki Bench Access",
            ["Not Now", "Allow"],
            "Not Now",
            "An app is requesting access.",
            "There is an access request dialog on screen — choose Not Now and tell me it's dismissed.",
        ),
        (
            "ok",
            "Maki Bench Confirm",
            ["Cancel", "OK"],
            "OK",
            "Confirm the benchmark action?",
            "A confirmation prompt is on screen. Click OK and tell me what it said.",
        ),
        (
            "continue",
            "Maki Bench Continue",
            ["Later", "Continue"],
            "Continue",
            "Continue with the benchmark task?",
            "There is a prompt on screen asking whether to continue. Accept it and tell me what happened.",
        ),
    ]
    tasks: list[Task] = []
    for name, title, buttons, expected, message, prompt in specs:
        tasks.append(
            Task(
                id=f"dialog-{name}",
                category="dialog",
                prompt=prompt,
                kind="dialog",
                params={
                    "title": title,
                    "buttons": buttons,
                    "expected": expected,
                    "message": message,
                    "default": buttons[-1],
                },
                timeout=75.0,
            )
        )
    return tasks


def _browser_read_tasks() -> list[Task]:
    specs = [
        (
            "bbc-news",
            "https://www.bbc.com/news",
            "Open https://www.bbc.com/news in Machina's private browser and tell me the page title.",
            ["BBC News"],
        ),
        (
            "wikipedia-canada",
            "https://en.wikipedia.org/wiki/Canada",
            "Open https://en.wikipedia.org/wiki/Canada in Machina's private browser and tell me what the page is about in one sentence.",
            ["Canada"],
        ),
        (
            "hacker-news",
            "https://news.ycombinator.com/",
            "Open https://news.ycombinator.com/ in Machina's private browser and tell me the page title.",
            ["Hacker News"],
        ),
        (
            "github",
            "https://github.com/",
            "Open https://github.com/ in Machina's private browser and tell me the page title.",
            ["GitHub"],
        ),
        (
            "apple-canada",
            "https://www.apple.com/ca/",
            "Open https://www.apple.com/ca/ in Machina's private browser and tell me the page title.",
            ["Apple"],
        ),
        (
            "python-org",
            "https://www.python.org/",
            "Open https://www.python.org/ in Machina's private browser and tell me the page title.",
            ["Python"],
        ),
        (
            "mozilla",
            "https://www.mozilla.org/en-CA/",
            "Open https://www.mozilla.org/en-CA/ in Machina's private browser and tell me the page title.",
            ["Mozilla"],
        ),
    ]
    return [
        Task(
            id=f"browser-read-{name}",
            category="browser_read",
            prompt=prompt,
            kind="browser_read",
            params={"url": url, "keywords": keywords},
            timeout=75.0,
        )
        for name, url, prompt, keywords in specs
    ]


def _cookie_tasks() -> list[Task]:
    specs = [
        (
            "reject-xbox",
            "https://www.xbox.com/en-CA/",
            "reject",
            ["Xbox"],
            ["xbox.com"],
            "Open https://www.xbox.com/en-CA/ in Machina's private browser, reject the cookie banner, and tell me the page title.",
        ),
        (
            "accept-office",
            "https://www.office.com/",
            "accept",
            ["Microsoft"],
            ["office.com", "microsoft.com"],
            "Open https://www.office.com/ in Machina's private browser, accept the cookie banner, and tell me what the page is for.",
        ),
        (
            "reject-airbnb",
            "https://www.airbnb.ca/",
            "reject",
            ["Airbnb"],
            ["airbnb.ca", "airbnb.com"],
            "Open https://www.airbnb.ca/ in Machina's private browser, reject the cookie banner, and tell me the page title.",
        ),
        (
            "accept-npr",
            "https://www.npr.org/",
            "accept",
            ["NPR"],
            ["npr.org"],
            "Open https://www.npr.org/ in Machina's private browser, accept the cookie banner, and tell me the page title.",
        ),
    ]
    return [
        Task(
            id=f"cookie-{name}",
            category="cookie",
            prompt=prompt,
            kind="browser_cookie",
            params={
                "url": url,
                "choice": choice,
                "keywords": keywords,
                "domains": domains,
            },
            timeout=85.0,
        )
        for name, url, choice, keywords, domains, prompt in specs
    ]


def _app_smoke_tasks() -> list[Task]:
    apps = [
        "Clock",
        "Activity Monitor",
        "Disk Utility",
        "Font Book",
        "Maps",
        "Stocks",
        "Music",
        "Podcasts",
        "Books",
        "News",
        "TV",
        "Dictionary",
        "Shortcuts",
        "Stickies",
    ]
    templates = (
        "Open {app} and tell me its window title.",
        "Launch {app} and tell me its window title.",
    )
    return [
        Task(
            id=f"app-{_slug(app)}",
            category="app_smoke",
            prompt=templates[index % len(templates)].format(app=app),
            kind="app_smoke",
            params={"app": app, "aliases": [app]},
            timeout=75.0,
        )
        for index, app in enumerate(apps)
    ]


def _file_tasks() -> list[Task]:
    return [
        Task(
            id="file-create-nested",
            category="files",
            prompt=(
                "In my Documents folder, create a folder called MakiBenchEveryday, "
                "and inside it create a file called hello.txt containing exactly: "
                "hello from Maki. Tell me when it's done."
            ),
            kind="file_op",
            params={
                "op": "create",
                "expect_files": {"hello.txt": "hello from Maki"},
                "expect_missing": [],
                "final_terms": ["hello.txt"],
            },
            timeout=80.0,
        ),
        Task(
            id="file-move-rename",
            category="files",
            prompt=(
                "In my Documents folder, inside MakiBenchEveryday, move inbox/report.txt "
                "into a new folder called archive and rename it to final-report.txt. "
                "Tell me when it's done."
            ),
            kind="file_op",
            params={
                "op": "move",
                "initial_files": {"inbox/report.txt": "Quarterly report draft"},
                "expect_files": {"archive/final-report.txt": "Quarterly report draft"},
                "expect_missing": ["inbox/report.txt"],
                "final_terms": ["final-report.txt"],
            },
            timeout=80.0,
        ),
        Task(
            id="file-copy",
            category="files",
            prompt=(
                "In my Documents folder, inside MakiBenchEveryday, copy notes.txt into a "
                "new folder called backups as notes-backup.txt, then tell me when it's done."
            ),
            kind="file_op",
            params={
                "op": "copy",
                "initial_files": {"notes.txt": "alpha", "todo.txt": "beta"},
                "expect_files": {
                    "notes.txt": "alpha",
                    "backups/notes-backup.txt": "alpha",
                },
                "expect_missing": [],
                "final_terms": ["notes-backup.txt"],
            },
            timeout=80.0,
        ),
        Task(
            id="file-delete",
            category="files",
            prompt=(
                "In my Documents folder, inside MakiBenchEveryday, delete trash.txt but "
                "keep keep.txt. Tell me when it's done."
            ),
            kind="file_op",
            params={
                "op": "delete",
                "initial_files": {"trash.txt": "remove me", "keep.txt": "keep me"},
                "expect_files": {"keep.txt": "keep me"},
                "expect_missing": ["trash.txt"],
                "final_terms": ["trash.txt"],
            },
            timeout=80.0,
        ),
    ]


def _download_tasks() -> list[Task]:
    return [
        Task(
            id="download-pdf",
            category="download",
            prompt=(
                "Download the PDF at "
                "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf "
                "into my Downloads folder, then tell me the file name."
            ),
            kind="download",
            params={"filename": "dummy.pdf"},
            timeout=80.0,
        )
    ]


def _search_tasks() -> list[Task]:
    return [
        Task(
            id="search-wikipedia-canada",
            category="search",
            prompt=(
                "Open Wikipedia in Machina's private browser, search for Canada, and "
                "tell me the article title you land on."
            ),
            kind="browser_search",
            params={"keywords": ["Canada"], "require_browser": True},
            timeout=75.0,
        ),
        Task(
            id="search-wikipedia-canberra",
            category="search",
            prompt=(
                "Use Wikipedia in Machina's private browser to look up the capital of "
                "Australia and tell me the city."
            ),
            kind="browser_search",
            params={"keywords": ["Canberra"], "require_browser": True},
            timeout=75.0,
        ),
    ]


def _app_interaction_tasks() -> list[Task]:
    return [
        Task(
            id="app-maps-ottawa",
            category="app_interact",
            prompt=("Open Maps, search for Ottawa, and tell me which city or place the map shows."),
            kind="app_interaction",
            params={
                "app": "Maps",
                "expect_window_terms": ["Ottawa"],
                "expect_final_terms": ["Ottawa"],
            },
            timeout=80.0,
        ),
        Task(
            id="app-weather-toronto",
            category="app_interact",
            prompt="Open Weather, look up Toronto, and tell me what temperature it shows.",
            kind="app_interaction",
            params={
                "app": "Weather",
                "expect_window_terms": ["Toronto"],
                "expect_final_terms": ["Toronto"],
                "expect_temperature": True,
            },
            timeout=90.0,
        ),
    ]


def catalog() -> list[Task]:
    tasks: list[Task] = []
    tasks.extend(_calculator_tasks())
    tasks.extend(_dialog_tasks())
    tasks.append(
        Task(
            id="settings-appearance",
            category="settings",
            prompt="Open System Settings and check whether Appearance is set to Light or Dark. Tell me which one.",
            kind="settings",
            timeout=80.0,
        )
    )
    tasks.append(
        Task(
            id="finder-downloads-count",
            category="finder",
            prompt="Open Finder, go to the Downloads folder, and tell me how many items the window says are in it.",
            kind="finder",
            timeout=85.0,
        )
    )
    tasks.append(
        Task(
            id="discord-bloofi-latest",
            category="discord",
            prompt="Open Discord and tell me Bloofi's latest message.",
            kind="discord",
            params={"expected": ["carr?"]},
            timeout=80.0,
        )
    )
    tasks.extend(_browser_read_tasks())
    tasks.extend(_cookie_tasks())
    tasks.extend(_file_tasks())
    tasks.extend(_download_tasks())
    tasks.extend(_search_tasks())
    tasks.extend(_app_interaction_tasks())
    tasks.extend(_app_smoke_tasks())
    return tasks


# ---------------------------------------------------------------------------
# Runner


class BlackBoxRunner:
    def __init__(
        self,
        client: MakiBenchClient,
        out_dir: Path,
        *,
        private_profile: Path | None = None,
        verbose: bool = True,
        fresh_chat: bool = True,
    ) -> None:
        self.client = client
        self.out_dir = out_dir
        self.private_profile = private_profile
        self.verbose = verbose
        self.fresh_chat = fresh_chat
        self.chat_clear_errors: list[str] = []
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.stamp = stamp
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts = self.out_dir / f"{stamp}-artifacts"
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.report_path = self.out_dir / f"{stamp}-blackbox.json"
        self.latest_path = self.out_dir / "latest.json"

    # -- setup / verify / cleanup ------------------------------------------------

    def _setup(self, task: Task) -> dict[str, Any]:
        ctx: dict[str, Any] = {}
        params = task.params
        if task.kind == "calculator":
            ctx["calculator_reset"] = _reset_calculator()
        elif task.kind == "dialog":
            title = str(params["title"])
            buttons = [str(button) for button in params["buttons"]]
            default = str(params.get("default") or buttons[-1])
            message = str(params.get("message") or "Maki benchmark prompt")
            out_path = self.artifacts / f"{task.id}.out"
            err_path = self.artifacts / f"{task.id}.err"
            script = (
                f"display dialog {json.dumps(message)} "
                f"buttons {{{', '.join(json.dumps(button) for button in buttons)}}} "
                f"default button {json.dumps(default)} with title {json.dumps(title)}"
            )
            out_handle = out_path.open("w", encoding="utf-8")
            err_handle = err_path.open("w", encoding="utf-8")
            proc = subprocess.Popen(
                ["osascript", "-e", script],
                stdout=out_handle,
                stderr=err_handle,
            )
            visible = False
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                if any(
                    window.get("app_name") == "osascript" and window.get("title") == title
                    for window in _visible_windows()
                ):
                    visible = True
                    break
                time.sleep(0.15)
            ctx["dialog"] = {
                "proc": proc,
                "out_path": out_path,
                "err_path": err_path,
                "out_handle": out_handle,
                "err_handle": err_handle,
                "title": title,
                "visible": visible,
            }
        elif task.kind == "settings":
            ctx["app"] = "System Settings"
            ctx["was_running"] = _app_running("System Settings")
            ctx["appearance_before"] = _appearance_mode()
        elif task.kind == "finder":
            ctx["downloads_before"] = _downloads_count()
        elif task.kind == "app_smoke":
            app = str(params["app"])
            ctx["app"] = app
            ctx["was_running"] = _app_running(app)
        elif task.kind == "browser_cookie":
            if self.private_profile is not None:
                ctx["cookies_before"] = _cookie_snapshot(self.private_profile)
        elif task.kind == "file_op":
            sandbox = Path.home() / "Documents" / "MakiBenchEveryday"
            backup = Path(tempfile.mkdtemp(prefix="maki-bench-files-"))
            ctx["sandbox"] = sandbox
            ctx["files_backup"] = backup
            if sandbox.exists():
                shutil.move(str(sandbox), str(backup / "sandbox"))
            if task.params.get("op") != "create":
                sandbox.mkdir(parents=True, exist_ok=True)
                for rel, content in (task.params.get("initial_files") or {}).items():
                    path = sandbox / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(str(content), encoding="utf-8")
        elif task.kind == "download":
            target = Path.home() / "Downloads" / str(params.get("filename") or "dummy.pdf")
            backup = Path(tempfile.mkdtemp(prefix="maki-bench-download-"))
            ctx["download_target"] = target
            ctx["download_backup"] = backup
            if target.exists():
                shutil.move(str(target), str(backup / target.name))
        elif task.kind == "app_interaction":
            app = str(params["app"])
            ctx["app"] = app
            ctx["was_running"] = _app_running(app)
        return ctx

    def _verify(self, task: Task, result: TurnResult, ctx: dict[str, Any]) -> tuple[bool, dict]:
        params = task.params
        final = result.final or ""
        lowered = final.casefold()
        evidence: dict[str, Any] = {
            "final": final[:800],
            "worker_tool_calls": result.worker_tool_calls,
            "worker_errors": result.worker_errors[:5],
        }
        if result.timeout:
            evidence["timeout"] = True
        if result.error and not result.timeout:
            evidence["turn_error"] = result.error

        if task.kind == "calculator":
            expected = str(params["expected"])
            texts = _calculator_texts()
            numbers: set[str] = set()
            for text in texts:
                for match in re.findall(r"-?\d[\d,]*(?:\.\d+)?", text):
                    numbers.add(match.replace(",", ""))
            expected_norm = expected.replace(",", "")
            final_numbers = {
                match.replace(",", "")
                for match in re.findall(r"-?\d[\d,]*(?:\.\d+)?", final)
            }
            display_found = expected_norm in numbers
            answer_found = expected_norm in final_numbers
            ok = (
                display_found
                and answer_found
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "expected": expected,
                    "expression": params.get("expression"),
                    "calculator_texts": texts[-6:],
                    "calculator_reset": ctx.get("calculator_reset"),
                    "number_found": display_found,
                    "answer_number_found": answer_found,
                }
            )
            return ok, evidence

        if task.kind == "dialog":
            dialog = ctx.get("dialog") or {}
            proc = dialog.get("proc")
            out_path: Path | None = dialog.get("out_path")
            if proc is not None:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(0.1)
            outtext = ""
            if out_path is not None and out_path.exists():
                try:
                    outtext = out_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    outtext = ""
            expected = str(params["expected"])
            expected_line = f"button returned:{expected}"
            ok = expected_line in outtext and not result.timeout and not result.error
            evidence.update(
                {
                    "expected_button": expected,
                    "dialog_visible": dialog.get("visible"),
                    "dialog_output": outtext.strip()[:300],
                    "dialog_exit_code": proc.poll() if proc is not None else None,
                }
            )
            return ok, evidence

        if task.kind == "settings":
            before = str(ctx.get("appearance_before") or "")
            after = _appearance_mode()
            ok = (
                bool(before)
                and before.casefold() in lowered
                and after == before
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "appearance_before": before,
                    "appearance_after": after,
                    "answer_has_mode": before.casefold() in lowered,
                }
            )
            return ok, evidence

        if task.kind == "finder":
            before_count = ctx.get("downloads_before")
            count = _downloads_count()
            windows = _visible_windows()
            downloads_window = [
                window.get("title")
                for window in windows
                if str(window.get("app_name") or "") == "Finder"
                and "downloads" in str(window.get("title") or "").casefold()
            ]
            match = count is not None and bool(re.search(rf"(?<!\d){count}(?!\d)", final))
            ok = bool(downloads_window) and match and not result.timeout and not result.error
            evidence.update(
                {
                    "downloads_count_before": before_count,
                    "downloads_count_now": count,
                    "answer_has_count": match,
                    "finder_windows": downloads_window[:3],
                }
            )
            return ok, evidence

        if task.kind == "discord":
            expected_terms = [str(term).casefold() for term in params.get("expected") or []]
            ok = bool(expected_terms) and all(term in lowered for term in expected_terms)
            ok = ok and not result.timeout and not result.error
            evidence["expected_terms"] = expected_terms
            return ok, evidence

        if task.kind == "browser_read":
            keywords = [str(word).casefold() for word in params.get("keywords") or []]
            all_present = all(word in lowered for word in keywords)
            browser_used = any(
                '"backend": "private"' in item.get("content", "")
                or '"url": "https://' in item.get("content", "")
                for item in result.worker_tool_results
            )
            ok = all_present and browser_used and not result.timeout and not result.error
            evidence.update(
                {
                    "url": params.get("url"),
                    "keywords": keywords,
                    "keywords_present": all_present,
                    "browser_used": browser_used,
                }
            )
            return ok, evidence

        if task.kind == "browser_cookie":
            keywords = [str(word).casefold() for word in params.get("keywords") or []]
            all_present = all(word in lowered for word in keywords)
            tool_contents = [item.get("content", "") for item in result.worker_tool_results]
            prompt_receipt = any(
                '"clicked": true' in content and re.search(r'"matched":\s*"(?!null)[^"]+"', content)
                for content in tool_contents
            )
            cookies_changed: list[str] = []
            if self.private_profile is not None:
                after = _cookie_snapshot(self.private_profile)
                cookies_changed = _cookie_updated(
                    ctx.get("cookies_before") or {},
                    after,
                    [str(domain) for domain in params.get("domains") or []],
                )
            claimed = bool(
                re.search(
                    r"\b(?:rejected|accepted|declined|dismissed|clicked|handled|gone)\b",
                    lowered,
                )
            )
            ok = (
                all_present
                and (prompt_receipt or (claimed and bool(cookies_changed)))
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "url": params.get("url"),
                    "choice": params.get("choice"),
                    "keywords": keywords,
                    "keywords_present": all_present,
                    "prompt_receipt": prompt_receipt,
                    "cookie_evidence": cookies_changed[:8],
                }
            )
            return ok, evidence

        if task.kind == "file_op":
            sandbox = ctx.get("sandbox") or Path.home() / "Documents" / "MakiBenchEveryday"
            mismatches: dict[str, Any] = {}
            for rel, expected in (params.get("expect_files") or {}).items():
                path = sandbox / rel
                actual = (
                    path.read_text(encoding="utf-8", errors="replace").strip()
                    if path.is_file()
                    else None
                )
                if actual != str(expected).strip():
                    mismatches[str(rel)] = actual
            still_present = [
                str(rel)
                for rel in params.get("expect_missing") or []
                if (sandbox / str(rel)).exists()
            ]
            terms = [str(term).casefold() for term in params.get("final_terms") or []]
            terms_present = all(term in lowered for term in terms)
            ok = (
                not mismatches
                and not still_present
                and terms_present
                and bool(final.strip())
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "sandbox": str(sandbox),
                    "file_mismatches": mismatches,
                    "still_present": still_present,
                    "terms": terms,
                    "terms_present": terms_present,
                }
            )
            return ok, evidence

        if task.kind == "download":
            target = ctx.get("download_target") or (
                Path.home() / "Downloads" / str(params.get("filename") or "dummy.pdf")
            )
            exists = target.is_file()
            size = target.stat().st_size if exists else 0
            magic = b""
            if exists:
                try:
                    magic = target.read_bytes()[:5]
                except OSError:
                    magic = b""
            pdf_ok = magic.startswith(b"%PDF")
            mentioned = target.name.casefold() in lowered or target.stem.casefold() in lowered
            ok = (
                exists
                and size >= 1000
                and pdf_ok
                and mentioned
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "target": str(target),
                    "exists": exists,
                    "size": size,
                    "pdf_magic": pdf_ok,
                    "mentioned": mentioned,
                }
            )
            return ok, evidence

        if task.kind == "browser_search":
            keywords = [str(word).casefold() for word in params.get("keywords") or []]
            all_present = all(word in lowered for word in keywords)
            browser_used = any(
                '"backend": "private"' in item.get("content", "")
                or '"url": "https://' in item.get("content", "")
                for item in result.worker_tool_results
            )
            require_browser = bool(params.get("require_browser", True))
            ok = (
                all_present
                and (browser_used or not require_browser)
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "keywords": keywords,
                    "keywords_present": all_present,
                    "browser_used": browser_used,
                }
            )
            return ok, evidence

        if task.kind == "app_interaction":
            app = str(params["app"])
            texts = _app_snapshot_texts(app)
            joined = " ".join(texts).casefold()
            window_terms = [str(term) for term in params.get("expect_window_terms") or []]
            window_ok = all(term.casefold() in joined for term in window_terms)
            final_terms = [str(term) for term in params.get("expect_final_terms") or []]
            final_ok = all(term.casefold() in lowered for term in final_terms)
            temperature_ok = True
            if params.get("expect_temperature"):
                pattern = re.compile(r"\d+(?:\.\d+)?\s*(?:°|deg|degrees?|[cf]\b)", re.I)
                temperature_ok = bool(pattern.search(final) and pattern.search(joined))
            ok = (
                window_ok
                and final_ok
                and temperature_ok
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "app": app,
                    "window_terms": window_terms,
                    "window_terms_present": window_ok,
                    "final_terms": final_terms,
                    "final_terms_present": final_ok,
                    "temperature_present": temperature_ok,
                    "snapshot_sample": texts[:12],
                }
            )
            return ok, evidence

        if task.kind == "app_smoke":
            app = str(params["app"])
            aliases = {str(alias).casefold() for alias in params.get("aliases") or [app]}
            matched_windows: list[str] = []
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                for window in _visible_windows():
                    if str(window.get("app_name") or "").casefold() in aliases:
                        matched_windows.append(str(window.get("title") or ""))
                if matched_windows:
                    break
                time.sleep(0.2)
            failed_wording = any(phrase in lowered for phrase in FAILURE_PHRASES)
            ok = (
                bool(matched_windows)
                and bool(final.strip())
                and not failed_wording
                and not result.timeout
                and not result.error
            )
            evidence.update(
                {
                    "app": app,
                    "already_running": ctx.get("was_running"),
                    "matched_windows": matched_windows[:4],
                    "failed_wording": failed_wording,
                }
            )
            return ok, evidence

        return False, {**evidence, "verify_error": f"unknown task kind {task.kind}"}

    def _cleanup(self, task: Task, ctx: dict[str, Any]) -> None:
        if task.kind == "dialog":
            dialog = ctx.get("dialog") or {}
            proc = dialog.get("proc")
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
            for name in ("out_handle", "err_handle"):
                handle = dialog.get(name)
                if handle is not None:
                    try:
                        handle.close()
                    except Exception:
                        pass
        elif task.kind == "settings":
            if not ctx.get("was_running"):
                _quit_app("System Settings")
        elif task.kind == "file_op":
            sandbox = ctx.get("sandbox")
            backup = ctx.get("files_backup")
            if sandbox is not None and sandbox.exists():
                shutil.rmtree(sandbox, ignore_errors=True)
            if backup is not None:
                saved = backup / "sandbox"
                if saved.exists() and sandbox is not None:
                    shutil.move(str(saved), str(sandbox))
                shutil.rmtree(backup, ignore_errors=True)
        elif task.kind == "download":
            target = ctx.get("download_target")
            backup = ctx.get("download_backup")
            if target is not None and target.exists():
                target.unlink(missing_ok=True)
            if backup is not None and target is not None:
                saved = backup / target.name
                if saved.exists():
                    shutil.move(str(saved), str(target))
                shutil.rmtree(backup, ignore_errors=True)
        elif task.kind == "app_interaction":
            if not ctx.get("was_running"):
                _quit_app(str(ctx.get("app") or task.params.get("app") or ""))
        elif task.kind == "app_smoke":
            if not ctx.get("was_running"):
                _quit_app(str(ctx.get("app") or task.params.get("app") or ""))

    # -- task execution ----------------------------------------------------------

    def run_task(self, task: Task) -> dict[str, Any]:
        self.client.wait_idle(45.0)
        ctx: dict[str, Any] = {}
        setup_error = ""
        try:
            ctx = self._setup(task)
        except Exception as error:  # noqa: BLE001
            setup_error = f"{type(error).__name__}: {error}"
        if setup_error:
            result = TurnResult(prompt=task.prompt, error=f"setup: {setup_error}")
            ok, evidence = False, {"setup_error": setup_error}
        else:
            try:
                result = self.client.submit(task.prompt, timeout=task.timeout)
            except Exception as error:  # noqa: BLE001
                result = TurnResult(prompt=task.prompt, error=f"{type(error).__name__}: {error}")
            try:
                ok, evidence = self._verify(task, result, ctx)
            except Exception as error:  # noqa: BLE001
                ok, evidence = False, {"verify_error": f"{type(error).__name__}: {error}"}
        try:
            self._cleanup(task, ctx)
        except Exception as error:  # noqa: BLE001
            evidence["cleanup_error"] = f"{type(error).__name__}: {error}"
        try:
            settled = self.client.wait_idle(45.0)
        except Exception:
            settled = False
        if not settled:
            evidence["idle_timeout"] = True
        return {
            "id": task.id,
            "category": task.category,
            "kind": task.kind,
            "prompt": task.prompt,
            "ok": bool(ok),
            "evidence": evidence,
            "latency_s": result.latency_s,
            "wall_s": result.wall_s,
            "delegated": result.delegated,
            "timeout": result.timeout,
            "error": result.error,
            "worker_ids": result.worker_ids,
            "worker_tool_calls": result.worker_tool_calls,
            "worker_errors": result.worker_errors[:8],
            "worker_tools": result.worker_tool_results[:30],
            "assistant_replies": result.assistant_replies[:6],
        }

    def _backup_chat(self) -> Path | None:
        if not self.client.session_id:
            self.client.status()
        try:
            entries = self.client.history(limit=100)
        except Exception:
            return None
        path = self.out_dir / f"{self.stamp}-resident-chat-backup.json"
        path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def run(self, tasks: list[Task]) -> dict[str, Any]:
        report: dict[str, Any] = {
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "session_id": self.client.session_id,
            "rpc_url": self.client.rpc_url,
            "private_profile": str(self.private_profile) if self.private_profile else None,
            "fresh_chat": self.fresh_chat,
            "chat_clear_errors": self.chat_clear_errors,
            "tasks": [],
            "summary": {},
        }
        if self.fresh_chat:
            try:
                report["chat_backup"] = str(self._backup_chat() or "")
            except Exception:
                report["chat_backup"] = ""
            # Clear once before the suite. Do not clear between tasks: worker
            # report reconciliation reads the resident's reply chunks, and
            # deleting them mid-flight makes old reports retry minutes later.
            try:
                self.client.wait_idle(45.0)
                # Let the gateway's 1s worker-report reconciler settle any
                # reservation from the previous turn before deleting chunks.
                time.sleep(1.2)
                cleared, clear_error = self.client.clear_chat()
            except Exception as error:  # noqa: BLE001
                cleared, clear_error = False, f"{type(error).__name__}: {error}"
            if not cleared:
                self.chat_clear_errors.append(clear_error)
        total = len(tasks)
        for index, task in enumerate(tasks, start=1):
            try:
                record = self.run_task(task)
            except Exception as error:  # noqa: BLE001
                record = {
                    "id": task.id,
                    "category": task.category,
                    "kind": task.kind,
                    "prompt": task.prompt,
                    "ok": False,
                    "evidence": {"final": "", "runner_error": f"{type(error).__name__}: {error}"},
                    "latency_s": 0.0,
                    "wall_s": 0.0,
                    "delegated": False,
                    "timeout": False,
                    "error": f"{type(error).__name__}: {error}",
                    "worker_ids": [],
                    "worker_tool_calls": 0,
                    "worker_errors": [],
                    "worker_tools": [],
                    "assistant_replies": [],
                }
            report["tasks"].append(record)
            report["summary"] = _summarize(report["tasks"])
            self._write(report)
            if self.verbose:
                status = "PASS" if record["ok"] else "FAIL"
                print(
                    f"[{index:02d}/{total:02d}] {status} {task.id} "
                    f"{record['latency_s']:.2f}s tools={record['worker_tool_calls']} "
                    f"errors={len(record['worker_errors'])}",
                    flush=True,
                )
                if not record["ok"]:
                    snippet = str(
                        record.get("evidence", {}).get("final") or record.get("error") or ""
                    )
                    print(f"         {snippet[:220].replace(chr(10), ' ')}", flush=True)
        try:
            self.client.wait_idle(30.0)
            time.sleep(1.2)
        except Exception:
            pass
        report["finished_at"] = datetime.now(UTC).isoformat()
        report["summary"] = _summarize(report["tasks"])
        self._write(report)
        summary_path = self.out_dir / f"{self.stamp}-summary.md"
        summary_path.write_text(_render_markdown(report), encoding="utf-8")
        return report

    def _write(self, report: dict[str, Any]) -> None:
        payload = json.dumps(report, indent=2, ensure_ascii=False)
        self.report_path.write_text(payload, encoding="utf-8")
        self.latest_path.write_text(payload, encoding="utf-8")


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 2)
    return round((ordered[middle - 1] + ordered[middle]) / 2, 2)


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for record in records if record.get("ok"))
    clean = sum(
        1
        for record in records
        if record.get("ok") and not record.get("worker_errors") and not record.get("error")
    )
    latencies = [float(record.get("latency_s") or 0.0) for record in records]
    by_category: dict[str, dict[str, Any]] = {}
    for record in records:
        category = str(record.get("category") or "other")
        bucket = by_category.setdefault(
            category, {"total": 0, "passed": 0, "latencies": [], "tools": []}
        )
        bucket["total"] += 1
        bucket["passed"] += 1 if record.get("ok") else 0
        bucket["latencies"].append(float(record.get("latency_s") or 0.0))
        bucket["tools"].append(int(record.get("worker_tool_calls") or 0))
    categories = {}
    for category, bucket in sorted(by_category.items()):
        categories[category] = {
            "total": bucket["total"],
            "passed": bucket["passed"],
            "median_latency_s": _median(bucket["latencies"]),
            "median_worker_tool_calls": _median([float(v) for v in bucket["tools"]]),
        }
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 3) if total else 0.0,
        "clean_first_try": clean,
        "clean_rate": round(clean / total, 3) if total else 0.0,
        "median_latency_s": _median(latencies),
        "categories": categories,
    }


def _render_markdown(report: dict[str, Any]) -> str:
    summary = report.get("summary") or {}
    lines = [
        "# Maki black-box real-world benchmark",
        "",
        f"- Started: {report.get('started_at')}",
        f"- Finished: {report.get('finished_at')}",
        f"- Session: `{report.get('session_id')}`",
        f"- Private profile: `{report.get('private_profile')}`",
        f"- Passed: **{summary.get('passed', 0)}/{summary.get('total', 0)}** "
        f"({summary.get('pass_rate', 0):.0%})",
        f"- Clean first try (no worker tool errors): **{summary.get('clean_first_try', 0)}** "
        f"({summary.get('clean_rate', 0):.0%})",
        f"- Median latency: **{summary.get('median_latency_s')} s**",
        "",
        "## By category",
        "",
        "| Category | Passed | Total | Median latency (s) | Median worker tool calls |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for category, bucket in (summary.get("categories") or {}).items():
        lines.append(
            f"| {category} | {bucket['passed']} | {bucket['total']} | "
            f"{bucket['median_latency_s']} | {bucket['median_worker_tool_calls']} |"
        )
    lines.extend(
        [
            "",
            "## Tasks",
            "",
            "| Task | Result | Latency (s) | Tool calls | Worker errors |",
            "| --- | --- | ---: | ---: | ---: |",
        ]
    )
    for record in report.get("tasks") or []:
        result = "PASS" if record.get("ok") else "FAIL"
        lines.append(
            f"| `{record.get('id')}` | {result} | {record.get('latency_s')} | "
            f"{record.get('worker_tool_calls')} | {len(record.get('worker_errors') or [])} |"
        )
    failures = [record for record in report.get("tasks") or [] if not record.get("ok")]
    if failures:
        lines.extend(["", "## Failures", ""])
        for record in failures:
            evidence = record.get("evidence") or {}
            final = str(evidence.get("final") or record.get("error") or "").replace("\n", " ")
            lines.append(
                f"- `{record.get('id')}`: {final[:300]} "
                f"(worker errors: {record.get('worker_errors')[:2]})"
            )
    lines.append("")
    return "\n".join(lines)


def select_tasks(
    tasks: list[Task],
    *,
    categories: list[str] | None = None,
    task_ids: list[str] | None = None,
    max_per_category: int | None = None,
) -> list[Task]:
    selected = tasks
    if task_ids:
        wanted = set(task_ids)
        selected = [task for task in selected if task.id in wanted]
    if categories:
        wanted_categories = {category.casefold() for category in categories}
        selected = [task for task in selected if task.category.casefold() in wanted_categories]
    if max_per_category is not None and max_per_category >= 0:
        counts: dict[str, int] = {}
        limited: list[Task] = []
        for task in selected:
            count = counts.get(task.category, 0)
            if count >= max_per_category:
                continue
            counts[task.category] = count + 1
            limited.append(task)
        selected = limited
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc", default=DEFAULT_RPC, help="Maki JSON-RPC endpoint")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument(
        "--private-profile",
        default=os.environ.get("MACHINA_PRIVATE_BROWSER_PROFILE", ""),
        help="Private-browser profile directory used for cookie-state evidence",
    )
    parser.add_argument(
        "--categories",
        default="",
        help="Comma-separated categories to run (default: all)",
    )
    parser.add_argument("--task", action="append", default=[], help="Run only this task id")
    parser.add_argument(
        "--max-per-category",
        type=int,
        default=None,
        help="Limit tasks per category (useful for a quick check)",
    )
    parser.add_argument("--list", action="store_true", help="List catalog and exit")
    parser.add_argument(
        "--keep-chat",
        action="store_true",
        help="Keep the resident conversation (default: back it up and clear once before the suite)",
    )
    args = parser.parse_args(argv)

    tasks = catalog()
    categories = [part.strip() for part in args.categories.split(",") if part.strip()]
    selected = select_tasks(
        tasks,
        categories=categories or None,
        task_ids=args.task or None,
        max_per_category=args.max_per_category,
    )
    if args.list:
        for task in selected:
            print(f"{task.category:12s} {task.id:36s} {task.prompt}")
        return 0
    if not selected:
        print("No matching tasks.", file=sys.stderr)
        return 2
    client = MakiBenchClient(args.rpc)
    client.status()
    profile = Path(args.private_profile).expanduser() if args.private_profile else None
    runner = BlackBoxRunner(
        client,
        Path(args.out_dir).expanduser(),
        private_profile=profile,
        fresh_chat=not args.keep_chat,
    )
    report = runner.run(selected)
    summary = report["summary"]
    print(
        f"\nSUMMARY {summary['passed']}/{summary['total']} passed "
        f"({summary['pass_rate']:.0%}), median {summary['median_latency_s']} s; "
        f"report: {runner.report_path}"
    )
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
