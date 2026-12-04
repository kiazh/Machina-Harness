import json

import pytest

from integrations.harbor.calibrate import SETTING, assess


def _job(
    root, name, task, target, *, tokens, reward=1, model="opencode-go/deepseek-v4.1", trims=True
):
    job = root / name
    trial = job / "trial"
    trial.mkdir(parents=True)
    agent = trial / "agent"
    agent.mkdir()
    provider, slug = model.split("/")
    (agent / "machina.txt").write_text(
        "[AUDIT] "
        + json.dumps({"event": "llm_stream_complete", "provider": provider, "model": slug})
    )
    with (agent / "machina.txt").open("a") as log:
        log.write(
            "\n[AUDIT] "
            + json.dumps(
                {
                    "event": "request_projection_decision",
                    "request_tokens": target or 50_000,
                    "effective_budget_tokens": 1_000_000,
                    "passes": 5 if target and trims else 1,
                    "would_fit": True,
                }
            )
        )
    (agent / "machina-usage.json").write_text('{"session":{"unknownCostCalls":0}}')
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
                # An agent process can exit nonzero and still leave a scored artifact.
                "exception_info": {"exception_type": "NonZeroAgentExitCodeError"}
                if not reward
                else None,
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
    holdout_inactive = _job(
        tmp_path, "holdout-inactive", "holdout", 48_000, tokens=100, trims=False
    )
    short_before = _job(tmp_path, "short-before", "short", 0, tokens=1000)
    short_after = _job(tmp_path, "short-after", "short", 48_000, tokens=10, trims=False)
    costly_after = _job(tmp_path, "costly-after", "holdout", 48_000, tokens=350)
    assert assess(48_000, training, (holdout_baseline, holdout_pass))["proposed_defaults"] == {
        "request_working_set_tokens": 48_000
    }
    assert not assess(48_000, training, (holdout_baseline, holdout_fail))["proposed_defaults"]
    assert not assess(48_000, training, (holdout_baseline, holdout_inactive))["proposed_defaults"]
    assert not assess(
        48_000, training, (holdout_baseline + short_before, costly_after + short_after)
    )["proposed_defaults"]
    with pytest.raises(ValueError, match="disjoint"):
        assess(48_000, training, training)
    mismatched = _job(tmp_path, "wrong-model", "holdout", 48_000, tokens=150, model="custom/other")
    with pytest.raises(ValueError, match="mismatched"):
        assess(48_000, training, (holdout_baseline, mismatched))
    with (holdout_pass[0] / "trial/agent/machina.txt").open("a") as log:
        log.write(
            '\n[AUDIT] {"event":"llm_call_complete","provider":"opencode-go","model":"other"}'
        )
    with pytest.raises(ValueError, match="one matching model route"):
        assess(48_000, training, (holdout_baseline, holdout_pass))
