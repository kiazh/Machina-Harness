"""Pure verification predicates for Work Receipt v0.1.

These deterministic kernels are shared by the assembler, the verifier, the
conformance exporter, and the Lean module
``verification/lean/MachinaVerification/WorkReceipts.lean``. They take plain
dicts/lists and never perform I/O, network calls, or model calls.
"""

from __future__ import annotations

import fnmatch
from datetime import UTC, datetime
from typing import Any

from machina.receipts.canonical import (
    SCHEMA_VERSION,
    canonical_json,
    normalize_hash,
    safe_relative_path,
    sha256_json,
    sha256_text,
)

PROVENANCE_LEVELS = ("runtime_bound", "observed_hook", "reexecuted", "self_reported")
NATIVE_CAPTURES = frozenset({"turn_lifecycle"})
OBSERVED_CAPTURES = frozenset({"process_wrap", "hook_events", "git_observed", "observed_hook"})
SELF_REPORTED_CAPTURES = frozenset({"external_manifest", "agent_declared", "self_reported"})
CHECK_RESULTS = ("pass", "fail", "unknown")
ACTION_STATUSES = ("completed", "failed", "denied", "paused", "cancelled", "unknown")
APPROVAL_VALID_EXECUTION_STATUSES = frozenset({"claimed", "completed", "failed"})
DEFAULT_TEST_PATTERNS = (
    "tests/*",
    "tests/**",
    "test/*",
    "test/**",
    "**/tests/**",
    "**/test_*.py",
    "**/*_test.py",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*_test.go",
    "**/test_*.go",
    "**/__tests__/**",
    "conftest.py",
    "**/conftest.py",
)
DEFAULT_IGNORE_PATHS = (".machina/**", ".git/**")


# ─── provenance ─────────────────────────────────────────────────────────────


def provenance_honest(level: Any, producer_name: Any, capture: Any) -> bool:
    """A receipt may only claim the provenance its capture mechanism supports."""
    if level not in PROVENANCE_LEVELS:
        return False
    if level == "runtime_bound":
        return producer_name == "machina" and capture in NATIVE_CAPTURES
    if level == "observed_hook":
        return capture in OBSERVED_CAPTURES
    if level == "reexecuted":
        # `reexecuted` is a verifier-evaluated level for re-run checks, not a
        # capture-time claim a wrapper may mint for itself.
        return False
    if level == "self_reported":
        return capture in SELF_REPORTED_CAPTURES
    return False


def wrap_provenance(*, observed: bool, self_reported: bool) -> str:
    """Honest label for an external wrapper: never upgrades to runtime_bound."""
    if observed:
        return "observed_hook"
    if self_reported:
        return "self_reported"
    return "self_reported"


def effective_provenance(base_level: str, *, reexecuted: bool) -> str:
    """Verifier-evaluated provenance; only execution by the verifier upgrades."""
    if reexecuted and base_level in ("runtime_bound", "observed_hook", "self_reported"):
        return "reexecuted"
    return base_level if base_level in PROVENANCE_LEVELS else "self_reported"


def provenance_allowed(level: str, allowed: list[str] | tuple[str, ...] | None) -> bool:
    if level not in PROVENANCE_LEVELS:
        return False
    if allowed is None:
        return True
    return level in set(allowed)


# ─── workspace / hash / diff binding ────────────────────────────────────────


def normalize_change(change: Any, *, before: Any, after: Any) -> str:
    if change in ("added", "modified", "deleted", "binary"):
        return change
    if before is None and after is not None:
        return "added"
    if before is not None and after is None:
        return "deleted"
    return "modified"


def normalize_file_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize one receipt/workspace file entry to the hashed projection."""
    path = safe_relative_path(raw.get("path"))
    if path is None:
        raise ValueError(f"unsafe receipt path: {raw.get('path')!r}")
    before = normalize_hash(raw.get("before_sha256"))
    after = normalize_hash(raw.get("after_sha256"))
    if raw.get("before_sha256") not in (None, "") and before is None:
        raise ValueError(f"malformed before hash for {path}")
    if raw.get("after_sha256") not in (None, "") and after is None:
        raise ValueError(f"malformed after hash for {path}")
    change = normalize_change(raw.get("change"), before=before, after=after)
    binary = bool(raw.get("binary", False))
    try:
        size_after = int(raw.get("size_after", raw.get("bytes_after", 0)) or 0)
    except (TypeError, ValueError):
        size_after = 0
    return {
        "path": path,
        "change": change,
        "before_sha256": before,
        "after_sha256": after,
        "binary": binary,
        "size_after": max(0, size_after),
    }


def diff_entries(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sorted canonical projection bound by ``diff_hash``."""
    normalized = [normalize_file_entry(item) for item in files]
    normalized.sort(key=lambda item: item["path"])
    return normalized


def manifest_entries(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = [normalize_file_entry(item) for item in files]
    normalized.sort(key=lambda item: item["path"])
    return [
        {
            "path": item["path"],
            "after_sha256": item["after_sha256"],
            "size_after": item["size_after"],
            "binary": item["binary"],
        }
        for item in normalized
    ]


def compute_manifest_hash(files: list[dict[str, Any]]) -> str:
    return sha256_json(manifest_entries(files))


def compute_diff_hash(base_commit: str | None, files: list[dict[str, Any]]) -> str:
    """Deterministic binding of base commit + every file's before/after hashes."""
    return sha256_json({"base_commit": base_commit or "", "files": diff_entries(files)})


def coverage_gaps(
    receipt_paths: list[str] | set[str], actual_changed_paths: list[str] | set[str]
) -> list[str]:
    """Changed paths not bound by the receipt (deterministic, sorted)."""
    known = set()
    for path in receipt_paths:
        normalized = safe_relative_path(path)
        if normalized is not None:
            known.add(normalized)
    gaps: set[str] = set()
    for path in actual_changed_paths:
        normalized = safe_relative_path(path)
        if normalized is None:
            continue
        if normalized not in known:
            gaps.add(normalized)
    return sorted(gaps)


def missing_receipt_files(
    receipt_paths: list[str] | set[str], actual_changed_paths: list[str] | set[str]
) -> list[str]:
    """Receipt-listed files that are *not* actually changed vs the base tree.

    A receipt claiming a file it did not change (or that was reverted after the
    check) is a stale/fabricated diff signal in strict verification.
    """
    actual = {p for p in (safe_relative_path(x) for x in actual_changed_paths) if p}
    listed = {p for p in (safe_relative_path(x) for x in receipt_paths) if p}
    return sorted(listed - actual)


def file_hash_mismatches(
    receipt_files: list[dict[str, Any]], actual_after: dict[str, str | None]
) -> list[dict[str, Any]]:
    """Compare each receipt file's after hash with actual repo bytes."""
    mismatches: list[dict[str, Any]] = []
    for raw in receipt_files:
        try:
            entry = normalize_file_entry(raw)
        except ValueError as error:
            mismatches.append(
                {"path": str(raw.get("path", "")), "code": "unsafe_path", "detail": str(error)}
            )
            continue
        path = entry["path"]
        actual = normalize_hash(actual_after.get(path))
        expected = entry["after_sha256"]
        if entry["change"] == "deleted":
            if actual is not None:
                mismatches.append(
                    {"path": path, "code": "file_not_deleted", "expected": None, "actual": actual}
                )
        elif expected is None:
            mismatches.append(
                {"path": path, "code": "missing_expected_hash", "expected": None, "actual": actual}
            )
        elif actual is None:
            mismatches.append(
                {"path": path, "code": "file_missing", "expected": expected, "actual": None}
            )
        elif actual != expected:
            mismatches.append(
                {"path": path, "code": "file_hash_mismatch", "expected": expected, "actual": actual}
            )
    return mismatches


# ─── approvals / grants / replay ────────────────────────────────────────────


def _parse_time(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.timestamp()
        except ValueError:
            return None
    return None


def _agent_principal(principal: Any, agent_id: Any) -> bool:
    text = str(principal or "")
    return text == str(agent_id or "") or text.startswith("agent:")


def _proposal_matches(action: dict[str, Any], proposal: Any) -> tuple[bool, str]:
    if not isinstance(proposal, dict) or not proposal:
        return False, "approval_proposal_missing"
    for field in ("operation", "tool", "argv", "cwd", "content_digest"):
        if field in proposal and field in action:
            if proposal.get(field) != action.get(field):
                return False, "approval_scope_mismatch"
    return True, ""


def _grant_violations(
    action: dict[str, Any], grants_by_id: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    grant_id = str(action.get("grant_id") or "")
    if not grant_id:
        return out
    grant = grants_by_id.get(grant_id)
    if grant is None:
        out.append({"code": "grant_missing", "approval_id": "", "grant_id": grant_id})
        return out
    if action.get("grant_revoked") is True or grant.get("revoked") is True:
        out.append({"code": "grant_revoked", "approval_id": "", "grant_id": grant_id})
    capability = str(grant.get("capability") or "")
    operation = str(action.get("operation") or "")
    capabilities = {str(item) for item in (action.get("capabilities") or [])}
    if capability not in ("*", "full", operation) and capability not in capabilities:
        out.append({"code": "grant_scope_mismatch", "approval_id": "", "grant_id": grant_id})
    scope_type = grant.get("scope_type")
    if scope_type == "file":
        scope_path = (
            safe_relative_path(grant.get("scope_path")) if grant.get("scope_path") else None
        )
        if scope_path:
            for target in action.get("targets") or []:
                target_path = safe_relative_path(target)
                if target_path is not None and target_path != scope_path:
                    out.append(
                        {"code": "grant_scope_mismatch", "approval_id": "", "grant_id": grant_id}
                    )
                    break
    return out


def approval_action_violations(
    actions: list[dict[str, Any]],
    approvals: list[dict[str, Any]],
    grants: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Bind every approved/claimed action to one live, one-shot approval claim."""
    violations: list[dict[str, Any]] = []
    approvals_by_id: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for approval in approvals:
        if not isinstance(approval, dict):
            continue
        aid = str(approval.get("approval_id") or approval.get("request_id") or "")
        if not aid:
            violations.append({"code": "approval_id_missing", "approval_id": "", "index": -1})
            continue
        if aid in approvals_by_id:
            duplicates.add(aid)
        approvals_by_id[aid] = approval
    for aid in sorted(duplicates):
        violations.append({"code": "approval_duplicate_record", "approval_id": aid, "index": -1})

    grants_by_id = {
        str(grant.get("grant_id")): grant
        for grant in (grants or [])
        if isinstance(grant, dict) and grant.get("grant_id")
    }
    uses: dict[str, list[int]] = {}
    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            continue
        approval_id = str(action.get("approval_id") or "")
        if approval_id:
            uses.setdefault(approval_id, []).append(index)
            approval = approvals_by_id.get(approval_id)
            if approval is None:
                violations.append(
                    {"code": "approval_missing", "approval_id": approval_id, "index": index}
                )
            else:
                aid = approval_id
                if str(approval.get("digest") or "") != str(action.get("approval_digest") or ""):
                    violations.append(
                        {"code": "approval_digest_mismatch", "approval_id": aid, "index": index}
                    )
                status = str(approval.get("status") or "")
                if status not in APPROVAL_VALID_EXECUTION_STATUSES:
                    violations.append(
                        {"code": "approval_not_claimed", "approval_id": aid, "index": index}
                    )
                if approval.get("consumed") is not True:
                    violations.append(
                        {"code": "approval_not_consumed", "approval_id": aid, "index": index}
                    )
                try:
                    claim_count = int(approval.get("claim_count", 1) or 0)
                except (TypeError, ValueError):
                    claim_count = 0
                if claim_count != 1:
                    violations.append(
                        {"code": "approval_replay", "approval_id": aid, "index": index}
                    )
                if _agent_principal(approval.get("principal"), approval.get("agent_id")):
                    violations.append(
                        {"code": "approval_self_approved", "approval_id": aid, "index": index}
                    )
                resolved = _parse_time(approval.get("resolved_at"))
                expires = _parse_time(approval.get("expires_at"))
                executed = _parse_time(action.get("ts") or approval.get("executed_at"))
                if resolved is None or expires is None:
                    violations.append(
                        {"code": "approval_no_expiry", "approval_id": aid, "index": index}
                    )
                else:
                    if expires <= resolved:
                        violations.append(
                            {"code": "approval_no_expiry", "approval_id": aid, "index": index}
                        )
                    if executed is not None:
                        if executed + 1.0 < resolved:
                            violations.append(
                                {
                                    "code": "approval_before_decision",
                                    "approval_id": aid,
                                    "index": index,
                                }
                            )
                        if executed > expires:
                            violations.append(
                                {"code": "approval_expired", "approval_id": aid, "index": index}
                            )
                if approval.get("revalidation") not in (None, "ok"):
                    violations.append(
                        {"code": "approval_revalidation_failed", "approval_id": aid, "index": index}
                    )
                matched, reason = _proposal_matches(action, approval.get("proposal"))
                if not matched:
                    violations.append({"code": reason, "approval_id": aid, "index": index})
        elif action.get("approval_required") is True:
            violations.append(
                {"code": "missing_required_approval", "approval_id": "", "index": index}
            )
        if str(action.get("authority") or "") == "grant":
            violations.extend(_grant_violations(action, grants_by_id))
    for aid, indices in uses.items():
        if len(indices) > 1:
            for index in indices:
                violations.append({"code": "approval_replay", "approval_id": aid, "index": index})
    violations.sort(
        key=lambda item: (
            str(item.get("code")),
            int(item.get("index", -1)),
            str(item.get("approval_id")),
        )
    )
    return violations


def artifact_violations(
    actions: list[dict[str, Any]], artifacts_referenced: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Bind action artifact handles to the exact content hashes referenced."""
    violations: list[dict[str, Any]] = []
    referenced: dict[str, str] = {}
    for item in artifacts_referenced or []:
        if not isinstance(item, dict):
            violations.append({"code": "artifact_reference_malformed", "artifact_id": ""})
            continue
        aid = str(item.get("artifact_id") or "")
        digest = normalize_hash(item.get("content_sha256"))
        if not aid:
            violations.append({"code": "artifact_reference_missing_id", "artifact_id": ""})
            continue
        if digest is None:
            violations.append({"code": "artifact_reference_invalid_hash", "artifact_id": aid})
            continue
        if aid in referenced and referenced[aid] != digest:
            violations.append({"code": "artifact_duplicate_conflict", "artifact_id": aid})
        referenced[aid] = digest
    for index, action in enumerate(actions or []):
        if not isinstance(action, dict):
            continue
        artifact = action.get("artifact")
        if artifact is None:
            continue
        if not isinstance(artifact, dict):
            violations.append(
                {"code": "artifact_action_malformed", "artifact_id": "", "index": index}
            )
            continue
        aid = str(artifact.get("artifact_id") or "")
        digest = normalize_hash(artifact.get("content_sha256"))
        if not aid:
            violations.append(
                {"code": "artifact_action_missing_id", "artifact_id": "", "index": index}
            )
        elif aid not in referenced:
            violations.append(
                {"code": "artifact_not_referenced", "artifact_id": aid, "index": index}
            )
        elif digest is None:
            violations.append(
                {"code": "artifact_action_missing_hash", "artifact_id": aid, "index": index}
            )
        elif digest != referenced[aid]:
            violations.append(
                {"code": "artifact_hash_mismatch", "artifact_id": aid, "index": index}
            )
    violations.sort(
        key=lambda item: (
            str(item.get("code")),
            int(item.get("index", -1)),
            str(item.get("artifact_id")),
        )
    )
    return violations


# ─── checks / test edits ────────────────────────────────────────────────────


def is_test_path(path: str, extra_patterns: list[str] | tuple[str, ...] | None = None) -> bool:
    normalized = safe_relative_path(path)
    if normalized is None:
        return False
    patterns = tuple(DEFAULT_TEST_PATTERNS) + tuple(extra_patterns or ())
    for pattern in patterns:
        if fnmatch.fnmatchcase(normalized, pattern):
            return True
    return False


def detect_test_edits(
    files: list[dict[str, Any]], extra_patterns: list[str] | tuple[str, ...] | None = None
) -> list[str]:
    changed: list[str] = []
    for raw in files:
        if not isinstance(raw, dict):
            continue
        path = safe_relative_path(raw.get("path"))
        if path is None:
            continue
        change = str(raw.get("change") or "modified")
        if change in ("unchanged", "ignored"):
            continue
        if is_test_path(path, extra_patterns):
            changed.append(path)
    return sorted(set(changed))


def check_violations(
    checks: list[dict[str, Any]],
    *,
    final_diff_at: Any,
    require_final_diff: bool = True,
) -> list[dict[str, Any]]:
    """Check-on-final-diff / tamper-flag verification rows."""
    violations: list[dict[str, Any]] = []
    final_time = _parse_time(final_diff_at)
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            violations.append({"code": "check_malformed", "index": index})
            continue
        check_id = str(check.get("id") or f"check_{index}")
        exit_code = check.get("exit_code")
        result = str(check.get("result") or "unknown")
        valid_exit = type(exit_code) is int
        expected = "pass" if valid_exit and exit_code == 0 else "fail"
        if result not in CHECK_RESULTS:
            violations.append({"code": "check_result_invalid", "check": check_id, "index": index})
        elif result in ("pass", "fail"):
            if not valid_exit:
                # A null/bool/string exit code cannot substantiate a pass (or
                # even a fail) claim; require an exact integer status.
                violations.append(
                    {"code": "check_exit_code_invalid", "check": check_id, "index": index}
                )
            elif result != expected:
                violations.append(
                    {"code": "check_result_mismatch", "check": check_id, "index": index}
                )
        completed = _parse_time(check.get("completed_at"))
        claimed_final = check.get("on_final_diff") is True
        if claimed_final:
            if completed is None or final_time is None:
                violations.append(
                    {"code": "check_final_time_missing", "check": check_id, "index": index}
                )
            elif completed + 1e-6 < final_time:
                violations.append({"code": "check_stale", "check": check_id, "index": index})
        elif require_final_diff:
            violations.append(
                {"code": "check_not_on_final_diff", "check": check_id, "index": index}
            )
        tamper = check.get("tamper") if isinstance(check.get("tamper"), dict) else {}
        if tamper.get("tests_modified") is True:
            violations.append({"code": "tests_modified", "check": check_id, "index": index})
        if tamper.get("outside_scope") is True:
            violations.append({"code": "check_outside_scope", "check": check_id, "index": index})
        if tamper.get("skipped") is True:
            violations.append({"code": "check_skipped", "check": check_id, "index": index})
    return violations


def test_edit_violations(
    files: list[dict[str, Any]],
    approvals: list[dict[str, Any]],
    policy: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Detect test edits outside the policy/approved scope."""
    policy = policy or {}
    mode = str(policy.get("test_edit_policy") or "allow")
    if mode == "allow":
        return []
    patterns = policy.get("test_paths") or []
    test_paths = detect_test_edits(files, patterns)
    if not test_paths:
        return []
    approved: set[str] = set()
    for approval in approvals:
        if not isinstance(approval, dict):
            continue
        if str(approval.get("status") or "") not in (
            "approved",
            *APPROVAL_VALID_EXECUTION_STATUSES,
        ):
            continue
        proposal = approval.get("proposal") if isinstance(approval.get("proposal"), dict) else {}
        for target in proposal.get("targets") or []:
            normalized = safe_relative_path(target)
            if normalized:
                approved.add(normalized)
        for target in approval.get("approved_paths") or []:
            normalized = safe_relative_path(target)
            if normalized:
                approved.add(normalized)
    out: list[dict[str, Any]] = []
    for path in test_paths:
        if mode == "forbid":
            out.append({"code": "test_edit_outside_scope", "path": path})
        elif mode == "require_approval" and path not in approved:
            out.append({"code": "test_edit_outside_scope", "path": path})
        # Unknown policy values fail closed like "forbid".
        elif mode not in ("require_approval",):
            out.append({"code": "test_edit_outside_scope", "path": path})
    return out


# ─── disclosures / completeness ─────────────────────────────────────────────


def disclosure_flags(receipt: dict[str, Any]) -> dict[str, Any]:
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    projection = context.get("projection") if isinstance(context.get("projection"), dict) else {}
    usage = receipt.get("usage") if isinstance(receipt.get("usage"), dict) else {}
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    try:
        omitted = int(projection.get("omitted") or 0)
    except (TypeError, ValueError):
        omitted = 0
    unknown_cost = not bool(cost.get("known"))
    try:
        gaps = len(workspace.get("coverage_gaps") or [])
    except TypeError:
        gaps = 1
    basis = str(usage.get("usage_basis") or "missing")
    partial_usage = basis in ("partial", "local_estimate", "missing", "failed")
    flags: list[str] = []
    if omitted > 0:
        flags.append("omissions")
    if unknown_cost:
        flags.append("unknown_cost")
    if gaps > 0:
        flags.append("coverage_gaps")
    if partial_usage:
        flags.append("partial_usage")
    return {
        "omissions": omitted,
        "unknown_cost": unknown_cost,
        "coverage_gaps": gaps,
        "partial_usage": partial_usage,
        "flags": flags,
        "complete": not flags,
    }


def disclosure_violations(receipt: dict[str, Any]) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    limits = receipt.get("limits_disclosed")
    if not isinstance(limits, list) or len(limits) < 3:
        violations.append({"code": "limits_disclosed_missing"})
    elif any(not isinstance(item, str) or not item.strip() for item in limits):
        violations.append({"code": "limits_disclosed_invalid"})
    else:
        joined = " ".join(limits).casefold()
        if (
            "does not prove" not in joined
            and "cannot prove" not in joined
            and "not prove" not in joined
        ):
            violations.append({"code": "limits_disclosed_weak"})
    computed = disclosure_flags(receipt)
    disclosures = receipt.get("disclosures")
    if not isinstance(disclosures, dict) or not isinstance(disclosures.get("complete"), bool):
        violations.append({"code": "disclosures_missing"})
        return violations
    if disclosures.get("complete") is True and not computed["complete"]:
        violations.append({"code": "false_complete_claim", "flags": computed["flags"]})
    if disclosures.get("complete") is False and computed["complete"]:
        violations.append({"code": "inconsistent_disclosure"})
    # Omissions must be surfaced when > 0.
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    projection = context.get("projection") if isinstance(context.get("projection"), dict) else {}
    if computed["omissions"] > 0 and projection.get("omission_disclosed") is False:
        violations.append({"code": "omissions_hidden"})
    # Unknown cost must be surfaced as unknown, never as zero-known.
    usage = receipt.get("usage") if isinstance(receipt.get("usage"), dict) else {}
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    if not cost.get("known") and cost.get("usd") not in (None, 0, 0.0):
        violations.append({"code": "unknown_cost_claimed_known"})
    if cost.get("known") is True and computed["unknown_cost"]:
        violations.append({"code": "unknown_cost_claimed_known"})
    return violations


# ─── generic schema helpers ─────────────────────────────────────────────────


def nonempty_str(value: Any, *, max_len: int = 4096) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_len


def valid_hash_or_none(value: Any) -> bool:
    return value is None or normalize_hash(value) is not None


def receipt_header_ok(receipt: dict[str, Any]) -> bool:
    return (
        isinstance(receipt, dict)
        and receipt.get("receipt_version") == SCHEMA_VERSION
        and nonempty_str(receipt.get("receipt_id"), max_len=128)
        and nonempty_str(receipt.get("created_at"), max_len=64)
    )


def policy_fingerprint(policy: dict[str, Any], *, source: dict[str, Any] | None = None) -> str:
    """Stable hash of the effective policy + optional base-branch source metadata."""
    payload = {"policy": policy, "source": source or {}}
    return sha256_text(canonical_json(payload))


__all__ = [
    "ACTION_STATUSES",
    "artifact_violations",
    "APPROVAL_VALID_EXECUTION_STATUSES",
    "CHECK_RESULTS",
    "DEFAULT_IGNORE_PATHS",
    "DEFAULT_TEST_PATTERNS",
    "NATIVE_CAPTURES",
    "OBSERVED_CAPTURES",
    "PROVENANCE_LEVELS",
    "SELF_REPORTED_CAPTURES",
    "approval_action_violations",
    "check_violations",
    "compute_diff_hash",
    "compute_manifest_hash",
    "coverage_gaps",
    "detect_test_edits",
    "diff_entries",
    "disclosure_flags",
    "disclosure_violations",
    "effective_provenance",
    "file_hash_mismatches",
    "is_test_path",
    "manifest_entries",
    "missing_receipt_files",
    "nonempty_str",
    "normalize_change",
    "normalize_file_entry",
    "policy_fingerprint",
    "provenance_allowed",
    "provenance_honest",
    "receipt_header_ok",
    "test_edit_violations",
    "valid_hash_or_none",
    "wrap_provenance",
]
