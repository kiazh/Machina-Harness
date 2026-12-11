"""Closed-loop harness optimization: proposers, runners, promotion, state."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from machina.core.harness_variant import HarnessVariant, baseline_variant
from tools.harness_optimize.loop import (
    CommandProposer,
    CommandRunner,
    GridProposer,
    HarnessLoopError,
    HarnessOptimizer,
    HarnessSuite,
    HarnessTask,
    MechanismProposal,
    OptimizationConfig,
    ProposerError,
    TrialResult,
    command_from_text,
    load_suite,
    save_suite,
)
from tools.harness_optimize.search import PromotionConfig


def _suite(*, test_task: bool = True) -> HarnessSuite:
    tasks = [
        HarnessTask("dev-a", "Write output/a.txt", "dev", verify=("test -s output/a.txt",)),
        HarnessTask("dev-b", "Write output/b.txt", "dev", verify=("test -s output/b.txt",)),
    ]
    if test_task:
        tasks.append(HarnessTask("heldout", "Write output/hidden.txt", "test"))
    return HarnessSuite("fixture", tuple(tasks), model="test/model")


class ScriptedRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def run(self, task, variant, trial, workspace):
        self.calls.append((task.task_id, variant.variant_id, trial))
        improved = variant.value("force_edit_turns") == 5
        if improved:
            return TrialResult(1.0, True, tokens=100)
        return TrialResult(0.5, False, tokens=60)


class ScriptedProposer:
    def __init__(self, proposals: list[MechanismProposal | None]) -> None:
        self.proposals = list(proposals)
        self.observations: list[dict] = []

    def propose(self, observation):
        self.observations.append(observation)
        return self.proposals.pop(0) if self.proposals else None


def _optimizer(
    tmp_path: Path,
    proposer,
    runner,
    *,
    candidates: int = 1,
    test: bool = True,
    baseline: HarnessVariant | None = None,
):
    config = OptimizationConfig(
        trials=3,
        max_candidates=candidates,
        max_consecutive_rejections=2,
        evaluation_trials=3,
        promotion=PromotionConfig(min_delta=0.02),
    )
    return HarnessOptimizer(
        _suite(test_task=test),
        tmp_path / "out",
        proposer=proposer,
        runner=runner,
        config=config,
        suite_path=tmp_path / "suite.json",
        baseline=baseline,
    )


def test_suite_validation_and_round_trip(tmp_path: Path) -> None:
    suite = _suite()
    path = save_suite(suite, tmp_path / "suite.json")
    loaded = load_suite(path)
    assert loaded.digest() == suite.digest()
    assert loaded.dev_tasks and loaded.test_tasks

    with pytest.raises(ValueError):
        HarnessSuite("bad", (HarnessTask("x", "p", split="nope"),))
    with pytest.raises(ValueError):
        HarnessSuite("bad", (HarnessTask("x", "p", split="test"),))
    with pytest.raises(ValueError):
        HarnessSuite(
            "bad",
            (HarnessTask("x", "p"), HarnessTask("x", "p")),
        )
    with pytest.raises(ValueError):
        HarnessSuite("bad", (HarnessTask("x", "p"),), runner="not-a-list")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(HarnessLoopError):
        load_suite(bad)


def test_grid_proposer_changes_one_mechanism_and_skips_tried() -> None:
    proposal = GridProposer().propose(
        {"champion": {"variant": baseline_variant().to_dict()}, "history": []}
    )
    assert proposal is not None
    assert proposal.mechanism == "deliverable_gate"
    assert proposal.value is False
    second = GridProposer().propose(
        {
            "champion": {"variant": baseline_variant().to_dict()},
            "history": [{"mechanism": "deliverable_gate", "value": False}],
        }
    )
    assert second is not None
    assert (second.mechanism, second.value) != ("deliverable_gate", False)


def test_grid_skips_a_tried_pair_even_when_history_is_truncated() -> None:
    proposal = GridProposer().propose(
        {
            "champion": {"variant": baseline_variant().to_dict()},
            "history": [],
            "tried": [{"mechanism": "deliverable_gate", "value": False}],
        }
    )
    assert proposal is not None
    assert (proposal.mechanism, proposal.value) != ("deliverable_gate", False)


def test_loop_promotes_improving_candidate_and_evaluates_held_out(tmp_path: Path) -> None:
    runner = ScriptedRunner()
    proposer = ScriptedProposer([MechanismProposal("force_edit_turns", 5, "force an edit")])
    optimizer = _optimizer(tmp_path, proposer, runner)
    summary = optimizer.run()
    assert summary["champion_id"] != "baseline"
    assert summary["frontier"][0] == "baseline"
    assert summary["frontier"][-1] == summary["champion_id"]
    assert summary["candidates"][0]["decision"] == "promoted"
    assert optimizer.ledger.champion is not None
    observations = json.dumps(proposer.observations)
    assert "heldout" not in observations
    assert "Write output/hidden.txt" not in observations
    assert proposer.observations[0]["champion"]["candidate_id"] == "baseline"
    assert "deliverable_gate" in proposer.observations[0]["untried_mechanisms"]

    test_report = optimizer.evaluate_test()
    assert test_report is not None
    variants = test_report["variants"]
    assert set(variants) == {"baseline", summary["champion_id"]}
    assert variants[summary["champion_id"]]["all_pass"] is True
    # Held-out trials never enter the promotion ledger.
    assert all(not trial.used_held_out for trial in optimizer.ledger.champion.trials)
    assert (tmp_path / "out" / "state.json").is_file()
    assert (tmp_path / "out" / "report.md").is_file()
    assert (tmp_path / "out" / "trials.jsonl").is_file()
    assert (tmp_path / "out" / "variants" / "baseline.json").is_file()


def test_loop_can_start_from_a_non_default_baseline(tmp_path: Path) -> None:
    class GateRunner:
        def run(self, task, variant, trial, workspace):
            if variant.value("deliverable_gate"):
                return TrialResult(1.0, True)
            return TrialResult(0.0, False)

    baseline = HarnessVariant("baseline", mechanisms={"deliverable_gate": False})
    proposer = ScriptedProposer([MechanismProposal("deliverable_gate", True)])
    optimizer = _optimizer(tmp_path, proposer, GateRunner(), baseline=baseline)
    summary = optimizer.run()
    assert summary["champion_id"] != "baseline"
    assert summary["candidates"][0]["decision"] == "promoted"
    assert summary["candidates"][0]["mechanism"] == "deliverable_gate"


def test_loop_rejects_candidate_below_min_delta(tmp_path: Path) -> None:
    class SlightRunner:
        def run(self, task, variant, trial, workspace):
            if variant.variant_id == "baseline":
                return TrialResult(0.50, False)
            return TrialResult(0.51, False)

    proposer = ScriptedProposer([MechanismProposal("force_edit_turns", 5)])
    optimizer = _optimizer(tmp_path, proposer, SlightRunner())
    summary = optimizer.run()
    assert summary["champion_id"] == "baseline"
    assert summary["candidates"][0]["decision"] == "rejected"
    assert summary["candidates"][0]["reason"] == "below_min_delta"


def test_loop_stops_on_invalid_proposal(tmp_path: Path) -> None:
    proposer = ScriptedProposer([MechanismProposal("max_turns", 999)])
    optimizer = _optimizer(tmp_path, proposer, ScriptedRunner())
    summary = optimizer.run()
    assert summary["stop_reason"] == "proposer_error"
    assert "max_turns" in summary["error"]
    assert summary["champion_id"] == "baseline"


def test_resume_preserves_frontier_and_history(tmp_path: Path) -> None:
    proposer = ScriptedProposer([MechanismProposal("force_edit_turns", 5)])
    first = _optimizer(tmp_path, proposer, ScriptedRunner())
    summary = first.run()
    resumed = _optimizer(tmp_path, None, ScriptedRunner())
    assert resumed.ledger.champion is not None
    assert resumed.ledger.champion.candidate_id == summary["champion_id"]
    assert len(resumed.history) == 1


def test_command_runner_scores_verifiers_and_reads_variant(tmp_path: Path) -> None:
    script = tmp_path / "runner.py"
    script.write_text(
        "import json, os, pathlib\n"
        "pathlib.Path('out.txt').write_text(os.environ['MACHINA_HARNESS_TASK_ID'])\n"
        "pathlib.Path('variant.json').write_text(os.environ['MACHINA_HARNESS_VARIANT'])\n"
        "print('Tokens: 1,234')\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = CommandRunner([sys.executable, str(script)], model="test/model")
    task = HarnessTask("task-1", "do the thing", verify=("test -s out.txt",))
    result = runner.run(task, HarnessVariant("v1"), 2, workspace)
    assert result.passed is True
    assert result.score == 1.0
    assert result.tokens == 1234
    assert (workspace / "out.txt").read_text(encoding="utf-8") == "task-1"
    payload = json.loads((workspace / "variant.json").read_text(encoding="utf-8"))
    assert payload["variant_id"] == "v1"


def test_command_runner_reports_timeout_and_exit(tmp_path: Path) -> None:
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    timed = CommandRunner([sys.executable, str(slow)]).run(
        HarnessTask("t", "p", timeout=1), HarnessVariant("v1"), 1, workspace
    )
    assert timed.failure_class == "timeout"
    assert timed.score == 0.0

    failed = tmp_path / "failed.py"
    failed.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    result = CommandRunner([sys.executable, str(failed)]).run(
        HarnessTask("t", "p"), HarnessVariant("v1"), 1, workspace
    )
    assert result.failure_class == "runner_exit"
    assert result.passed is False


def test_command_proposer_parses_opencode_jsonl(tmp_path: Path) -> None:
    script = tmp_path / "proposer.py"
    script.write_text(
        "import json\n"
        "print(json.dumps({'type': 'text', 'part': {'type': 'text', "
        "'text': json.dumps({'mechanism': 'wrap_up_turns', 'value': 5, "
        "'rationale': 'reserve less'})}}))\n",
        encoding="utf-8",
    )
    proposer = CommandProposer([sys.executable, str(script)])
    proposal = proposer.propose({"champion": {}})
    assert proposal is not None
    assert proposal.mechanism == "wrap_up_turns"
    assert proposal.value == 5


def test_command_proposer_rejects_non_json(tmp_path: Path) -> None:
    script = tmp_path / "bad.py"
    script.write_text("print('no proposal here')\n", encoding="utf-8")
    proposer = CommandProposer([sys.executable, str(script)], attempts=1)
    with pytest.raises(ProposerError):
        proposer.propose({"champion": {}})


def test_command_from_text() -> None:
    assert command_from_text("opencode run --model {model}") == (
        "opencode",
        "run",
        "--model",
        "{model}",
    )
