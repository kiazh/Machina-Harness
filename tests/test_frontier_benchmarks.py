"""End-to-end tests for frontier benchmark adapters, Paint fidelity verifier, and computer.py hardening."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from machina.bench.swebench_adapter import (
    load_swebench_instances,
    run_swebench_suite,
    write_predictions_jsonl,
)
from maki.bench.osworld_adapter import (
    load_osworld_tasks,
    render_osworld_markdown,
    run_osworld_suite,
)
from maki.bench.paint_verify import parse_paint_trace, verify_paint_artifact


def _draw_synthetic_dragon(path: Path) -> None:
    img = Image.new("RGB", (320, 240), (14, 14, 16))
    draw = ImageDraw.Draw(img)
    # Emerald body spanning all 4 quadrants.
    draw.rectangle([40, 40, 280, 200], fill=(38, 148, 86))
    # Storm-red wings.
    draw.rectangle([60, 50, 150, 120], fill=(175, 48, 42))
    # Gold/ember fire & spines.
    draw.rectangle([200, 120, 270, 180], fill=(232, 168, 48))
    img.save(path)


def test_paint_verifier_accepts_valid_dragon_and_rejects_defective_canvases(tmp_path: Path) -> None:
    good = tmp_path / "dragon-good.png"
    _draw_synthetic_dragon(good)
    good_trace = "[paint] finished variant=dragon actions=294 helper_ms=5015\n"
    parsed = parse_paint_trace(good_trace)
    assert parsed is not None
    assert parsed["actions"] == 294
    assert parsed["actions_per_s"] > 50.0

    ok = verify_paint_artifact(good, "dragon", trace_text=good_trace, reference_path=good)
    assert ok["pass"] is True, ok["failures"]
    assert ok["metrics"]["reference_similarity"] == 1.0
    assert ok["metrics"]["active_quadrants"] == 4

    # Blank canvas must fail deterministically.
    blank = tmp_path / "blank.png"
    Image.new("RGB", (320, 240), (14, 14, 16)).save(blank)
    bad_blank = verify_paint_artifact(blank, "dragon")
    assert bad_blank["pass"] is False
    assert any("coverage" in f for f in bad_blank["failures"])

    # Collapsed single-corner blob must fail bbox & quadrant checks.
    corner = tmp_path / "corner.png"
    img = Image.new("RGB", (320, 240), (14, 14, 16))
    ImageDraw.Draw(img).rectangle([5, 5, 40, 40], fill=(38, 148, 86))
    img.save(corner)
    bad_corner = verify_paint_artifact(corner, "dragon")
    assert bad_corner["pass"] is False
    assert any("bbox" in f for f in bad_corner["failures"])
    assert any("quadrants" in f for f in bad_corner["failures"])

    # Low action count trace must fail even when image looks valid.
    low_trace = verify_paint_artifact(
        good,
        "dragon",
        trace_text="[paint] finished variant=dragon actions=42 helper_ms=1000\n",
    )
    assert low_trace["pass"] is False
    assert any("trace actions" in f for f in low_trace["failures"])


@pytest.mark.asyncio
async def test_osworld_adapter_end_to_end_external_postconditions_and_markdown(
    tmp_path: Path,
) -> None:
    suite_file = tmp_path / "osworld_tasks.json"
    suite_file.write_text(
        json.dumps(
            [
                {
                    "id": "osw-file-1",
                    "category": "office",
                    "instruction": "Write receipt.txt containing CONFIRMED-42",
                    "related_apps": ["TextEdit"],
                    "evaluator": {
                        "func": "file_contains",
                        "path": "receipt.txt",
                        "expected": "CONFIRMED-42",
                    },
                },
                {
                    "id": "osw-json-2",
                    "category": "workflow",
                    "instruction": "Create state.json with status=submitted and count=3",
                    "evaluator": {
                        "func": "json_match",
                        "path": "state.json",
                        "expected": {"status": "submitted", "count": 3},
                    },
                },
                {
                    "id": "osw-prose-lie-3",
                    "category": "workflow",
                    "instruction": "Create output.txt (runner lies and does not create it)",
                    "evaluator": {
                        "func": "file_exists",
                        "path": "output.txt",
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    tasks = load_osworld_tasks(suite_file)
    assert len(tasks) == 3

    async def runner(task, task_dir: Path):
        if task.task_id == "osw-file-1":
            (task_dir / "receipt.txt").write_text("Done: CONFIRMED-42\n", encoding="utf-8")
        elif task.task_id == "osw-json-2":
            (task_dir / "state.json").write_text(
                json.dumps({"status": "submitted", "count": 3, "extra": True}),
                encoding="utf-8",
            )
        # osw-prose-lie-3 intentionally creates nothing despite returning ok metadata.
        return {"steps": 4, "input_tokens": 500, "output_tokens": 120, "cost_usd": 0.002}

    report = await run_osworld_suite(tasks, runner, workdir=tmp_path / "runs", harness_name="maki")
    assert report["total"] == 3
    assert report["passed"] == 2
    assert report["pass_rate"] == round(2 / 3, 4)
    assert report["total_tokens"] == 3 * 620
    by_id = {row["task_id"]: row for row in report["tasks"]}
    assert by_id["osw-file-1"]["passed"] is True
    assert by_id["osw-json-2"]["passed"] is True
    assert by_id["osw-prose-lie-3"]["passed"] is False

    md = render_osworld_markdown(report)
    assert "OSWorld Adapter Report (maki)" in md
    assert "2/3" in md
    assert "`osw-prose-lie-3`" in md


@pytest.mark.asyncio
async def test_swebench_adapter_end_to_end_git_worktree_and_real_pytest(tmp_path: Path) -> None:
    repo = tmp_path / "sample-repo"
    repo.mkdir()

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    git("init")
    git("config", "user.email", "bench@example.test")
    git("config", "user.name", "Bench")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    git("add", "calc.py", "test_calc.py")
    git("commit", "-m", "initial buggy repo")
    base_commit = git("rev-parse", "HEAD")

    jsonl = tmp_path / "instances.jsonl"
    jsonl.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "instance_id": "sample__repo-1",
                        "repo": "sample/repo",
                        "base_commit": base_commit,
                        "problem_statement": "Fix add() returning a - b instead of a + b",
                        "FAIL_TO_PASS": ["test_calc.py::test_add"],
                        "test_cmd": [sys.executable, "-m", "pytest", "-q", "test_calc.py"],
                    }
                ),
                json.dumps(
                    {
                        "instance_id": "sample__repo-2",
                        "repo": "sample/repo",
                        "base_commit": base_commit,
                        "problem_statement": "Unfixed instance must fail verification",
                        "FAIL_TO_PASS": ["test_calc.py::test_add"],
                        "test_cmd": [sys.executable, "-m", "pytest", "-q", "test_calc.py"],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    instances = load_swebench_instances(jsonl)
    assert len(instances) == 2

    async def solver(instance, worktree: Path):
        if instance.instance_id == "sample__repo-1":
            (worktree / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n", encoding="utf-8"
            )
        return {"input_tokens": 1200, "output_tokens": 200, "cost_usd": 0.005}

    wt_root = tmp_path / "worktrees"
    report = await run_swebench_suite(
        instances,
        repo,
        solver,
        worktrees_root=wt_root,
        model_name="machina-test",
    )
    assert report["total"] == 2
    assert report["resolved"] == 1
    assert report["resolved_rate"] == 0.5
    assert report["cost_per_resolved_usd"] == 0.01

    pred_file = write_predictions_jsonl(report, tmp_path / "predictions.jsonl")
    preds = [json.loads(line) for line in pred_file.read_text(encoding="utf-8").splitlines()]
    assert len(preds) == 2
    assert "return a + b" in preds[0]["model_patch"]
    assert preds[1]["model_patch"] == ""
    # All temporary worktrees must be removed cleanly.
    assert not list(wt_root.iterdir())


@pytest.mark.asyncio
async def test_computer_batch_seeds_baseline_from_locate_and_detects_noop_click(
    monkeypatch,
) -> None:
    import machina.tools.computer as comp

    static_tree = {
        "data": {
            "snapshot_id": "s1",
            "tree": {
                "role": "window",
                "name": "Demo",
                "children": [
                    {
                        "role": "button",
                        "name": "Submit",
                        "ref_id": "@s1:e1",
                        "available_actions": ["Click"],
                        "bounds": {"x": 100, "y": 100, "width": 80, "height": 30},
                    }
                ],
            },
        }
    }

    async def fake_batch_snapshot(_argv):
        return static_tree

    async def fake_computer(**_kwargs):
        return "clicked"

    monkeypatch.setattr(comp, "_batch_snapshot", fake_batch_snapshot)
    monkeypatch.setattr(comp, "computer", fake_computer)
    monkeypatch.setattr(comp, "fast_input_enabled", lambda: False)

    raw = await comp._run_batch(
        [
            {"action": "locate", "text": "Submit", "role": "button", "risk": "read"},
            {"action": "click", "ref": "$last", "risk": "write"},
        ],
        app="Demo",
        headed=False,
    )
    payload = json.loads(raw)
    assert payload["ok"] is True
    click_step = next(step for step in payload["steps"] if step["action"] == "click")
    # Because locate seeded the pre-action baseline, an unchanged snapshot after
    # click must honestly report changed=False instead of fabricating True.
    assert click_step["changed"] is False


@pytest.mark.asyncio
async def test_swebench_best_of_n_uses_real_execution_feedback_to_converge(tmp_path: Path) -> None:
    from machina.bench import SWEBenchInstance, solve_best_of_n

    repo = tmp_path / "bon-repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True
        ).stdout.strip()

    git("init")
    git("config", "user.email", "bench@example.test")
    git("config", "user.name", "Bench")
    (repo / "math_ops.py").write_text("def mul(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "test_math_ops.py").write_text(
        "from math_ops import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        encoding="utf-8",
    )
    git("add", "math_ops.py", "test_math_ops.py")
    git("commit", "-m", "buggy mul")
    base = git("rev-parse", "HEAD")

    inst = SWEBenchInstance(
        instance_id="demo__mul-1",
        repo="demo/mul",
        base_commit=base,
        problem_statement="Fix mul(a, b)",
        test_cmd=(sys.executable, "-m", "pytest", "-q", "test_math_ops.py"),
    )
    seen_feedback: list[str] = []

    async def solver(_instance, wt: Path, attempt: int, feedback: str):
        seen_feedback.append(feedback)
        if attempt == 1:
            # First attempt still wrong -> verifier fails and feeds real pytest output back.
            (wt / "math_ops.py").write_text("def mul(a, b):\n    return a - b\n", encoding="utf-8")
        else:
            # Second attempt uses execution feedback to produce the right patch.
            assert "AssertionError" in feedback or "assert" in feedback
            (wt / "math_ops.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
        return {"input_tokens": 400, "output_tokens": 80, "cost_usd": 0.001}

    wt_root = tmp_path / "bon-wt"
    outcome = await solve_best_of_n(inst, repo, solver, worktrees_root=wt_root, attempts=3)
    assert outcome["resolved"] is True
    assert outcome["winning_attempt"] == 2
    assert outcome["attempts"] == 2
    assert "return a * b" in outcome["model_patch"]
    assert seen_feedback[0] == ""
    assert seen_feedback[1] != ""
    assert not list(wt_root.iterdir())


@pytest.mark.asyncio
async def test_computer_right_click_fast_path_and_empty_observe_hint(monkeypatch) -> None:
    import machina.tools.computer as comp

    calls: list[tuple] = []

    class FakeFast:
        available = True

        def click(self, x: float, y: float, *, button: str = "left", count: int = 1) -> bool:
            calls.append((x, y, button, count))
            return True

    async def fake_ref_center(_ref: str):
        return (120.0, 240.0)

    async def fake_focus(_app: str):
        return True

    async def fake_agent_desktop(argv, **_kwargs):
        if argv and argv[0] == "snapshot":
            return {"data": {"snapshot_id": "s9", "tree": {"role": "window", "name": "Canvas"}}}
        raise AssertionError(f"unexpected agent-desktop call: {argv}")

    monkeypatch.setattr(comp, "default_fast_input", lambda: FakeFast())
    monkeypatch.setattr(comp, "fast_input_enabled", lambda: True)
    monkeypatch.setattr(comp, "_ref_center", fake_ref_center)
    monkeypatch.setattr(comp, "_focus_native_window", fake_focus)
    monkeypatch.setattr(comp, "_run_agent_desktop", fake_agent_desktop)

    out = await comp.computer(action="right_click", app="Finder", ref="@s1:e1", headed=True)
    assert out == "right-clicked"
    assert calls == [(120.0, 240.0, "right", 1)]

    # Schema and batch guard must both accept right_click end-to-end.
    from machina.tools.base import registry
    from machina.tools.computer_guard import validate_batch

    tool = registry.get_tool("computer")
    assert tool is not None
    assert "right_click" in tool.parameters["properties"]["action"]["enum"]
    validated = validate_batch([{"action": "right_click", "ref": "@s1:e1"}], app="Finder")
    assert validated[0]["action"] == "right_click"

    obs = await comp.computer(action="observe", app="Canvas")
    assert "desktop coordinate actions" in obs


def test_continuous_voice_helpers_and_casual_maki_persona_contract() -> None:
    root = Path(__file__).resolve().parents[1]
    swift = (root / "maki" / "native" / "macos" / "MakiVoice.swift").read_text(encoding="utf-8")
    ps1 = (root / "maki" / "native" / "windows" / "MakiVoice.ps1").read_text(encoding="utf-8")
    persona = (root / "machina" / "resident" / "companion.md").read_text(encoding="utf-8")

    # Both macOS and Windows voice helpers support continuous hands-free turns
    # with monotonic utteranceSeq commits and live partial transcripts.
    for token in ("--continuous", "utteranceSeq", "utterance", "commitContinuousUtterance"):
        assert token in swift, f"MakiVoice.swift missing {token}"
    for token in (
        "-Continuous",
        "utteranceSeq",
        "SpeechHypothesized",
        "Commit-ContinuousUtterance",
    ):
        assert token in ps1, f"MakiVoice.ps1 missing {token}"
    assert ps1.count("{") == ps1.count("}"), "unbalanced braces in MakiVoice.ps1"

    # Maki persona explicitly forbids text walls and enforces casual human tone.
    low = " ".join(persona.lower().split())
    assert "never reply in walls of text" in low
    assert "regular person" in low
    assert "lemme" in low
