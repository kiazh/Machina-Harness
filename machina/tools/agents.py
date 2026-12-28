"""Multi-agent tools: delegate a task to another agent, or list agents."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import uuid
from contextvars import ContextVar

from machina.core.config import config
from machina.core.exceptions import DelegationAccountingError, ToolError
from machina.db.connection import db
from machina.memory.redaction import redact_diagnostic
from machina.observability.diagnostics import record_failure
from machina.tools.base import registry

logger = logging.getLogger(__name__)

# Set only while the current agent executes a tool. ContextVar keeps concurrent
# sessions isolated and avoids accepting a model-supplied parent session ID.
current_session_id: ContextVar[uuid.UUID | None] = ContextVar("agent_session_id", default=None)
current_agent_id: ContextVar[str | None] = ContextVar("agent_tool_owner_id", default=None)
_background_delegations: set[asyncio.Task] = set()
# Child ids selected for reuse before their DB claim is acquired.
_reserved_children: set[uuid.UUID] = set()

# Live desktop/browser work is stateful and time-sensitive. Reusing an older
# worker chat for a new desktop request lets it answer from its previous
# transcript instead of touching the current screen. Give each desktop
# assignment a fresh worker context; explicit resume_session_id still works.
_DESKTOP_ASSIGNMENT_HINTS = (
    "computer tool",
    "computer action",
    "operator's mac",
    "operator’s mac",
    "private browser",
    "accessibility tree",
    "on-screen",
    "osascript",
    "list_windows",
    "list-windows",
)


def _is_desktop_assignment(task: str) -> bool:
    text = str(task or "").casefold()
    return any(hint in text for hint in _DESKTOP_ASSIGNMENT_HINTS)


# Inline delegation is a bounded convenience, not an unbounded fork. Callers
# poll ``delegate_status`` for children that outlive this window. Keeping the
# ceiling in the tool contract also makes the broker digest truthful when the
# agent supplies an arbitrary ``wait_seconds``.
_INLINE_WAIT_DEFAULT = 120
_INLINE_WAIT_MAX = 120
_SETUP_WAIT_SECONDS = 30


def _delegate_wait_limit(configured_wait: int | None, *, headless: bool = False) -> int:
    """Return the cooperative inline wait, clamped to the tool contract."""
    if headless:
        return 0
    try:
        value = _INLINE_WAIT_DEFAULT if configured_wait is None else int(configured_wait)
    except (TypeError, ValueError):
        value = _INLINE_WAIT_DEFAULT
    return max(0, min(value, _INLINE_WAIT_MAX))


class DelegationToolResult(str):
    """Readable tool output carrying typed child pauses and cumulative spend."""

    def __new__(
        cls,
        text: str,
        *,
        needs_approval: list[dict],
        tokens_used: int,
        delegation_status: str = "complete",
    ):
        result = super().__new__(cls, text)
        result.needs_approval = needs_approval
        result.tokens_used = tokens_used
        result.delegation_status = delegation_status
        return result


async def active_agent_scope() -> tuple[str, uuid.UUID]:
    """Derive a tool caller from the executing agent and its owned session."""
    session_id = current_session_id.get()
    agent_id = current_agent_id.get()
    if session_id is None or agent_id is None:
        raise ToolError("tool requires an active agent session")
    session_owner = await db.fetchval("SELECT agent_id FROM sessions WHERE id = $1", session_id)
    if session_owner != agent_id:
        raise ToolError("active session does not belong to the running agent")
    return agent_id, session_id


def _auto_route_agent(task: str) -> str:
    """Pick the best built-in specialist for *task* deterministically.

    Token-free, no LLM: infers the task's canonical families and ranks the
    built-in roster by declared-family overlap (the same signal list_agents
    uses). Falls back to the general ``harness`` agent when nothing matches,
    so auto-routing never fails a delegation.
    """
    from machina.core.agent_def import BUILTIN_AGENTS
    from machina.core.agent_routing import score_agent
    from machina.skills.search import infer_task_families, project_declared_family

    task = task or ""
    inferred = infer_task_families(task)
    folded = " ".join(task.casefold().split())
    best, best_key = "harness", (0, 0, 0, 0)
    for name, defn in BUILTIN_AGENTS.items():
        declared = tuple(
            canonical
            for raw in getattr(defn, "task_families", []) or []
            if (canonical := project_declared_family(str(raw)))
        )
        key = score_agent(task, inferred, name, declared, folded_task=folded)
        if key > best_key:
            best, best_key = name, key
    return best


async def _auto_route_agent_async(task: str) -> str:
    """Route over every registered agent, falling back to the built-in scan.

    DB/file agents participate only when they declare ``task_families``; the
    core roles keep their tie-break. A registry failure must never fail a
    delegation, so the local built-in scan is the fallback.
    """
    from machina.core.agent_def import agent_registry
    from machina.core.agent_routing import score_agent
    from machina.skills.search import infer_task_families, project_declared_family

    task = task or ""
    inferred = infer_task_families(task)
    folded = " ".join(task.casefold().split())
    try:
        agents = await agent_registry.list()
    except Exception:
        return _auto_route_agent(task)
    if not agents:
        return _auto_route_agent(task)
    best, best_key = "harness", (0, 0, 0, 0)
    for agent in agents:
        declared = tuple(
            canonical
            for raw in getattr(agent, "task_families", []) or []
            if (canonical := project_declared_family(str(raw)))
        )
        key = score_agent(task, inferred, agent.name, declared, folded_task=folded)
        if key > best_key:
            best, best_key = agent.name, key
    return best


@registry.register(
    name="delegate",
    description=(
        "Hand a self-contained task to another agent and get its result. Use for work "
        "that suits a specialist (e.g. 'researcher' to gather info, 'coder' to edit code). "
        "The child already has its own role and system prompt: do not repeat or rewrite its "
        "persona. Give it the objective, constraints, exact files or artifacts, acceptance "
        "criteria, and expected output. "
        "Independent subtasks fan out: issue one delegate call per subtask in a single "
        "block and they run in parallel up to the configured concurrency limit; "
        "additional calls queue. "
        "Use list_agents with a task keyword only when the built-in roles do not fit. "
        "The child session ID is a receipt for delegate_status. Related follow-ups "
        "automatically resume the existing idle subagent chat instead of spawning a new one; "
        "pass session_id to force a specific owned child. Idle/failed subagent chats are cleaned "
        "up after compaction or the configured retention window."
    ),
    parameters={
        "type": "object",
        "properties": {
            "agent": {
                "type": "string",
                "description": (
                    "Name of the agent to delegate to, or 'auto' to let Machina "
                    "pick the specialist from the task text automatically."
                ),
            },
            "task": {
                "type": "string",
                "description": "A complete, standalone description of the task",
            },
            "expected_output": {
                "type": "string",
                "description": "Free-text description of the required result shape",
            },
            "expected_artifact_path": {
                "type": "string",
                "description": "Workspace-relative file the child must produce",
            },
            "session_id": {
                "type": "string",
                "description": "Optional UUID of a retained, interrupted child session to resume",
            },
            "wait_seconds": {
                "type": "integer",
                "minimum": 0,
                "maximum": 3600,
                "description": "Optional inline wait override; 0 waits until completion. One-shot headless chat always waits for completion.",
            },
            "connector_only": {
                "type": "boolean",
                "description": "Maki only. Keep a worker confined to configured account connectors and coordination tools.",
            },
        },
        "required": ["agent", "task"],
    },
)
async def delegate(
    agent: str,
    task: str,
    expected_output: str | None = None,
    expected_artifact_path: str | None = None,
    session_id: str | None = None,
    wait_seconds: int | None = None,
    connector_only: bool = False,
) -> str:
    """Delegate *task* to *agent* and return its response and child id.

    Pass ``agent="auto"`` (or an empty string) to let Machina pick the
    specialist deterministically from the task text — token-free, no LLM
    routing call. The choice uses the same task-family inference that powers
    skill discovery and ``list_agents`` ranking, so terse behavioral tasks
    ("find the bug", "build the page") route to the right role on their own.
    """
    from machina.core.orchestrator import (
        AgentNotFoundError,
        delegation_depth,
        orchestrator,
    )

    if not task.strip():
        raise ToolError("task must not be empty")

    # Autonomous, token-free routing: when no explicit target is given, choose
    # the best-fit built-in specialist from the task's inferred task families.
    if not agent or agent.strip().casefold() in {"auto", "any", "best"}:
        agent = await _auto_route_agent_async(task)
    # Zero-cost name validation before any child/session/provider work.
    # Unknown names (e.g. skill-like ecc-* hallucinations) fail here with
    # fuzzy suggestions; no session is created and no provider is touched.
    # The roster is DB-free (builtin + file definitions); harness-<slug>
    # profile scopes are valid targets resolved via _profile_scope.
    try:
        from machina.core.agent_def import frozen_roster

        _names = frozen_roster()
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("tools.delegate.roster", _boundary_error)
        _names = []
    try:
        from machina.memory.user_profile import PROFILE_ID_RE

        _scope_pattern = rf"harness-({PROFILE_ID_RE})"
    except Exception:
        _scope_pattern = r"harness-([a-z0-9][a-z0-9-]{0,39})"
    try:
        import re as _scope_re

        _is_profile_scope = bool(_scope_re.fullmatch(_scope_pattern, agent or ""))
        if agent not in _names and not _is_profile_scope:
            # DB-stored custom agents are not in the frozen roster: one
            # lookup before rejecting so valid saved agents still delegate.
            # Hallucinated names still fail here with zero child work.
            try:
                from machina.core.agent_def import agent_registry as _registry

                _known = await _registry.get(agent)
            except Exception as _boundary_error:
                # Optional fallback preserves the primary outcome; report no payload.
                record_failure("tools.delegate.registry", _boundary_error)
                _known = None
            if _known is None:
                _suggestions = difflib.get_close_matches(agent, _names, n=3, cutoff=0.5)
                _msg = f"no agent named {agent!r}."
                if _suggestions:
                    _msg += f" Did you mean: {', '.join(_suggestions)}?"
                _msg += " Use list_agents to see available agents."
                raise ToolError(_msg)
    except ToolError:
        raise
    except Exception as _e:
        raise ToolError(f"delegation failed: {_e}") from None
    # S1 contract params (dspy-Signature discipline: typed optional inputs,
    # explicit outputs). Validation is pre-launch: zero child work on escape.
    if expected_artifact_path is not None:
        if not isinstance(expected_artifact_path, str) or not expected_artifact_path.strip():
            raise ToolError("expected_artifact_path must be a non-empty string")
        try:
            from machina.tools.file import resolve_path as _resolve_contract_path

            _resolve_contract_path(expected_artifact_path)
        except ValueError as _e:
            raise ToolError(f"{_e}") from _e
    resume_session_id = None
    if session_id is not None:
        try:
            resume_session_id = uuid.UUID(session_id)
        except (ValueError, TypeError):
            raise ToolError("session_id must be a child session UUID") from None
    parent_session_id = current_session_id.get()
    from_agent = "delegate-tool"
    if parent_session_id is not None:
        from_agent, parent_session_id = await active_agent_scope()
    if (
        resume_session_id is None
        and parent_session_id is not None
        and not _is_desktop_assignment(task)
    ):
        try:
            from machina.core.orchestrator import orchestrator as _orchestrator

            candidate = await _orchestrator.find_reusable_child(
                parent_session_id, agent, task, exclude=_reserved_children
            )
            if candidate is not None:
                resume_session_id = candidate
                _reserved_children.add(candidate)
        except Exception as _reuse_error:
            record_failure("tools.delegate.reuse", _reuse_error)
    from machina.permissions.broker import get_current_principal
    from machina.resident.runtime import CONNECTOR_WORKER_TOOLS, is_coordinator

    resident_coordinator = await is_coordinator(parent_session_id)
    resident_background = resident_coordinator and get_current_principal() != "headless"
    if connector_only and not resident_coordinator:
        raise ToolError("connector_only is available to Maki's coordinator")
    # LP-08: propagate the executing parent's authority so the child cannot
    # escalate through delegation, HTTP/RPC, jobs, or raw helper calls.
    try:
        from machina.core.agent_factory import parent_authority_var

        parent_authority = parent_authority_var.get()
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("tools.delegate.parent_authority", _boundary_error)
        parent_authority = None
    if connector_only:
        from machina.core.agent_factory import cap_child_authority

        parent_authority = dict(parent_authority or {})
        parent_authority["tools"] = cap_child_authority(
            parent_authority, list(CONNECTOR_WORKER_TOOLS)
        )
    try:
        # Optional output-contract kwargs are forwarded only when set, so
        # contract-free calls keep the exact legacy call shape.
        _contract_kwargs: dict = {}
        if expected_output is not None:
            _contract_kwargs["expected_output"] = expected_output
        if expected_artifact_path is not None:
            _contract_kwargs["expected_artifact_path"] = expected_artifact_path
        if resume_session_id is not None:
            _contract_kwargs["resume_session_id"] = resume_session_id
        child_started = asyncio.get_running_loop().create_future()

        def on_started(child_session_id: uuid.UUID) -> None:
            _reserved_children.discard(child_session_id)
            if not child_started.done():
                child_started.set_result(child_session_id)

        _contract_kwargs["on_started"] = on_started
        if resident_background:
            from machina.resident.runtime import turn_images

            captured = turn_images.get()
            if captured is not None and captured[0] == parent_session_id:
                _contract_kwargs["images"] = captured[1]
        operation = asyncio.create_task(
            orchestrator.delegate(
                agent,
                task,
                from_agent=from_agent,
                parent_session_id=parent_session_id,
                _hop_count=delegation_depth.get() + 1,
                authority=parent_authority,
                **_contract_kwargs,
            )
        )
        from machina.core.runtime import runtime_services

        runtime_services.track(operation)
        _background_delegations.add(operation)

        def forget(completed: asyncio.Task) -> None:
            if resume_session_id is not None:
                _reserved_children.discard(resume_session_id)
            _background_delegations.discard(completed)
            if not completed.cancelled():
                error = completed.exception()
                if error is not None:
                    record_failure("tools.delegate.background", error)

        operation.add_done_callback(forget)
        ready, _ = await asyncio.wait(
            {operation, child_started},
            return_when=asyncio.FIRST_COMPLETED,
            timeout=_SETUP_WAIT_SECONDS,
        )
        if operation in ready:
            result = await operation
        elif child_started in ready:
            child_id = child_started.result()
            if resident_background:
                receipt = DelegationToolResult(
                    f"[{agent} queued]\nChild session: {child_id}\n"
                    "The worker runs independently. Use delegate_status to check in later.",
                    needs_approval=[],
                    tokens_used=0,
                    delegation_status="queued",
                )
                receipt.is_error = False
                return receipt
            configured_wait = (
                wait_seconds
                if wait_seconds is not None
                else config.get("delegate_inline_wait_seconds")
            )
            if get_current_principal() == "headless":
                # The one-shot CLI closes its event loop after the turn. A
                # detached worker would be lost before it could report back.
                wait_limit = 0
            else:
                wait_limit = _delegate_wait_limit(configured_wait)
            if wait_limit:
                done, _ = await asyncio.wait({operation}, timeout=wait_limit)
                if not done:
                    try:
                        entry = await orchestrator.latest_child_delegation(
                            parent_session_id, child_id
                        )
                    except Exception as error:
                        record_failure("tools.delegate.pending_status", error)
                        entry = None
                    status = entry.get("status", "running") if entry else "running"
                    receipt = DelegationToolResult(
                        f"[{agent} {status}]\nChild session: {child_id}\n"
                        "Use delegate_status with this child session ID for progress and the final result.",
                        needs_approval=[],
                        tokens_used=0,
                        delegation_status=status,
                    )
                    receipt.is_error = False
                    return receipt
            result = await operation
        else:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            raise ToolError("delegated worker did not finish setup within 30 seconds")
    except AgentNotFoundError as e:
        raise ToolError(f"{e}. Use list_agents to see available agents.") from None
    except DelegationAccountingError:
        # A parent must not continue spending when its child's usage is unknown.
        raise
    except Exception as e:
        logger.exception("delegate tool failed")
        raise ToolError(f"delegation failed: {redact_diagnostic(e)}") from None

    label = (
        "failed"
        if result.status in ("error", "failed", "interrupted")
        else "waiting for approval"
        if result.status == "waiting_approval"
        else "responded"
    )
    child_session = getattr(result, "session_id", None)
    child_line = f"\nChild session: {child_session}" if child_session else ""
    receipt = DelegationToolResult(
        f"[{agent} {label}]{child_line}\n{result.response}"
        + (
            f"\n[worktree {result.worktree.get('branch')}] {result.worktree.get('status')} "
            f"path={result.worktree.get('path')} files={len(result.worktree.get('changedFiles') or [])} "
            f"ahead={result.worktree.get('aheadCommits')}"
            if getattr(result, "worktree", None)
            else ""
        ),
        needs_approval=getattr(result, "needs_approval", []),
        tokens_used=getattr(result, "tokens", 0),
        delegation_status=result.status,
    )
    # Typed failure for the parent loop (never prose scanning): agent.py marks
    # tool outcome failed via getattr(result, "is_error").
    receipt.is_error = label == "failed"
    return receipt


@registry.register(
    name="delegate_status",
    description=(
        "Check whether one of your delegated workers is queued, running, finished, or interrupted. "
        "For a running worker, pass wait_seconds once instead of polling in a loop. "
        "Waiting also lets the worker reach you with blocking questions."
    ),
    parameters={
        "type": "object",
        "properties": {
            "child_session_id": {
                "type": "string",
                "description": "Child session ID returned by delegate",
            },
            "wait_seconds": {
                "type": "integer",
                "minimum": 0,
                "maximum": 300,
                "description": "Optional bounded wait for a running worker to finish",
            },
        },
        "required": ["child_session_id"],
    },
)
async def delegate_status(child_session_id: str, wait_seconds: int | None = None) -> str:
    """Return durable status and the result for a child owned by this session."""
    from machina.core.orchestrator import _delegation_is_live, _live_delegations, orchestrator
    from machina.permissions import store as permission_store
    from machina.resident.runtime import is_coordinator

    _, parent_session_id = await active_agent_scope()
    try:
        child = uuid.UUID(child_session_id)
    except (ValueError, TypeError):
        raise ToolError("child_session_id must be a UUID") from None
    child_id = str(child)
    entry = await orchestrator.latest_child_delegation(parent_session_id, child)
    if entry is None:
        raise ToolError("no delegated worker with that child session ID belongs to this session")
    try:
        wait = max(0, min(300, int(wait_seconds or 0)))
    except (TypeError, ValueError):
        wait = 0
    resident = await is_coordinator(parent_session_id)
    if resident:
        wait = 0

    async def pending_approvals() -> list[dict]:
        try:
            return await permission_store.list_pending(child_id)
        except Exception as error:
            record_failure("tools.delegate_status.pending", error)
            return []

    active_statuses = {"queued", "running", "pending"}
    live = _live_delegations.get(child)
    pending: list[dict] = []
    if wait and entry["status"] in active_statuses and live is not None and not live.done():
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while not live.done():
            pending = await pending_approvals()
            if pending:
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.wait({live}, timeout=min(0.5, remaining))
        entry = await orchestrator.latest_child_delegation(parent_session_id, child)
        if entry is None:
            raise ToolError("delegated worker is no longer available")

    status = entry["status"]
    response = str(entry.get("response") or "")
    if status in active_statuses and not _delegation_is_live(child):
        active_claim = await db.fetchval(
            """SELECT EXISTS (
                   SELECT 1 FROM sessions
                   WHERE id = $1 AND claim_owner IS NOT NULL AND claim_expires_at > now()
               )""",
            child,
        )
        if not active_claim:
            updated = await db.execute(
                """UPDATE agent_messages
                   SET status = 'interrupted',
                       response = COALESCE(response, 'Worker stopped before completing.'),
                       completed_at = COALESCE(completed_at, now())
                   WHERE id = $1 AND status IN ('queued', 'running', 'pending')
                     AND NOT EXISTS (
                         SELECT 1 FROM sessions WHERE id = $2 AND claim_owner IS NOT NULL
                           AND claim_expires_at > now()
                     )""",
                uuid.UUID(entry["id"]),
                child,
            )
            if updated == "UPDATE 0":
                entry = await orchestrator.latest_child_delegation(parent_session_id, child)
                if entry is None:
                    raise ToolError("delegated worker is no longer available")
                status = entry["status"]
                response = str(entry.get("response") or "")
            else:
                status = "interrupted"
                response = (
                    response
                    or "Worker stopped before completing. Resume with delegate using this child session ID."
                )
    if status in active_statuses or status == "waiting_approval":
        if not pending:
            pending = await pending_approvals()
        if pending and status in active_statuses:
            status = "waiting_approval"
            response = ""
    else:
        pending = []
    text = f"Worker {status}. Child session: {child_id}."
    if status == "waiting_approval":
        text += "\nThe worker is paused for human approval; review its session before continuing."
        if pending:
            requests = ", ".join(str(item.get("request_id") or "") for item in pending)
            text += f"\nPending approval requests: {requests}"
    if status not in active_statuses:
        text += f"\n{response[:12000]}"
    result = DelegationToolResult(
        text,
        # The notch already presents the child's own approval. The coordinator
        # can explain what is waiting and remain available for another message.
        needs_approval=[] if resident else pending,
        tokens_used=0,
        delegation_status=status,
    )
    result.is_error = status in {"interrupted", "error", "failed", "cancelled"}
    return result


@registry.register(
    name="list_agents",
    description="Find delegation specialists by task keyword. Without a query, show a short roster.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Optional task or specialty keyword"},
        },
    },
)
async def list_agents(query: str = "") -> str:
    """Return the available agents and what they are for.

    Ranking is deterministic and token-free: a query is mapped to canonical
    task families (machina.skills.search.infer_task_families — no LLM call),
    and specialists whose declared task_families match are ranked first, with
    keyword/substring overlap as a secondary signal. This makes terse,
    behavioral prompts ("find the bug", "build something like this") route to
    the right specialist without spending tokens on an LLM routing decision.
    """
    from machina.core.agent_def import agent_registry
    from machina.core.agent_routing import score_agent
    from machina.skills.search import infer_task_families, project_declared_family

    agents = await agent_registry.list()
    if not agents:
        return "No agents are available."
    needle = query.strip().casefold()
    if needle:
        terms = [term for term in re.split(r"[\s,]+", needle) if term]
        inferred = infer_task_families(query)
        scored = []
        for agent in agents:
            haystack = f"{agent.name} {agent.description}".casefold()
            # Keyword overlap remains the fallback for custom agents with no
            # route entry; it is capped so one long query cannot dominate.
            keyword = min(4, sum(1 for term in terms if term in haystack))
            declared = tuple(
                canonical
                for raw in getattr(agent, "task_families", []) or []
                if (canonical := project_declared_family(str(raw)))
            )
            total, family, trigger, core = score_agent(query, inferred, agent.name, declared)
            total += keyword
            if total:
                scored.append((total, family, trigger, core, keyword, agent))
        if not scored:
            return f"No agents match {query.strip()!r}."
        scored.sort(
            key=lambda item: (
                -item[0],
                -item[1],
                -item[2],
                -item[3],
                -item[4],
                item[5].name.casefold(),
            )
        )
        agents = [item[5] for item in scored]
    else:
        # The bounded default roster must still show the standard roles even
        # when an alphabetically sorted specialist catalog is much larger.
        core = {"harness": 0, "researcher": 1, "coder": 2}
        agents = sorted(agents, key=lambda agent: core.get(agent.name, 3))
    shown = agents[:12]
    lines = [f"- {agent.name}: {agent.description or '(no description)'}" for agent in shown]
    if len(agents) > len(shown):
        lines.append(
            f"{len(agents) - len(shown)} more agents; use list_agents with a task keyword."
        )
    return "\n".join(lines)


@registry.register(
    name="share_memory",
    description="Share one signed memory you own with another agent. Delivery checks provenance and the recipient's identity gate.",
    parameters={
        "type": "object",
        "properties": {
            "memory_id": {"type": "string", "description": "Memory UUID from remember or recall"},
            "recipient_agent": {"type": "string", "description": "Agent to receive this memory"},
        },
        "required": ["memory_id", "recipient_agent"],
    },
)
async def share_memory(memory_id: str, recipient_agent: str) -> str:
    """Deliver a memory through the durable per-recipient identity gate."""
    from machina.memory.shared_bus import shared_memory_bus

    agent_id, _ = await active_agent_scope()
    try:
        source_id = uuid.UUID(memory_id)
    except ValueError:
        raise ToolError("memory_id must be a UUID") from None
    try:
        receipt = await shared_memory_bus.deliver(
            source_id, recipient_agent, publisher_agent=agent_id
        )
    except (ValueError, PermissionError) as exc:
        raise ToolError(str(exc)) from None
    return (
        f"Memory delivery {receipt.status} for {recipient_agent}; "
        f"receipt source={receipt.source_memory_id}; "
        f"target={receipt.target_memory_id or '-'}; {receipt.reason}"
    )


registry.declare_effects(
    {
        "delegate": ("delegate",),
        "list_agents": (),
        "share_memory": ("memory",),
    }
)
