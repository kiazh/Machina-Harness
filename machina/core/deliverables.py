"""Conservative deliverable extraction and completion verification.

Machina tasks sometimes name an exact output file ("save the report as
``output/report.md``") and then end with the file missing, empty, written
to a scratch directory, or clobbered by chunked writes. This module is the
deterministic half of that problem:

* :func:`extract_deliverables` pulls only *explicit* destinations out of a
  prompt — paths with a directory, quoted filenames, ``output/`` paths, or
  filenames inside a write-verb window ("write/create/save … as/to …").
  Vague prose invents no contract.
* :class:`DeliverableTracker` folds observed `write_file`/`edit_file`
  calls, records whether a final answer was taken, and verifies at
  completion that each named deliverable exists, is non-empty, and is at
  the named location (not merely somewhere in a scratch/temp tree).
* Chunked-write clobbering (successive full-file writes that were meant as
  appends) is detected from write history and reassembled only when the
  evidence is unambiguous.

Everything here is advisory: verification produces a bounded nudge through
``TaskRunPolicy``; it never stops a turn, blocks a tool, or invents files
the prompt did not name.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

MAX_DELIVERABLES = 8
_WRITE_TOOLS = frozenset({"write_file", "edit_file"})
_WRITE_VERBS = frozenset(
    {
        "write",
        "create",
        "save",
        "generate",
        "export",
        "output",
        "produce",
        "store",
        "dump",
        "put",
    }
)
_VERB_WINDOW = 6
_EXT_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,7}")
_PATHISH_RE = re.compile(
    r"(?:\.?/)?(?:[A-Za-z0-9._\-]+/)*[A-Za-z0-9_\-]+\.[A-Za-z][A-Za-z0-9]{0,7}"
)
_SCRATCH_SEGMENTS = frozenset({"scratch", ".scratch", "tmp", "temp", ".tmp"})
_MAX_HISTORY_BYTES = 1_048_576


@dataclass(frozen=True)
class DeliverableSpec:
    """One explicitly named destination from the prompt."""

    path: str  # as named, posix-style, "./" stripped
    explicit_dir: bool  # named a directory component (or output/ path)

    def resolved(self, root: Path) -> Path:
        candidate = PurePosixPath(self.path)
        if candidate.is_absolute():
            return Path(str(candidate)).resolve()
        return (root / Path(str(candidate))).resolve()


def _clean_token(raw: str) -> tuple[str, bool]:
    """Return (token, was_quoted), stripped of quoting/punctuation."""
    quoted = len(raw) >= 2 and (
        (raw[0] == raw[-1] and raw[0] in ("'", '"', "`")) or raw[0] in ("'", '"', "`")
    )
    token = raw.strip("\"'`‘’“”()[]{}<>")
    token = token.rstrip(",;:·")
    if token.endswith(".") and not token.endswith(".."):
        token = token[:-1]
    token = token.strip("\"'`")
    return token, quoted


def extract_deliverables(prompt: str) -> tuple[DeliverableSpec, ...]:
    """Extract explicit deliverable destinations, conservatively.

    A token becomes a deliverable only when it path-like (filename with a
    2–8 character alphabetic extension, or an ``output/`` path) **and** one
    of: it carries a directory component, it was quoted/backticked, or a
    write verb (or `as`/`to`/`into`/`named`) appears within the preceding
    six words. Plain mentions ("fix the bug in config.py") invent nothing.
    """
    if not prompt or not isinstance(prompt, str):
        return ()
    words = prompt.split()
    specs: list[DeliverableSpec] = []
    seen: set[str] = set()
    for index, raw in enumerate(words):
        token, quoted = _clean_token(raw)
        if not token or "://" in token:
            continue
        if token.startswith(("www.", "http://", "https://")):
            continue
        is_output_path = token.startswith("output/")
        if not is_output_path and not _PATHISH_RE.fullmatch(token):
            continue
        parts = PurePosixPath(token).parts
        explicit_dir = len(parts) > 1 or is_output_path
        window = words[max(0, index - _VERB_WINDOW) : index]
        window_words = {_clean_token(word)[0].casefold().strip(".:") for word in window}
        verb_window = bool(window_words & _WRITE_VERBS) or bool(
            window_words & {"as", "to", "into", "named", "called"}
        )
        if not (explicit_dir or quoted or verb_window):
            continue
        normalized = token[2:] if token.startswith("./") else token
        if normalized in seen:
            continue
        seen.add(normalized)
        specs.append(DeliverableSpec(path=normalized, explicit_dir=explicit_dir))
        if len(specs) >= MAX_DELIVERABLES:
            break
    return tuple(specs)


@dataclass
class SpecResult:
    spec: DeliverableSpec
    status: str  # satisfied | missing | empty | wrong_directory | scratch_only
    resolved_path: str
    found_at: str = ""


@dataclass
class DeliverableReport:
    results: tuple[SpecResult, ...]
    final_answer_seen: bool

    @property
    def unmet(self) -> tuple[SpecResult, ...]:
        return tuple(r for r in self.results if r.status != "satisfied")

    @property
    def satisfied(self) -> bool:
        return not self.unmet


@dataclass
class _WriteEvent:
    path: Path
    content: str | None  # full content for write_file; None for edit_file
    failed: bool


@dataclass
class DeliverableTracker:
    """Tracks named deliverables against observed writes and the workspace."""

    specs: tuple[DeliverableSpec, ...]
    workspace_root: Path = field(default_factory=Path.cwd)
    final_answer_seen: bool = False
    current_turn: int = 0
    _writes: list[_WriteEvent] = field(default_factory=list)
    _last_write_turn: int = -1

    @property
    def active(self) -> bool:
        return bool(self.specs)

    def use_workspace(self, root: Path) -> None:
        """Bind relative deliverables to the session's resolved workspace.

        ``TaskRunPolicy`` is created before the session's pinned workspace is
        resolved. The turn snapshot carries the authoritative root, so the
        tracker is rebound there instead of trusting the process cwd.
        """
        self.workspace_root = Path(root).resolve()

    @property
    def attempted(self) -> bool:
        """Whether any successful write matched a named deliverable."""
        return any(
            not event.failed and self._matching_events_for_path(event.path)
            for event in self._writes
        )

    @property
    def last_write_turn(self) -> int:
        return self._last_write_turn

    def _spec_matches_path(self, spec: DeliverableSpec, path: Path) -> bool:
        # Tracking matches by basename for every spec: a write to the wrong
        # directory is still an attempted deliverable (and the only way
        # wrong-directory/scratch outcomes can be detected). Satisfaction
        # is judged separately, at the explicitly resolved target path.
        target = spec.resolved(self.workspace_root)
        return path.name == target.name

    def _matching_events_for_path(self, path: Path) -> bool:
        return any(self._spec_matches_path(spec, path) for spec in self.specs)

    def note_final_answer(self) -> None:
        self.final_answer_seen = True

    def _resolve_entry_path(self, raw: str) -> Path:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.workspace_root / candidate
        return candidate.resolve()

    def _matching_events(self, spec: DeliverableSpec) -> list[_WriteEvent]:
        return [e for e in self._writes if self._spec_matches_path(spec, e.path)]

    def observe_entry(self, entry: dict[str, Any]) -> None:
        """Fold one tool-batch entry; only successful writes are recorded."""
        if not self.specs or not isinstance(entry, dict):
            return
        if entry.get("tool") not in _WRITE_TOOLS:
            return
        args = entry.get("args")
        if not isinstance(args, dict):
            return
        raw_path = args.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            return
        failed = entry.get("outcome") in {"failed", "denied"} or (
            isinstance(entry.get("returncode"), int) and entry.get("returncode") != 0
        )
        content = args.get("content")
        event = _WriteEvent(
            path=self._resolve_entry_path(raw_path),
            content=content if isinstance(content, str) else None,
            failed=bool(failed),
        )
        self._writes.append(event)
        if not event.failed and self._matching_events_for_path(event.path):
            self._last_write_turn = self.current_turn

    def _is_scratch(self, path: Path) -> bool:
        root = self.workspace_root.resolve()
        try:
            relative = path.relative_to(root)
        except ValueError:
            pass
        else:
            # Inside the workspace: only an explicit scratch segment counts.
            # Check the path *relative to the workspace* — the absolute path
            # often starts under /tmp (Linux CI, pytest), which is the
            # workspace's parent, not a scratch destination inside it.
            return any(part.casefold() in _SCRATCH_SEGMENTS for part in relative.parts)
        temp_root = Path(tempfile.gettempdir()).resolve()
        if path == temp_root or temp_root in path.parents:
            return True
        return any(part.casefold() in _SCRATCH_SEGMENTS for part in path.parts)

    def verify(self) -> DeliverableReport:
        """Check every spec on disk: exists, non-empty, at the named place."""
        results: list[SpecResult] = []
        for spec in self.specs:
            target = spec.resolved(self.workspace_root)
            status = ""
            found_at = ""
            if target.is_file():
                found_at = str(target)
                status = "satisfied" if target.stat().st_size > 0 else "empty"
            else:
                # Look at what was actually written with this basename.
                events = [e for e in self._matching_events(spec) if not e.failed]
                elsewhere = [e for e in events if e.path != target and e.path.is_file()]
                if elsewhere:
                    found_at = str(elsewhere[-1].path)
                    status = (
                        "scratch_only"
                        if self._is_scratch(elsewhere[-1].path)
                        else "wrong_directory"
                    )
                else:
                    status = "missing"
            results.append(
                SpecResult(spec=spec, status=status, resolved_path=str(target), found_at=found_at)
            )
        return DeliverableReport(results=tuple(results), final_answer_seen=self.final_answer_seen)

    def detect_chunked_clobber(self, spec: DeliverableSpec) -> str | None:
        """Return the reassembled content when evidence is unambiguous.

        Unambiguous means: at least two successful full-content writes to
        the same target, all distinct and none containing another, and the
        file on disk is exactly the last chunk (the clobber signature of
        append-intended chunks written with an overwriting tool).
        """
        events = [e for e in self._matching_events(spec) if not e.failed and e.content is not None]
        contents = [e.content or "" for e in events]
        if len(contents) < 2 or any(not c for c in contents):
            return None
        if len(set(contents)) != len(contents):
            return None
        for i, earlier in enumerate(contents):
            for later in contents[i + 1 :]:
                if earlier in later or later in earlier:
                    return None
        target_path = events[-1].path
        if sum(len(c) for c in contents) > _MAX_HISTORY_BYTES:
            return None
        try:
            on_disk = target_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        if on_disk != contents[-1]:
            return None
        return "".join(contents)

    def recover_chunked(self, spec: DeliverableSpec) -> bool:
        """Write the reassembled content back when detection is unambiguous."""
        reassembled = self.detect_chunked_clobber(spec)
        if reassembled is None:
            return False
        target_path = spec.resolved(self.workspace_root)
        root = self.workspace_root.resolve()
        if target_path != root and root not in target_path.parents:
            return False
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(reassembled, encoding="utf-8")
        except OSError:
            return False
        return True

    def recover_all(self) -> int:
        """Recover every spec whose chunked clobber is unambiguous."""
        return sum(1 for spec in self.specs if self.recover_chunked(spec))

    def nudge_text(self, report: DeliverableReport | None = None) -> str | None:
        """One bounded nudge naming each unmet deliverable, or ``None``."""
        report = report or self.verify()
        if report.satisfied:
            return None
        lines = ["The prompt named explicit deliverables that are not satisfied yet:"]
        for item in report.unmet:
            if item.status == "missing":
                lines.append(f"- {item.spec.path}: missing (not found)")
            elif item.status == "empty":
                lines.append(f"- {item.spec.path}: exists but is empty")
            elif item.status == "wrong_directory":
                lines.append(f"- {item.spec.path}: written to {item.found_at} instead")
            elif item.status == "scratch_only":
                lines.append(
                    f"- {item.spec.path}: only found in a scratch/temp location ({item.found_at})"
                )
            else:  # pragma: no cover - defensive
                lines.append(f"- {item.spec.path}: {item.status}")
        lines.append("Write each deliverable to its named path with real content before finishing.")
        return "\n".join(lines)

    def summary(self) -> dict[str, Any]:
        report = self.verify()
        return {
            "deliverables": [
                {
                    "path": item.spec.path,
                    "status": item.status,
                }
                for item in report.results
            ],
            "final_answer_seen": self.final_answer_seen,
        }
