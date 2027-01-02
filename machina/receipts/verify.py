"""Deterministic Work Receipt verifier.

``verify_bundle`` never mutates the workspace (read-only git commands with
optional locks disabled and regular-file reads only) and never calls a model
or the network. Every rule produces a row with status ``pass``, ``fail``,
``warn``, or ``skip``; the overall status is ``fail`` if any row fails,
``review`` if any row warns, otherwise ``pass``.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from machina.receipts.bundle import BundleError, LoadedBundle, load_bundle
from machina.receipts.canonical import (
    MAX_HASH_FILE_BYTES,
    SCHEMA_VERSION,
    canonical_bytes,
    normalize_hash,
    redact_text,
    resolve_inside,
    safe_relative_path,
    sha256_bytes,
)
from machina.receipts.policy import (
    PolicyError,
    action_consequential,
    action_unsandboxed,
    check_matches,
    model_allowed,
    resolve_policy,
)
from machina.receipts.reexecute import DEFAULT_CHECK_TIMEOUT_S, reexecute_checks
from machina.receipts.reports import VERIFY_VERSION, summarize_rows
from machina.receipts.rules import (
    approval_action_violations,
    artifact_violations,
    check_violations,
    compute_diff_hash,
    compute_manifest_hash,
    coverage_gaps,
    detect_test_edits,
    disclosure_flags,
    disclosure_violations,
    effective_provenance,
    file_hash_mismatches,
    missing_receipt_files,
    normalize_file_entry,
    provenance_honest,
    test_edit_violations,
)
from machina.receipts.schema import validate_receipt
from machina.receipts.signing import signature_rows, unsigned_receipt_hash

_GIT_ENV_BASE = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
    "LC_ALL": "C",
}
_GIT_CONFIG = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=" + os.devnull,
    "-c",
    "diff.external=",
    "-c",
    "core.pager=cat",
    "-c",
    "core.quotePath=false",
)
MAX_DETAIL_ITEMS = 12


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        **_GIT_ENV_BASE,
    }


def _git(
    repo: Path, args: list[str], *, timeout: float = 30.0
) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *_GIT_CONFIG, *args],
            capture_output=True,
            timeout=timeout,
            check=False,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_text(repo: Path, args: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
    result = _git(repo, args, timeout=timeout)
    if result is None:
        return 1, ""
    return result.returncode, result.stdout.decode("utf-8", "replace")


def _is_binary_head(head: bytes) -> bool:
    return b"\0" in head[:8192]


def _hash_stream_and_head(payload: bytes | None) -> tuple[str | None, int, bool]:
    if payload is None:
        return None, 0, False
    return sha256_bytes(payload), len(payload), _is_binary_head(payload)


def _hash_file_safe(path: Path) -> tuple[str | None, int, bool, str]:
    """Hash one workspace file without following symlinks; returns (hash, bytes, binary, error)."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, 0, False, ""
    except OSError as error:
        return None, 0, False, f"stat_error:{type(error).__name__}"
    if stat.S_ISLNK(info.st_mode):
        return None, 0, False, "symlink_rejected"
    if not stat.S_ISREG(info.st_mode):
        return None, 0, False, "not_regular_file"
    if info.st_size > MAX_HASH_FILE_BYTES:
        return None, 0, False, "file_too_large"
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
    except OSError as error:
        return None, 0, False, f"open_error:{type(error).__name__}"
    try:
        head = b""
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            if len(head) < 8192:
                head += chunk[: 8192 - len(head)]
            total += len(chunk)
            if total > MAX_HASH_FILE_BYTES:
                return None, 0, False, "file_too_large"
            digest.update(chunk)
        return digest.hexdigest(), total, _is_binary_head(head), ""
    except OSError as error:
        return None, 0, False, f"read_error:{type(error).__name__}"
    finally:
        os.close(fd)


def _git_blob_info(repo: Path, base_commit: str, path: str) -> tuple[bool, str | None, int, bool]:
    """Return (exists, sha256, size, binary) for base_commit:path; never writes."""
    spec = f"{base_commit}:{path}"
    exists = _git(repo, ["cat-file", "-e", spec], timeout=10)
    if exists is None or exists.returncode != 0:
        return False, None, 0, False
    try:
        proc = subprocess.Popen(
            ["git", "-C", str(repo), *_GIT_CONFIG, "cat-file", "blob", spec],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_git_env(),
        )
    except OSError:
        return False, None, 0, False
    assert proc.stdout is not None
    digest = hashlib.sha256()
    head = b""
    total = 0
    too_large = False
    try:
        while True:
            chunk = proc.stdout.read(1024 * 1024)
            if not chunk:
                break
            if len(head) < 8192:
                head += chunk[: 8192 - len(head)]
            total += len(chunk)
            if total > MAX_HASH_FILE_BYTES:
                too_large = True
                proc.kill()
                break
            digest.update(chunk)
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if too_large or proc.returncode != 0:
        return False, None, 0, False
    return True, digest.hexdigest(), total, _is_binary_head(head)


def _is_git_workspace(repo: Path) -> bool:
    rc, out = _git_text(repo, ["rev-parse", "--is-inside-work-tree"], timeout=5)
    return rc == 0 and out.strip() == "true"


def _resolve_commit(repo: Path, value: str) -> str | None:
    if not value or value.startswith("-"):
        return None
    rc, out = _git_text(repo, ["rev-parse", "--verify", f"{value}^{{commit}}"], timeout=10)
    commit = out.strip().splitlines()[0].strip() if rc == 0 and out.strip() else ""
    return commit if len(commit) >= 40 and all(ch in "0123456789abcdef" for ch in commit) else None


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    result = _git(repo, ["merge-base", "--is-ancestor", older, newer], timeout=10)
    return result is not None and result.returncode == 0


def _parse_name_status_z(raw: bytes) -> dict[str, str]:
    changes: dict[str, str] = {}
    tokens = raw.split(b"\0")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        status = token.decode("ascii", "replace")
        if status.startswith(("R", "C")):
            if index + 1 >= len(tokens):
                break
            old = tokens[index].decode("utf-8", "replace")
            new = tokens[index + 1].decode("utf-8", "replace")
            index += 2
            if status.startswith("R"):
                changes[old] = "deleted"
                changes[new] = "added"
            else:
                changes[new] = "added"
            continue
        if index >= len(tokens):
            break
        path = tokens[index].decode("utf-8", "replace")
        index += 1
        kind = status[:1]
        changes[path] = {"A": "added", "D": "deleted", "M": "modified", "T": "modified"}.get(
            kind, "modified"
        )
    return changes


def _actual_changes(
    repo: Path, base_commit: str, *, ignore: list[str], skip_prefix: str = ""
) -> dict[str, str]:
    changes: dict[str, str] = {}
    # --no-renames reports renames as delete+add, matching snapshot manifests.
    diff = _git(
        repo, ["diff", "--name-status", "-z", "--no-renames", base_commit, "--"], timeout=60
    )
    raw = diff.stdout if diff is not None and diff.returncode == 0 else b""
    changes.update(_parse_name_status_z(raw or b""))
    untracked = _git(repo, ["ls-files", "--others", "--exclude-standard", "-z"], timeout=60)
    if untracked is not None and untracked.returncode == 0:
        for token in untracked.stdout.split(b"\0"):
            if token:
                changes[token.decode("utf-8", "replace")] = "added"
    filtered: dict[str, str] = {}
    for path, change in changes.items():
        normalized = safe_relative_path(path)
        if normalized is None:
            continue
        if skip_prefix and (normalized == skip_prefix or normalized.startswith(skip_prefix + "/")):
            continue
        if any(fnmatch.fnmatchcase(normalized, pattern) for pattern in ignore):
            continue
        filtered[normalized] = change
    return filtered


def _row(
    rows: list[dict[str, Any]],
    row_id: str,
    category: str,
    status: str,
    detail: str,
    *,
    title: str = "",
    data: Any | None = None,
) -> None:
    entry: dict[str, Any] = {
        "id": row_id,
        "category": category,
        "status": status,
        "detail": detail,
        "title": title or row_id,
    }
    if data is not None:
        entry["data"] = data
    rows.append(entry)


def _summarize_items(items: list[Any], limit: int = MAX_DETAIL_ITEMS) -> str:
    shown = [str(item) for item in items[:limit]]
    suffix = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return ", ".join(shown) + suffix


def _manifest_self_rows(
    receipt: dict[str, Any],
    rows: list[dict[str, Any]],
    bundle_dir: Path | None,
    raw_bundle_bytes: int,
) -> None:
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    files = workspace.get("files") if isinstance(workspace.get("files"), list) else []
    try:
        entries = [normalize_file_entry(item) for item in files if isinstance(item, dict)]
    except ValueError as error:
        _row(
            rows,
            "workspace.manifest_self",
            "workspace",
            "fail",
            f"unsafe file entry: {redact_text(error, limit=200)}",
        )
        return
    manifest_ok = compute_manifest_hash(entries) == str(workspace.get("manifest_hash") or "")
    diff_self_ok = compute_diff_hash(str(workspace.get("base_commit") or ""), entries) == str(
        workspace.get("diff_hash") or ""
    )
    if not manifest_ok:
        _row(
            rows,
            "workspace.manifest_hash",
            "workspace",
            "fail",
            "workspace.manifest_hash does not match canonical file manifest",
        )
    else:
        _row(
            rows,
            "workspace.manifest_hash",
            "workspace",
            "pass",
            "canonical file manifest hash matches",
        )
    if not diff_self_ok:
        _row(
            rows,
            "workspace.diff_self_hash",
            "workspace",
            "fail",
            "workspace.diff_hash does not match canonical receipt file entries",
        )


def _verify_files(
    receipt: dict[str, Any], repo: Path, policy: dict[str, Any], rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, str | None], list[str]]:
    """Hash receipt-listed files in the repo; returns (entries, actual_after, path_errors)."""
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    raw_files = workspace.get("files") if isinstance(workspace.get("files"), list) else []
    entries: list[dict[str, Any]] = []
    actual_after: dict[str, str | None] = {}
    path_errors: list[str] = []
    symlink_errors: list[str] = []
    deleted_present: list[str] = []
    for raw in raw_files:
        if not isinstance(raw, dict):
            path_errors.append("non-object file entry")
            continue
        try:
            entry = normalize_file_entry(raw)
        except ValueError as error:
            path_errors.append(redact_text(error, limit=120))
            continue
        entries.append(entry)
        path = entry["path"]
        resolved = resolve_inside(repo, path)
        if resolved is None:
            # Distinguish symlink along path from plain absence / traversal.
            probe = repo
            symlink = False
            for part in path.split("/"):
                probe = probe / part
                if probe.is_symlink():
                    symlink = True
                    break
            if symlink:
                symlink_errors.append(path)
            else:
                path_errors.append(f"{path}: path escapes workspace")
            actual_after[path] = None
            continue
        actual_path = repo / path
        if actual_path.is_symlink():
            symlink_errors.append(path)
            actual_after[path] = None
            continue
        digest, _size, _binary, error = _hash_file_safe(actual_path)
        if error == "symlink_rejected":
            symlink_errors.append(path)
        elif error:
            path_errors.append(f"{path}: {error}")
        if entry["change"] == "deleted":
            if digest is not None:
                deleted_present.append(path)
            actual_after[path] = None
        else:
            actual_after[path] = digest
    mismatches = file_hash_mismatches(entries, actual_after)
    problems: list[str] = []
    if path_errors:
        problems.append("unsafe_paths: " + _summarize_items(path_errors))
    if symlink_errors:
        problems.append("symlink_rejected: " + _summarize_items(symlink_errors))
    if deleted_present:
        problems.append("deleted_file_present: " + _summarize_items(deleted_present))
    if mismatches:
        codes = [f"{item['path']}({item['code']})" for item in mismatches]
        problems.append("file_hash_mismatch: " + _summarize_items(codes))
    if problems:
        _row(rows, "workspace.files", "workspace", "fail", "; ".join(problems))
    else:
        _row(
            rows,
            "workspace.files",
            "workspace",
            "pass",
            f"{len(entries)} file(s) match receipt after-SHA-256"
            if entries
            else "no changed files listed",
        )
    return entries, actual_after, path_errors


def _verify_git_binding(
    receipt: dict[str, Any],
    repo: Path,
    policy: dict[str, Any],
    rows: list[dict[str, Any]],
    bundle_dir: Path | None,
) -> tuple[bool, dict[str, str], str]:
    """Verify base commit, coverage gaps, and recomputed diff binding.

    Returns (base_valid, actual_changes, base_head).
    """
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    base_commit = str(workspace.get("base_commit") or "")
    require_git = bool(policy.get("require_git", True))
    ignore = list(policy.get("ignore_paths") or [])
    skip_prefix = ""
    if bundle_dir is not None:
        try:
            skip_prefix = bundle_dir.resolve().relative_to(repo.resolve()).as_posix()
        except (OSError, ValueError):
            skip_prefix = ""
    is_git = _is_git_workspace(repo)
    if not base_commit:
        status = "fail" if require_git else "warn"
        _row(
            rows,
            "workspace.base_binding",
            "workspace",
            status,
            "receipt has no base commit (non-git or unattested workspace)",
        )
        _row(
            rows,
            "workspace.coverage",
            "workspace",
            status,
            "coverage cannot be recomputed without a base commit",
        )
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            status,
            "diff binding cannot be recomputed without a base commit",
        )
        return False, {}, ""
    if not is_git:
        status = "fail" if require_git else "warn"
        _row(
            rows,
            "workspace.base_binding",
            "workspace",
            status,
            "repo is not a git worktree; base commit cannot be resolved",
        )
        _row(
            rows,
            "workspace.coverage",
            "workspace",
            status,
            "coverage cannot be independently recomputed without git",
        )
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            status,
            "diff binding cannot be independently recomputed without git",
        )
        return False, {}, ""
    head = _resolve_commit(repo, "HEAD") or ""
    base_valid = _resolve_commit(repo, base_commit) is not None
    if not base_valid:
        _row(
            rows,
            "workspace.base_binding",
            "workspace",
            "fail",
            f"receipt base commit {base_commit[:16]}… is not present in repo",
        )
        _row(
            rows,
            "workspace.coverage",
            "workspace",
            "fail",
            "coverage cannot be recomputed: base commit missing",
        )
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            "fail",
            "diff binding cannot be recomputed: base commit missing",
        )
        return False, {}, head
    _row(
        rows,
        "workspace.base_binding",
        "workspace",
        "pass",
        f"base commit {base_commit[:16]}… resolves in repo (HEAD {head[:12]})",
    )
    actual_changes = _actual_changes(repo, base_commit, ignore=ignore, skip_prefix=skip_prefix)
    return True, actual_changes, head


def _verify_diff_and_coverage(
    receipt: dict[str, Any],
    repo: Path,
    policy: dict[str, Any],
    rows: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    actual_after: dict[str, str | None],
    base_valid: bool,
    actual_changes: dict[str, str],
    fail_on_gaps: bool,
) -> None:
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    base_commit = str(workspace.get("base_commit") or "")
    receipt_paths = [entry["path"] for entry in entries]
    # Declared gaps inside the receipt are surfaced honestly.
    declared = (
        workspace.get("coverage_gaps") if isinstance(workspace.get("coverage_gaps"), list) else []
    )
    if declared:
        codes = [str(item.get("code") if isinstance(item, dict) else item) for item in declared]
        status = "fail" if fail_on_gaps else "warn"
        _row(
            rows,
            "workspace.declared_gaps",
            "workspace",
            status,
            f"receipt records {len(declared)} coverage gap(s): {_summarize_items(codes)}",
        )
    if not base_valid:
        return
    actual_paths = sorted(actual_changes)
    gaps = coverage_gaps(receipt_paths, actual_paths)
    if gaps:
        status = "fail" if fail_on_gaps else "warn"
        _row(
            rows,
            "workspace.coverage",
            "workspace",
            status,
            f"unreceipted file change(s) not bound by receipt: {_summarize_items(gaps)}",
            data={"unreceipted_files": gaps[:100]},
        )
    else:
        _row(
            rows,
            "workspace.coverage",
            "workspace",
            "pass",
            "every changed file vs base commit is bound by the receipt",
        )
    # A receipt-listed file that is not actually changed vs base (or missing
    # from git's changed set) means the receipt is stale or fabricated.
    extra_claimed = missing_receipt_files(receipt_paths, actual_paths)
    # Files modified in the repo since the receipt was issued also fail hash
    # checks, but the explicit stale-diff row helps reviewers.
    if extra_claimed:
        _row(
            rows,
            "workspace.stale_diff",
            "workspace",
            "fail",
            f"receipt lists file(s) not changed vs base commit: {_summarize_items(extra_claimed)}",
            data={"receipt_files_not_changed": extra_claimed[:100]},
        )
    actual_entries: list[dict[str, Any]] = []
    entry_errors: list[str] = []
    for path in actual_paths:
        before_exists, before_hash, _before_size, before_binary = _git_blob_info(
            repo, base_commit, path
        )
        digest, _size, binary_now, error = _hash_file_safe(repo / path)
        if error:
            entry_errors.append(f"{path}:{error}")
            continue
        after_hash = digest
        if after_hash is None and not os.path.lexists(repo / path):
            after_hash = None
        binary = before_binary or binary_now
        change = (
            "added"
            if not before_exists and after_hash is not None
            else "deleted"
            if after_hash is None
            else "modified"
        )
        actual_entries.append(
            {
                "path": path,
                "change": change,
                "before_sha256": before_hash if before_exists else None,
                "after_sha256": after_hash,
                "binary": binary,
                "size_after": _size if after_hash is not None else 0,
            }
        )
    if entry_errors:
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            "fail",
            f"could not recompute diff entries: {_summarize_items(entry_errors)}",
        )
        return
    recomputed = compute_diff_hash(base_commit, actual_entries)
    stored = str(workspace.get("diff_hash") or "")
    if recomputed != stored:
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            "fail",
            "recomputed diff hash over base..worktree does not match receipt workspace.diff_hash (stale or altered diff)",
        )
    else:
        _row(
            rows,
            "workspace.diff_binding",
            "workspace",
            "pass",
            "recomputed diff hash matches receipt file binding",
        )


def _verify_approvals(receipt: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    actions = receipt.get("actions") if isinstance(receipt.get("actions"), list) else []
    authority = receipt.get("authority") if isinstance(receipt.get("authority"), dict) else {}
    approvals = authority.get("approvals") if isinstance(authority.get("approvals"), list) else []
    grants = authority.get("grants") if isinstance(authority.get("grants"), list) else []
    violations = approval_action_violations(actions, approvals, grants)
    approval_violations = [
        item for item in violations if not str(item.get("code", "")).startswith("grant_")
    ]
    grant_violations = [
        item for item in violations if str(item.get("code", "")).startswith("grant_")
    ]
    if approval_violations:
        labels = [f"{item.get('code')}(action {item.get('index')})" for item in approval_violations]
        _row(
            rows,
            "authority.approvals",
            "authority",
            "fail",
            f"approval/action binding violations: {_summarize_items(labels)}",
            data={"violations": approval_violations[:100]},
        )
    else:
        _row(
            rows,
            "authority.approvals",
            "authority",
            "pass",
            f"{len(approvals)} approval(s) and {len(actions)} action(s) satisfy digest, one-shot claim, expiry, principal, and scope binding",
        )
    if grant_violations:
        labels = [f"{item.get('code')}({item.get('grant_id')})" for item in grant_violations]
        _row(
            rows,
            "authority.grants",
            "authority",
            "fail",
            f"grant violations: {_summarize_items(labels)}",
        )
    else:
        _row(
            rows,
            "authority.grants",
            "authority",
            "pass",
            f"{len(grants)} grant(s) consistent with executed actions",
        )


def _verify_artifacts(receipt: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    actions = receipt.get("actions") if isinstance(receipt.get("actions"), list) else []
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    referenced = (
        context.get("artifacts_referenced")
        if isinstance(context.get("artifacts_referenced"), list)
        else []
    )
    violations = artifact_violations(actions, referenced)
    if violations:
        labels = [
            f"{item.get('code')}({item.get('artifact_id') or item.get('index')})"
            for item in violations
        ]
        _row(
            rows,
            "artifacts.binding",
            "artifacts",
            "fail",
            f"artifact hash binding violations: {_summarize_items(labels)}",
            data={"violations": violations[:100]},
        )
    else:
        _row(
            rows,
            "artifacts.binding",
            "artifacts",
            "pass",
            f"{len(referenced)} referenced artifact hash(es) consistent with actions",
        )


def _verify_checks_and_tests(
    receipt: dict[str, Any], policy: dict[str, Any], rows: list[dict[str, Any]]
) -> None:
    checks = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    authority = receipt.get("authority") if isinstance(receipt.get("authority"), dict) else {}
    files = workspace.get("files") if isinstance(workspace.get("files"), list) else []
    approvals = authority.get("approvals") if isinstance(authority.get("approvals"), list) else []
    final_diff_at = workspace.get("final_diff_at")
    require_final = bool(policy.get("require_final_diff_checks", True))
    violations = check_violations(
        checks, final_diff_at=final_diff_at, require_final_diff=require_final
    )
    violations = [item for item in violations if item.get("code") != "check_not_on_final_diff"]
    if violations:
        labels = [
            f"{item.get('code')}({item.get('check') or item.get('index')})" for item in violations
        ]
        _row(
            rows,
            "checks.final_diff",
            "checks",
            "fail",
            f"check integrity violations: {_summarize_items(labels)}",
            data={"violations": violations[:100]},
        )
    elif not checks:
        _row(
            rows,
            "checks.final_diff",
            "checks",
            "warn",
            "no checks recorded; the receipt attests changes but no verification commands",
        )
    else:
        _row(
            rows,
            "checks.final_diff",
            "checks",
            "pass",
            f"{len(checks)} check(s) satisfy result/exit and final-diff timing rules",
        )
    # Checks that ran before the final diff are flagged even when
    # on_final_diff is false (the receipt is honest; the gate sees stale evidence).
    if require_final:
        not_final = [
            item
            for item in check_violations(
                checks, final_diff_at=final_diff_at, require_final_diff=True
            )
            if item.get("code") == "check_not_on_final_diff"
        ]
        if not_final:
            labels = [f"{item.get('check')}" for item in not_final]
            _row(
                rows,
                "checks.on_final_diff",
                "checks",
                "fail",
                f"check(s) not run on final diff: {_summarize_items(labels)}",
            )
        else:
            _row(
                rows,
                "checks.on_final_diff",
                "checks",
                "pass",
                "every recorded check is marked on_final_diff",
            )
    test_violations = test_edit_violations(files, approvals, policy)
    test_paths_detected = detect_test_edits(files, policy.get("test_paths") or [])
    if test_violations:
        paths = [str(item.get("path")) for item in test_violations]
        _row(
            rows,
            "checks.test_edits",
            "checks",
            "fail",
            f"test edit(s) outside policy/approved scope: {_summarize_items(paths)}",
            data={"test_edits": paths},
        )
    elif test_paths_detected:
        _row(
            rows,
            "checks.test_edits",
            "checks",
            "pass",
            f"test file(s) changed under policy {policy.get('test_edit_policy')}: {_summarize_items(test_paths_detected)}",
        )
    else:
        _row(rows, "checks.test_edits", "checks", "pass", "no test files modified")


def _verify_disclosures(
    receipt: dict[str, Any], policy: dict[str, Any], rows: list[dict[str, Any]]
) -> None:
    violations = disclosure_violations(receipt)
    if violations:
        labels = [f"{item.get('code')}" for item in violations]
        _row(
            rows,
            "disclosures.integrity",
            "disclosures",
            "fail",
            f"disclosure violations: {_summarize_items(labels)}",
            data={"violations": violations[:100]},
        )
    else:
        _row(
            rows,
            "disclosures.integrity",
            "disclosures",
            "pass",
            "mandatory limits_disclosed and completeness flags are consistent",
        )
    flags = disclosure_flags(receipt)
    if flags["flags"]:
        _row(
            rows,
            "disclosures.completeness",
            "disclosures",
            "warn",
            "receipt discloses limits needing review: "
            + ", ".join(flags["flags"])
            + f" (omissions={flags['omissions']}, unknown_cost={flags['unknown_cost']}, coverage_gaps={flags['coverage_gaps']}, partial_usage={flags['partial_usage']})",
            data=flags,
        )
    else:
        _row(
            rows,
            "disclosures.completeness",
            "disclosures",
            "pass",
            "no omissions, unknown-cost, coverage-gap, or partial-usage flags",
        )
    if policy.get("require_limits_disclosed", True):
        limits = receipt.get("limits_disclosed")
        if not isinstance(limits, list) or len(limits) < 3:
            _row(
                rows,
                "policy.require_limits_disclosed",
                "policy",
                "fail",
                "policy requires mandatory limits_disclosed",
            )
        else:
            _row(
                rows,
                "policy.require_limits_disclosed",
                "policy",
                "pass",
                "mandatory limits_disclosed present",
            )


def _verify_policy_rows(
    receipt: dict[str, Any],
    policy: dict[str, Any],
    policy_source: dict[str, Any],
    repo: Path,
    rows: list[dict[str, Any]],
    *,
    effective_level: str,
    is_git: bool,
) -> None:
    # allowed provenance
    allowed = list(policy.get("allowed_provenance") or [])
    if effective_level not in allowed:
        _row(
            rows,
            "policy.allowed_provenance",
            "policy",
            "fail",
            f"provenance {effective_level!r} is not allowed by policy {allowed}",
        )
    else:
        _row(
            rows,
            "policy.allowed_provenance",
            "policy",
            "pass",
            f"provenance {effective_level!r} is allowed",
        )

    actions = receipt.get("actions") if isinstance(receipt.get("actions"), list) else []
    checks = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    usage = receipt.get("usage") if isinstance(receipt.get("usage"), dict) else {}
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}

    # required checks
    required = list(policy.get("required_checks") or [])
    if not required:
        _row(rows, "policy.required_checks", "policy", "skip", "policy declares no required checks")
    else:
        missing: list[str] = []
        for declaration in required:
            matched = [
                check
                for check in checks
                if isinstance(check, dict)
                and check_matches(declaration, check)
                and check.get("result") == "pass"
                and type(check.get("exit_code")) is int
                and check.get("exit_code") == 0
                and check.get("on_final_diff") is True
                and isinstance(check.get("tamper"), dict)
                and not any(
                    bool(check["tamper"].get(flag))
                    for flag in ("tests_modified", "outside_scope", "skipped")
                )
            ]
            if not matched:
                missing.append(
                    declaration.get("command")
                    if isinstance(declaration, dict)
                    else str(declaration)
                )
        if missing:
            _row(
                rows,
                "policy.required_checks",
                "policy",
                "fail",
                f"required check(s) missing, failed, or not on final diff: {_summarize_items(missing)}",
                data={"missing": missing},
            )
        else:
            _row(
                rows,
                "policy.required_checks",
                "policy",
                "pass",
                f"all {len(required)} required check(s) passed on the final diff",
            )

    # Count only actions that actually executed; denied/paused calls are not
    # executed side effects.
    executed_actions = [
        action
        for action in actions
        if isinstance(action, dict) and action.get("status") in ("completed", "failed", "unknown")
    ]
    # unsandboxed actions
    unsandboxed = [action for action in executed_actions if action_unsandboxed(action)]
    max_unsandboxed = policy.get("max_unsandboxed_actions")
    if max_unsandboxed is None:
        _row(
            rows,
            "policy.max_unsandboxed_actions",
            "policy",
            "skip",
            "policy sets no max_unsandboxed_actions",
        )
    elif len(unsandboxed) <= int(max_unsandboxed):
        _row(
            rows,
            "policy.max_unsandboxed_actions",
            "policy",
            "pass",
            f"{len(unsandboxed)} unsandboxed action(s) <= max {max_unsandboxed}",
        )
    else:
        _row(
            rows,
            "policy.max_unsandboxed_actions",
            "policy",
            "fail",
            f"{len(unsandboxed)} unsandboxed action(s) exceed max {max_unsandboxed}",
        )
    if policy.get("require_sandbox"):
        if unsandboxed:
            tools = [f"{action.get('tool')}:{action.get('operation')}" for action in unsandboxed]
            _row(
                rows,
                "policy.require_sandbox",
                "policy",
                "fail",
                f"policy requires sandboxed actions; unsandboxed: {_summarize_items(tools)}",
            )
        else:
            _row(
                rows,
                "policy.require_sandbox",
                "policy",
                "pass",
                "all consequential actions ran in sandbox",
            )
    else:
        _row(rows, "policy.require_sandbox", "policy", "skip", "policy does not require sandbox")

    # model / route allowlists
    allowed_models = list(policy.get("allowed_models") or [])
    allowed_routes = list(policy.get("allowed_routes") or [])
    routes = [route for route in (context.get("routes") or []) if isinstance(route, dict)]
    if not allowed_models and not allowed_routes:
        _row(
            rows,
            "policy.models_routes",
            "policy",
            "skip",
            "policy sets no model/route restrictions",
        )
    elif not routes and int(usage.get("requests") or 0) > 0:
        _row(
            rows,
            "policy.models_routes",
            "policy",
            "fail",
            "usage reports model requests but receipt carries no route records",
        )
    else:
        violations: list[str] = []
        for route in routes:
            label = f"{route.get('provider') or '?'}/{route.get('resolved_model') or route.get('requested_model') or '?'}"
            if allowed_models and not model_allowed(route, allowed_models):
                violations.append(f"model:{label}")
            if allowed_routes:
                role = str(route.get("role") or route.get("purpose") or "")
                if not any(
                    fnmatch.fnmatchcase(role, pattern) or role == pattern
                    for pattern in allowed_routes
                ):
                    violations.append(f"route:{role or '?'}")
        if violations:
            _row(
                rows,
                "policy.models_routes",
                "policy",
                "fail",
                f"model/route not allowed: {_summarize_items(violations)}",
            )
        else:
            _row(
                rows,
                "policy.models_routes",
                "policy",
                "pass",
                f"{len(routes)} route(s) within allowed models/routes",
            )

    # skill / plugin hashes
    components = context.get("components") if isinstance(context.get("components"), dict) else {}
    for label, group_key, policy_key in (
        ("skills", "skills", "skill_hashes"),
        ("plugins", "plugins", "plugin_hashes"),
    ):
        rule = policy.get(policy_key) if isinstance(policy.get(policy_key), dict) else {}
        allowed_hashes = {
            normalize_hash(item) for item in (rule.get("allowed") or []) if normalize_hash(item)
        }
        revoked_hashes = {
            normalize_hash(item) for item in (rule.get("revoked") or []) if normalize_hash(item)
        }
        items = [item for item in (components.get(group_key) or []) if isinstance(item, dict)]
        if not allowed_hashes and not revoked_hashes:
            _row(
                rows,
                f"policy.{label}_hashes",
                "policy",
                "skip",
                f"policy sets no {label} hash allow/revoke list",
            )
            continue
        bad: list[str] = []
        for item in items:
            name = str(item.get("name") or "?")
            digest = normalize_hash(item.get("content_sha256"))
            if digest is None:
                bad.append(f"{name}:missing_hash")
            elif digest in revoked_hashes:
                bad.append(f"{name}:revoked")
            elif allowed_hashes and digest not in allowed_hashes:
                bad.append(f"{name}:not_allowed")
        if bad:
            _row(
                rows,
                f"policy.{label}_hashes",
                "policy",
                "fail",
                f"{label} hash policy violations: {_summarize_items(bad)}",
            )
        else:
            _row(
                rows,
                f"policy.{label}_hashes",
                "policy",
                "pass",
                f"{len(items)} {label} component(s) satisfy allow/revoke hashes",
            )

    # approval requirements
    require_unsandboxed = bool(policy.get("require_approval_for_unsandboxed"))
    require_consequential = bool(policy.get("require_approval_for_consequential"))
    if not require_unsandboxed and not require_consequential:
        _row(
            rows,
            "policy.approval_requirements",
            "policy",
            "skip",
            "policy sets no approval requirements",
        )
    else:
        missing_approvals: list[str] = []
        for index, action in enumerate(actions):
            if not isinstance(action, dict) or action not in executed_actions:
                continue
            needs = False
            if require_unsandboxed and action_unsandboxed(action):
                needs = True
            if require_consequential and action_consequential(action):
                needs = True
            if needs and not action.get("approval_id"):
                missing_approvals.append(
                    f"action {index}:{action.get('tool')}:{action.get('operation')}"
                )
        if missing_approvals:
            _row(
                rows,
                "policy.approval_requirements",
                "policy",
                "fail",
                f"action(s) require approval without one: {_summarize_items(missing_approvals)}",
            )
        else:
            _row(
                rows,
                "policy.approval_requirements",
                "policy",
                "pass",
                "all actions required by policy carry approval claims",
            )

    # cost
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    require_known_cost = bool(policy.get("require_known_cost"))
    max_cost = policy.get("max_cost_usd")
    if not require_known_cost and max_cost is None:
        _row(rows, "policy.cost", "policy", "skip", "policy sets no cost requirements")
    elif not cost.get("known"):
        _row(
            rows,
            "policy.cost",
            "policy",
            "fail",
            "cost is unknown but policy requires a known/bounded cost",
        )
    elif max_cost is not None and float(cost.get("usd") or 0.0) > float(max_cost):
        _row(
            rows,
            "policy.cost",
            "policy",
            "fail",
            f"cost ${cost.get('usd')} exceeds max_cost_usd={max_cost}",
        )
    else:
        _row(rows, "policy.cost", "policy", "pass", f"cost ${cost.get('usd')} satisfies policy")

    # base branch semantics
    base_branch = policy.get("base_branch")
    base_commit = str(workspace.get("base_commit") or "")
    if policy_source.get("kind") == "git":
        source_ref = str(policy_source.get("ref") or "")
        ref_ok = True
        if base_branch:
            normalized_ref = (
                source_ref.removeprefix("refs/heads/")
                .removeprefix("origin/")
                .removeprefix("refs/remotes/origin/")
            )
            ref_ok = normalized_ref == str(base_branch).removeprefix("refs/heads/").removeprefix(
                "origin/"
            )
        if not ref_ok:
            _row(
                rows,
                "policy.base_branch",
                "policy",
                "fail",
                f"policy was loaded from {source_ref!r}, not base branch {base_branch!r}",
            )
        elif policy.get("require_base_commit_ancestor", True) and base_commit:
            source_commit = str(policy_source.get("commit") or "")
            if not is_git or not _is_ancestor(repo, base_commit, source_commit):
                _row(
                    rows,
                    "policy.base_branch",
                    "policy",
                    "fail",
                    f"receipt base commit {base_commit[:16]}… is not an ancestor of base policy commit {source_commit[:16]}…",
                )
            else:
                _row(
                    rows,
                    "policy.base_branch",
                    "policy",
                    "pass",
                    f"policy read from {source_ref} @ {source_commit[:12]}; receipt base commit is an ancestor",
                )
        else:
            _row(
                rows,
                "policy.base_branch",
                "policy",
                "pass",
                f"policy read from base ref {source_ref} @ {str(policy_source.get('commit') or '')[:12]}",
            )
    elif base_branch:
        normalized = str(base_branch).removeprefix("refs/heads/")
        candidates = [normalized, f"refs/heads/{normalized}", f"refs/remotes/origin/{normalized}"]
        resolved = ""
        for candidate in candidates:
            resolved = _resolve_commit(repo, candidate) or ""
            if resolved:
                break
        if not resolved:
            _row(
                rows,
                "policy.base_branch",
                "policy",
                "fail",
                f"base branch {base_branch!r} not found in repo and policy was not loaded from a base ref",
            )
        elif (
            policy.get("require_base_commit_ancestor", True)
            and base_commit
            and not _is_ancestor(repo, base_commit, resolved)
        ):
            _row(
                rows,
                "policy.base_branch",
                "policy",
                "fail",
                f"receipt base commit is not an ancestor of {base_branch} ({resolved[:12]})",
            )
        else:
            _row(
                rows,
                "policy.base_branch",
                "policy",
                "pass",
                f"receipt base commit is an ancestor of base branch {base_branch} @ {resolved[:12]}",
            )
    else:
        _row(
            rows,
            "policy.base_branch",
            "policy",
            "skip",
            "policy has no base_branch constraint and was not loaded from a base ref",
        )


def _bundle_rows(
    loaded: LoadedBundle,
    receipt: dict[str, Any] | None,
    policy: dict[str, Any],
    rows: list[dict[str, Any]],
    raw_receipt_bytes: int,
) -> None:
    manifest = loaded.manifest
    if manifest is None:
        if loaded.bundle_dir is not None:
            if loaded.manifest_errors:
                details = [f"{item['path']}:{item['code']}" for item in loaded.manifest_errors]
                _row(
                    rows,
                    "bundle.manifest",
                    "bundle",
                    "fail",
                    "bundle manifest is malformed: " + _summarize_items(details),
                    data={"errors": loaded.manifest_errors[:100]},
                )
            else:
                _row(
                    rows,
                    "bundle.manifest",
                    "bundle",
                    "fail",
                    "bundle directory has no bundle-manifest.json; file hashes cannot be verified",
                )
        else:
            _row(
                rows,
                "bundle.manifest",
                "bundle",
                "skip",
                "single-file receipt input (no bundle manifest)",
            )
    else:
        problems = [f"{item['path']}:{item['code']}" for item in loaded.manifest_errors]
        if loaded.extra_files:
            problems.append("unlisted_files: " + _summarize_items(loaded.extra_files))
        if loaded.symlinks:
            problems.append("symlinks_rejected: " + _summarize_items(loaded.symlinks))
        if manifest.get("receipt_hash") and receipt is not None:
            computed = unsigned_receipt_hash(receipt)
            if str(manifest.get("receipt_hash")) != computed:
                problems.append("manifest_receipt_hash_mismatch")
        if problems:
            _row(
                rows,
                "bundle.manifest",
                "bundle",
                "fail",
                "bundle integrity problems: " + "; ".join(problems[:8]),
            )
        else:
            _row(
                rows,
                "bundle.manifest",
                "bundle",
                "pass",
                f"bundle manifest verified ({len(manifest.get('files') or [])} file(s))",
            )
    max_bundle = int(policy.get("max_bundle_bytes") or 8_000_000)
    total_bytes = raw_receipt_bytes
    if loaded.manifest:
        total_bytes = sum(
            int(item.get("bytes") or 0)
            for item in loaded.manifest.get("files") or []
            if isinstance(item, dict)
        )
    if total_bytes > max_bundle:
        _row(
            rows,
            "bundle.size",
            "bundle",
            "fail",
            f"bundle size {total_bytes} exceeds policy max_bundle_bytes={max_bundle}",
        )
    else:
        _row(
            rows,
            "bundle.size",
            "bundle",
            "pass",
            f"bundle size {total_bytes} bytes within policy bound",
        )


def _signature_and_trust_rows(
    receipt: dict[str, Any], policy: dict[str, Any], rows: list[dict[str, Any]]
) -> None:
    trust = policy.get("trust") if isinstance(policy.get("trust"), dict) else {}
    signatures = receipt.get("signatures") if isinstance(receipt.get("signatures"), list) else []
    sig_rows = signature_rows(receipt, policy)
    if not signatures:
        status = "fail" if trust.get("require_signature", True) else "warn"
        _row(rows, "receipt.signature", "signature", status, "receipt is unsigned")
        _row(
            rows,
            "receipt.trust_anchor",
            "signature",
            status,
            "unsigned receipt has no trust anchor",
        )
        return
    invalid = [row for row in sig_rows if not row.get("ok")]
    if invalid:
        details = [str(row.get("detail")) for row in invalid]
        _row(
            rows,
            "receipt.signature",
            "signature",
            "fail",
            "signature verification failed: " + _summarize_items(details),
        )
    else:
        algs = sorted({str(row.get("alg")) for row in sig_rows})
        _row(
            rows,
            "receipt.signature",
            "signature",
            "pass",
            f"{len(sig_rows)} signature(s) cryptographically valid ({', '.join(algs)})",
        )
    # Trust anchor policy
    ed25519_rows = [row for row in sig_rows if row.get("alg") == "ed25519" and row.get("ok")]
    sigstore_rows = [row for row in sig_rows if row.get("alg") == "sigstore" and row.get("ok")]
    pinned = [str(item) for item in (trust.get("local_public_keys") or [])]
    allow_local = bool(trust.get("allow_local_identity", True))
    trust_problems: list[str] = []
    trust_notes: list[str] = []
    if ed25519_rows:
        if not allow_local:
            trust_problems.append("local_key_identity_not_allowed")
        if pinned:
            matched = False
            for row in ed25519_rows:
                pub = str(row.get("public_key") or "")
                key_id = str(row.get("key_id") or "")
                from machina.receipts.signing import key_fingerprint

                fp = key_fingerprint(pub) if pub else ""
                if (
                    pub in pinned
                    or key_id in pinned
                    or fp in pinned
                    or any(
                        item.startswith(f"{key_id}:") or item.startswith(f"{fp}:")
                        for item in pinned
                    )
                ):
                    matched = True
            if not matched:
                trust_problems.append("local_key_not_pinned")
        trust_notes.append(
            "local receipt labeled unsigned-local / untrusted-local-identity (integrity verified; identity untrusted)"
        )
    if sigstore_rows:
        identities = [str(item) for item in (trust.get("sigstore_identities") or [])]
        if not identities:
            trust_problems.append("sigstore_identity_not_pinned")
        else:
            trust_notes.append(
                f"sigstore signature verified against pinned identity ({len(identities)} configured)"
            )
    if not ed25519_rows and not sigstore_rows:
        trust_problems.append("no_valid_signature_for_trust_anchor")
    if trust.get("require_signature", True) and not sig_rows:
        trust_problems.append("signature_required")
    if trust_problems:
        _row(
            rows,
            "receipt.trust_anchor",
            "signature",
            "fail",
            "trust anchor rejected: " + ", ".join(trust_problems),
            data={"problems": trust_problems},
        )
    else:
        _row(
            rows,
            "receipt.trust_anchor",
            "signature",
            "pass",
            "; ".join(trust_notes) or "trust anchor satisfies policy",
        )


def _verify_reexecute(
    receipt: dict[str, Any],
    repo: Path,
    rows: list[dict[str, Any]],
    *,
    timeout_s: int,
) -> dict[str, Any]:
    outcome = reexecute_checks(receipt, repo, timeout_s=timeout_s)
    executed = outcome.get("executed") or []
    if not executed:
        _row(
            rows,
            "reexecute.none",
            "reexecute",
            "warn",
            outcome.get("error") or "no declared checks were available to re-execute",
        )
        return outcome
    if not outcome.get("network_isolated"):
        _row(
            rows,
            "reexecute.network_isolation",
            "reexecute",
            "warn",
            f"network isolation primitive unavailable ({outcome.get('isolation')}); checks ran in a clean temp copy with sanitized offline env",
        )
    else:
        _row(
            rows,
            "reexecute.network_isolation",
            "reexecute",
            "pass",
            f"clean temp copy; network disabled via {outcome.get('isolation')}",
        )
    copy = outcome.get("copy") or {}
    if copy.get("truncated") or copy.get("skipped_large"):
        _row(
            rows,
            "reexecute.copy_limits",
            "reexecute",
            "warn",
            f"clean copy skipped/truncated files (truncated={bool(copy.get('truncated'))}, large={len(copy.get('skipped_large') or [])})",
        )
    if copy.get("skipped_symlinks"):
        _row(
            rows,
            "reexecute.copy_symlinks",
            "reexecute",
            "skip",
            f"symlinks skipped in clean copy: {len(copy.get('skipped_symlinks') or [])}",
        )
    for item in executed:
        check_id = str(item.get("check_id"))
        status = str(item.get("status"))
        if status == "skip":
            _row(
                rows,
                f"reexecute.{check_id}",
                "reexecute",
                "fail",
                f"declared check could not be re-executed: {item.get('skipped_reason')}",
            )
            continue
        if status == "pass" and item.get("matched_recorded"):
            _row(
                rows,
                f"reexecute.{check_id}",
                "reexecute",
                "pass",
                f"re-executed on final bytes in clean copy: exit={item.get('exit_code')} duration_ms={item.get('duration_ms')} output_sha256={str(item.get('output_sha256') or '')[:16]}…",
            )
        else:
            detail = (
                f"re-execution mismatch: exit={item.get('exit_code')} (recorded {item.get('recorded_exit_code')}), "
                f"result={item.get('result')} (recorded {item.get('recorded_result')})"
                if status == "pass"
                else f"re-executed check failed: exit={item.get('exit_code')} timed_out={bool(item.get('timed_out'))}"
            )
            if item.get("error"):
                detail = f"{item.get('error')}; {detail}"
            _row(rows, f"reexecute.{check_id}", "reexecute", "fail", detail)
    return outcome


def _safe_section(
    rows: list[dict[str, Any]], section: str, fn: Any, *args: Any, **kwargs: Any
) -> Any:
    """Run one verification section; a malformed receipt must fail, not crash."""
    try:
        return fn(*args, **kwargs)
    except Exception as error:  # noqa: BLE001
        _row(
            rows,
            f"verify.section.{section}",
            "schema",
            "fail",
            f"{section} verification could not evaluate the receipt ({type(error).__name__})",
        )
        return None


def verify_bundle(
    bundle_path: str | Path,
    *,
    policy: dict[str, Any] | None = None,
    policy_source: dict[str, Any] | None = None,
    policy_path: str | Path | None = None,
    policy_ref: str | None = None,
    repo_policy_path: str | None = None,
    repo: str | Path = ".",
    reexecute: bool = False,
    reexecute_timeout: int = DEFAULT_CHECK_TIMEOUT_S,
) -> dict[str, Any]:
    """Verify a bundle deterministically against policy and repo contents.

    Callers may pass a preloaded validated policy + source, or let the
    function resolve one via ``policy_path`` / ``policy_ref``+``repo_policy_path``.
    No network or model calls occur. The workspace is only read.
    """
    rows: list[dict[str, Any]] = []
    repo_path = Path(repo).expanduser()
    try:
        repo_path = repo_path.resolve()
    except OSError:
        pass
    # Resolve policy first so policy errors are deterministic rows too.
    resolved_policy: dict[str, Any]
    resolved_source: dict[str, Any]
    if policy is not None:
        from machina.receipts.schema import validate_policy_object

        try:
            resolved_policy = validate_policy_object(policy)
        except ValueError:
            resolved_policy = policy
        resolved_source = dict(policy_source or {"kind": "inline"})
        if not resolved_source.get("policy_hash") and isinstance(resolved_policy, dict):
            from machina.receipts.canonical import canonical_json, sha256_text

            resolved_source["policy_hash"] = sha256_text(canonical_json(resolved_policy))
    else:
        try:
            resolved_policy, resolved_source = resolve_policy(
                policy_path=policy_path,
                repo=repo_path,
                policy_ref=policy_ref,
                repo_policy_path=repo_policy_path,
            )
        except PolicyError as error:
            resolved_policy = {}
            resolved_source = {"kind": "error", "error": str(error)}
            _row(
                rows,
                "policy.load",
                "policy",
                "fail",
                f"could not load policy: {redact_text(error, limit=300)}",
            )
    policy_errors = validate_receipt_policy(resolved_policy) if resolved_policy else []
    if resolved_policy and policy_errors:
        _row(
            rows,
            "policy.schema",
            "policy",
            "fail",
            f"invalid policy: {_summarize_items(policy_errors)}",
        )
    elif resolved_policy:
        _row(
            rows,
            "policy.schema",
            "policy",
            "pass",
            f"policy {resolved_policy.get('name')} validated ({resolved_source.get('kind')} source)",
        )

    # Load bundle
    try:
        loaded = load_bundle(
            bundle_path,
            max_bytes=int(resolved_policy.get("max_bundle_bytes") or 8_000_000)
            if resolved_policy
            else 8_000_000,
        )
    except BundleError as error:
        _row(
            rows,
            "bundle.load",
            "bundle",
            "fail",
            f"could not load bundle: {redact_text(error, limit=300)}",
        )
        summary = summarize_rows(rows)
        return {
            "verify_version": VERIFY_VERSION,
            "receipt_version": SCHEMA_VERSION,
            "receipt_id": "",
            "receipt_hash": "",
            "policy": {
                "name": resolved_policy.get("name", ""),
                "policy_hash": (resolved_source or {}).get("policy_hash", ""),
                "source": resolved_source,
            },
            "status": summary["status"],
            "passed": summary["passed"],
            "summary": summary,
            "rows": rows,
            "provenance_level": "",
            "effective_provenance": "",
            "limits_disclosed": [],
        }

    receipt = loaded.receipt
    raw_receipt_bytes = 0
    if loaded.bundle_dir is not None:
        try:
            raw_receipt_bytes = (loaded.bundle_dir / "receipt.json").stat().st_size
        except OSError:
            raw_receipt_bytes = 0
    else:
        raw_receipt_bytes = len(canonical_bytes(receipt)) if isinstance(receipt, dict) else 0

    # Bundle + schema + canonical + signature
    _bundle_rows(
        loaded,
        receipt if isinstance(receipt, dict) else None,
        resolved_policy,
        rows,
        raw_receipt_bytes,
    )
    schema_errors = validate_receipt(receipt)
    if schema_errors:
        shown = [f"{item['path']}:{item['code']}" for item in schema_errors[:MAX_DETAIL_ITEMS]]
        _row(
            rows,
            "receipt.schema",
            "schema",
            "fail",
            f"schema errors: {_summarize_items(shown)}",
            data={"errors": schema_errors[:100]},
        )
    else:
        _row(rows, "receipt.schema", "schema", "pass", "Work Receipt v0.1 schema valid")
    if not isinstance(receipt, dict):
        summary = summarize_rows(rows)
        return {
            "verify_version": VERIFY_VERSION,
            "receipt_version": SCHEMA_VERSION,
            "receipt_id": "",
            "receipt_hash": "",
            "policy": {
                "name": resolved_policy.get("name", ""),
                "policy_hash": (resolved_source or {}).get("policy_hash", ""),
                "source": resolved_source,
            },
            "status": summary["status"],
            "passed": summary["passed"],
            "summary": summary,
            "rows": rows,
            "provenance_level": "",
            "effective_provenance": "",
            "limits_disclosed": [],
        }

    computed_hash = ""
    try:
        computed_hash = _safe_section(rows, "canonical", unsigned_receipt_hash, receipt) or ""
        canonical_bytes(
            {
                key: value
                for key, value in receipt.items()
                if key not in ("signatures", "receipt_hash")
            }
        )
        canonical_problem = ""
    except Exception as error:
        canonical_problem = f"receipt body is not canonical JSON: {type(error).__name__}"
    if canonical_problem:
        _row(rows, "receipt.canonical", "schema", "fail", canonical_problem)
    else:
        stored = receipt.get("receipt_hash")
        if stored is not None and str(stored) != computed_hash:
            _row(
                rows,
                "receipt.canonical",
                "schema",
                "fail",
                "receipt_hash does not match canonical receipt body",
            )
        else:
            _row(
                rows,
                "receipt.canonical",
                "schema",
                "pass",
                f"canonical body hash {computed_hash[:16]}… verified",
            )
    _safe_section(rows, "signature", _signature_and_trust_rows, receipt, resolved_policy, rows)

    # Provenance honesty
    producer = receipt.get("producer") if isinstance(receipt.get("producer"), dict) else {}
    prov = receipt.get("provenance") if isinstance(receipt.get("provenance"), dict) else {}
    claimed_level = str(receipt.get("provenance_level") or "")
    if provenance_honest(claimed_level, producer.get("name"), prov.get("capture")):
        _row(
            rows,
            "receipt.provenance",
            "provenance",
            "pass",
            f"provenance {claimed_level!r} matches capture {prov.get('capture')!r} by {producer.get('name')!r}",
        )
    else:
        _row(
            rows,
            "receipt.provenance",
            "provenance",
            "fail",
            f"provenance inflation: level {claimed_level!r} is not supported by capture {prov.get('capture')!r} by {producer.get('name')!r}",
        )

    # Workspace
    is_git = _is_git_workspace(repo_path)
    base_valid, actual_changes, head = _verify_git_binding(
        receipt, repo_path, resolved_policy, rows, loaded.bundle_dir
    )
    if not is_git:
        # base binding already recorded a row; still verify listed files.
        base_valid = False
    files_result = _safe_section(
        rows, "files", _verify_files, receipt, repo_path, resolved_policy, rows
    )
    entries, actual_after = (files_result[0], files_result[1]) if files_result else ([], {})
    _safe_section(
        rows, "manifest", _manifest_self_rows, receipt, rows, loaded.bundle_dir, raw_receipt_bytes
    )
    _safe_section(
        rows,
        "diff",
        _verify_diff_and_coverage,
        receipt,
        repo_path,
        resolved_policy,
        rows,
        entries,
        actual_after,
        base_valid,
        actual_changes,
        bool(resolved_policy.get("fail_on_gaps", True)),
    )

    # Authority / approvals / artifacts / checks / disclosures
    _safe_section(rows, "approvals", _verify_approvals, receipt, rows)
    _safe_section(rows, "artifacts", _verify_artifacts, receipt, rows)
    _safe_section(rows, "checks", _verify_checks_and_tests, receipt, resolved_policy, rows)
    _safe_section(rows, "disclosures", _verify_disclosures, receipt, resolved_policy, rows)

    # Re-execution (optional; clean temp copy only)
    effective_level = claimed_level
    if reexecute:
        outcome = _verify_reexecute(
            receipt,
            repo_path,
            rows,
            timeout_s=max(1, int(reexecute_timeout or DEFAULT_CHECK_TIMEOUT_S)),
        )
        executed = outcome.get("executed") or []
        all_ok = bool(executed) and all(
            item.get("status") == "pass" and item.get("matched_recorded") for item in executed
        )
        effective_level = effective_provenance(claimed_level, reexecuted=all_ok)

    _verify_policy_rows(
        receipt,
        resolved_policy,
        resolved_source,
        repo_path,
        rows,
        effective_level=effective_level,
        is_git=is_git,
    )

    # Deduplicate ids deterministically (first wins) and sort policy rows last
    # only via stable insertion order; rows are already appended deterministically.
    summary = summarize_rows(rows)
    raw_limits = receipt.get("limits_disclosed")
    limits = [str(item) for item in raw_limits] if isinstance(raw_limits, list) else []
    limits.append(
        "Verification evaluates the bundle, policy, and repository files deterministically; it does not run the model "
        "and does not prove program correctness beyond recorded checks."
    )
    result: dict[str, Any] = {
        "verify_version": VERIFY_VERSION,
        "receipt_version": receipt.get("receipt_version") or SCHEMA_VERSION,
        "receipt_id": receipt.get("receipt_id") or "",
        "receipt_hash": computed_hash,
        "receipt_hash_stored": receipt.get("receipt_hash"),
        "policy": {
            "name": resolved_policy.get("name", ""),
            "policy_hash": (resolved_source or {}).get("policy_hash") or "",
            "source": resolved_source,
        },
        "repo": {
            "vcs": "git" if is_git else "none",
            "head": head,
            "base_commit": (receipt.get("workspace") or {}).get("base_commit") or "",
        },
        "provenance_level": claimed_level,
        "effective_provenance": effective_level,
        "status": summary["status"],
        "passed": summary["passed"],
        "summary": summary,
        "rows": rows,
        "limits_disclosed": limits,
    }
    return result


def validate_receipt_policy(policy: Any) -> list[str]:
    from machina.receipts.schema import validate_policy

    return [f"{item['path']}:{item['code']}" for item in validate_policy(policy)]


__all__ = [
    "VERIFY_VERSION",
    "validate_receipt_policy",
    "verify_bundle",
]
