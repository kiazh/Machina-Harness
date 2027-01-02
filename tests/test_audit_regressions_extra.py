"""Focused regressions for audit fixes across receipts, RAG, context OS, and tools."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest


def test_receipt_check_rules_reject_null_and_bool_exit_codes() -> None:
    from machina.receipts.rules import check_violations

    for bad_exit in (None, False, True, "0"):
        violations = check_violations(
            [
                {
                    "id": "c1",
                    "result": "pass",
                    "exit_code": bad_exit,
                    "on_final_diff": True,
                    "completed_at": "2026-01-01T00:00:01Z",
                }
            ],
            final_diff_at="2026-01-01T00:00:00Z",
            require_final_diff=True,
        )
        codes = {item["code"] for item in violations}
        assert "check_exit_code_invalid" in codes, (bad_exit, codes)
    ok = check_violations(
        [
            {
                "id": "c1",
                "result": "pass",
                "exit_code": 0,
                "on_final_diff": True,
                "completed_at": "2026-01-01T00:00:01Z",
            }
        ],
        final_diff_at="2026-01-01T00:00:00Z",
        require_final_diff=True,
    )
    assert ok == []


def test_reexecute_refuses_shell_argv_and_skips_env_files(tmp_path: Path) -> None:
    from machina.receipts import reexecute

    argv, problem = reexecute._check_argv({"argv": ["/bin/sh", "-c", "rm -rf /"]})
    assert argv is None and "shell" in problem
    argv2, problem2 = reexecute._check_argv({"argv": ["bash", "-lc", "id"]})
    assert argv2 is None and "shell" in problem2
    # A normal argv still passes.
    argv3, problem3 = reexecute._check_argv({"argv": ["pytest", "-q"]})
    assert argv3 == ["pytest", "-q"] and problem3 == ""

    source = tmp_path / "src"
    source.mkdir()
    (source / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (source / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (source / ".env.local").write_text("TOKEN=2\n", encoding="utf-8")
    dest = tmp_path / "dst"
    state = reexecute.copy_workspace_clean(source, dest)
    assert (dest / "main.py").is_file()
    assert not (dest / ".env").exists()
    assert not (dest / ".env.local").exists()
    assert sorted(state.skipped_sensitive) == [".env", ".env.local"]


def test_verify_bundle_manifest_malformed_or_missing_is_fail(tmp_path: Path) -> None:
    from machina.receipts import bundle as bundle_mod
    from machina.receipts import verify as verify_mod

    receipt = {"receipt_version": "0.1", "receipt_id": "r1"}
    # Missing manifest in a bundle directory must fail (not warn/downgrade).
    missing_dir = tmp_path / "bundle_missing"
    missing_dir.mkdir()
    (missing_dir / "receipt.json").write_text('{"receipt_version": "0.1"}', encoding="utf-8")
    loaded = bundle_mod.load_bundle(missing_dir)
    rows: list[dict] = []
    verify_mod._bundle_rows(loaded, receipt, {}, rows, 40)
    manifest_row = next(row for row in rows if row["id"] == "bundle.manifest")
    assert manifest_row["status"] == "fail"

    # Malformed manifest must fail rather than silently becoming "no manifest".
    bad_dir = tmp_path / "bundle_bad"
    bad_dir.mkdir()
    (bad_dir / "receipt.json").write_text('{"receipt_version": "0.1"}', encoding="utf-8")
    (bad_dir / "bundle-manifest.json").write_text("{not json", encoding="utf-8")
    loaded_bad = bundle_mod.load_bundle(bad_dir)
    rows_bad: list[dict] = []
    verify_mod._bundle_rows(loaded_bad, receipt, {}, rows_bad, 40)
    manifest_row = next(row for row in rows_bad if row["id"] == "bundle.manifest")
    assert manifest_row["status"] == "fail"
    assert "malformed" in manifest_row["detail"]


def test_canonical_redaction_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from machina.memory import redaction
    from machina.receipts.canonical import redact_text

    monkeypatch.setattr(
        redaction,
        "redact_secrets",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    out = redact_text("sk-abcdefghijklmnopqrstuvwxyz123456")
    assert out == "[redaction unavailable]"


def test_embedding_width_is_clamped_to_storage_schema() -> None:
    from machina.rag.embedder import (
        MAX_STORAGE_DIMENSIONS,
        OpenAIEmbedder,
        _zero_pad_rows,
    )

    assert MAX_STORAGE_DIMENSIONS == 1536
    embedder = OpenAIEmbedder(api_key="test", model="text-embedding-3-large")
    assert embedder.dimensions == 3072
    assert embedder.storage_dimensions == 1536
    assert embedder.model_name == "text-embedding-3-large"
    wide = _zero_pad_rows([[1.0] * 3072], 1536)
    assert len(wide[0]) == 1536
    narrow = _zero_pad_rows([[1.0, 2.0]], 1536)
    assert len(narrow[0]) == 1536 and narrow[0][:2] == [1.0, 2.0]


def test_write_private_file_does_not_chmod_existing_parent(tmp_path: Path) -> None:
    from machina.context_os.config import write_private_file

    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o755)
    target = shared / "secret.json"
    write_private_file(target, "{}")
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_design_extract_is_network_fetch_for_permissions() -> None:
    from machina.permissions.tools import action_for_tool

    spec = action_for_tool("design_extract", {"url": "https://example.com"})
    assert spec["operation"] == "network.fetch"
    assert spec["network"] == ["https://example.com"]


def test_contraction_sign_in_blocker_recognized() -> None:
    from machina.core.delegation_gate import research_continuation

    task = "Find five hotels in Tokyo and show live prices"
    for response in (
        "I can't sign in to the booking site to see the member rate.",
        "I can’t sign in to the booking site to see the member rate.",
    ):
        assert research_continuation(task, response, 0) is None


def test_quoted_text_does_not_leak_constraints() -> None:
    from machina.core.task_descriptor import build_task_descriptor

    descriptor = build_task_descriptor(
        'Explain the test failure that prints "do not edit files"; then fix the bug.'
    )
    assert "read-only" not in descriptor.constraints
    assert "no-edit" not in descriptor.constraints


def test_exploration_policy_counts_piped_listings_and_stays_exhausted() -> None:
    from machina.core.task_run import ExplorationPolicy

    policy = ExplorationPolicy(
        "Explore the entire repository and explain its architecture.", max_listing_calls=2
    )
    assert policy.active
    listing = {
        "tool": "terminal",
        "args": {"command": "find . -maxdepth 2 | head -50"},
        "outcome": "ok",
        "returncode": 0,
    }
    policy.observe([listing])
    assert policy.listing_calls == 1
    policy.observe([listing])
    assert policy.take_nudge() is not None
    policy.observe([listing])
    assert policy.exhausted and policy.force_answer
    policy.note_answer_step()
    policy.observe(
        [{"tool": "read_file", "args": {"path": "README.md"}, "outcome": "ok", "returncode": 0}]
    )
    assert policy.exhausted and policy.listing_calls == 3 and policy.force_answer


def test_completion_events_skips_denied_items() -> None:
    from machina.core.tool_batch_guards import completion_events

    item = {
        "name": "terminal",
        "result": "Permission denied: plugin",
        "call_id": "call-1",
        "_denied": True,
        "elapsed_ms": 3,
    }
    assert list(completion_events(item, None)) == []


def test_git_blob_batch_matches_individual_lookup(tmp_path: Path) -> None:
    import subprocess

    from machina.receipts.assembler import _git_blob, _git_blob_batch

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "keep.txt").write_text("base\n", encoding="utf-8")
    (repo / "gone.txt").write_text("old\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01base")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (repo / "keep.txt").write_text("changed\n", encoding="utf-8")
    (repo / "gone.txt").unlink()
    paths = ["keep.txt", "gone.txt", "new.txt", "blob.bin"]
    batch = _git_blob_batch(repo, base, paths)
    for path in paths:
        assert batch[path] == _git_blob(repo, base, path), path
