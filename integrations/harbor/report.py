"""Print comparable per-trial measurements from completed Harbor jobs."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path


def _duration(record: dict) -> float | None:
    start, end = record.get("started_at"), record.get("finished_at")
    if start and end:
        return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 3)
    return None


def _observed_routes(path: Path) -> list[str]:
    if not path.is_file():
        return []
    routes = set()
    with path.open(encoding="utf-8") as log:
        for line in log:
            _, marker, data = line.partition("[AUDIT] ")
            if not marker or "llm_" not in data:
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                continue
            if event.get("event") in {"llm_call_complete", "llm_stream_complete"}:
                provider, model = event.get("provider"), event.get("model")
                if provider and model:
                    routes.add(f"{provider}/{model}")
    return sorted(routes)


def summarize_trial(path: Path) -> dict:
    trial = json.loads(path.read_text(encoding="utf-8"))
    result = trial.get("agent_result") or {}
    usage_path = path.parent / "agent" / "machina-usage.json"
    usage = {}
    if usage_path.is_file():
        usage = json.loads(usage_path.read_text(encoding="utf-8")).get("session") or {}
    agent_seconds = _duration(trial.get("agent_execution") or {})
    verifier_seconds = _duration(trial.get("verifier") or {})
    return {
        "trial": str(path.parent),
        "task": trial["task_name"],
        "model": (trial.get("config", {}).get("agent") or {}).get("model_name"),
        "reward": ((trial.get("verifier_result") or {}).get("rewards") or {}).get("reward"),
        "exception": (trial.get("exception_info") or {}).get("exception_type"),
        "wall_seconds": _duration(trial),
        "agent_seconds": agent_seconds,
        "verifier_seconds": verifier_seconds,
        "agent_and_verifier_seconds": (
            round(agent_seconds + verifier_seconds, 3)
            if agent_seconds is not None and verifier_seconds is not None
            else None
        ),
        "input_tokens": usage.get("knownPromptTokens", result.get("n_input_tokens")),
        "cache_read_tokens": usage.get("cacheReadTokens", result.get("n_cache_tokens")),
        "output_tokens": usage.get("knownCompletionTokens", result.get("n_output_tokens")),
        "reported_cost_usd": usage.get("knownCostUsd", result.get("cost_usd")),
        "calls_without_exact_usage": usage.get("unknownCalls"),
        "calls_without_known_cost": usage.get("unknownCostCalls"),
        "observed_routes": _observed_routes(path.parent / "agent" / "machina.txt"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jobs", type=Path, nargs="+")
    args = parser.parse_args()
    trials = [
        summarize_trial(path) for job in args.jobs for path in sorted(job.glob("*/result.json"))
    ]
    print(json.dumps(trials, indent=2))


if __name__ == "__main__":
    main()
