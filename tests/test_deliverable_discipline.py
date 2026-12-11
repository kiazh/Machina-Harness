"""Deliverable extraction/tracking and its single TaskRunPolicy nudge."""

from __future__ import annotations

from pathlib import Path

from machina.core.deliverables import (
    DeliverableTracker,
    extract_deliverables,
)
from machina.core.task_run import TaskRunPolicy


def _write_entry(path: str, content: str = "body") -> dict:
    return {"tool": "write_file", "args": {"path": path, "content": content}}


# ── extraction ──────────────────────────────────────────────────────────


def test_extract_exact_output_path() -> None:
    specs = extract_deliverables("Save the report as output/report.md please.")
    assert [s.path for s in specs] == ["output/report.md"]
    assert specs[0].explicit_dir is True


def test_extract_bare_filename_in_write_verb_window() -> None:
    specs = extract_deliverables("Create a summary.txt with the findings.")
    assert [s.path for s in specs] == ["summary.txt"]
    assert specs[0].explicit_dir is False


def test_extract_quoted_and_save_as_forms() -> None:
    specs = extract_deliverables("Write the answer into `notes.md` and save it as final.txt.")
    assert [s.path for s in specs] == ["notes.md", "final.txt"]


def test_vague_prompts_extract_no_contract() -> None:
    assert extract_deliverables("Explain how the repository is organized.") == ()
    assert extract_deliverables("Fix the bug in app.py and check config.py.") == ()
    assert extract_deliverables("The server reads settings from config.py at startup.") == ()
    assert extract_deliverables("") == ()


def test_extract_dedupes_and_ignores_urls_and_versions() -> None:
    specs = extract_deliverables(
        "Write output/a.md, then write output/a.md again; see https://example.com/x.md "
        "and version 2.6.2 notes."
    )
    assert [s.path for s in specs] == ["output/a.md"]


# ── tracker verification ────────────────────────────────────────────────


def test_tracker_satisfied_exact_path(tmp_path: Path) -> None:
    prompt = "Fix the test and save the report to output/report.md"
    tracker = DeliverableTracker(extract_deliverables(prompt), workspace_root=tmp_path)
    target = tmp_path / "output" / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("# report\n", encoding="utf-8")
    tracker.observe_entry(_write_entry("output/report.md", "# report\n"))
    report = tracker.verify()
    assert report.satisfied
    assert tracker.nudge_text(report) is None


def test_tracker_wrong_directory(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Save the report to output/report.md"),
        workspace_root=tmp_path,
    )
    wrong = tmp_path / "elsewhere" / "report.md"
    wrong.parent.mkdir(parents=True)
    wrong.write_text("body", encoding="utf-8")
    tracker.observe_entry(_write_entry("elsewhere/report.md", "body"))
    (result,) = tracker.verify().results
    assert result.status == "wrong_directory"
    nudge = tracker.nudge_text()
    assert nudge is not None and "output/report.md" in nudge


def test_workspace_under_tmp_prefix_is_not_all_scratch(tmp_path: Path) -> None:
    # Absolute workspace paths on Linux CI start under /tmp. That prefix is
    # the workspace's parent, not a scratch destination inside the workspace.
    workspace = tmp_path / "tmp" / "project"
    tracker = DeliverableTracker(
        extract_deliverables("Save the report to output/report.md"),
        workspace_root=workspace,
    )
    wrong = workspace / "elsewhere" / "report.md"
    wrong.parent.mkdir(parents=True)
    wrong.write_text("body", encoding="utf-8")
    tracker.observe_entry(_write_entry("elsewhere/report.md", "body"))
    (result,) = tracker.verify().results
    assert result.status == "wrong_directory"


def test_tracker_scratch_only(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Save the report to output/report.md"),
        workspace_root=tmp_path,
    )
    scratch = tmp_path / "scratch" / "report.md"
    scratch.parent.mkdir(parents=True)
    scratch.write_text("body", encoding="utf-8")
    tracker.observe_entry(_write_entry("scratch/report.md", "body"))
    result = tracker.verify().results[0]
    assert result.status == "scratch_only"


def test_tracker_empty_and_missing(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Write output/report.md and output/notes.md"),
        workspace_root=tmp_path,
    )
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "report.md").write_text("", encoding="utf-8")
    statuses = {r.spec.path: r.status for r in tracker.verify().results}
    assert statuses == {"output/report.md": "empty", "output/notes.md": "missing"}


def test_chunked_write_clobber_recovery(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Write the story to output/story.md"),
        workspace_root=tmp_path,
    )
    target = tmp_path / "output" / "story.md"
    target.parent.mkdir(parents=True)
    target.write_text("chunk-two", encoding="utf-8")
    tracker.observe_entry(_write_entry("output/story.md", "chunk-one-"))
    tracker.observe_entry(_write_entry("output/story.md", "chunk-two"))
    assert tracker.recover_all() == 1
    assert target.read_text(encoding="utf-8") == "chunk-one-chunk-two"
    assert tracker.verify().satisfied


def test_chunked_write_ambiguous_history_not_recovered(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Write the story to output/story.md"),
        workspace_root=tmp_path,
    )
    target = tmp_path / "output" / "story.md"
    target.parent.mkdir(parents=True)
    target.write_text("ABCDEF", encoding="utf-8")
    tracker.observe_entry(_write_entry("output/story.md", "ABC"))
    tracker.observe_entry(_write_entry("output/story.md", "ABCDEF"))
    # Second write contains the first: a revision, not a chunk append.
    assert tracker.recover_all() == 0
    assert target.read_text(encoding="utf-8") == "ABCDEF"


# ── TaskRunPolicy integration ───────────────────────────────────────────


def test_policy_deliverable_nudge_fires_once_after_wrong_write(tmp_path: Path) -> None:
    policy = TaskRunPolicy(
        "Fix the failing test and save the report to output/report.md",
        workspace_root=tmp_path,
    )
    assert policy.deliverables.active
    wrong = tmp_path / "elsewhere" / "report.md"
    wrong.parent.mkdir(parents=True)
    wrong.write_text("body", encoding="utf-8")
    policy.observe([_write_entry("elsewhere/report.md", "body")])
    # Same turn: still writing, no completion-adjacent signal yet.
    same_turn = policy.take_nudge()
    assert same_turn is None or "output/report.md" not in same_turn
    policy.observe([{"tool": "read_file", "args": {"path": "app.py"}}])
    nudge = policy.take_nudge()
    assert nudge is not None and "output/report.md" in nudge
    assert "wrong" in nudge or "instead" in nudge
    # Bounded: never repeated.
    for _ in range(5):
        again = policy.take_nudge()
        assert again is None or "output/report.md" not in again


def test_final_answer_check_catches_wrong_write_then_stop(tmp_path: Path) -> None:
    policy = TaskRunPolicy(
        "Fix the failing test and save the report to output/report.md",
        workspace_root=tmp_path,
    )
    wrong = tmp_path / "elsewhere" / "report.md"
    wrong.parent.mkdir(parents=True)
    wrong.write_text("body", encoding="utf-8")
    policy.observe([_write_entry("elsewhere/report.md", "body")])

    nudge = policy.final_deliverable_check()
    assert nudge is not None and "output/report.md" in nudge
    # Bounded: only once, even if the model answers again.
    assert policy.final_deliverable_check() is None


def test_final_answer_check_ignores_read_only_filename_mentions(tmp_path: Path) -> None:
    policy = TaskRunPolicy("Review `notes.md` for typos.", workspace_root=tmp_path)
    assert policy.deliverables.active is True
    policy.observe([{"tool": "read_file", "args": {"path": "notes.md"}}])
    assert policy.final_deliverable_check() is None


def test_final_answer_check_passes_satisfied_deliverable(tmp_path: Path) -> None:
    policy = TaskRunPolicy(
        "Save the report to output/report.md",
        workspace_root=tmp_path,
    )
    target = tmp_path / "output" / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("done", encoding="utf-8")
    policy.observe([_write_entry("output/report.md", "done")])
    assert policy.final_deliverable_check() is None


def test_policy_chat_and_vague_turns_are_inert(tmp_path: Path) -> None:
    chat = TaskRunPolicy("Explain how the repository is organized.", workspace_root=tmp_path)
    assert not chat.deliverables.active
    chat.observe([_write_entry("notes.md", "anything")])
    chat.observe([{"tool": "read_file", "args": {"path": "app.py"}}])
    assert chat.take_nudge() is None
    assert chat.summary()["deliverables"] == []

    vague = TaskRunPolicy("Fix the bug in app.py", workspace_root=tmp_path)
    assert not vague.deliverables.active


def test_policy_satisfied_deliverable_produces_no_nudge(tmp_path: Path) -> None:
    policy = TaskRunPolicy(
        "Fix the failing test and save the report to output/report.md",
        workspace_root=tmp_path,
    )
    target = tmp_path / "output" / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("done", encoding="utf-8")
    policy.observe([_write_entry("output/report.md", "done")])
    policy.observe([{"tool": "read_file", "args": {"path": "app.py"}}])
    nudge = policy.take_nudge()
    assert nudge is None or "output/report.md" not in nudge
    (entry,) = policy.summary()["deliverables"]
    assert entry == {"path": "output/report.md", "status": "satisfied"}


def test_tracker_rebinds_relative_paths_to_resolved_workspace(tmp_path: Path) -> None:
    wrong_root = tmp_path / "wrong-root"
    prompt = "Save the report to output/report.md"
    tracker = DeliverableTracker(extract_deliverables(prompt), workspace_root=wrong_root)
    resolved = tmp_path / "session-workspace"
    (resolved / "output").mkdir(parents=True)
    (resolved / "output" / "report.md").write_text("done", encoding="utf-8")

    tracker.use_workspace(resolved)

    assert tracker.verify().satisfied


def test_chunked_recovery_lands_in_named_directory(tmp_path: Path) -> None:
    tracker = DeliverableTracker(
        extract_deliverables("Write the story to output/story.md"),
        workspace_root=tmp_path,
    )
    scratch = tmp_path / "scratch" / "story.md"
    scratch.parent.mkdir(parents=True)
    scratch.write_text("chunk-two", encoding="utf-8")
    tracker.observe_entry(_write_entry("scratch/story.md", "chunk-one-"))
    tracker.observe_entry(_write_entry("scratch/story.md", "chunk-two"))

    assert tracker.recover_all() == 1
    assert (tmp_path / "output" / "story.md").read_text(encoding="utf-8") == "chunk-one-chunk-two"
    assert tracker.verify().satisfied
