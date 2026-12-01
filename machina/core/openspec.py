"""Read-only support for the conventional OpenSpec spec-driven layout."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from itertools import islice
from pathlib import Path

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}\Z")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_REQUIREMENT = re.compile(r"^### Requirement:\s*(.+)$")
_SCENARIO = re.compile(r"^#### Scenario:\s*(\S.*)$")
_TASK = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(\S.*)$")
_ISSUE = re.compile(
    r"\[(?P<title>[^\]]+)\]\((?P<url>https://github\.com/[A-Za-z0-9_.-]+/"
    r"[A-Za-z0-9_.-]+/issues/[1-9][0-9]*)\)"
)
_ISSUE_BULLET = re.compile(r"^\s*[-*+]\s+(.+?)\s*$")
_DELTA = re.compile(r"^## (ADDED|MODIFIED|REMOVED|RENAMED) Requirements\s*$")
_RENAME = re.compile(r"-\s+(FROM|TO):\s*(\S.*)")
_WORKFLOW_QUERY = re.compile(
    r"\b(?:openspec|spec-driven|to-spec|to-tickets|implement-spec"
    r"|(?:write|draft|create|plan|implement|resume|archive)\s+(?:an?\s+|the\s+|this\s+)?"
    r"(?:spec(?:ification)?|change proposal|task breakdown|tasks|tickets)"
    r"|(?:implement|resume|archive)\s+(?:the|this|an approved)\s+change"
    r"|(?:split|break)\b[^\n]{0,90}\binto\s+(?:tasks|tickets)"
    r"|plan\s+(?:a|an|the|this)?\s*(?:change|spec|feature|work|task)s?\b)\b",
    re.IGNORECASE,
)
MAX_ENTRIES = 64
MAX_FILE_BYTES = 32_768
MAX_SPECS = 32


def is_slug(value: str) -> bool:
    return _SLUG.fullmatch(value) is not None


def directories(directory: Path) -> tuple[list[str], bool]:
    """Return safe names from a bounded, shallow scan."""
    try:
        if directory.is_symlink() or not directory.is_dir():
            return [], False
        entries = list(islice(directory.iterdir(), MAX_ENTRIES + 1))
        return sorted(
            entry.name
            for entry in entries[:MAX_ENTRIES]
            if entry.name != "archive"
            and is_slug(entry.name)
            and not entry.is_symlink()
            and entry.is_dir()
        ), len(entries) > MAX_ENTRIES
    except OSError:
        return [], False


@cache
def workflow_instructions() -> str:
    return Path(__file__).with_name("openspec_workflow.md").read_text(encoding="utf-8").strip()


def context_hint(workspace: Path, query: str) -> str:
    root = workspace / "openspec"
    exists = not root.is_symlink() and root.is_dir()
    changes, truncated = directories(root / "changes") if exists else ([], False)
    matches = [
        name
        for name in changes
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", query, re.IGNORECASE)
    ]
    planning = bool(_WORKFLOW_QUERY.search(query))
    if planning and not matches and len(changes) == 1 and not truncated:
        matches = changes
    if not planning and not matches:
        return (
            "## OpenSpec\nRepository specs are available. Use openspec_inspect to inspect them."
            if exists
            else ""
        )
    hint = workflow_instructions()
    if len(matches) == 1:
        hint += f"\n\nCandidate change: `{matches[0]}`."
    return hint


def capabilities(directory: Path) -> tuple[list[str], bool]:
    """Find spec.md in flat or nested capability directories without following symlinks."""
    queue: deque[Path] = deque([directory])
    specs: list[str] = []
    truncated = False
    for _ in range(MAX_ENTRIES):
        if not queue:
            break
        parent = queue.popleft()
        spec = parent / "spec.md"
        if parent != directory and not spec.is_symlink() and spec.is_file():
            if len(specs) == MAX_SPECS:
                return sorted(specs), True
            specs.append(parent.relative_to(directory).as_posix())
        children, clipped = directories(parent)
        truncated |= clipped
        for name in children:
            if len(queue) < MAX_ENTRIES:
                queue.append(parent / name)
            else:
                truncated = True
    return sorted(specs), truncated or bool(queue)


def markdown_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield numbered lines outside fenced code samples."""
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end() :].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
        else:
            yield number, line


def _fold_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def validate_spec(text: str, *, delta: bool) -> list[str]:
    errors: list[str] = []
    operation = ""
    requirement: tuple[int, str] | None = None
    requirements = 0
    has_scenario = False
    has_delta = False
    operation_line = 0
    section_items = 0
    rename_from: int | None = None
    seen_requirements: dict[str, int] = {}

    def finish_requirement() -> None:
        if requirement and operation not in {"REMOVED", "RENAMED"} and not has_scenario:
            errors.append(f"Line {requirement[0]}: requirement needs a Scenario heading.")

    def finish_delta() -> None:
        if delta and rename_from is not None:
            errors.append(f"Line {rename_from}: rename FROM needs a TO entry.")
        elif delta and operation and not section_items:
            errors.append(f"Line {operation_line}: {operation} section is empty.")

    for number, line in markdown_lines(text):
        if line.startswith("## "):
            finish_requirement()
            finish_delta()
            requirement = None
            match = _DELTA.fullmatch(line)
            operation = match[1] if match else ""
            operation_line = number
            section_items = 0
            rename_from = None
            has_delta |= bool(operation)
        elif match := _REQUIREMENT.fullmatch(line):
            finish_requirement()
            requirement = (number, match[1])
            name = _fold_name(match[1])
            if not name:
                errors.append(f"Line {number}: requirement needs a name.")
            elif name in seen_requirements:
                errors.append(
                    f"Line {number}: requirement already listed on line {seen_requirements[name]}."
                )
            else:
                seen_requirements[name] = number
            requirements += 1
            if operation != "RENAMED":
                section_items += 1
            has_scenario = False
            if delta and not operation:
                errors.append(f"Line {number}: requirement must be inside a delta section.")
        elif _SCENARIO.match(line):
            if requirement is None:
                errors.append(f"Line {number}: scenario has no requirement.")
            has_scenario = True
        elif operation == "RENAMED":
            entry = _RENAME.fullmatch(line.strip())
            if entry and entry[1] == "FROM":
                if rename_from is not None:
                    errors.append(f"Line {rename_from}: rename FROM needs a TO entry.")
                rename_from = number
            elif entry:
                if rename_from is None:
                    errors.append(f"Line {number}: rename TO needs a preceding FROM entry.")
                else:
                    section_items += 1
                    rename_from = None
    finish_requirement()
    finish_delta()
    if delta and not has_delta:
        errors.append("Expected an ADDED, MODIFIED, REMOVED, or RENAMED Requirements section.")
    if not delta and not requirements:
        errors.append("Expected at least one Requirement heading.")
    return errors


@dataclass(frozen=True)
class _RequirementContent:
    operation: str
    line: int
    name: str
    body: str
    scenarios: frozenset[str]


def _requirements(text: str) -> Iterator[_RequirementContent]:
    source = text.splitlines()
    boundaries = [
        (number, line)
        for number, line in markdown_lines(text)
        if line.startswith("## ") or _REQUIREMENT.fullmatch(line)
    ]
    section = ""
    for index, (number, heading) in enumerate(boundaries):
        if heading.startswith("## "):
            match = _DELTA.fullmatch(heading)
            section = match[1] if match else ""
            continue
        match = _REQUIREMENT.fullmatch(heading)
        assert match is not None
        name = match[1].strip()
        end = boundaries[index + 1][0] - 1 if index + 1 < len(boundaries) else len(source)
        raw_body = "\n".join(source[number:end])
        scenarios = frozenset(
            match[1].strip()
            for _, line in markdown_lines(raw_body)
            if (match := _SCENARIO.fullmatch(line))
        )
        body = "\n".join(line.rstrip() for line in raw_body.splitlines()).strip("\n")
        yield _RequirementContent(section, number, name, body, scenarios)


def _renames(text: str) -> Iterator[tuple[int, str, str]]:
    active = False
    source = None
    for number, line in markdown_lines(text):
        if line.startswith("## "):
            match = _DELTA.fullmatch(line)
            active = bool(match and match[1] == "RENAMED")
            source = None
        elif active and (entry := _RENAME.fullmatch(line.strip())):
            name = entry[2].strip().strip("`").removeprefix("### Requirement:").strip()
            if entry[1] == "FROM":
                source = name
            elif source is not None:
                yield number, source, name
                source = None


def compare_delta(text: str, baseline: str) -> list[str]:
    """Check supported delta conflicts without writing the baseline."""
    current = {item.name: item for item in _requirements(baseline)}
    spellings = {_fold_name(name): name for name in current}
    items = list(_requirements(text))
    errors = []
    rename_sources: set[str] = set()
    rename_targets: set[str] = set()
    for number, source, target in _renames(text):
        source_key, target_key = _fold_name(source), _fold_name(target)
        rename_sources.add(source_key)
        rename_targets.add(target_key)
        old = current.get(source)
        if old is None:
            if target not in current or spellings.get(source_key) not in {None, target}:
                errors.append(
                    f"Line {number}: rename source {source!r} is missing from the baseline."
                )
        elif target == source or spellings.get(target_key) not in {None, source}:
            errors.append(
                f"Line {number}: rename target {target!r} already exists in the baseline."
            )
        else:
            current[target] = current.pop(source)
            spellings.pop(source_key)
            spellings[target_key] = target
    for item in items:
        if item.operation == "REMOVED":
            folded = _fold_name(item.name)
            if folded in rename_sources:
                errors.append(f"Line {item.line}: {item.name!r} is both removed and renamed.")
            elif current.pop(item.name, None) is not None:
                spellings.pop(folded)
            elif known := spellings.get(folded):
                errors.append(f"Line {item.line}: removal must use the baseline name {known!r}.")
    for item in items:
        original = current.get(item.name)
        if item.operation == "MODIFIED":
            if original is None:
                errors.append(
                    f"Line {item.line}: modified requirement {item.name!r} is missing from the baseline."
                )
            elif missing := original.scenarios - item.scenarios:
                errors.append(
                    f"Line {item.line}: modification drops scenario(s) {', '.join(sorted(missing))}."
                )
        elif item.operation == "ADDED":
            folded = _fold_name(item.name)
            if folded in rename_targets:
                errors.append(
                    f"Line {item.line}: added requirement {item.name!r} overlaps a rename target."
                )
            elif folded in spellings and (original is None or original.body != item.body):
                errors.append(
                    f"Line {item.line}: added requirement {item.name!r} already exists in the baseline."
                )
    return errors


@dataclass(frozen=True)
class SpecTask:
    line: int
    title: str
    completed: bool = False
    issue_url: str | None = None


def tasks(text: str) -> list[SpecTask]:
    result: list[SpecTask] = []
    for number, line in markdown_lines(text):
        bullet = _ISSUE_BULLET.fullmatch(line)
        if bullet is None:
            continue
        checkbox = _TASK.fullmatch(line)
        title = (checkbox[2] if checkbox else bullet[1]).strip()
        if issue := _ISSUE.fullmatch(title):
            result.append(SpecTask(number, issue["title"], issue_url=issue["url"]))
        elif checkbox:
            result.append(SpecTask(number, title, completed=checkbox[1].lower() == "x"))
    return result
