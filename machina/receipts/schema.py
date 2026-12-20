"""Structural validation for Work Receipt v0.1 documents and policies.

The validator is dependency-free and pure: it returns a list of
``{"path", "code", "detail"}`` rows instead of raising. Semantic verification
(hash binding, approvals, policy rows) lives in :mod:`machina.receipts.verify`.
"""

from __future__ import annotations

import re
from typing import Any

from machina.receipts.canonical import (
    SCHEMA_VERSION,
    normalize_hash,
    redact_text,
    safe_relative_path,
)
from machina.receipts.rules import (
    ACTION_STATUSES,
    CHECK_RESULTS,
    PROVENANCE_LEVELS,
    valid_hash_or_none,
)

MAX_FILES = 5000
MAX_ACTIONS = 1000
MAX_CHECKS = 200
MAX_APPROVALS = 500
MAX_GRANTS = 500
MAX_COMPONENTS = 500
MAX_LIMITS = 64
MAX_ROUTES = 64
MAX_ARTIFACTS = 500
POLICY_VERSION = "work-receipt-policy-v0.1"
BUNDLE_VERSION = "work-receipt-bundle-v0.1"

_RFC3339_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SURFACES = frozenset(
    {"gateway", "cli", "http", "acp", "mcp", "scheduler", "wrapper", "external", "test"}
)
_MODES = frozenset({"ask", "workspace", "sandbox", "full"})
_AUTHORITIES = frozenset({"approval", "grant", "mode", "policy", "none"})
_APPROVAL_STATUSES = frozenset(
    {"pending", "approved", "denied", "expired", "cancelled", "claimed", "completed", "failed"}
)
_USAGE_BASES = frozenset({"provider", "partial", "local_estimate", "missing", "failed"})
_DIGEST_VERSIONS = frozenset({"v3"})


def _err(errors: list[dict[str, str]], path: str, code: str, detail: str = "") -> None:
    errors.append({"path": path, "code": code, "detail": detail})


def _is_int(value: Any, *, minimum: int | None = None, maximum: int | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    if minimum is not None and value < minimum:
        return False
    if maximum is not None and value > maximum:
        return False
    return True


def _is_num(value: Any, *, minimum: float | None = None, maximum: float | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if minimum is not None and value < minimum:
        return False
    if maximum is not None and value > maximum:
        return False
    return True


def _is_text(value: Any, *, max_len: int = 4096, allow_empty: bool = True) -> bool:
    return isinstance(value, str) and len(value) <= max_len and (allow_empty or bool(value.strip()))


def _is_time(value: Any) -> bool:
    return isinstance(value, str) and bool(_RFC3339_RE.fullmatch(value))


def _is_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _str_list(value: Any, *, max_items: int = 200, max_len: int = 512) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= max_items
        and all(isinstance(item, str) and len(item) <= max_len for item in value)
    )


def _check_obj(errors: list[dict[str, str]], value: Any, path: str) -> bool:
    if not isinstance(value, dict):
        _err(errors, path, "type", "expected object")
        return False
    return True


def _check_list(errors: list[dict[str, str]], value: Any, path: str, limit: int) -> bool:
    if not isinstance(value, list):
        _err(errors, path, "type", "expected array")
        return False
    if len(value) > limit:
        _err(errors, path, "limit", f"exceeds {limit} items")
    return True


def _validate_producer(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    producer = receipt.get("producer")
    if not _check_obj(errors, producer, "producer"):
        return
    if not _is_text(producer.get("name"), max_len=64, allow_empty=False):
        _err(errors, "producer.name", "required", "non-empty harness name")
    if not _is_text(producer.get("version", ""), max_len=64):
        _err(errors, "producer.version", "type", "string")
    surface = producer.get("surface", "unknown")
    if not _is_text(surface, max_len=32, allow_empty=False):
        _err(errors, "producer.surface", "type", "string")
    if "instance_id" in producer and not _is_text(producer.get("instance_id"), max_len=128):
        _err(errors, "producer.instance_id", "type", "string")


def _validate_provenance(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    level = receipt.get("provenance_level")
    if level not in PROVENANCE_LEVELS:
        _err(errors, "provenance_level", "enum", f"must be one of {PROVENANCE_LEVELS}")
    prov = receipt.get("provenance")
    if not _check_obj(errors, prov, "provenance"):
        return
    if prov.get("level") != level:
        _err(errors, "provenance.level", "mismatch", "must equal provenance_level")
    if not _is_text(prov.get("capture"), max_len=64, allow_empty=False):
        _err(errors, "provenance.capture", "required", "capture mechanism label")
    if prov.get("finalization") not in (
        "settle",
        "reconstructed",
        "wrapped",
        "external",
        "reexecuted",
    ):
        _err(errors, "provenance.finalization", "enum", "unknown finalization")
    if "signals" in prov and not _str_list(prov.get("signals"), max_items=64, max_len=128):
        _err(errors, "provenance.signals", "type", "array of strings")
    if "harness" in prov and not _is_text(prov.get("harness"), max_len=64):
        _err(errors, "provenance.harness", "type", "string")


def _validate_task(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    task = receipt.get("task")
    if not _check_obj(errors, task, "task"):
        return
    prompt_hash = task.get("prompt_sha256")
    if not _is_hex(prompt_hash):
        _err(errors, "task.prompt_sha256", "hash", "64 lowercase hex")
    if not _is_text(task.get("session_id", ""), max_len=128):
        _err(errors, "task.session_id", "type", "string")
    if not _is_text(task.get("turn_id", ""), max_len=128):
        _err(errors, "task.turn_id", "type", "string")
    for key in ("agent_id", "parent_session_id"):
        if task.get(key) not in (None, "") and not _is_text(task.get(key), max_len=128):
            _err(errors, f"task.{key}", "type", "string")
    if "ancestry" in task and not isinstance(task.get("ancestry"), list):
        _err(errors, "task.ancestry", "type", "array")
    if "openspec" in task:
        if _check_list(errors, task.get("openspec"), "task.openspec", 100):
            for index, item in enumerate(task.get("openspec") or []):
                if not isinstance(item, dict) or not _is_text(
                    item.get("change_id"), max_len=128, allow_empty=False
                ):
                    _err(errors, f"task.openspec[{index}]", "type", "requires change_id")
    for key in ("started_at", "finalized_at"):
        if key in task and not _is_time(task.get(key)):
            _err(errors, f"task.{key}", "time", "RFC3339 timestamp")
    if "duration_ms" in task and not _is_int(task.get("duration_ms"), minimum=0):
        _err(errors, "task.duration_ms", "type", "non-negative integer")
    if "raw_content_included" in task and not isinstance(task.get("raw_content_included"), bool):
        _err(errors, "task.raw_content_included", "type", "boolean")
    if "raw_text" in task and task.get("raw_text") is not None:
        if not _is_text(task.get("raw_text"), max_len=200_000):
            _err(errors, "task.raw_text", "type", "bounded string")
        elif task.get("raw_content_included") is not True:
            _err(errors, "task.raw_text", "opt_in", "raw text requires raw_content_included=true")
    if "excerpt" in task and not _is_text(task.get("excerpt"), max_len=4000):
        _err(errors, "task.excerpt", "type", "bounded string")


def _validate_workspace(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    ws = receipt.get("workspace")
    if not _check_obj(errors, ws, "workspace"):
        return
    if ws.get("vcs") not in ("git", "none"):
        _err(errors, "workspace.vcs", "enum", "git or none")
    for key in ("repo", "base_ref", "workspace_hash", "workspace_name"):
        if key in ws and not _is_text(ws.get(key), max_len=512):
            _err(errors, f"workspace.{key}", "type", "string")
    for key in ("base_commit", "head_at_finalize"):
        value = ws.get(key)
        if value not in (None, "") and not _is_text(value, max_len=128):
            _err(errors, f"workspace.{key}", "type", "string")
    if (
        "workspace_hash" in ws
        and ws.get("workspace_hash") not in (None, "")
        and not _is_hex(ws.get("workspace_hash"))
    ):
        # workspace hash may be truncated 16+ hex; accept hex of length >= 8
        if not (
            isinstance(ws.get("workspace_hash"), str)
            and re.fullmatch(r"[0-9a-f]{8,64}", ws["workspace_hash"])
        ):
            _err(errors, "workspace.workspace_hash", "hash", "hex digest")
    files = ws.get("files")
    if _check_list(errors, files, "workspace.files", MAX_FILES):
        seen: set[str] = set()
        for index, item in enumerate(files or []):
            path = f"workspace.files[{index}]"
            if not isinstance(item, dict):
                _err(errors, path, "type", "expected object")
                continue
            normalized = safe_relative_path(item.get("path"))
            if normalized is None:
                _err(errors, f"{path}.path", "path", "must be safe workspace-relative path")
            elif normalized in seen:
                _err(errors, f"{path}.path", "duplicate", "duplicate path")
            else:
                seen.add(normalized)
            if item.get("change") not in (
                "added",
                "modified",
                "deleted",
                "renamed",
                "binary",
                "ignored",
            ):
                _err(errors, f"{path}.change", "enum", "invalid change kind")
            for key in ("before_sha256", "after_sha256"):
                if not valid_hash_or_none(item.get(key)):
                    _err(errors, f"{path}.{key}", "hash", "sha256 hex or null")
            if not isinstance(item.get("binary", False), bool):
                _err(errors, f"{path}.binary", "type", "boolean")
            if "size_after" in item and not _is_int(
                item.get("size_after"), minimum=0, maximum=2**53 - 1
            ):
                _err(errors, f"{path}.size_after", "type", "non-negative integer")
            for key in ("additions", "deletions"):
                if key in item and not _is_int(item.get(key), minimum=0, maximum=10**9):
                    _err(errors, f"{path}.{key}", "type", "non-negative integer")
            if (
                "change" in item
                and item.get("change") == "deleted"
                and item.get("after_sha256") is not None
            ):
                _err(
                    errors,
                    f"{path}.after_sha256",
                    "consistency",
                    "deleted file cannot carry after hash",
                )
            if (
                "change" in item
                and item.get("change") == "added"
                and item.get("before_sha256") is not None
            ):
                _err(
                    errors,
                    f"{path}.before_sha256",
                    "consistency",
                    "added file cannot carry before hash",
                )
    for key in ("manifest_hash", "diff_hash"):
        if not _is_hex(ws.get(key)):
            _err(errors, f"workspace.{key}", "hash", "64 lowercase hex")
    if (
        "final_diff_at" in ws
        and ws.get("final_diff_at") is not None
        and not _is_time(ws.get("final_diff_at"))
    ):
        _err(errors, "workspace.final_diff_at", "time", "RFC3339 timestamp")
    if "stats" in ws:
        stats = ws.get("stats")
        if not isinstance(stats, dict):
            _err(errors, "workspace.stats", "type", "object")
        else:
            for key in ("files", "additions", "deletions"):
                if key in stats and not _is_int(stats.get(key), minimum=0, maximum=10**9):
                    _err(errors, f"workspace.stats.{key}", "type", "non-negative integer")
    snapshot = ws.get("snapshot")
    if snapshot is not None:
        if not isinstance(snapshot, dict):
            _err(errors, "workspace.snapshot", "type", "object or null")
        else:
            if not _is_text(snapshot.get("snapshot_id", ""), max_len=128):
                _err(errors, "workspace.snapshot.snapshot_id", "type", "string")
            if (
                "manifest_sha256" in snapshot
                and snapshot.get("manifest_sha256") not in (None, "")
                and not _is_hex(snapshot.get("manifest_sha256"))
            ):
                _err(errors, "workspace.snapshot.manifest_sha256", "hash", "null or sha256 hex")
    gaps = ws.get("coverage_gaps", [])
    if _check_list(errors, gaps, "workspace.coverage_gaps", 1000):
        for index, gap in enumerate(gaps or []):
            if not isinstance(gap, dict) or not _is_text(
                gap.get("code"), max_len=64, allow_empty=False
            ):
                _err(errors, f"workspace.coverage_gaps[{index}]", "type", "requires code")
            elif (
                "path" in gap
                and gap.get("path") not in (None, "")
                and safe_relative_path(gap.get("path")) is None
                and len(str(gap.get("path"))) > 4096
            ):
                _err(errors, f"workspace.coverage_gaps[{index}].path", "path", "bounded")


def _validate_context(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    context = receipt.get("context")
    if not _check_obj(errors, context, "context"):
        return
    routes = context.get("routes", [])
    if _check_list(errors, routes, "context.routes", MAX_ROUTES):
        for index, route in enumerate(routes or []):
            if not isinstance(route, dict):
                _err(errors, f"context.routes[{index}]", "type", "object")
                continue
            for key in ("provider", "requested_model", "resolved_model"):
                if route.get(key) not in (None, "") and not _is_text(route.get(key), max_len=256):
                    _err(errors, f"context.routes[{index}].{key}", "type", "string")
            if "role" in route and not _is_text(route.get("role"), max_len=64):
                _err(errors, f"context.routes[{index}].role", "type", "string")
    projection = context.get("projection")
    if not _check_obj(errors, projection, "context.projection"):
        return
    if "omitted" in projection and not _is_int(projection.get("omitted"), minimum=0):
        _err(errors, "context.projection.omitted", "type", "non-negative integer")
    if "protected" in projection and not _is_int(projection.get("protected"), minimum=0):
        _err(errors, "context.projection.protected", "type", "non-negative integer")
    if "omission_disclosed" in projection and not isinstance(
        projection.get("omission_disclosed"), bool
    ):
        _err(errors, "context.projection.omission_disclosed", "type", "boolean")
    if "omissions" in projection:
        if _check_list(errors, projection.get("omissions"), "context.projection.omissions", 500):
            for index, item in enumerate(projection.get("omissions") or []):
                if not isinstance(item, dict) or not _is_text(item.get("unit_id"), max_len=128):
                    _err(
                        errors, f"context.projection.omissions[{index}]", "type", "requires unit_id"
                    )
    compaction = context.get("compaction")
    if compaction is not None:
        if not isinstance(compaction, dict):
            _err(errors, "context.compaction", "type", "object or null")
        else:
            if "compacted" in compaction and not isinstance(compaction.get("compacted"), bool):
                _err(errors, "context.compaction.compacted", "type", "boolean")
            for key in ("checkpoint_sha256", "ledger_sha256"):
                if compaction.get(key) not in (None, "") and not _is_hex(compaction.get(key)):
                    _err(errors, f"context.compaction.{key}", "hash", "null or sha256 hex")
    artifacts = context.get("artifacts_referenced", [])
    if _check_list(errors, artifacts, "context.artifacts_referenced", MAX_ARTIFACTS):
        for index, item in enumerate(artifacts or []):
            if not isinstance(item, dict):
                _err(errors, f"context.artifacts_referenced[{index}]", "type", "object")
                continue
            if not _is_hex(item.get("content_sha256")):
                _err(
                    errors,
                    f"context.artifacts_referenced[{index}].content_sha256",
                    "hash",
                    "sha256 hex",
                )
            if "content_bytes" in item and not _is_int(
                item.get("content_bytes"), minimum=0, maximum=2**53 - 1
            ):
                _err(
                    errors,
                    f"context.artifacts_referenced[{index}].content_bytes",
                    "type",
                    "non-negative integer",
                )
    components = context.get("components")
    if components is not None:
        if not isinstance(components, dict):
            _err(errors, "context.components", "type", "object")
        else:
            for group in ("skills", "plugins", "mcp_servers", "agents"):
                items = components.get(group, [])
                if not _check_list(errors, items, f"context.components.{group}", MAX_COMPONENTS):
                    continue
                for index, item in enumerate(items or []):
                    if not isinstance(item, dict) or not _is_text(
                        item.get("name"), max_len=256, allow_empty=False
                    ):
                        _err(
                            errors, f"context.components.{group}[{index}]", "type", "requires name"
                        )
                    elif not _is_hex(item.get("content_sha256")):
                        _err(
                            errors,
                            f"context.components.{group}[{index}].content_sha256",
                            "hash",
                            "sha256 hex",
                        )
    for key in ("memory_digest_sha256",):
        if context.get(key) not in (None, "") and not _is_hex(context.get(key)):
            _err(errors, f"context.{key}", "hash", "null or sha256 hex")


def _validate_approval_entries(
    entry: dict[str, Any], path: str, errors: list[dict[str, str]]
) -> None:
    aid = entry.get("approval_id", entry.get("request_id"))
    if not _is_text(aid, max_len=128, allow_empty=False):
        _err(errors, f"{path}.approval_id", "required", "non-empty id")
    if not _is_hex(entry.get("digest")):
        _err(errors, f"{path}.digest", "hash", "sha256 hex")
    if "digest_version" in entry and entry.get("digest_version") not in _DIGEST_VERSIONS:
        _err(errors, f"{path}.digest_version", "enum", "v3")
    if entry.get("status") not in _APPROVAL_STATUSES:
        _err(errors, f"{path}.status", "enum", "invalid approval status")
    if not isinstance(entry.get("consumed"), bool):
        _err(errors, f"{path}.consumed", "type", "boolean")
    if "claim_count" in entry and not _is_int(entry.get("claim_count"), minimum=0, maximum=1000):
        _err(errors, f"{path}.claim_count", "type", "non-negative integer")
    for key in ("resolved_at", "expires_at", "requested_at"):
        if entry.get(key) not in (None, "") and not _is_time(entry.get(key)):
            _err(errors, f"{path}.{key}", "time", "RFC3339 timestamp")
    if (
        "proposal" in entry
        and entry.get("proposal") is not None
        and not isinstance(entry.get("proposal"), dict)
    ):
        _err(errors, f"{path}.proposal", "type", "object or null")


def _validate_authority(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    authority = receipt.get("authority")
    if not _check_obj(errors, authority, "authority"):
        return
    if authority.get("mode") not in _MODES:
        _err(errors, "authority.mode", "enum", "invalid execution mode")
    if (
        "policy_snapshot_sha256" in authority
        and authority.get("policy_snapshot_sha256") not in (None, "")
        and not _is_hex(authority.get("policy_snapshot_sha256"))
    ):
        _err(errors, "authority.policy_snapshot_sha256", "hash", "sha256 hex")
    grants = authority.get("grants", [])
    if _check_list(errors, grants, "authority.grants", MAX_GRANTS):
        for index, grant in enumerate(grants or []):
            if not isinstance(grant, dict) or not _is_text(
                grant.get("grant_id"), max_len=128, allow_empty=False
            ):
                _err(errors, f"authority.grants[{index}]", "type", "requires grant_id")
            elif "revoked" in grant and not isinstance(grant.get("revoked"), bool):
                _err(errors, f"authority.grants[{index}].revoked", "type", "boolean")
    approvals = authority.get("approvals", [])
    if _check_list(errors, approvals, "authority.approvals", MAX_APPROVALS):
        for index, item in enumerate(approvals or []):
            if not isinstance(item, dict):
                _err(errors, f"authority.approvals[{index}]", "type", "object")
                continue
            _validate_approval_entries(item, f"authority.approvals[{index}]", errors)
    sandbox = authority.get("sandbox")
    if sandbox is not None:
        if not isinstance(sandbox, dict):
            _err(errors, "authority.sandbox", "type", "object")
        else:
            if "backend" in sandbox and sandbox.get("backend") not in ("host", "sandbox"):
                _err(errors, "authority.sandbox.backend", "enum", "host or sandbox")
            if "isolated" in sandbox and not isinstance(sandbox.get("isolated"), bool):
                _err(errors, "authority.sandbox.isolated", "type", "boolean")


def _validate_actions(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    actions = receipt.get("actions")
    if not _check_list(errors, actions, "actions", MAX_ACTIONS):
        return
    for index, action in enumerate(actions or []):
        path = f"actions[{index}]"
        if not isinstance(action, dict):
            _err(errors, path, "type", "expected object")
            continue
        if not _is_text(action.get("tool"), max_len=128, allow_empty=False):
            _err(errors, f"{path}.tool", "required", "non-empty tool name")
        if not _is_text(action.get("operation"), max_len=128, allow_empty=False):
            _err(errors, f"{path}.operation", "required", "non-empty operation")
        if "ts" in action and action.get("ts") not in (None, "") and not _is_time(action.get("ts")):
            _err(errors, f"{path}.ts", "time", "RFC3339 timestamp")
        if action.get("status") not in ACTION_STATUSES:
            _err(errors, f"{path}.status", "enum", "invalid action status")
        if "mode" in action and action.get("mode") not in _MODES:
            _err(errors, f"{path}.mode", "enum", "invalid mode")
        if "backend" in action and action.get("backend") not in ("host", "sandbox", None):
            _err(errors, f"{path}.backend", "enum", "host or sandbox")
        if "authority" in action and action.get("authority") not in _AUTHORITIES:
            _err(errors, f"{path}.authority", "enum", "invalid authority kind")
        for key in ("argv", "capabilities", "network", "targets"):
            if key in action and not _str_list(action.get(key), max_items=200, max_len=2048):
                _err(errors, f"{path}.{key}", "type", "bounded string array")
        if action.get("approval_digest") not in (None, "") and not _is_hex(
            action.get("approval_digest")
        ):
            _err(errors, f"{path}.approval_digest", "hash", "sha256 hex")
        if (
            "approval_id" in action
            and action.get("approval_id") not in (None, "")
            and not _is_text(action.get("approval_id"), max_len=128)
        ):
            _err(errors, f"{path}.approval_id", "type", "string")
        for key in ("exit_code",):
            if action.get(key) is not None and not _is_int(
                action.get(key), minimum=-(10**6), maximum=10**6
            ):
                _err(errors, f"{path}.{key}", "type", "integer or null")
        for key in ("duration_ms", "output_bytes"):
            if action.get(key) is not None and not _is_int(
                action.get(key), minimum=0, maximum=2**53 - 1
            ):
                _err(errors, f"{path}.{key}", "type", "non-negative integer or null")
        for key in ("output_sha256", "shell_payload_sha256"):
            if action.get(key) not in (None, "") and not _is_hex(action.get(key)):
                _err(errors, f"{path}.{key}", "hash", "sha256 hex")
        for key in (
            "outcome_unknown",
            "external_side_effect",
            "truncated_view",
            "approval_required",
            "grant_revoked",
        ):
            if key in action and not isinstance(action.get(key), bool):
                _err(errors, f"{path}.{key}", "type", "boolean")
        artifact = action.get("artifact")
        if artifact is not None and not isinstance(artifact, dict):
            _err(errors, f"{path}.artifact", "type", "object or null")


def _validate_checks(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    checks = receipt.get("checks")
    if not _check_list(errors, checks, "checks", MAX_CHECKS):
        return
    for index, check in enumerate(checks or []):
        path = f"checks[{index}]"
        if not isinstance(check, dict):
            _err(errors, path, "type", "expected object")
            continue
        if not _is_text(check.get("id"), max_len=128, allow_empty=False):
            _err(errors, f"{path}.id", "required", "non-empty id")
        if not _is_text(check.get("command"), max_len=4096, allow_empty=False):
            _err(errors, f"{path}.command", "required", "non-empty command")
        if "argv" in check and not _str_list(check.get("argv"), max_items=200, max_len=2048):
            _err(errors, f"{path}.argv", "type", "string array")
        if check.get("result") not in CHECK_RESULTS:
            _err(errors, f"{path}.result", "enum", "pass/fail/unknown")
        if check.get("exit_code") is not None and not _is_int(
            check.get("exit_code"), minimum=-(10**6), maximum=10**6
        ):
            _err(errors, f"{path}.exit_code", "type", "integer or null")
        if "started_by" in check and check.get("started_by") not in (
            "harness",
            "model",
            "verifier",
            "wrapper",
        ):
            _err(errors, f"{path}.started_by", "enum", "invalid starter")
        for key in ("on_final_diff", "declared"):
            if key in check and not isinstance(check.get(key), bool):
                _err(errors, f"{path}.{key}", "type", "boolean")
        if "ts" in check and check.get("ts") not in (None, "") and not _is_time(check.get("ts")):
            _err(errors, f"{path}.ts", "time", "RFC3339 timestamp")
        for key in ("completed_at",):
            if check.get(key) not in (None, "") and not _is_time(check.get(key)):
                _err(errors, f"{path}.{key}", "time", "RFC3339 timestamp")
        if (
            "duration_ms" in check
            and check.get("duration_ms") is not None
            and not _is_int(check.get("duration_ms"), minimum=0, maximum=2**53 - 1)
        ):
            _err(errors, f"{path}.duration_ms", "type", "non-negative integer")
        if (
            "output_sha256" in check
            and check.get("output_sha256") not in (None, "")
            and not _is_hex(check.get("output_sha256"))
        ):
            _err(errors, f"{path}.output_sha256", "hash", "sha256 hex")
        tamper = check.get("tamper")
        if tamper is not None:
            if not isinstance(tamper, dict):
                _err(errors, f"{path}.tamper", "type", "object")
            else:
                for key, value in tamper.items():
                    if not isinstance(value, bool):
                        _err(errors, f"{path}.tamper.{key}", "type", "boolean")


def _validate_usage(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    usage = receipt.get("usage")
    if not _check_obj(errors, usage, "usage"):
        return
    if not _is_int(usage.get("requests"), minimum=0, maximum=10**9):
        _err(errors, "usage.requests", "type", "non-negative integer")
    if usage.get("usage_basis") not in _USAGE_BASES:
        _err(errors, "usage.usage_basis", "enum", "invalid usage_basis")
    cost = usage.get("cost")
    if not _check_obj(errors, cost, "usage.cost"):
        return
    if not isinstance(cost.get("known"), bool):
        _err(errors, "usage.cost.known", "type", "boolean")
    if (
        "usd" in cost
        and cost.get("usd") is not None
        and not _is_num(cost.get("usd"), minimum=0, maximum=1e9)
    ):
        _err(errors, "usage.cost.usd", "type", "non-negative number or null")
    if "unknown_calls" in cost and not _is_int(cost.get("unknown_calls"), minimum=0):
        _err(errors, "usage.cost.unknown_calls", "type", "non-negative integer")
    tokens = usage.get("tokens")
    if tokens is not None:
        if not isinstance(tokens, dict):
            _err(errors, "usage.tokens", "type", "object")
        else:
            for key, value in tokens.items():
                if value is not None and not _is_int(value, minimum=0, maximum=10**15):
                    _err(errors, f"usage.tokens.{key}", "type", "non-negative integer or null")
    if (
        "wall_ms" in usage
        and usage.get("wall_ms") is not None
        and not _is_int(usage.get("wall_ms"), minimum=0, maximum=10**15)
    ):
        _err(errors, "usage.wall_ms", "type", "non-negative integer")


def _validate_disclosures(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    disclosures = receipt.get("disclosures")
    if not _check_obj(errors, disclosures, "disclosures"):
        return
    if not isinstance(disclosures.get("complete"), bool):
        _err(errors, "disclosures.complete", "type", "boolean")
    if "flags" in disclosures and not _str_list(disclosures.get("flags"), max_items=32, max_len=64):
        _err(errors, "disclosures.flags", "type", "string array")
    for key in ("omissions", "coverage_gaps"):
        if key in disclosures and not _is_int(disclosures.get(key), minimum=0):
            _err(errors, f"disclosures.{key}", "type", "non-negative integer")
    for key in ("unknown_cost", "partial_usage"):
        if key in disclosures and not isinstance(disclosures.get(key), bool):
            _err(errors, f"disclosures.{key}", "type", "boolean")
    limits = receipt.get("limits_disclosed")
    if not _check_list(errors, limits, "limits_disclosed", MAX_LIMITS):
        return
    if len(limits or []) < 3:
        _err(errors, "limits_disclosed", "required", "at least 3 mandatory limit disclosures")
    for index, item in enumerate(limits or []):
        if not _is_text(item, max_len=2000, allow_empty=False):
            _err(errors, f"limits_disclosed[{index}]", "type", "non-empty string")
    redaction = receipt.get("redaction")
    if not _check_obj(errors, redaction, "redaction"):
        return
    if redaction.get("mode") not in ("minimized", "raw_opt_in"):
        _err(errors, "redaction.mode", "enum", "minimized or raw_opt_in")
    if not isinstance(redaction.get("raw_content_included"), bool):
        _err(errors, "redaction.raw_content_included", "type", "boolean")
    if redaction.get("raw_content_included") is True and redaction.get("mode") != "raw_opt_in":
        _err(errors, "redaction.raw_content_included", "consistency", "requires mode=raw_opt_in")


def _validate_signatures(receipt: dict[str, Any], errors: list[dict[str, str]]) -> None:
    signatures = receipt.get("signatures", [])
    if not _check_list(errors, signatures, "signatures", 16):
        return
    for index, sig in enumerate(signatures or []):
        path = f"signatures[{index}]"
        if not isinstance(sig, dict):
            _err(errors, path, "type", "object")
            continue
        if sig.get("alg") not in ("ed25519", "sigstore"):
            _err(errors, f"{path}.alg", "enum", "ed25519 or sigstore")
        if not _is_text(sig.get("scheme", ""), max_len=64):
            _err(errors, f"{path}.scheme", "type", "string")
        if sig.get("alg") == "ed25519":
            if not _is_text(sig.get("public_key"), max_len=128, allow_empty=False):
                _err(errors, f"{path}.public_key", "required", "base64 ed25519 public key")
            if not _is_text(sig.get("signature"), max_len=256, allow_empty=False):
                _err(errors, f"{path}.signature", "required", "base64 signature")
            if not _is_hex(sig.get("signed_hash")):
                _err(errors, f"{path}.signed_hash", "hash", "sha256 hex")
            if sig.get("trust_anchor") not in ("local-key", "pinned", "sigstore-oidc"):
                _err(errors, f"{path}.trust_anchor", "enum", "trust anchor label")
            if sig.get("label") not in ("unsigned-local", "ci-sigstore", "trusted-key"):
                _err(errors, f"{path}.label", "enum", "signature label")
        if "identity" in sig and not _is_text(sig.get("identity"), max_len=128):
            _err(errors, f"{path}.identity", "type", "string")


def validate_receipt(receipt: Any) -> list[dict[str, str]]:
    """Validate the Work Receipt v0.1 structure; returns error rows (empty = ok)."""
    errors: list[dict[str, str]] = []
    if not isinstance(receipt, dict):
        return [{"path": "$", "code": "type", "detail": "receipt must be a JSON object"}]
    if receipt.get("receipt_version") != SCHEMA_VERSION:
        _err(errors, "receipt_version", "version", f"must be {SCHEMA_VERSION}")
    if not _is_text(receipt.get("receipt_id"), max_len=128, allow_empty=False):
        _err(errors, "receipt_id", "required", "non-empty id")
    if not _is_time(receipt.get("created_at")):
        _err(errors, "created_at", "time", "RFC3339 timestamp")
    _validate_producer(receipt, errors)
    _validate_provenance(receipt, errors)
    _validate_task(receipt, errors)
    _validate_workspace(receipt, errors)
    _validate_context(receipt, errors)
    _validate_authority(receipt, errors)
    _validate_actions(receipt, errors)
    _validate_checks(receipt, errors)
    deliverables = receipt.get("deliverables")
    if not _check_obj(errors, deliverables, "deliverables"):
        pass
    else:
        if "files" in deliverables and not _check_list(
            errors, deliverables.get("files"), "deliverables.files", MAX_FILES
        ):
            pass
    _validate_usage(receipt, errors)
    _validate_disclosures(receipt, errors)
    _validate_signatures(receipt, errors)
    if "receipt_hash" in receipt and not _is_hex(receipt.get("receipt_hash")):
        _err(errors, "receipt_hash", "hash", "sha256 hex")
    return errors


# ─── policy ─────────────────────────────────────────────────────────────────

DEFAULT_POLICY: dict[str, Any] = {
    "policy_version": POLICY_VERSION,
    "name": "default-work-receipt-policy",
    "allowed_provenance": ["runtime_bound", "observed_hook", "reexecuted"],
    "trust": {
        "require_signature": True,
        "allow_local_identity": True,
        "local_public_keys": [],
        "sigstore_identities": [],
    },
    "required_checks": [],
    "require_final_diff_checks": True,
    "test_edit_policy": "require_approval",
    "test_paths": [],
    "max_unsandboxed_actions": None,
    "allowed_models": [],
    "allowed_routes": [],
    "skill_hashes": {"allowed": [], "revoked": []},
    "plugin_hashes": {"allowed": [], "revoked": []},
    "require_approval_for_unsandboxed": False,
    "require_approval_for_consequential": False,
    "require_sandbox": False,
    "require_known_cost": False,
    "max_cost_usd": None,
    "fail_on_gaps": True,
    "base_branch": None,
    "require_git": True,
    "require_base_commit_ancestor": True,
    "ignore_paths": [".machina/**", ".git/**"],
    "require_limits_disclosed": True,
    "max_bundle_bytes": 8_000_000,
}

_POLICY_KEYS = frozenset(DEFAULT_POLICY)


def normalize_policy(raw: Any) -> dict[str, Any]:
    """Merge a user policy over defaults (deep for nested trust/hash objects)."""
    policy = {
        key: (
            dict(value)
            if isinstance(value, dict)
            else list(value)
            if isinstance(value, list)
            else value
        )
        for key, value in DEFAULT_POLICY.items()
    }
    if raw is None:
        return policy
    if not isinstance(raw, dict):
        raise ValueError("policy must be a JSON/YAML mapping")
    for key, value in raw.items():
        if key == "policy_version":
            if value != POLICY_VERSION:
                raise ValueError(f"unsupported policy_version: {value!r}")
            continue
        if key not in _POLICY_KEYS:
            raise ValueError(f"unknown policy key: {key}")
        if key in ("trust", "skill_hashes", "plugin_hashes") and isinstance(value, dict):
            merged = dict(policy[key])
            merged.update(value)
            policy[key] = merged
        else:
            policy[key] = value
    return policy


def validate_policy(raw: Any) -> list[dict[str, str]]:
    """Validate a policy mapping (after or before normalization)."""
    errors: list[dict[str, str]] = []
    try:
        policy = normalize_policy(raw)
    except ValueError as error:
        return [{"path": "policy", "code": "invalid", "detail": str(error)}]
    if not _is_text(policy.get("name"), max_len=128, allow_empty=False):
        _err(errors, "name", "type", "non-empty string")
    allowed = policy.get("allowed_provenance")
    if not isinstance(allowed, list) or any(item not in PROVENANCE_LEVELS for item in allowed):
        _err(errors, "allowed_provenance", "enum", "list of provenance levels")
    trust = policy.get("trust")
    if not isinstance(trust, dict):
        _err(errors, "trust", "type", "object")
    else:
        for key in ("require_signature", "allow_local_identity"):
            if not isinstance(trust.get(key), bool):
                _err(errors, f"trust.{key}", "type", "boolean")
        for key in ("local_public_keys", "sigstore_identities"):
            if not _str_list(trust.get(key), max_items=64, max_len=256):
                _err(errors, f"trust.{key}", "type", "string array")
    checks = policy.get("required_checks")
    if not isinstance(checks, list) or len(checks) > 64:
        _err(errors, "required_checks", "type", "array of up to 64 check declarations")
    else:
        for index, item in enumerate(checks):
            if isinstance(item, str):
                if not item.strip() or len(item) > 512:
                    _err(errors, f"required_checks[{index}]", "type", "non-empty bounded string")
            elif isinstance(item, dict):
                if not isinstance(item.get("command"), str) or not item["command"].strip():
                    _err(errors, f"required_checks[{index}].command", "required", "command string")
                if "declared_only" in item and not isinstance(item["declared_only"], bool):
                    _err(errors, f"required_checks[{index}].declared_only", "type", "boolean")
            else:
                _err(errors, f"required_checks[{index}]", "type", "string or object")
    if not isinstance(policy.get("require_final_diff_checks"), bool):
        _err(errors, "require_final_diff_checks", "type", "boolean")
    if policy.get("test_edit_policy") not in ("allow", "forbid", "require_approval"):
        _err(errors, "test_edit_policy", "enum", "allow/forbid/require_approval")
    if not _str_list(policy.get("test_paths"), max_items=64, max_len=256):
        _err(errors, "test_paths", "type", "string array")
    limit = policy.get("max_unsandboxed_actions")
    if limit is not None and not _is_int(limit, minimum=0, maximum=10**6):
        _err(errors, "max_unsandboxed_actions", "type", "non-negative integer or null")
    for key in ("allowed_models", "allowed_routes"):
        if not _str_list(policy.get(key), max_items=256, max_len=256):
            _err(errors, f"{key}", "type", "string array")
    for key in ("skill_hashes", "plugin_hashes"):
        value = policy.get(key)
        if not isinstance(value, dict):
            _err(errors, key, "type", "object")
            continue
        for sub in ("allowed", "revoked"):
            items = value.get(sub, [])
            if not isinstance(items, list) or any(
                not _is_hex(normalize_hash(item) or "") for item in items
            ):
                _err(errors, f"{key}.{sub}", "hash", "array of sha256 hex")
    for key in (
        "require_approval_for_unsandboxed",
        "require_approval_for_consequential",
        "require_sandbox",
        "require_known_cost",
        "fail_on_gaps",
        "require_git",
        "require_base_commit_ancestor",
        "require_limits_disclosed",
    ):
        if not isinstance(policy.get(key), bool):
            _err(errors, key, "type", "boolean")
    if policy.get("max_cost_usd") is not None and not _is_num(
        policy.get("max_cost_usd"), minimum=0, maximum=1e9
    ):
        _err(errors, "max_cost_usd", "type", "non-negative number or null")
    if policy.get("base_branch") is not None and not _is_text(
        policy.get("base_branch"), max_len=256
    ):
        _err(errors, "base_branch", "type", "string or null")
    if not _str_list(policy.get("ignore_paths"), max_items=128, max_len=512):
        _err(errors, "ignore_paths", "type", "string array")
    if not _is_int(policy.get("max_bundle_bytes"), minimum=1024, maximum=100_000_000):
        _err(errors, "max_bundle_bytes", "type", "bounded positive integer")
    return errors


def validate_bundle_manifest(manifest: Any) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if not isinstance(manifest, dict):
        return [{"path": "$", "code": "type", "detail": "manifest must be an object"}]
    if manifest.get("bundle_version") != BUNDLE_VERSION:
        _err(errors, "bundle_version", "version", f"must be {BUNDLE_VERSION}")
    if not _is_hex(manifest.get("receipt_hash")):
        _err(errors, "receipt_hash", "hash", "sha256 hex")
    files = manifest.get("files")
    if _check_list(errors, files, "files", 1000):
        for index, item in enumerate(files or []):
            if not isinstance(item, dict):
                _err(errors, f"files[{index}]", "type", "object")
                continue
            if (
                not _is_text(item.get("path"), max_len=512, allow_empty=False)
                or safe_relative_path(item.get("path")) is None
                and item.get("path") != "receipt.json"
            ):
                # bundle manifest paths include receipt.json, README.md, receipt.html etc.
                if safe_relative_path(item.get("path")) is None:
                    _err(errors, f"files[{index}].path", "path", "safe relative path")
            if not _is_hex(item.get("sha256")):
                _err(errors, f"files[{index}].sha256", "hash", "sha256 hex")
            if not _is_int(item.get("bytes"), minimum=0, maximum=2**53 - 1):
                _err(errors, f"files[{index}].bytes", "type", "non-negative integer")
    return errors


def validate_policy_object(raw: Any) -> dict[str, Any]:
    errors = validate_policy(raw)
    if errors:
        detail = "; ".join(
            f"{item['path']}: {item['code']} {item.get('detail', '')}".strip()
            for item in errors[:5]
        )
        raise ValueError(f"invalid policy: {detail}")
    return normalize_policy(raw)


def safe_excerpt(value: Any, limit: int = 240) -> str:
    return redact_text(value, limit=limit)


__all__ = [
    "BUNDLE_VERSION",
    "DEFAULT_POLICY",
    "MAX_ACTIONS",
    "MAX_CHECKS",
    "MAX_FILES",
    "POLICY_VERSION",
    "normalize_policy",
    "safe_excerpt",
    "validate_bundle_manifest",
    "validate_policy",
    "validate_policy_object",
    "validate_receipt",
]
