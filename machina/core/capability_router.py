"""Deterministic capability routing for playbooks, tools, skills, and agents.

This is the token-free decision layer between a user prompt and the harness
workflow. It uses the shared :class:`TaskDescriptor` and the playbook
classifier, then adds a small, explicit capability table. It never calls a
model, embedding, provider, subprocess, or network endpoint.

The route is advisory, not authorization: tools and execution mode still
enforce permissions. The value is consistency and latency. The same prompt
always produces the same route, and ambiguous prompts return no playbook or
mutating tool hint plus one deterministic clarification.

Design rules
------------
- One classifier: playbook selection stays in :mod:`machina.core.playbooks`.
- One descriptor: task class, scope, constraints, families, and ambiguity come
  from :func:`machina.core.task_descriptor.build_task_descriptor`.
- Default is no playbook. Conversation, explanation, and plain reads do not get
  a workflow just because a keyword matched.
- Ambiguity is explicit: no optimistic tool/agent selection when the request
  is a bare follow-on, contradictory, destructive, or missing its object.
- The tool list is a hint for the model and for dynamic projection; it is not
  a permission grant.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from machina.core.playbooks import task_playbook_name
from machina.core.self_query import is_self_knowledge_question
from machina.core.task_descriptor import TaskDescriptor, build_task_descriptor

__all__ = [
    "CapabilityProfile",
    "CapabilityRoute",
    "ROUTE_TABLE",
    "route_prompt",
]

#: Playbooks whose primary work is inspection. A report file may still be
#: written; that is added from an explicit deliverable.
READ_ONLY_PLAYBOOKS = frozenset({"review", "explore"})
MUTATING_PLAYBOOKS = frozenset(
    {
        "bug-fix",
        "feature",
        "refactor",
        "perf",
        "research",
        "complex",
        "design",
        "web",
        "self-config",
    }
)
NO_WORKFLOW_CLASSES = frozenset({"conversational", "explain"})

_REFERENCE_RE = re.compile(
    r"https?://\S+|\.(?:png|jpe?g|webp|gif|pdf)\b|\bscreenshot\b|"
    r"\breference\s+(?:site|image|design)\b",
    re.I,
)
_A11Y_RE = re.compile(r"\b(?:a11y|accessib\w*|wcag|screen\s+reader|keyboard)\b", re.I)
_DESIGN_SUBSTANTIAL_RE = re.compile(
    r"\b(?:portfolio|multi[- ]page|redesign|substantial|complete|full|dashboard|"
    r"design\s+system)\b",
    re.I,
)
_DELIVERABLE_RE = re.compile(
    r"\b(?:write|create|save|produce|deliver)\b[^.\n]{0,80}?"
    r"\b[\w./-]+\.(?:md|txt|json|ya?ml|csv|html|css|js|ts|py)\b",
    re.I,
)
_LOCAL_URL_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?", re.I)
_WEB_SEARCH_RE = re.compile(r"\b(?:search|look\s+up|find\s+on\s+the\s+web)\b", re.I)
_DESTRUCTIVE_RE = re.compile(
    r"\b(?:rm\s+-rf|sudo\s+rm|drop\s+table|truncate\s+table|wipe|erase|"
    r"format\s+(?:disk|drive)|delete\s+(?:everything|all|the\s+repo|the\s+project))\b",
    re.I,
)
_EXPLICIT_TARGET_RE = re.compile(
    r"(?:^|[\s'\"`])(?:/|\./|~\/|[\w.-]+/[\w./-]+|[\w.-]+\.(?:py|js|ts|tsx|jsx|json|md|"
    r"html|css|sql|db|toml|ya?ml))\b"
)
_CONFIRM_RE = re.compile(r"\b(?:confirm|confirmed|yes|approved|i\s+approve|do\s+it)\b", re.I)
_ACTION_HINT_RE = re.compile(
    r"\b(?:fix|build|implement|add|create|write|edit|change|update|modify|refactor|"
    r"rename|remove|delete|move|split|extract|make|improve|optimi[sz]e|speed\s+up|"
    r"research|investigate|review|audit|explore|map|design|redesign|test|verify)\b",
    re.I,
)
_REVIEW_MUTATION_RE = re.compile(
    r"\b(?:fix|implement|add|change|update|rewrite|refactor|"
    r"patch\s+(?:the|this|it)|apply\s+(?:the\s+)?(?:fix|patch))\b",
    re.I,
)
_READ_REFERENCE_RE = re.compile(
    r"\b(?:read|open|show|cat|list|inspect|summari[sz]e|explain|what(?:'s|\s+is))\b",
    re.I,
)
_READ_START_RE = re.compile(r"^\s*(?:read|open|show|list|cat|inspect|summari[sz]e|explain)\b", re.I)
_STRONG_MUTATION_RE = re.compile(
    r"\b(?:fix|implement|add|create|refactor|rename|remove|delete|move|"
    r"split|extract|build|change|update|modify|edit|test|verify|migrate|"
    r"optimi[sz]e)\b",
    re.I,
)
_NEGATED_MUTATION_RE = re.compile(
    r"\b(?:do\s+not|don't|dont|never|without)\s+"
    r"(?:edit|change|modify|touch|write|delete|remove|run|execute|implement|"
    r"patch|fix|build|create)\b[^.;\n]*",
    re.I,
)


def _mutation_text(text: str) -> str:
    """Remove negated mutation clauses before looking for a primary action."""
    return _NEGATED_MUTATION_RE.sub(" ", text)


_AMBIGUOUS_FIX_RE = re.compile(
    r"\b(?:fix|change|update|improve|make)\s+(?:it|this|that)\b"
    r"(?!\s+(?:bug|test|error|feature|page|file|code|function|class|method))",
    re.I,
)
_OBJECT_HINT_RE = re.compile(
    r"\b(?:file|directory|folder|repo|repository|module|package|function|class|method|"
    r"test|tests|page|site|api|docs?|readme|diff|patch|error|bug|price|release)\b",
    re.I,
)


@dataclass(frozen=True)
class CapabilityProfile:
    """Static preferred capabilities for one playbook."""

    tools: tuple[str, ...]
    skills: tuple[str, ...] = ()
    agent: str = "harness"


#: Explicit, reviewable routes. The playbook is the primary decision; the
#: profile is the default capability set. A prompt can add a deliverable writer
#: or a reference tool below, but it never silently widens scope.
ROUTE_TABLE: dict[str, CapabilityProfile] = {
    "bug-fix": CapabilityProfile(
        tools=("search_files", "read_file", "terminal", "write_file"),
    ),
    "feature": CapabilityProfile(
        tools=("read_file", "search_files", "write_file", "terminal"),
    ),
    "refactor": CapabilityProfile(
        tools=("read_file", "search_files", "write_file", "terminal"),
    ),
    "perf": CapabilityProfile(
        tools=("read_file", "search_files", "terminal", "write_file"),
    ),
    "review": CapabilityProfile(
        tools=("read_file", "search_files"),
        agent="code-reviewer",
    ),
    "research": CapabilityProfile(
        tools=("web_search", "web_extract", "read_file", "write_file"),
        agent="researcher",
    ),
    "explore": CapabilityProfile(
        tools=("list_files", "search_files", "read_file"),
        agent="code-explorer",
    ),
    "complex": CapabilityProfile(
        tools=("read_file", "search_files", "write_file", "terminal", "delegate"),
    ),
    "design": CapabilityProfile(
        tools=(
            "read_file",
            "write_file",
            "skill_read",
            "browser_verify",
            "web_verify",
        ),
        skills=("web-frontend",),
    ),
    "web": CapabilityProfile(
        tools=("web_extract", "web_browse", "browser_verify", "write_file"),
        agent="researcher",
    ),
    "self-config": CapabilityProfile(
        tools=(
            "config_get",
            "config_set",
            "harness_status",
            "harness_catalog",
            "mcp_connect",
            "skill_learn",
            "repo_stage",
            "terminal",
        ),
    ),
}

_EMPTY_PROFILE = CapabilityProfile(tools=())


@dataclass(frozen=True)
class CapabilityRoute:
    """One deterministic routing decision."""

    task_class: str
    playbook: str
    scope: str
    tools: tuple[str, ...]
    skills: tuple[str, ...]
    agent: str
    confidence: float
    ambiguous: bool
    needs_clarification: bool
    clarify: str
    candidates: tuple[str, ...]
    reason: str
    self_knowledge: bool = False
    descriptor: TaskDescriptor | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_class": self.task_class,
            "playbook": self.playbook,
            "scope": self.scope,
            "tools": list(self.tools),
            "skills": list(self.skills),
            "agent": self.agent,
            "confidence": round(self.confidence, 3),
            "ambiguous": self.ambiguous,
            "needs_clarification": self.needs_clarification,
            "clarify": self.clarify,
            "candidates": list(self.candidates),
            "reason": self.reason,
            "self_knowledge": self.self_knowledge,
        }


def _dedupe(values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value) for value in values if value))


def _add(tools: tuple[str, ...], *names: str) -> tuple[str, ...]:
    return _dedupe((*tools, *names))


def _base_confidence(task_class: str, playbook: str, descriptor: TaskDescriptor) -> float:
    score = {
        "debug": 0.78,
        "implement": 0.74,
        "review-readonly": 0.74,
        "learn-directory": 0.74,
        "ambiguous": 0.28,
        "explain": 0.18,
        "conversational": 0.08,
    }.get(task_class, 0.25)
    if playbook:
        score += 0.12
    if descriptor.task_families:
        score += 0.04
    if "task_family" in descriptor.unresolved_fields:
        score -= 0.08
    return max(0.0, min(0.98, score))


def _reason(descriptor: TaskDescriptor, playbook: str) -> str:
    parts = [f"class={descriptor.task_class}", f"scope={descriptor.operation_scope}"]
    if playbook:
        parts.append(f"playbook={playbook}")
    if descriptor.task_families:
        parts.append("families=" + ",".join(descriptor.task_families))
    if descriptor.requested_capabilities:
        parts.append("capabilities=" + ",".join(descriptor.requested_capabilities))
    if descriptor.constraints:
        parts.append("constraints=" + ",".join(descriptor.constraints))
    if descriptor.unresolved_fields:
        parts.append("unresolved=" + ",".join(descriptor.unresolved_fields))
    return "; ".join(parts)


def _clarification(
    text: str, descriptor: TaskDescriptor, playbook: str
) -> tuple[bool, str, tuple[str, ...]]:
    """Return (needs_clarification, question, candidates) for ambiguous cases."""
    if (
        _DESTRUCTIVE_RE.search(text)
        and not _EXPLICIT_TARGET_RE.search(text)
        and not _CONFIRM_RE.search(text)
    ):
        return (
            True,
            "Which exact target should be changed, and do you confirm the destructive action?",
            ("complex",),
        )

    read_only = set(descriptor.constraints) & {"read-only", "no-edit"}
    if playbook in MUTATING_PLAYBOOKS and read_only:
        return (
            True,
            "You asked for a change but also asked for read-only scope. Should I propose a patch or only review?",
            ("review", playbook),
        )

    if _AMBIGUOUS_FIX_RE.search(text) and not _OBJECT_HINT_RE.search(text):
        return (
            True,
            "What exactly is broken, and what should success look like?",
            (playbook or "complex",),
        )

    if playbook in READ_ONLY_PLAYBOOKS and _REVIEW_MUTATION_RE.search(text):
        return (
            True,
            "Should I review only, or also apply fixes?",
            ("review", "complex"),
        )

    if not playbook and _ACTION_HINT_RE.search(text):
        if not _OBJECT_HINT_RE.search(text) or descriptor.task_class == "ambiguous":
            return (
                True,
                "What should I change, and in which file, directory, or deliverable?",
                ("feature", "complex"),
            )

    if descriptor.task_class == "ambiguous" and not playbook:
        if _ACTION_HINT_RE.search(text) or len(text.split()) <= 4:
            return (
                True,
                "What should I change, and in which file, directory, or deliverable?",
                ("feature", "complex"),
            )

    return False, "", ()


def route_prompt(
    text: str,
    *,
    triage: str | None = None,
    task_state: Mapping[str, Any] | None = None,
) -> CapabilityRoute:
    """Route one prompt deterministically, without model or network calls."""
    prompt = str(text or "").strip()
    if not prompt:
        return CapabilityRoute(
            task_class="ambiguous",
            playbook="",
            scope="none",
            tools=(),
            skills=(),
            agent="harness",
            confidence=0.0,
            ambiguous=True,
            needs_clarification=True,
            clarify="What would you like me to do?",
            candidates=(),
            reason="empty prompt",
        )

    if is_self_knowledge_question(prompt):
        return CapabilityRoute(
            task_class="explain",
            playbook="",
            scope="none",
            tools=(),
            skills=(),
            agent="harness",
            confidence=0.95,
            ambiguous=False,
            needs_clarification=False,
            clarify="",
            candidates=(),
            reason="self-knowledge: answer from the canonical catalog",
            self_knowledge=True,
        )

    descriptor = build_task_descriptor(prompt, task_state=task_state)
    task_class = triage or descriptor.task_class
    playbook = task_playbook_name(prompt, task_class)
    profile = ROUTE_TABLE.get(playbook, _EMPTY_PROFILE)
    tools = profile.tools
    skills = profile.skills
    agent = profile.agent
    scope = descriptor.operation_scope

    # A reference image/URL is a design-taste signal, not a second classifier.
    if playbook == "design" and _REFERENCE_RE.search(prompt):
        skills = _dedupe((*skills, "design-taste"))
        tools = _add(tools, "design_extract")
        if _DESIGN_SUBSTANTIAL_RE.search(prompt) or len(prompt) > 500:
            tools = _add(tools, "delegate")

    if playbook == "design" and _A11Y_RE.search(prompt):
        agent = "a11y-architect"

    if playbook == "web":
        if _LOCAL_URL_RE.search(prompt):
            tools = _add(tools, "browser_verify")
        if _WEB_SEARCH_RE.search(prompt):
            tools = _add(tools, "web_search")

    if playbook in READ_ONLY_PLAYBOOKS and _DELIVERABLE_RE.search(prompt):
        tools = _add(tools, "write_file")

    read_only_request = bool(_READ_START_RE.search(prompt)) and not _STRONG_MUTATION_RE.search(
        _mutation_text(prompt)
    )
    if read_only_request:
        playbook = ""
        skills = ()
        agent = "harness"
        tools = ("read_file", "search_files")
        if _DELIVERABLE_RE.search(prompt):
            tools = _add(tools, "write_file")
        scope = "read-only"

    if not playbook:
        if read_only_request:
            pass
        elif task_class in NO_WORKFLOW_CLASSES:
            tools = ()
            scope = "none"
        elif _READ_REFERENCE_RE.search(prompt):
            tools = _add(tools, "read_file", "search_files")
            scope = "read-only"
        else:
            tools = ()

    if read_only_request:
        ambiguous, clarify, candidates = False, "", ()
    else:
        ambiguous, clarify, candidates = _clarification(prompt, descriptor, playbook)
    if ambiguous:
        # Do not hand the model a workflow or a mutating tool when the request
        # needs one answer first. Read-only inspection is still useful.
        playbook = ""
        tools = ()
        scope = "read-only" if _READ_REFERENCE_RE.search(prompt) else "unknown"
        if _READ_REFERENCE_RE.search(prompt):
            tools = ("read_file", "search_files")

    confidence = _base_confidence(descriptor.task_class, playbook, descriptor)
    if read_only_request and not playbook:
        confidence = min(confidence, 0.55)
    if ambiguous:
        confidence = min(confidence, 0.45)

    return CapabilityRoute(
        task_class=task_class,
        playbook=playbook,
        scope=scope,
        tools=_dedupe(tools),
        skills=_dedupe(skills),
        agent=agent,
        confidence=confidence,
        ambiguous=ambiguous,
        needs_clarification=ambiguous,
        clarify=clarify,
        candidates=_dedupe(candidates),
        reason=_reason(descriptor, playbook),
        descriptor=descriptor,
    )


__all__ = [
    "CapabilityProfile",
    "CapabilityRoute",
    "ROUTE_TABLE",
    "route_prompt",
]
