"""Token-free detection of questions about Machina itself."""

from __future__ import annotations

import re

_TOPIC = re.compile(
    r"\b(?:features?|capabilit(?:y|ies)|tools?|providers?|models?|surfaces?|mechanisms?|"
    r"workflows?|architecture|lifecycle|modes?|commands?|memory|rag|effects?|routing|openspec|planning|"
    r"context|compaction|artifacts?|reducers?|sessions?|jobs?|automation|delegation|"
    r"subagents?|agents?|skills?|playbooks?|permissions?|approvals?|grants?|security|"
    r"privacy|trust|install(?:ation)?|updates?|upgrades?|config(?:uration)?|settings?|"
    r"costs?|usage|accounting|mcp|plugins?|interop|harness(?:es)?|endpoints?|cli|acp|a2a|"
    r"host|limitations?|boundaries|non-goals?|self-change|counts?|ui|terminal)\b",
    re.I,
)
_QUESTION = re.compile(
    r"\b(?:what|which|who|how|list|show|tell|describe|explain|does|do|is|are|where|"
    r"when|why)\b",
    re.I,
)
_SELF = re.compile(r"\b(?:machina|yourself|you|your)\b", re.I)

_EXACT = (
    re.compile(r"\bwhats?\s+(?:is\s+)?machina\b", re.I),
    re.compile(r"\bwhat\s+can\s+(?:you|machina)\s+do\b", re.I),
    re.compile(r"\bwhat\s+does\s+(?:it|machina)\s+do\b", re.I),
    re.compile(r"\bhow\s+do\s+(?:you|machina)\s+(?:work|operate|function)\b", re.I),
    re.compile(r"\bhow\s+does\s+(?:it|machina)\s+(?:work|operate|function)\b", re.I),
    re.compile(r"\b(?:tell\s+me\s+about|describe|explain)\s+(?:machina|yourself|you)\b", re.I),
    re.compile(r"\bwhat\s+(?:is|are)\s+(?:machina|you)\b", re.I),
    re.compile(
        r"\b(?:what|which|list|show)\b.*\b(?:every|all|full)\b.*"
        r"\b(?:features?|capabilit(?:y|ies))\b.*\b(?:it|you|machina)\b",
        re.I,
    ),
    re.compile(
        r"\bwhat\s+are\s+your\s+(?:limitations?|boundaries|non-goals?|weaknesses?)\b", re.I
    ),
    re.compile(r"\bcan\s+you\s+(?:change|edit|modify|rewrite)\s+yourself\b", re.I),
    re.compile(r"\bhow\s+do\s+you\s+(?:install|update|upgrade|configure)\b", re.I),
    re.compile(r"\bwhat\s+(?:must|should)\s+you\s+never\s+do\b", re.I),
    re.compile(r"\bwhat\s+are\s+your\s+canonical\s+counts?\b", re.I),
    re.compile(r"\bwhat\s+(?:http\s+)?endpoints?\b.*\b(?:you|machina)\b", re.I),
    re.compile(r"\bwhat\s+(?:is|are)\s+your\s+api\b", re.I),
    re.compile(r"\bhow\s+does\s+your\s+(?:http\s+)?api\b", re.I),
    re.compile(r"\bwhat\s+(?:tool\s+)?effects?\s+(?:are\s+there|exist|do\s+you\s+have)\b", re.I),
    re.compile(
        r"\bhow\s+does\s+(?:your\s+)?(?:routing|memory|rag|compaction|delegation|"
        r"interop|plugins?|skills?|jobs?|workspace|review)\s+work\b",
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
