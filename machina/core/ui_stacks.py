"""Optional UI stack guidance, injected only when the task or project needs it.

The design playbook stays small and stack-agnostic. Optional stacks (Astryx,
UI SDK, ...) are independent records here: each declares how to recognize it
from a prompt or project manifest plus the compact guidance to add when it
matches. ``optional_stack_guidance`` returns ``""`` for ordinary design tasks,
so no always-on prompt text or token budget is spent on unused stacks.

Selection is deterministic and read-only:
* a prompt mention of the stack, or
* a dependency in the workspace's ``package.json`` / workspaces
  (``packages/*/package.json``, ``apps/*/package.json``), bounded in count and
  size, cached by file stat.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = [
    "UIStack",
    "UI_STACKS",
    "detect_project_ui_stacks",
    "detect_ui_stacks",
    "optional_stack_guidance",
]

_MANIFEST_FILES_MAX = 25
_MANIFEST_BYTES_MAX = 262_144
_WORKSPACE_DIRS = ("packages", "apps")
_WORKSPACE_CHILDREN_MAX = 12

_ASTRYX_PROMPT = re.compile(r"(?i)(?<![A-Za-z0-9_])astryx(?![A-Za-z0-9_])")
_UI_SDK_PROMPT = re.compile(
    r"(?i)(?<![A-Za-z0-9_])@ui-sdk(?:/[A-Za-z0-9_.-]+)?(?![A-Za-z0-9_])|"
    r"(?<![A-Za-z0-9_])ui[- ]sdk(?![A-Za-z0-9_])|"
    r"\bvercel-labs/ui\b"
)


@dataclass(frozen=True)
class UIStack:
    """One optional UI stack and the guidance to inject when it matches."""

    id: str
    name: str
    description: str
    prompt_pattern: re.Pattern[str]
    guidance: str
    package_names: tuple[str, ...] = ()
    package_prefixes: tuple[str, ...] = ()

    def matches_prompt(self, text: str) -> bool:
        return bool(self.prompt_pattern.search(str(text or "")))

    def matches_packages(self, packages: frozenset[str]) -> bool:
        if not packages:
            return False
        return any(name in packages for name in self.package_names) or any(
            package.startswith(prefix) for package in packages for prefix in self.package_prefixes
        )


UI_STACKS: tuple[UIStack, ...] = (
    UIStack(
        id="astryx",
        name="Astryx",
        description="Meta Astryx React 19 + StyleX design system",
        prompt_pattern=_ASTRYX_PROMPT,
        package_names=("astryx",),
        package_prefixes=("@astryx/",),
        guidance=(
            "Astryx: read `astryx docs` and `astryx component`; use its components and "
            "tokens, never guess props or restyle around the system."
        ),
    ),
    UIStack(
        id="ui-sdk",
        name="UI SDK",
        description="Vercel Labs UI behavior SDK (@ui-sdk/*)",
        prompt_pattern=_UI_SDK_PROMPT,
        package_prefixes=("@ui-sdk/",),
        guidance=(
            "UI SDK (@ui-sdk/*): use its behavior primitives for focus, keyboard, "
            "selection, popup, and drag; never hand-roll the ARIA or focus management they own."
        ),
    ),
)


@lru_cache(maxsize=128)
def _package_names_cached(path: str, mtime_ns: int, size: int) -> frozenset[str]:
    del mtime_ns  # part of the cache key only
    if size > _MANIFEST_BYTES_MAX:
        return frozenset()
    try:
        payload: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(payload, dict):
        return frozenset()
    names: set[str] = set()
    for field in (
        "dependencies",
        "devDependencies",
        "peerDependencies",
        "optionalDependencies",
    ):
        entries = payload.get(field)
        if isinstance(entries, dict):
            names.update(str(name) for name in entries)
    return frozenset(names)


def _manifest_packages(path: Path) -> frozenset[str]:
    try:
        stat = path.stat()
    except OSError:
        return frozenset()
    if not path.is_file():
        return frozenset()
    return _package_names_cached(str(path), stat.st_mtime_ns, stat.st_size)


def _workspace_manifest_paths(workspace: Path) -> list[Path]:
    files = [workspace / "package.json"]
    for group in _WORKSPACE_DIRS:
        directory = workspace / group
        try:
            children = sorted(child for child in directory.iterdir() if child.is_dir())
        except OSError:
            continue
        for child in children[:_WORKSPACE_CHILDREN_MAX]:
            files.append(child / "package.json")
        if len(files) >= _MANIFEST_FILES_MAX:
            break
    return files[:_MANIFEST_FILES_MAX]


def detect_project_ui_stacks(workspace: Path | str | None) -> tuple[UIStack, ...]:
    """Stacks declared by the workspace's dependency manifests, if any."""
    if workspace is None:
        return ()
    root = Path(workspace).expanduser()
    try:
        if not root.is_dir():
            return ()
    except OSError:
        return ()
    packages: set[str] = set()
    for path in _workspace_manifest_paths(root):
        packages.update(_manifest_packages(path))
    if not packages:
        return ()
    frozen = frozenset(packages)
    return tuple(stack for stack in UI_STACKS if stack.matches_packages(frozen))


def detect_ui_stacks(text: str, *, workspace: Path | str | None = None) -> tuple[UIStack, ...]:
    """Stacks named in *text* or used by *workspace*, in registry order."""
    project = detect_project_ui_stacks(workspace)
    return tuple(stack for stack in UI_STACKS if stack.matches_prompt(text) or stack in project)


def optional_stack_guidance(text: str, *, workspace: Path | str | None = None) -> str:
    """Compact guidance for matching optional stacks, or ``""`` when none match."""
    stacks = detect_ui_stacks(text, workspace=workspace)
    if not stacks:
        return ""
    lines = ["Optional UI stacks (prefer their primitives over hand-rolling when they fit):"]
    lines.extend(f"- {stack.guidance}" for stack in stacks)
    return "\n".join(lines)
