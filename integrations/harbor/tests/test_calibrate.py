import json

import pytest

from integrations.harbor.calibrate import SETTING, assess


def _job(root, name, task, target, *, tokens, reward=1, model="deepseek-v4.1"):
    job = root / name
    trial = job / "trial"
    trial.mkdir(parents=True)
    timing = {
        "started_at": "2026-12-04T00:00:00Z",
        "finished_at": "2026-12-04T00:01:00Z",
    }
    (job / "result.json").write_text(
        json.dumps(
            {
                "finished_at": timing["finished_at"],
                "stats": {"n_completed_trials": 1},
            }
        )
    )
    (trial / "result.json").write_text(
        json.dumps(
            {
                "task_name": task,
                "task_checksum": f"checksum-{task}",
                "config": {
                    "agent": {"model_name": model, "env": {SETTING: str(target)}},
                    "environment": {"type": "runta"},
                },
                "verifier_result": {"rewards": {"reward": reward}},
                "agent_result": {"n_input_tokens": tokens, "cost_usd": tokens / 1000},
                "agent_execution": timing,
                "verifier": timing,
            }
        )
    )
    return [job]


def test_calibration_recommends_only_a_policy_that_transfers(tmp_path):
    training = (
        _job(tmp_path, "training-before", "training", 0, tokens=200),
        _job(tmp_path, "training-after", "training", 48_000, tokens=100),
    )
    holdout_baseline = _job(tmp_path, "holdout-before", "holdout", 0, tokens=300)
    holdout_pass = _job(tmp_path, "holdout-pass", "holdout", 48_000, tokens=150)
    holdout_fail = _job(tmp_path, "holdout-fail", "holdout", 48_000, tokens=100, reward=0)
    assert assess(48_000, training, (holdout_baseline, holdout_pass))["proposed_defaults"] == {
        "request_working_set_tokens": 48_000
    }
    assert not assess(48_000, training, (holdout_baseline, holdout_fail))["proposed_defaults"]
    with pytest.raises(ValueError, match="disjoint"):
        assess(48_000, training, training)
    mismatched = _job(tmp_path, "wrong-model", "holdout", 48_000, tokens=150, model="other")
    with pytest.raises(ValueError, match="mismatched"):
        assess(48_000, training, (holdout_baseline, mismatched))
