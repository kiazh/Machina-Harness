"""Pure parsing and rendering for the plan graph.

The OpenSpec change folder is the authoring format. This module keeps the
file-shape rules (task keys, task rendering, proposal summaries, delta merge)
independent of PostgreSQL and the filesystem so they can be tested cheaply.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

from machina.core.openspec import (
    _DELTA,
    _FENCE,
    _RENAME,
    _REQUIREMENT,
    _TASK,
    markdown_lines,
    validate_spec,
)

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}\Z")
_CAPABILITY_PART = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}\Z")
_TASK_TITLE_LIMIT = 200
_TASK_DETAIL_LIMIT = 2_000
_MAX_TASKS = 100
_MAX_ACCEPTANCE = 20
_MAX_SPECS = 8


def is_change_id(value: str) -> bool:
    return isinstance(value, str) and value != "archive" and _SLUG.fullmatch(value) is not None


def is_capability(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > 240:
        return False
    return all(_CAPABILITY_PART.fullmatch(part) for part in value.split("/"))


def task_key(title: str) -> str:
    normalized = " ".join(title.split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def proposal_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            value = stripped[2:].strip()
            if value:
                return value[:200]
    return fallback.replace("-", " ").replace("_", " ").strip().title() or "OpenSpec change"


def proposal_summary(text: str) -> str:
    lines = text.splitlines()
    start = next(
        (index + 1 for index, line in enumerate(lines) if line.strip().lower() == "## why"),
        None,
    )
    if start is None:
        start = 0
    paragraph: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if stripped.startswith("## "):
            if paragraph:
                break
            continue
        if not stripped:
            if paragraph:
                break
            continue
        if stripped.startswith("#"):
            continue
        paragraph.append(stripped)
    return " ".join(paragraph)[:2_000]


def normalize_tasks(items: Iterable[object]) -> list[dict]:
    """Validate task titles, dependencies, agent, and verification requirements."""
    result: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if len(result) >= _MAX_TASKS:
            raise ValueError(f"at most {_MAX_TASKS} tasks are allowed")
        if isinstance(item, str):
            title, detail, acceptance = item, "", []
            raw_depends: list[object] = []
            agent, verify = "harness", ""
        elif isinstance(item, dict):
            title = str(item.get("title") or "")
            detail = str(item.get("detail") or "")
            raw_acceptance = item.get("acceptance") or item.get("scenarios") or []
            if not isinstance(raw_acceptance, list):
                raise ValueError("task acceptance must be a list of strings")
            acceptance = [str(value).strip() for value in raw_acceptance if str(value).strip()]
            raw_depends = item.get("depends_on") or []
            if isinstance(raw_depends, str):
                raw_depends = [raw_depends]
            if not isinstance(raw_depends, list):
                raise ValueError("task depends_on must be a list of titles")
            agent = str(item.get("agent") or "harness").strip()
            verify = str(item.get("verify") or item.get("verify_command") or "").strip()
        else:
            raise ValueError("each task must be a string or an object")
        title = " ".join(title.split())
        detail = detail.strip()
        agent = " ".join(agent.split()) or "harness"
        verify = " ".join(verify.split())
        if not title:
            raise ValueError(f"task {index + 1} needs a title")
        if len(title) > _TASK_TITLE_LIMIT:
            raise ValueError(f"task {index + 1} title is too long")
        if len(detail) > _TASK_DETAIL_LIMIT:
            raise ValueError(f"task {index + 1} detail is too long")
        if len(acceptance) > _MAX_ACCEPTANCE:
            raise ValueError(f"task {index + 1} has too many acceptance entries")
        if not _SLUG.fullmatch(agent):
            raise ValueError(f"task {index + 1} agent must be a lowercase agent name")
        if len(verify) > 500:
            raise ValueError(f"task {index + 1} verification command is too long")
        key = task_key(title)
        if key in seen:
            raise ValueError(f"task titles must be unique: {title!r}")
        seen.add(key)
        result.append(
            {
                "title": title,
                "detail": detail,
                "acceptance": acceptance,
                "position": index,
                "key": key,
                "agent": agent,
                "verify": verify,
                "depends_on_titles": [" ".join(str(value).split()) for value in raw_depends],
                "depends_on": [],
            }
        )
    by_title = {item["title"].casefold(): item for item in result}
    for item in result:
        keys: list[str] = []
        for title in item["depends_on_titles"]:
            if not title:
                continue
            dependency = by_title.get(title.casefold())
            if dependency is None:
                raise ValueError(f"task {item['title']!r} depends on unknown task {title!r}")
            if dependency["key"] == item["key"]:
                raise ValueError(f"task {item['title']!r} cannot depend on itself")
            keys.append(dependency["key"])
        item["depends_on"] = list(dict.fromkeys(keys))
    _reject_dependency_cycles(result)
    return result


def _reject_dependency_cycles(items: list[dict]) -> None:
    by_key = {item["key"]: item for item in items}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError("task dependencies contain a cycle")
        if key in visited:
            return
        visiting.add(key)
        for dependency in by_key[key].get("depends_on") or []:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for item in items:
        visit(item["key"])


def render_tasks(items: list[dict]) -> str:
    lines = ["## Tasks", ""]
    by_key = {item["key"]: item for item in items}
    for item in items:
        lines.append(f"- [ ] {item['title']}")
        if item.get("detail"):
            for line in str(item["detail"]).splitlines():
                lines.append(f"  {line}")
        for scenario in item.get("acceptance") or []:
            lines.append(f"  - Acceptance: {scenario}")
        dependencies = [
            by_key[key]["title"] for key in item.get("depends_on") or [] if key in by_key
        ]
        if dependencies:
            lines.append(f"  - Depends on: {', '.join(dependencies)}")
        if item.get("agent") and item["agent"] != "harness":
            lines.append(f"  - Agent: {item['agent']}")
        if item.get("verify"):
            lines.append(f"  - Verify: {item['verify']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def check_task(text: str, title: str) -> tuple[str, bool]:
    """Tick one exact task line, preserving indentation and all other text."""
    target = " ".join(title.split())
    changed = False
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not changed and stripped.startswith("- [ ] "):
            value = stripped[6:].strip()
            if value == target:
                indent = line[: len(line) - len(line.lstrip())]
                lines.append(f"{indent}- [x] {value}")
                changed = True
                continue
        lines.append(line)
    if not changed:
        return text, False
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), True


def parse_tasks(text: str) -> list[dict]:
    """Read tasks.md into syncable rows, preserving detail and acceptance lines.

    Only local checklist tasks become plan tasks; plain issue-link bullets are
    tracker-owned and stay out of the execution graph.
    """
    result: list[dict] = []
    seen: set[str] = set()
    current: dict | None = None
    for _, line in markdown_lines(text):
        checkbox = _TASK.fullmatch(line)
        if checkbox:
            title = " ".join(checkbox[2].split())
            if not title:
                current = None
                continue
            key = task_key(title)
            if key in seen:
                current = None
                continue
            current = {
                "title": title[:200],
                "detail_lines": [],
                "acceptance": [],
                "depends_on_titles": [],
                "agent": "harness",
                "verify": "",
                "position": len(result),
                "key": key,
                "completed": checkbox[1].lower() == "x",
            }
            seen.add(key)
            result.append(current)
            continue
        if current is None:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if line[:1].isspace():
            lowered = stripped.lower()
            if lowered.startswith("- acceptance:"):
                value = stripped.split(":", 1)[1].strip()
                if value:
                    current["acceptance"].append(value)
            elif lowered.startswith("- depends on:"):
                value = stripped.split(":", 1)[1].strip()
                current["depends_on_titles"] = [
                    part.strip() for part in value.split(",") if part.strip()
                ]
            elif lowered.startswith("- agent:"):
                current["agent"] = stripped.split(":", 1)[1].strip() or "harness"
            elif lowered.startswith("- verify:"):
                current["verify"] = stripped.split(":", 1)[1].strip()
            else:
                current["detail_lines"].append(stripped)
        else:
            current = None
    by_title = {item["title"].casefold(): item for item in result}
    parsed = []
    for item in result:
        dependencies = []
        for title in item["depends_on_titles"]:
            dependency = by_title.get(title.casefold())
            if dependency is not None and dependency["key"] != item["key"]:
                dependencies.append(dependency["key"])
        parsed.append(
            {
                "title": item["title"],
                "detail": "\n".join(item["detail_lines"]),
                "acceptance": item["acceptance"],
                "depends_on": list(dict.fromkeys(dependencies)),
                "agent": item["agent"],
                "verify": item["verify"],
                "position": item["position"],
                "key": item["key"],
                "completed": item["completed"],
            }
        )
    return parsed


@dataclass(frozen=True)
class RequirementSpan:
    name: str
    start: int
    end: int
    operation: str


def _lines_and_headings(text: str) -> tuple[list[str], list[tuple[int, str]]]:
    lines = text.splitlines()
    headings: list[tuple[int, str]] = []
    fence = ""
    for index, line in enumerate(lines):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end() :].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        if line.startswith("## ") or _REQUIREMENT.fullmatch(line):
            headings.append((index, line))
    return lines, headings


def requirement_spans(text: str, *, delta: bool) -> list[RequirementSpan]:
    lines, headings = _lines_and_headings(text)
    result: list[RequirementSpan] = []
    operation = ""
    for index, heading in headings:
        match = _DELTA.fullmatch(heading)
        if match:
            operation = match[1] if delta else ""
            continue
        requirement = _REQUIREMENT.fullmatch(heading)
        if not requirement:
            continue
        end = len(lines)
        for next_index, next_heading in headings:
            if next_index <= index:
                continue
            if next_heading.startswith("## ") or _REQUIREMENT.fullmatch(next_heading):
                end = next_index
                break
        result.append(
            RequirementSpan(
                name=requirement[1].strip(),
                start=index,
                end=end,
                operation=operation,
            )
        )
    return result


def rename_pairs(text: str) -> list[tuple[str, str]]:
    lines, headings = _lines_and_headings(text)
    active = False
    source = ""
    result: list[tuple[str, str]] = []
    heading_at = {index: heading for index, heading in headings}
    for index, line in enumerate(lines):
        heading = heading_at.get(index)
        if heading is not None and heading.startswith("## "):
            match = _DELTA.fullmatch(heading)
            active = bool(match and match[1] == "RENAMED")
            source = ""
            continue
        if not active:
            continue
        entry = _RENAME.fullmatch(line.strip())
        if not entry:
            continue
        value = entry[2].strip().strip("`").removeprefix("### Requirement:").strip()
        if entry[1] == "FROM":
            source = value
        elif source:
            result.append((source, value))
            source = ""
    return result


def _block(lines: list[str], start: int, end: int) -> str:
    return "\n".join(lines[start:end]).rstrip() + "\n"


def apply_delta(baseline: str, delta: str) -> str:
    """Apply one capability delta to a baseline spec, preserving unrelated text."""
    if not baseline.strip():
        baseline = "## Requirements\n"
    baseline_spans = requirement_spans(baseline, delta=False)
    by_name = {span.name.casefold(): span for span in baseline_spans}
    _, baseline_headings = _lines_and_headings(baseline)
    baseline_lines = baseline.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    added: list[str] = []

    delta_lines, _ = _lines_and_headings(delta)
    for span in requirement_spans(delta, delta=True):
        block = _block(delta_lines, span.start, span.end)
        existing = by_name.get(span.name.casefold())
        if span.operation == "ADDED":
            added.append(block)
        elif span.operation == "MODIFIED":
            if existing is None:
                raise ValueError(f"modified requirement {span.name!r} is missing from the baseline")
            edits.append((existing.start, existing.end, block))
        elif span.operation == "REMOVED":
            if existing is None:
                raise ValueError(f"removed requirement {span.name!r} is missing from the baseline")
            edits.append((existing.start, existing.end, ""))
        elif span.operation == "RENAMED":
            # RENAMED sections carry FROM/TO pairs, not a Requirement block.
            continue

    for source, target in rename_pairs(delta):
        existing = by_name.get(source.casefold())
        if existing is None:
            raise ValueError(f"rename source {source!r} is missing from the baseline")
        if _REQUIREMENT.fullmatch(baseline_lines[existing.start].rstrip("\r\n")) is None:
            raise ValueError(f"rename source {source!r} is not a requirement heading")
        edits.append(
            (
                existing.start,
                existing.start + 1,
                f"### Requirement: {target}\n",
            )
        )

    if added:
        insertion = len(baseline.splitlines())
        if baseline_spans:
            insertion = max(span.end for span in baseline_spans)
        else:
            for index, heading in reversed(baseline_headings):
                if heading.startswith("## "):
                    insertion = index + 1
                    break
        edits.append((insertion, insertion, "\n".join(added) + ("\n" if added else "")))

    # Apply bottom-up so earlier line indices stay valid.
    for start, end, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        baseline_lines[start:end] = [replacement] if replacement else []
    result = "".join(baseline_lines)
    if result and not result.endswith("\n"):
        result += "\n"
    errors = validate_spec(result, delta=False)
    if errors:
        raise ValueError("archived spec is invalid: " + "; ".join(errors[:3]))
    return result
