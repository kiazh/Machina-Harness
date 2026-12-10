"""Workspace-scoped OpenSpec inspection, with no external commands or writes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections import Counter

import yaml

from machina.core.openspec import (
    MAX_FILE_BYTES,
    SpecTask,
    capabilities,
    compare_delta,
    directories,
    is_slug,
    tasks,
    validate_spec,
)
from machina.memory.redaction import redact_secrets
from machina.tools.base import registry
from machina.tools.file import _open_secure_read, resolve_path


def _read(path: str) -> str:
    target = resolve_path(path, probe=False)
    with os.fdopen(_open_secure_read(target), "rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("File exceeds the OpenSpec inspection limit.")
    return raw.decode("utf-8")


def _issue_draft(change_path: str, task_path: str, task: SpecTask) -> dict[str, str]:
    key = hashlib.sha256(f"{task_path}\n{task.title}".encode()).hexdigest()
    return {
        "title": redact_secrets(task.title[:160]).text,
        "body": (
            f"OpenSpec change: `{change_path}`\n"
            f"Task entry: `{task_path}#{task.line}`\n\n"
            f"<!-- openspec-task:{key} -->"
        ),
    }


def _inspect(change: str, capability: str, draft_offset: int = 0, issue_offset: int = 0) -> dict:
    if any(type(offset) is not int or offset < 0 for offset in (draft_offset, issue_offset)):
        raise ValueError("Task offsets must be non-negative integers.")
    if (draft_offset or issue_offset) and not change:
        raise ValueError("Select an OpenSpec change when paging its tasks.")
    ids = ([change] if change else []) + (capability.split("/") if capability else [])
    if len(ids) > 8 or any(not is_slug(name) or name == "archive" for name in ids):
        raise ValueError("Use an OpenSpec change or capability ID from the workspace inventory.")
    if change and capability:
        raise ValueError("Select a change or a baseline capability.")
    root = resolve_path("openspec", probe=False)
    if not change and not capability:
        changes, changes_truncated = directories(root / "changes")
        specs, specs_truncated = capabilities(root / "specs")
        return {
            "changes": changes,
            "specs": specs,
            "truncated": changes_truncated or specs_truncated,
        }

    report: dict = {"files": [], "errors": {}, "missing": []}

    def read(path: str, *, optional: bool = False) -> str | None:
        try:
            if not resolve_path(path, probe=False).exists():
                if not optional:
                    report["missing"].append(path)
                return None
            text = _read(path)
        except (OSError, ValueError) as error:
            report["errors"][path] = [str(error)[:200]]
            return None
        report["files"].append(path)
        return text

    def check(path: str, *, delta: bool) -> None:
        text = read(path)
        if text is not None and (errors := validate_spec(text, delta=delta)):
            report["errors"][path] = errors[:5]

    if capability:
        check(f"openspec/specs/{capability}/spec.md", delta=False)
        return report

    base = f"openspec/changes/{change}"
    for name in ("proposal.md", "design.md"):
        read(f"{base}/{name}")
    path = f"{base}/tasks.md"
    text = read(path)
    if text is not None:
        items = tasks(text)
        linked = [item for item in items if item.issue_url]
        local = [item for item in items if not item.issue_url]
        title_counts = Counter(item.title for item in items)
        pending = [item for item in local if not item.completed and title_counts[item.title] == 1]
        duplicates = [
            item.line for item in local if not item.completed and title_counts[item.title] > 1
        ]
        if duplicates:
            report["errors"][path] = [
                f"Give each draft a unique title. Duplicate task lines: {duplicates[:20]}."
            ]
        report["local_task_progress"] = {
            "completed": sum(item.completed for item in local),
            "total": len(local),
        }
        report["github_issues"] = [
            {"line": item.line, "url": item.issue_url}
            for item in linked[issue_offset : issue_offset + 64]
        ]
        report["remaining_github_issues"] = max(0, len(linked) - issue_offset - 64)
        if report["remaining_github_issues"]:
            report["next_issue_offset"] = issue_offset + 64
        report["github_issue_drafts"] = [
            _issue_draft(base, path, task) for task in pending[draft_offset : draft_offset + 20]
        ]
        report["remaining_issue_drafts"] = max(0, len(pending) - draft_offset - 20)
        if report["remaining_issue_drafts"]:
            report["next_draft_offset"] = draft_offset + 20
    specs, truncated = capabilities(resolve_path(f"{base}/specs", probe=False))
    report["spec_scan_truncated"] = truncated
    if not specs and not truncated:
        metadata = f"{base}/.openspec.yaml"
        skip_specs = False
        if resolve_path(metadata, probe=False).exists():
            from machina.core.yaml_load import safe_load as load_yaml

            try:
                settings = load_yaml(_read(metadata))
                skip_specs = isinstance(settings, dict) and settings.get("skip_specs") is True
            except (OSError, ValueError, yaml.YAMLError, RecursionError):
                report["errors"][metadata] = ["Invalid OpenSpec change metadata."]
        if not skip_specs:
            report["missing"].append(f"{base}/specs/<capability>/spec.md")
    for spec in specs:
        delta_path = f"{base}/specs/{spec}/spec.md"
        delta = read(delta_path)
        if delta is None:
            continue
        errors = validate_spec(delta, delta=True)
        if not errors:
            baseline_path = f"openspec/specs/{spec}/spec.md"
            baseline = read(baseline_path, optional=True)
            if baseline is not None and (baseline_errors := validate_spec(baseline, delta=False)):
                report["errors"][baseline_path] = baseline_errors[:5]
            elif baseline_path not in report["errors"]:
                errors = compare_delta(delta, baseline or "")
        if errors:
            report["errors"][delta_path] = errors[:5]
    return report


@registry.register(
    name="openspec_inspect",
    description=(
        "List OpenSpec changes and baseline specs in the current workspace, or inspect one ID. "
        "Check Requirement/Scenario headings and baseline conflicts, identify missing artifacts, and map "
        "unlinked tasks to GitHub issue drafts. Reports linked issues separately because GitHub "
        "owns their status. Drafts require approval before publication."
    ),
    parameters={
        "type": "object",
        "properties": {
            "change": {"type": "string", "description": "Active OpenSpec change ID"},
            "capability": {"type": "string", "description": "Baseline OpenSpec capability ID"},
            "draft_offset": {
                "type": "integer",
                "minimum": 0,
                "description": "Next draft offset from a previous page",
            },
            "issue_offset": {
                "type": "integer",
                "minimum": 0,
                "description": "Next linked-issue offset from a previous page",
            },
        },
        "additionalProperties": False,
    },
    effects=("fs.read",),
)
async def openspec_inspect(
    change: str = "", capability: str = "", draft_offset: int = 0, issue_offset: int = 0
) -> str:
    try:
        report = await asyncio.to_thread(_inspect, change, capability, draft_offset, issue_offset)
    except (OSError, ValueError) as error:
        report = {"error": str(error)}
    return json.dumps(report, ensure_ascii=False)
