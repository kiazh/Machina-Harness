"""Prompt-section assembly extracted from ``machina/core/agent.py`` (moves-only).

This module owns message-shape logic: turn-capacity helpers, stale-result
condensation, tool-message appending, and the per-section builders that compose
:class:`~machina.core.agent.BaseReActAgent._prepare_context` output.

Every function body is a verbatim move from ``agent.py`` — no logic changes.
``agent.py`` re-exports the underscore aliases so external callers
(``tests/test_review_round2_fixes.py``, ``test_model_context_limits.py``,
``test_history_condensation.py``, ``test_provider_context_audit.py``) keep
working. The per-section builders each return ``(role, content)`` pieces so
callers can run sectioned-token diagnostics
(:func:`prompt_section_tokens`, compatible with
``machina.core.execution_context.count_prompt_sections``) without changing the
assembled prompt text.

One addition on top of the moves: :func:`build_system_prompt` takes an
optional ``triage`` task class and appends a bounded, deterministic workflow
hint for the two classes that have one (``learn-directory``, ``debug``).
Hints are advisory prompt text only — never enforcement, never tool forcing,
never a provider call; any other class (and ``triage=None``) leaves the
assembled text byte-identical (pinned by ``tests/test_v2_triage_hints.py``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from typing import Any

__all__ = [
    "PROVIDER_CONTENT_KEY",
    "TOOL_RESULT_STALE_HEAD",
    "TOOL_RESULT_STALE_TAIL",
    "TOOL_RESULT_STALE_CAP",
    "SKILL_PAGE_RE",
    "_TOOL_RESULT_STALE_HEAD",
    "_TOOL_RESULT_STALE_TAIL",
    "_TOOL_RESULT_STALE_CAP",
    "_SKILL_PAGE_RE",
    "stale_tool_preview",
    "_stale_tool_preview",
    "_ensure_tool_call_id",
    "turn_model",
    "_turn_model",
    "effective_turn_budget",
    "_effective_turn_budget",
    "request_context_tokens",
    "_request_context_tokens",
    "append_tool_messages",
    "condense_history",
    "build_persona_section",
    "build_capability_section",
    "build_skill_section",
    "build_system_prompt",
    "output_policy_section",
    "_output_policy_section",
    "assemble_turn_prompt",
    "build_native_turn_messages",
    "wrap_prompt_with_images",
    "build_turn_messages",
    "prompt_section_tokens",
    "tool_message_limit",
]

# Earlier-round tool results shrink to a head+tail preview before the next
# LLM call (append-time caps already bound each result to ~1k / 9k for
# skill pages). Stale rounds keep orientation at roughly two-thirds size.
# (Moved verbatim from agent.py.)
TOOL_RESULT_STALE_HEAD = 350
TOOL_RESULT_STALE_TAIL = 350
TOOL_RESULT_STALE_CAP = TOOL_RESULT_STALE_HEAD + TOOL_RESULT_STALE_TAIL
_TOOL_RESULT_STALE_HEAD = TOOL_RESULT_STALE_HEAD
_TOOL_RESULT_STALE_TAIL = TOOL_RESULT_STALE_TAIL
_TOOL_RESULT_STALE_CAP = TOOL_RESULT_STALE_CAP
# Positionally addressed skill pages must keep resolving their offsets.
SKILL_PAGE_RE = re.compile(r"^(Skill \S+|(?:ECC|Bundled) resource \S+) \[\d+:\d+/\d+\]:")
_SKILL_PAGE_RE = SKILL_PAGE_RE
# Reducer-produced views are already curated to a deliberate size with their
# own omission/recovery disclosure; blind head+tail condensation would
# mutilate the structure and hide the artifact handle. The disclosure is
# always the FINAL element of a reduced view, so the exemption matches only
# the trailing disclosure — a tool result that merely quotes the marker in
# its body stays eligible for condensation.
_REDUCED_VIEW_TAIL_RE = re.compile(r"\n\[machina view: reduced by [a-z_]+[^\]\n]*\]\s*\Z")
# Provider-native content blocks ride on ``LLMResponse.raw`` under this key and
# are copied onto the assistant message by :func:`append_tool_messages` so the
# next tool-continuation request can replay them verbatim (Anthropic extended
# thinking requires the original signed ``thinking`` blocks alongside
# ``tool_use``; normalizing to OpenAI-style shapes would drop them).
PROVIDER_CONTENT_KEY = "provider_content"


def _ensure_tool_call_id(tool_call: dict[str, Any]) -> str:
    """Return a non-empty, turn-unique tool-call id and persist it.

    Providers that omit ids (notably Ollama/OpenAI-compatible gateways) must
    still produce a matching assistant tool_call id and tool result id on the
    next projection round. A per-batch index repeats every ReAct iteration and
    collides in UIs keyed by call id.
    """
    call_id = str(tool_call.get("id") or f"call-{uuid.uuid4().hex}")
    tool_call["id"] = call_id
    return call_id


def stale_tool_preview(
    content: str,
    *,
    head: int = TOOL_RESULT_STALE_HEAD,
    tail: int = TOOL_RESULT_STALE_TAIL,
) -> str:
    """Head+tail preview of a stale-round tool result (verdicts live in tails).

    ``head``/``tail`` may be tightened under token pressure while preserving
    the same omission marker and recovery instruction.
    """
    head = max(1, head)
    tail = max(1, tail)
    return (
        f"{content[:head]}"
        f"\n…[earlier output condensed to {head}+{tail} chars"
        f" of {len(content)}; re-run the tool for the full output]…\n"
        f"{content[-tail:]}"
    )


_stale_tool_preview = stale_tool_preview


def turn_model(session, provider) -> str | None:
    """Best-known model id for capacity: provider first, then session/config.

    The provider object is the model actually serving this turn (a
    provider-level override such as ``machina chat -m``), so it wins when it
    diverges from the saved ``session.model``; the session pin only backs it
    up when the provider is unpinned (F-01).
    """
    from machina.core.config import config

    for candidate in (
        getattr(provider, "model", None),
        getattr(session, "model", None),
    ):
        if isinstance(candidate, str) and candidate:
            return candidate
    try:
        configured = config.get("model")
        return configured if isinstance(configured, str) and configured else None
    except Exception:
        return None


_turn_model = turn_model


def effective_turn_budget(session, provider) -> int:
    """Compatibility name for request capacity, never cumulative spend."""
    from machina.core.context_windows import context_window_for

    current = turn_model(session, provider)
    resolved = getattr(session, "context_window", None)
    tagged = getattr(session, "context_window_model", None)
    if type(resolved) is int and resolved > 0 and tagged == current:
        return resolved
    return context_window_for(current, provider)


_effective_turn_budget = effective_turn_budget


def request_context_tokens(messages, tools, provider) -> int:
    from machina.core.assembler import get_token_count
    from machina.core.config import config
    from machina.core.images import token_messages
    from machina.core.provider.transport import _tools_payload

    messages, visual_tokens = token_messages(messages)

    output = int(config.get("max_tokens"))
    resolver = getattr(type(provider), "reservation_max_tokens", None)
    if resolver is not None:
        output = resolver(provider, output, config.get("reasoning_effort"))
    return (
        get_token_count(json.dumps(messages, ensure_ascii=False))
        + get_token_count(json.dumps(_tools_payload(tools), ensure_ascii=False))
        + 16
        + 8 * len(messages)
        + output
        + visual_tokens
    )


_request_context_tokens = request_context_tokens


def append_tool_messages(
    messages: list[dict[str, Any]], response, tc: dict[str, Any], content: str
) -> None:
    """Append one assistant batch followed by each of its tool results.

    When the provider returned native content blocks (``response.raw`` carries
    :data:`PROVIDER_CONTENT_KEY`), they are copied onto the assistant message
    so the continuation request can replay them verbatim — Anthropic rejects
    tool continuations whose signed ``thinking`` blocks have been dropped.
    """
    # The execution loop replays results in provider order. Only its first
    # result introduces the assistant message; later results share it.
    if not response.tool_calls or tc is response.tool_calls[0]:
        assistant: dict[str, Any] = {
            "role": "assistant",
            "content": response.content,
            "tool_calls": response.tool_calls or [tc],
        }
        raw = getattr(response, "raw", None)
        native = raw.get(PROVIDER_CONTENT_KEY) if isinstance(raw, dict) else None
        if isinstance(native, list) and native:
            assistant[PROVIDER_CONTENT_KEY] = copy.deepcopy(native)
        messages.append(assistant)
    messages.append(
        {
            "role": "tool",
            "content": content,
            "tool_call_id": tc.get("id", ""),
        }
    )


def condense_history(
    messages: list[dict[str, Any]],
    *,
    stale_chars: int | None = None,
) -> None:
    """Shrink stale tool results in place before the next LLM call.

    Tool messages from earlier rounds keep a head+tail preview; the
    latest batch keeps its append-time previews (normally 1000 chars;
    skill pages up to 9000 chars), including every result in that batch.
    Heads preserve listings, tails preserve verdicts ("1 passed"); the
    marker points back at the tool for the full output. Positionally
    addressed skill pages (``Skill name [o:e/n]`` / ``Bundled resource``)
    are never condensed — offsets into them must keep resolving — and
    reducer-produced views (``[machina view:``) are left intact: they are
    already bounded and carry their own omission/recovery disclosure.
    Context storage keeps a separate 500-character result preview, not
    the full output. Re-run the tool when more output is needed.

    ``stale_chars`` optionally tightens the total preview size (split
    evenly between head and tail) and enables duplicate-result masking
    when a repair turn is under token pressure. ``None`` keeps the
    historical size and byte-identical behavior for callers that do not
    opt in.
    """
    head = TOOL_RESULT_STALE_HEAD
    tail = TOOL_RESULT_STALE_TAIL
    if stale_chars is not None:
        bounded = max(2, stale_chars)
        head = max(1, bounded // 2)
        tail = max(1, bounded - head)
    cap = head + tail
    seen: set[str] = set()
    last_assistant = -1
    for i, message in enumerate(messages):
        if message.get("role") == "assistant" and message.get("tool_calls"):
            last_assistant = i
    for message in messages[: last_assistant + 1]:
        if message.get("role") != "tool":
            continue
        content = message.get("content", "")
        if (
            not isinstance(content, str)
            or SKILL_PAGE_RE.match(content)
            or _REDUCED_VIEW_TAIL_RE.search(content)
            or "\n…[earlier output condensed to " in content
        ):
            continue
        if stale_chars is not None and len(content) >= 200:
            digest = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()
            if digest in seen:
                message["content"] = (
                    "[duplicate tool result omitted under token pressure; "
                    "the same output appeared earlier in this turn]"
                )
                continue
            seen.add(digest)
        if len(content) > cap:
            message["content"] = stale_tool_preview(content, head=head, tail=tail)


def build_persona_section(
    soul_spec,
    allowed_tools: list[str] | None,
    growth_notes,
    growth_state: str,
    rsi_choice: dict,
) -> tuple[str, str]:
    """Persona system section as a ``(role, content)`` piece.

    Verbatim move of the ``resolve_persona`` block of ``_prepare_context``.
    """
    from machina.core.config import config
    from machina.soulspec.runtime import resolve_persona

    effective = resolve_persona(
        soul_spec,
        requested_style=config.get("persona_description") or soul_spec.persona.requested_style,
        notes=growth_notes,
        growth_enabled=growth_state == "active",
    )
    system_prompt = effective.render_prompt(
        can_learn=allowed_tools is None or "learn_personality" in allowed_tools,
        rsi_choice=rsi_choice or {},
    )
    return ("system", system_prompt)


def build_project_instruction_section(session) -> tuple[str, str]:
    """Project ``AGENTS.md`` guidance as a bounded, non-authoritative piece."""
    from machina.core.project_instructions import build_project_instruction_section as _build

    return ("system", _build(session=session))


def build_capability_section(
    session,
    tool_names: set[str],
    growth_state: str,
    user_message: str = "",
) -> tuple[str, str]:
    """Capability-context suffix as a ``(role, content)`` piece.

    Verbatim move of the ``capability_context`` block of ``_prepare_context``.
    """
    from machina.core.self_knowledge import capability_context, compact_capability_context
    from machina.core.self_query import is_self_knowledge_question

    if is_self_knowledge_question(user_message):
        return (
            "system",
            capability_context(
                session,
                tool_names=tool_names,
                growth_state=growth_state,
                self_query=True,
            ),
        )
    return (
        "system",
        compact_capability_context(
            session,
            tool_names=tool_names,
            growth_state=growth_state,
        ),
    )


def build_skill_section(
    user_message: str,
    session,
    recent,
    allowed_tools: list[str] | None,
    skill_weights: dict,
    activated,
    system_base: str,
    stage: str | None = None,
) -> tuple[str, str]:
    """Automatic-skill-context suffix as a ``(role, content)`` piece.

    Verbatim move of the ``automatic_skill_context`` block of
    ``_prepare_context`` (budget arithmetic unchanged): ``available`` is
    measured against ``system_base`` (the persona+capability text), exactly
    as the inline version measured ``system_prompt`` at that point.
    """
    from machina.core.assembler import get_token_count
    from machina.skills.runtime import automatic_skill_context

    query_tokens = get_token_count("\n\n## Current Query\n" + user_message)
    available = (
        session.context_budget
        - min(query_tokens, session.context_budget // 2)
        - get_token_count(system_base)
        - 32
    )
    return (
        "system",
        automatic_skill_context(
            user_message,
            budget=min(1200, session.context_budget // 5, max(0, available)),
            can_read=allowed_tools is None or "skill_read" in allowed_tools,
            can_search=allowed_tools is None or "skill_list" in allowed_tools,
            can_resources=allowed_tools is None or "skill_resource" in allowed_tools,
            recent=recent,
            goal=session.goal,
            skill_weights=skill_weights,
            activated=activated,
            # Deterministic phase fact (token-free): lets per-turn skill
            # disclosure follow the task's stage (inspect -> debug ->
            # implement -> verify) instead of staying anchored to the opening
            # prompt. ``None`` leaves selection exactly as before.
            stage_state=({"stage": stage, "stage_source": "model"} if stage else None),
            # The harness playbook owns the general task process. Skill bodies
            # load only when the model reads one, so an irrelevant workflow
            # cannot cost hundreds of tokens before the first tool call.
            mode="pointer",
        ),
    )


# V2 triage-driven methodology hints (advisory text only, deterministic per
# class, no provider calls, no tool forcing). Bounded: <= 60 tokens each
# (pinned by tests/test_v2_triage_hints.py).
_TRIAGE_HINTS: dict[str, str] = {
    "learn-directory": (
        "Workflow hint: this looks like directory learning — call learn_directory "
        "on the target path first and ground your plan in its digest (hotspots, "
        "entry points, tests) before proposing or making changes."
    ),
}


# Output policies (T6). "legacy" keeps the existing single brevity sentence
# embedded in SYSTEM_PROMPT/personas. "concise" appends an answer-first policy
# that still preserves requested detail and exact technical payloads — visible
# brevity never trades away safety, caveats, or requested depth.
_CONCISE_OUTPUT_POLICY = (
    "Answer directly. Avoid greetings, repeated plans, redundant recaps, and "
    "routine narration between tool calls.\n"
    "Preserve requirements, caveats, negations, numbers, units, exact code, "
    "commands, paths, and errors.\n"
    "Match the user's requested detail. Explain fully when needed for safety, "
    "ambiguity, teaching, or complex implementation."
)


def output_policy_section() -> str:
    """Policy block for the configured ``output_policy`` ("" for legacy)."""
    try:
        from machina.core.config import config

        policy = str(config.get("output_policy") or "legacy").strip().lower()
    except Exception:
        return ""
    if policy == "concise":
        return _CONCISE_OUTPUT_POLICY
    return ""


_output_policy_section = output_policy_section


def build_system_prompt(
    soul_spec,
    allowed_tools: list[str] | None,
    session,
    user_message: str,
    recent,
    growth_notes,
    growth_state: str,
    rsi_choice: dict,
    activated,
    tool_names: set[str],
    *,
    triage: str | None = None,
    meta_route: str | None = None,
    project_instructions: str = "",
    include_repair: bool = True,
    stage: str | None = None,
) -> str:
    """Full system prompt: persona + capability + skills (+ triage hint).

    Calls the per-section builders in the exact order ``_prepare_context``
    used, so the assembled text is byte-identical to the inline version for
    every triage label without a hint — and for ``triage=None``.

    ``triage`` is the advisory task class recorded by the controller wiring
    hook. A matching hint (deterministic, <= 60 tokens) is appended after the
    skill section; it is prompt text only, never enforcement and never a new
    model call. ``meta_route`` is the optional local meta-harness route line;
    it is appended last and an empty/None value leaves the prompt byte-identical.
    """
    _role, persona_text = build_persona_section(
        soul_spec, allowed_tools, growth_notes, growth_state, rsi_choice or {}
    )
    _role, capability_text = build_capability_section(
        session, tool_names, growth_state, user_message
    )
    system_base = persona_text + capability_text
    if project_instructions.strip():
        system_base = f"{system_base}\n\n{project_instructions.strip()}\n\n"
    _role, skill_text = build_skill_section(
        user_message,
        session,
        recent,
        allowed_tools,
        (rsi_choice or {}).get("skill_weights", {}),
        activated,
        system_base,
        stage,
    )
    composed = system_base + skill_text
    policy_text = output_policy_section()
    if policy_text:
        composed = f"{composed}\n\n{policy_text}"
    if include_repair:
        from machina.core.capability_router import route_prompt
        from machina.core.playbooks import playbook_text

        route = route_prompt(user_message, triage=triage)
        playbook_name = route.playbook
        if playbook_name or route.ambiguous:
            from machina.core.provider import audit_log

            if playbook_name:
                audit_log(
                    "playbook_selected",
                    playbook=playbook_name,
                    triage=triage,
                    session_id=str(session.id),
                    agent_id=session.agent_id,
                )
            audit_log(
                "capability_route",
                **route.to_dict(),
                session_id=str(session.id),
                agent_id=session.agent_id,
            )
        workspace = None
        try:
            from machina.core.project_instructions import _workspace_root

            workspace = _workspace_root(session)
        except Exception:
            workspace = None
        repair_text = playbook_text(playbook_name, user_message, workspace=workspace)
    else:
        repair_text = ""
    if repair_text:
        composed = f"{composed}\n\n{repair_text}"
    hint = _TRIAGE_HINTS.get(triage) if triage else None
    if hint:
        composed = f"{composed}\n\n{hint}"
    if meta_route:
        composed = f"{composed}\n\n{meta_route}"
    return composed


def assemble_turn_prompt(
    assembler,
    system_prompt: str,
    goal,
    recent,
    retrieved_chunks,
    query: str,
    *,
    omitted_evidence: int = 0,
    skip_conversation: bool = False,
) -> str:
    """Assemble the ephemeral dynamic tail via ``PromptAssembler``."""
    return assembler.assemble(
        system_prompt=system_prompt,
        goal=goal,
        recent_chunks=recent,
        retrieved_chunks=retrieved_chunks,
        query=query,
        omitted_evidence=omitted_evidence,
        skip_conversation=skip_conversation,
    )


def build_native_turn_messages(
    system_prompt: str,
    summary: str | None,
    history: list[dict[str, Any]],
    dynamic_tail: str,
    images: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Build a native role-message turn.

    Static instructions, the stable compaction anchor, and the append-only
    active history precede the per-step dynamic tail. Keeping history in
    native ``user``/``assistant`` messages preserves ChatML-style role
    boundaries and a stable provider-cache prefix instead of flattening prior
    turns into one Markdown user message. ``dynamic_tail`` owns Recent
    Activity, retrieved context, the goal, and the live query.
    """
    messages: list[dict[str, Any]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    if summary and summary.strip():
        summary_text = summary.strip()
        if len(summary_text) > 8000:
            summary_text = "…" + summary_text[-8000:]
        messages.append(
            {
                "role": "user",
                "content": "[Session Compaction Checkpoint]\n"
                "Earlier turns were compacted. Continue from this summary.",
            }
        )
        messages.append({"role": "assistant", "content": summary_text})
    for entry in history:
        role = entry.get("role")
        content = entry.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        if not content.strip():
            continue
        if messages and messages[-1].get("role") == role:
            # Some interrupted turns can leave adjacent same-role rows; merge
            # them so strict alternating-role providers keep accepting the
            # prefix after a resume.
            messages[-1]["content"] = f"{messages[-1]['content']}\n\n{content.strip()}"
        else:
            messages.append({"role": role, "content": content})
    tail_messages = build_turn_messages(dynamic_tail, images)
    tail = tail_messages[0]
    if messages and messages[-1].get("role") == tail.get("role"):
        # An interrupted prior turn can leave history ending on a user row.
        # Merge the live tail into it so strict alternating-role providers
        # still accept the request (images stay as content blocks).
        previous = messages[-1].get("content")
        current = tail.get("content")
        if isinstance(previous, str) and isinstance(current, str):
            messages[-1]["content"] = f"{previous}\n\n{current}"
        elif isinstance(current, list):
            messages[-1]["content"] = (
                [{"type": "text", "text": previous}, *current]
                if isinstance(previous, str)
                else [*previous, *current]
            )
        elif isinstance(previous, list) and isinstance(current, str):
            messages[-1]["content"] = [*previous, {"type": "text", "text": current}]
        else:
            messages.extend(tail_messages)
    else:
        messages.extend(tail_messages)
    return messages


def wrap_prompt_with_images(prompt: str, images: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Wrap the assembled prompt as provider messages (verbatim move)."""
    from machina.core.images import image_content

    # Keep the latest image-bearing user turn in recent context useful on
    # follow-up requests and after gateway restart. Raw encodings never go
    # through the text assembler, retrieval embeddings, or display history.
    return [{"role": "user", "content": image_content(prompt, images)}]


def build_turn_messages(prompt: str, images: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Composer returning the ``(role, content)`` message list for a turn."""
    return wrap_prompt_with_images(prompt, images)


def prompt_section_tokens(sections: dict[str, str]) -> dict[str, int]:
    """Token count per prompt section (diagnostics only, never mutates input).

    Thin alias over ``execution_context.count_prompt_sections`` so prompt
    callers have one home for both assembly and diagnostics.
    """
    from machina.core.execution_context import count_prompt_sections

    return count_prompt_sections(sections)


def tool_message_limit(tool_name: str | None) -> int:
    """Append-time preview cap for a tool result (verbatim move).

    Skill pages and status snapshots already have bounded output.
    Preserve continuation offsets and complete JSON beyond the preview cap.
    """
    return (
        9000
        if tool_name
        in (
            "skill_read",
            "skill_resource",
            "harness_status",
            "harness_catalog",
            "search_documents",
            # Artifact pages can be up to ~4k by contract. Capping them to the
            # generic 1k preview made the model re-read the same page forever.
            "artifact_read",
            "artifact_search",
            "artifact_describe",
            # Browser reports are bounded and failure-first; do not split a
            # small verification report into an artifact + re-read cycle.
            "browser_verify",
            "web_verify",
            "computer",
        )
        else 1000
    )
