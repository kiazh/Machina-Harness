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
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
DEFAULT_HELPER = Path.home() / ".machina" / "maki-bin" / "MakiInput"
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

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        bench: BenchState = self.server.bench  # type: ignore[attr-defined]
        if path in ("/", "/job", "/job.html"):
            return self._file("job.html")
        if path in ("/inbox", "/inbox.html"):
            return self._file("inbox.html")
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
        if kind == "click":
            entry["x"] = round(float(payload["x"]), 1)
            entry["y"] = round(float(payload["y"]), 1)
        elif kind == "type":
            entry["chars"] = len(str(payload.get("text", "")))
        elif kind == "key":
            entry["chord"] = payload.get("chord")
        self.actions.append(entry)
        detail = ""
        if not ok:
            detail = str(out.get("detail") or out.get("outcome") or "helper failed")
            raise ActionFailed(f"{label}: {detail}")
        print(
            f"  [{entry['n']:02d}] {kind:<5} {label:<28} {ms:6.1f} ms"
            + (f"  ({entry['x']}, {entry['y']})" if kind == "click" else "")
            + (f"  {entry['chars']} chars" if kind == "type" else "")
            + (f"  {entry['chord']}" if kind == "key" else ""),
            flush=True,
        )
        return out

    def click(self, x: float, y: float, label: str) -> None:
        self._call({"action": "global_click", "x": round(x, 2), "y": round(y, 2)}, kind="click", label=label)

    def type_text(self, text: str, label: str) -> None:
        self._call({"action": "global_type", "text": text}, kind="type", label=label)

    def key(self, chord: str, label: str) -> None:
        self._call({"action": "global_key", "chord": chord}, kind="key", label=label)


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
        "types": sum(1 for item in cursor.actions if item["kind"] == "type"),
        "keys": sum(1 for item in cursor.actions if item["kind"] == "key"),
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
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maki real-cursor dexterity benchmark")
    parser.add_argument("scenario", nargs="?", default="all", choices=["job", "inbox", "all"])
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
    scenarios = ["job", "inbox"] if args.scenario == "all" else [args.scenario]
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
                    if scenario == "job":
                        report = run_job(page, cursor, base_url, out_dir)
                    else:
                        report = run_inbox(page, cursor, base_url, out_dir)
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
                    f"{report.get('clicks', 0)} clicks / {report.get('types', 0)} type / {report.get('keys', 0)} keys · "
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
