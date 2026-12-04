"""Propose a reviewed Harness default from benchmark and holdout results."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

from integrations.harbor.report import summarize_trial

SETTING = "MACHINA_REQUEST_WORKING_SET_TOKENS"
SCORED_EXCEPTIONS = {None, "AgentTimeoutError", "NonZeroAgentExitCodeError"}


def _load(jobs: list[Path], target: int) -> dict[str, list[tuple[dict, dict]]]:
    by_task = defaultdict(list)
    seen = set()
    for job in jobs:
        paths = sorted(job.glob("*/result.json"))
        job_result = json.loads((job / "result.json").read_text(encoding="utf-8"))
        stats = job_result.get("stats") or {}
        if not job_result.get("finished_at") or stats.get("n_completed_trials") != len(paths):
            raise ValueError(f"{job.name} must contain all completed trial results")
        for path in paths:
            resolved = path.resolve()
            if resolved in seen:
                raise ValueError(f"{path.parent.name} was supplied more than once")
            seen.add(resolved)
            raw = json.loads(path.read_text(encoding="utf-8"))
            metrics = summarize_trial(path)
            env = dict(raw["config"]["agent"].get("env") or {})
            if int(env.pop(SETTING, 0)) != target:
                raise ValueError(f"{path.parent.name} ran with a different working-set target")
            if metrics["exception"] not in SCORED_EXCEPTIONS or metrics["reward"] not in (0, 1):
                raise ValueError(f"{path.parent.name} has no scored outcome; rerun the trial")
            for key in ("input_tokens", "reported_cost_usd", "agent_and_verifier_seconds"):
                value = metrics[key]
                if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError(f"{path.parent.name} is missing {key}")
            if metrics["input_tokens"] == 0:
                raise ValueError(f"{path.parent.name} recorded no model input")
            if not raw.get("task_checksum") or not metrics["model"]:
                raise ValueError(f"{path.parent.name} is missing benchmark provenance")
            expected_routes = {metrics["model"]}
            kwargs = raw["config"]["agent"].get("kwargs") or {}
            if kwargs.get("api_base") or kwargs.get("base_url"):
                expected_routes = {"custom/" + metrics["model"].split("/", 1)[-1]}
            if set(metrics["observed_routes"]) != expected_routes:
                raise ValueError(f"{path.parent.name} did not verify one matching model route")
            if metrics["calls_without_known_cost"] != 0:
                raise ValueError(f"{path.parent.name} has incomplete model cost accounting")
            signature = {
                "task_checksum": raw["task_checksum"],
                "source": raw.get("source"),
                "agent": {**raw["config"]["agent"], "env": env},
                "environment": raw["config"]["environment"],
                "timeout_multiplier": raw["config"].get("timeout_multiplier"),
                "agent_timeout_multiplier": raw["config"].get("agent_timeout_multiplier"),
                "verifier_timeout_multiplier": raw["config"].get("verifier_timeout_multiplier"),
            }
            by_task[metrics["task"]].append((signature, metrics))
    return by_task


def _compare(baseline: dict, candidate: dict) -> dict:
    if not baseline or baseline.keys() != candidate.keys():
        raise ValueError("Each comparison needs the same completed tasks in both arms")
    keys = ("reward", "input_tokens", "reported_cost_usd", "agent_and_verifier_seconds")
    tasks = {}
    for name in sorted(baseline):
        before, after = baseline[name], candidate[name]
        if len(before) != len(after):
            raise ValueError(f"{name} needs the same attempt count in both arms")
        signature = before[0][0]
        if any(run_signature != signature for run_signature, _ in before + after):
            raise ValueError(f"{name} has mismatched task, model, agent, or runtime settings")
        tasks[name] = {
            "attempts_per_arm": len(before),
            "baseline": {key: mean(m[key] for _, m in before) for key in keys},
            "candidate": {key: mean(m[key] for _, m in after) for key in keys},
        }
    reductions = sum(
        m["working_set_reductions"] or 0 for attempts in candidate.values() for _, m in attempts
    )
    accepted = all(t["candidate"]["reward"] >= t["baseline"]["reward"] for t in tasks.values())
    accepted &= all(t["candidate"]["reward"] > 0 for t in tasks.values())
    for key in keys[1:]:
        before = sum(t["baseline"][key] for t in tasks.values())
        after = sum(t["candidate"][key] for t in tasks.values())
        accepted &= after < before if key == "input_tokens" else after <= before
    return {
        "accepted": accepted and reductions > 0,
        "candidate_reductions": reductions,
        "tasks": tasks,
    }


def assess(
    target: int, training: tuple[list[Path], list[Path]], heldout: tuple[list[Path], list[Path]]
) -> dict:
    if not 0 < target <= 1_000_000:
        raise ValueError("Candidate working-set target must be between 1 and 1000000")
    training_result = _compare(_load(training[0], 0), _load(training[1], target))
    heldout_baseline = _load(heldout[0], 0)
    if training_result["tasks"].keys() & heldout_baseline.keys():
        raise ValueError("Training and holdout tasks must be disjoint")
    heldout_result = _compare(heldout_baseline, _load(heldout[1], target))
    return {
        "proposed_defaults": (
            {"request_working_set_tokens": target}
            if training_result["accepted"] and heldout_result["accepted"]
            else {}
        ),
        "training": training_result,
        "heldout": heldout_result,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, type=int)
    for split in ("training", "heldout"):
        for arm in ("baseline", "candidate"):
            parser.add_argument(f"--{split}-{arm}", nargs="+", required=True, type=Path)
    args = parser.parse_args()
    try:
        evidence = assess(
            args.target,
            (args.training_baseline, args.training_candidate),
            (args.heldout_baseline, args.heldout_candidate),
        )
    except (KeyError, OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
