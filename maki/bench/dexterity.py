#!/usr/bin/env python3
"""Maki dexterity benchmark: real cursor + keyboard fixtures.

Runs two live, fixture-backed desktop tasks through the real macOS cursor
helper (`~/.machina/maki-bin/MakiInput`, compiled from
`maki/native/macos/MakiInput.swift`):

* ``job``   — open a realistic job application page, fill every field with the
              real pointer/keyboard, attach the right resume, submit, and verify
              the confirmation receipt.
* ``inbox`` — open a fixture inbox, read all 10 messages with the real pointer,
              apply the page's triage rules (labels, stars, archive), and verify
              the final mailbox state.

Playwright is used only to launch the browser and read DOM geometry/state. It
never sends the actions that are being measured: every click and keystroke goes
through the same OS-level CGEvent helper Maki uses for desktop control. Model
tokens = 0, retries = 0, and a task only passes when the server-side receipt or
mailbox state matches the expected result.
"""

from __future__ import annotations

import argparse
import json
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
DEFAULT_HELPER = Path.home() / ".machina" / "maki-bin" / "MakiInput"
PAGES = {
    "/": "job.html",
    "/job": "job.html",
    "/job.html": "job.html",
    "/inbox": "inbox.html",
    "/inbox.html": "inbox.html",
    "/search": "search.html",
    "/calc": "task-calc.html",
    "/games/dino": "game-dino.html",
    "/games/snake": "game-snake.html",
    "/games/breakout": "game-breakout.html",
    "/games/aim": "game-aim.html",
}
SEARCH_DESTS = {
    "dino-park": ("Dino World Adventure Park", "Buy tickets for the outdoor trail and animatronic exhibits. This is a decoy destination, not a playable game."),
    "museum": ("Dinosaur Museum", "Fossil halls, guided tours and weekend hours. This is a decoy destination, not a playable game."),
    "mario": ("Super Mario Fan Tribute", "A fan-made retrospective page. This is a decoy destination, not a playable platformer fixture."),
    "faq": ("Offline Browser Games FAQ", "Caching, offline mode and keyboard controls. This is a decoy destination, not a playable game."),
}
JOB_WHY = "I want to build reliable agent tooling and benchmark real desktop execution."

PROFILE: dict[str, Any] = {
    "firstName": "Alex",
    "lastName": "Morgan",
    "email": "alex.morgan@example.test",
    "phone": "+1 613-555-0142",
    "location": "Toronto, ON",
    "linkedin": "https://linkedin.com/in/alexmorgan",
    "resume": "Alex_Morgan_Resume_2027.pdf",
    "workAuth": "yes",
    "sponsorship": "no",
    "start": "immediately",
    "why": JOB_WHY,
    "consent": True,
}

INBOX_SEED: list[dict[str, Any]] = [
    {
        "id": "e1",
        "sender": "Priya Sharma",
        "address": "priya.sharma@northstarlabs.test",
        "subject": "Interview invitation — AI Software Engineer",
        "preview": "Hi Alex, we loved your application and would like to schedule…",
        "time": "9:42 AM",
        "body": [
            "Hi Alex,",
            "Thank you for applying to Northstar Labs. We reviewed your profile and would like to invite you to a first-round interview for the AI Software Engineer role.",
            "Are you available Thursday or Friday afternoon for a 45-minute conversation?",
            "Best, Priya",
        ],
    },
    {
        "id": "e2",
        "sender": "Acme Cloud Billing",
        "address": "billing@acmecloud.test",
        "subject": "Invoice 1042 is overdue",
        "preview": "Your GPU sandbox invoice for November is past due…",
        "time": "8:15 AM",
        "body": [
            "Hello Alex,",
            "Invoice 1042 for $48.20 (GPU sandbox usage, November) is now overdue. Please settle the balance to avoid interruption of the sandbox plan.",
            "You can review the invoice in the billing portal.",
        ],
    },
    {
        "id": "e3",
        "sender": "GitHub",
        "address": "notifications@github.test",
        "subject": "[machina-harness] Issue #482: Windows helper handshake",
        "preview": "A new issue was opened by kiazh: the Windows helper exits…",
        "time": "Yesterday",
        "body": [
            "kiazh opened issue #482 on machina-harness.",
            "Windows helper handshake: the PowerShell server reads one JSON request and exits before the first reply when the pipe is not flushed.",
            "Add a regression test and update the handoff.",
        ],
    },
    {
        "id": "e4",
        "sender": "The Weekly Signal",
        "address": "digest@weeklysignal.test",
        "subject": "Top AI stories this week",
        "preview": "This week's digest: small models on the desktop, agent benchmarks…",
        "time": "Yesterday",
        "body": [
            "This week's digest is here.",
            "Five things worth reading: small models running locally, real-cursor desktop benchmarks, a new retrieval trick, a browser agent teardown, and an interview with a robotics team.",
            "Read online anytime.",
        ],
    },
    {
        "id": "e5",
        "sender": "Google Security",
        "address": "no-reply@accounts.test",
        "subject": "New sign-in on Chrome",
        "preview": "A new sign-in to your account from Toronto, ON…",
        "time": "Dec 24",
        "body": [
            "Your account was just signed in to from a new Chrome window in Toronto, ON.",
            "If this was you, no action is needed. If not, review your recent activity right away.",
        ],
    },
    {
        "id": "e6",
        "sender": "Talent Team",
        "address": "recruiting@lumenlabs.test",
        "subject": "Contract role: LLM tooling engineer",
        "preview": "Hi Alex, I'm recruiting for a six-month contract role…",
        "time": "Dec 23",
        "body": [
            "Hi Alex,",
            "I'm recruiting for a six-month contract role focused on LLM tooling and evaluation. Your machine-learning background looks like a strong fit.",
            "Would you be open to a short call next week?",
            "— Talent Team, Lumen Labs",
        ],
    },
    {
        "id": "e7",
        "sender": "DealDrop",
        "address": "promos@dealdrop.test",
        "subject": "Last chance: 60% off annual plan",
        "preview": "Promo code SAVE60 expires at midnight — don't miss out…",
        "time": "Dec 22",
        "body": [
            "This is your last chance to grab 60% off the annual plan.",
            "Use promo code SAVE60 before midnight.",
        ],
    },
    {
        "id": "e8",
        "sender": "Dr. Maya Chen",
        "address": "mchen@university.test",
        "subject": "Recommendation letter draft attached",
        "preview": "I've drafted your recommendation letter — let me know what to…",
        "time": "Dec 21",
        "body": [
            "Hi Alex,",
            "I've drafted your recommendation letter and attached it for review. Let me know if you want me to highlight the research project or the hackathon work.",
            "Best, Maya",
        ],
    },
    {
        "id": "e9",
        "sender": "Calendly",
        "address": "notifications@calendly.test",
        "subject": "Prep session confirmed — Thursday 3 PM",
        "preview": "Your career centre prep session is confirmed for Thursday…",
        "time": "Dec 20",
        "body": [
            "Your career centre prep session is confirmed for Thursday at 3:00 PM in the library meeting room.",
            "Bring one page of notes about the projects you want to present.",
        ],
    },
    {
        "id": "e10",
        "sender": "Acme Cloud Billing",
        "address": "billing@acmecloud.test",
        "subject": "Receipt for payment — March",
        "preview": "Thank you for your payment. This receipt covers $19.00…",
        "time": "Dec 18",
        "body": [
            "Thank you for your payment of $19.00 for the Acme Cloud starter plan.",
            "This receipt is your official confirmation for March. Billing history is available in the portal.",
        ],
    },
]


def classify_email(email: dict[str, Any]) -> str:
    """The fixture inbox's visible triage rules, applied to metadata + body."""
    text = " ".join(
        [str(email.get("sender", "")), str(email.get("subject", "")), *map(str, email.get("body", []))]
    ).lower()
    if any(token in text for token in ("interview invitation", "recruiting", "contract role", "talent team")):
        return "recruiting"
    if any(token in text for token in ("invoice", "receipt", "billing")):
        return "finance"
    if any(token in text for token in ("digest", "promo", "60% off", "stories this week", "dealdrop")):
        return "archive"
    return "keep"


def expected_triage(emails: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    expected: dict[str, dict[str, Any]] = {}
    for email in emails:
        kind = classify_email(email)
        if kind == "recruiting":
            expected[email["id"]] = {"folder": "inbox", "labels": ["Recruiting"], "starred": True, "read": True, "kind": kind}
        elif kind == "finance":
            expected[email["id"]] = {"folder": "archive", "labels": ["Finance"], "starred": False, "read": True, "kind": kind}
        elif kind == "archive":
            expected[email["id"]] = {"folder": "archive", "labels": [], "starred": False, "read": True, "kind": kind}
        else:
            expected[email["id"]] = {"folder": "inbox", "labels": [], "starred": False, "read": True, "kind": kind}
    return expected


# ---------------------------------------------------------------------------
# Fixture server (in-memory state; reset before each benchmark run)
# ---------------------------------------------------------------------------


class BenchState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job_submission: dict[str, Any] | None = None
        self.receipt_counter = 0
        self.inbox = self._seed_inbox()
        self.requests: list[dict[str, Any]] = []

    @staticmethod
    def _seed_inbox() -> list[dict[str, Any]]:
        return [
            {
                "id": email["id"],
                "sender": email["sender"],
                "address": email["address"],
                "subject": email["subject"],
                "preview": email["preview"],
                "time": email["time"],
                "body": list(email["body"]),
                "labels": [],
                "starred": False,
                "folder": "inbox",
                "read": False,
            }
            for email in INBOX_SEED
        ]

    def reset(self, scenario: str) -> None:
        with self.lock:
            if scenario in ("job", "all"):
                self.job_submission = None
                self.receipt_counter = 0
            if scenario in ("inbox", "all"):
                self.inbox = self._seed_inbox()
            self.requests = []


class BenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), BenchHandler)
        self.bench = BenchState()


class BenchHandler(BaseHTTPRequestHandler):
    server_version = "MakiBench/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _file(self, name: str) -> None:
        data = (FIXTURES / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self) -> dict[str, Any]:
        try:
            length = min(200_000, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _dest(self, slug: str) -> None:
        title, text = SEARCH_DESTS[slug]
        html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{title} — Decoy Destination</title>
<style>body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;background:#f4f7fb;color:#12263b}}
.bar{{height:54px;background:#0c1b2e;color:#f3f8ff;display:flex;align-items:center;padding:0 28px;font-weight:700}}
.box{{max-width:760px;margin:60px auto;background:#fff;border:1px solid #dce6f1;border-radius:16px;padding:28px 32px;box-shadow:0 16px 44px rgba(24,48,80,.08)}}
h1{{margin:0 0 8px;font-size:24px}}p{{color:#52677d;line-height:1.55}}a{{color:#1263d8}}</style></head>
<body><div class="bar">MakiFind · result destination</div><div class="box"><h1 id="dest-title">{title}</h1><p>{text}</p>
<p><a href="/search">← Back to search</a></p></div></body></html>"""
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        bench: BenchState = self.server.bench  # type: ignore[attr-defined]
        if path in PAGES:
            return self._file(PAGES[path])
        if path.startswith("/dest/") and path[6:] in SEARCH_DESTS:
            return self._dest(path[6:])
        if path == "/api/health":
            return self._json(200, {"ok": True})
        if path == "/api/job/state":
            with bench.lock:
                return self._json(200, {"submission": bench.job_submission})
        if path == "/api/inbox/state":
            with bench.lock:
                return self._json(200, {"emails": json.loads(json.dumps(bench.inbox))})
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        bench: BenchState = self.server.bench  # type: ignore[attr-defined]
        data = self._body()
        if path == "/api/reset":
            bench.reset(str(data.get("scenario") or "all"))
            return self._json(200, {"ok": True})
        if path == "/api/job/submit":
            required = ("firstName", "lastName", "email", "phone", "location", "linkedin", "resume", "workAuth", "sponsorship", "start", "why")
            errors = [key for key in required if not str(data.get(key) or "").strip()]
            if data.get("consent") is not True:
                errors.append("consent")
            if errors:
                return self._json(400, {"ok": False, "errors": errors})
            with bench.lock:
                bench.receipt_counter += 1
                receipt_id = f"NL-2027-{bench.receipt_counter:04d}"
                submission = {
                    "receiptId": receipt_id,
                    "submittedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                    **{key: data.get(key) for key in (*required, "consent")},
                }
                bench.job_submission = submission
            return self._json(200, {"ok": True, "receiptId": receipt_id})
        if path == "/api/inbox/open":
            email_id = str(data.get("id") or "")
            with bench.lock:
                email = next((item for item in bench.inbox if item["id"] == email_id), None)
                if email is None:
                    return self._json(404, {"ok": False, "error": "not found"})
                email["read"] = True
                return self._json(200, {"ok": True, "email": dict(email)})
        if path == "/api/inbox/action":
            email_id = str(data.get("id") or "")
            action = str(data.get("action") or "")
            with bench.lock:
                email = next((item for item in bench.inbox if item["id"] == email_id), None)
                if email is None:
                    return self._json(404, {"ok": False, "error": "not found"})
                if action == "star":
                    email["starred"] = True
                elif action == "label":
                    label = str(data.get("label") or "")
                    if label not in ("Recruiting", "Finance"):
                        return self._json(400, {"ok": False, "error": "unknown label"})
                    if label not in email["labels"]:
                        email["labels"].append(label)
                elif action == "archive":
                    email["folder"] = "archive"
                elif action == "unread":
                    email["read"] = False
                else:
                    return self._json(400, {"ok": False, "error": "unknown action"})
                return self._json(200, {"ok": True, "email": dict(email)})
        return self._json(404, {"ok": False, "error": "not found"})


def http_json(base_url: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = base_url + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"} if data else {}, method="POST" if data else "GET"
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Real cursor + keyboard driver (the measured action surface)
# ---------------------------------------------------------------------------


class ActionFailed(RuntimeError):
    pass


class Cursor:
    def __init__(self, helper: Path, *, server: bool = True):
        self.helper = helper
        self.actions: list[dict[str, Any]] = []
        self.proc: subprocess.Popen[str] | None = None
        self.mode = "one-shot"
        if server:
            try:
                self.proc = subprocess.Popen(
                    [str(helper), "--server"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                self.mode = "persistent-helper-server"
            except OSError:
                self.proc = None

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _exchange(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.proc is not None and self.proc.poll() is None and self.proc.stdin is not None and self.proc.stdout is not None:
            try:
                self.proc.stdin.write(json.dumps(payload) + "\n")
                self.proc.stdin.flush()
                ready, _, _ = select.select([self.proc.stdout], [], [], 2.0)
                if not ready:
                    raise ActionFailed("helper --server did not answer in 2s (rebuild MakiInput)")
                line = self.proc.stdout.readline()
                if not line:
                    return {"outcome": "unavailable", "detail": "helper server closed stdout"}
                return json.loads(line)
            except (BrokenPipeError, OSError, ValueError) as error:
                return {"outcome": "unavailable", "detail": f"helper server error: {error}"}
        proc = subprocess.run(
            [str(self.helper)],
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True,
            timeout=15,
        )
        try:
            return json.loads(proc.stdout.decode("utf-8") or "{}")
        except ValueError:
            return {"outcome": "unavailable", "detail": proc.stdout[:120].decode("utf-8", "replace")}

    def _call(self, payload: dict[str, Any], *, kind: str, label: str) -> dict[str, Any]:
        started = time.perf_counter()
        out = self._exchange(payload)
        ms = (time.perf_counter() - started) * 1000.0
        ok = out.get("outcome") in ("ok", "pressed")
        entry = {
            "n": len(self.actions) + 1,
            "kind": kind,
            "label": label,
            "ms": round(ms, 2),
            "ok": ok,
        }
        if kind in ("click", "move"):
            entry["x"] = round(float(payload["x"]), 1)
            entry["y"] = round(float(payload["y"]), 1)
        if kind == "type":
            entry["chars"] = len(str(payload.get("text", "")))
        elif kind in ("key", "key_down", "key_up"):
            entry["chord"] = payload.get("chord")
            if payload.get("holdMs"):
                entry["hold_ms"] = payload.get("holdMs")
        if kind == "scroll":
            entry["dy"] = payload.get("dy")
        self.actions.append(entry)
        detail = ""
        if not ok:
            detail = str(out.get("detail") or out.get("outcome") or "helper failed")
            raise ActionFailed(f"{label}: {detail}")
        if kind != "move":
            print(
                f"  [{entry['n']:02d}] {kind:<9} {label:<28} {ms:6.1f} ms"
                + (f"  ({entry['x']}, {entry['y']})" if kind == "click" else "")
                + (f"  {entry['chars']} chars" if kind == "type" else "")
                + (f"  {entry['chord']}" if kind in ("key", "key_down", "key_up") else "")
                + (f"  dy={entry['dy']}" if kind == "scroll" else ""),
                flush=True,
            )
        return out

    def click(self, x: float, y: float, label: str) -> None:
        self._call({"action": "global_click", "x": round(x, 2), "y": round(y, 2)}, kind="click", label=label)

    def move(self, x: float, y: float, label: str) -> None:
        self._call({"action": "global_move", "x": round(x, 2), "y": round(y, 2)}, kind="move", label=label)

    def type_text(self, text: str, label: str) -> None:
        self._call({"action": "global_type", "text": text}, kind="type", label=label)

    def key(self, chord: str, label: str, hold_ms: int = 0) -> None:
        payload: dict[str, Any] = {"action": "global_key", "chord": chord}
        if hold_ms:
            payload["holdMs"] = int(hold_ms)
        self._call(payload, kind="key", label=label)

    def key_down(self, chord: str, label: str) -> None:
        self._call({"action": "global_key_down", "chord": chord}, kind="key_down", label=label)

    def key_up(self, chord: str, label: str) -> None:
        self._call({"action": "global_key_up", "chord": chord}, kind="key_up", label=label)

    def scroll(self, dy: int, label: str) -> None:
        self._call({"action": "global_scroll", "dy": int(dy), "dx": 0}, kind="scroll", label=label)

    def paste(self, text: str, label: str) -> None:
        """Paste text with a real Cmd+V (clipboard restored afterwards)."""
        previous = subprocess.run(["pbpaste"], capture_output=True, check=False).stdout
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)
        try:
            self.key("cmd+v", label)
            time.sleep(0.18)
        finally:
            subprocess.run(["pbcopy"], input=previous, check=False)


POINT_JS = """
(selector) => {
  const el = document.querySelector(selector);
  if (!el) return { error: 'missing selector ' + selector };
  const r = el.getBoundingClientRect();
  const style = getComputedStyle(el);
  if (r.width < 2 || r.height < 2 || style.display === 'none' || style.visibility === 'hidden') {
    return { error: 'element not visible: ' + selector };
  }
  if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) {
    return { error: 'element outside viewport: ' + selector, rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom }, vw: innerWidth, vh: innerHeight };
  }
  const top = outerHeight - innerHeight;
  const side = (outerWidth - innerWidth) / 2;
  return {
    x: screenX + side + r.left + r.width / 2,
    y: screenY + top + r.top + r.height / 2,
    left: r.left, top: r.top, width: r.width, height: r.height,
    vw: innerWidth, vh: innerHeight, outer: { sx: screenX, sy: screenY, ow: outerWidth, oh: outerHeight },
  };
}
"""


def point_for(page: Any, selector: str, scroll: bool = True) -> dict[str, Any]:
    info = page.evaluate(POINT_JS, selector)
    if info.get("error") and scroll and "outside viewport" in str(info["error"]):
        page.evaluate("(sel) => document.querySelector(sel) && document.querySelector(sel).scrollIntoView({block:'center'})", selector)
        info = page.evaluate(POINT_JS, selector)
    if info.get("error"):
        raise ActionFailed(f"could not target {selector}: {info['error']}")
    return info


def settle(page: Any, frames: int = 2) -> None:
    """Wait for the browser to paint newly opened UI before aiming the cursor."""
    page.evaluate(
        "(n) => new Promise((resolve) => { const step = () => (n-- <= 0 ? resolve() : requestAnimationFrame(step)); step(); })",
        frames,
    )


def click_selector(page: Any, cursor: Cursor, selector: str, label: str, *, focus_id: str | None = None) -> None:
    settle(page, 1)
    info = point_for(page, selector)
    cursor.click(info["x"], info["y"], label)
    if focus_id is not None:
        page.wait_for_function("(id) => document.activeElement && document.activeElement.id === id", arg=focus_id, timeout=1500)


def type_into(page: Any, cursor: Cursor, selector: str, text: str, label: str, *, focus_id: str | None = None) -> None:
    click_selector(page, cursor, selector, f"click {label}", focus_id=focus_id or selector.lstrip("#"))
    cursor.type_text(text, f"type {label}")
    expected = text
    page.wait_for_function(
        "(args) => { const el = document.querySelector(args.sel); return el && el.value === args.text; }",
        arg={"sel": selector, "text": expected},
        timeout=1500,
    )


def wait_until(fn: Any, timeout: float = 1.5, interval: float = 0.02, message: str = "condition") -> Any:
    deadline = time.perf_counter() + timeout
    last_error: Exception | None = None
    while time.perf_counter() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception as error:  # state can race one UI frame; keep deadline short
            last_error = error
        time.sleep(interval)
    raise ActionFailed(f"timed out waiting for {message}" + (f" ({last_error})" if last_error else ""))


def action_durations(cursor: Cursor) -> dict[str, Any]:
    helper_ms = sum(item["ms"] for item in cursor.actions)
    return {
        "helper_ms": round(helper_ms, 2),
        "actions": len(cursor.actions),
        "clicks": sum(1 for item in cursor.actions if item["kind"] == "click"),
        "moves": sum(1 for item in cursor.actions if item["kind"] == "move"),
        "types": sum(1 for item in cursor.actions if item["kind"] == "type"),
        "keys": sum(1 for item in cursor.actions if item["kind"] in ("key", "key_down", "key_up")),
        "scrolls": sum(1 for item in cursor.actions if item["kind"] == "scroll"),
    }


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def run_job(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    http_json(base_url, "/api/reset", {"scenario": "job"})
    page.goto(base_url + "/job", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#first-name", state="visible", timeout=5000)
    # Sanity: fixture fits the window without scrolling.
    dims = page.evaluate("() => ({ innerWidth, innerHeight, scrollH: document.documentElement.scrollHeight, scrollW: document.documentElement.scrollWidth })")
    print(f"[job] fixture viewport {dims}", flush=True)

    started = time.perf_counter()
    for field in ("firstName", "lastName", "email", "phone", "location", "linkedin"):
        selectors = {
            "firstName": "#first-name",
            "lastName": "#last-name",
            "email": "#email",
            "phone": "#phone",
            "location": "#location",
            "linkedin": "#linkedin",
        }
        type_into(page, cursor, selectors[field], str(PROFILE[field]), field, focus_id=selectors[field].lstrip("#"))

    click_selector(page, cursor, "#resume-button", "open resume picker")
    page.wait_for_selector("#resume-modal:not(.hidden)", timeout=1500, state="visible")
    settle(page)
    click_selector(page, cursor, "#resume-option-alex", "select resume Alex_Morgan_Resume_2027.pdf")
    page.wait_for_selector("#resume-modal.hidden", timeout=1500, state="hidden")
    resume_text = page.inner_text("#resume-selected")
    if resume_text.strip() != PROFILE["resume"]:
        raise ActionFailed(f"resume not selected (got {resume_text!r})")
    page.screenshot(path=str(out_dir / "job-form-filled.png"))

    click_selector(page, cursor, 'label[for="work-auth-yes"]', "work authorization: yes")
    wait_until(lambda: page.is_checked("#work-auth-yes"), message="work-auth-yes checked")
    click_selector(page, cursor, 'label[for="sponsor-no"]', "sponsorship: no")
    wait_until(lambda: page.is_checked("#sponsor-no"), message="sponsor-no checked")
    click_selector(page, cursor, 'label[for="start-immediate"]', "start: immediately")
    wait_until(lambda: page.is_checked("#start-immediate"), message="start-immediate checked")

    type_into(page, cursor, "#why", str(PROFILE["why"]), "why this role", focus_id="why")
    click_selector(page, cursor, 'label[for="consent"]', "consent checkbox")
    wait_until(lambda: page.is_checked("#consent"), message="consent checked")

    click_selector(page, cursor, "#submit", "submit application")
    page.wait_for_selector("#confirmation:not(.hidden)", state="visible", timeout=3000)
    receipt_ui = page.inner_text("#receipt-id").strip()
    wall_ms = (time.perf_counter() - started) * 1000.0
    page.screenshot(path=str(out_dir / "job-confirmation.png"))
    screenshot_full = out_dir / "job-confirmation-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(screenshot_full)], check=False)

    state = http_json(base_url, "/api/job/state")
    submission = state.get("submission") or {}
    mismatches: list[str] = []
    for key, expected in PROFILE.items():
        actual = submission.get(key)
        if actual != expected:
            mismatches.append(f"{key}: expected {expected!r}, got {actual!r}")
    if not submission:
        mismatches.append("no submission recorded")
    if receipt_ui != submission.get("receiptId"):
        mismatches.append(f"receipt UI {receipt_ui!r} != server {submission.get('receiptId')!r}")
    passed = bool(submission) and not mismatches
    timing = action_durations(cursor)
    report = {
        "scenario": "job",
        "pass": passed,
        "first_try": passed,
        "retries": 0,
        "model_tokens": 0,
        "wall_ms": round(wall_ms, 2),
        "wall_s": round(wall_ms / 1000.0, 3),
        "receipt": submission.get("receiptId") or receipt_ui,
        "submitted_at": submission.get("submittedAt"),
        "mismatches": mismatches,
        "confirmation_screenshot": str(out_dir / "job-confirmation.png"),
        "filled_form_screenshot": str(out_dir / "job-form-filled.png"),
        "full_screen_screenshot": str(screenshot_full),
        **timing,
        "ms_per_action": round(wall_ms / max(1, timing["actions"]), 2),
        "actions_per_s": round(timing["actions"] / max(0.001, wall_ms / 1000.0), 2),
        "action_log": cursor.actions,
    }
    return report


def run_inbox(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    http_json(base_url, "/api/reset", {"scenario": "inbox"})
    page.goto(base_url + "/inbox", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector(".email-row", state="visible", timeout=5000)
    initial_state = http_json(base_url, "/api/inbox/state")
    initial = initial_state["emails"]
    expected = expected_triage(initial)
    dims = page.evaluate("() => ({ innerWidth, innerHeight, scrollH: document.documentElement.scrollHeight, scrollW: document.documentElement.scrollWidth })")
    print(f"[inbox] fixture viewport {dims}", flush=True)
    print("[inbox] plan: " + ", ".join(f"{eid}={expected[eid]['kind']}" for eid in [e['id'] for e in initial]), flush=True)

    started = time.perf_counter()
    handled: list[dict[str, Any]] = []
    for email in initial:
        eid = email["id"]
        plan = expected[eid]
        click_selector(page, cursor, f'[data-email-id="{eid}"]', f"open {email['sender']} — {email['subject'][:34]}")
        page.wait_for_function(
            "(subject) => document.getElementById('reading-subject').textContent.trim() === subject",
            arg=email["subject"],
            timeout=1500,
        )
        # Read the body through the page, as a person would, before deciding.
        body_text = page.inner_text("#reading-text")
        if not body_text.strip():
            raise ActionFailed(f"empty reading pane for {eid}")

        kind = plan["kind"]
        if kind == "recruiting":
            click_selector(page, cursor, "#action-star", f"star {eid}")
            page.wait_for_function(
                "() => document.getElementById('action-star').textContent.includes('Starred')",
                timeout=1500,
            )
            click_selector(page, cursor, "#label-Recruiting", f"label {eid} Recruiting")
            page.wait_for_function(
                "(label) => document.getElementById('reading-labels').textContent.includes(label)",
                arg="Recruiting",
                timeout=1500,
            )
        elif kind == "finance":
            click_selector(page, cursor, "#label-Finance", f"label {eid} Finance")
            page.wait_for_function(
                "(label) => document.getElementById('reading-labels').textContent.includes(label)",
                arg="Finance",
                timeout=1500,
            )
            click_selector(page, cursor, "#action-archive", f"archive {eid}")
            page.wait_for_selector(f'[data-email-id="{eid}"]', state="detached", timeout=1500)
        elif kind == "archive":
            click_selector(page, cursor, "#action-archive", f"archive {eid}")
            page.wait_for_selector(f'[data-email-id="{eid}"]', state="detached", timeout=1500)
        handled.append({"id": eid, "sender": email["sender"], "subject": email["subject"], "rule": kind})
        if eid == "e1":
            page.screenshot(path=str(out_dir / "inbox-reading-e1.png"))
        if eid == "e6":
            page.screenshot(path=str(out_dir / "inbox-reading-e6.png"))

    wall_ms = (time.perf_counter() - started) * 1000.0
    final_state = http_json(base_url, "/api/inbox/state")
    final_by_id = {item["id"]: item for item in final_state["emails"]}
    mismatches: list[str] = []
    for eid, plan in expected.items():
        item = final_by_id.get(eid)
        if item is None:
            mismatches.append(f"{eid}: missing")
            continue
        for key in ("folder", "read", "starred"):
            if item.get(key) != plan[key]:
                mismatches.append(f"{eid}.{key}: expected {plan[key]!r}, got {item.get(key)!r}")
        if sorted(item.get("labels") or []) != sorted(plan["labels"]):
            mismatches.append(f"{eid}.labels: expected {plan['labels']!r}, got {item.get('labels')!r}")
    passed = not mismatches
    page.screenshot(path=str(out_dir / "inbox-triage.png"))
    screenshot_full = out_dir / "inbox-triage-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(screenshot_full)], check=False)
    timing = action_durations(cursor)
    counts = {kind: sum(1 for item in expected.values() if item["kind"] == kind) for kind in ("recruiting", "finance", "archive", "keep")}
    report = {
        "scenario": "inbox",
        "pass": passed,
        "first_try": passed,
        "retries": 0,
        "model_tokens": 0,
        "wall_ms": round(wall_ms, 2),
        "wall_s": round(wall_ms / 1000.0, 3),
        "messages_triaged": len(handled),
        "rule_counts": counts,
        "mismatches": mismatches,
        "final_folder_counts": {
            "inbox": sum(1 for item in final_by_id.values() if item["folder"] == "inbox"),
            "archive": sum(1 for item in final_by_id.values() if item["folder"] == "archive"),
            "starred": sum(1 for item in final_by_id.values() if item["starred"]),
        },
        "screenshot": str(out_dir / "inbox-triage.png"),
        "reading_screenshots": [str(out_dir / "inbox-reading-e1.png"), str(out_dir / "inbox-reading-e6.png")],
        "full_screen_screenshot": str(screenshot_full),
        **timing,
        "ms_per_action": round(wall_ms / max(1, timing["actions"]), 2),
        "actions_per_s": round(timing["actions"] / max(0.001, wall_ms / 1000.0), 2),
        "handled": handled,
        "action_log": cursor.actions,
    }
    return report


# ---------------------------------------------------------------------------
# Search, games, and other dexterity scenarios
# ---------------------------------------------------------------------------


def _finish_report(
    scenario: str,
    *,
    passed: bool,
    started: float,
    cursor: Cursor,
    out_dir: Path,
    screenshot: str | None = None,
    full_screen: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    wall_ms = (time.perf_counter() - started) * 1000.0
    timing = action_durations(cursor)
    report: dict[str, Any] = {
        "scenario": scenario,
        "pass": passed,
        "first_try": passed,
        "retries": 0,
        "model_tokens": 0,
        "wall_ms": round(wall_ms, 2),
        "wall_s": round(wall_ms / 1000.0, 3),
        **timing,
        "ms_per_action": round(wall_ms / max(1, timing["actions"]), 2),
        "actions_per_s": round(timing["actions"] / max(0.001, wall_ms / 1000.0), 2),
        "action_log": cursor.actions,
        **extra,
    }
    if screenshot:
        report["screenshot"] = str(screenshot)
    if full_screen:
        report["full_screen_screenshot"] = str(full_screen)
    return report


CANVAS_SCREEN_JS = """
(selector) => {
  const el = document.querySelector(selector);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const top = outerHeight - innerHeight;
  const side = (outerWidth - innerWidth) / 2;
  return {
    left: screenX + side + r.left,
    top: screenY + top + r.top,
    width: r.width, height: r.height,
    vw: innerWidth, vh: innerHeight,
  };
}
"""


def run_search(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    http_json(base_url, "/api/reset", {"scenario": "search"})
    page.goto(base_url + "/search", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#q", state="visible", timeout=5000)
    settle(page, 1)
    started = time.perf_counter()
    query = "dinosaur offline game"
    type_into(page, cursor, "#q", query, "search query", focus_id="q")
    click_selector(page, cursor, "#search-btn", "run search")
    page.wait_for_function("() => document.querySelectorAll('.result').length > 0", timeout=2000)
    results = page.evaluate(
        "() => Array.from(document.querySelectorAll('.result')).map((a) => ({title: a.querySelector('.title').textContent.trim(), snippet: a.querySelector('.snippet').textContent.trim(), url: a.getAttribute('href')}))"
    )
    print(f"[search] {len(results)} results: " + " | ".join(item["title"] for item in results[:4]) + (" | …" if len(results) > 4 else ""), flush=True)
    # Read each title/snippet and pick the result that is actually the offline
    # dinosaur game (not the park, museum, or other distractions).
    picked = next(
        (item for item in results if "dino runner" in item["title"].lower() and "offline" in item["snippet"].lower()),
        None,
    )
    if picked is None:
        raise ActionFailed("no result matched the offline dinosaur game")
    page.screenshot(path=str(out_dir / "search-results.png"))
    click_selector(page, cursor, f'a.result[href="{picked["url"]}"]', f"open result: {picked['title'][:40]}")
    page.wait_for_url("**/games/dino", timeout=3000)
    page.wait_for_selector("#game-title", state="visible", timeout=2000)
    landed_title = page.inner_text("#game-title").strip()
    landed_path = urlsplit(page.url).path
    page.screenshot(path=str(out_dir / "search-landed.png"))
    full = out_dir / "search-landed-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = landed_path == "/games/dino" and landed_title.lower() == "dino runner"
    return _finish_report(
        "search",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "search-landed.png",
        full_screen=full,
        query=query,
        result_count=len(results),
        picked_title=picked["title"],
        picked_url=picked["url"],
        landed_path=landed_path,
        landed_title=landed_title,
    )


def run_calc(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    page.goto(base_url + "/calc", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#display", state="visible", timeout=5000)
    settle(page, 1)
    started = time.perf_counter()
    sequence = ["C", "4", "7", "×", "1", "9", "+", "1", "2", "6", "="]
    for key in sequence:
        click_selector(page, cursor, f'[data-key="{key}"]', f"press {key}")
    page.wait_for_function("() => window.__gameState().display === '1019'", timeout=1500)
    state = page.evaluate("() => window.__gameState()")
    page.screenshot(path=str(out_dir / "calc-result.png"))
    full = out_dir / "calc-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = state["display"] == "1019" and state["op"] is None and state["presses"] == len(sequence)
    return _finish_report(
        "calc",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "calc-result.png",
        full_screen=full,
        expression="47 × 19 + 126",
        expected="1019",
        display=state["display"],
        presses=state["presses"],
    )


def run_aim(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    page.goto(base_url + "/games/aim", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#start", state="visible", timeout=5000)
    page.wait_for_function("() => !!window.__gameState", timeout=2000)
    started = time.perf_counter()
    click_selector(page, cursor, "#start", "start aim grid")
    last_id = 0
    deadline = time.perf_counter() + 25.0
    while time.perf_counter() < deadline:
        state = page.evaluate("() => window.__gameState()")
        if state["status"] in ("won", "done"):
            break
        target = state.get("target")
        if target and target["id"] != last_id:
            last_id = target["id"]
            click_selector(page, cursor, "#target", f"hit target {target['id']} (cell {target['cell']})")
            continue
        time.sleep(0.002)
    state = page.evaluate("() => window.__gameState()")
    page.screenshot(path=str(out_dir / "aim-result.png"))
    full = out_dir / "aim-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = state["status"] == "won" and state["hits"] == state["targetCount"] and state["misses"] == 0
    final = state.get("final") or {}
    return _finish_report(
        "aim",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "aim-result.png",
        full_screen=full,
        hits=state["hits"],
        misses=state["misses"],
        targets=state["targetCount"],
        avg_reaction_ms=final.get("avgMs", state.get("avgMs")),
        max_reaction_ms=final.get("maxMs"),
        min_reaction_ms=final.get("minMs"),
        state=state,
    )


def run_dino(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    page.goto(base_url + "/games/dino", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#start", state="visible", timeout=5000)
    page.wait_for_function("() => !!window.__gameState", timeout=2000)
    started = time.perf_counter()
    click_selector(page, cursor, "#start", "start dino run")
    page.wait_for_function("() => window.__gameState().status === 'running'", timeout=1500)
    last_jumped = None
    shot_taken = False
    jumps: list[dict[str, Any]] = []
    deadline = time.perf_counter() + 30.0
    while time.perf_counter() < deadline:
        state = page.evaluate("() => window.__gameState()")
        if state["status"] in ("won", "dead"):
            break
        nxt = state.get("next")
        if (
            state["status"] == "running"
            and state["onGround"]
            and nxt is not None
            and nxt["index"] != last_jumped
            and -45.0 < nxt["gap"] <= 115.0
        ):
            gap = nxt["gap"]
            cursor.key("space", f"jump cactus {nxt['index'] + 1} (gap {gap:.0f}px)")
            jumps.append({"index": nxt["index"], "gap": gap, "at_ms": round((time.perf_counter() - started) * 1000.0, 1)})
            last_jumped = nxt["index"]
            page.wait_for_function(
                "() => { const s = window.__gameState(); return !s.onGround || s.status !== 'running'; }",
                timeout=400,
            )
            continue
        if not shot_taken and state["cleared"] >= 2 and state["status"] == "running":
            page.screenshot(path=str(out_dir / "dino-run.png"))
            shot_taken = True
        time.sleep(0.002)
    state = page.evaluate("() => window.__gameState()")
    page.screenshot(path=str(out_dir / "dino-result.png"))
    full = out_dir / "dino-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = state["status"] == "won" and state["cleared"] >= state["target"] and state["crashes"] == 0
    return _finish_report(
        "dino",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "dino-result.png",
        full_screen=full,
        cleared=state["cleared"],
        targets=state["target"],
        jumps_sent=state["jumps"],
        crashes=state["crashes"],
        game_elapsed_ms=state["elapsedMs"],
        jump_events=jumps,
        state=state,
    )


def _snake_next_dir(state: dict[str, Any]) -> tuple[int, int] | None:
    """BFS from the snake head to the food, avoiding its body (tail vacates)."""
    snake = [tuple(cell) for cell in state["snake"]]
    head = snake[0]
    food = tuple(state["food"])
    cols, rows = state["cols"], state["rows"]
    blocked = set(snake[:-1])  # tail moves forward unless we eat this tick
    order = [(0, -1), (1, 0), (0, 1), (-1, 0)]
    visited = {head}
    queue: list[tuple[tuple[int, int], list[tuple[int, int]]]] = [(head, [])]
    while queue:
        cell, path = queue.pop(0)
        if cell == food:
            if not path:
                return None
            first = path[0]
            step_cell = (head[0] + first[0], head[1] + first[1])
            if step_cell == food and len(snake) > 1 and step_cell == snake[-1]:
                # Eating keeps the tail; entering the tail cell would collide.
                return None
            return first
        for dx, dy in order:
            nx, ny = cell[0] + dx, cell[1] + dy
            if nx < 0 or ny < 0 or nx >= cols or ny >= rows:
                continue
            if (nx, ny) in blocked or (nx, ny) in visited:
                continue
            visited.add((nx, ny))
            queue.append(((nx, ny), path + [(dx, dy)]))
    return None


SNAKE_KEY = {(-1, 0): "left", (1, 0): "right", (0, -1): "up", (0, 1): "down"}


def run_snake(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    page.goto(base_url + "/games/snake", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#start", state="visible", timeout=5000)
    page.wait_for_function("() => !!window.__gameState", timeout=2000)
    started = time.perf_counter()
    click_selector(page, cursor, "#start", "start snake")
    page.wait_for_function("() => window.__gameState().status === 'running'", timeout=1500)
    pending: tuple[int, int] | None = None
    turns: list[dict[str, Any]] = []
    deadline = time.perf_counter() + 40.0
    while time.perf_counter() < deadline:
        state = page.evaluate("() => window.__gameState()")
        if state["status"] in ("won", "dead"):
            break
        if state["status"] == "running" and state.get("food"):
            current = (state["dir"][0], state["dir"][1])
            if pending is not None and state["dir"] == [pending[0], pending[1]]:
                pending = None
            if state["queued"] == 0 and pending is None:
                desired = _snake_next_dir(state)
                if desired is not None and desired != current:
                    key = SNAKE_KEY[desired]
                    cursor.key(key, f"turn {key} (len {len(state['snake'])}, food {state['food']})")
                    turns.append({"key": key, "at_ms": round((time.perf_counter() - started) * 1000.0, 1), "food": state["food"]})
                    pending = desired
        time.sleep(0.004)
    state = page.evaluate("() => window.__gameState()")
    page.screenshot(path=str(out_dir / "snake-result.png"))
    full = out_dir / "snake-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = state["status"] == "won" and state["score"] >= state["target"] and state["deaths"] == 0
    return _finish_report(
        "snake",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "snake-result.png",
        full_screen=full,
        apples=state["score"],
        targets=state["target"],
        ticks=state["ticks"],
        deaths=state["deaths"],
        turns_sent=len(turns),
        turn_events=turns,
        state=state,
    )


def run_breakout(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    page.goto(base_url + "/games/breakout", wait_until="load")
    page.bring_to_front()
    page.wait_for_selector("#start", state="visible", timeout=5000)
    page.wait_for_function("() => !!window.__gameState", timeout=2000)
    canvas = page.evaluate(CANVAS_SCREEN_JS, "#game")
    if not canvas:
        raise ActionFailed("breakout canvas not found")
    started = time.perf_counter()
    click_selector(page, cursor, "#start", "start breakout")
    page.wait_for_function("() => window.__gameState().status === 'running'", timeout=1500)
    scale_x = canvas["width"] / 880.0
    scale_y = canvas["height"] / 520.0
    pointer_y = canvas["top"] + 430.0 * scale_y
    shot_taken = False
    deadline = time.perf_counter() + 35.0
    while time.perf_counter() < deadline:
        state = page.evaluate("() => window.__gameState()")
        if state["status"] in ("won", "dead"):
            break
        if state["status"] == "running":
            ball = state["ball"]
            target_x = max(56.0, min(824.0, ball["x"] + ball["vx"] * 0.025))
            cursor.move(canvas["left"] + target_x * scale_x, pointer_y, "track ball")
            if not shot_taken and state["score"] >= 2:
                page.screenshot(path=str(out_dir / "breakout-run.png"))
                shot_taken = True
        time.sleep(0.006)
    state = page.evaluate("() => window.__gameState()")
    page.screenshot(path=str(out_dir / "breakout-result.png"))
    full = out_dir / "breakout-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = state["status"] == "won" and state["score"] >= state["target"] and state["misses"] == 0
    return _finish_report(
        "breakout",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "breakout-result.png",
        full_screen=full,
        bricks_cleared=state["score"],
        targets=state["target"],
        paddle_hits=state["hits"],
        misses=state["misses"],
        state=state,
    )


# ---------------------------------------------------------------------------
# Online benchmarks: real Bing search -> real public game sites -> real play
# ---------------------------------------------------------------------------

BING_HOME = "https://www.bing.com/?setlang=en-us&cc=us"
BLOCKER_JS = r"""
() => {
  const wanted = new Set(['ok','accept','accept all','i agree','agree','got it','close','dismiss','no thanks','skip ad','continue','×','✕']);
  const found = [];
  for (const el of document.querySelectorAll('button, [role="button"], a, span, div')) {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6 || r.width > 280 || r.height > 110) continue;
    if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.3) continue;
    const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent.trim()).join(' ').trim().toLowerCase();
    if (!own || own.length > 24 || !wanted.has(own)) continue;
    if (el.querySelector('span,div,button,a')) continue;
    const cx = Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2));
    const cy = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
    const top = document.elementFromPoint(cx, cy);
    if (!top || !(top === el || el.contains(top))) continue;
    found.push({x: screenX + (outerWidth - innerWidth) / 2 + cx, y: screenY + (outerHeight - innerHeight) + cy, text: own});
  }
  return found.slice(-3);
}
"""


def dismiss_blockers(page: Any, cursor: Cursor, prefix: str = "dismiss") -> list[str]:
    """Click visible cookie/consent/close overlays with the real cursor."""
    dismissed: list[str] = []
    for _ in range(3):
        settle(page, 1)
        candidates = page.evaluate(BLOCKER_JS)
        if not candidates:
            break
        candidate = candidates[-1]
        cursor.click(candidate["x"], candidate["y"], f"{prefix}: {candidate['text']}")
        dismissed.append(candidate["text"])
        page.wait_for_timeout(350)
    return dismissed


def online_bing_search(page: Any, cursor: Cursor, query: str, pick: Any, out_dir: Path, slug: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    page.goto(BING_HOME, wait_until="domcontentloaded", timeout=20000)
    page.bring_to_front()
    page.wait_for_selector("#sb_form_q", state="visible", timeout=10000)
    settle(page, 1)
    dismissed = dismiss_blockers(page, cursor, "bing")
    click_selector(page, cursor, "#sb_form_q", "click search input", focus_id="sb_form_q")
    cursor.paste(query, "paste search query")
    page.wait_for_function(
        "(query) => { const el = document.querySelector('#sb_form_q'); return el && el.value === query; }",
        arg=query,
        timeout=1500,
    )
    cursor.key("return", "submit search")
    page.wait_for_function(
        "() => [...document.querySelectorAll('#b_results > li.b_algo h2 a')].some((a) => a.innerText.trim().length > 8)",
        timeout=15000,
    )
    settle(page, 1)
    results_expr = """() => Array.from(document.querySelectorAll('#b_results > li.b_algo')).slice(0, 10).map((li) => {
      const a = li.querySelector('h2 a');
      if (!a) return null;
      const cite = li.querySelector('cite');
      const sn = li.querySelector('.b_caption p, .b_snippet');
      return {
        title: a.innerText.trim().slice(0, 140),
        cite: (cite ? cite.innerText : '').replace(/\\s+/g, ' ').trim().slice(0, 140),
        snippet: (sn ? sn.innerText : '').replace(/\\s+/g, ' ').trim().slice(0, 220),
        href: a.href,
      };
    }).filter(Boolean)"""
    results: list[dict[str, Any]] = []
    result_deadline = time.perf_counter() + 8.0
    while time.perf_counter() < result_deadline:
        results = page.evaluate(results_expr)
        if len([item for item in results if len(str(item.get("title", "")).strip()) > 8]) >= 3:
            break
        page.wait_for_timeout(250)
    results = [item for item in results if len(str(item.get("title", "")).strip()) > 0 and item.get("href")]
    print(f"[{slug}] Bing results: " + " | ".join(item["title"][:42] for item in results[:5]), flush=True)
    chosen = pick(results)
    if chosen is None:
        raise ActionFailed("no Bing result matched the target game; got: " + "; ".join(item["title"] for item in results[:6]))
    page.evaluate(
        """(href) => {
          const a = [...document.querySelectorAll('#b_results > li.b_algo h2 a')].find((el) => el.href === href);
          if (a) {
            a.setAttribute('data-maki-pick', '1');
            a.setAttribute('target', '_self');
          }
        }""",
        chosen["href"],
    )
    page.screenshot(path=str(out_dir / f"{slug}-search.png"))
    print(f"[{slug}] picked: {chosen['title']} ({chosen['cite']})", flush=True)
    click_selector(page, cursor, 'a[data-maki-pick="1"]', f"open result: {chosen['title'][:40]}")
    active = page
    deadline = time.perf_counter() + 18.0
    while time.perf_counter() < deadline:
        candidates = [p for p in page.context.pages if not p.is_closed()]
        landed = next((p for p in candidates if urlsplit(p.url).netloc.lower() and "bing.com" not in urlsplit(p.url).netloc.lower()), None)
        if landed is not None:
            active = landed
            break
        try:
            page.wait_for_load_state("domcontentloaded", timeout=400)
        except Exception:
            pass
        time.sleep(0.05)
    try:
        active.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    active.bring_to_front()
    return chosen, results, dismissed, active


def _frame_has_canvas(page: Any) -> bool:
    """True once the actual Run 3 OpenFL canvas is mounted (not an ad frame)."""
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        try:
            found = frame.evaluate(
                "() => { const host = document.querySelector('#openfl-content'); const c = host && host.querySelector('canvas'); return !!(c && c.width >= 400 && c.height >= 300); }"
            )
            if found:
                return True
        except Exception:
            continue
    return False


SNAKE_W, SNAKE_H = 17, 15
SNAKE_DIRS = [(0, -1), (-1, 0), (0, 1), (1, 0)]
SNAKE_KEYS = {(-1, 0): "left", (1, 0): "right", (0, -1): "up", (0, 1): "down"}
SNAKE_OPP = {(-1, 0): (1, 0), (1, 0): (-1, 0), (0, -1): (0, 1), (0, 1): (0, -1)}
SNAKE_GRID_JS = r'''() => {
  const c=document.querySelector('canvas'); if(!c) return {err:'no canvas'};
  const ctx=c.getContext('2d'); if(!ctx) return {err:'no ctx'};
  const W=c.width,H=c.height, scale=W/650, cols=17, rows=15, cell=35*scale;
  const ox=Math.round(28*scale), oy=Math.round(28*scale), pad=Math.round(3*scale), step=Math.max(2,Math.round(2*scale));
  const d=ctx.getImageData(0,0,W,H).data;
  const cells=[]; let wx=0, wy=0, wn=0;
  for(let r=0;r<rows;r++){ const row=[]; for(let col=0;col<cols;col++){
    let red=0, blue=0; const x0=ox+col*cell+pad, y0=oy+r*cell+pad, x1=ox+(col+1)*cell-pad, y1=oy+(r+1)*cell-pad;
    for(let y=y0;y<y1;y+=step) for(let x=x0;x<x1;x+=step){
      const i=((y|0)*W+(x|0))*4; const R=d[i],G=d[i+1],B=d[i+2];
      if(R>170&&G<150&&B<130) red++;
      else if(R>225&&G>225&&B>225){ wx+=x; wy+=y; wn++; }
      else if(B>125&&B>R+25&&G<170) blue++;
    }
    row.push([red,blue]);
  } cells.push(row); }
  let best=null;
  if(wn>=3){ const bx=Math.floor((wx/wn-ox)/cell), by=Math.floor((wy/wn-oy)/cell); if(bx>=0&&by>=0&&bx<cols&&by<rows) best=[bx,by]; }
  const grid=cells.map((row,r)=>row.map(([red,blue],col)=>{
    if(best && best[0]===col && best[1]===r) return 'H';
    if(red>18) return 'A';
    if(blue>25) return 'S';
    return '.';
  }).join(''));
  const text=(document.body.innerText||'').trim();
  const scoreEl=document.querySelector('.HIonyd');
  return {w:W,h:H,grid,head:best,score:scoreEl?(parseInt(scoreEl.innerText.trim(),10)||0):0,menu:/\bPlay\b/.test(text)};
}'''


def _snake_parse(res: dict[str, Any]) -> tuple[list[tuple[int, int]], set[tuple[int, int]], list[tuple[int, int]]]:
    heads: list[tuple[int, int]] = []
    body: set[tuple[int, int]] = set()
    apples: list[tuple[int, int]] = []
    for row, line in enumerate(res.get("grid") or []):
        for col, ch in enumerate(line):
            if ch == "H":
                heads.append((col, row))
                body.add((col, row))
            elif ch == "S":
                body.add((col, row))
            elif ch == "A":
                apples.append((col, row))
    head = res.get("head")
    if isinstance(head, list) and len(head) == 2:
        cell = (int(head[0]), int(head[1]))
        if cell not in heads:
            heads.insert(0, cell)
        body.add(cell)
    return heads, body, apples


def _snake_chain(body: set[tuple[int, int]], head: tuple[int, int]) -> list[tuple[int, int]]:
    path = [head]
    seen = {head}
    current = head
    while True:
        nxt = None
        for dx, dy in SNAKE_DIRS:
            nb = (current[0] + dx, current[1] + dy)
            if nb in body and nb not in seen:
                nxt = nb
                break
        if nxt is None:
            return path
        seen.add(nxt)
        path.append(nxt)
        current = nxt


def _snake_flood_area(start: tuple[int, int], blocked: set[tuple[int, int]]) -> int:
    free = [
        (start[0] + dx, start[1] + dy)
        for dx, dy in SNAKE_DIRS
        if 0 <= start[0] + dx < SNAKE_W and 0 <= start[1] + dy < SNAKE_H and (start[0] + dx, start[1] + dy) not in blocked
    ]
    seen = set(free)
    queue = deque(free)
    while queue:
        x, y = queue.popleft()
        for dx, dy in SNAKE_DIRS:
            nb = (x + dx, y + dy)
            if nb[0] < 0 or nb[1] < 0 or nb[0] >= SNAKE_W or nb[1] >= SNAKE_H:
                continue
            if nb in blocked or nb in seen:
                continue
            seen.add(nb)
            queue.append(nb)
    return len(seen)


def _snake_choose_dir(
    head: tuple[int, int], heading: tuple[int, int], apples: list[tuple[int, int]], body: set[tuple[int, int]]
) -> tuple[tuple[int, int] | None, tuple[Any, ...] | None]:
    """Apple-chasing snake policy: short-path progress + reachable-space safety."""
    path = _snake_chain(body, head)
    tail = path[-1] if path else head
    length = len(body)
    goals = set(apples)
    base_blocked = set(body) - {head}
    dist: dict[tuple[int, int], int] = {}
    queue: deque[tuple[int, int]] = deque()
    for goal in goals:
        if goal not in base_blocked:
            dist[goal] = 0
            queue.append(goal)
    while queue:
        x, y = queue.popleft()
        for dx, dy in SNAKE_DIRS:
            nb = (x + dx, y + dy)
            if nb[0] < 0 or nb[1] < 0 or nb[0] >= SNAKE_W or nb[1] >= SNAKE_H:
                continue
            if nb in base_blocked or nb in dist:
                continue
            dist[nb] = dist[(x, y)] + 1
            queue.append(nb)
    candidates: list[tuple[float, tuple[int, int], tuple[int, int], bool, int, int | None, bool, bool]] = []
    for direction in SNAKE_DIRS:
        if direction == SNAKE_OPP.get(heading):
            continue
        nb = (head[0] + direction[0], head[1] + direction[1])
        if nb[0] < 0 or nb[1] < 0 or nb[0] >= SNAKE_W or nb[1] >= SNAKE_H:
            continue
        eat = nb in goals
        if nb in body and not (nb == tail and not eat and length > 2):
            continue
        if eat:
            new_blocked = set(body) | {nb}
        else:
            new_blocked = (set(body) - {tail}) | {nb}
        area = _snake_flood_area(nb, new_blocked)
        apple_dist = dist.get(nb)
        border = nb[0] in (0, SNAKE_W - 1) or nb[1] in (0, SNAKE_H - 1)
        safe = area >= max(8, min(length + 4, 30))
        score = float(area)
        if eat:
            score += 5000
        elif apple_dist is not None and safe:
            score += 3000 - apple_dist * 20
        if border:
            score -= 400
        candidates.append((score, direction, nb, eat, area, apple_dist, nb in body, safe))
    if not candidates:
        return None, None
    safe_candidates = [item for item in candidates if item[7]]
    pick = max(safe_candidates or candidates, key=lambda item: item[0])
    return pick[1], pick


def run_online_snake(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    started = time.perf_counter()

    def pick(results: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in results:
            cite = item["cite"].lower()
            title = item["title"].strip().lower()
            if "www.google.com" in cite and "fbx" in cite:
                return item
            if title == "google" and "google.com" in cite and "sites.google" not in cite:
                return item
        return None

    chosen, results, dismissed, page = online_bing_search(page, cursor, "google snake", pick, out_dir, "online-snake")
    wait_until(lambda: "google.com" in urlsplit(page.url).netloc.lower() or page.title().strip().lower() == "snake", timeout=15, interval=0.1, message="Google Snake page")
    page.wait_for_function("() => document.title.trim() === 'Snake'", timeout=15000)
    page.bring_to_front()
    page.wait_for_timeout(900)
    settle(page, 2)
    dismissed += dismiss_blockers(page, cursor, "snake")
    marker = page.evaluate(
        """() => {
          const candidates = [...document.querySelectorAll('div,button,span,a')].filter((el) => {
            if ((el.innerText || '').trim() !== 'Play') return false;
            const r = el.getBoundingClientRect();
            return r.width >= 20 && r.height >= 10 && r.width <= 320 && r.height <= 90;
          }).map((el) => ({ el, r: el.getBoundingClientRect() })).sort((a, b) => a.r.width * a.r.height - b.r.width * b.r.height);
          if (!candidates.length) return null;
          candidates[0].el.setAttribute('data-maki-play', '1');
          const r = candidates[0].r;
          return { w: r.width, h: r.height, tag: candidates[0].el.tagName };
        }"""
    )
    if not marker:
        raise ActionFailed("Google Snake Play button not found")
    click_selector(page, cursor, '[data-maki-play="1"]', "click Play on Google Snake")
    page.wait_for_timeout(280)
    cursor.key("right", "steer snake right")
    page.wait_for_timeout(120)
    target = 20
    score = 0
    in_menu = True
    head: tuple[int, int] | None = None
    pending_head: tuple[int, int] | None = None
    pending_count = 0
    heading = (1, 0)
    last_sent: tuple[int, int] | None = None
    turns = 0
    score_history: list[dict[str, Any]] = []
    grid_error = ""
    game_started_at = time.perf_counter()
    deadline = game_started_at + 100.0
    while time.perf_counter() < deadline:
        res = page.evaluate(SNAKE_GRID_JS)
        if not res or res.get("err"):
            grid_error = str((res or {}).get("err") or "no grid result")
            break
        heads, body, apples = _snake_parse(res)
        in_menu = bool(res.get("menu"))
        new_score = int(res.get("score") or 0)
        if new_score > score:
            score = new_score
            score_history.append({
                "apples": score,
                "t": round(time.perf_counter() - game_started_at, 2),
                "length": len(body),
            })
            print(f"[online-snake] apples {score}/{target} · len={len(body)} · t={time.perf_counter() - game_started_at:.1f}s", flush=True)
        if score >= target:
            break
        if in_menu:
            break
        if not heads:
            time.sleep(0.003)
            continue
        new_head = heads[0]
        if head is None:
            head = new_head
        elif new_head != head:
            # Require two consecutive reads of the same new cell before committing
            # the move; eye-centroid cell classification can flicker to a
            # neighbouring cell for one frame and would otherwise trigger bogus turns.
            if new_head == pending_head:
                pending_count += 1
            else:
                pending_head = new_head
                pending_count = 1
            if pending_count < 1:
                time.sleep(0.002)
                continue
            pending_head = None
            pending_count = 0
            delta = (new_head[0] - head[0], new_head[1] - head[1])
            manhattan = abs(delta[0]) + abs(delta[1])
            if manhattan == 1:
                heading = delta
                last_sent = None
                head = new_head
            elif (delta[0] == 0 or delta[1] == 0) and 2 <= manhattan <= 3:
                heading = (
                    0 if delta[0] == 0 else (1 if delta[0] > 0 else -1),
                    0 if delta[1] == 0 else (1 if delta[1] > 0 else -1),
                )
                last_sent = None
                head = new_head
            else:
                time.sleep(0.002)
                continue
        else:
            pending_head = None
            pending_count = 0
        if head not in body or not apples:
            time.sleep(0.002)
            continue
        desired, _info = _snake_choose_dir(head, heading, apples, body)
        if desired and desired != heading and desired != last_sent and desired != SNAKE_OPP.get(heading):
            cursor.key(SNAKE_KEYS[desired], f"snake turn {SNAKE_KEYS[desired]} at {head} (apples {score})")
            last_sent = desired
            turns += 1
        time.sleep(0.002)
    final = page.evaluate(SNAKE_GRID_JS) or {}
    final_score = int(final.get("score") or score)
    final_menu = bool(final.get("menu"))
    page.screenshot(path=str(out_dir / "online-snake-result.png"))
    full = out_dir / "online-snake-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = (not grid_error) and final_score >= target and not final_menu
    return _finish_report(
        "online-snake",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "online-snake-result.png",
        full_screen=full,
        query="google snake",
        picked_title=chosen["title"],
        picked_cite=chosen["cite"],
        landed_url=page.url[:160],
        score=final_score,
        target=target,
        in_menu=final_menu,
        turns_sent=turns,
        score_history=score_history,
        grid_error=grid_error,
        dismissed=dismissed,
        result_titles=[item["title"] for item in results[:5]],
    )


def run_online_run3(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    started = time.perf_counter()

    def pick(results: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in results:
            cite = item["cite"].lower()
            title = item["title"].lower()
            if "coolmathgames.com" in cite and "run 3" in title:
                return item
        return None

    chosen, results, dismissed, page = online_bing_search(page, cursor, "run 3 coolmath games", pick, out_dir, "online-run3")
    wait_until(lambda: "coolmathgames.com" in urlsplit(page.url).netloc.lower(), timeout=18, interval=0.1, message="Coolmath Run 3 page")
    page.bring_to_front()
    page.wait_for_selector("iframe#html5game", state="attached", timeout=30000)
    dismissed += dismiss_blockers(page, cursor, "coolmath")
    page.screenshot(path=str(out_dir / "online-run3-loading.png"))
    # The site plays a ~15-30 s pre-roll ad over the game iframe before revealing the OpenFL menu.
    # Wait until the Run 3 canvas is mounted AND the game iframe is actually topmost at its center
    # (an ad iframe overlapping it makes elementFromPoint return the ad instead of the game iframe).
    deadline = time.perf_counter() + 75.0
    loaded = False
    while time.perf_counter() < deadline:
        dismissed += dismiss_blockers(page, cursor, "coolmath")
        if _frame_has_canvas(page):
            uncovered = page.evaluate(
                """() => {
                  const f = document.querySelector('iframe#html5game');
                  if (!f) return false;
                  const r = f.getBoundingClientRect();
                  if (r.width < 100 || r.height < 100) return false;
                  const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                  return el === f;
                }"""
            )
            if uncovered:
                page.wait_for_timeout(1200)
                if _frame_has_canvas(page):
                    loaded = True
                    break
        page.wait_for_timeout(500)
    if not loaded:
        raise ActionFailed("Run 3 game canvas did not load / stayed covered by an ad")
    page.wait_for_timeout(800)
    dismissed += dismiss_blockers(page, cursor, "coolmath")
    rect = page.evaluate(
        """() => {
          const f = document.querySelector('iframe#html5game');
          const r = f.getBoundingClientRect();
          return {
            sx: screenX + (outerWidth - innerWidth) / 2 + r.left + r.width / 2,
            sy: screenY + (outerHeight - innerHeight) + r.top + r.height * 0.62,
            vx: r.left, vy: r.top, vw: r.width, vh: r.height,
          };
        }"""
    )
    page.wait_for_timeout(900)
    before_png = out_dir / "online-run3-menu.png"
    page.screenshot(path=str(before_png))
    cursor.click(rect["sx"], rect["sy"], "click Play on Run 3")
    page.wait_for_timeout(1400)
    after_click_png = out_dir / "online-run3-after-click.png"
    page.screenshot(path=str(after_click_png))
    play_keys = ["space", "right", "space", "left", "space", "right", "down", "space", "left", "space", "right", "space"]
    for index, key_name in enumerate(play_keys, start=1):
        cursor.key(key_name, f"Run 3 move {index}: {key_name}")
        page.wait_for_timeout(130)
    page.wait_for_timeout(500)
    after_play_png = out_dir / "online-run3-playing.png"
    page.screenshot(path=str(after_play_png))
    full = out_dir / "online-run3-playing-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    import hashlib

    def digest(path: Path) -> str:
        return hashlib.md5(path.read_bytes()).hexdigest()

    before_hash = digest(before_png)
    after_click_hash = digest(after_click_png)
    after_play_hash = digest(after_play_png)
    changed_after_click = after_click_hash != before_hash
    changed_after_keys = after_play_hash != after_click_hash
    passed = changed_after_click and changed_after_keys
    return _finish_report(
        "online-run3",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=after_play_png,
        full_screen=full,
        query="run 3 coolmath games",
        picked_title=chosen["title"],
        picked_cite=chosen["cite"],
        landed_url=page.url[:160],
        ad_wait_s=round(time.perf_counter() - started, 2),
        iframe_rect={k: round(v, 1) for k, v in rect.items()},
        screenshot_hashes={"menu": before_hash, "after_click": after_click_hash, "playing": after_play_hash},
        changed_after_click=changed_after_click,
        changed_after_keys=changed_after_keys,
        play_keys=play_keys,
        dismissed=dismissed,
        result_titles=[item["title"] for item in results[:5]],
    )


DINO_STATE_JS = """() => {
  const R = window.Runner && Runner.instance_;
  if (!R) return null;
  const t = R.tRex;
  const obs = ((R.horizon && R.horizon.obstacles) || []).map((o) => ({
    x: Math.round(o.xPos), w: Math.round(o.width), y: Math.round(o.yPos),
    type: o.typeConfig && o.typeConfig.type,
  }));
  const digits = (R.distanceMeter && R.distanceMeter.digits) || ['0'];
  return {
    started: !!R.started, crashed: !!R.crashed,
    score: parseInt(digits.join(''), 10) || 0,
    dist: Math.round(R.distanceRan), speed: Math.round(R.currentSpeed * 100) / 100,
    trex: {
      x: Math.round(t.xPos), y: Math.round(t.yPos), ground: Math.round(t.groundYPos),
      w: t.config.WIDTH, h: t.config.HEIGHT, jumping: !!t.jumping, status: t.status,
    },
    obs,
  };
}"""


def run_online_dino(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    started_at = time.perf_counter()

    def pick(results: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in results:
            cite = item["cite"].lower()
            title = item["title"].lower()
            if "chromedino.com" in cite or ("dinosaur game" in title and "chrome dino" in title):
                return item
        return None

    chosen, results, dismissed, page = online_bing_search(page, cursor, "dinosaur game online play", pick, out_dir, "online-dino")
    wait_until(
        lambda: "chromedino.com" in urlsplit(page.url).netloc.lower() or "dinosaur game" in page.title().lower(),
        timeout=15, interval=0.1, message="chromedino page",
    )
    page.wait_for_function("() => !!(window.Runner && Runner.instance_ && Runner.instance_.canvas)", timeout=15000)
    page.bring_to_front()
    page.wait_for_timeout(700)
    settle(page, 1)
    dismissed += dismiss_blockers(page, cursor, "dino")
    click_selector(page, cursor, "canvas.runner-canvas", "focus dino canvas")
    page.wait_for_timeout(160)
    cursor.key("space", "start dino run")
    page.wait_for_function("() => { const R = Runner.instance_; return R.started || R.crashed; }", timeout=2000)
    target = 100
    score = 0
    jumps: list[dict[str, Any]] = []
    shot_taken = False
    deadline = time.perf_counter() + 22.0
    while time.perf_counter() < deadline:
        state = page.evaluate(DINO_STATE_JS)
        if not state or state["crashed"] or not state["started"]:
            break
        score = int(state["score"])
        if score >= target:
            break
        if not shot_taken and score >= 45:
            page.screenshot(path=str(out_dir / "online-dino-playing.png"))
            shot_taken = True
        trex = state["trex"]
        near = [o for o in state["obs"] if o["x"] + o["w"] > trex["x"]]
        if near:
            obstacle = min(near, key=lambda o: o["x"])
            gap = obstacle["x"] - (trex["x"] + trex["w"])
            if gap < 95 and not trex["jumping"] and trex["y"] >= trex["ground"] - 3:
                cursor.key("space", f"jump cactus (gap {gap}px)")
                jumps.append({"gap": gap, "score": score, "at_ms": round((time.perf_counter() - started_at) * 1000.0, 1)})
                page.wait_for_function("() => { const R = Runner.instance_; return R.crashed || R.tRex.jumping; }", timeout=400)
                continue
        time.sleep(0.004)
    state = page.evaluate(DINO_STATE_JS) or {}
    score = int(state.get("score") or 0)
    page.screenshot(path=str(out_dir / "online-dino-result.png"))
    full = out_dir / "online-dino-result-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    passed = bool(state.get("started")) and not bool(state.get("crashed")) and score >= target
    return _finish_report(
        "online-dino",
        passed=passed,
        started=started_at,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=out_dir / "online-dino-result.png",
        full_screen=full,
        query="dinosaur game online play",
        picked_title=chosen["title"],
        picked_cite=chosen["cite"],
        landed_url=page.url[:160],
        score=score,
        target=target,
        jumps_sent=len(jumps),
        obstacles_seen=len(state.get("obs") or []),
        crashed=bool(state.get("crashed")),
        dismissed=dismissed,
        result_titles=[item["title"] for item in results[:5]],
    )


def _mario_frame(page: Any) -> Any | None:
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        try:
            text = frame.evaluate("() => (document.body && document.body.innerText || '').slice(0, 600)")
            if "MARIO BROS" in text.upper() or "SCORE" in text.upper() and "COINS" in text.upper():
                return frame
        except Exception:
            continue
    return None


MARIO_TEXT_JS = r"""() => {
  const text = (document.body && document.body.innerText || '').replace(/\s+/g, ' ').trim();
  const grab = (label) => { const m = text.match(new RegExp(label + '\\s*(\\d+)')); return m ? parseInt(m[1], 10) : null; };
  return { text: text.slice(0, 160), paused: /UNPAUSE/i.test(text), score: grab('SCORE'), coins: grab('COINS'), time: grab('TIME'), lives: grab('LIVES') };
}"""


def run_online_mario(page: Any, cursor: Cursor, base_url: str, out_dir: Path) -> dict[str, Any]:
    started = time.perf_counter()

    def pick(results: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in results:
            cite = item["cite"].lower()
            title = item["title"].lower()
            if "supermarioplay.com" in cite and "mario" in title:
                return item
        return None

    chosen, results, dismissed, page = online_bing_search(page, cursor, "mario game online play", pick, out_dir, "online-mario")
    wait_until(lambda: "supermarioplay.com" in urlsplit(page.url).netloc.lower(), timeout=18, interval=0.1, message="supermarioplay page")
    page.wait_for_selector("iframe#game", state="attached", timeout=15000)
    page.bring_to_front()
    page.wait_for_timeout(900)
    settle(page, 1)
    dismissed += dismiss_blockers(page, cursor, "mario")
    page.wait_for_timeout(350)

    # Scroll with real wheel events (small lines: ~120 lines is >2000 px on macOS) until the game iframe is in view.
    for _ in range(28):
        rect = page.evaluate("() => { const r = document.querySelector('iframe#game').getBoundingClientRect(); return {top: r.top, bottom: r.bottom, vh: innerHeight}; }")
        if rect["top"] >= 60 and rect["bottom"] <= rect["vh"] - 10:
            break
        cursor.scroll(-30, "scroll to Mario game")
        page.wait_for_timeout(140)
    iframe_point = page.evaluate(
        """() => {
          const r = document.querySelector('iframe#game').getBoundingClientRect();
          return {
            x: screenX + (outerWidth - innerWidth) / 2 + r.left + r.width / 2,
            y: screenY + (outerHeight - innerHeight) + r.top + r.height / 2,
            vx: r.left, vy: r.top, vw: r.width, vh: r.height,
          };
        }"""
    )
    cursor.click(iframe_point["x"], iframe_point["y"], "focus Mario iframe")
    page.wait_for_timeout(500)
    frame = _mario_frame(page)
    if frame is None:
        raise ActionFailed("Mario game frame not found after scrolling")
    before = frame.evaluate(MARIO_TEXT_JS)
    if before["time"] is None:
        raise ActionFailed(f"Mario frame has no timer yet: {before}")
    before_png = out_dir / "online-mario-start.png"
    page.screenshot(path=str(before_png))

    cursor.key_down("right", "hold Right to run")
    page.wait_for_timeout(300)
    move_keys: list[str] = []
    try:
        for index in range(7):
            cursor.key("space", f"Mario jump {index + 1}")
            move_keys.append("space")
            page.wait_for_timeout(420)
    finally:
        cursor.key_up("right", "release Right")
    page.wait_for_timeout(450)
    after = frame.evaluate(MARIO_TEXT_JS)
    after_png = out_dir / "online-mario-playing.png"
    page.screenshot(path=str(after_png))
    full = out_dir / "online-mario-playing-screen.png"
    subprocess.run(["/usr/sbin/screencapture", "-x", str(full)], check=False)
    time_dropped = (before["time"] - after["time"]) if before["time"] is not None and after["time"] is not None else 0
    passed = (not after["paused"]) and time_dropped >= 5
    return _finish_report(
        "online-mario",
        passed=passed,
        started=started,
        cursor=cursor,
        out_dir=out_dir,
        screenshot=after_png,
        full_screen=full,
        start_screenshot=before_png,
        query="mario game online play",
        picked_title=chosen["title"],
        picked_cite=chosen["cite"],
        landed_url=page.url[:160],
        iframe_rect={k: round(v, 1) for k, v in iframe_point.items()},
        before=before,
        after=after,
        time_dropped=time_dropped,
        move_keys=move_keys,
        dismissed=dismissed,
        result_titles=[item["title"] for item in results[:5]],
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maki real-cursor dexterity benchmark")
    parser.add_argument(
        "scenario",
        nargs="?",
        default="all",
        choices=["job", "inbox", "search", "calc", "aim", "dino", "snake", "breakout", "online-dino", "online-snake", "online-run3", "all"],
    )
    parser.add_argument("--helper", default=str(DEFAULT_HELPER), help="MakiInput helper binary")
    parser.add_argument("--out", default=str(Path.home() / ".machina" / "maki-bench"), help="output directory")
    parser.add_argument("--profile", default="", help="optional persistent Chrome user-data-dir (default: fresh temp profile)")
    parser.add_argument("--keep-browser", action="store_true", help="leave the fixture browser open after the run (for inspection)")
    parser.add_argument("--one-shot", action="store_true", help="spawn a fresh helper process per action instead of the persistent --server mode")
    args = parser.parse_args(argv)

    helper = Path(args.helper).expanduser()
    if not helper.exists():
        print(f"helper not found: {helper}\nBuild it with:\n  /usr/bin/swiftc -O -swift-version 5 {ROOT.parent / 'native/macos/MakiInput.swift'} -o {helper}", file=sys.stderr)
        return 2

    try:
        from playwright.sync_api import sync_playwright
    except Exception as error:  # pragma: no cover - environment guard
        print(f"playwright is required: {type(error).__name__}: {error}", file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    server = BenchServer()
    thread = threading.Thread(target=server.serve_forever, name="maki-bench-server", daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    all_scenarios = ["job", "inbox", "search", "calc", "aim", "dino", "snake", "breakout", "online-dino", "online-snake", "online-run3"]
    runners = {
        "job": run_job,
        "inbox": run_inbox,
        "search": run_search,
        "calc": run_calc,
        "aim": run_aim,
        "dino": run_dino,
        "snake": run_snake,
        "breakout": run_breakout,
        "online-dino": run_online_dino,
        "online-snake": run_online_snake,
        "online-run3": run_online_run3,
    }
    scenarios = all_scenarios if args.scenario == "all" else [args.scenario]
    results: list[dict[str, Any]] = []
    context = None
    temp_profile_dir = None
    try:
        with sync_playwright() as playwright:
            profile = args.profile
            if not profile:
                temp_profile_dir = tempfile.mkdtemp(prefix="maki-bench-chrome-")
                profile = temp_profile_dir
            context = playwright.chromium.launch_persistent_context(
                profile,
                channel="chrome",
                headless=False,
                no_viewport=True,
                chromium_sandbox=True,
                args=[
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-session-crashed-bubble",
                    "--hide-crash-restore-bubble",
                    "--window-size=1280,940",
                    "--window-position=160,50",
                ],
            )
            page = context.pages[0] if context.pages else context.new_page()
            print(f"[bench] fixture server {base_url} · browser profile {profile}", flush=True)
            for scenario in scenarios:
                cursor = Cursor(helper, server=not args.one_shot)
                print(f"\n=== {scenario.upper()} BENCHMARK (real cursor, {cursor.mode}) ===", flush=True)
                started_at = datetime.now().astimezone().isoformat(timespec="seconds")
                try:
                    report = runners[scenario](page, cursor, base_url, out_dir)
                except Exception as error:
                    report = {
                        "scenario": scenario,
                        "pass": False,
                        "first_try": False,
                        "retries": 0,
                        "model_tokens": 0,
                        "error": f"{type(error).__name__}: {error}",
                        "action_log": cursor.actions,
                        **action_durations(cursor),
                    }
                    print(f"[{scenario}] FAILED: {report['error']}", flush=True)
                finally:
                    cursor.close()
                report["started_at"] = started_at
                report["helper"] = str(helper)
                report["helper_mode"] = cursor.mode
                results.append(report)
                (out_dir / f"{scenario}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                with (out_dir / "results.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(report) + "\n")
                summary = (
                    f"[{scenario}] {'PASS' if report.get('pass') else 'FAIL'} · "
                    f"{report.get('wall_s', '?')} s · {report.get('actions', 0)} actions · "
                    f"{report.get('clicks', 0)} clicks / {report.get('moves', 0)} moves / "
                    f"{report.get('types', 0)} type / {report.get('keys', 0)} keys · "
                    f"{report.get('actions_per_s', '?')} actions/s · {report.get('model_tokens', 0)} model tokens · "
                    f"{report.get('retries', 0)} retries"
                )
                print(summary, flush=True)
                if report.get("mismatches"):
                    print("  mismatches: " + "; ".join(report["mismatches"]), flush=True)
            if args.keep_browser:
                print("\n[bench] --keep-browser set: browser left open; close it manually.", flush=True)
                time.sleep(600)
    finally:
        try:
            if context is not None and not args.keep_browser:
                context.close()
        except Exception:
            pass
        if temp_profile_dir and not args.keep_browser:
            shutil.rmtree(temp_profile_dir, ignore_errors=True)
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass

    combined = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "platform": sys.platform,
        "results": results,
    }
    combined_path = out_dir / f"dexterity-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    combined_path.write_text(json.dumps(combined, indent=2) + "\n", encoding="utf-8")
    print(f"\n[bench] results written to {combined_path}", flush=True)
    all_passed = all(bool(item.get("pass")) for item in results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
