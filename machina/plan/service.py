"""Filesystem and orchestration layer for OpenSpec changes.

Markdown under ``openspec/changes/<id>/`` remains the reviewable source. The
database index is refreshed from it, and the execution state is linked back
from arbitrary task rows to the resident goal that runs a task.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from machina.core.openspec import capabilities, compare_delta, validate_spec
from machina.memory.redaction import redact_secrets
from machina.plan import core, publish, store
from machina.tools import file as file_tools
from machina.workspace.snapshots import record_before_write

MAX_PROPOSAL = 20_000
MAX_DESIGN = 20_000
MAX_SPEC = 20_000
MAX_DETAIL_TEXT = 4_000
MAX_DETAIL_SPECS = 6


def workspace() -> Path:
    return file_tools._base_dir()


def _root(workspace_root: str | Path | None = None) -> Path:
    return Path(workspace_root).expanduser().resolve() if workspace_root else workspace()


def _relative(path: Path, workspace_root: str | Path | None = None) -> str:
    return path.relative_to(_root(workspace_root)).as_posix()


def _change_dir(change_id: str, workspace_root: str | Path | None = None) -> Path:
    if not core.is_change_id(change_id):
        raise ValueError("change_id must be a lowercase slug and not 'archive'")
    base = _root(workspace_root) / "openspec" / "changes"
    candidate = (base / change_id).resolve()
    if not candidate.is_relative_to(base.resolve()):
        raise ValueError("change path escapes the workspace")
    return candidate


def _read(path: Path, limit: int = 32_768, workspace_root: str | Path | None = None) -> str:
    root = _root(workspace_root)
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("path escapes the workspace")
    with resolved.open("r", encoding="utf-8") as handle:
        return handle.read(limit)


def _write(path: Path, text: str, workspace_root: str | Path | None = None) -> None:
    root = _root(workspace_root)
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("path escapes the workspace")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    try:
        if root == workspace():
            record_before_write(resolved)
    except Exception:
        pass
    file_tools._atomic_write_file(resolved, text)


def _write_change_file(
    change_dir: Path, relative: str, text: str, workspace_root: str | Path | None = None
) -> Path:
    target = change_dir / relative
    _write(target, text, workspace_root)
    return target


def _validate_specs(specs: dict[str, str], *, skip_specs: bool) -> dict[str, str]:
    if not isinstance(specs, dict):
        raise ValueError("specs must be an object keyed by capability")
    if len(specs) > core._MAX_SPECS:
        raise ValueError(f"at most {core._MAX_SPECS} capability specs are allowed")
    cleaned: dict[str, str] = {}
    for capability, text in specs.items():
        capability = str(capability).strip()
        if not core.is_capability(capability):
            raise ValueError(f"invalid capability: {capability!r}")
        value = str(text or "").strip()
        if not value:
            raise ValueError(f"spec {capability!r} is empty")
        if len(value) > MAX_SPEC:
            raise ValueError(f"spec {capability!r} is too long")
        errors = validate_spec(value, delta=True)
        if errors:
            raise ValueError(f"spec {capability!r} is invalid: " + "; ".join(errors[:3]))
        cleaned[capability] = value + "\n"
    if not cleaned and not skip_specs:
        raise ValueError("provide a delta spec or set skip_specs=true")
    return cleaned


async def write_change(
    change_id: str,
    title: str,
    proposal: str,
    *,
    summary: str = "",
    design: str = "",
    specs: dict[str, str] | None = None,
    tasks: list[object] | None = None,
    skip_specs: bool = False,
    created_by: str = "",
    session_id: str | uuid.UUID | None = None,
) -> dict[str, Any]:
    change_id = str(change_id or "").strip()
    if not core.is_change_id(change_id):
        raise ValueError("change_id must be a lowercase slug and not 'archive'")
    title = " ".join(str(title or "").split())
    if not title:
        raise ValueError("title is required")
    if len(title) > 200:
        raise ValueError("title is too long")
    proposal = str(proposal or "").strip()
    if not proposal:
        raise ValueError("proposal is required")
    if len(proposal) > MAX_PROPOSAL:
        raise ValueError("proposal is too long")
    design = str(design or "").strip()
    if len(design) > MAX_DESIGN:
        raise ValueError("design is too long")
    if summary:
        summary = " ".join(str(summary).split())[:2_000]
    else:
        summary = core.proposal_summary(proposal)
    normalized = core.normalize_tasks(tasks or [])
    cleaned_specs = _validate_specs(specs or {}, skip_specs=skip_specs)

    change_dir = _change_dir(change_id)
    if (workspace() / "openspec" / "changes" / "archive" / change_id).exists():
        raise ValueError("an archived change already uses this id")
    if store.db.connected:
        existing = await store.get_change(str(workspace()), change_id)
        if existing:
            if existing["status"] == "archived":
                raise ValueError("an archived change cannot be edited")
            if existing["status"] in ("approved", "active", "done"):
                tasks = await store.list_tasks(existing["id"])
                if any(task["status"] == "running" for task in tasks):
                    raise ValueError("stop the running plan task before editing this change")
                await store.reopen(existing["id"])
    body = proposal
    if not any(line.startswith("# ") for line in body.splitlines()):
        body = f"# {title}\n\n{body}"
    _write_change_file(change_dir, "proposal.md", body.rstrip() + "\n")
    if design:
        _write_change_file(change_dir, "design.md", design.rstrip() + "\n")
    for capability, text in cleaned_specs.items():
        _write_change_file(change_dir, f"specs/{capability}/spec.md", text)
    _write_change_file(change_dir, "tasks.md", core.render_tasks(normalized))
    if not cleaned_specs:
        _write_change_file(change_dir, ".openspec.yaml", "skip_specs: true\n")
    elif (change_dir / ".openspec.yaml").exists():
        try:
            (change_dir / ".openspec.yaml").unlink()
        except OSError:
            pass

    result: dict[str, Any] = {
        "change_id": change_id,
        "title": title,
        "summary": summary,
        "status": "draft",
        "tasks": [
            {"title": item["title"], "task_key": item["key"], "status": "pending"}
            for item in normalized
        ],
        "specs": sorted(cleaned_specs),
        "path": f"openspec/changes/{change_id}",
        "indexed": False,
    }
    try:
        if store.db.connected:
            await _index_change_async(change_id, created_by=created_by, session_id=session_id)
            result["indexed"] = True
    except Exception as error:
        # The file change is still valid and reviewable; the Work index can be
        # rebuilt later with plan.sync. Surface the reason instead of pretending
        # the change reached Work.
        result["index_error"] = f"{type(error).__name__}: {error}"[:300]
    return result


async def _index_change_async(
    change_id: str,
    *,
    created_by: str = "",
    session_id: str | uuid.UUID | None = None,
    workspace_root: str | Path | None = None,
) -> dict[str, Any]:
    change_dir = _change_dir(change_id, workspace_root)
    proposal_path = change_dir / "proposal.md"
    proposal = _read(proposal_path, workspace_root=workspace_root) if proposal_path.exists() else ""
    title = core.proposal_title(proposal, change_id)
    summary = core.proposal_summary(proposal)
    row = await store.ensure_change(
        str(_root(workspace_root)),
        change_id,
        title,
        summary,
        created_by=created_by,
        session_id=session_id,
    )
    tasks_path = change_dir / "tasks.md"
    items = (
        core.parse_tasks(_read(tasks_path, workspace_root=workspace_root))
        if tasks_path.exists()
        else []
    )
    await store.sync_tasks(row["id"], items)
    return row


async def sync_workspace(
    *, created_by: str = "", workspace_root: str | Path | None = None
) -> list[dict[str, Any]]:
    if not store.db.connected:
        return []
    root = _root(workspace_root) / "openspec" / "changes"
    if not root.is_dir() or root.is_symlink():
        return []
    changes: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if entry.name == "archive" or entry.is_symlink() or not entry.is_dir():
            continue
        if not core.is_change_id(entry.name):
            continue
        try:
            changes.append(
                await _index_change_async(
                    entry.name, created_by=created_by, workspace_root=workspace_root
                )
            )
        except (OSError, ValueError):
            continue
    return changes


async def list_changes(
    *,
    include_archived: bool = False,
    workspace_root: str | Path | None = None,
    session_id: str | uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    await sync_workspace(workspace_root=workspace_root)
    return await store.list_changes(
        str(_root(workspace_root)) if workspace_root else None,
        session_id=session_id,
        include_archived=include_archived,
    )


def _read_optional(path: Path, *, limit: int = 32_768, workspace_root: Any = None) -> str:
    try:
        return _read(path, limit, workspace_root=workspace_root)
    except (OSError, ValueError):
        return ""


async def _locate(
    change_id: str,
    workspace_root: str | Path | None = None,
    *,
    session_id: str | uuid.UUID | None = None,
):
    sid = str(session_id) if session_id else None
    row = None
    if workspace_root is not None:
        row = await store.get_change(str(_root(workspace_root)), change_id)
    else:
        row = await store.find_change(change_id, session_id=sid)
        if row is not None:
            workspace_root = row["workspace_root"]
    root = _root(workspace_root)
    change_dir = _change_dir(change_id, root)
    if change_dir.exists():
        await _index_change_async(change_id, workspace_root=root)
        row = await store.get_change(str(root), change_id)
    elif row is None:
        row = await store.get_change(str(root), change_id)
    if row is None:
        raise ValueError("plan change not found")
    if sid and str(row.get("session_id") or "") != sid:
        raise ValueError("plan change not found in this chat")
    return row, root


async def detail(
    change_id: str,
    workspace_root: str | Path | None = None,
    *,
    session_id: str | uuid.UUID | None = None,
) -> dict[str, Any]:
    row, root = await _locate(change_id, workspace_root, session_id=session_id)
    change_dir = _change_dir(change_id, root)
    proposal = redact_secrets(_read_optional(change_dir / "proposal.md", workspace_root=root)).text
    design = redact_secrets(_read_optional(change_dir / "design.md", workspace_root=root)).text
    specs = []
    specs_root = change_dir / "specs"
    if specs_root.exists():
        for capability in capabilities(specs_root)[0][:MAX_DETAIL_SPECS]:
            text = _read_optional(specs_root / capability / "spec.md", workspace_root=root)
            if text:
                specs.append(
                    {
                        "capability": capability,
                        "text": redact_secrets(text).text[:MAX_DETAIL_TEXT],
                    }
                )
    tasks = await store.list_tasks(row["id"])
    row = dict(row)
    row["proposal"] = proposal[:8_000]
    row["design"] = design[:MAX_DETAIL_TEXT]
    row["specs"] = specs
    row["tasks"] = tasks
    return row


async def approve(
    change_id: str,
    workspace_root: str | Path | None = None,
    *,
    session_id: str | uuid.UUID | None = None,
) -> dict[str, Any]:
    row, root = await _locate(change_id, workspace_root, session_id=session_id)
    if row["status"] == "archived":
        raise ValueError("an archived plan cannot be approved")
    approved = await store.approve(row["id"])
    if approved is None:
        raise ValueError("plan cannot be approved in its current state")
    return await detail(change_id, root, session_id=session_id)


async def clear_changes(
    *, scope: str = "finished", workspace_root: str | Path | None = None
) -> int:
    return await store.clear_changes(
        str(_root(workspace_root)) if workspace_root else None, scope=scope
    )


async def publish_change(
    change_id: str,
    *,
    target: str = "issues",
    repo: str | None = None,
    workspace_root: str | Path | None = None,
) -> dict[str, Any]:
    row, root = await _locate(change_id, workspace_root)
    if row["status"] not in ("approved", "active", "done"):
        raise ValueError("approve the plan before publishing")
    tasks = await store.list_tasks(row["id"])
    if target == "issues":
        published = publish.publish_issues(str(root), row, tasks, repo=repo)
        for item in published:
            await store.set_issue_url(item["taskId"], item["url"])
        return {"target": "issues", "published": published}
    if target == "pr":
        url = publish.publish_pr(str(root), row, tasks)
        await store.set_pr_url(row["id"], url)
        return {"target": "pr", "url": url}
    raise ValueError("publish target must be issues or pr")


async def _task_change_info(task_id: str) -> dict[str, str]:
    return await store.change_info_for_task(task_id)


async def start_task(task_id: str) -> dict[str, Any]:
    goal = await store.start_task(task_id)
    info = await _task_change_info(task_id)
    return {
        "goal": goal,
        "change": await detail(info["change_id"], info["workspace_root"]),
    }


async def _task_change_id(task_id: str) -> str:
    return (await _task_change_info(task_id))["change_id"]


async def cancel_task(task_id: str) -> dict[str, Any]:
    result = await store.cancel_task(task_id)
    info = await _task_change_info(task_id)
    result["change"] = await detail(info["change_id"], info["workspace_root"])
    return result


async def retry_task(task_id: str) -> dict[str, Any]:
    result = await store.retry_task(task_id)
    info = await _task_change_info(task_id)
    result["change"] = await detail(info["change_id"], info["workspace_root"])
    return result


async def finish_task(task_id: str, *, evidence: str = "") -> dict[str, Any]:
    if not evidence.strip():
        raise ValueError("add evidence before marking this task done")
    result = await store.finish_task(task_id, evidence=evidence)
    info = await _task_change_info(task_id)
    _check_task(info["change_id"], result.get("title") or "", info["workspace_root"])
    result["change"] = await detail(info["change_id"], info["workspace_root"])
    return result


def _check_task(change_id: str, title: str, workspace_root: str | Path | None = None) -> None:
    if not title:
        return
    path = _change_dir(change_id, workspace_root) / "tasks.md"
    if not path.exists():
        return
    text = _read(path, workspace_root=workspace_root)
    updated, changed = core.check_task(text, title)
    if changed:
        _write(path, updated, workspace_root)


def _delta_files(change_dir: Path) -> list[tuple[str, Path]]:
    specs_root = change_dir / "specs"
    if not specs_root.exists():
        return []
    result = []
    for capability in capabilities(specs_root)[0]:
        path = specs_root / capability / "spec.md"
        if path.exists():
            result.append((capability, path))
    return result


async def archive(
    change_id: str,
    *,
    confirm: bool = False,
    workspace_root: str | Path | None = None,
    session_id: str | uuid.UUID | None = None,
) -> dict[str, Any]:
    if not confirm:
        raise ValueError("archive requires explicit confirmation")
    row, root = await _locate(change_id, workspace_root, session_id=session_id)
    if row["status"] == "archived":
        return {"archived": True, "change_id": change_id, "applied": []}
    if row["status"] not in ("approved", "active", "done"):
        raise ValueError("approve the plan before archiving")
    tasks = await store.list_tasks(row["id"])
    open_tasks = [task["title"] for task in tasks if task["status"] != "done"]
    if open_tasks:
        raise ValueError(f"{len(open_tasks)} task(s) are still open")
    change_dir = _change_dir(change_id, root)
    for task in tasks:
        _check_task(change_id, task["title"], root)
    planned_writes: list[tuple[Path, str]] = []
    applied: list[str] = []
    for capability, delta_path in _delta_files(change_dir):
        delta = _read(delta_path, workspace_root=root)
        baseline_path = root / "openspec" / "specs" / capability / "spec.md"
        existing = _read_optional(baseline_path, workspace_root=root)
        if existing:
            baseline = existing
            errors = compare_delta(delta, baseline)
            if errors:
                raise ValueError(f"{capability}: " + "; ".join(errors[:3]))
        else:
            baseline = f"# {capability}\n\n## Requirements\n"
        try:
            merged = core.apply_delta(baseline, delta)
        except ValueError as error:
            raise ValueError(f"{capability}: {error}") from error
        planned_writes.append((baseline_path, merged))
        applied.append(capability)
    for path, text in planned_writes:
        _write(path, text, root)
    archive_root = root / "openspec" / "changes" / "archive"
    if archive_root.is_symlink():
        raise ValueError("archive directory must not be a symlink")
    archive_root.mkdir(parents=True, exist_ok=True)
    destination = archive_root / f"{date.today().isoformat()}-{change_id}"
    suffix = 2
    while destination.exists():
        destination = archive_root / f"{date.today().isoformat()}-{change_id}-{suffix}"
        suffix += 1
    shutil.move(str(change_dir), str(destination))
    await store.mark_archived(row["id"])
    return {
        "archived": True,
        "change_id": change_id,
        "path": _relative(destination, root),
        "applied": sorted(applied),
    }
