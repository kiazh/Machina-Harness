"""SWE-bench Lite / Verified evaluation adapter for Machina.

Loads standard SWE-bench JSONL instances (``instance_id``, ``repo``,
``base_commit``, ``problem_statement``, ``test_patch``, ``FAIL_TO_PASS``,
``PASS_TO_PASS``), isolates every instance in a clean ``git worktree`` at
``base_commit``, invokes a Machina solver seam, captures the resulting
unified diff, applies ``test_patch`` in a clean copy, and runs the declared
verification command.

Outputs both SWE-bench-compatible ``predictions.jsonl`` and a scored summary
JSON report (resolved rate, median wall time, token count, cost per resolved
instance) so Machina can be compared apples-to-apples against Claude Code,
Codex CLI, and OpenCode.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "SWEBenchInstance",
    "SWEBenchResult",
    "load_swebench_instances",
    "run_swebench_suite",
    "solve_best_of_n",
    "write_predictions_jsonl",
]


@dataclass(frozen=True)
class SWEBenchInstance:
    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    test_patch: str = ""
    fail_to_pass: tuple[str, ...] = ()
    pass_to_pass: tuple[str, ...] = ()
    test_cmd: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SWEBenchInstance:
        instance_id = str(raw.get("instance_id") or "").strip()
        base_commit = str(raw.get("base_commit") or "").strip()
        problem = str(raw.get("problem_statement") or "").strip()
        if not instance_id or not base_commit or not problem:
            raise ValueError(
                "SWE-bench instance requires 'instance_id', 'base_commit', and 'problem_statement'"
            )

        def _parse_list(value: Any) -> tuple[str, ...]:
            if isinstance(value, str) and value.strip():
                try:
                    parsed = json.loads(value)
                    if isinstance(parsed, list):
                        return tuple(str(x) for x in parsed)
                except ValueError:
                    return (value.strip(),)
            if isinstance(value, list):
                return tuple(str(x) for x in value)
            return ()

        return cls(
            instance_id=instance_id,
            repo=str(raw.get("repo") or ""),
            base_commit=base_commit,
            problem_statement=problem,
            test_patch=str(raw.get("test_patch") or ""),
            fail_to_pass=_parse_list(raw.get("FAIL_TO_PASS")),
            pass_to_pass=_parse_list(raw.get("PASS_TO_PASS")),
            test_cmd=_parse_list(raw.get("test_cmd")),
        )


@dataclass
class SWEBenchResult:
    instance_id: str
    resolved: bool
    model_patch: str
    wall_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    test_exit_code: int
    error: str = ""

    def to_prediction(self, model_name_or_path: str) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "model_name_or_path": model_name_or_path,
            "model_patch": self.model_patch,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "resolved": self.resolved,
            "patch_bytes": len(self.model_patch.encode("utf-8")),
            "wall_s": round(self.wall_s, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "test_exit_code": self.test_exit_code,
            "error": self.error,
        }


def load_swebench_instances(path: str | Path) -> list[SWEBenchInstance]:
    source = Path(path)
    items: list[SWEBenchInstance] = []
    if source.suffix.lower() == ".jsonl":
        for line in source.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                items.append(SWEBenchInstance.from_dict(json.loads(line)))
    else:
        data = json.loads(source.read_text(encoding="utf-8"))
        if isinstance(data, list):
            items.extend(SWEBenchInstance.from_dict(x) for x in data)
        elif isinstance(data, dict):
            items.append(SWEBenchInstance.from_dict(data))
    return items


def _git(repo_dir: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )


def _capture_diff(worktree: Path) -> str:
    res = _git(worktree, "diff", "--no-ext-diff", "HEAD")
    return res.stdout if res.returncode == 0 else ""


def _verify_worktree(worktree: Path, instance: SWEBenchInstance) -> tuple[bool, int, str]:
    if instance.test_patch.strip():
        applied = _git(
            worktree, "apply", "--whitespace=nowarn", "-", input_text=instance.test_patch
        )
        if applied.returncode != 0:
            return False, applied.returncode, f"test_patch failed: {applied.stderr.strip()[:200]}"
    if instance.test_cmd:
        cmd = list(instance.test_cmd)
    else:
        targets = [*instance.fail_to_pass, *instance.pass_to_pass]
        cmd = [sys.executable, "-m", "pytest", "-q", *targets]
    completed = subprocess.run(
        cmd,
        cwd=str(worktree),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    ok = completed.returncode == 0
    err = "" if ok else (completed.stdout + "\n" + completed.stderr).strip()[-300:]
    return ok, completed.returncode, err


SolverFn = Callable[[SWEBenchInstance, Path], Awaitable[dict[str, Any]]]


async def run_swebench_suite(
    instances: list[SWEBenchInstance],
    repo_root: str | Path,
    solver: SolverFn,
    *,
    worktrees_root: str | Path,
    model_name: str = "machina",
    timeout_s: float = 300.0,
) -> dict[str, Any]:
    """Run SWE-bench instances in isolated git worktrees and score real test outcomes."""
    repo = Path(repo_root).resolve()
    wt_root = Path(worktrees_root).resolve()
    wt_root.mkdir(parents=True, exist_ok=True)
    results: list[SWEBenchResult] = []

    for instance in instances:
        safe_id = instance.instance_id.replace("/", "__").replace(" ", "_")
        wt_dir = wt_root / safe_id
        if wt_dir.exists():
            _git(repo, "worktree", "remove", "--force", str(wt_dir))
            shutil.rmtree(wt_dir, ignore_errors=True)
        added = _git(repo, "worktree", "add", "--detach", str(wt_dir), instance.base_commit)
        if added.returncode != 0:
            results.append(
                SWEBenchResult(
                    instance_id=instance.instance_id,
                    resolved=False,
                    model_patch="",
                    wall_s=0.0,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    test_exit_code=-1,
                    error=f"worktree add failed: {added.stderr.strip()[:200]}",
                )
            )
            continue

        started = time.monotonic()
        meta: dict[str, Any] = {}
        error = ""
        try:
            meta = await asyncio.wait_for(solver(instance, wt_dir), timeout=timeout_s)
        except TimeoutError:
            error = f"solver timed out after {timeout_s:.1f}s"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        wall_s = time.monotonic() - started

        patch = _capture_diff(wt_dir)
        resolved = False
        exit_code = -1
        if not error:
            resolved, exit_code, verify_err = _verify_worktree(wt_dir, instance)
            if verify_err:
                error = verify_err

        _git(repo, "worktree", "remove", "--force", str(wt_dir))
        shutil.rmtree(wt_dir, ignore_errors=True)

        results.append(
            SWEBenchResult(
                instance_id=instance.instance_id,
                resolved=resolved,
                model_patch=patch,
                wall_s=wall_s,
                input_tokens=int(meta.get("input_tokens") or 0),
                output_tokens=int(meta.get("output_tokens") or 0),
                cost_usd=float(meta.get("cost_usd") or 0.0),
                test_exit_code=exit_code,
                error=error,
            )
        )

    total = len(results)
    resolved_count = sum(1 for r in results if r.resolved)
    total_tokens = sum(r.input_tokens + r.output_tokens for r in results)
    total_cost = round(sum(r.cost_usd for r in results), 6)
    return {
        "benchmark": "swebench-adapter",
        "model": model_name,
        "total": total,
        "resolved": resolved_count,
        "resolved_rate": round(resolved_count / total, 4) if total else 0.0,
        "median_wall_s": round(statistics.median(r.wall_s for r in results), 3) if results else 0.0,
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "cost_per_resolved_usd": round(total_cost / resolved_count, 6) if resolved_count else None,
        "predictions": [r.to_prediction(model_name) for r in results],
        "instances": [r.to_dict() for r in results],
    }


def write_predictions_jsonl(report: dict[str, Any], out_path: str | Path) -> Path:
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, ensure_ascii=False) for row in report.get("predictions", [])]
    dest.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return dest


async def solve_best_of_n(
    instance: SWEBenchInstance,
    repo_root: str | Path,
    candidate_solver: Callable[[SWEBenchInstance, Path, int, str], Awaitable[dict[str, Any]]],
    *,
    worktrees_root: str | Path,
    attempts: int = 3,
    timeout_s: float = 180.0,
) -> dict[str, Any]:
    """Verifier-guided test-time scaling (Best-of-N with execution feedback).

    Runs up to ``attempts`` isolated git-worktree trajectories, passing the
    real test failure tail from attempt ``k`` as grounded execution feedback
    into attempt ``k + 1``, and stops as soon as a clean, verified patch passes
    the instance's test suite.
    """
    repo = Path(repo_root).resolve()
    wt_root = Path(worktrees_root).resolve()
    wt_root.mkdir(parents=True, exist_ok=True)
    safe_id = instance.instance_id.replace("/", "__").replace(" ", "_")
    prior_feedback = ""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    history: list[dict[str, Any]] = []

    for attempt in range(1, max(1, attempts) + 1):
        wt_dir = wt_root / f"{safe_id}-try-{attempt}"
        if wt_dir.exists():
            _git(repo, "worktree", "remove", "--force", str(wt_dir))
            shutil.rmtree(wt_dir, ignore_errors=True)
        added = _git(repo, "worktree", "add", "--detach", str(wt_dir), instance.base_commit)
        if added.returncode != 0:
            history.append({"attempt": attempt, "resolved": False, "error": added.stderr.strip()})
            continue

        started = time.monotonic()
        meta: dict[str, Any] = {}
        error = ""
        try:
            meta = await asyncio.wait_for(
                candidate_solver(instance, wt_dir, attempt, prior_feedback),
                timeout=timeout_s,
            )
        except TimeoutError:
            error = f"attempt {attempt} timed out after {timeout_s:.1f}s"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        wall_s = round(time.monotonic() - started, 3)

        total_in += int(meta.get("input_tokens") or 0)
        total_out += int(meta.get("output_tokens") or 0)
        total_cost += float(meta.get("cost_usd") or 0.0)

        patch = _capture_diff(wt_dir)
        resolved = False
        exit_code = -1
        if not error:
            resolved, exit_code, verify_err = _verify_worktree(wt_dir, instance)
            if verify_err:
                error = verify_err
                prior_feedback = verify_err

        _git(repo, "worktree", "remove", "--force", str(wt_dir))
        shutil.rmtree(wt_dir, ignore_errors=True)

        history.append(
            {
                "attempt": attempt,
                "resolved": resolved,
                "wall_s": wall_s,
                "exit_code": exit_code,
                "patch_bytes": len(patch.encode("utf-8")),
                "error": error,
            }
        )
        if resolved:
            return {
                "instance_id": instance.instance_id,
                "resolved": True,
                "winning_attempt": attempt,
                "attempts": len(history),
                "model_patch": patch,
                "input_tokens": total_in,
                "output_tokens": total_out,
                "cost_usd": round(total_cost, 6),
                "history": history,
            }

    return {
        "instance_id": instance.instance_id,
        "resolved": False,
        "winning_attempt": None,
        "attempts": len(history),
        "model_patch": "",
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cost_usd": round(total_cost, 6),
        "history": history,
    }
