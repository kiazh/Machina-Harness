"""Token-free detection of questions about Machina itself."""

from __future__ import annotations

import re

_TOPIC = re.compile(
    r"\b(?:features?|capabilit(?:y|ies)|tools?|providers?|surfaces?|mechanisms?|"
    r"workflows?|architecture|modes?|commands?|work|operate|function)\b",
    re.I,
)
_QUESTION = re.compile(
    r"\b(?:what|which|who|how|list|show|tell|describe|explain|does)\b",
    re.I,
)
_SELF = re.compile(r"\b(?:machina|yourself|you|your|it)\b", re.I)

_EXACT = (
    re.compile(r"\bwhats?\s+(?:is\s+)?machina\b", re.I),
    re.compile(r"\bwhat\s+can\s+(?:you|machina)\s+do\b", re.I),
    re.compile(r"\bwhat\s+does\s+(?:it|machina)\s+do\b", re.I),
    re.compile(r"\bhow\s+do\s+(?:you|machina)\s+(?:work|operate|function)\b", re.I),
    re.compile(r"\b(?:tell\s+me\s+about|describe|explain)\s+(?:machina|yourself|you)\b", re.I),
    re.compile(r"\bwhat\s+(?:is|are)\s+(?:machina|you)\b", re.I),
    re.compile(
        r"\b(?:what|which|list|show)\b.*\b(?:every|all|full)\b.*"
        r"\b(?:features?|capabilit(?:y|ies))\b.*\b(?:it|you|machina)\b",
        re.I,
    ),
)


def is_self_knowledge_question(text: str) -> bool:
    """True for questions about Machina's own features, tools, or behavior."""
    prompt = " ".join(str(text or "").strip().split())
    if not prompt:
        return False
    if any(pattern.search(prompt) for pattern in _EXACT):
        return True
    if not (_QUESTION.search(prompt) and _TOPIC.search(prompt) and _SELF.search(prompt)):
        return False
    # Avoid ordinary engineering questions that merely contain "you" and
    # "feature": require a direct self reference, not a code object.
    if re.search(
        r"\b(?:feature\s+flag|feature\s+branch|feature\s+test|your\s+code)\b", prompt, re.I
    ):
        return False
    return True
