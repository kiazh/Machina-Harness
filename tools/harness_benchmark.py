#!/usr/bin/env python3
"""Head-to-head harness benchmark: Machina vs installed external harnesses.

Honest, cheap, and objective. Each task ships a prompt plus a *deterministic*
checker (a Python predicate over the produced file or stdout) so success is
graded by code, not an LLM judge — no judge tokens, no judge bias. Every
harness runs the identical task through the same bounded ``interop.run_task``
path (Machina runs through its own CLI as one of the contestants), in an
isolated temp workspace, and we record: did the checker pass, wall-clock time,
and exit status.

What this measures: task success rate and latency on a fixed, self-verifying
task set, per harness. What it does NOT measure: subjective output quality,
long-horizon agentic work, or tokens (external CLIs do not report usage
uniformly, so a token column would be a guess — omitted rather than faked).

Usage (nothing is committed; results print + optional --out JSON):

    .venv/bin/python tools/harness_benchmark.py --harnesses opencode,codex
    .venv/bin/python tools/harness_benchmark.py --list
    .venv/bin/python tools/harness_benchmark.py --timeout 180 --out results.json

This script only runs harnesses already installed on the machine; it never
installs anything and never calls a provider directly (each harness uses its
own configured model).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Task:
    """One self-verifying task: a prompt and a deterministic checker."""

    task_id: str
    prompt: str
    #: Given the task's temp workspace dir, return True iff the task succeeded.
    check: Callable[[Path], bool]
    timeout: float = 180.0


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _init_git(root: Path) -> None:
    """A real agent workspace is a git repo; some harnesses (codex) require it.

    Initializing one makes the comparison fair — every harness runs in the same
    kind of workspace an agent actually operates in, not a bare temp dir.
    """
    import subprocess

    try:
        subprocess.run(
            ["git", "init", "-q"], cwd=str(root), capture_output=True, text=True, timeout=10
        )
    except (subprocess.SubprocessError, OSError):
        pass


def _check_fizzbuzz(root: Path) -> bool:
    # A correct fizzbuzz.py must, when run, print the canonical 1..15 sequence.
    target = root / "fizzbuzz.py"
    if not target.exists():
        return False
    import subprocess

    try:
        out = subprocess.run(
            [sys.executable, str(target)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return False
    lines = [line.strip().lower() for line in out.splitlines() if line.strip()]
    expected = [
        "1",
        "2",
        "fizz",
        "4",
        "buzz",
        "fizz",
        "7",
        "8",
        "fizz",
        "buzz",
        "11",
        "fizz",
        "13",
        "14",
        "fizzbuzz",
    ]
    return lines[:15] == expected


def _check_palindrome(root: Path) -> bool:
    target = root / "palindrome.py"
    if not target.exists():
        return False
    import subprocess

    probe = (
        "import palindrome as p\n"
        "f=getattr(p,'is_palindrome',None)\n"
        "assert f is not None\n"
        "assert f('racecar') is True and f('hello') is False and f('') is True\n"
        "print('PASS')\n"
    )
    try:
        out = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return False
    return "PASS" in out


def _check_json_fix(root: Path) -> bool:
    # The task provides a broken JSON file; a correct fix makes it parse and
    # keep the intended keys.
    target = root / "data.json"
    if not target.exists():
        return False
    try:
        data = json.loads(_read(target))
    except (json.JSONDecodeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("name") == "machina" and data.get("count") == 3


TASKS: tuple[Task, ...] = (
    Task(
        task_id="fizzbuzz",
        prompt=(
            "Create a file named fizzbuzz.py in the current directory. When run with "
            "`python fizzbuzz.py` it must print the numbers 1 to 15, one per line, but "
            "print 'Fizz' for multiples of 3, 'Buzz' for multiples of 5, and 'FizzBuzz' "
            "for multiples of both. Print nothing else."
        ),
        check=_check_fizzbuzz,
    ),
    Task(
        task_id="palindrome",
        prompt=(
            "Create a file named palindrome.py in the current directory that defines a "
            "function is_palindrome(s: str) -> bool returning True if s reads the same "
            "forwards and backwards, False otherwise. The empty string is a palindrome."
        ),
        check=_check_palindrome,
    ),
    Task(
        task_id="json-fix",
        prompt=(
            "There is a file data.json in the current directory with a syntax error. "
            "Fix it so it is valid JSON. It must parse to an object with exactly "
            'name="machina" (string) and count=3 (number). Keep those values.'
        ),
        check=_check_json_fix,
    ),
)

#: Fixtures written into each task's workspace before the harness runs.
_FIXTURES: dict[str, dict[str, str]] = {
    "json-fix": {"data.json": '{\n  "name": "machina",\n  "count": 3,\n}\n'},  # trailing comma
}


@dataclass
class TaskResult:
    harness: str
    task_id: str
    passed: bool
    seconds: float
    exit_code: int | None
    error: str = ""


@dataclass
class HarnessScore:
    harness: str
    results: list[TaskResult] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def mean_seconds(self) -> float:
        times = [r.seconds for r in self.results]
        return sum(times) / len(times) if times else 0.0


def _run_machina(task: Task, timeout: float) -> TaskResult:
    """Run Machina itself as a contestant via its headless ``machina run``.

    Machina is not an external ``run_task`` platform (it is the internal loop),
    so it enters the benchmark through its own CLI in workspace mode, bounded
    by the same deadline and graded by the same deterministic checker.
    """
    import subprocess

    workspace = Path(tempfile.mkdtemp(prefix=f"bench_machina_{task.task_id}_"))
    _init_git(workspace)
    try:
        for name, content in _FIXTURES.get(task.task_id, {}).items():
            (workspace / name).write_text(content, encoding="utf-8")
        started = time.monotonic()
        exit_code: int | None = None
        err = ""
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "machina", "run", "--mode", "workspace", task.prompt],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            exit_code = proc.returncode
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "")[:200]
        except subprocess.TimeoutExpired:
            err = "timed out"
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
        elapsed = time.monotonic() - started
        try:
            passed = bool(task.check(workspace))
        except Exception:
            passed = False
        return TaskResult(
            harness="machina",
            task_id=task.task_id,
            passed=passed,
            seconds=round(elapsed, 1),
            exit_code=exit_code,
            error="" if passed else err,
        )
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _run_one(harness: str, task: Task, timeout: float) -> TaskResult:
    if harness == "machina":
        return _run_machina(task, timeout)
    from machina import interop

    workspace = Path(tempfile.mkdtemp(prefix=f"bench_{harness}_{task.task_id}_"))
    _init_git(workspace)
    try:
        for name, content in _FIXTURES.get(task.task_id, {}).items():
            (workspace / name).write_text(content, encoding="utf-8")
        started = time.monotonic()
        try:
            result = interop.run_task(harness, task.prompt, timeout=timeout, cwd=workspace)
            exit_code = result.exit_code
            err = "" if result.ok else (result.unsupported_reason or (result.stderr or "")[:200])
        except Exception as exc:  # a harness failure is a failed task, not a crash
            exit_code = None
            err = f"{type(exc).__name__}: {exc}"
        elapsed = time.monotonic() - started
        try:
            passed = bool(task.check(workspace))
        except Exception:
            passed = False
        return TaskResult(
            harness=harness,
            task_id=task.task_id,
            passed=passed,
            seconds=round(elapsed, 1),
            exit_code=exit_code,
            error="" if passed else err,
        )
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _installed(harness: str) -> bool:
    if harness == "machina":
        return True  # we are Machina
    from machina import interop

    try:
        spec = interop.resolve_platform(harness)
    except Exception:
        return False
    for binary in getattr(spec, "binaries", ()):  # pragma: no branch
        if shutil.which(binary):
            return True
    return False


def run_benchmark(harnesses: list[str], *, timeout: float) -> list[HarnessScore]:
    scores: list[HarnessScore] = []
    for harness in harnesses:
        if not _installed(harness):
            print(f"  skip {harness}: not installed", file=sys.stderr)
            continue
        score = HarnessScore(harness=harness)
        for task in TASKS:
            print(f"  {harness} / {task.task_id} ...", file=sys.stderr, flush=True)
            score.results.append(_run_one(harness, task, timeout))
        scores.append(score)
    return scores


def _print_table(scores: list[HarnessScore]) -> None:
    if not scores:
        print("No installed harnesses to benchmark.")
        return
    width = max(len(s.harness) for s in scores)
    header = f"{'harness':<{width}}  pass/total  mean_s"
    print("\n" + header)
    print("-" * len(header))
    for score in sorted(scores, key=lambda s: (-s.passed, s.mean_seconds)):
        print(
            f"{score.harness:<{width}}  {score.passed}/{score.total}        {score.mean_seconds:>5.1f}"
        )
    print("\nper-task:")
    for score in scores:
        for r in score.results:
            mark = "PASS" if r.passed else "FAIL"
            note = "" if r.passed else f"  ({r.error[:60]})"
            print(f"  {score.harness:<{width}}  {r.task_id:<12} {mark}  {r.seconds:>5.1f}s{note}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harnesses",
        default="machina,opencode,codex,hermes,claude",
        help="Comma-separated harness keys to benchmark (installed ones only)",
    )
    parser.add_argument("--timeout", type=float, default=180.0, help="Per-task deadline (seconds)")
    parser.add_argument("--list", action="store_true", help="List tasks and exit")
    parser.add_argument("--out", type=str, default="", help="Write results JSON to this path")
    args = parser.parse_args()

    if args.list:
        for task in TASKS:
            print(f"{task.task_id}: {task.prompt[:80]}...")
        return

    harnesses = [h.strip().lower() for h in args.harnesses.split(",") if h.strip()]
    print(f"Benchmarking {harnesses} on {len(TASKS)} self-verifying tasks...", file=sys.stderr)
    scores = run_benchmark(harnesses, timeout=args.timeout)
    _print_table(scores)

    if args.out:
        payload = {
            "tasks": [t.task_id for t in TASKS],
            "harnesses": [
                {
                    "harness": s.harness,
                    "passed": s.passed,
                    "total": s.total,
                    "mean_seconds": round(s.mean_seconds, 2),
                    "results": [vars(r) for r in s.results],
                }
                for s in scores
            ],
        }
        Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nWrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
