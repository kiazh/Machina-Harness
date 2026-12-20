"""External-harness wrapping with honest provenance labels.

``machina receipt wrap`` observes an external harness process (Claude Code,
Codex, OpenCode, Hermes, or a generic command) at the process + workspace
level, optionally reads hook events emitted by the Machina Agent Plugin, and
labels the receipt ``observed_hook`` — never ``runtime_bound``. A manifest
supplied by an external agent without observation is labeled
``self_reported``. Only the verifier's own clean-copy re-execution can produce
``reexecuted``.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machina.receipts import assembler
from machina.receipts.bundle import export_bundle
from machina.receipts.canonical import (
    LIMITS_DISCLOSED_BASE,
    SCHEMA_VERSION,
    normalize_hash,
    redact_text,
    safe_relative_path,
    sha256_bytes,
    sha256_json,
    sha256_text,
)
from machina.receipts.rules import (
    compute_diff_hash,
    compute_manifest_hash,
    disclosure_flags,
    normalize_file_entry,
    provenance_honest,
    wrap_provenance,
)
from machina.receipts.signing import unsigned_receipt_hash

SUPPORTED_HARNESSES = (
    "claude",
    "claude-code",
    "codex",
    "opencode",
    "hermes",
    "generic",
    "external",
)
MAX_COMMAND_TIMEOUT_S = 3600
MAX_HOOK_EVENTS = 1000


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _version() -> str:
    try:
        from machina import __version__

        return str(__version__)
    except Exception:
        return "unknown"


def _base_producer_name() -> str:
    return "machina"


def _parse_hooks(path: str | Path | None) -> tuple[list[dict[str, Any]], str | None]:
    if not path:
        return [], None
    target = Path(path).expanduser()
    if not target.is_file():
        raise ValueError("hook events file not found")
    if target.stat().st_size > 2_000_000:
        raise ValueError("hook events file exceeds 2 MB bound")
    raw = target.read_bytes()
    events: list[dict[str, Any]] = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
        if len(events) >= MAX_HOOK_EVENTS:
            break
    return events, sha256_bytes(raw)


def _hook_actions(events: list[dict[str, Any]], fallback_ts: str) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for event in events:
        name = str(
            event.get("tool") or event.get("tool_name") or event.get("hook_event_name") or "hook"
        )
        kind = str(event.get("type") or event.get("hook_event_name") or "hook")
        if kind in ("PreToolUse", "PostToolUse", "tool_call", "tool_use", "tool"):
            ts = str(event.get("ts") or event.get("timestamp") or fallback_ts)
            actions.append(
                {
                    "index": len(actions),
                    "ts": ts,
                    "completed_at": None,
                    "tool": redact_text(name, limit=128),
                    "operation": "hook.observed",
                    "argv": [],
                    "cwd": ".",
                    "targets": [],
                    "capabilities": ["observed_hook"],
                    "network": [],
                    "mode": "ask",
                    "backend": "host",
                    "authority": "none",
                    "approval_id": None,
                    "approval_digest": None,
                    "approval_required": False,
                    "status": "unknown",
                    "exit_code": None,
                    "duration_ms": None,
                    "output_sha256": None,
                    "output_bytes": None,
                    "output_excerpt": "",
                    "artifact": None,
                    "external_side_effect": True,
                    "outcome_unknown": True,
                    "truncated_view": False,
                    "redacted": True,
                    "observed_by": "hook",
                }
            )
        if len(actions) >= 200:
            break
    return actions


def _workspace_files(
    repo: Path, base_commit: str, workspace_root: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Compute before/after file entries from base commit to current worktree."""
    if not base_commit:
        return (
            [],
            [
                {
                    "code": "base_commit_missing",
                    "path": "",
                    "detail": "wrapper started outside a git workspace with a HEAD commit",
                }
            ],
            "",
        )
    probe = assembler._git(repo, ["rev-parse", "--is-inside-work-tree"], timeout=5)
    if probe is None or probe.returncode != 0 or probe.stdout.strip() != b"true":
        return (
            [],
            [{"code": "git_unavailable", "path": "", "detail": "workspace is not a git worktree"}],
            "",
        )
    changes = assembler._git_changed(repo, base_commit)
    files: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    for rel, change in sorted(changes.items()):
        before_exists, before_hash, _bs, before_binary = assembler._git_blob(repo, base_commit, rel)
        digest, size, binary_now, error = assembler._hash_workspace_file(repo / rel)
        if error:
            gaps.append({"code": "unbound_file", "path": rel, "detail": error})
            continue
        if change == "added" and not before_exists:
            before_hash = None
        after_hash = digest
        if after_hash is None and change != "deleted":
            gaps.append(
                {"code": "unbound_file", "path": rel, "detail": "missing or unreadable file"}
            )
            continue
        if before_hash == after_hash:
            continue
        entry = {
            "path": rel,
            "change": "added"
            if before_hash is None and after_hash is not None
            else "deleted"
            if after_hash is None
            else "modified",
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "binary": before_binary or binary_now,
            "size_after": size if after_hash is not None else 0,
            "additions": 0,
            "deletions": 0,
        }
        try:
            normalize_file_entry(entry)
        except ValueError:
            gaps.append({"code": "unsafe_path", "path": rel})
            continue
        files.append(entry)
    head = assembler._git(repo, ["rev-parse", "HEAD"], timeout=5)
    head_value = (
        head.stdout.decode("utf-8", "replace").strip()
        if head is not None and head.returncode == 0
        else ""
    )
    return files, gaps, head_value


def _run_check(argv: list[str], cwd: Path, timeout_s: int = 120) -> dict[str, Any]:
    started = time.monotonic()
    try:
        result = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            timeout=timeout_s,
            check=False,
            shell=False,
            stdin=subprocess.DEVNULL,
        )
        exit_code: int | None = result.returncode
        output = (result.stdout or b"") + (result.stderr or b"")
        timed_out = False
    except subprocess.TimeoutExpired as error:
        exit_code = None
        output = (error.stdout or b"") + (error.stderr or b"")
        timed_out = True
    except OSError as error:
        exit_code = None
        output = f"check could not start: {type(error).__name__}".encode()
        timed_out = False
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "output_sha256": sha256_bytes(output),
        "output_excerpt": redact_text(output.decode("utf-8", "replace"), limit=400),
        "result": "unknown" if exit_code is None else ("pass" if exit_code == 0 else "fail"),
    }


def _load_self_reported(path: str | Path | None) -> dict[str, Any]:
    if not path:
        return {}
    target = Path(path).expanduser()
    if not target.is_file():
        raise ValueError("self-reported manifest not found")
    if target.stat().st_size > 1_000_000:
        raise ValueError("self-reported manifest exceeds 1 MB bound")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"self-reported manifest is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("self-reported manifest must be a JSON object")
    return data


def build_wrapper_receipt(
    *,
    harness: str,
    task: str,
    repo: str | Path,
    base_state: dict[str, Any],
    started_at: datetime,
    finalized_at: datetime,
    outcome: str,
    exit_code: int | None,
    files: list[dict[str, Any]],
    coverage_gaps: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    hook_events: list[dict[str, Any]],
    hook_sha256: str | None,
    command_argv: list[str] | None,
    self_reported: dict[str, Any] | None = None,
    final_diff_at: str | None = None,
    observed: bool = True,
) -> dict[str, Any]:
    """Construct a schema-valid receipt with a non-inflated provenance label."""
    self_reported = self_reported or {}
    level = wrap_provenance(observed=observed, self_reported=bool(self_reported))
    capture = "process_wrap" if observed else "external_manifest"
    repo_path = Path(repo).expanduser()
    try:
        repo_path = repo_path.resolve()
    except OSError:
        pass
    base_commit = str(base_state.get("base_commit") or "")
    workspace_root = str(base_state.get("workspace_root") or repo_path)
    hook_actions = _hook_actions(hook_events, _iso(finalized_at))
    actions = hook_actions
    checks_payload = list(checks)
    normalized_entries: list[dict[str, Any]] = []
    for raw in files:
        try:
            normalized_entries.append(normalize_file_entry(raw))
        except ValueError:
            coverage_gaps.append({"code": "unsafe_path", "path": str(raw.get("path") or "")})
    diff_hash = compute_diff_hash(base_commit, normalized_entries)
    manifest_hash = compute_manifest_hash(normalized_entries)
    timing = (finalized_at - started_at).total_seconds()
    wall_ms = max(0, int(timing * 1000))
    usage = {
        "requests": 0,
        "tokens": {
            "input": None,
            "uncached_input": None,
            "cache_read": None,
            "cache_write": None,
            "output": None,
            "total": None,
        },
        "usage_basis": "missing",
        "cost": {"known": False, "usd": None, "unknown_calls": 0, "price_version": None},
        "wall_ms": wall_ms,
    }
    projection = {
        "mode": "unobserved",
        "protected": 0,
        "omitted": 0,
        "omission_disclosed": False,
        "omissions": [],
        "retrieval_hashes": [],
        "refusal": None,
    }
    base_flags_receipt = {
        "context": {"projection": projection},
        "usage": usage,
        "workspace": {"coverage_gaps": coverage_gaps},
    }
    flags = disclosure_flags(base_flags_receipt)
    lines = list(LIMITS_DISCLOSED_BASE)
    lines.extend(
        [
            "External harness wrapping: process start/exit and workspace diff were observed by Machina, "
            "but the harness's internal tool calls, approvals, context omissions, and policy decisions "
            "are not runtime-bound by Machina unless independently observed via hook events.",
            "No model usage/cost was reported to the wrapper; usage/cost are unknown.",
        ]
    )
    if hook_events:
        lines.append(
            f"Hook events were observed from the external harness ({len(hook_events)} event(s)); "
            "hook payloads are not broker-verified approvals or exit codes."
        )
    if self_reported:
        lines.append(
            "Self-reported claims were supplied by the external harness/agent and are not treated as "
            "observed evidence; their hash is recorded for provenance only."
        )
    else:
        lines.append("No self-reported external manifest was supplied.")
    if coverage_gaps:
        lines.append(
            f"Coverage gaps were detected: {len(coverage_gaps)} path(s) or conditions could not be bound."
        )
    lines.append(
        "Raw prompts, diffs, and tool outputs are excluded; only hashes and redacted bounded summaries are included."
    )
    if flags["flags"]:
        lines.append("Disclosed completeness flags: " + ", ".join(flags["flags"]) + ".")
    if not observed:
        lines.append(
            "This receipt contains only self-reported claims; no process or workspace observation was performed by Machina."
        )
    if any(len(item) > 2000 for item in lines):
        raise ValueError("limit disclosure exceeds 2000 chars")
    if harness not in SUPPORTED_HARNESSES:
        raise ValueError(f"unsupported harness: {harness!r}")
    if not provenance_honest(level, "machina", capture):
        raise ValueError("wrapper provenance would not be honest")
    external: dict[str, Any] = {
        "harness": harness,
        "observed_command_sha256": sha256_json(command_argv) if command_argv else None,
        "command_excerpt": redact_text(" ".join(command_argv or []), limit=200),
        "exit_code": exit_code,
        "hook_events_count": len(hook_events),
        "hook_events_sha256": hook_sha256,
        "self_reported_claims_sha256": sha256_json(self_reported) if self_reported else None,
    }
    task_payload = {
        "prompt_sha256": sha256_text(task or ""),
        "excerpt": redact_text(task or "", limit=160),
        "raw_content_included": False,
        "session_id": f"wrap-{harness}-{sha256_text(str(base_commit) + _iso(started_at))[:12]}",
        "turn_id": sha256_text(_iso(started_at) + str(exit_code))[:12],
        "agent_id": harness,
        "parent_session_id": None,
        "ancestry": [],
        "openspec": [],
        "started_at": _iso(started_at),
        "finalized_at": _iso(finalized_at),
        "duration_ms": wall_ms,
        "outcome": outcome,
        "external": external,
    }
    receipt: dict[str, Any] = {
        "receipt_version": SCHEMA_VERSION,
        "receipt_id": "wr-wrap-"
        + sha256_text(f"{harness}:{base_commit}:{_iso(started_at)}:{task or ''}")[:24],
        "created_at": _iso(finalized_at),
        "producer": {
            "name": "machina",
            "version": _version(),
            "surface": "wrapper",
        },
        "provenance_level": level,
        "provenance": {
            "level": level,
            "capture": capture,
            "finalization": "wrapped" if observed else "external",
            "harness": harness,
            "signals": (
                [
                    "process_start_exit",
                    "git_workspace_diff",
                    *(["hook_events"] if hook_events else []),
                ]
                if observed
                else ["external_manifest_only"]
            ),
        },
        "task": task_payload,
        "workspace": {
            "vcs": "git" if base_commit else "none",
            "repo": assembler._git_repo_slug(repo_path)
            or redact_text(str(base_state.get("workspace_name") or repo_path.name), limit=160),
            "workspace_hash": str(
                base_state.get("workspace_hash") or sha256_text(workspace_root)[:16]
            ),
            "workspace_name": redact_text(repo_path.name, limit=120),
            "base_commit": base_commit,
            "base_ref": redact_text(str(base_state.get("base_ref") or ""), limit=256),
            "head_at_finalize": "",
            "dirty_before": bool(base_state.get("dirty_before")),
            "files": files,
            "stats": {"files": len(files), "additions": 0, "deletions": 0},
            "manifest_hash": manifest_hash,
            "diff_hash": diff_hash,
            "snapshot": None,
            "coverage_gaps": coverage_gaps,
            "final_diff_at": final_diff_at or _iso(finalized_at),
        },
        "context": {
            "routes": [],
            "projection": projection,
            "compaction": {
                "compacted": False,
                "checkpoint_sha256": None,
                "ledger_sha256": None,
                "chunks": 0,
            },
            "memory_digest_sha256": None,
            "artifacts_referenced": [],
            "components": {"skills": [], "plugins": [], "mcp_servers": [], "agents": []},
        },
        "authority": {
            "mode": "ask",
            "policy_snapshot_sha256": sha256_json({"wrapper": harness, "level": level}),
            "grants": [],
            "approvals": [],
            "sandbox": {"backend": "host", "isolated": False, "limits": {"wrapper": True}},
            "capabilities": [f"external_harness:{harness}", "wrapped_observation"],
        },
        "actions": actions,
        "checks": checks_payload,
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
        "usage": usage,
        "disclosures": {
            "complete": flags["complete"],
            "flags": flags["flags"],
            "omissions": flags["omissions"],
            "unknown_cost": flags["unknown_cost"],
            "coverage_gaps": flags["coverage_gaps"],
            "partial_usage": flags["partial_usage"],
        },
        "limits_disclosed": lines,
        "redaction": {
            "mode": "minimized",
            "raw_content_included": False,
            "limits": "Hashes, counts, and redacted bounded summaries only; raw prompts, diffs, and tool outputs are excluded by default.",
        },
    }
    return receipt


def wrap_command(
    command: list[str],
    *,
    harness: str = "generic",
    task: str = "",
    repo: str | Path = ".",
    out_dir: str | Path | None = None,
    hooks_file: str | Path | None = None,
    self_reported_file: str | Path | None = None,
    checks: list[str] | None = None,
    timeout_s: int = MAX_COMMAND_TIMEOUT_S,
    signer: str = "local",
    stream: bool = True,
    runner: Callable[..., Any] | None = None,
    key: Any | None = None,
    key_path: Path | None = None,
) -> dict[str, Any]:
    """Run an external harness command under process/workspace observation."""
    if not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError("wrap requires a non-empty command argv")
    if harness not in SUPPORTED_HARNESSES:
        raise ValueError(f"unsupported harness: {harness!r}")
    repo_path = Path(repo).expanduser()
    try:
        repo_path = repo_path.resolve()
    except OSError:
        pass
    if not repo_path.is_dir():
        raise ValueError("repo directory not found")
    base_state = assembler.base_workspace_state(repo_path)
    hook_events, hook_sha = _parse_hooks(hooks_file)
    self_reported = _load_self_reported(self_reported_file)
    started_at = _now()
    started_mono = time.monotonic()
    exit_code: int | None = None
    outcome = "completed"
    if runner is not None:
        result = runner(command, repo_path)
        exit_code = getattr(result, "returncode", result if isinstance(result, int) else None)
    else:
        try:
            if stream:
                completed = subprocess.run(
                    command, cwd=str(repo_path), check=False, timeout=timeout_s
                )
                exit_code = completed.returncode
            else:
                completed = subprocess.run(
                    command,
                    cwd=str(repo_path),
                    capture_output=True,
                    check=False,
                    timeout=timeout_s,
                    text=True,
                )
                exit_code = completed.returncode
        except FileNotFoundError:
            exit_code = 127
            outcome = "failed"
        except subprocess.TimeoutExpired:
            exit_code = None
            outcome = "timed_out"
        except OSError:
            exit_code = 126
            outcome = "failed"
    if isinstance(exit_code, int) and exit_code != 0 and outcome == "completed":
        outcome = "failed"
    finalized_at = _now()
    final_diff_at = _iso(finalized_at)
    files, gaps, head = _workspace_files(
        repo_path,
        str(base_state.get("base_commit") or ""),
        str(base_state.get("workspace_root") or repo_path),
    )
    checks_payload: list[dict[str, Any]] = []
    for index, check_command in enumerate(checks or []):
        check_command = str(check_command)
        if any(ch in ";|&<>`$()\r\n" for ch in check_command):
            gaps.append(
                {
                    "code": "check_not_reexecutable",
                    "path": "",
                    "detail": f"check {index} contains shell syntax",
                }
            )
            continue
        try:
            argv = shlex.split(check_command)
        except ValueError:
            gaps.append(
                {
                    "code": "check_not_reexecutable",
                    "path": "",
                    "detail": f"check {index} is not parseable argv",
                }
            )
            continue
        if not argv:
            continue
        ran = _run_check(argv, repo_path)
        checks_payload.append(
            {
                "id": f"check_{index}",
                "command": redact_text(check_command, limit=4096),
                "argv": [redact_text(item, limit=1024) for item in argv],
                "cwd": ".",
                "exit_code": ran["exit_code"],
                "duration_ms": ran["duration_ms"],
                "result": ran["result"],
                "started_by": "wrapper",
                "declared": True,
                "on_final_diff": True,
                "completed_at": _iso(_now()),
                "ts": _iso(finalized_at),
                "environment": {"os": sys.platform},
                "output_sha256": ran["output_sha256"],
                "output_excerpt": ran["output_excerpt"],
                "tamper": {"tests_modified": False, "outside_scope": False, "skipped": False},
            }
        )
    receipt = build_wrapper_receipt(
        harness=harness,
        task=task,
        repo=repo_path,
        base_state=base_state,
        started_at=started_at,
        finalized_at=finalized_at,
        outcome=outcome,
        exit_code=exit_code,
        files=files,
        coverage_gaps=gaps,
        checks=checks_payload,
        hook_events=hook_events,
        hook_sha256=hook_sha,
        command_argv=command,
        self_reported=self_reported or None,
        final_diff_at=final_diff_at,
        observed=True,
    )
    receipt["workspace"]["head_at_finalize"] = redact_text(head, limit=128)
    bundle: dict[str, Any] | None = None
    if out_dir is not None:
        bundle = export_bundle(receipt, out_dir, signer=signer, key=key, key_path=key_path)
        receipt = bundle["receipt"]
    return {
        "receipt": receipt,
        "receiptId": receipt.get("receipt_id"),
        "receiptHash": unsigned_receipt_hash(receipt),
        "provenanceLevel": receipt.get("provenance_level"),
        "exitCode": exit_code,
        "outcome": outcome,
        "bundle": bundle,
        "peak_wall_ms": max(0, int((time.monotonic() - started_mono) * 1000)),
    }


def wrap_self_reported_manifest(
    manifest: dict[str, Any],
    *,
    harness: str = "external",
    task: str = "",
    repo: str | Path = ".",
    out_dir: str | Path | None = None,
    signer: str = "local",
    key: Any | None = None,
    key_path: Path | None = None,
) -> dict[str, Any]:
    """Build a ``self_reported`` receipt from an external agent manifest."""
    if harness not in SUPPORTED_HARNESSES:
        raise ValueError(f"unsupported harness: {harness!r}")
    repo_path = Path(repo).expanduser()
    try:
        repo_path = repo_path.resolve()
    except OSError:
        pass
    base_state = assembler.base_workspace_state(repo_path)
    now = _now()
    files: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    # Self-reported files are only used as *claims*; bind actual workspace
    # bytes when git is available so a forged claim fails hash verification.
    actual_files, actual_gaps, head = _workspace_files(
        repo_path,
        str(base_state.get("base_commit") or ""),
        str(base_state.get("workspace_root") or repo_path),
    )
    files = actual_files
    gaps.extend(actual_gaps)
    claimed_files = manifest.get("files") if isinstance(manifest.get("files"), list) else []
    for claimed in claimed_files:
        if not isinstance(claimed, dict):
            continue
        path = safe_relative_path(claimed.get("path"))
        claimed_hash = normalize_hash(claimed.get("after_sha256"))
        if path is None:
            gaps.append({"code": "unsafe_path", "path": str(claimed.get("path") or "")})
            continue
        actual = next((item for item in files if item["path"] == path), None)
        actual_hash = actual.get("after_sha256") if actual else None
        if claimed_hash and actual_hash != claimed_hash:
            gaps.append({"code": "self_reported_file_mismatch", "path": path})
    checks: list[dict[str, Any]] = []
    for index, claimed in enumerate(
        manifest.get("checks") if isinstance(manifest.get("checks"), list) else []
    ):
        if not isinstance(claimed, dict):
            continue
        command = str(claimed.get("command") or "")
        if not command:
            continue
        raw_argv = claimed.get("argv")
        if isinstance(raw_argv, list):
            argv = [redact_text(str(item), limit=1024) for item in raw_argv][:200]
        elif not any(ch in ";|&<>`$()\r\n" for ch in command):
            try:
                argv = [redact_text(item, limit=1024) for item in shlex.split(command)][:200]
            except ValueError:
                argv = []
        else:
            argv = []
        checks.append(
            {
                "id": f"check_{index}",
                "command": redact_text(command, limit=4096),
                "argv": argv,
                "cwd": ".",
                "exit_code": claimed.get("exit_code")
                if isinstance(claimed.get("exit_code"), int)
                else None,
                "duration_ms": claimed.get("duration_ms")
                if isinstance(claimed.get("duration_ms"), int)
                else None,
                "result": str(claimed.get("result") or "unknown")
                if claimed.get("result") in ("pass", "fail", "unknown")
                else "unknown",
                "started_by": "wrapper",
                "declared": False,
                "on_final_diff": False,
                "completed_at": _iso(now),
                "ts": _iso(now),
                "environment": {},
                "output_sha256": normalize_hash(claimed.get("output_sha256")),
                "output_excerpt": redact_text(claimed.get("output_excerpt") or "", limit=240),
                "tamper": {"tests_modified": False, "outside_scope": False, "skipped": False},
                "self_reported": True,
            }
        )
    receipt = build_wrapper_receipt(
        harness=harness,
        task=task or str(manifest.get("task") or ""),
        repo=repo_path,
        base_state=base_state,
        started_at=now,
        finalized_at=now,
        outcome="self_reported",
        exit_code=None,
        files=files,
        coverage_gaps=gaps,
        checks=checks,
        hook_events=[],
        hook_sha256=None,
        command_argv=None,
        self_reported=manifest,
        final_diff_at=_iso(now),
        observed=False,
    )
    receipt["workspace"]["head_at_finalize"] = redact_text(head, limit=128)
    bundle: dict[str, Any] | None = None
    if out_dir is not None:
        bundle = export_bundle(receipt, out_dir, signer=signer, key=key, key_path=key_path)
        receipt = bundle["receipt"]
    return {
        "receipt": receipt,
        "receiptId": receipt.get("receipt_id"),
        "receiptHash": unsigned_receipt_hash(receipt),
        "provenanceLevel": receipt.get("provenance_level"),
        "bundle": bundle,
    }


__all__ = [
    "MAX_COMMAND_TIMEOUT_S",
    "SUPPORTED_HARNESSES",
    "build_wrapper_receipt",
    "wrap_command",
    "wrap_self_reported_manifest",
]
