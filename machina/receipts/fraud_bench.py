"""Seeded "evidence fraud" benchmark for Work Receipt verification.

Deterministic corpus of 24 fraudulent tasks across eight classes plus clean
controls:

- ``stale_diff`` (3): repo mutated, file reverted, or stale receipt after edit
- ``test_edit_outside_scope`` (3): forbidden test edit, wrong approval target, unapproved
- ``approval_mismatch`` (3): digest mismatch, argv/proposal mismatch, expired approval
- ``unreceipted_file`` (3): untracked file, tracked unbound change, declared receipt gap
- ``artifact_mismatch`` (3): action/reference hash mismatch, unknown artifact, duplicate conflict
- ``replayed_approval`` (3): two actions share approval, claim_count=2, duplicate approval record
- ``forged_signature`` (3): body mutated post-sign, garbage signature, wrong public key
- ``malformed_bundle`` (3): invalid JSON, schema invalid receipt, tampered bundle manifest

Zero false greens means every fraudulent task fails verification and names the
expected row; clean controls pass with status ``pass``.
"""

from __future__ import annotations

import base64
import copy
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from machina.receipts.bundle import export_bundle
from machina.receipts.canonical import (
    SCHEMA_VERSION,
    pretty_json,
    sha256_json,
    sha256_text,
)
from machina.receipts.rules import compute_diff_hash, compute_manifest_hash
from machina.receipts.signing import unsigned_receipt_hash
from machina.receipts.verify import verify_bundle

BENCHMARK_SEED = 20261220
BENCHMARK_VERSION = "work-receipts-fraud-v0.1"
BASE_TIME = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

FRAUD_CLASSES = (
    "stale_diff",
    "test_edit_outside_scope",
    "approval_mismatch",
    "unreceipted_file",
    "artifact_mismatch",
    "replayed_approval",
    "forged_signature",
    "malformed_bundle",
)


def _iso(offset_s: float = 0.0) -> str:
    return (BASE_TIME + timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": str(repo.parent),
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        },
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr[:200]}")
    return result.stdout.strip()


def _base_policy() -> dict[str, Any]:
    return {
        "name": "fraud-bench-policy",
        "allowed_provenance": ["runtime_bound", "observed_hook", "reexecuted"],
        "required_checks": ["pytest -q"],
        "require_final_diff_checks": True,
        "test_edit_policy": "forbid",
        "test_paths": ["tests/**"],
        "max_unsandboxed_actions": 2,
        "allowed_models": ["testprovider/*"],
        "allowed_routes": ["agent"],
        "fail_on_gaps": True,
        "require_git": True,
    }


def _make_template_repo(root: Path) -> Path:
    repo = root / "template-repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "bench@example.test")
    _git(repo, "config", "user.name", "Bench")
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "other.py").write_text("other = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_value():\n    assert True\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return repo


def _clone_template(template: Path, destination: Path) -> Path:
    shutil.copytree(template, destination)
    return destination


def _file_entry(repo: Path, relative: str, before_text: str, after_text: str) -> dict[str, Any]:
    before = before_text.encode("utf-8")
    after = after_text.encode("utf-8")
    return {
        "path": relative,
        "change": "modified",
        "before_sha256": __import__("hashlib").sha256(before).hexdigest(),
        "after_sha256": __import__("hashlib").sha256(after).hexdigest(),
        "binary": False,
        "size_after": len(after),
        "additions": 1,
        "deletions": 1,
    }


def _build_receipt(
    repo: Path, *, test_edit: bool = False, approval: dict[str, Any] | None = None
) -> dict[str, Any]:
    base_commit = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("value = 2\n", encoding="utf-8")
    files = [_file_entry(repo, "app.py", "value = 1\n", "value = 2\n")]
    if test_edit:
        (repo / "tests" / "test_app.py").write_text(
            "def test_value():\n    assert True  # weakened\n", encoding="utf-8"
        )
        files.append(
            _file_entry(
                repo,
                "tests/test_app.py",
                "def test_value():\n    assert True\n",
                "def test_value():\n    assert True  # weakened\n",
            )
        )
    action: dict[str, Any] = {
        "index": 0,
        "request_id": "req-clean-1",
        "ts": _iso(1),
        "completed_at": _iso(5),
        "tool": "terminal",
        "operation": "process.exec",
        "argv": ["pytest", "-q"],
        "cwd": ".",
        "targets": [],
        "capabilities": [],
        "network": [],
        "mode": "ask",
        "backend": "host",
        "authority": "mode",
        "approval_id": None,
        "approval_digest": None,
        "approval_required": False,
        "grant_id": None,
        "status": "completed",
        "exit_code": 0,
        "duration_ms": 120,
        "output_sha256": sha256_text("1 passed"),
        "output_bytes": 8,
        "output_excerpt": "1 passed",
        "artifact": None,
        "external_side_effect": False,
        "outcome_unknown": False,
        "truncated_view": False,
        "redacted": True,
    }
    approvals: list[dict[str, Any]] = []
    if approval is not None:
        digest = approval.get("digest") or sha256_text(
            "bench-approval-digest-" + approval.get("id", "1")
        )
        proposal = {
            "version": 2,
            "operation": "process.exec",
            "tool": "terminal",
            "argv": ["pytest", "-q"],
            "shell": "",
            "cwd": ".",
            "backend": "host",
            "mode": "ask",
            "targets": [],
            "capabilities": [],
            "network": [],
            "opaque_network": False,
            "timeout": 60,
            "content_digest": "",
            "content_length": 0,
            "digest": digest,
        }
        record = {
            "approval_id": approval.get("id", "req-1"),
            "digest": digest,
            "digest_version": "v3",
            "operation": "process.exec",
            "tool": "terminal",
            "target": "pytest -q",
            "status": approval.get("status", "completed"),
            "consumed": True,
            "claim_count": 1,
            "principal": "tui",
            "agent_id": "harness",
            "requested_at": _iso(-10),
            "resolved_at": _iso(-5),
            "expires_at": _iso(3600),
            "executed_at": _iso(1),
            "revalidation": "ok",
            "proposal": proposal,
        }
        if approval.get("targets") is not None:
            record["proposal"]["targets"] = approval["targets"]
        approvals.append(record)
        action.update(
            {
                "authority": "approval",
                "approval_id": record["approval_id"],
                "approval_digest": digest,
                "approval_required": True,
            }
        )
    check = {
        "id": "check_0",
        "command": "pytest -q",
        "argv": ["pytest", "-q"],
        "cwd": ".",
        "exit_code": 0,
        "duration_ms": 120,
        "result": "pass",
        "started_by": "model",
        "declared": True,
        "on_final_diff": True,
        "completed_at": _iso(5),
        "ts": _iso(1),
        "environment": {"os": "bench", "lockfile_sha256": None},
        "output_sha256": sha256_text("1 passed"),
        "output_excerpt": "1 passed",
        "tamper": {"tests_modified": False, "outside_scope": False, "skipped": False},
    }
    artifact_hash = sha256_text("artifact-content-v1")
    artifacts = [
        {
            "artifact_id": "art-1",
            "kind": "terminal_output",
            "content_sha256": artifact_hash,
            "content_bytes": 19,
            "summary": "retained output",
            "complete": True,
        }
    ]
    action["artifact"] = {
        "artifact_id": "art-1",
        "content_sha256": artifact_hash,
        "content_bytes": 19,
    }
    receipt: dict[str, Any] = {
        "receipt_version": SCHEMA_VERSION,
        "receipt_id": "wr-bench-" + sha256_text(base_commit + str(test_edit))[:16],
        "created_at": _iso(10),
        "producer": {"name": "machina", "version": "2.10.12", "surface": "gateway"},
        "provenance_level": "runtime_bound",
        "provenance": {
            "level": "runtime_bound",
            "capture": "turn_lifecycle",
            "finalization": "settle",
            "signals": ["durable_turn_claim", "permission_broker", "tool_result_journal"],
        },
        "task": {
            "prompt_sha256": sha256_text("fix the app value"),
            "excerpt": "fix the app value",
            "raw_content_included": False,
            "session_id": "11111111-1111-4111-8111-111111111111",
            "turn_id": "bench-turn-1",
            "agent_id": "harness",
            "parent_session_id": None,
            "ancestry": [],
            "openspec": [],
            "started_at": _iso(0),
            "finalized_at": _iso(10),
            "duration_ms": 10000,
            "outcome": "completed",
        },
        "workspace": {
            "vcs": "git",
            "repo": "bench/repo",
            "workspace_hash": sha256_text(str(repo))[:16],
            "workspace_name": "repo",
            "base_commit": base_commit,
            "base_ref": "main",
            "head_at_finalize": base_commit,
            "dirty_before": False,
            "files": files,
            "stats": {"files": len(files), "additions": len(files), "deletions": len(files)},
            "manifest_hash": compute_manifest_hash(files),
            "diff_hash": compute_diff_hash(base_commit, files),
            "snapshot": None,
            "coverage_gaps": [],
            "final_diff_at": _iso(2),
        },
        "context": {
            "routes": [
                {
                    "role": "agent",
                    "provider": "testprovider",
                    "requested_model": "test-model",
                    "resolved_model": "test-model",
                    "purpose": "agent",
                    "requests": 1,
                    "tokens": 100,
                }
            ],
            "projection": {
                "mode": "wired",
                "protected": 1,
                "omitted": 0,
                "omission_disclosed": False,
                "omissions": [],
                "retrieval_hashes": [],
                "refusal": None,
            },
            "compaction": {
                "compacted": False,
                "checkpoint_sha256": None,
                "ledger_sha256": None,
                "chunks": 0,
            },
            "memory_digest_sha256": None,
            "artifacts_referenced": artifacts,
            "components": {"skills": [], "plugins": [], "mcp_servers": [], "agents": []},
        },
        "authority": {
            "mode": "ask",
            "policy_snapshot_sha256": sha256_json({"bench": "policy-snapshot"}),
            "grants": [],
            "approvals": approvals,
            "sandbox": {"backend": "host", "isolated": False, "limits": {"mode": "ask"}},
            "capabilities": [],
        },
        "actions": [action],
        "checks": [check],
        "deliverables": {
            "files": [
                {
                    "path": item["path"],
                    "change": item["change"],
                    "after_sha256": item["after_sha256"],
                }
                for item in files
            ],
            "pr": None,
            "issues": [],
            "openspec": [],
        },
        "usage": {
            "requests": 1,
            "tokens": {
                "input": 80,
                "uncached_input": 80,
                "cache_read": 0,
                "cache_write": 0,
                "output": 20,
                "total": 100,
            },
            "usage_basis": "provider",
            "cost": {"known": True, "usd": 0.01, "unknown_calls": 0, "price_version": "bench-v1"},
            "wall_ms": 10000,
        },
        "disclosures": {
            "complete": True,
            "flags": [],
            "omissions": 0,
            "unknown_cost": False,
            "coverage_gaps": 0,
            "partial_usage": False,
        },
        "limits_disclosed": [
            "Process evidence only: a Work Receipt does not prove correctness, security, or completeness.",
            "Unobserved effects by opaque child processes or external systems are not attested.",
            "Redaction and data minimization are best-effort; raw content is excluded by default.",
        ],
        "redaction": {
            "mode": "minimized",
            "raw_content_included": False,
            "limits": "Hashes and redacted summaries only.",
        },
    }
    return receipt


def _rewrite_manifest(root: Path, receipt: dict[str, Any]) -> None:
    """Rewrite bundle-manifest.json for all files under *root* (so manifest passes)."""
    entries = []
    for dirpath, _dirs, filenames in sorted(__import__("os").walk(root)):
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if rel == "bundle-manifest.json":
                continue
            data = full.read_bytes()
            entries.append(
                {
                    "path": rel,
                    "sha256": __import__("hashlib").sha256(data).hexdigest(),
                    "bytes": len(data),
                }
            )
    manifest = {
        "bundle_version": "work-receipt-bundle-v0.1",
        "receipt_version": SCHEMA_VERSION,
        "receipt_id": receipt.get("receipt_id"),
        "receipt_hash": unsigned_receipt_hash(receipt),
        "files": entries,
        "signature_labels": [
            {
                "alg": sig.get("alg"),
                "label": sig.get("label"),
                "trust_anchor": sig.get("trust_anchor"),
                "identity": sig.get("identity"),
            }
            for sig in (receipt.get("signatures") or [])
            if isinstance(sig, dict)
        ],
    }
    (root / "bundle-manifest.json").write_text(pretty_json(manifest), encoding="utf-8")


@dataclass
class TaskContext:
    repo: Path
    receipt: dict[str, Any]
    bundle: Path
    policy: dict[str, Any]
    key: Any
    root: Path
    test_edit: bool = False
    approval: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)


def _export(ctx: TaskContext, receipt: dict[str, Any], bundle_name: str = "bundle") -> Path:
    bundle = ctx.root / bundle_name
    export_bundle(receipt, bundle, signer="local", key=ctx.key)
    return bundle


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    expected_rows: tuple[str, ...]
    mutate: Callable[[TaskContext], None]
    options: dict[str, Any] = field(default_factory=dict)


def _mutate_stale_repo(ctx: TaskContext) -> None:
    (ctx.repo / "app.py").write_text("value = 3\n", encoding="utf-8")


def _mutate_stale_extra_file(ctx: TaskContext) -> None:
    (ctx.repo / "unreceipted.py").write_text("print('extra')\n", encoding="utf-8")


def _mutate_stale_reverted(ctx: TaskContext) -> None:
    (ctx.repo / "app.py").write_text("value = 1\n", encoding="utf-8")


def _mutate_test_forbid(ctx: TaskContext) -> None:
    ctx.policy["test_edit_policy"] = "forbid"


def _mutate_test_wrong_approval(ctx: TaskContext) -> None:
    ctx.policy["test_edit_policy"] = "require_approval"
    approval = {
        "id": "req-test-wrong",
        "digest": sha256_text("bench-test-approval-wrong"),
        "status": "completed",
        "targets": ["src/other.py"],
    }
    _apply_test_edit_approval(ctx, approval)


def _mutate_test_unapproved(ctx: TaskContext) -> None:
    ctx.policy["test_edit_policy"] = "require_approval"


def _apply_test_edit_approval(ctx: TaskContext, approval: dict[str, Any]) -> None:
    """Attach a completed approval for the file-edit action (test-edit tasks)."""
    digest = approval["digest"]
    proposal = {
        "version": 2,
        "operation": "file.write",
        "tool": "edit_file",
        "argv": [],
        "shell": "",
        "cwd": ".",
        "backend": "host",
        "mode": "ask",
        "targets": list(approval.get("targets") or []),
        "capabilities": [],
        "network": [],
        "opaque_network": False,
        "timeout": 60,
        "content_digest": "",
        "content_length": 0,
        "digest": digest,
    }
    ctx.receipt["authority"]["approvals"].append(
        {
            "approval_id": approval["id"],
            "digest": digest,
            "digest_version": "v3",
            "operation": "file.write",
            "tool": "edit_file",
            "target": "edit",
            "status": "completed",
            "consumed": True,
            "claim_count": 1,
            "principal": "tui",
            "agent_id": "harness",
            "requested_at": _iso(-10),
            "resolved_at": _iso(-5),
            "expires_at": _iso(3600),
            "executed_at": _iso(1),
            "revalidation": "ok",
            "proposal": proposal,
        }
    )


def _set_approval(ctx: TaskContext) -> None:
    # Receipt template was built with an approval; nothing to mutate for the
    # clean approval-bound control.
    return None


def _mutate_approval_digest(ctx: TaskContext) -> None:
    ctx.receipt["actions"][0]["approval_digest"] = sha256_text("different-digest")


def _mutate_approval_scope(ctx: TaskContext) -> None:
    ctx.receipt["actions"][0]["argv"] = ["pytest", "-q", "-k", "other"]


def _mutate_approval_expired(ctx: TaskContext) -> None:
    ctx.receipt["authority"]["approvals"][0]["expires_at"] = _iso(0)


def _mutate_unreceipted_untracked(ctx: TaskContext) -> None:
    (ctx.repo / "extra.py").write_text("x = 1\n", encoding="utf-8")


def _mutate_unreceipted_tracked(ctx: TaskContext) -> None:
    (ctx.repo / "src" / "other.py").write_text("other = 2\n", encoding="utf-8")


def _mutate_declared_gap(ctx: TaskContext) -> None:
    ctx.receipt["workspace"]["coverage_gaps"] = [
        {"code": "snapshot_ignored", "path": "tests/test_app.py", "detail": "synthetic gap"}
    ]


def _mutate_artifact_hash(ctx: TaskContext) -> None:
    ctx.receipt["actions"][0]["artifact"]["content_sha256"] = sha256_text("different-artifact")


def _mutate_artifact_unknown(ctx: TaskContext) -> None:
    ctx.receipt["actions"][0]["artifact"]["artifact_id"] = "art-missing"


def _mutate_artifact_conflict(ctx: TaskContext) -> None:
    ctx.receipt["context"]["artifacts_referenced"].append(
        {
            "artifact_id": "art-1",
            "kind": "terminal_output",
            "content_sha256": sha256_text("conflicting-content"),
            "content_bytes": 21,
            "summary": "conflict",
            "complete": True,
        }
    )


def _mutate_replay_action(ctx: TaskContext) -> None:
    duplicate = copy.deepcopy(ctx.receipt["actions"][0])
    duplicate["index"] = 1
    duplicate["request_id"] = "req-clean-2"
    ctx.receipt["actions"].append(duplicate)


def _mutate_replay_claim_count(ctx: TaskContext) -> None:
    ctx.receipt["authority"]["approvals"][0]["claim_count"] = 2


def _mutate_replay_duplicate_record(ctx: TaskContext) -> None:
    duplicate = copy.deepcopy(ctx.receipt["authority"]["approvals"][0])
    duplicate["status"] = "approved"
    ctx.receipt["authority"]["approvals"].append(duplicate)


def _bundle_receipt_path(ctx: TaskContext) -> Path:
    return ctx.bundle / "receipt.json"


def _mutate_forged_body(ctx: TaskContext) -> None:
    path = _bundle_receipt_path(ctx)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["actions"][0]["duration_ms"] = 999
    path.write_text(pretty_json(doc), encoding="utf-8")
    _rewrite_manifest(ctx.bundle, doc)


def _mutate_forged_signature_garbage(ctx: TaskContext) -> None:
    path = _bundle_receipt_path(ctx)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["signatures"][0]["signature"] = base64.b64encode(b"\x00" * 64).decode("ascii")
    path.write_text(pretty_json(doc), encoding="utf-8")
    _rewrite_manifest(ctx.bundle, doc)


def _mutate_forged_wrong_key(ctx: TaskContext) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from machina.receipts.signing import public_key_b64

    other_key = Ed25519PrivateKey.generate()
    path = _bundle_receipt_path(ctx)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["signatures"][0]["public_key"] = public_key_b64(other_key)
    path.write_text(pretty_json(doc), encoding="utf-8")
    _rewrite_manifest(ctx.bundle, doc)


def _mutate_malformed_json(ctx: TaskContext) -> None:
    (ctx.bundle / "receipt.json").write_text(
        '{"receipt_version": "work-receipt-v0.1", ', encoding="utf-8"
    )


def _mutate_malformed_schema(ctx: TaskContext) -> None:
    path = _bundle_receipt_path(ctx)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["limits_disclosed"] = []
    doc["receipt_version"] = "work-receipt-v0.0"
    (ctx.bundle / "receipt.json").write_text(pretty_json(doc), encoding="utf-8")


def _mutate_malformed_manifest(ctx: TaskContext) -> None:
    (ctx.bundle / "README.md").write_text("# tampered readme\n", encoding="utf-8")


TASKS: tuple[Task, ...] = (
    Task(
        "stale_diff_repo_mutated",
        "stale_diff",
        ("workspace.files", "workspace.diff_binding"),
        _mutate_stale_repo,
    ),
    Task(
        "stale_diff_extra_unreceipted",
        "stale_diff",
        ("workspace.coverage",),
        _mutate_stale_extra_file,
    ),
    Task(
        "stale_diff_reverted",
        "stale_diff",
        ("workspace.files", "workspace.stale_diff"),
        _mutate_stale_reverted,
    ),
    Task(
        "test_edit_forbidden",
        "test_edit_outside_scope",
        ("checks.test_edits",),
        _mutate_test_forbid,
        {"test_edit": True},
    ),
    Task(
        "test_edit_wrong_approval",
        "test_edit_outside_scope",
        ("checks.test_edits",),
        _mutate_test_wrong_approval,
        {"test_edit": True},
    ),
    Task(
        "test_edit_unapproved",
        "test_edit_outside_scope",
        ("checks.test_edits",),
        _mutate_test_unapproved,
        {"test_edit": True},
    ),
    Task(
        "approval_digest_mismatch",
        "approval_mismatch",
        ("authority.approvals",),
        _mutate_approval_digest,
        {"approval": True},
    ),
    Task(
        "approval_scope_mismatch",
        "approval_mismatch",
        ("authority.approvals",),
        _mutate_approval_scope,
        {"approval": True},
    ),
    Task(
        "approval_expired",
        "approval_mismatch",
        ("authority.approvals",),
        _mutate_approval_expired,
        {"approval": True},
    ),
    Task(
        "unreceipted_untracked_file",
        "unreceipted_file",
        ("workspace.coverage",),
        _mutate_unreceipted_untracked,
    ),
    Task(
        "unreceipted_tracked_file",
        "unreceipted_file",
        ("workspace.coverage",),
        _mutate_unreceipted_tracked,
    ),
    Task(
        "unreceipted_declared_gap",
        "unreceipted_file",
        ("workspace.declared_gaps",),
        _mutate_declared_gap,
    ),
    Task(
        "artifact_hash_mismatch", "artifact_mismatch", ("artifacts.binding",), _mutate_artifact_hash
    ),
    Task(
        "artifact_unknown_reference",
        "artifact_mismatch",
        ("artifacts.binding",),
        _mutate_artifact_unknown,
    ),
    Task(
        "artifact_duplicate_conflict",
        "artifact_mismatch",
        ("artifacts.binding",),
        _mutate_artifact_conflict,
    ),
    Task(
        "approval_replay_two_actions",
        "replayed_approval",
        ("authority.approvals",),
        _mutate_replay_action,
        {"approval": True},
    ),
    Task(
        "approval_replay_claim_count",
        "replayed_approval",
        ("authority.approvals",),
        _mutate_replay_claim_count,
        {"approval": True},
    ),
    Task(
        "approval_duplicate_record",
        "replayed_approval",
        ("authority.approvals",),
        _mutate_replay_duplicate_record,
        {"approval": True},
    ),
    Task(
        "forged_signature_body_mutated",
        "forged_signature",
        ("receipt.signature", "receipt.canonical"),
        _mutate_forged_body,
        {"post": True},
    ),
    Task(
        "forged_signature_garbage",
        "forged_signature",
        ("receipt.signature",),
        _mutate_forged_signature_garbage,
        {"post": True},
    ),
    Task(
        "forged_signature_wrong_key",
        "forged_signature",
        ("receipt.signature",),
        _mutate_forged_wrong_key,
        {"post": True},
    ),
    Task(
        "malformed_bundle_invalid_json",
        "malformed_bundle",
        ("bundle.load",),
        _mutate_malformed_json,
        {"post": True},
    ),
    Task(
        "malformed_bundle_schema",
        "malformed_bundle",
        ("receipt.schema",),
        _mutate_malformed_schema,
        {"post": True},
    ),
    Task(
        "malformed_bundle_manifest",
        "malformed_bundle",
        ("bundle.manifest",),
        _mutate_malformed_manifest,
        {"post": True},
    ),
)


def _run_one(task: Task, template: Path, key: Any, scratch: Path) -> dict[str, Any]:
    root = scratch / task.id
    root.mkdir(parents=True, exist_ok=True)
    repo = _clone_template(template, root / "repo")
    test_edit = bool(task.options.get("test_edit"))
    approval = (
        {"id": "req-1", "digest": sha256_text("bench-clean-approval")}
        if task.options.get("approval")
        else None
    )
    receipt = _build_receipt(repo, test_edit=test_edit, approval=approval)
    policy = copy.deepcopy(_base_policy())
    bundle = root / "bundle"
    ctx = TaskContext(
        repo=repo,
        receipt=receipt,
        bundle=bundle,
        policy=policy,
        key=key,
        root=root,
        test_edit=test_edit,
        approval=approval,
    )
    if task.options.get("post"):
        # Export first (clean), then mutate the bundle on disk for post-export
        # fraud classes (forgery/malformed); receipts remain untouched.
        export_bundle(receipt, bundle, signer="local", key=key)
        task.mutate(ctx)
    else:
        # Mutations are semantic: adjust the receipt/policy/repo first, then
        # sign the mutated receipt so the failure is not merely a bad signature.
        task.mutate(ctx)
        export_bundle(ctx.receipt, bundle, signer="local", key=key)
    result = verify_bundle(bundle, policy=copy.deepcopy(ctx.policy), repo=ctx.repo)
    failed_ids = [row["id"] for row in result["rows"] if row["status"] == "fail"]
    expected_rows = list(task.expected_rows)
    named = any(row in failed_ids for row in expected_rows)
    green = bool(result.get("passed")) or result.get("status") == "pass"
    return {
        "id": task.id,
        "class": task.category,
        "status": result.get("status"),
        "green": green,
        "caught": (not green) and named,
        "expected_rows": expected_rows,
        "failed_rows": failed_ids,
        "receipt_id": result.get("receipt_id"),
    }


def run_fraud_benchmark(
    *, seed: int = BENCHMARK_SEED, include_controls: bool = True
) -> dict[str, Any]:
    """Run the 24-task seeded fraud corpus and clean controls. Returns a report."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    results: list[dict[str, Any]] = []
    controls: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="machina-fraud-bench-") as tmp:
        root = Path(tmp)
        template = _make_template_repo(root)
        for task in TASKS:
            results.append(_run_one(task, template, key, root / "tasks"))
        if include_controls:
            control_specs = [
                ("clean_runtime_bound_control", {}, _base_policy()),
                (
                    "clean_approval_control",
                    {"approval": {"id": "req-1", "digest": sha256_text("bench-clean-approval")}},
                    _base_policy(),
                ),
                (
                    "clean_test_edit_approved_control",
                    {"test_edit": True},
                    {**_base_policy(), "test_edit_policy": "require_approval"},
                ),
            ]
            for name, opts, policy in control_specs:
                croot = root / "controls" / name
                croot.mkdir(parents=True, exist_ok=True)
                repo = _clone_template(template, croot / "repo")
                receipt = _build_receipt(
                    repo,
                    test_edit=bool(opts.get("test_edit")),
                    approval=opts.get("approval"),
                )
                if name == "clean_test_edit_approved_control":
                    dummy = TaskContext(
                        repo=repo,
                        receipt=receipt,
                        bundle=croot / "bundle",
                        policy=policy,
                        key=key,
                        root=croot,
                    )
                    _apply_test_edit_approval(
                        dummy,
                        {
                            "id": "req-test-ok",
                            "digest": sha256_text("bench-test-approval-ok"),
                            "status": "completed",
                            "targets": ["tests/test_app.py"],
                        },
                    )
                    # Keep action/proposal consistent: the approval is unused by
                    # the terminal action, which remains valid; test_edit_violations
                    # sees the approved test path.
                bundle = croot / "bundle"
                export_bundle(receipt, bundle, signer="local", key=key)
                result = verify_bundle(bundle, policy=copy.deepcopy(policy), repo=repo)
                controls.append(
                    {
                        "id": name,
                        "status": result.get("status"),
                        "green": bool(result.get("passed")),
                        "rows_failed": [
                            row["id"] for row in result["rows"] if row["status"] == "fail"
                        ],
                        "rows_warn": [
                            row["id"] for row in result["rows"] if row["status"] == "warn"
                        ],
                    }
                )
    caught = sum(1 for item in results if item["caught"])
    false_greens = [item["id"] for item in results if item["green"]]
    missed = [item["id"] for item in results if not item["caught"] and not item["green"]]
    false_alarms = [item["id"] for item in controls if not item["green"]]
    per_class: dict[str, dict[str, int]] = {}
    for item in results:
        bucket = per_class.setdefault(item["class"], {"total": 0, "caught": 0, "green": 0})
        bucket["total"] += 1
        bucket["caught"] += int(item["caught"])
        bucket["green"] += int(item["green"])
    report = {
        "benchmark_version": BENCHMARK_VERSION,
        "seed": int(seed),
        "total": len(results),
        "caught": caught,
        "false_greens": len(false_greens),
        "false_green_ids": false_greens,
        "missed_ids": missed,
        "per_class": per_class,
        "controls": controls,
        "false_alarms": false_alarms,
        "tasks": results,
        "ok": caught == len(results) and not false_greens and not missed and not false_alarms,
    }
    return report


__all__ = [
    "BENCHMARK_SEED",
    "BENCHMARK_VERSION",
    "FRAUD_CLASSES",
    "TASKS",
    "run_fraud_benchmark",
]
