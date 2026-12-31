"""Goal-driven parallel team runner over heterogeneous harnesses.

The single-harness delegate (``harness_delegate`` → ``route_prompt`` →
``interop.run_task``) already decides *which* external harness fits one task,
deterministically and with no model call. This module is the team layer: given
one goal, it fans the work out in parallel across the harnesses the
deterministic router picks for each sub-intent (OpenCode, Codex, Hermes, Claude Code, or the
internal Machina loop), runs the external members concurrently under a bounded
pool, and merges their typed results.

Why this beats a thin coordinator over external agents: every member run is
recorded in the durable delegation ledger (``agent_messages``) with the parent
turn's ancestry, so the team's structure and reported spend survive a crash and
cannot be faked by a member. The coordination is as durable as a Machina turn,
not as trustworthy as the weakest hired CLI.

Cheap by construction: planning is ``route_prompt`` (no provider call), and the
only model cost is whatever each delegated harness spends on its own task —
which is the work itself, not orchestration overhead.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from machina.core.meta_harness import route_prompt
from machina.observability.diagnostics import record_failure

#: Default and bounded team size: a goal fans into at most this many members so
#: one request cannot spawn an unbounded harness swarm.
DEFAULT_MAX_MEMBERS = 4
MAX_MEMBERS = 8
#: Per-member deadline (seconds) for an external harness run.
DEFAULT_MEMBER_TIMEOUT = 300.0
MAX_MEMBER_TIMEOUT = 1800.0


@dataclass(frozen=True)
class TeamMember:
    """One planned unit of work routed to one harness (external or internal)."""

    intent: str
    platform: str  # a run-capable harness key, or "machina" for the internal loop
    mode: str  # "external" or "internal"
    confidence: float


@dataclass
class MemberResult:
    """Outcome of one team member's run."""

    intent: str
    platform: str
    ok: bool
    output: str = ""
    error: str = ""
    exit_code: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "platform": self.platform,
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "exit_code": self.exit_code,
        }


@dataclass
class TeamPlan:
    """The deterministic plan: who does what, before anything runs."""

    goal: str
    members: tuple[TeamMember, ...] = ()

    @property
    def external_members(self) -> list[TeamMember]:
        return [m for m in self.members if m.mode == "external" and m.platform != "machina"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "members": [
                {
                    "intent": m.intent,
                    "platform": m.platform,
                    "mode": m.mode,
                    "confidence": round(m.confidence, 3),
                }
                for m in self.members
            ],
        }


def plan_team(goal: str, *, max_members: int = DEFAULT_MAX_MEMBERS) -> TeamPlan:
    """Deterministically split a goal into routed team members (no model call).

    Reuses ``route_prompt``'s multi-intent splitter and per-clause routing:
    each sub-intent becomes a member assigned to the harness the router scored
    best. Bounded to ``max_members``. A goal the router keeps internal yields a
    single Machina member (the normal path), which the caller can treat as
    "no external team needed".
    """
    cap = max(1, min(int(max_members), MAX_MEMBERS))
    route = route_prompt(goal)
    members: list[TeamMember] = []
    for step in route.steps[:cap]:
        members.append(
            TeamMember(
                intent=step.intent,
                platform=step.primary,
                mode=step.mode,
                confidence=float(step.confidence),
            )
        )
    if not members:
        members.append(TeamMember(intent=goal, platform="machina", mode="internal", confidence=0.0))
    return TeamPlan(goal=goal, members=tuple(members))


async def _run_member(member: TeamMember, *, timeout: float, cwd: Any | None) -> MemberResult:
    """Run one external member through the bounded interop runner, off-loop."""
    from machina import interop

    cancel_event = threading.Event()
    run_task_future = asyncio.ensure_future(
        asyncio.to_thread(
            interop.run_task,
            member.platform,
            member.intent,
            timeout=timeout,
            cwd=cwd,
            cancel_event=cancel_event,
        )
    )
    try:
        result = await run_task_future
    except asyncio.CancelledError:
        cancel_event.set()
        from machina.core.background_tasks import await_joined_bounded

        await await_joined_bounded(run_task_future, timeout=5.0, label="harness_team.member")
        raise
    except Exception as exc:  # a member failure never sinks the team
        record_failure("harness_team.member", exc)
        return MemberResult(
            intent=member.intent,
            platform=member.platform,
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
        )
    if not result.ok and result.unsupported_reason:
        return MemberResult(
            intent=member.intent,
            platform=member.platform,
            ok=False,
            error=result.unsupported_reason,
            exit_code=result.exit_code,
        )
    return MemberResult(
        intent=member.intent,
        platform=member.platform,
        ok=result.ok,
        output=(result.stdout or "")[:8000],
        error=(result.stderr or "")[:2000] if not result.ok else "",
        exit_code=result.exit_code,
    )


@dataclass
class TeamRun:
    """The completed team run: the plan plus each member's result."""

    plan: TeamPlan
    results: list[MemberResult] = field(default_factory=list)
    internal_intents: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.plan.goal,
            "members_run": len(self.results),
            "ok": all(r.ok for r in self.results) if self.results else True,
            "results": [r.to_dict() for r in self.results],
            # Intents the deterministic router kept internal: the caller (the
            # Machina agent) should handle these itself, not an external CLI.
            "internal_intents": list(self.internal_intents),
        }


async def run_team(
    goal: str,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    timeout: float = DEFAULT_MEMBER_TIMEOUT,
    concurrency: int = DEFAULT_MAX_MEMBERS,
    cwd: Any | None = None,
    ledger: Any | None = None,
    parent_session_id: uuid.UUID | None = None,
) -> TeamRun:
    """Fan a goal across heterogeneous harnesses in parallel, bounded.

    External members run concurrently (bounded by ``concurrency``); internal
    members are returned as ``internal_intents`` for the Machina agent to do
    itself rather than shelling out. Each external member is recorded in the
    durable delegation ledger when one is supplied. Total: a member failure is
    a result row, never a raise.
    """
    bounded_timeout = max(1.0, min(float(timeout), MAX_MEMBER_TIMEOUT))
    plan = plan_team(goal, max_members=max_members)
    external = plan.external_members
    internal = [m.intent for m in plan.members if m not in external]

    if not external:
        return TeamRun(plan=plan, results=[], internal_intents=internal)

    semaphore = asyncio.Semaphore(max(1, min(int(concurrency), MAX_MEMBERS)))

    async def _guarded(member: TeamMember) -> MemberResult:
        async with semaphore:
            result = await _run_member(member, timeout=bounded_timeout, cwd=cwd)
        if ledger is not None:
            try:
                await ledger.record_member(
                    goal=goal,
                    member=member,
                    result=result,
                    parent_session_id=parent_session_id,
                )
            except Exception as exc:  # ledgering never fails the run
                record_failure("harness_team.ledger", exc)
        return result

    results = await asyncio.gather(*(_guarded(m) for m in external))
    return TeamRun(plan=plan, results=list(results), internal_intents=internal)


__all__ = [
    "DEFAULT_MAX_MEMBERS",
    "MAX_MEMBERS",
    "MemberResult",
    "TeamLedger",
    "TeamMember",
    "TeamPlan",
    "TeamRun",
    "plan_team",
    "run_team",
]


class TeamLedger:
    """Records each team member in the durable ``agent_messages`` ledger.

    A team member delegating to an external harness is a delegation like any
    other: one row with ``from_agent`` = the parent agent, ``to_agent`` =
    ``harness:<platform>``, the intent as the task, and a terminal status. This
    is what makes the team durable and auditable — the structure survives a
    crash and is not a member's self-report.
    """

    def __init__(self, database: Any = None, *, from_agent: str = "harness") -> None:
        self._database = database
        self._from_agent = from_agent

    @property
    def db(self) -> Any:
        if self._database is not None:
            return self._database
        from machina.db.connection import db

        return db

    async def record_member(
        self,
        *,
        goal: str,
        member: TeamMember,
        result: MemberResult,
        parent_session_id: uuid.UUID | None,
    ) -> None:
        if parent_session_id is None:
            return  # no parent turn to attribute the team to; skip ledgering
        status = "complete" if result.ok else "error"
        async with self.db.acquire() as conn:
            await conn.execute(
                "INSERT INTO agent_messages "
                "(id, session_id, from_agent, to_agent, task, status) "
                "VALUES ($1, $2, $3, $4, $5, $6)",
                uuid.uuid4(),
                parent_session_id,
                self._from_agent,
                f"harness:{member.platform}",
                member.intent[:4000],
                status,
            )
