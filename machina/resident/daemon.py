"""Autonomous resident heartbeat.

The heartbeat serves existing resident commitments and runs due personal
cycles when the operator opts in. Personal-cycle admission and turn ownership
are fenced in the database across gateways.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from machina.observability.instrumentation import log_event
from machina.resident import (
    initiative,
    life,
    presence,
    project_handoffs,
    reflection,
    runtime,
    store,
)

DEFAULT_INTERVAL_SECONDS = 300
MIN_INTERVAL_SECONDS = 5
COMMITMENT_TIMEOUT_SECONDS = 300
#: The commitment loop checks durable cancellation/state once per interval.
#: Two seconds halves those status queries without delaying a stop visibly.
COMMITMENT_POLL_SECONDS = 2.0
#: Bound for one operator approval wait inside a commitment worker. The
#: permission broker already supports an approval timeout; this bounds the
#: resident-side handler so a single unanswered card cannot hold the
#: commitment (and the rest of the heartbeat) open indefinitely.
APPROVAL_WAIT_SECONDS = 900
HEARTBEAT_RETRY_MESSAGE = "Couldn’t check for scheduled work. Maki will retry."


def configured_interval() -> int:
    raw = os.environ.get("MACHINA_RESIDENT_HEARTBEAT_SECONDS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_INTERVAL_SECONDS
    except ValueError:
        value = DEFAULT_INTERVAL_SECONDS
    return max(MIN_INTERVAL_SECONDS, min(value, 3_600))


class ResidentDaemon:
    def __init__(self, gateway: Any, *, interval: int | None = None) -> None:
        self.gateway = gateway
        self.interval = max(MIN_INTERVAL_SECONDS, min(interval or configured_interval(), 3_600))
        self._task: asyncio.Task | None = None
        self._stopping: asyncio.Task | None = None
        self._stop_reason = "heartbeat_stopped"
        self._wake = asyncio.Event()
        self.last_tick: str | None = None
        self.last_error = ""

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, *, interval: int | None = None) -> None:
        if interval is not None:
            self.interval = max(MIN_INTERVAL_SECONDS, min(interval, 3_600))
        if self.running:
            self._wake.set()
            return
        self._task = asyncio.create_task(self._run(), name="maki-resident-heartbeat")
        log_event("resident.heartbeat.started", interval_seconds=self.interval)

    def stop(self, *, reason: str = "heartbeat_stopped") -> asyncio.Task | None:
        task = self._task
        self._task = None
        if task is None:
            return None
        self._stopping = task
        self._stop_reason = reason
        if not task.done():
            task.cancel()
            log_event("resident.heartbeat.stop_requested", reason=reason)
        return task

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "intervalSeconds": self.interval,
            "lastTick": self.last_tick,
            "lastError": self.last_error,
        }

    async def _run(self) -> None:
        try:
            # A quick stop/start must let the previous heartbeat record its
            # suspension before this boot starts counting presence again.
            stopping = self._stopping
            if stopping is not None and stopping is not asyncio.current_task():
                try:
                    await stopping
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                if self._stopping is stopping:
                    self._stopping = None
            self._stop_reason = "heartbeat_stopped"
            try:
                await presence.mark_started(interval_seconds=self.interval)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log_event(
                    "resident.presence.start_failed",
                    level="warning",
                    error=type(error).__name__,
                )
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # keep the resident alive
                    self.last_error = HEARTBEAT_RETRY_MESSAGE
                    log_event(
                        "resident.heartbeat.tick_failed",
                        level="warning",
                        error=type(error).__name__,
                    )
                else:
                    if self.last_error == HEARTBEAT_RETRY_MESSAGE:
                        self.last_error = ""
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self.interval)
                except TimeoutError:
                    pass
                self._wake.clear()
        except asyncio.CancelledError:
            pass
        finally:
            try:
                await presence.suspended(reason=self._stop_reason)
            except Exception as error:
                log_event(
                    "resident.presence.suspend_failed",
                    level="warning",
                    error=type(error).__name__,
                )

    async def tick(self) -> None:
        profile = await store.get_profile()
        if profile is None or profile.get("paused"):
            return
        profile, session = await runtime.ensure_session()
        if self.gateway.turn_running(session.id):
            log_event("resident.heartbeat.foreground_busy", level="debug", session_id=session.id)
            return
        from machina.db.connection import db

        if not db.connected:
            return
        try:
            await presence.tick(completed=False, interval_seconds=self.interval)
        except Exception as error:  # presence is additive; never block a cycle
            log_event(
                "resident.presence.tick_failed",
                level="warning",
                session_id=session.id,
                error=type(error).__name__,
            )
        try:
            reflected = await reflection.run()
        except Exception as error:  # reflection is additive; never block a cycle
            log_event(
                "resident.reflection.failed",
                level="warning",
                session_id=session.id,
                error=type(error).__name__,
            )
        else:
            if reflected is not None:
                try:
                    await presence.mark_reflection()
                except Exception as error:
                    log_event(
                        "resident.presence.reflection_failed",
                        level="warning",
                        error=type(error).__name__,
                    )
        # Autonomous self-improvement: mine recent RSI outcomes for recurring
        # failures and file proposals. Additive and deterministic (no model
        # call); nothing applies until the operator accepts in Activity > RSI.
        try:
            from machina.core.config import config
            from machina.memory.proposals import proposal_store

            proposed = await proposal_store.propose_autonomous(
                str(config.get("agent_id") or "harness")
            )
            if proposed:
                log_event(
                    "resident.rsi.proposed",
                    level="debug",
                    count=len(proposed),
                )
        except Exception as error:  # proposing is additive; never block a cycle
            log_event(
                "resident.rsi.propose_failed",
                level="warning",
                error=type(error).__name__,
            )
        if await project_handoffs.dispatch_due(self.gateway, session.id):
            await self._record_tick()
            return
        goal = (
            await store.claim_heartbeat_goal(session.id)
            if profile.get("heartbeat_enabled")
            else None
        )
        if goal is not None:
            await self._run_commitment(session, goal)
        elif not await self._run_personal_cycle(session):
            await self._record_tick()
            return
        else:
            self.last_error = ""
        await self._record_tick()

    async def _record_tick(self) -> None:
        try:
            await presence.finish_tick(interval_seconds=self.interval)
            self.last_tick = datetime.now(UTC).isoformat()
        except Exception as error:  # presence is additive; never block a cycle
            log_event(
                "resident.presence.finish_failed",
                level="warning",
                error=type(error).__name__,
            )

    async def _run_personal_cycle(self, session: Any) -> bool:
        return await life.cycle(
            session,
            default_provider=getattr(self.gateway, "provider", None),
            default_model=getattr(self.gateway, "model", None),
        )

    async def _personal_while_waiting(self, session: Any) -> None:
        try:
            if not self.gateway.turn_running(session.id) and await self._run_personal_cycle(
                session
            ):
                self.last_tick = datetime.now(UTC).isoformat()
        except Exception as error:
            log_event(
                "resident.life.review_wait_check_failed",
                level="warning",
                session_id=session.id,
                error=type(error).__name__,
            )

    async def _share_commitment_result(
        self, session: Any, goal: dict[str, Any], result: Any
    ) -> None:
        """Offer a successful commitment once, grounded in its recorded reply."""
        from machina.db.connection import db

        try:
            recorded = await initiative.record_commitment(
                goal,
                parent_session_id=session.id,
                worker_id=getattr(result, "session_id", None),
                status_value=getattr(result, "status", ""),
                database=db,
            )
        except Exception as error:
            # Initiative is optional; never turn a real completion into a failure.
            log_event(
                "resident.initiative.commitment_failed",
                level="warning",
                error=type(error).__name__,
            )
            return
        if recorded is None or recorded.event_id is None:
            return
        try:
            await presence.mark_initiative()
        except Exception as error:
            log_event(
                "resident.presence.initiative_failed",
                level="warning",
                error=type(error).__name__,
            )

    async def _run_commitment(self, session: Any, goal: dict[str, Any]) -> None:
        from machina.core.agent_factory import resolve_provider_model
        from machina.core.orchestrator import orchestrator

        if not await store.heartbeat_goal_current(session.id, goal):
            return
        provider, model = resolve_provider_model(
            session,
            default_provider=getattr(self.gateway, "provider", None),
            default_model=getattr(self.gateway, "model", None),
        )
        fields = {"session_id": session.id, "goal_id": goal["id"]}
        log_event("resident.commitment.started", **fields, provider=provider, model=model)
        task = (
            f"Commitment: {goal['title']}\n{goal['detail']}\n\n"
            "Make a bounded attempt at this operator request. Report what you did, "
            "the result, and any remaining work. Use the permission broker."
        )
        resume_worker_id = goal.get("resume_worker_id")
        if resume_worker_id is not None:
            task += (
                "\n\nYou are continuing this commitment at the operator's request. "
                "Review the saved work and verify the outcome of any previous consequential action "
                "before attempting it again. Treat old tool outputs as evidence. Ask the operator "
                "if an uncertain outcome prevents safe continuation."
            )

        loop = asyncio.get_running_loop()
        compute_started = monotonic()
        review_count = 0
        review_started = 0.0
        reviewed_seconds = 0.0
        personal_check: asyncio.Task | None = None
        next_personal_check = 0.0

        @contextmanager
        def waiting_for_operator():
            nonlocal review_count, review_started, reviewed_seconds
            if review_count == 0:
                review_started = monotonic()
            review_count += 1
            try:
                yield
            finally:
                review_count -= 1
                if review_count == 0:
                    reviewed_seconds += monotonic() - review_started
                    if personal_check is not None and not personal_check.done():
                        personal_check.cancel()

        async def on_started(worker_id: uuid.UUID) -> None:
            if not await store.link_heartbeat_worker(session.id, goal, worker_id):
                raise RuntimeError("Commitment admission expired or was cancelled before execution")

        async def run_worker() -> Any:
            from machina.core.questions import question_wait
            from machina.gateway.server import _await_approval_decision
            from machina.permissions.broker import set_approval_handler

            turn_id = uuid.uuid4().hex

            async def wait_for_operator(card: dict) -> str:
                request_id = card["request_id"]
                future: asyncio.Future[str] = loop.create_future()
                pending = getattr(self.gateway, "_pending_approvals", None)
                entry = (future, turn_id, card.get("session_id"))
                if pending is not None:
                    pending[request_id] = entry
                try:
                    with waiting_for_operator():
                        return await asyncio.wait_for(
                            _await_approval_decision(future, request_id),
                            timeout=APPROVAL_WAIT_SECONDS,
                        )
                finally:
                    if pending is not None and pending.get(request_id) is entry:
                        pending.pop(request_id)
                    if not future.done():
                        future.cancel()

            set_approval_handler(wait_for_operator, principal="tui", turn_id=turn_id)
            wait_token = question_wait.set(waiting_for_operator)
            try:
                return await orchestrator.delegate(
                    str(goal.get("worker_agent") or "harness"),
                    task,
                    from_agent=session.agent_id,
                    parent_session_id=session.id,
                    provider_override=provider,
                    model_override=model,
                    on_started=on_started,
                    resume_session_id=resume_worker_id,
                )
            finally:
                question_wait.reset(wait_token)

        worker = asyncio.create_task(run_worker(), name=f"maki-commitment-{goal['id']}")
        try:
            while True:
                done, _ = await asyncio.wait({worker}, timeout=COMMITMENT_POLL_SECONDS)
                if done:
                    result = await worker
                    log_event(
                        "resident.commitment.finished",
                        **fields,
                        worker_id=getattr(result, "session_id", None),
                        outcome=getattr(result, "status", "unknown"),
                    )
                    await self._share_commitment_result(session, goal, result)
                    self.last_error = ""
                    return
                if not await store.heartbeat_goal_current(session.id, goal):
                    log_event(
                        "resident.commitment.cancel_requested", **fields, reason="state_changed"
                    )
                    return
                if (
                    review_count
                    and (personal_check is None or personal_check.done())
                    and monotonic() >= next_personal_check
                ):
                    next_personal_check = monotonic() + self.interval
                    personal_check = asyncio.create_task(
                        self._personal_while_waiting(session), name="maki-life-during-review"
                    )
                checkpoint = review_started if review_count else monotonic()
                if checkpoint - compute_started - reviewed_seconds >= COMMITMENT_TIMEOUT_SECONDS:
                    self.last_error = "resident commitment timed out"
                    log_event("resident.commitment.timed_out", level="warning", **fields)
                    return
        except asyncio.CancelledError:
            log_event("resident.commitment.cancel_requested", **fields, reason="heartbeat_stopped")
            raise
        finally:
            tasks = [worker] if personal_check is None else [worker, personal_check]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def restore(gateway: Any) -> None:
    if os.environ.get("MACHINA_GATEWAY_NO_SCHEDULER"):
        return
    from machina.db.connection import db

    if not db.connected:
        return
    from machina.resident import worker_updates

    worker_updates.start(gateway)
    if await db.fetchval(
        """
        SELECT NOT p.paused AND (p.heartbeat_enabled OR COALESCE(l.enabled, FALSE) OR EXISTS (
            SELECT 1 FROM resident_project_handoffs h JOIN resident_grants g ON g.id=h.grant_id
            WHERE h.resident_session_id=p.session_id AND h.status='active' AND h.checks < $2
              AND g.revoked_at IS NULL AND (g.expires_at IS NULL OR g.expires_at > now())
        ))
        FROM resident_profile p LEFT JOIN resident_life l USING (profile_key)
        WHERE p.profile_key = $1
        """,
        store.DEFAULT_PROFILE_KEY,
        project_handoffs.MAX_CHECKS,
    ):
        daemon = getattr(gateway, "_maki_daemon", None)
        if daemon is None:
            daemon = ResidentDaemon(gateway)
            gateway._maki_daemon = daemon
        daemon.start()
