"""OSWorld-Verified / OSWorld 2.0 evaluation adapter for Maki.

Bridges standard OSWorld JSON task specs (``id``, ``instruction``,
``related_apps``, ``evaluator``) to Maki's execution loop and scores outcomes
strictly from external postcondition evidence (files, JSON state, command exit
codes, or custom verifier callables) — never from assistant prose.

Produces leaderboard-ready JSON and Markdown reports with pass rate, step
counts, token usage, cost, and median wall time for direct comparison against
Claude Computer Use, OpenAI CUA, Agent S, and UI-TARS.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "OSWorldRunResult",
    "OSWorldTask",
    "evaluate_postcondition",
    "load_osworld_tasks",
    "render_osworld_markdown",
    "run_osworld_suite",
]


@dataclass(frozen=True)
class OSWorldTask:
    task_id: str
    instruction: str
    category: str = "general"
    related_apps: tuple[str, ...] = ()
    evaluator: dict[str, Any] = field(default_factory=dict)
    max_steps: int = 30
    timeout_s: float = 180.0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OSWorldTask:
        task_id = str(raw.get("id") or raw.get("task_id") or "").strip()
        instruction = str(raw.get("instruction") or "").strip()
        if not task_id or not instruction:
            raise ValueError("OSWorld task requires non-empty 'id' and 'instruction'")
        apps = tuple(str(a).strip() for a in (raw.get("related_apps") or []) if str(a).strip())
        return cls(
            task_id=task_id,
            instruction=instruction,
            category=str(raw.get("category") or raw.get("snapshot") or "general"),
            related_apps=apps,
            evaluator=dict(raw.get("evaluator") or {}),
            max_steps=max(1, int(raw.get("max_steps") or 30)),
            timeout_s=max(5.0, float(raw.get("timeout_s") or 180.0)),
        )


@dataclass
class OSWorldRunResult:
    task_id: str
    category: str
    passed: bool
    wall_s: float
    steps: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    evaluator_detail: str
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "category": self.category,
            "passed": self.passed,
            "wall_s": round(self.wall_s, 3),
            "steps": self.steps,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "evaluator_detail": self.evaluator_detail,
            "error": self.error,
        }


def load_osworld_tasks(path: str | Path) -> list[OSWorldTask]:
    """Load OSWorld tasks from a JSON array, JSON object, JSONL file, or directory."""
    source = Path(path)
    raw_items: list[dict[str, Any]] = []
    if source.is_dir():
        for file in sorted(source.glob("*.json")):
            data = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                raw_items.extend(x for x in data if isinstance(x, dict))
            elif isinstance(data, dict):
                raw_items.append(data)
    elif source.suffix.lower() == ".jsonl":
        for line in source.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                raw_items.append(json.loads(line))
    else:
        data = json.loads(source.read_text(encoding="utf-8"))
        if isinstance(data, list):
            raw_items.extend(x for x in data if isinstance(x, dict))
        elif isinstance(data, dict):
            raw_items.append(data)
    return [OSWorldTask.from_dict(item) for item in raw_items]


def evaluate_postcondition(evaluator: dict[str, Any], *, workdir: Path) -> tuple[bool, str]:
    """Deterministically verify external postconditions without trusting prose."""
    kind = str(evaluator.get("func") or evaluator.get("type") or "").strip().lower()
    if not kind:
        return False, "missing evaluator func/type"

    if kind == "file_exists":
        target = Path(str(evaluator.get("path") or ""))
        if not target.is_absolute():
            target = workdir / target
        ok = target.is_file()
        return ok, f"file_exists({target.name})={ok}"

    if kind == "file_contains":
        target = Path(str(evaluator.get("path") or ""))
        if not target.is_absolute():
            target = workdir / target
        needle = str(evaluator.get("expected") or "")
        if not target.is_file():
            return False, f"file_contains: missing {target.name}"
        content = target.read_text(encoding="utf-8", errors="replace")
        ok = needle in content
        return ok, f"file_contains({target.name}, {needle!r})={ok}"

    if kind == "json_match":
        target = Path(str(evaluator.get("path") or ""))
        if not target.is_absolute():
            target = workdir / target
        if not target.is_file():
            return False, f"json_match: missing {target.name}"
        try:
            actual = json.loads(target.read_text(encoding="utf-8"))
        except ValueError as err:
            return False, f"json_match: invalid json ({err})"
        expected = evaluator.get("expected")
        if isinstance(expected, dict) and isinstance(actual, dict):
            missing = {k: v for k, v in expected.items() if actual.get(k) != v}
            ok = not missing
            return ok, "json_match=ok" if ok else f"json_match mismatch: {missing}"
        ok = actual == expected
        return ok, f"json_match={ok}"

    if kind == "command_exit":
        argv = evaluator.get("argv")
        if not isinstance(argv, list) or not argv:
            return False, "command_exit requires non-empty argv list"
        expected_code = int(evaluator.get("expected_code", 0))
        completed = subprocess.run(
            [str(a) for a in argv],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=float(evaluator.get("timeout_s", 15.0)),
            check=False,
        )
        ok = completed.returncode == expected_code
        if ok and evaluator.get("stdout_contains"):
            needle = str(evaluator["stdout_contains"])
            ok = needle in completed.stdout
            return ok, f"command_exit({completed.returncode}, contains={needle!r})={ok}"
        return ok, f"command_exit={completed.returncode} (expected {expected_code})"

    return False, f"unsupported evaluator kind: {kind}"


RunnerFn = Callable[[OSWorldTask, Path], Awaitable[dict[str, Any]]]


async def run_osworld_suite(
    tasks: list[OSWorldTask],
    runner: RunnerFn,
    *,
    workdir: str | Path,
    harness_name: str = "maki",
) -> dict[str, Any]:
    """Execute a list of OSWorld tasks and produce a scored report."""
    root = Path(workdir)
    root.mkdir(parents=True, exist_ok=True)
    results: list[OSWorldRunResult] = []

    for task in tasks:
        task_dir = root / task.task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        error_msg = ""
        meta: dict[str, Any] = {}
        try:
            meta = await asyncio.wait_for(runner(task, task_dir), timeout=task.timeout_s)
        except TimeoutError:
            error_msg = f"timed out after {task.timeout_s:.1f}s"
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
        wall_s = time.monotonic() - started
        passed, detail = evaluate_postcondition(task.evaluator, workdir=task_dir)
        if error_msg:
            passed = False
        results.append(
            OSWorldRunResult(
                task_id=task.task_id,
                category=task.category,
                passed=passed,
                wall_s=wall_s,
                steps=int(meta.get("steps") or 0),
                input_tokens=int(meta.get("input_tokens") or 0),
                output_tokens=int(meta.get("output_tokens") or 0),
                cost_usd=float(meta.get("cost_usd") or 0.0),
                evaluator_detail=detail,
                error=error_msg,
            )
        )

    total = len(results)
    passed_count = sum(1 for r in results if r.passed)
    pass_rate = round(passed_count / total, 4) if total else 0.0
    median_wall = round(statistics.median(r.wall_s for r in results), 3) if results else 0.0
    total_tokens = sum(r.input_tokens + r.output_tokens for r in results)
    total_cost = round(sum(r.cost_usd for r in results), 6)
    avg_steps = round(sum(r.steps for r in results) / total, 2) if total else 0.0

    by_category: dict[str, dict[str, Any]] = {}
    for r in results:
        bucket = by_category.setdefault(r.category, {"passed": 0, "total": 0})
        bucket["total"] += 1
        if r.passed:
            bucket["passed"] += 1
    for bucket in by_category.values():
        bucket["pass_rate"] = round(bucket["passed"] / bucket["total"], 4)

    return {
        "benchmark": "osworld-adapter",
        "harness": harness_name,
        "total": total,
        "passed": passed_count,
        "pass_rate": pass_rate,
        "median_wall_s": median_wall,
        "avg_steps": avg_steps,
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "by_category": by_category,
        "tasks": [r.to_dict() for r in results],
    }


def render_osworld_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# OSWorld Adapter Report ({report['harness']})",
        "",
        f"- **Pass rate:** {report['passed']}/{report['total']} ({report['pass_rate'] * 100:.1f}%)",
        f"- **Median wall time:** {report['median_wall_s']:.2f}s",
        f"- **Average steps:** {report['avg_steps']:.2f}",
        f"- **Total tokens:** {report['total_tokens']:,}",
        f"- **Total cost:** ${report['total_cost_usd']:.4f}",
        "",
        "| Task | Category | Pass | Steps | Wall (s) | Tokens | Evidence |",
        "| --- | --- | :---: | ---: | ---: | ---: | --- |",
    ]
    for item in report["tasks"]:
        mark = "PASS" if item["passed"] else "FAIL"
        detail = item["error"] or item["evaluator_detail"]
        lines.append(
            f"| `{item['task_id']}` | {item['category']} | {mark} | {item['steps']} | "
            f"{item['wall_s']:.2f} | {item['total_tokens']:,} | {detail} |"
        )
    return "\n".join(lines) + "\n"
