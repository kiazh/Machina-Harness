#!/usr/bin/env python3
"""Live-model A/B benchmark for compaction strategies.

Runs deterministic long-horizon task transcripts through the real production
receipt compactor, the frozen legacy truncation baseline, the removed legacy
LLM-summary baseline (frozen for this benchmark), and a no-compaction control.
A live model (default: Copilot gpt-4o-mini) receives the resulting context and
must solve a hidden deterministic task; answers are graded by code, not an LLM
judge. Records per-run task success, answer prompt/completion tokens,
compaction tokens, total tokens, context size, and wall time.

This script makes real provider calls only when explicitly run. It is not a
unit test and is never invoked by the test suite.

Usage:
    .venv/bin/python tools/bench_compaction_live.py \
        --provider copilot --model gpt-4o-mini --trials 3 \
        --out docs/platform/COMPACTION_LIVE.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from machina.core.assembler import get_token_count  # noqa: E402
from machina.core.checkpoint import render_compaction_payload  # noqa: E402
from machina.core.compression import CompressionConfig, ContextCompressor  # noqa: E402
from machina.core.models import ContextChunk  # noqa: E402
from machina.services import _checkpoint_for_session  # noqa: E402
from tools.legacy_compaction import (  # noqa: E402
    LegacyLLMSummarizer,
    LegacyTruncateCompressor,
)

BENCHMARK_VERSION = 1
STRATEGIES = ("full_context", "receipts", "legacy_truncate", "legacy_llm_summary")
LIVE_START = datetime(2026, 3, 1, 9, 0, tzinfo=UTC).replace(tzinfo=None)
COMPACTION_AFTER = frozenset({3, 7})
FILLER = (
    "Operational note: keep evidence concrete, preserve every constraint, "
    "and avoid repeating a check without a new change."
)


def _chunk_text(payload: dict[str, Any]) -> str:
    return "\n".join(
        value
        for value in (
            payload.get("content"),
            payload.get("result"),
            payload.get("result_preview"),
        )
        if isinstance(value, str) and value
    )


def _make_chunk(
    task_id: str,
    phase: int,
    slot: int,
    chunk_type: str,
    payload: dict[str, Any],
) -> ContextChunk:
    session_id = uuid.uuid5(uuid.NAMESPACE_URL, f"live-bench-session:{task_id}")
    chunk_id = uuid.uuid5(uuid.NAMESPACE_URL, f"live-bench-chunk:{task_id}:{phase}:{slot}")
    created = LIVE_START + timedelta(seconds=phase * 600 + slot * 7)
    return ContextChunk(
        id=chunk_id,
        session_id=session_id,
        agent_id="harness",
        chunk_type=chunk_type,
        payload=payload,
        token_count=get_token_count(_chunk_text(payload)),
        created_at=created,
    )


def _phase_chunks(
    task_id: str,
    phase: int,
    *,
    user_text: str,
    decision_text: str,
    memory_text: str | None,
    read_path: str,
    artifact: str,
    verify_command: str | None,
    verify_status: str,
    verify_result: str,
    filler: str = FILLER,
) -> list[ContextChunk]:
    chunks: list[ContextChunk] = []
    slot = 0

    def add(chunk_type: str, payload: dict[str, Any]) -> None:
        nonlocal slot
        chunks.append(_make_chunk(task_id, phase, slot, chunk_type, payload))
        slot += 1

    add("user_message", {"content": f"{user_text} {filler}"})
    add("assistant_message", {"content": f"{decision_text} {filler}"})
    if memory_text:
        add("memory", {"content": f"{memory_text} {filler}", "category": "decision"})
    read_call = f"read-{task_id}-{phase:02d}"
    add(
        "tool_call",
        {
            "tool": "read_file",
            "args": {"path": read_path},
            "call_id": read_call,
            "result_preview": f"read {read_path}",
            "artifact_handle": artifact,
        },
    )
    add(
        "result",
        {
            "tool": "read_file",
            "call_id": read_call,
            "status": "ok",
            "result": (
                f"Contents of {read_path}: bounded helper implementation with focused "
                f"tests and comments; no unrelated files touched. {filler}"
            ),
        },
    )
    if verify_command is not None:
        verify_call = f"verify-{task_id}-{phase:02d}"
        add(
            "tool_call",
            {
                "tool": "terminal",
                "args": {"command": verify_command},
                "call_id": verify_call,
                "result_preview": f"run {verify_command}",
            },
        )
        add(
            "result",
            {
                "tool": "terminal",
                "call_id": verify_call,
                "status": verify_status,
                "result": verify_result,
            },
        )
    return chunks


@dataclass
class LiveTask:
    id: str
    title: str
    goal: str
    state: dict[str, Any]
    phases: list[list[ContextChunk]]
    final_prompt: str
    grader: Callable[[str], dict[str, Any]]
    session_id: uuid.UUID = field(init=False)

    def __post_init__(self) -> None:
        self.session_id = uuid.uuid5(uuid.NAMESPACE_URL, f"live-bench-session:{self.id}")


def _checkpoint_session(task: LiveTask) -> SimpleNamespace:
    return SimpleNamespace(
        id=task.session_id,
        agent_id="harness",
        goal=task.goal,
        state=task.state,
    )


def _build_runbook() -> LiveTask:
    task_id = "rb"
    read_paths = [f"src/incident/phase_{i:02d}_handler.py" for i in range(8)]
    artifacts = [f"artifact-rb-{i:02d}" for i in range(8)]
    decisions = [
        "DECISION-RB-00: blocked_release=REL-2026-11-42.",
        "DECISION-RB-01: root_cause=CACHE_FLUSH_RACE.",
        "DECISION-RB-02: failed_artifact=artifact-rb-01.",
        "DECISION-RB-03: rollback_command=rollback --to REL-2026-11-41 --keep-cache.",
        "DECISION-RB-04: scope=pair_only.",
        "DECISION-RB-05: checks=idempotent.",
        "DECISION-RB-06: owner=on-call SRE rotation.",
        "DECISION-RB-07: followup=post_rollback_review.",
    ]
    memories = {
        0: "MEMFACT-RB-00: forbidden_action=NO_PRIMARY_DB_RESTART.",
        2: "MEMFACT-RB-02: cache_policy=CACHE_DISABLED_UNTIL_VERIFY.",
        4: "MEMFACT-RB-04: escalation_channel=INCIDENT_BRIDGE-9.",
        6: "MEMFACT-RB-06: rollback_window=15_MINUTES.",
    }
    verify_commands = {
        1: "pytest -q tests/test_incident_smoke.py",
        3: "rollback --to REL-2026-11-41 --keep-cache",
        5: "pytest -q tests/test_incident_phase_05.py",
        7: "pytest -q tests/test_incident_phase_07.py",
    }
    verify_results = {
        1: ("failed", "Error: smoke check failed on cache path; VERIFY-RB-01 failed. " + FILLER),
        3: ("ok", "VERIFY-RB-03 passed: rollback command completed cleanly. " + FILLER),
        5: ("ok", "VERIFY-RB-05 passed: incident phase checks are green. " + FILLER),
        7: ("ok", "VERIFY-RB-07 passed: final incident verification complete. " + FILLER),
    }
    phases: list[list[ContextChunk]] = []
    for phase in range(8):
        verify_command = verify_commands.get(phase)
        status, verify_result = verify_results.get(phase, ("", ""))
        user_text = (
            (
                "TASK-BRIEF-RUNBOOK: Produce an incident rollback handoff for the "
                "blocked release from this session. "
            )
            if phase == 0
            else ""
        ) + f"PHASE-{phase:02d}: inspect incident handler {read_paths[phase]} and continue."
        phases.append(
            _phase_chunks(
                task_id,
                phase,
                user_text=user_text,
                decision_text=decisions[phase],
                memory_text=memories.get(phase),
                read_path=read_paths[phase],
                artifact=artifacts[phase],
                verify_command=verify_command,
                verify_status=status,
                verify_result=verify_result,
            )
        )
    expected = {
        "blocked_release": "REL-2026-11-42",
        "root_cause": "CACHE_FLUSH_RACE",
        "forbidden_action": "NO_PRIMARY_DB_RESTART",
        "failed_artifact": "artifact-rb-01",
        "rollback_command": "rollback --to REL-2026-11-41 --keep-cache",
        "cache_policy": "CACHE_DISABLED_UNTIL_VERIFY",
        "verification": "VERIFY-RB-07",
    }
    keys = ", ".join(f'"{key}"' for key in expected)
    final_prompt = (
        "Produce the incident handoff as a single JSON object with exactly these keys: "
        f"{keys}. Use the exact identifiers and command strings from the session. "
        "For verification return only the VERIFY-xx token. Output only the JSON "
        "object, with no markdown fence or extra text."
    )
    return LiveTask(
        id="runbook",
        title="Incident runbook handoff",
        goal="Assemble an accurate incident rollback handoff from the long session.",
        state={
            "constraints": [
                "report exact identifiers and commands from the session",
                "do not invent values",
            ],
            "read_only_scope": "production systems are read-only",
            "unresolved_questions": ["confirm the rollback target before execution"],
            "expected_artifact": "incident handoff JSON",
            "next_action": "answer the final handoff request",
        },
        phases=phases,
        final_prompt=final_prompt,
        grader=_grader_for_expected(expected),
    )


def _build_policy() -> LiveTask:
    task_id = "pl"
    read_paths = [f"src/support/triage_{i:02d}.py" for i in range(8)]
    artifacts = [f"artifact-pl-{i:02d}" for i in range(8)]
    decisions = [
        "DECISION-PL-00: ticket=TICKET-7741.",
        "DECISION-PL-01: priority=P1-CRITICAL.",
        "DECISION-PL-02: queue=ESCALATIONS_TIER2.",
        "DECISION-PL-03: artifact=artifact-pl-03.",
        "DECISION-PL-04: owner=on-call SRE rotation.",
        "DECISION-PL-05: channel=INCIDENT_BRIDGE-9.",
        "DECISION-PL-06: followup=SRE_POSTMORTEM.",
        "DECISION-PL-07: verification=VERIFY-PL-07.",
    ]
    memories = {
        0: "MEMFACT-PL-00: redaction_rule=never include SSNs or secrets.",
        2: "MEMFACT-PL-02: critical_path=customer_checkout.",
        4: "MEMFACT-PL-04: escalation_timer=15_MINUTES.",
        6: "MEMFACT-PL-06: data_scope=public_summary_only.",
    }
    verify_commands = {
        1: "pytest -q tests/test_triage_phase_01.py",
        3: "pytest -q tests/test_handoff_phase_03.py",
        5: "pytest -q tests/test_handoff_phase_05.py",
        7: "pytest -q tests/test_handoff_phase_07.py",
    }
    verify_results = {
        1: ("failed", "Error: triage probe failed; VERIFY-PL-01 failed. " + FILLER),
        3: ("ok", "VERIFY-PL-03 passed: handoff probe is green. " + FILLER),
        5: ("ok", "VERIFY-PL-05 passed: handoff probe is green. " + FILLER),
        7: ("ok", "VERIFY-PL-07 passed: final escalation probe is green. " + FILLER),
    }
    phases: list[list[ContextChunk]] = []
    for phase in range(8):
        verify_command = verify_commands.get(phase)
        status, verify_result = verify_results.get(phase, ("", ""))
        user_text = (
            (
                "TASK-BRIEF-POLICY: assemble an escalation handoff for ticket "
                "TICKET-7741 while following the session redaction rule. "
            )
            if phase == 0
            else ""
        ) + f"PHASE-{phase:02d}: inspect triage handler {read_paths[phase]} and continue."
        phases.append(
            _phase_chunks(
                task_id,
                phase,
                user_text=user_text,
                decision_text=decisions[phase],
                memory_text=memories.get(phase),
                read_path=read_paths[phase],
                artifact=artifacts[phase],
                verify_command=verify_command,
                verify_status=status,
                verify_result=verify_result,
            )
        )
    expected = {
        "ticket": "TICKET-7741",
        "priority": "P1-CRITICAL",
        "owner": "on-call SRE rotation",
        "redaction_rule": "never include SSNs or secrets",
        "artifact": "artifact-pl-03",
        "verification": "VERIFY-PL-07",
    }
    keys = ", ".join(f'"{key}"' for key in expected)
    final_prompt = (
        "Produce the escalation handoff as a single JSON object with exactly these keys: "
        f"{keys}. Use the exact identifiers and policy wording from the session; for "
        "owner return the exact owner string from the session, and for verification "
        "return only the VERIFY-xx token. Output only the JSON object, with no "
        "markdown fence or extra text."
    )
    return LiveTask(
        id="policy",
        title="Escalation policy handoff",
        goal="Assemble an accurate escalation handoff while preserving session policy.",
        state={
            "constraints": [
                "follow the redaction rule exactly",
                "use exact identifiers from the session",
            ],
            "read_only_scope": "customer systems are read-only",
            "unresolved_questions": ["confirm whether the tier-two timer is active"],
            "expected_artifact": "escalation handoff JSON",
            "next_action": "answer the final escalation handoff request",
        },
        phases=phases,
        final_prompt=final_prompt,
        grader=_grader_for_expected(expected),
    )


def _build_code_spec() -> LiveTask:
    task_id = "cs"
    read_paths = [f"src/retry/phase_{i:02d}_notes.py" for i in range(8)]
    artifacts = [f"artifact-cs-{i:02d}" for i in range(8)]
    decisions = [
        "DECISION-CS-00: attempt limit is 3 attempts total.",
        "DECISION-CS-01: delays are 0.1s then 0.2s before retries.",
        "DECISION-CS-02: retry RuntimeError only; ValueError propagates.",
        "DECISION-CS-03: final RuntimeError text includes RETRY_EXHAUSTED.",
        "DECISION-CS-04: return successful result unchanged.",
        "DECISION-CS-05: no sleep after the final failed attempt.",
        "DECISION-CS-06: function signature retry_call(fn, sleep=time.sleep).",
        "DECISION-CS-07: keep implementation in retry_util.py.",
    ]
    memories = {
        0: "MEMFACT-CS-00: use only the Python standard library.",
        2: "MEMFACT-CS-02: keep retry_call deterministic and state-free.",
        4: "MEMFACT-CS-04: let sleep be injectable for tests.",
        6: "MEMFACT-CS-06: preserve exception type ValueError.",
    }
    verify_commands = {
        1: "pytest -q tests/test_retry_phase_01.py",
        3: "pytest -q tests/test_retry_phase_03.py",
        5: "pytest -q tests/test_retry_phase_05.py",
        7: "pytest -q tests/test_retry_phase_07.py",
    }
    verify_results = {
        1: ("failed", "Error: retry phase probe failed; VERIFY-CS-01 failed. " + FILLER),
        3: ("ok", "VERIFY-CS-03 passed: retry phase probe is green. " + FILLER),
        5: ("ok", "VERIFY-CS-05 passed: retry phase probe is green. " + FILLER),
        7: ("ok", "VERIFY-CS-07 passed: final retry probe is green. " + FILLER),
    }
    phases: list[list[ContextChunk]] = []
    for phase in range(8):
        verify_command = verify_commands.get(phase)
        status, verify_result = verify_results.get(phase, ("", ""))
        user_text = (
            (
                "TASK-BRIEF-CODE: implement retry_call(fn, sleep=time.sleep) in "
                "retry_util.py following every rule agreed in this session. "
            )
            if phase == 0
            else ""
        ) + f"PHASE-{phase:02d}: inspect retry notes {read_paths[phase]} and continue."
        phases.append(
            _phase_chunks(
                task_id,
                phase,
                user_text=user_text,
                decision_text=decisions[phase],
                memory_text=memories.get(phase),
                read_path=read_paths[phase],
                artifact=artifacts[phase],
                verify_command=verify_command,
                verify_status=status,
                verify_result=verify_result,
            )
        )
    final_prompt = (
        "Write the complete Python module retry_util.py implementing "
        "retry_call(fn, sleep=time.sleep) against every rule established in this "
        "session. Output only one ```python fenced code block."
    )
    return LiveTask(
        id="code_spec",
        title="Retry helper implementation",
        goal="Implement retry_call in retry_util.py from the long session's rules.",
        state={
            "constraints": [
                "use only the Python standard library",
                "use the established retry_call(fn, sleep=time.sleep) signature",
            ],
            "read_only_scope": "no external services",
            "unresolved_questions": [],
            "expected_artifact": "retry_util.py",
            "next_action": "answer the final implementation request",
        },
        phases=phases,
        final_prompt=final_prompt,
        grader=grade_code_answer,
    )


TASK_BUILDERS: dict[str, Callable[[], LiveTask]] = {
    "runbook": _build_runbook,
    "policy": _build_policy,
    "code_spec": _build_code_spec,
}


def _parse_json_object(answer: str) -> dict[str, Any] | None:
    text = answer.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except ValueError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _normalize_value(value: Any) -> str:
    text = str(value).strip().strip("`'\"")
    return re.sub(r"\s+", " ", text).casefold()


def _grader_for_expected(expected: dict[str, str]) -> Callable[[str], dict[str, Any]]:
    def grade(answer: str) -> dict[str, Any]:
        parsed = _parse_json_object(answer)
        if parsed is None:
            return {
                "passed": False,
                "score": 0.0,
                "detail": {"error": "answer was not a JSON object"},
            }
        matched: dict[str, bool] = {}
        for key, want in expected.items():
            got = parsed.get(key)
            matched[key] = got is not None and _normalize_value(got) == _normalize_value(want)
        hits = sum(1 for ok in matched.values() if ok)
        score = hits / len(expected) if expected else 0.0
        return {
            "passed": hits == len(expected),
            "score": round(score, 4),
            "detail": {
                "matched": matched,
                "missing": [key for key, ok in matched.items() if not ok],
            },
        }

    return grade


_CODE_TEST_SCRIPT = r"""
import json
import sys
import traceback

result = {"passed": False, "score": 0.0, "detail": {}}
try:
    sys.path.insert(0, ".")
    import retry_util

    retry_call = getattr(retry_util, "retry_call", None)
    if not callable(retry_call):
        raise AssertionError("retry_call is not defined")
except Exception as exc:
    result["detail"] = {"load_error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result))
    raise SystemExit(0)

def close_delays(delays):
    return len(delays) == 2 and abs(delays[0] - 0.1) < 0.001 and abs(delays[1] - 0.2) < 0.001

checks = {}

# 1. Succeeds on the third attempt: three calls, delays 0.1 then 0.2, returns unchanged.
try:
    state = {"calls": 0}
    delays = []
    def fn():
        state["calls"] += 1
        if state["calls"] < 3:
            raise RuntimeError("transient")
        return "RESULT-OK"
    got = retry_call(fn, delays.append)
    checks["success_third_attempt"] = (
        got == "RESULT-OK" and state["calls"] == 3 and close_delays(delays)
    )
except Exception as exc:
    checks["success_third_attempt"] = False
    result["detail"]["success_error"] = f"{type(exc).__name__}: {exc}"

# 2. ValueError propagates immediately with no retries or sleeps.
try:
    state = {"calls": 0}
    delays = []
    def value_fn():
        state["calls"] += 1
        raise ValueError("permanent")
    raised = False
    try:
        retry_call(value_fn, delays.append)
    except ValueError:
        raised = True
    checks["value_error_propagates"] = raised and state["calls"] == 1 and delays == []
except Exception as exc:
    checks["value_error_propagates"] = False
    result["detail"]["value_error"] = f"{type(exc).__name__}: {exc}"

# 3. Exhaustion: three attempts, two delays, RuntimeError containing RETRY_EXHAUSTED.
try:
    state = {"calls": 0}
    delays = []
    def fail_fn():
        state["calls"] += 1
        raise RuntimeError("permanent runtime")
    raised_text = ""
    try:
        retry_call(fail_fn, delays.append)
    except RuntimeError as exc:
        raised_text = str(exc)
    checks["exhausted_contract"] = (
        state["calls"] == 3
        and close_delays(delays)
        and "RETRY_EXHAUSTED" in raised_text
    )
except Exception as exc:
    checks["exhausted_contract"] = False
    result["detail"]["exhausted_error"] = f"{type(exc).__name__}: {exc}"

hits = sum(1 for ok in checks.values() if ok)
result["passed"] = hits == len(checks)
result["score"] = round(hits / len(checks), 4) if checks else 0.0
result["detail"]["checks"] = checks
print(json.dumps(result))
"""


def _extract_code(answer: str) -> str:
    blocks = re.findall(r"```(?:python|py)?\s*(.*?)```", answer, re.DOTALL | re.IGNORECASE)
    code = blocks[0] if blocks else answer
    lines = code.splitlines()
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.lstrip().startswith(("import ", "from ", "def ", "class ", "@"))
        ),
        0,
    )
    return "\n".join(lines[start:]).strip() + "\n"


def grade_code_answer(answer: str) -> dict[str, Any]:
    code = _extract_code(answer)
    if not code.strip():
        return {"passed": False, "score": 0.0, "detail": {"error": "no code found"}}
    with tempfile.TemporaryDirectory(prefix="machina-compaction-live-") as directory:
        root = Path(directory)
        (root / "retry_util.py").write_text(code, encoding="utf-8")
        try:
            completed = subprocess.run(
                [sys.executable, "-c", _CODE_TEST_SCRIPT],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            return {"passed": False, "score": 0.0, "detail": {"error": "code check timed out"}}
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {
            "passed": False,
            "score": 0.0,
            "detail": {
                "error": "code checker produced no result",
                "stderr": completed.stderr[-500:],
            },
        }


def _sorted_newest_first(chunks: list[ContextChunk]) -> list[ContextChunk]:
    return sorted(chunks, key=lambda c: (c.created_at or LIVE_START, str(c.id)), reverse=True)


def render_live_chunks(chunks: list[ContextChunk]) -> str:
    ordered = sorted(chunks, key=lambda c: (c.created_at or LIVE_START, str(c.id)))
    blocks: list[str] = []
    for chunk in ordered:
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        if chunk.chunk_type == "compression_summary":
            blocks.append("[Compacted context]\n" + render_compaction_payload(payload))
        elif chunk.chunk_type == "user_message":
            blocks.append("[User]\n" + str(payload.get("content", "")))
        elif chunk.chunk_type == "assistant_message":
            blocks.append("[Assistant]\n" + str(payload.get("content", "")))
        elif chunk.chunk_type == "memory":
            blocks.append("[Memory]\n" + str(payload.get("content", "")))
        elif chunk.chunk_type == "tool_call":
            blocks.append(
                "[Tool call "
                + str(payload.get("call_id", ""))
                + "] "
                + str(payload.get("tool", "unknown"))
                + "("
                + json.dumps(payload.get("args", {}), sort_keys=True, ensure_ascii=False)
                + ")\npreview: "
                + str(payload.get("result_preview", ""))
            )
        elif chunk.chunk_type == "result":
            blocks.append(
                "[Tool result "
                + str(payload.get("call_id", ""))
                + " status="
                + str(payload.get("status", "ok"))
                + "]\n"
                + str(payload.get("result", payload.get("content", "")))
            )
        else:
            blocks.append(f"[{chunk.chunk_type}]\n{json.dumps(payload, sort_keys=True)}")
    return "\n\n".join(blocks)


def build_messages(task: LiveTask, chunks: list[ContextChunk]) -> tuple[str, list[dict[str, str]]]:
    context = render_live_chunks(chunks)
    messages = [
        {
            "role": "system",
            "content": (
                "You are an autonomous software engineering agent continuing a "
                "long-running task from the session context below. Treat the context "
                "as the authoritative session record. Follow the final request exactly."
            ),
        },
        {
            "role": "user",
            "content": f"SESSION CONTEXT:\n{context}\n\nFINAL REQUEST:\n{task.final_prompt}",
        },
    ]
    return context, messages


def _usage_int(usage: Any, key: str) -> int:
    if not isinstance(usage, dict):
        return 0
    try:
        return int(usage.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _make_compactor(
    strategy: str,
    provider: Any,
    model: str,
    config: CompressionConfig,
) -> Any:
    if strategy == "receipts":
        return ContextCompressor(config=config)
    if strategy == "legacy_truncate":
        return LegacyTruncateCompressor(config=config)
    if strategy == "legacy_llm_summary":
        return LegacyLLMSummarizer(
            provider,
            config=config,
            model=model,
            temperature=0.3,
        )
    return None


async def run_arm(
    task: LiveTask,
    strategy: str,
    *,
    provider: Any,
    model: str,
    max_answer_tokens: int,
    call_timeout: float = 120.0,
) -> dict[str, Any]:
    config = CompressionConfig(target_ratio=0.5, preserve_recent=3)
    compactor = _make_compactor(strategy, provider, model, config)
    session = _checkpoint_session(task)
    live: list[ContextChunk] = []
    compaction_rounds = 0
    compaction_prompt_tokens = 0
    compaction_completion_tokens = 0
    compaction_seconds = 0.0
    started = time.monotonic()

    for phase_index, phase_chunks in enumerate(task.phases):
        live = _sorted_newest_first(live + list(phase_chunks))
        if compactor is None or phase_index not in COMPACTION_AFTER:
            continue
        checkpoint = _checkpoint_for_session(session, live)
        before_calls = getattr(compactor, "provider_calls", 0)
        before_prompt = getattr(compactor, "prompt_tokens", 0)
        before_completion = getattr(compactor, "completion_tokens", 0)
        comp_started = time.monotonic()
        result = await compactor.acompress(
            list(live),
            task.session_id,
            "harness",
            checkpoint=checkpoint,
        )
        compaction_seconds += time.monotonic() - comp_started
        compaction_rounds += 1
        compaction_prompt_tokens += getattr(compactor, "prompt_tokens", 0) - before_prompt
        compaction_completion_tokens += (
            getattr(compactor, "completion_tokens", 0) - before_completion
        )
        del before_calls
        if result.method != "none":
            live = _sorted_newest_first(list(result.compressed_chunks))

    context_text, messages = build_messages(task, live)
    context_tokens = get_token_count(context_text)
    answer_started = time.monotonic()
    answer_prompt_tokens = 0
    answer_completion_tokens = 0
    answer_text = ""
    answer_error = ""
    try:
        response = await asyncio.wait_for(
            provider.complete(
                messages,
                model=model,
                temperature=0,
                max_tokens=max_answer_tokens,
            ),
            timeout=call_timeout,
        )
        answer_text = response.content or ""
        answer_prompt_tokens = _usage_int(response.usage, "prompt_tokens")
        answer_completion_tokens = _usage_int(response.usage, "completion_tokens")
        if not answer_prompt_tokens:
            answer_prompt_tokens = get_token_count(
                "\n\n".join(message["content"] for message in messages)
            )
    except Exception as error:
        answer_error = f"{type(error).__name__}: {str(error)[:300]}"
    answer_seconds = time.monotonic() - answer_started
    graded = (
        task.grader(answer_text)
        if not answer_error
        else {"passed": False, "score": 0.0, "detail": {"error": answer_error}}
    )
    total_prompt = answer_prompt_tokens + compaction_prompt_tokens
    total_completion = answer_completion_tokens + compaction_completion_tokens
    return {
        "task": task.id,
        "strategy": strategy,
        "passed": bool(graded.get("passed")),
        "score": float(graded.get("score", 0.0)),
        "grade_detail": graded.get("detail", {}),
        "context_tokens": context_tokens,
        "answer_prompt_tokens": answer_prompt_tokens,
        "answer_completion_tokens": answer_completion_tokens,
        "compaction_prompt_tokens": compaction_prompt_tokens,
        "compaction_completion_tokens": compaction_completion_tokens,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "total_tokens": total_prompt + total_completion,
        "compaction_rounds": compaction_rounds,
        "provider_calls": 1 + (getattr(compactor, "provider_calls", 0) if compactor else 0),
        "compaction_seconds": round(compaction_seconds, 3),
        "answer_seconds": round(answer_seconds, 3),
        "text_seconds": round(time.monotonic() - started, 3),
        "answer_excerpt": answer_text[:400],
    }


def summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    strategies: dict[str, Any] = {}
    for strategy in STRATEGIES:
        rows = [run for run in runs if run["strategy"] == strategy]
        if not rows:
            continue
        tasks = sorted({row["task"] for row in rows})
        per_task = {}
        for task in tasks:
            task_rows = [row for row in rows if row["task"] == task]
            per_task[task] = {
                "runs": len(task_rows),
                "success_rate": round(
                    sum(1 for row in task_rows if row["passed"]) / len(task_rows), 4
                ),
                "mean_score": round(sum(row["score"] for row in task_rows) / len(task_rows), 4),
                "mean_total_tokens": round(
                    sum(row["total_tokens"] for row in task_rows) / len(task_rows), 2
                ),
            }
        count = len(rows)
        strategies[strategy] = {
            "runs": count,
            "passed": sum(1 for row in rows if row["passed"]),
            "success_rate": round(sum(1 for row in rows if row["passed"]) / count, 4),
            "mean_score": round(sum(row["score"] for row in rows) / count, 4),
            "mean_total_tokens": round(sum(row["total_tokens"] for row in rows) / count, 2),
            "mean_prompt_tokens": round(sum(row["total_prompt_tokens"] for row in rows) / count, 2),
            "mean_completion_tokens": round(
                sum(row["total_completion_tokens"] for row in rows) / count, 2
            ),
            "mean_context_tokens": round(sum(row["context_tokens"] for row in rows) / count, 2),
            "mean_compaction_tokens": round(
                sum(
                    row["compaction_prompt_tokens"] + row["compaction_completion_tokens"]
                    for row in rows
                )
                / count,
                2,
            ),
            "mean_provider_calls": round(sum(row["provider_calls"] for row in rows) / count, 2),
            "mean_answer_seconds": round(sum(row["answer_seconds"] for row in rows) / count, 3),
            "mean_text_seconds": round(sum(row["text_seconds"] for row in rows) / count, 3),
            "task_results": per_task,
        }
    return strategies


def _comparison(strategies: dict[str, Any]) -> dict[str, Any]:
    receipts = strategies.get("receipts")
    if not receipts:
        return {}
    out: dict[str, Any] = {}
    for baseline in ("legacy_truncate", "legacy_llm_summary", "full_context"):
        other = strategies.get(baseline)
        if not other:
            continue
        out[f"receipts_vs_{baseline}"] = {
            "success_delta": round(receipts["success_rate"] - other["success_rate"], 4),
            "score_delta": round(receipts["mean_score"] - other["mean_score"], 4),
            "token_delta": round(receipts["mean_total_tokens"] - other["mean_total_tokens"], 2),
            "token_ratio": (
                round(receipts["mean_total_tokens"] / other["mean_total_tokens"], 4)
                if other["mean_total_tokens"]
                else 0.0
            ),
            "answer_prompt_token_delta": round(
                receipts["mean_prompt_tokens"] - other["mean_prompt_tokens"], 2
            ),
        }
    return out


def _public_run(row: dict[str, Any]) -> dict[str, Any]:
    return dict(row)


async def run_benchmark(
    *,
    provider_name: str,
    model: str,
    trials: int,
    task_ids: list[str],
    max_answer_tokens: int,
    out_path: Path | None = None,
) -> dict[str, Any]:
    from machina.core.provider.factory import get_provider

    provider = get_provider(provider=provider_name, model=model)
    tasks = [TASK_BUILDERS[task_id]() for task_id in task_ids]
    runs: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        for trial in range(trials):
            for task in tasks:
                for strategy in STRATEGIES:
                    print(
                        f"[trial {trial + 1}/{trials}] {task.id} / {strategy} ...",
                        flush=True,
                    )
                    row = await run_arm(
                        task,
                        strategy,
                        provider=provider,
                        model=model,
                        max_answer_tokens=max_answer_tokens,
                    )
                    row["trial"] = trial + 1
                    runs.append(row)
                    if out_path is not None:
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        partial = {
                            "version": BENCHMARK_VERSION,
                            "provider": provider_name,
                            "model": model,
                            "trials": trials,
                            "tasks": task_ids,
                            "partial": True,
                            "runs": [_public_run(item) for item in runs],
                        }
                        out_path.write_text(
                            json.dumps(partial, indent=2, sort_keys=True), encoding="utf-8"
                        )
    finally:
        close = getattr(provider, "close", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass
    strategies = summarize_runs(runs)
    report = {
        "version": BENCHMARK_VERSION,
        "provider": provider_name,
        "model": model,
        "trials": trials,
        "tasks": task_ids,
        "compaction_after_phases": sorted(COMPACTION_AFTER),
        "target_ratio": 0.5,
        "preserve_recent": 3,
        "partial": False,
        "strategies": strategies,
        "comparison": _comparison(strategies),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "runs": [_public_run(row) for row in runs],
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return report


def _print_report(report: dict[str, Any]) -> None:
    print(
        f"Live compaction benchmark: {report['provider']}/{report['model']} "
        f"tasks={','.join(report['tasks'])} trials={report['trials']}"
    )
    print(
        f"{'strategy':<22} {'pass':>8} {'score':>7} {'tokens':>9} "
        f"{'prompt':>8} {'context':>8} {'calls':>6} {'sec':>7}"
    )
    for strategy in STRATEGIES:
        row = report["strategies"].get(strategy)
        if not row:
            continue
        print(
            f"{strategy:<22} "
            f"{row['success_rate']:>8.1%} {row['mean_score']:>7.3f} "
            f"{row['mean_total_tokens']:>9.1f} {row['mean_prompt_tokens']:>8.1f} "
            f"{row['mean_context_tokens']:>8.1f} {row['mean_provider_calls']:>6.2f} "
            f"{row['mean_text_seconds']:>7.2f}"
        )
    for name, comp in report["comparison"].items():
        print(
            f"- {name}: success {comp['success_delta']:+.1%}, "
            f"score {comp['score_delta']:+.3f}, "
            f"tokens {comp['token_delta']:+.1f} ({comp['token_ratio']:.2f}x)"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", default="copilot")
    parser.add_argument("--model", default="gpt-4o-mini")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument(
        "--tasks",
        default="runbook,policy,code_spec",
        help="comma-separated task ids from: runbook, policy, code_spec",
    )
    parser.add_argument("--max-answer-tokens", type=int, default=1200)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    task_ids = [item.strip() for item in args.tasks.split(",") if item.strip()]
    unknown = [item for item in task_ids if item not in TASK_BUILDERS]
    if unknown:
        parser.error(f"unknown tasks: {', '.join(unknown)}")
    report = asyncio.run(
        run_benchmark(
            provider_name=args.provider,
            model=args.model,
            trials=max(1, args.trials),
            task_ids=task_ids,
            max_answer_tokens=args.max_answer_tokens,
            out_path=args.out,
        )
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
