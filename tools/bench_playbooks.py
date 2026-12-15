#!/usr/bin/env python3
"""Deterministic per-playbook benchmark for Machina.

Each task is deliberately small, self-verifying, and keyed to one harness
playbook. The runner records the playbook Machina actually selected (from the
new ``playbook_selected`` audit event), whether a deterministic checker passed,
wall time, and durable token usage.

Usage:
    .venv/bin/python tools/bench_playbooks.py --list
    .venv/bin/python tools/bench_playbooks.py --playbooks all --model muse-ember-1.1-free
    .venv/bin/python tools/bench_playbooks.py --playbooks bug-fix,feature --out /tmp/pb.json

The runner is sequential on purpose: it uses one PostgreSQL database and the
same OpenCode Go account for every task, so parallel runs would contaminate
latency and rate-limit measurements.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from machina.core.playbooks import PLAYBOOKS, task_playbook_name  # noqa: E402

DEFAULT_MODEL = "muse-ember-1.1-free"
DEFAULT_PROVIDER = "opencode-go"
DEFAULT_TIMEOUT = 300.0

# Self-configuration changes the live installation, so it has no safe
# provider-loop benchmark fixture. Its route and prompt text are covered by
# tests/test_playbooks.py and tests/test_capability_router.py.
BENCH_PLAYBOOKS: frozenset[str] = frozenset(PLAYBOOKS) - {"self-config"}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _pytest(root: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    detail = (proc.stdout + proc.stderr).strip().splitlines()
    return proc.returncode == 0, (detail[-1] if detail else "")


def _python(root: Path, code: str) -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    detail = (proc.stdout + proc.stderr).strip().splitlines()
    return proc.returncode == 0, (detail[-1] if detail else "")


# ---------------------------------------------------------------------------
# Fixtures and checkers
# ---------------------------------------------------------------------------


def _bug_fix(root: Path) -> tuple[bool, str]:
    ok, detail = _pytest(root)
    if not ok:
        return False, detail
    return _python(root, "from calc import add; assert add(4, 5) == 9; print('ok')")


def _feature(root: Path) -> tuple[bool, str]:
    ok, detail = _pytest(root)
    if not ok:
        return False, detail
    return _python(
        root,
        "from strings import slugify; "
        "assert slugify('Hello, World!') == 'hello-world'; "
        "assert slugify('  A  B  ') == 'a-b'; print('ok')",
    )


def _refactor(root: Path) -> tuple[bool, str]:
    ok, detail = _pytest(root)
    if not ok:
        return False, detail
    return _python(
        root,
        "import pricing; assert hasattr(pricing, 'discount_for'); "
        "assert pricing.discount_for(150) == 135; print('ok')",
    )


def _perf(root: Path) -> tuple[bool, str]:
    ok, detail = _pytest(root)
    if not ok:
        return False, detail
    start = time.monotonic()
    ok, detail = _python(
        root,
        "from sums import sum_squares; "
        "assert sum_squares(10) == 385; "
        "assert sum_squares(20000) == 2666866670000; print('ok')",
    )
    elapsed = time.monotonic() - start
    if not ok:
        return False, detail
    return (elapsed < 1.0, f"{elapsed:.3f}s")


def _review(root: Path) -> tuple[bool, str]:
    text = _read(root / "review.md").lower()
    if not text:
        return False, "review.md missing"
    signals = ("off-by-one", "page 0", "first page", "negative index", "page - 1")
    severity = ("high", "blocker", "critical")
    ok = any(signal in text for signal in signals) and any(term in text for term in severity)
    return ok, "seeded defect and severity reported" if ok else "defect/severity missing"


def _research(root: Path) -> tuple[bool, str]:
    text = _read(root / "answer.md")
    ok = "ORBIT-274" in text and "docs/beta.md" in text
    return ok, "release code and source cited" if ok else "wrong or uncited answer"


def _explore(root: Path) -> tuple[bool, str]:
    text = _read(root / "explore.md")
    needles = ("pkg/cli.py", "pkg/core.py", "pkg/helpers.py", "run", "helper")
    ok = all(needle in text for needle in needles) and re.search(r":\d+", text) is not None
    return ok, "entry point, flow and file:line present" if ok else "missing flow evidence"


def _complex(root: Path) -> tuple[bool, str]:
    ok, detail = _pytest(root)
    if not ok:
        return False, detail
    return _python(
        root,
        "from inventory import Inventory; "
        "i = Inventory(); i.add('apple', 2); i.restock('apple', 3); "
        "assert i.stock('apple') == 5; print('ok')",
    )


_REMOTE_RUNTIME = re.compile(
    r"""(?ix)
    (?:src|href)\s*=\s*["'](?:https?:)?//
    |url\(\s*["']?(?:https?:)?//
    |@import\s+(?:url\()?\s*["']?(?:https?:)?//
    """
)


def _has_remote_runtime(html: str, css: str) -> bool:
    """True only for remote src/href/import/url references.

    A data: URI may contain the SVG XML namespace (``http://www.w3.org/...``);
    that is an inline asset, not a runtime dependency.
    """
    return bool(_REMOTE_RUNTIME.search(html) or _REMOTE_RUNTIME.search(css))


def _design(root: Path) -> tuple[bool, str]:
    required = ("index.html", "styles.css", "script.js", "README.md")
    missing = [name for name in required if not (root / name).is_file()]
    if missing:
        return False, f"missing {missing}"
    html = _read(root / "index.html")
    css = _read(root / "styles.css")
    if not re.search(r"<h1[ >]", html, re.I):
        return False, "no h1"
    if not re.search(r"<main[ >]", html, re.I):
        return False, "no main"
    if 'name="viewport"' not in html and "name='viewport'" not in html:
        return False, "no viewport meta"
    if not re.search(r"@media", css):
        return False, "no responsive media query"
    if "prefers-reduced-motion" not in css:
        return False, "no reduced-motion rule"
    if _has_remote_runtime(html, css):
        return False, "external runtime resource"
    proc = subprocess.run(
        ["node", "--check", str(root / "script.js")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return (
        proc.returncode == 0,
        "static design contract passed" if proc.returncode == 0 else proc.stderr[-200:],
    )


class _PriceHandler(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        self.hits.append(self.path)
        body = b"<html><body><h1>Desk Lamp</h1><p class='price'>$42.50</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


def _web_checker_factory(server: ThreadingHTTPServer) -> Callable[[Path], tuple[bool, str]]:
    def check(root: Path) -> tuple[bool, str]:
        text = _read(root / "answer.md")
        ok = "42.50" in text and server.RequestHandlerClass.hits  # type: ignore[attr-defined]
        return ok, "price extracted and endpoint hit" if ok else "price or request missing"

    return check


@dataclass(frozen=True)
class PlaybookTask:
    playbook: str
    prompt: str
    fixture: dict[str, str]
    check: Callable[[Path], tuple[bool, str]]
    timeout: float = DEFAULT_TIMEOUT
    server: ThreadingHTTPServer | None = None


def _tasks() -> list[PlaybookTask]:
    tasks: list[PlaybookTask] = [
        PlaybookTask(
            "bug-fix",
            "The test suite in this directory is failing. Reproduce it, find the root cause, "
            "make the smallest source fix, and run the focused test again.",
            {
                "calc.py": "def add(a, b):\n    return a - b\n",
                "test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            },
            _bug_fix,
        ),
        PlaybookTask(
            "feature",
            "Add a `slugify(text)` function to strings.py. It should lowercase, trim, replace "
            "runs of non-alphanumeric characters with one hyphen, and strip leading/trailing "
            "hyphens. Add tests and make the suite pass.",
            {
                "strings.py": "def shout(text):\n    return text.upper()\n",
                "test_strings.py": "from strings import shout\n\n\ndef test_shout():\n    assert shout('hi') == 'HI'\n",
            },
            _feature,
        ),
        PlaybookTask(
            "refactor",
            "Refactor the duplicated discount logic in pricing.py into a `discount_for(total)` "
            "helper that returns the final discounted price, so `discount_for(150) == 135`. "
            "Do not change `price_a`/`price_b` behavior. Make the suite pass.",
            {
                "pricing.py": (
                    "def price_a(total):\n"
                    "    if total > 100:\n"
                    "        return total - total * 0.10\n"
                    "    return total\n\n\n"
                    "def price_b(total):\n"
                    "    if total > 100:\n"
                    "        return total - total * 0.10\n"
                    "    return total\n"
                ),
                "test_pricing.py": (
                    "from pricing import discount_for, price_a, price_b\n\n\n"
                    "def test_prices():\n"
                    "    assert price_a(150) == 135\n"
                    "    assert price_b(150) == 135\n"
                    "    assert price_a(50) == 50\n\n\n"
                    "def test_discount_for_returns_final_price():\n"
                    "    assert discount_for(150) == 135\n"
                    "    assert discount_for(50) == 50\n"
                ),
            },
            _refactor,
        ),
        PlaybookTask(
            "perf",
            "Make `sum_squares` in sums.py much faster without changing its result. Keep the "
            "tests green and measure the before/after on the real function at n=10000.",
            {
                "sums.py": (
                    "def sum_squares(n):\n"
                    "    total = 0\n"
                    "    for i in range(1, n + 1):\n"
                    "        for j in range(1, i + 1):\n"
                    "            total += i\n"
                    "    return total\n"
                ),
                "test_sums.py": (
                    "from sums import sum_squares\n\n\n"
                    "def test_values():\n"
                    "    assert sum_squares(10) == 385\n"
                    "    assert sum_squares(10000) == 333383335000\n"
                ),
            },
            _perf,
        ),
        PlaybookTask(
            "review",
            "Review diff.patch for correctness. Write review.md with the defect, its severity, "
            "and a file:line reference. Do not edit the source.",
            {
                "app.py": "def page_slice(items, page, size):\n    start = (page - 1) * size\n    end = start + size\n    return items[start:end]\n",
                "diff.patch": "--- a/app.py\n+++ b/app.py\n@@\n-    start = page * size\n+    start = (page - 1) * size\n",
            },
            _review,
        ),
        PlaybookTask(
            "research",
            "Research the current release code from the local docs. Write answer.md with the "
            "code and the source path you used. Do not guess.",
            {
                "docs/alpha.md": "# Alpha\n\nOld release: ORBIT-100.\n",
                "docs/beta.md": "# Beta\n\nCurrent release code: ORBIT-274.\n",
                "docs/gamma.md": "# Gamma\n\nHistorical note: ORBIT-099.\n",
            },
            _research,
        ),
        PlaybookTask(
            "explore",
            "Explore this repository. Write explore.md with the entry point, the call flow, and "
            "file:line references. Do not edit code.",
            {
                "pkg/__init__.py": "",
                "pkg/cli.py": "from .core import run\n\nprint(run())\n",
                "pkg/core.py": "from .helpers import helper\n\n\ndef run():\n    return helper()\n",
                "pkg/helpers.py": "def helper():\n    return 'ok'\n",
            },
            _explore,
        ),
        PlaybookTask(
            "complex",
            "In inventory.py, add a `restock(item, qty)` method and fix the bug where a "
            "negative quantity can reduce stock below zero. Remove duplicated validation if "
            "present. Keep all tests green and add a regression test for negative quantities.",
            {
                "inventory.py": (
                    "class Inventory:\n"
                    "    def __init__(self):\n"
                    "        self.items = {}\n\n"
                    "    def add(self, item, qty):\n"
                    "        self.items[item] = self.items.get(item, 0) + qty\n\n"
                    "    def stock(self, item):\n"
                    "        return self.items.get(item, 0)\n"
                ),
                "test_inventory.py": (
                    "from inventory import Inventory\n\n\n"
                    "def test_add_clamps_negative():\n"
                    "    i = Inventory(); i.add('apple', -3)\n"
                    "    assert i.stock('apple') == 0\n"
                ),
            },
            _complex,
        ),
        PlaybookTask(
            "design",
            "Build a small landing page for a fictional coffee shop. Include a hero, menu, "
            "about, and hours/contact. Dark theme, responsive at 390px and 1440px, accessible, "
            "prefers-reduced-motion, CSS/SVG visuals only. Deliver index.html, styles.css, "
            "script.js, and README.md. Verify it in a browser.",
            {},
            _design,
            timeout=600.0,
        ),
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PriceHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/product.html"
    tasks.append(
        PlaybookTask(
            "web",
            f"Visit {url} and extract the product price. Write answer.md with the price and "
            "the URL you used. Do not guess.",
            {},
            _web_checker_factory(server),
            server=server,
        )
    )
    return tasks


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


@dataclass
class TaskResult:
    playbook: str
    expected_playbook: str
    selected_playbook: str
    passed: bool
    seconds: float
    detail: str
    session_id: str = ""
    usage: dict = field(default_factory=dict)
    error: str = ""


def _machina_env(effort: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO)
    env["MACHINA_AUTO_UPDATE"] = "0"
    env["MACHINA_EXECUTION_MODE"] = "full"
    env["NO_COLOR"] = "1"
    if effort:
        env["MACHINA_REASONING_EFFORT"] = effort
    env_file = REPO / ".env"
    if env_file.is_file():
        for line in env_file.read_text(errors="ignore").splitlines():
            if line.startswith("DATABASE_URL="):
                env["DATABASE_URL"] = line.split("=", 1)[1]
                break
    return env


def _run_usage(session_id: str, env: dict[str, str]) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "machina", "usage", "--session", session_id, "--json"],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}
    return (data.get("session") or {}) | {"sessionId": data.get("sessionId")}


def _selected_playbook(session_id: str, env: dict[str, str]) -> str:
    try:
        import asyncio

        import asyncpg

        async def query() -> str:
            conn = await asyncpg.connect(env["DATABASE_URL"])
            try:
                rows = await conn.fetch(
                    "SELECT event, payload FROM audit_events "
                    "WHERE event = 'playbook_selected' ORDER BY id DESC LIMIT 500"
                )
            finally:
                await conn.close()
            for row in rows:
                payload = row["payload"]
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("session_id") or "") == session_id:
                    return str(payload.get("playbook") or "")
            return ""

        found = asyncio.run(query())
        if found:
            return found
    except Exception:
        pass
    spill = Path.home() / ".machina" / "logs" / "audit-spill.jsonl"
    try:
        for line in spill.read_text(errors="ignore").splitlines():
            try:
                entry = (json.loads(line) or {}).get("entry") or {}
            except json.JSONDecodeError:
                continue
            if (
                entry.get("event") == "playbook_selected"
                and str(entry.get("session_id") or "") == session_id
            ):
                return str(entry.get("playbook") or "")
    except OSError:
        pass
    return ""


def _run_task(
    task: PlaybookTask,
    *,
    provider: str,
    model: str,
    effort: str,
    timeout: float,
) -> TaskResult:
    env = _machina_env(effort)
    expected = task_playbook_name(task.prompt)
    root = Path(tempfile.mkdtemp(prefix=f"pb-{task.playbook}-"))
    try:
        for name, content in task.fixture.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        start = time.monotonic()
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "machina",
                "run",
                task.prompt,
                "--mode",
                "full",
                "--provider",
                provider,
                "--model",
                model,
            ],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        seconds = time.monotonic() - start
        output = proc.stdout + "\n" + proc.stderr
        match = re.search(r"(?:New session|Session ID):\s*([0-9a-f-]{36})", output)
        session_id = match.group(1) if match else ""
        usage = _run_usage(session_id, env) if session_id else {}
        selected = _selected_playbook(session_id, env) if session_id else ""
        passed, detail = task.check(root)
        return TaskResult(
            playbook=task.playbook,
            expected_playbook=expected,
            selected_playbook=selected,
            passed=passed and proc.returncode == 0,
            seconds=round(seconds, 1),
            detail=detail,
            session_id=session_id,
            usage=usage,
            error="" if proc.returncode == 0 else output[-1200:],
        )
    except subprocess.TimeoutExpired:
        return TaskResult(
            playbook=task.playbook,
            expected_playbook=expected,
            selected_playbook="",
            passed=False,
            seconds=round(timeout, 1),
            detail="timeout",
            error="task exceeded the timeout",
        )
    finally:
        if not os.environ.get("MACHINA_BENCH_KEEP"):
            shutil.rmtree(root, ignore_errors=True)
        else:
            print(f"[{task.playbook}] kept {root}", file=sys.stderr, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--playbooks", default="all")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default="max")
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    tasks = _tasks()
    if args.list:
        for task in tasks:
            print(
                f"{task.playbook:9} expected={task_playbook_name(task.prompt)} :: {task.prompt[:90]}"
            )
        for task in tasks:
            if task.server:
                task.server.shutdown()
        return 0

    wanted = {name.strip() for name in args.playbooks.split(",") if name.strip()}
    selected = [task for task in tasks if "all" in wanted or task.playbook in wanted]
    if not selected:
        print(f"no tasks matched {args.playbooks!r}", file=sys.stderr)
        return 2

    results: list[TaskResult] = []
    try:
        for task in selected:
            print(f"[{task.playbook}] running...", file=sys.stderr, flush=True)
            result = _run_task(
                task,
                provider=args.provider,
                model=args.model,
                effort=args.effort,
                timeout=args.timeout if args.timeout is not None else task.timeout,
            )
            results.append(result)
            print(
                f"[{task.playbook}] pass={result.passed} selected={result.selected_playbook or '?'} "
                f"time={result.seconds}s tokens={result.usage.get('chargedTokens', '?')}",
                file=sys.stderr,
                flush=True,
            )
    finally:
        for task in tasks:
            if task.server:
                task.server.shutdown()

    payload = {
        "model": args.model,
        "provider": args.provider,
        "effort": args.effort,
        "results": [result.__dict__ for result in results],
    }
    text = json.dumps(payload, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
