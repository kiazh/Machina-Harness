"""Deterministic phase controllers for repository repair and exploration turns.

The repair protocol is advisory prompt text. ``TaskRunPolicy`` supplies the
authoritative part: it counts turns and tool calls, notices repeated failed
actions, tracks whether the run has edited source and verified it, and emits
one bounded nudge when the model has spent too long without editing.

``ExplorationPolicy`` is a separate controller for explicit whole-repository
learning prompts. It is never active for repair, implementation, or ordinary
question turns; for exploration it preloads delegation, injects one directive,
and bounds manual directory listing so the turn ends in a report rather than an
orientation loop.

Both controllers are intentionally conservative. They do not force a tool or
rewrite the model's plan; they stop runaway loops and keep the final evidence
gate honest.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from machina.core.delegation_gate import assignment_text
from machina.core.deliverables import DeliverableTracker, extract_deliverables
from machina.core.harness_variant import active_variant
from machina.core.repair_gate import has_verification_evidence, is_repair_task
from machina.core.token_budget import bounded_env_int

_REPAIR_NETWORK_BLOCKED: ContextVar[bool] = ContextVar(
    "machina_repair_network_blocked", default=False
)
_TASK_MAX_TURNS_OVERRIDE: ContextVar[int | None] = ContextVar(
    "machina_task_turn_override", default=None
)
_TASK_MAX_TOOL_CALLS_OVERRIDE: ContextVar[int | None] = ContextVar(
    "machina_task_tool_call_override", default=None
)


@contextmanager
def task_run_limits(*, max_turns: int | None = None, max_tool_calls: int | None = None):
    """Temporarily bound a delegated turn (e.g. a live desktop worker)."""
    turn_token = _TASK_MAX_TURNS_OVERRIDE.set(max_turns)
    tool_token = _TASK_MAX_TOOL_CALLS_OVERRIDE.set(max_tool_calls)
    try:
        yield
    finally:
        _TASK_MAX_TURNS_OVERRIDE.reset(turn_token)
        _TASK_MAX_TOOL_CALLS_OVERRIDE.reset(tool_token)


def set_repair_network_blocked(value: bool) -> None:
    """Apply the repair-turn network policy to tool execution."""
    _REPAIR_NETWORK_BLOCKED.set(bool(value))


def repair_network_blocked() -> bool:
    """Whether the current repair turn forbids outbound source fetches."""
    return _REPAIR_NETWORK_BLOCKED.get()


DEFAULT_MAX_TURNS = 500
DEFAULT_MAX_TOOL_CALLS = 1200
# 60 turns is no longer a guillotine. It is a *reflection checkpoint*: the
# agent gets one nudge to check whether it is making real progress or spinning
# on the same actions, then keeps working. Genuine stuck-states are caught by
# the loop detectors (repeated_failure/repeated_action/recall_loop/
# exploration_loop); the high MAX_TURNS above is only a last-resort ceiling so
# a truly runaway turn still terminates.
DEFAULT_CHECKPOINT_TURNS = 60
DEFAULT_MAX_REPEATS = 3
DEFAULT_MAX_ACTION_REPEATS = 3
_SCRATCH_PROBE_REPEATS = 8
DEFAULT_MAX_RECALL_CALLS = 12
DEFAULT_MAX_EXPLORATION_CALLS = 10
# Churn threshold: how many times the same source file may be rewritten with
# no new verification passing before the agent gets a reflection nudge.
DEFAULT_MAX_CHURN_WRITES = 4
# Leave enough room at the end of a bounded turn to converge and write a
# report. The model gets one warning nudge before the hard cap and one
# tool-free answer step at the cap.
DEFAULT_WRAP_UP_TURNS = 4
DEFAULT_WRAP_UP_TOOL_CALLS = 10
# An explicit "learn the whole repository" request is not an orientation loop;
# give it enough room to survey the tree while the turn/tool caps still bound it.
DEFAULT_REPO_WIDE_EXPLORATION_CALLS = 200
# The explicit exploration controller bounds *manual listing* to a short
# orientation burst; delegation and targeted reads remain available.
DEFAULT_MAX_EXPLORATION_LISTINGS = 25
DEFAULT_EDIT_NUDGE_TURNS = 10
DEFAULT_FORCE_EDIT_TURNS = 0
DEFAULT_ARTIFACT_NUDGE_READS = 3
DEFAULT_JOB_NUDGE_POLLS = 6
MAX_TURNS_ENV = "MACHINA_TASK_RUN_MAX_TURNS"
MAX_TOOL_CALLS_ENV = "MACHINA_TASK_RUN_MAX_TOOL_CALLS"
CHECKPOINT_TURNS_ENV = "MACHINA_TASK_RUN_CHECKPOINT_TURNS"
DEADLINE_EPOCH_ENV = "MACHINA_RUN_DEADLINE_EPOCH"
BUILD_EPOCH_ENV = "MACHINA_RUN_BUILD_EPOCH"
LEAN_TOOLS_ENV = "MACHINA_REPAIR_LEAN_TOOLS"

# A repair turn should not spend context on web research, memory management,
# delegation, or skill installation unless the task explicitly needs them.
# Keeping this list small also keeps the tool schema out of every request.
REPAIR_TOOL_NAMES = frozenset(
    {
        "read_file",
        "write_file",
        "list_files",
        "search_files",
        "terminal",
        "terminal_job",
        "code_intelligence",
        "learn_directory",
        "openspec_inspect",
        "artifact_read",
        "artifact_search",
        "artifact_describe",
        # Dynamic schemas may be absent from the initial core surface; keep
        # the explicit loader available so a repair can request them.
        "tool_load",
    }
)

# Keep the lean toolset lean for pure repair work, but preserve tools the user
# explicitly asks for. A repair prompt that also asks for a skill or a
# delegated specialist must not silently lose those capabilities.
REPAIR_COLLABORATION_TOOLS = frozenset(
    {
        "delegate",
        "delegate_status",
        "list_agents",
        "skill_list",
        "skill_read",
        "skill_resource",
    }
)
_COLLABORATION_CUES = ("delegat", "subagent", "multi-agent", "skill")

TASK_RUN_TURN_LIMIT_TEXT = (
    "Task-run turn limit reached. The turn stopped before producing a final answer "
    "to prevent a runaway loop; any completed tool effects above are preserved."
)
TASK_RUN_TOOL_LIMIT_TEXT = (
    "Task-run tool-call limit reached. The turn stopped before producing a final answer "
    "to prevent a runaway loop; any completed tool effects above are preserved."
)
TASK_RUN_REPEAT_TEXT = (
    "Reflection: the same action has failed several times in a row. Stop and ask "
    "what is actually going on — diagnose the root cause before trying again, or "
    "change approach. This is not a stop; you may continue once you have a new plan."
)
TASK_RUN_REPEAT_ACTION_TEXT = (
    "Reflection: you have run the same tool action repeatedly without a source edit "
    "or new coverage. Pause and ask whether it is moving you toward the goal; if not, "
    "change approach. This is a prompt to rethink, not a stop."
)
TASK_RUN_OBSERVATION_LOOP_TEXT = (
    "Reflection: you have made several read-only observations in a row without acting. "
    "You already have the evidence you need; answer from it now or take a concrete "
    "action instead of reading the same app/window again."
)
TASK_RUN_OBSERVATION_FAILURE_TEXT = (
    "Reflection: observation calls have failed two turns in a row. Do not repeat the same "
    "read/observe/list_windows approach. Scope the next call to the target app (for computer: "
    "pass app=<the app name>), act from the last good snapshot, or report the blocker. "
    "Change approach now; this is not a stop."
)
TASK_RUN_WEB_BLOCK_TEXT = (
    "Reflection: the site is blocking automated browsing (access denied, captcha, or bot "
    "check). Stop retrying that site; report the blocker clearly or use a different "
    "source/tool."
)
_OBSERVATION_COMPUTER_ACTIONS = frozenset(
    {"read", "observe", "list_windows", "list_apps", "locate"}
)
_OBSERVATION_BROWSER_COMMANDS = frozenset({"state", "get", "find", "extract", "wait"})
_WEB_BLOCK_RE = re.compile(
    r"(?:access denied|just a moment\.\.\.|verify you are human|captcha|unusual traffic|"
    r"if this persists, please email us|403 forbidden|error 418|bot or not|request blocked|"
    r"locator\.inner_text: timeout|locator\.click: timeout)",
    re.IGNORECASE,
)


def _is_observation_entry(entry: dict[str, Any]) -> bool:
    if entry.get("tool") != "computer":
        return False
    args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
    action = str(args.get("action") or "").strip().lower()
    if action == "browser":
        return str(args.get("command") or "").strip().lower() in _OBSERVATION_BROWSER_COMMANDS
    return action in _OBSERVATION_COMPUTER_ACTIONS


def _observation_signature(entry: dict[str, Any]) -> str:
    args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
    action = str(args.get("action") or "").strip().lower()
    app = str(args.get("app") or "").strip().casefold()
    if action == "browser":
        command = str(args.get("command") or "").strip().lower()
        first = ""
        values = args.get("args") if isinstance(args.get("args"), list) else []
        if command in {"get", "find"} and values:
            first = str(values[0])
        return f"browser:{command}:{first}:{args.get('backend') or ''}"
    return f"computer:{action}:{app}"


def _observation_failed(entry: dict[str, Any]) -> bool:
    """True when an observation entry failed or timed out without a snapshot."""
    if _failed(entry):
        return True
    text = str(entry.get("result_preview") or entry.get("result") or "")[:600].casefold()
    if text.startswith(("error:", "error (")):
        return True
    return "did not stabilize" in text or "did not finish within" in text or "timed out" in text


def _is_web_block_entry(entry: dict[str, Any]) -> bool:
    tool = str(entry.get("tool") or "")
    if tool not in {"computer", "browser", "web_browse", "web_extract", "web_search", "open_url"}:
        return False
    text = str(entry.get("result_preview") or entry.get("result") or "")[:2000]
    if not _WEB_BLOCK_RE.search(text):
        return False
    # Ordinary news/article pages can mention these words; a real block page is
    # short or is a failed/timed-out browser call.
    failed = bool(entry.get("outcome") in {"failed", "denied"}) or bool(entry.get("error"))
    return failed or len(text) <= 700


TASK_RUN_REPEATED_EDIT_NUDGE = (
    "The same terminal edit has run several times without a passing verification. "
    "Stop applying that command. Read the affected file as it exists now, reproduce the "
    "smallest failing case, and use the evidence to make a different, targeted edit. "
    "Run the check again before editing further."
)
TASK_RUN_RECALL_LIMIT_TEXT = (
    "Reflection: you have made many past-conversation lookups without acting on the "
    "evidence. Ask what you are still missing — then act on what you already have "
    "rather than looking again. Not a stop; continue once you act."
)
TASK_RUN_EXPLORATION_LIMIT_TEXT = (
    "Reflection: many directory listings without reading or changing a file. Ask "
    "whether you are oriented yet; if so, read the specific files the task names and "
    "start the work. Not a stop; continue with a concrete next step."
)
TASK_RUN_CHURN_TEXT = (
    "Reflection: you have rewritten the same file several times without any new "
    "verification passing. Ask what is really wrong with the current approach — the "
    "repeated edits are not converging. Step back, diagnose the root cause, and try a "
    "genuinely different strategy rather than another variation. This is not a stop."
)
TASK_RUN_WRAP_UP_NUDGE = (
    "You are close to this turn's budget. Converge now instead of opening new work: "
    "finish the current line of investigation, then write a final answer with the "
    "findings and links you actually verified, plus a short list of what you could "
    "not check. A partial but honest report is better than a failed turn."
)
TASK_RUN_BUILD_NUDGE = (
    "Build checkpoint: you are past the halfway point of this run. If the "
    "requested file or artifact does not exist, write a complete working version "
    "now, even if rough. If it exists, run the acceptance check and fix only what "
    "fails. Stop reading, measuring, or probing until the deliverable exists."
)
TASK_RUN_DEADLINE_NUDGE = (
    "The run deadline is within a few minutes. Stop expanding or verifying. "
    "Make sure the deliverable exists and is runnable, run only the single most "
    "important check, then finish and report. Do not start another investigation."
)
TASK_RUN_CHECKPOINT_NUDGE = (
    "Progress checkpoint: you have taken many steps on this task. Pause and judge "
    "honestly — are you converging toward the goal, or repeating similar actions "
    "without new progress? If the task asks for a file, artifact, or concrete result "
    "and it does not exist yet, create a working version now and refine it from real "
    "output. If you are looping or stuck, stop that approach and diagnose the root "
    "cause or try a different strategy. If you are making real progress, keep going "
    "and finish the task; there is no hard step limit while you are advancing."
)
TASK_RUN_FINAL_ANSWER_DIRECTIVE = (
    "This turn's task-run budget, run deadline, or repeated-loop guard is exhausted. "
    "Do not call any tools, and do not output XML, DSML, or any other tool-call syntax. "
    "Write plain prose under 200 words: the best final answer from the evidence "
    "already gathered, naming what you verified, what remains unchecked, and the "
    "source links or file paths you actually saw. Do not paste code or file contents; "
    "any deliverable is already on disk or was not written. Do not invent results, "
    "do not ask whether to continue, and do not restate the request. The report will "
    "be treated as a bounded checkpoint."
)
TASK_RUN_FINAL_ANSWER_MARKER = (
    "[Budget checkpoint: this report was finalized at the per-turn limit. "
    "Unverified details may be missing.]"
)
TASK_RUN_FINAL_ANSWER_FAILED_TEXT = (
    "The final-answer step ended without a final answer. The turn stopped at the "
    "run deadline instead of resuming tool work."
)
# Some chat templates emit tool calls as text when the tool schema is hidden.
# A checkpoint must never persist that syntax as if it were a report.
_TOOL_CALL_TEXT_RE = re.compile(
    r"<\|?DSML\|?|<tool_call\b|</?invoke\b|<function=|<\|\s*tool",
    re.IGNORECASE,
)


def looks_like_tool_call_text(text: str) -> bool:
    """Whether a completion is tool-call syntax rather than a written answer."""
    return bool(text) and bool(_TOOL_CALL_TEXT_RE.search(text))


EXPLORATION_DELEGATION_DIRECTIVE = (
    "Repository-wide exploration is requested. Do not walk the tree with repeated "
    "directory listings: delegate and delegate_status are already in this step's "
    "tool surface. Fan out read-only researchers in parallel, one per area "
    "(for example core runtime, tools and tests, gateway/UI, docs/integrations), "
    "then synthesize their reports. Use targeted reads for gaps; do not reload "
    "delegate with tool_load."
)
EXPLORATION_FALLBACK_DIRECTIVE = (
    "Repository-wide exploration is requested. Delegation is unavailable to this "
    "agent, so read targeted files directly instead of walking the tree with "
    "repeated directory listings, then produce the holistic report."
)
EXPLORATION_LISTING_NUDGE = (
    "Orientation listing cap reached. Stop listing directories. Delegate the "
    "remaining read-only surveys with delegate, or answer now from the evidence "
    "already gathered. The final report must cover architecture, key modules and "
    "responsibilities, main data and control flow, tests and verification, and "
    "risks or gaps."
)
EXPLORATION_FINAL_DIRECTIVE = (
    "Manual directory listing is over. No tools are available on this step. Write "
    "the holistic report now from the evidence already gathered: architecture, key "
    "modules and responsibilities, main data and control flow, tests and "
    "verification, and risks or gaps."
)
EXPLORATION_FINAL_TEXT = (
    "Repository exploration stopped at the manual listing cap. The turn could not "
    "produce a tool-free report, so it is ending with the evidence already "
    "gathered. Report the holistic findings now: architecture, key modules and "
    "responsibilities, main data and control flow, tests and verification, and "
    "risks or gaps."
)
TASK_RUN_EDIT_NUDGE = (
    "No source edit has been made after a substantial investigation. Stop widening "
    "the search: use the failure evidence you already have, make the smallest "
    "source-only change, and then run the narrowest relevant verification."
)
TASK_RUN_NETWORK_NUDGE = (
    "External network access is disabled during this repair. Do not retry "
    "curl/wget, package installs, or VCS fetches. Inspect the local source and "
    "tests, make a source-only change, then run the narrowest local verification."
)
TASK_RUN_FORCE_EDIT_NUDGE = (
    "Investigation is over. Read and search tools are disabled until a source "
    "edit exists. Write the smallest source-only patch now; verification tools "
    "return after the edit."
)


def _force_edit_text() -> str:
    workspace = os.environ.get("MACHINA_WORKSPACE_ROOT") or os.getcwd()
    return (
        f"{TASK_RUN_FORCE_EDIT_NUDGE} The repository root is {workspace}; "
        "write a path relative to that root."
    )


TASK_RUN_ARTIFACT_NUDGE = (
    "You are spending turns paging the same retained artifact. Stop paging: use "
    "the excerpt already visible, make the source change, and verify the behavior."
)
TASK_RUN_JOB_NUDGE = (
    "You are polling background jobs repeatedly. Wait for the relevant job once, "
    "then act on its result; do not busy-poll while other work remains."
)
TASK_RUN_FINALIZE_NUDGE = (
    "A source edit and a successful targeted verification are already present. "
    "Do not call any more tools. Report the final diff and the exact verification result now."
)

_EDIT_COMMAND_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"apply_patch|git\s+apply|patch\s+-p|sed\s+-i|perl\s+-pi|"
    r"tee\s+|cat\s*>|python(?:3)?\s+-\s*<<|"
    r"python(?:3)?\s+-c\s+.*(?:write_text|write_bytes|open\()"
    r")",
    re.IGNORECASE,
)
_VERIFY_COMMAND_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|nox|tox|npm\s+(?:run\s+)?test|"
    r"pnpm\s+test|yarn\s+test|cargo\s+test|go\s+test|ruff|mypy|tsc|eslint)\b",
    re.IGNORECASE,
)
_SCRATCH_PROBE_RE = re.compile(
    r">\s*(?P<path>/(?:tmp|var/tmp)/[^\s&|;<>]+)"
    r"\s+&&\s+(?P<runner>[^\n&|;<>]+?)\s+(?P=path)\s*$",
)
# An orientation listing only when the command actually lists: a path segment
# such as ``src/dir/file.py`` or a pattern argument containing "find" must not
# make a real read look like a directory scan.
_EXPLORATION_COMMAND_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:ls|dir|tree|find|get-childitem)\b|"
    r"\bgit\s+ls-files\b|"
    r"\brg\s+--files\b|"
    r"\bos\.(?:listdir|scandir|walk)\s*\(",
    re.IGNORECASE,
)
# Terminal-based reads/searches still count as progress for the consecutive
# orientation budget, even if the model bypassed read_file/search_files.
_READ_COMMAND_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"cat|bat|head|tail|less|more|nl|sed|awk|"
    r"grep|rg|ag|ack|wc|stat|file|"
    r"git\s+(?:diff|show|log|blame|grep|cat-file)"
    r")\b",
    re.IGNORECASE,
)
_REPO_WIDE_SCOPE_RE = re.compile(
    r"\b(?:entire|whole|full|complete|all|every)\s+"
    r"(?:repo(?:sitory)?|project|code\s*base|directory|tree|source(?:\s+tree)?|"
    r"files?|directories|dirs|modules?|packages?)\b",
    re.IGNORECASE,
)
_EXPLORATION_INTENT_RE = re.compile(
    r"\b(?:explor\w*|learn\w*|understand\w*|study(?:ing)?|inspect\w*|"
    r"survey\w*|review\w*|map(?:ping)?|read(?:ing)?|walk(?:ing)?|"
    r"browse|browsing|analy[sz]\w*|digest\w*|holistic|overview|orient\w*)\b",
    re.IGNORECASE,
)
_REPO_WIDE_PHRASE_RE = re.compile(
    r"\b(?:line[\s-]+(?:by[\s-]+)?line|file[\s-]+by[\s-]+file|"
    r"directory[\s-]+by[\s-]+directory|"
    r"learn\s+(?:the\s+)?(?:code\s*base|repo(?:sitory)?|project)|"
    r"understand\s+(?:the\s+)?(?:code\s*base|repo(?:sitory)?|project)|"
    r"holistic\s+(?:full\s+)?"
    r"(?:exploration|review|analysis|understanding|view|picture|overview|map)|"
    r"(?:full|complete|holistic|comprehensive)\s+"
    r"(?:view|picture|understanding|overview|review)\s+of\s+"
    r"(?:the\s+)?(?:repo(?:sitory)?|project|code\s*base))\b",
    re.IGNORECASE,
)
# Explicit whole-repository prompts arrive with ordinary typos. Normalize only
# the misspellings observed in real requests; this must not fuzzy-match generic
# wording into an exploration turn.
_TYPO_NORMALIZATIONS = (
    ("directoyr", "directory"),
    ("understadn", "understand"),
    ("understnad", "understand"),
)


def _normalized_exploration_text(message: str) -> str:
    text = message.casefold()
    for typo, replacement in _TYPO_NORMALIZATIONS:
        text = text.replace(typo, replacement)
    return text


def _wants_repo_wide_exploration(message: str) -> bool:
    """Whether the prompt explicitly asks to learn/explore the whole repository."""
    text = _normalized_exploration_text(message)
    return bool(
        _REPO_WIDE_PHRASE_RE.search(text)
        or (_REPO_WIDE_SCOPE_RE.search(text) and _EXPLORATION_INTENT_RE.search(text))
    )


def configured_max_turns() -> int:
    return bounded_env_int(MAX_TURNS_ENV, DEFAULT_MAX_TURNS, 100_000)


def configured_max_tool_calls() -> int:
    return bounded_env_int(MAX_TOOL_CALLS_ENV, DEFAULT_MAX_TOOL_CALLS, 100_000)


def configured_checkpoint_turns() -> int:
    """Soft reflection checkpoint (0 disables the nudge)."""
    return bounded_env_int(CHECKPOINT_TURNS_ENV, DEFAULT_CHECKPOINT_TURNS, 100_000)


def configured_deadline_epoch() -> float | None:
    """The absolute run deadline supplied by a bounded runner, if any."""
    return _configured_epoch(DEADLINE_EPOCH_ENV)


def configured_build_epoch() -> float | None:
    """The build checkpoint supplied by a bounded runner, if any."""
    return _configured_epoch(BUILD_EPOCH_ENV)


def _configured_epoch(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def lean_tools_enabled() -> bool:
    raw = os.environ.get(LEAN_TOOLS_ENV)
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def _variant_pick(values: dict[str, Any], name: str, current: Any, default: Any) -> Any:
    """Use the active variant unless the caller passed an explicit override."""
    if values and current == default:
        return values[name]
    return current


def _command(entry: dict[str, Any]) -> str:
    args = entry.get("args")
    if not isinstance(args, dict):
        return ""
    command = args.get("command")
    return command if isinstance(command, str) else ""


_SOURCE_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".scala",
        ".scm",
        ".sh",
        ".sql",
    }
)


def _write_path(entry: dict[str, Any]) -> str:
    args = entry.get("args")
    if not isinstance(args, dict):
        return ""
    path = args.get("path")
    return path if isinstance(path, str) else ""


def _is_source_edit(entry: dict[str, Any]) -> bool:
    if entry.get("tool") not in {"write_file", "edit_file"} or _failed(entry):
        return False
    return Path(_write_path(entry)).suffix.casefold() in _SOURCE_SUFFIXES


def _is_edit(entry: dict[str, Any]) -> bool:
    if entry.get("tool") in {"write_file", "edit_file"}:
        return True
    return bool(_EDIT_COMMAND_RE.search(_command(entry)))


def _is_read_or_search(entry: dict[str, Any]) -> bool:
    """Real evidence-gathering calls, including terminal reads/searches."""
    if entry.get("tool") in {"read_file", "search_files", "code_intelligence"}:
        return True
    return entry.get("tool") == "terminal" and bool(_READ_COMMAND_RE.search(_command(entry)))


def _is_verification(entry: dict[str, Any]) -> bool:
    return bool(_VERIFY_COMMAND_RE.search(_command(entry)))


def _is_exploration(entry: dict[str, Any]) -> bool:
    """Directory-listing calls (the orientation-loop shape)."""
    if entry.get("tool") == "list_files":
        return True
    return entry.get("tool") == "terminal" and bool(_EXPLORATION_COMMAND_RE.search(_command(entry)))


def _failed(entry: dict[str, Any]) -> bool:
    returncode = entry.get("returncode")
    return entry.get("outcome") in {"failed", "denied"} or (
        isinstance(returncode, int) and returncode != 0
    )


def _fingerprint(entry: dict[str, Any]) -> str:
    payload = {
        "tool": entry.get("tool"),
        "args": entry.get("args"),
        "returncode": entry.get("returncode"),
        "preview": entry.get("result_preview"),
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _action_fingerprint(entry: dict[str, Any]) -> str:
    """Tool + exact args, deliberately ignoring success or result text.

    Success is the dangerous case for a loop: the old guard only noticed
    repeated *failures*, so repeated successful directory listings or recalls
    could run until the provider or the human gave up.
    """
    payload = {"tool": entry.get("tool"), "args": entry.get("args")}
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# Reopening the same file is allowed: a model may legitimately do that after
# context condensation. Repeated searches, expensive terminal actions and
# recall are guarded instead.
_ACTION_REPEAT_EXEMPT = frozenset(
    {
        "read_file",
        "list_files",
        "artifact_read",
        "artifact_search",
        "artifact_describe",
        "terminal_job",
        "delegate_status",
        "tool_load",
    }
)
_RECALL_TOOLS = frozenset({"session_recall", "session_recall_window"})


def _append_system_context(messages: list[dict[str, Any]], text: str) -> None:
    """Append bounded policy text to the system prompt, or insert one."""
    if (
        messages
        and messages[0].get("role") == "system"
        and isinstance(messages[0].get("content"), str)
    ):
        messages[0]["content"] = f"{messages[0]['content'].rstrip()}\n\n{text}"
    else:
        messages.insert(0, {"role": "system", "content": text})


class TaskRunPolicy:
    """Phase and budget state for one repair turn."""

    def __init__(
        self,
        user_message: str,
        *,
        max_turns: int | None = None,
        max_tool_calls: int | None = None,
        max_repeats: int = DEFAULT_MAX_REPEATS,
        max_action_repeats: int = DEFAULT_MAX_ACTION_REPEATS,
        max_recall_calls: int = DEFAULT_MAX_RECALL_CALLS,
        max_exploration_calls: int = DEFAULT_MAX_EXPLORATION_CALLS,
        max_churn_writes: int = DEFAULT_MAX_CHURN_WRITES,
        edit_nudge_turns: int = DEFAULT_EDIT_NUDGE_TURNS,
        force_edit_turns: int = DEFAULT_FORCE_EDIT_TURNS,
        wrap_up_turns: int = DEFAULT_WRAP_UP_TURNS,
        wrap_up_tool_calls: int = DEFAULT_WRAP_UP_TOOL_CALLS,
        deadline_epoch: float | None = None,
        build_epoch: float | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        intent = assignment_text(user_message)
        # A harness variant is an optimizer-supplied set of bounded overrides.
        # Explicit constructor arguments win; otherwise the variant replaces
        # the process defaults for this turn only.
        variant = active_variant()
        variant_values = variant.resolved() if variant is not None else {}
        self.active = is_repair_task(intent)
        # Explicitly named deliverables only; vague prompts extract nothing
        # and the tracker stays inert on ordinary chat/research turns.
        self.deliverables = DeliverableTracker(
            extract_deliverables(intent) if variant_values.get("deliverable_gate", True) else (),
            workspace_root=workspace_root or Path.cwd(),
        )
        self._deliverable_nudged = False
        self.lean_tools = (
            bool(variant_values["lean_tools"]) if variant_values else lean_tools_enabled()
        )
        self._prompt = intent.casefold()
        self.repo_wide_exploration = _wants_repo_wide_exploration(intent)
        override_turns = _TASK_MAX_TURNS_OVERRIDE.get()
        override_tools = _TASK_MAX_TOOL_CALLS_OVERRIDE.get()
        if max_turns is None:
            self.max_turns = (
                override_turns
                if override_turns is not None
                else variant_values.get("max_turns", configured_max_turns())
            )
        else:
            self.max_turns = max(0, max_turns)
        if max_tool_calls is None:
            self.max_tool_calls = (
                override_tools
                if override_tools is not None
                else variant_values.get("max_tool_calls", configured_max_tool_calls())
            )
        else:
            self.max_tool_calls = max(0, max_tool_calls)
        # Explicit context-managed overrides (task_run_limits) are the only
        # hard bounds: ordinary turns still never self-terminate on counts.
        self._bounded_override = override_turns is not None or override_tools is not None
        # Soft reflection checkpoint (default 60): nudge once, never stop.
        self.checkpoint_turns = variant_values.get(
            "checkpoint_turns", configured_checkpoint_turns()
        )
        self.deadline_epoch = (
            configured_deadline_epoch() if deadline_epoch is None else deadline_epoch
        )
        self.build_epoch = configured_build_epoch() if build_epoch is None else build_epoch
        self.max_repeats = max(1, max_repeats)
        self.max_action_repeats = max(1, max_action_repeats)
        self.max_recall_calls = max(1, max_recall_calls)
        self.max_exploration_calls = max(1, max_exploration_calls)
        if self.repo_wide_exploration:
            # Explicit whole-repo learning needs many distinct listings; the
            # turn, tool-call, repeat, recall and edit guards remain unchanged.
            self.max_exploration_calls = max(
                self.max_exploration_calls, DEFAULT_REPO_WIDE_EXPLORATION_CALLS
            )
        self.max_churn_writes = max(
            1,
            _variant_pick(
                variant_values,
                "max_churn_writes",
                max_churn_writes,
                DEFAULT_MAX_CHURN_WRITES,
            ),
        )
        self.edit_nudge_turns = max(
            1,
            _variant_pick(
                variant_values,
                "edit_nudge_turns",
                edit_nudge_turns,
                DEFAULT_EDIT_NUDGE_TURNS,
            ),
        )
        self.force_edit_turns = max(
            0,
            _variant_pick(
                variant_values,
                "force_edit_turns",
                force_edit_turns,
                DEFAULT_FORCE_EDIT_TURNS,
            ),
        )
        self.wrap_up_turns = max(
            1,
            _variant_pick(
                variant_values,
                "wrap_up_turns",
                wrap_up_turns,
                DEFAULT_WRAP_UP_TURNS,
            ),
        )
        self.wrap_up_tool_calls = max(
            1,
            _variant_pick(
                variant_values,
                "wrap_up_tool_calls",
                wrap_up_tool_calls,
                DEFAULT_WRAP_UP_TOOL_CALLS,
            ),
        )
        self.turns = 0
        self.tool_calls = 0
        self.edited = False
        self.source_edited = False
        self.reproduced = False
        self.verified = False
        self.turns_without_edit = 0
        self.turns_without_source_edit = 0
        self.repeated_failure = False
        self.repeated_action = False
        self.observation_loop = False
        self.observation_failure_loop = False
        self.web_block_loop = False
        self._obs_signature = ""
        self._obs_streak = 0
        self._obs_only_streak = 0
        self._observation_failure_streak = 0
        self._web_block_streak = 0
        self._force_final_answer = False
        self.recall_loop = False
        self.recall_calls = 0
        self.exploration_loop = False
        self.exploration_calls = 0
        self.artifact_reads = 0
        self.job_polls = 0
        self.network_attempts = 0
        self._artifact_counts: dict[str, int] = {}
        self._failure_counts: dict[str, int] = {}
        self._action_counts: dict[str, int] = {}
        self._terminal_edit_counts: dict[str, int] = {}
        self._repeated_edit_pending = False
        self._repeated_terminal_edit = False
        self._learned_loop_nudged = False
        self._edit_nudged = False
        self._artifact_nudged = False
        self._job_nudged = False
        self._network_nudged = False
        self._force_edit_nudged = False
        self._finalize_nudged = False
        self._wrap_up_nudged = False
        self._checkpoint_nudged = False
        self._deadline_nudged = False
        self._build_nudged = False
        self.final_answer_taken = False
        # Churn = rewriting the same file again and again without any new
        # verification passing. Distinct from identical-action repetition: the
        # edits may all differ (varied patches) yet none converge. Tracked per
        # path and reset whenever a new verification passes.
        self.churn = False
        self._write_counts: dict[str, int] = {}
        self._churn_nudged = False
        self._repeated_failure_nudged = False
        self._repeated_action_nudged = False
        self._recall_loop_nudged = False
        self._exploration_loop_nudged = False
        self._observation_loop_nudged = False
        self._observation_failure_nudged = False
        self._web_block_loop_nudged = False

    @property
    def near_limit(self) -> bool:
        """Always ``False``: there is no turn/tool cap to approach.

        The task run has no hard budget, so there is no "near the limit" state
        and no wrap-up nudge. Convergence is the model's judgment, prompted by
        the reflection checkpoint and the unproductive-pattern nudges, never
        forced by a countdown.
        """
        return False

    def begin_final_answer(self, *, turns: int, tool_calls: int) -> bool:
        """Admit one tool-free final answer step at the hard budget edge.

        The step is granted once, and never when a loop guard already selected
        a terminal stop. It gives a broad turn a bounded checkpoint instead of
        a failed turn while keeping the hard caps real: if the model calls a
        tool on this step, the next stop check ends the turn as before. A
        bounded runner's deadline also triggers this step, so the turn can
        finish before the process is killed.
        """
        if self.final_answer_taken:
            return False
        if (
            self.repeated_failure
            or self.repeated_action
            or self.recall_loop
            or self.exploration_loop
        ):
            return False
        over_turns = self.max_turns > 0 and turns >= self.max_turns
        over_tools = self.max_tool_calls > 0 and tool_calls >= self.max_tool_calls
        deadline_reached = self.deadline_epoch is not None and time.time() >= self.deadline_epoch
        if not (over_turns or over_tools or deadline_reached or self._force_final_answer):
            return False
        self.final_answer_taken = True
        self.deliverables.note_final_answer()
        return True

    def begin_deadline_answer(self) -> bool:
        """Admit one final answer when a bounded runner's deadline is reached."""
        if self.final_answer_taken:
            return False
        if (
            self.repeated_failure
            or self.repeated_action
            or self.recall_loop
            or self.exploration_loop
        ):
            return False
        if not self._force_final_answer and (
            self.deadline_epoch is None or time.time() < self.deadline_epoch
        ):
            return False
        self.final_answer_taken = True
        self.deliverables.note_final_answer()
        return True

    def inject_final_answer_directive(self, messages: list[dict[str, Any]]) -> bool:
        """Append the one tool-free checkpoint directive to the system context."""
        if not self.final_answer_taken:
            return False
        _append_system_context(messages, TASK_RUN_FINAL_ANSWER_DIRECTIVE)
        return True

    @property
    def force_edit(self) -> bool:
        """Whether investigation has gone on long enough without an edit."""
        return (
            self.force_edit_turns > 0
            and self.active
            and self.lean_tools
            and not self.source_edited
            and self.turns_without_source_edit >= self.force_edit_turns
        )

    def allowed_tool_names(self) -> frozenset[str]:
        """Tools a lean repair turn may load or execute."""
        if not self.active or not self.lean_tools:
            return frozenset()
        if self.force_edit:
            return frozenset({"write_file"})
        allowed = set(REPAIR_TOOL_NAMES)
        if any(cue in self._prompt for cue in _COLLABORATION_CUES):
            allowed |= REPAIR_COLLABORATION_TOOLS
        return frozenset(allowed)

    def filter_tool_defs(self, tool_defs: list[Any]) -> list[Any]:
        """Return the lean repair toolset; fail open if nothing matches."""
        if not self.active or not self.lean_tools:
            return tool_defs
        allowed = self.allowed_tool_names()
        selected = [tool for tool in tool_defs if getattr(tool, "name", None) in allowed]
        return selected or tool_defs

    @property
    def phase(self) -> str:
        if self.verified:
            return "verify"
        if self.edited:
            return "edit"
        if self.reproduced:
            return "reproduce"
        return "orient"

    def observe(self, batch: list[dict[str, Any]] | None) -> None:
        """Fold one completed tool batch into controller state.

        Artifact paging is tracked even when the repair controller is inactive:
        repeatedly re-reading the same retained result is wasteful on ordinary
        web/verification turns too.
        """
        self.turns += 1
        self.deliverables.current_turn = self.turns
        edited_this_turn = False
        for entry in batch or []:
            if not isinstance(entry, dict):
                continue
            self.deliverables.observe_entry(entry)
            tool = str(entry.get("tool") or "")
            self.tool_calls += 1
            if tool in {"artifact_read", "artifact_search"}:
                self.artifact_reads += 1
                args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
                handle = str(args.get("artifact_id") or "") or str(args.get("query") or "")
                if handle:
                    self._artifact_counts[handle] = self._artifact_counts.get(handle, 0) + 1

            is_edit = _is_edit(entry) and not _failed(entry)
            if is_edit:
                # Reads and tests may need retries after a mutation. Preserve
                # edit counts across mutations so cycling edits still surface.
                self._action_counts.clear()
                if tool == "terminal":
                    key = _action_fingerprint(entry)
                    count = self._terminal_edit_counts.get(key, 0) + 1
                    self._terminal_edit_counts[key] = count
                    if count == self.max_action_repeats:
                        self._repeated_edit_pending = True
                        self._repeated_terminal_edit = True
            # A listing budget bounds *consecutive* orientation, not the total
            # for a long task. Reading, searching, or changing something between
            # listings proves the agent is no longer orienting. Clear the stop
            # flag with the counter so a latched loop cannot outlive the burst.
            # Failed calls and listing commands that also look like reads
            # (e.g. `find . | head`) are not progress and must not reset the
            # orientation loop guard.
            if is_edit or (
                _is_read_or_search(entry) and not _failed(entry) and not _is_exploration(entry)
            ):
                self.exploration_calls = 0
                self.exploration_loop = False
            if tool in _RECALL_TOOLS:
                self.recall_calls += 1
                if self.recall_calls >= self.max_recall_calls:
                    self.recall_loop = True
            if _is_exploration(entry) and not is_edit:
                self.exploration_calls += 1
                if self.exploration_calls >= self.max_exploration_calls:
                    self.exploration_loop = True
            if tool not in _ACTION_REPEAT_EXEMPT and not is_edit:
                key = _action_fingerprint(entry)
                count = self._action_counts.get(key, 0) + 1
                self._action_counts[key] = count
                if count >= self.max_action_repeats:
                    self.repeated_action = True
                if tool == "terminal" and (probe := _SCRATCH_PROBE_RE.search(_command(entry))):
                    # Fresh scratch names and inputs hide repetition from the exact
                    # action fingerprint. Scope the probe by runner and workdir.
                    args = entry["args"]
                    probe_key = "scratch:" + json.dumps([args.get("workdir"), probe["runner"]])
                    probe_count = self._action_counts.get(probe_key, 0) + 1
                    self._action_counts[probe_key] = probe_count
                    if probe_count >= _SCRATCH_PROBE_REPEATS:
                        self.repeated_action = True

            # Churn = rewriting the same source file repeatedly without a new
            # verification passing. This is wasteful on ANY turn, not just
            # repair, so track it before the repair-only block below. The
            # per-path count resets when a verification newly passes (handled
            # where self.verified flips true).
            if (
                entry.get("tool") in {"write_file", "edit_file"}
                and not _failed(entry)
                and _is_source_edit(entry)
            ):
                path = _write_path(entry)
                if path:
                    churn_count = self._write_counts.get(path, 0) + 1
                    self._write_counts[path] = churn_count
                    if churn_count >= self.max_churn_writes:
                        self.churn = True
            # A passing verification on any turn clears the churn signal: the
            # edits converged, so later rewrites start a fresh count.
            if _is_verification(entry) and has_verification_evidence([entry]):
                self.churn = False
                self._write_counts.clear()
                self._terminal_edit_counts.clear()
                self._repeated_edit_pending = False
                self._repeated_terminal_edit = False

            if not self.active:
                continue
            if _is_edit(entry) and not _failed(entry):
                edited_this_turn = True
            if entry.get("tool") in {"write_file", "edit_file"}:
                if _failed(entry) or not _is_source_edit(entry):
                    # A rejected edit or a non-source scratch/probe is not
                    # progress; keep the forced-edit surface and re-nudge.
                    self._force_edit_nudged = False
                else:
                    self.source_edited = True
            if _is_verification(entry):
                self.reproduced = True
                if has_verification_evidence([entry]):
                    self.verified = True
            if entry.get("tool") == "terminal_job":
                self.job_polls += 1
            if (
                entry.get("tool") == "terminal"
                and "network access is disabled"
                in str(entry.get("result_preview") or "").casefold()
            ):
                self.network_attempts += 1
            if _failed(entry):
                digest = _fingerprint(entry)
                count = self._failure_counts.get(digest, 0) + 1
                self._failure_counts[digest] = count
                if count >= self.max_repeats:
                    self.repeated_failure = True

        entries = [entry for entry in batch or [] if isinstance(entry, dict)]
        if entries:
            observations_only = all(_is_observation_entry(entry) for entry in entries)
            if observations_only:
                self._obs_only_streak += 1
                if all(_observation_failed(entry) for entry in entries):
                    self._observation_failure_streak += 1
                    if self._observation_failure_streak >= 2:
                        self.observation_failure_loop = True
                else:
                    self._observation_failure_streak = 0
                if self._obs_only_streak >= 5:
                    self.observation_loop = True
            else:
                self._obs_only_streak = 0
                self._observation_failure_streak = 0
            if observations_only:
                signature = _observation_signature(entries[0])
                if signature == self._obs_signature:
                    self._obs_streak += len(entries)
                else:
                    self._obs_signature = signature
                    self._obs_streak = len(entries)
            else:
                self._obs_signature = ""
                self._obs_streak = 0
            if self._obs_streak >= 4:
                self.observation_loop = True
            if self._obs_streak >= 7:
                self._force_final_answer = True
            for entry in entries:
                if _is_web_block_entry(entry):
                    self._web_block_streak += 1
                else:
                    self._web_block_streak = 0
                if self._web_block_streak >= 2:
                    self.web_block_loop = True
                if self._web_block_streak >= 4:
                    self._force_final_answer = True
        if edited_this_turn:
            self.edited = True
            self.turns_without_edit = 0
        elif self.active:
            self.turns_without_edit += 1
        if self.active:
            if self.source_edited:
                self.turns_without_source_edit = 0
            else:
                self.turns_without_source_edit += 1

    def stop_reason(
        self,
        *,
        turns: int | None = None,
        tool_calls: int | None = None,
    ) -> str | None:
        """Enforce only explicit ``task_run_limits`` overrides.

        Ordinary turns never self-terminate on counts: there is no default
        turn/tool cap and unproductive patterns are reflection nudges. A
        delegated worker explicitly wrapped in ``task_run_limits`` (live
        desktop assignments) is bounded however, so a runaway GUI loop cannot
        spin forever after the caller's timeout.
        """
        if not self._bounded_override:
            return None
        used_turns = self.turns if turns is None else turns
        used_tools = self.tool_calls if tool_calls is None else tool_calls
        if self.max_turns > 0 and used_turns >= self.max_turns:
            return TASK_RUN_TURN_LIMIT_TEXT
        if self.max_tool_calls > 0 and used_tools >= self.max_tool_calls:
            return TASK_RUN_TOOL_LIMIT_TEXT
        return None

    def final_deliverable_check(self) -> str | None:
        """Catch a wrong/empty deliverable when the model tries to finish.

        The post-write nudge in :meth:`take_nudge` only fires after another
        turn. The common failure is writing to the wrong place and immediately
        answering, so the final-answer path gets the same bounded check. It
        requires an observed write: a read-only prompt that merely mentions an
        existing filename must not invent a deliverable.
        """
        if self._deliverable_nudged or not self.deliverables.active:
            return None
        if not self.deliverables.attempted:
            return None
        self.deliverables.recover_all()
        text = self.deliverables.nudge_text()
        if not text:
            return None
        self._deliverable_nudged = True
        return text

    def take_nudge(self) -> str | None:
        """Return one bounded process nudge, if a loop is becoming wasteful."""
        from machina.core.rsi_context import rsi_choice

        if (
            not self._deadline_nudged
            and self.deadline_epoch is not None
            and time.time() >= self.deadline_epoch - 300
        ):
            self._deadline_nudged = True
            return TASK_RUN_DEADLINE_NUDGE
        if (
            not self._build_nudged
            and self.build_epoch is not None
            and time.time() >= self.build_epoch
        ):
            self._build_nudged = True
            return TASK_RUN_BUILD_NUDGE
        loop_after = (rsi_choice.get() or {}).get("economy", {}).get("loop_after")
        if (
            loop_after is not None
            and self.turns >= loop_after
            and not self._learned_loop_nudged
            and (self.churn or self._repeated_terminal_edit)
        ):
            self._learned_loop_nudged = True
            self._repeated_edit_pending = False
            return (
                "This edit loop has exceeded the usual length of verified work in this "
                "workspace. Check the last known good result, isolate one failing case, "
                "and try a different approach before making further edits."
            )
        # One-time reflection checkpoint: at the soft turn threshold, prompt the
        # agent to judge progress-vs-looping. Not a stop — work continues.
        if (
            not self._checkpoint_nudged
            and self.checkpoint_turns > 0
            and self.turns >= self.checkpoint_turns
        ):
            self._checkpoint_nudged = True
            return TASK_RUN_CHECKPOINT_NUDGE
        if (
            not self._artifact_nudged
            and max(self._artifact_counts.values(), default=0) >= DEFAULT_ARTIFACT_NUDGE_READS
        ):
            self._artifact_nudged = True
            return TASK_RUN_ARTIFACT_NUDGE
        if self._repeated_edit_pending:
            self._repeated_edit_pending = False
            return TASK_RUN_REPEATED_EDIT_NUDGE
        # Reflection nudges for unproductive patterns. None of these stop the
        # turn; each fires once and asks the agent what is going on so it can
        # change approach while it keeps working.
        if not self._churn_nudged and self.churn:
            self._churn_nudged = True
            return TASK_RUN_CHURN_TEXT
        if not self._repeated_failure_nudged and self.repeated_failure:
            self._repeated_failure_nudged = True
            return TASK_RUN_REPEAT_TEXT
        if not self._repeated_action_nudged and self.repeated_action:
            self._repeated_action_nudged = True
            return TASK_RUN_REPEAT_ACTION_TEXT
        if not self._observation_loop_nudged and self.observation_loop:
            self._observation_loop_nudged = True
            return TASK_RUN_OBSERVATION_LOOP_TEXT
        if not self._observation_failure_nudged and self.observation_failure_loop:
            self._observation_failure_nudged = True
            return TASK_RUN_OBSERVATION_FAILURE_TEXT
        if not self._web_block_loop_nudged and self.web_block_loop:
            self._web_block_loop_nudged = True
            return TASK_RUN_WEB_BLOCK_TEXT
        if not self._recall_loop_nudged and self.recall_loop:
            self._recall_loop_nudged = True
            return TASK_RUN_RECALL_LIMIT_TEXT
        if not self._exploration_loop_nudged and self.exploration_loop:
            self._exploration_loop_nudged = True
            return TASK_RUN_EXPLORATION_LIMIT_TEXT
        # One bounded deliverable nudge: when the prompt named exact output
        # files and a completion-adjacent moment arrives (the model has
        # moved past its last matching write, verified, or taken the final
        # answer step), verify them on disk first — recovering unambiguous
        # chunked-write clobbers — then nudge once about anything unmet.
        # Inert when nothing was extracted (ordinary chat/research turns).
        if not self._deliverable_nudged and self.deliverables.active:
            moved_past_write = self.deliverables.attempted and (
                self.turns > self.deliverables.last_write_turn
            )
            if self.final_answer_taken or self.verified or moved_past_write:
                self._deliverable_nudged = True
                self.deliverables.recover_all()
                deliverable_text = self.deliverables.nudge_text()
                if deliverable_text:
                    return deliverable_text
        if not self.active:
            if not self._wrap_up_nudged and self.near_limit:
                self._wrap_up_nudged = True
                return TASK_RUN_WRAP_UP_NUDGE
            return None
        if not self._job_nudged and self.job_polls >= DEFAULT_JOB_NUDGE_POLLS:
            self._job_nudged = True
            return TASK_RUN_JOB_NUDGE
        if not self._network_nudged and self.network_attempts:
            self._network_nudged = True
            return TASK_RUN_NETWORK_NUDGE
        if not self._force_edit_nudged and self.force_edit:
            self._force_edit_nudged = True
            return _force_edit_text()
        if not self._finalize_nudged and self.edited and self.verified:
            self._finalize_nudged = True
            return TASK_RUN_FINALIZE_NUDGE
        if not self._wrap_up_nudged and self.near_limit:
            self._wrap_up_nudged = True
            return TASK_RUN_WRAP_UP_NUDGE
        if self._edit_nudged:
            return None
        if self.edited or self.turns_without_edit < self.edit_nudge_turns:
            return None
        self._edit_nudged = True
        return TASK_RUN_EDIT_NUDGE

    def summary(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "phase": self.phase,
            "turns": self.turns,
            "tool_calls": self.tool_calls,
            "edited": self.edited,
            "reproduced": self.reproduced,
            "verified": self.verified,
            "source_edited": self.source_edited,
            "force_edit": self.force_edit,
            "turns_without_edit": self.turns_without_edit,
            "turns_without_source_edit": self.turns_without_source_edit,
            "repeated_failure": self.repeated_failure,
            "repeated_action": self.repeated_action,
            "churn": self.churn,
            "recall_calls": self.recall_calls,
            "recall_loop": self.recall_loop,
            "repo_wide_exploration": self.repo_wide_exploration,
            "exploration_calls": self.exploration_calls,
            "exploration_loop": self.exploration_loop,
            "artifact_reads": self.artifact_reads,
            "job_polls": self.job_polls,
            "network_attempts": self.network_attempts,
            "near_limit": self.near_limit,
            "wrap_up_nudged": self._wrap_up_nudged,
            "final_answer_taken": self.final_answer_taken,
            "deadline_epoch": self.deadline_epoch,
            "deadline_nudged": self._deadline_nudged,
            "build_epoch": self.build_epoch,
            "build_nudged": self._build_nudged,
            "deliverables": self.deliverables.summary()["deliverables"],
        }


class ExplorationPolicy:
    """Deterministic, bounded policy for explicit whole-repository exploration.

    Active only when the prompt explicitly asks to learn/explore the entire
    repository and the prompt is not a repair task. Repair turns keep their
    own lean controller; ordinary implementation and question turns are never
    touched. While active this policy:

    - preloads ``delegate`` and ``delegate_status`` for the first model step;
    - injects one short directive to fan out read-only explorers;
    - bounds consecutive manual directory listings (default 25);
    - nudges once at the cap, then stops a listing loop so the turn ends in a
      holistic report instead of an unbounded orientation walk.
    """

    def __init__(
        self,
        user_message: str,
        *,
        max_listing_calls: int = DEFAULT_MAX_EXPLORATION_LISTINGS,
    ) -> None:
        intent = assignment_text(user_message)
        self.active = _wants_repo_wide_exploration(intent) and not is_repair_task(intent)
        self.max_listing_calls = max(1, max_listing_calls)
        self.listing_calls = 0
        self.delegated = False
        self.tools_primed = False
        self.directive_injected = False
        self.final_directive_injected = False
        self.exhausted = False
        self.answer_steps = 0
        self._listing_nudged = False

    @property
    def force_answer(self) -> bool:
        """Whether the next model step must be tool-free and produce a report."""
        return self.active and self.exhausted

    @property
    def preload_tools(self) -> tuple[str, ...]:
        """Delegation schemas the first exploration step must advertise."""
        return ("delegate", "delegate_status") if self.active else ()

    def prime_tools(self, available: set[str]) -> tuple[list[str], list[str]]:
        """Load delegation schemas before the first model step, once."""
        if not self.active or self.tools_primed:
            return [], []
        self.tools_primed = True
        from machina.core.tool_projection import mark_tools_loaded

        return mark_tools_loaded(list(self.preload_tools), available)

    def inject_directive(
        self,
        messages: list[dict[str, Any]],
        *,
        delegate_visible: bool = True,
    ) -> bool:
        """Append the one exploration directive to the turn's system context."""
        if not self.active or self.directive_injected:
            return False
        text = (
            EXPLORATION_DELEGATION_DIRECTIVE if delegate_visible else EXPLORATION_FALLBACK_DIRECTIVE
        )
        _append_system_context(messages, text)
        self.directive_injected = True
        return True

    def inject_final_directive(self, messages: list[dict[str, Any]]) -> bool:
        """Append the one tool-free report directive after the listing cap."""
        if not self.active or self.final_directive_injected:
            return False
        _append_system_context(messages, EXPLORATION_FINAL_DIRECTIVE)
        self.final_directive_injected = True
        return True

    def note_answer_step(self) -> int:
        """Count one forced tool-free report step."""
        self.answer_steps += 1
        return self.answer_steps

    def observe(self, batch: list[dict[str, Any]] | None) -> None:
        """Fold one tool batch into the consecutive listing budget."""
        if not self.active:
            return
        for entry in batch or []:
            if not isinstance(entry, dict):
                continue
            tool = str(entry.get("tool") or "")
            # Exploration first: listing commands piped through head/grep also
            # match the read/search heuristic and must still count as listings.
            # Failed listing attempts count too so repeated failures trip the
            # loop guard instead of looping forever unnoticed.
            if _is_exploration(entry):
                self.listing_calls += 1
                if self._listing_nudged and self.listing_calls > self.max_listing_calls:
                    self.exhausted = True
                continue
            if _failed(entry):
                continue
            if tool in {"delegate", "delegate_status", "list_agents"}:
                self.delegated = True
                self._reset_listing_burst()
                continue
            if _is_read_or_search(entry):
                self._reset_listing_burst()

    def _reset_listing_burst(self) -> None:
        # Once the report step has started, only the bounded terminal path may
        # end the turn; later tool activity must not re-enable exploration.
        if self.exhausted or self.answer_steps > 0:
            return
        self.listing_calls = 0
        self.exhausted = False
        self.answer_steps = 0
        self._listing_nudged = False

    def take_nudge(self) -> str | None:
        """Return the one deterministic listing-cap nudge."""
        if not self.active or self._listing_nudged or self.listing_calls < self.max_listing_calls:
            return None
        self._listing_nudged = True
        return EXPLORATION_LISTING_NUDGE

    def stop_reason(self) -> str | None:
        """Terminal reason when the forced tool-free report step still calls tools."""
        if self.active and self.exhausted and self.answer_steps >= 1:
            return EXPLORATION_FINAL_TEXT
        return None

    def summary(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "delegated": self.delegated,
            "listing_calls": self.listing_calls,
            "max_listing_calls": self.max_listing_calls,
            "exhausted": self.exhausted,
            "force_answer": self.force_answer,
            "answer_steps": self.answer_steps,
            "directive_injected": self.directive_injected,
            "final_directive_injected": self.final_directive_injected,
            "tools_primed": self.tools_primed,
        }
