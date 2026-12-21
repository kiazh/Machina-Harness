"""SSE streaming for session turns (moved verbatim from app.py).

Shared by the sessions router (prompt/chat) and the approvals router
(approval resume): both stream agent events as Server-Sent Events through
:func:`_stream_session`.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sys
import uuid
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Any

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from machina.api import turn_control
from machina.api.routes.models import PromptRequest
from machina.api.routes.shared import _redact_value, _serialize_event
from machina.core.config import config
from machina.core.exceptions import StaleOwnershipError
from machina.core.execution_context import begin_turn_scope, end_turn_scope
from machina.core.models import StreamEvent
from machina.core.steering import SteeringInbox, steering_inbox
from machina.core.turn_lifecycle import ApprovalPolicy, TurnLifecycle, TurnStepSupervisor
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

# L1b (H01 residual): bound on how long the SSE retire path waits for the
# cancelled step task to settle before quarantining it (same contract as the
# engine's H01 source close). The engine for this stream is constructed with
# the same bound, so a cancellation-resistant step delays ``close_turn`` by at
# most ~2x this value (retire join, then the engine source close on the same
# task) plus the fixed 0.1 s settle window — instead of unbounded. Read at
# call time so tests can shorten it.
RETIRE_JOIN_TIMEOUT_SECONDS = 5.0

# F11: coalesce persisted text deltas so a detached turn does not take one
# DB transaction per token. Live SSE frames are unchanged; only replay rows
# are batched. A buffer flushes before any non-text event and before terminal,
# on whichever bound is hit first, and is never left pending at stream exit.
PERSIST_TEXT_MAX_EVENTS = 16
PERSIST_TEXT_MAX_CHARS = 2048
PERSIST_TEXT_MAX_DELAY_S = 0.150
#: Bounded retry for the terminal row (the one event replay cannot lose).
_TERMINAL_APPEND_ATTEMPTS = 3
_TERMINAL_APPEND_RETRY_DELAY_S = 0.05
#: Bounded wait for persisting the terminal on cancellation/timeout/cleanup.
_TERMINAL_PERSIST_TIMEOUT_S = 10.0
#: Proxies commonly close an idle SSE stream long before a provider read
#: timeout. Send a comment frame at this interval while the turn is waiting.
HEARTBEAT_SECONDS = 15.0


async def _heartbeats_until(
    task: asyncio.Task[Any], cancel_event: asyncio.Event | None = None
) -> AsyncGenerator[None, None]:
    """Yield a tick at the heartbeat interval until *task* finishes.

    When *cancel_event* is supplied, wake immediately on an operator cancel
    request and raise ``CancelledError`` so the stream runs its existing
    bounded cleanup and persists one cancelled terminal.
    """
    while not task.done():
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError
        cancel_wait: asyncio.Task[Any] | None = None
        waiters: set[asyncio.Task[Any]] = {task}
        if cancel_event is not None:
            cancel_wait = asyncio.create_task(cancel_event.wait())
            waiters.add(cancel_wait)
        try:
            done, _ = await asyncio.wait(
                waiters, timeout=HEARTBEAT_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if cancel_wait is not None:
                if not cancel_wait.done():
                    cancel_wait.cancel()
                with suppress(BaseException):
                    await cancel_wait
        if task in done:
            return
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError
        yield None


class _ClaimGuardedStream:
    """Async iterator that releases the turn claim only if never started.

    An unstarted async generator's ``finally`` does not run, and Starlette
    does not ``aclose`` a body iterator it never iterated. The claim is
    acquired before headers, so this guard must release it on an early
    ``aclose``. A stream that actually ran owns its cleanup: its ``finally``
    releases the claim or deliberately defers while owned work retires, so
    releasing again here would break that retention.
    """

    def __init__(self, source: AsyncGenerator[str, None], release: Any) -> None:
        self._source = source
        self._release = release
        self._started = False
        self._closed = False

    def __aiter__(self) -> _ClaimGuardedStream:
        return self

    async def __anext__(self) -> str:
        if self._closed:
            raise StopAsyncIteration
        self._started = True
        return await self._source.__anext__()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            aclose = getattr(self._source, "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except (asyncio.CancelledError, GeneratorExit):
                    raise
                except Exception:
                    logger.exception("claim-guarded stream aclose failed")
        finally:
            # Explicit aclose is a disconnect/teardown path. end_turn is
            # stale-safe; a normal completed stream never reaches this method
            # through the response wrapper, so deferred retention is intact.
            try:
                await self._release()
            except Exception:
                logger.exception("claim release on stream aclose failed")


class _ClaimGuardedStreamingResponse(StreamingResponse):
    """Release the claim even when Starlette never starts the body iterator."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            body_iterator = getattr(self, "body_iterator", None)
            # Starlette does not close a body it never iterated. A body that
            # did run owns its cleanup; forcing aclose here after a normal
            # completion would release a claim deliberately retained for
            # background work (turn.cleanup_pending).
            if getattr(body_iterator, "_started", None) is False:
                aclose = getattr(body_iterator, "aclose", None)
                if callable(aclose):
                    await aclose()


async def _stream_session(
    session_id: str,
    req: PromptRequest,
    *,
    resume: tuple[dict, dict] | None = None,
    persist: bool = False,
    authority: dict[str, Any] | None = None,
    turn_id: str | None = None,
) -> StreamingResponse:
    """Stream agent events as Server-Sent Events.

    ``persist`` is opt-in: the mobile detached runner asks the turn lifecycle
    to append every semantic event to ``turn_events`` so a reconnecting device
    can replay it. Existing foreground ``/prompt`` behavior is unchanged
    (default ``False``); persistence is best-effort and never gates the wire.
    """
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, "invalid session ID") from None
    # AH-AUDIT-019: execution-critical read bypasses the display cache.
    session = await TurnLifecycle.load_session(sid)
    if session is None:
        raise HTTPException(404, "session not found")
    # Shared coordinator: owner-token claim BEFORE SSE headers so a
    # conflicting turn gets a clean 409 instead of an interleaved stream.
    # Fails closed: claim errors propagate, never concurrent execution.
    # R4-084: the wire carries the canonical 12-hex turn id (the same shape
    # the stdio gateway generates, ``uuid4().hex[:12]``) so transports can
    # correlate one turn; the internal owner token ("turn:<id>:<nonce>")
    # never leaves this module.
    if not (
        isinstance(turn_id, str)
        and len(turn_id) == 12
        and all(c in "0123456789abcdef" for c in turn_id)
    ):
        turn_id = uuid.uuid4().hex[:12]
    turn_token = await TurnLifecycle.acquire_claim(sid, turn_id=turn_id)
    if not turn_token:
        try:
            from machina.core.recovery import recover_stale_session_claim

            recovered = await recover_stale_session_claim(sid)
        except Exception:
            recovered = None
        if recovered is not None:
            turn_token = await TurnLifecycle.acquire_claim(sid, turn_id=turn_id)
    if not turn_token:
        raise HTTPException(409, "a turn is already running for this session")

    # AH-AUDIT-013: managed renewal while the stream owns the turn
    # (compute only here — headless SSE never waits on humans, so no
    # approval accounting is needed on this path). Created lazily on
    # first iteration so an unconsumed stream never renews forever;
    # stopped when the generator exits; crash expiry recovery preserved.
    # The renewal interval is owned by machina.api.app (kept there as a
    # patch target). Read it off the loaded app module instead of
    # importing it: a function-level import would add a deferred-import
    # census entry and a module-level one would cycle back into app.
    # Resolved per stream so monkeypatching the app attribute keeps
    # working after the router split.
    _app_module = sys.modules.get("machina.api.app")
    _renew_interval = getattr(_app_module, "CLAIM_RENEW_INTERVAL_SECONDS", 30.0)

    # Shared per-step supervisor: owns the F07 step Context, the active task
    # handoff used by quarantine cleanup, and the ownership-loss/deadline race.
    supervisor = TurnStepSupervisor()

    # HTTP/mobile control handle: one active turn per session (the claim above
    # is exclusive). The durable steering inbox lets a steering request queued
    # from the composer reach the shared TurnEngine at its next safe boundary,
    # and cancel_event wakes the relay immediately without task-cancellation
    # games that would bypass the bounded cleanup path.
    control = turn_control.ActiveTurn(
        session_id=session_id,
        turn_id=turn_id,
        owner_token=turn_token,
        inbox=SteeringInbox(sid, owner_token=turn_token),
    )

    async def approval_data(request_id: str) -> dict[str, Any]:
        """Return a redacted approval event, raising if the stored proposal is unavailable."""
        from machina.permissions.store import get_approval
        from machina.protocol import approval_fields

        record = await get_approval(request_id)
        if record is None:
            raise RuntimeError("approval proposal is unavailable")
        return {"type": "needs_approval", **_redact_value(approval_fields(record))}

    def frame(data: dict[str, Any]) -> str:
        if req.protocolVersion == 2:
            from machina.protocol import canonical_http_event

            data = canonical_http_event(data, session_id, turn_id)
        if req.eventFormat == "cloudevents":
            from machina.protocol.cloudevents import wrap_event

            data = wrap_event(data, source=f"/machina/sessions/{session_id}")
        return f"data: {json.dumps(data)}\n\n"

    # F6: a persistence failure is an observable gap, never a silent drop.
    # Non-terminal appends keep the wire going but are counted; the next
    # successful append writes a durable ``turn.event_gap`` marker. The
    # terminal append retries with a small bound and, if it still cannot be
    # stored, is logged and left for startup restart reconciliation
    # (``turn_events.reconcile_interrupted_turns``): exactly one terminal is
    # attempted, never zero, never two.
    _persist_gap_count = 0

    async def _persist_raw(data: dict[str, Any]) -> None:
        from machina.core import turn_events

        await turn_events.append(
            sid,
            turn_id,
            str(data.get("type") or "event"),
            data,
        )

    async def _flush_gap() -> None:
        nonlocal _persist_gap_count
        if not _persist_gap_count:
            return
        from machina.core import turn_events

        count = _persist_gap_count
        gap = {
            "type": "turn.event_gap",
            "sessionId": session_id,
            "turnId": turn_id,
            "count": count,
            "reason": "one or more events could not be persisted; replay has a gap",
        }
        try:
            await _persist_raw(gap)
            _persist_gap_count = 0
        except turn_events.TurnEventStoreError:
            # Still unavailable; keep counting for the next recovery.
            pass

    async def _persist_event(data: dict[str, Any]) -> None:
        nonlocal _persist_gap_count
        if not persist:
            return
        event_type = str(data.get("type") or "event")
        if event_type == "text":
            # F11: coalesce persisted text; live frame is already yielded.
            await _persist_text(str(data.get("content") or ""))
            return
        # Flush any buffered text first so replay order matches live order.
        await _flush_text()
        from machina.core.turn_events import TurnEventStoreError

        await _flush_gap()
        try:
            await _persist_raw(data)
        except TurnEventStoreError as error:
            _persist_gap_count += 1
            logger.error(
                "turn event append failed (%s); replay gap recorded",
                type(error).__name__,
            )

    # F11: pending coalesced text buffer for replay persistence only.
    _pending_text: list[str] = []
    _pending_text_chars = 0
    _pending_text_since = 0.0
    _pending_text_events = 0

    async def _persist_text(text: str) -> None:
        nonlocal _pending_text_chars, _pending_text_since, _pending_text_events
        if not persist or not text:
            return
        loop_time = asyncio.get_running_loop().time()
        # Time bound: flush what is already buffered before adding more.
        if _pending_text and loop_time - _pending_text_since >= PERSIST_TEXT_MAX_DELAY_S:
            await _flush_text()
        if not _pending_text:
            _pending_text_since = loop_time
        _pending_text.append(text)
        _pending_text_chars += len(text)
        _pending_text_events += 1
        if (
            _pending_text_events >= PERSIST_TEXT_MAX_EVENTS
            or _pending_text_chars >= PERSIST_TEXT_MAX_CHARS
        ):
            await _flush_text()

    async def _flush_text() -> None:
        nonlocal _pending_text_chars, _pending_text_since, _pending_text_events, _persist_gap_count
        if not persist or not _pending_text:
            return
        merged = "".join(_pending_text)
        _pending_text.clear()
        _pending_text_chars = 0
        _pending_text_since = 0.0
        _pending_text_events = 0
        data = _serialize_event(StreamEvent(type="text", content=merged), _pre_redacted=True)
        from machina.core.turn_events import TurnEventStoreError

        await _flush_gap()
        try:
            await _persist_raw(data)
        except TurnEventStoreError as error:
            _persist_gap_count += 1
            logger.error(
                "turn text append failed (%s); replay gap recorded",
                type(error).__name__,
            )

    # F5: exactly one persisted terminal per stream.
    _terminal_persisted = False

    async def _persist_terminal(data: dict[str, Any]) -> None:
        nonlocal _terminal_persisted
        if not persist or _terminal_persisted:
            return
        _terminal_persisted = True
        data.setdefault("type", "done")
        data.setdefault("status", "completed")
        from machina.core.background_tasks import await_joined_bounded
        from machina.core.turn_events import TurnEventStoreError

        async def write_terminal() -> None:
            await _flush_text()
            await _flush_gap()
            last_error: TurnEventStoreError | None = None
            for attempt in range(_TERMINAL_APPEND_ATTEMPTS):
                try:
                    await _persist_raw(data)
                    return
                except TurnEventStoreError as error:
                    last_error = error
                    if attempt + 1 < _TERMINAL_APPEND_ATTEMPTS:
                        await asyncio.sleep(_TERMINAL_APPEND_RETRY_DELAY_S * (attempt + 1))
            logger.error(
                "terminal event could not be persisted for session %s turn %s (%s); "
                "startup reconciliation will append an aborted terminal",
                session_id,
                turn_id,
                type(last_error).__name__,
            )

        try:
            await await_joined_bounded(
                write_terminal(),
                timeout=_TERMINAL_PERSIST_TIMEOUT_S,
                label="app.terminal_persist",
            )
        except asyncio.CancelledError:
            # Cancellation already propagating; terminal persistence is bounded
            # and must not re-raise over it. Reconciliation is the backstop.
            logger.warning("terminal persistence interrupted for session %s", session_id)
        except Exception:
            logger.exception("terminal persistence failed for session %s", session_id)

    async def _persist_terminal_status(
        status: str,
        *,
        reason: str = "",
        content: str = "",
        tokens: int = 0,
        iterations: int = 0,
        tool_calls: int = 0,
    ) -> None:
        data: dict[str, Any] = {
            "type": "done",
            "status": status,
            "content": content,
            "tokens": tokens,
            "iterations": iterations,
            "toolCalls": tool_calls,
        }
        if reason:
            data["reason"] = reason
        await _persist_terminal(data)

    async def event_stream() -> AsyncGenerator[str, None]:
        control.attach_task(asyncio.current_task())
        from machina.db.connection import db as _turn_control_db

        control.inbox.durable = bool(_turn_control_db.connected)
        steering_token = steering_inbox.set(control.inbox)
        terminal_data = None
        resume_token = None
        _stream_cancelled = False
        _release_failed = False
        _usage_emitted = 0
        _emitted_approvals: set[str] = set()
        _stage = "turn_started"
        # Approval-aware compute accounting (mirrors the gateway): time spent
        # waiting on / rendering an approval is not charged against the
        # compute-time deadline. The HTTP compute timeout excludes approval
        # waits; approval itself is separately broker-bounded.
        _approval_wait_total = 0.0
        _approval_wait_started: float | None = None

        def _record_stage(stage: str) -> None:
            nonlocal _stage
            _stage = stage
            logger.debug("Session %s stage: %s", session_id, stage)

        class _TurnHooks:
            def on_stage(_self, stage: str) -> None:
                _record_stage(stage)

            def on_ownership_lost(_self, reason: str) -> None:
                supervisor.cancel_active()

        # W2: the shared lifecycle owns claim/session/agent/approval/renewal
        # and the bounded cleanup tail; the engine owns boundary-safe streaming
        # redaction (the withheld tail flushes exactly once before the
        # terminal), tool pairing (stable id, FIFO fallback, 4000-char
        # truncation), token accounting and final capture. This generator only
        # serializes semantic events.
        # Renewal starts here — on first iteration, not at response
        # construction — so an unconsumed stream never renews forever; crash
        # expiry recovery is preserved.
        lifecycle = TurnLifecycle(
            session_id=sid,
            turn_id=turn_id,
            token=turn_token,
            text=req.text,
            verbose=req.verbose,
            resume=resume,
            boundary="app.create_app",
            renew_interval_s=_renew_interval,
            source_close_timeout_s=RETIRE_JOIN_TIMEOUT_SECONDS,
            approval=ApprovalPolicy(mode="headless", principal="http"),
            hooks=_TurnHooks(),
        )

        # F10/F4 bridge: install this engine as the retirement sink for the
        # turn so any bounded teardown that quarantines a cancellation-
        # resistant turn-path task (finish_turn/record_action/finish_batch/…)
        # registers it via ``TurnEngine.register_retirement`` and lands in
        # ``_pending_retirements``; ``close`` cannot release claim/provider
        # while it runs. Keep the token; reset in ``finally`` below.
        async def close_turn(*, retirement_task: asyncio.Task | None = None):
            """Close the turn; a quarantined step defers release until it ends.

            The engine's source close owns the driver barrier: when the active
            step is still running, cleanup returns a pending outcome and the
            claim/provider stay owned until retirement.
            """
            from machina.core.background_tasks import await_joined

            async def finish():
                return await lifecycle.close(
                    cancelled=_stream_cancelled,
                    retirement_task=retirement_task,
                )

            return await await_joined(finish())

        # F8: ``lifecycle.start`` (approval install + renewal) runs INSIDE
        # the protected region so a start failure still runs bounded cleanup
        # and claim release; a partially started lifecycle can never leak.
        # R4-010: driver-owned turn scope — every `_owned_step` task runs in a
        # context that carries this scope (the stream steps share the armed
        # context below; the agent-build step copies this one), so the scope is
        # visible to all steps and the reset stays in the context that created
        # the token.
        #
        # R4-064 follow-up (stopped here, deliberately): no OTel span around
        # this drive loop. An async generator can be resumed by one task and
        # finalized by another (per-step `_owned_step` tasks here; Starlette
        # closing the response on disconnect), and opentelemetry's context
        # detach fails + logs in the foreign context. Unlike the turn-mode
        # reset there is no tolerant detach available for spans, so this
        # driver owns no span; gateway/CLI (single-task drivers) carry the
        # stream span. Evidence: proofs/codebase_review_round4_2026-10-14/
        # R4-063_064_observability.md.
        turn_scope_token = None
        _retirement_sink_token = None
        # F2: a caller-imposed authority cap (e.g. a paired device's
        # ``max_mode="ask"``) is applied BEFORE arming so every supervised
        # step and tool authorization sees it. It can only NARROW authority;
        # the broker intersects it with session/agent authority and never
        # widens. Reset in ``finally``.
        authority_token = None
        if authority:
            from machina.core.agent_factory import parent_authority_var

            authority_token = parent_authority_var.set(dict(authority))
        from machina.core.background_tasks import (
            reset_turn_retirement_sink,
            set_turn_retirement_sink,
        )

        _retirement_sink_token = set_turn_retirement_sink(lifecycle.engine.register_retirement)
        turn_control.register(control)
        try:
            if control.cancel_event.is_set():
                _stream_cancelled = True
                raise asyncio.CancelledError
            lifecycle.start(ownership_lost=supervisor.ownership_lost)
            turn_scope_token = begin_turn_scope()
            started = {"type": "turn.started", "sessionId": session_id, "turnId": turn_id}
            await _persist_event(started)
            yield frame(started)
            # AH-022: definition-aware factory so specialist sessions
            # cannot bypass allowed_tools/persona via direct HTTP.
            from machina.core.agent_factory import build_agent_for_session

            _record_stage("building_agent")

            async def build_owned_agent():
                # Adoption belongs to the build task: even a build that resists
                # cancellation must hand its resources to deferred engine close.
                built = await build_agent_for_session(session)
                lifecycle.engine.attach(built)
                return built

            prepare_task = asyncio.create_task(
                lifecycle.prepare(
                    session,
                    builder=lambda _session: supervisor.run(build_owned_agent(), 300),
                )
            )
            try:
                async for _ in _heartbeats_until(prepare_task, control.cancel_event):
                    yield ": keep-alive\n\n"
                await prepare_task
            except BaseException:
                if not prepare_task.done():
                    prepare_task.cancel()
                    with suppress(BaseException):
                        await prepare_task
                raise
            _record_stage("waiting_for_provider")
            # The configured turn timeout is a compute-time backstop (default
            # 3600s); zero explicitly disables it for per-operation guards.
            try:
                timeout = float(config.get("turn_timeout"))
            except (TypeError, ValueError):
                timeout = 300.0
            deadline = asyncio.get_running_loop().time() + timeout
            if resume is not None:
                # Transport-owned resume contextvar (the engine does not own
                # it): set in THIS context so every supervised step task copies
                # the value into the step that executes the reviewed action.
                from machina.permissions.broker import resume_approval_var

                resume_token = resume_approval_var.set(str(resume[0].get("request_id", "")))
            # F07: arm the shared step Context after the transport-owned resume
            # ContextVar is set, so every agent step (and the done handler) sees
            # it together with the growth/RSI state the agent writes while
            # preparing. Copied from THIS driver context, which already owns the
            # turn scope entered above.
            supervisor.arm(contextvars.copy_context())
            stream = lifecycle.stream()
            while True:
                if control.cancel_event.is_set():
                    raise asyncio.CancelledError
                remaining = (
                    deadline - asyncio.get_running_loop().time() + _approval_wait_total
                    if timeout > 0
                    else None
                )
                if remaining is not None and remaining <= 0:
                    raise TimeoutError("turn timed out")
                read_task = asyncio.create_task(supervisor.run(stream.__anext__(), remaining))
                try:
                    async for _ in _heartbeats_until(read_task, control.cancel_event):
                        yield ": keep-alive\n\n"
                        if timeout > 0:
                            remaining_now = (
                                deadline - asyncio.get_running_loop().time() + _approval_wait_total
                            )
                            if remaining_now <= 0:
                                raise TimeoutError("turn timed out")
                    try:
                        turn_event = read_task.result()
                    except StopAsyncIteration:
                        break
                except BaseException:
                    if not read_task.done():
                        read_task.cancel()
                        with suppress(BaseException):
                            await read_task
                    raise
                if turn_event.kind == "delta":
                    # The engine emitted only the safe redaction prefix.
                    data = _serialize_event(
                        StreamEvent(type="text", content=turn_event.payload["text"]),
                        _pre_redacted=True,
                    )
                    await _persist_event(data)
                    yield frame(data)
                elif turn_event.kind == "approval_resumed":
                    data = {
                        "type": "approval.resumed",
                        "requestId": turn_event.payload["request_id"],
                        "sessionId": session_id,
                        "turnId": turn_id,
                        "originTurnId": turn_event.payload["origin_turn_id"],
                    }
                    await _persist_event(data)
                    yield frame(data)
                elif turn_event.kind == "tool_start":
                    data = _serialize_event(
                        StreamEvent(
                            type="tool_call",
                            tool_name=turn_event.payload["name"],
                            tool_args=turn_event.payload["args"],
                            tool_call_id=turn_event.payload["id"],
                        )
                    )
                    await _persist_event(data)
                    yield frame(data)
                elif turn_event.kind == "tool_complete":
                    payload = turn_event.payload
                    data = _serialize_event(
                        StreamEvent(
                            type="tool_result",
                            tool_name=payload["name"],
                            tool_result=payload["result"],
                            tool_outcome=payload.get("outcome", ""),
                            tool_call_id=payload["id"],
                        ),
                        # P10: carry the engine's real failure flag on the
                        # canonical wire; the v1 compatibility shape has no
                        # isError field, so only v2 requests forward it.
                        tool_is_error=(
                            payload.get("isError", False) if req.protocolVersion == 2 else None
                        ),
                    )
                    await _persist_event(data)
                    yield frame(data)
                elif turn_event.kind == "needs_approval":
                    # Stream pause marker (AH-AUDIT-030): typed and
                    # actionable, never a generic error. Continuation frames
                    # from the done response are emitted after the loop.
                    _approval_wait_started = asyncio.get_running_loop().time()
                    data = _serialize_event(
                        StreamEvent(
                            type="needs_approval",
                            content=turn_event.payload["request_id"],
                            tool_name=turn_event.payload["operation"],
                            tool_args=turn_event.payload["proposal"],
                        )
                    )
                    if req.protocolVersion == 2:
                        data = await approval_data(str(turn_event.payload["request_id"]))
                    _emitted_approvals.add(str(turn_event.payload["request_id"]))
                    await _persist_event(data)
                    yield frame(data)
                    if _approval_wait_started is not None:
                        _approval_wait_total += (
                            asyncio.get_running_loop().time() - _approval_wait_started
                        )
                        _approval_wait_started = None
                elif turn_event.kind == "usage":
                    # Transport shape preserved: SSE usage frames carry the
                    # per-call count while the engine reports the running
                    # total (the wire event keeps its historical semantics).
                    cumulative = turn_event.payload["tokens"]
                    per_call = cumulative - _usage_emitted
                    _usage_emitted = cumulative
                    data = _serialize_event(
                        StreamEvent(
                            type="token_usage",
                            tokens_used=per_call,
                            context_tokens=turn_event.payload.get("contextTokens") or 0,
                            context_usage_percentage=turn_event.payload.get("contextPercent"),
                            credits_used=turn_event.payload.get("creditsUsed"),
                        )
                    )
                    await _persist_event(data)
                    yield frame(data)
                elif turn_event.kind == "done":
                    if lifecycle.final is None:
                        # Defensive parity: a done without a response still
                        # terminates the stream with the bare done frame.
                        terminal_data = {"type": "done", "status": "completed"}
                        continue
                    # AH-AUDIT-027: the withheld tail is flushed exactly once
                    # as a delta before the terminal; the done payload carries
                    # the canonical fully-redacted concatenation, never a raw
                    # tail.
                    tail = lifecycle.flush_tail()
                    if tail:
                        data = _serialize_event(
                            StreamEvent(type="text", content=tail),
                            _pre_redacted=True,
                        )
                        await _persist_event(data)
                        yield frame(data)
                    # AH-AUDIT-030: typed needs_approval SSE output with
                    # request/session/turn binding and the sanitized proposal.
                    # A pause is actionable and distinct from failure; resume
                    # revalidates under a fresh fenced claim (never by
                    # continuing stale generator state).
                    for pause in lifecycle.pauses:
                        pause_id = str(pause.get("requestId", ""))
                        if pause_id and pause_id in _emitted_approvals:
                            # The live turn event already emitted this card;
                            # emitting it again from the done summary produced
                            # duplicate needs_approval frames (combined #29).
                            continue
                        pause_event = StreamEvent(
                            type="needs_approval",
                            content=str(pause.get("requestId", "")),
                            tool_name=str(pause.get("operation", "")),
                            tool_args={
                                "requestId": str(pause.get("requestId", "")),
                                "sessionId": str(pause.get("sessionId", "") or session_id),
                                "operation": str(pause.get("operation", "")),
                                "target": str(pause.get("target", "")),
                                "status": str(pause.get("status", "pending")),
                            },
                        )
                        data = _serialize_event(pause_event)
                        if req.protocolVersion == 2:
                            data = await approval_data(str(pause["requestId"]))
                        await _persist_event(data)
                        yield frame(data)
                    terminal_payload = lifecycle.build_terminal(cancelled=False)
                    terminal_data = {
                        "type": "done",
                        "status": "completed",
                        "content": terminal_payload["text"],
                        "tokens": terminal_payload["tokens"],
                        "iterations": terminal_payload["iterations"],
                        "toolCalls": terminal_payload["toolCalls"],
                    }
                    if "needsApproval" in terminal_payload:
                        # The terminal summary is a transport artifact too:
                        # approval targets can contain URLs, commands, or
                        # paths with credentials and must use the same
                        # redaction as live needs_approval frames.
                        terminal_data["needsApproval"] = _redact_value(
                            terminal_payload["needsApproval"]
                        )
                else:
                    logger.warning("Unknown turn event kind: %s", turn_event.kind)
        except TimeoutError:
            logger.warning("Prompt stream timed out for session %s", session_id)
            error_data = {"type": "error", "message": "turn timed out"}
            await _persist_event(error_data)
            yield frame(error_data)
            # F5: failed terminal exactly once.
            await _persist_terminal_status("failed", reason="turn timed out")
        except StaleOwnershipError:
            data = {"type": "turn.ownership_lost", "sessionId": session_id, "turnId": turn_id}
            await _persist_event(data)
            yield frame(data)
            await _persist_terminal_status("aborted", reason="turn ownership lost")
        except Exception:
            logger.exception("Prompt stream failed for session %s", session_id)
            error_data = {"type": "error", "message": "prompt failed; check server logs"}
            await _persist_event(error_data)
            yield frame(error_data)
            await _persist_terminal_status("failed", reason="prompt failed")
        except GeneratorExit:
            _stream_cancelled = True
            raise
        except asyncio.CancelledError:
            # Client disconnect / server shutdown: bounded cleanup below,
            # then propagate (never yield DONE here — the consumer is gone
            # and swallowing cancellation would strand the task).
            _stream_cancelled = True
            raise
        finally:
            if isinstance(sys.exc_info()[1], (GeneratorExit, asyncio.CancelledError)):
                _stream_cancelled = True
            if authority_token is not None:
                from machina.core.agent_factory import parent_authority_var

                try:
                    parent_authority_var.reset(authority_token)
                except ValueError:
                    # An async-generator close can run in a different task
                    # context; the armed context is already gone.
                    pass
            if turn_scope_token is not None:
                end_turn_scope(turn_scope_token)
            _record_stage("cleanup_started")
            if resume_token is not None:
                from machina.permissions.broker import resume_approval_var

                try:
                    resume_approval_var.reset(resume_token)
                except ValueError:
                    # Same as the turn scope above: an async-generator close
                    # can run in a different task context; the resumed
                    # request context is already gone.
                    pass
            from machina.core.background_tasks import await_joined, await_joined_bounded

            async def cleanup():
                active = supervisor.active
                if active is not None and not active.done():
                    active.cancel()
                    await asyncio.wait({active}, timeout=0.1)
                if active is not None and not active.done():
                    from machina.core.runtime import runtime_services

                    async def retire_execution():
                        # L1b: bound the join of the wedged step. Same contract
                        # as the engine's H01 source close — a cancellation
                        # delivered while joining is consumed once and the
                        # operation gets the bound again; at the deadline the
                        # step is quarantined by ``await_joined_bounded``
                        # (cancelled, strongly referenced, failure observed)
                        # and ``close_turn()`` returns a pending outcome. Provider
                        # close and claim release wait for actual retirement;
                        # renewal continues to exclude a successor meanwhile.
                        try:
                            await await_joined_bounded(
                                active,
                                timeout=RETIRE_JOIN_TIMEOUT_SECONDS,
                                label="app.retire_execution",
                            )
                        except asyncio.CancelledError:
                            pass
                        except Exception as error:
                            record_failure("app.retire_execution", error)
                        # The engine's source close treats a still-running step
                        # as its driver barrier: until it retires, provider and
                        # claim stay owned (deferred cleanup). Only a settled
                        # driver lets this close settle now.
                        await close_turn(retirement_task=active)

                    runtime_services.track(active)
                    runtime_services.track(asyncio.create_task(retire_execution()))
                    return None
                return await close_turn()

            close = await await_joined(cleanup())
            if close is None:
                if not _stream_cancelled:
                    data = {
                        "type": "turn.cleanup_pending",
                        "sessionId": session_id,
                        "turnId": turn_id,
                    }
                    await _persist_event(data)
                    yield frame(data)
                await _persist_terminal_status("aborted", reason="cleanup pending")
            else:
                _release_failed = close.release_failed
                # H-03: Auto-compaction is fire-and-forget background work.
                # Never blocks [DONE] or holds the stream open.
                # AH-AUDIT-025: tracked by the shared runtime for bounded
                # shutdown joining before DB closure.
                if not _stream_cancelled and not _release_failed:
                    _record_stage("compaction_maintenance")
                    lifecycle.schedule_auto_compact()
                if not _stream_cancelled:
                    if _release_failed:
                        data = {
                            "type": "turn.cleanup_pending",
                            "reason": "ownership release unavailable",
                        }
                        await _persist_event(data)
                        yield frame(data)
                        await _persist_terminal_status(
                            "aborted", reason="ownership release unavailable"
                        )
                    else:
                        _record_stage("answer_complete")
                        if terminal_data is not None:
                            await _persist_terminal(terminal_data)
                            yield frame(terminal_data)
                        yield "data: [DONE]\n\n"
            # F5: exactly one persisted terminal per stream on EVERY path
            # (normal/error/timeout/ownership/cleanup-pending/cancellation).
            # ``_persist_terminal`` is idempotent; this is a backstop for
            # cancellation. Cancellation persists without yielding. Restart
            # is covered separately by ``reconcile_interrupted_turns``.
            if persist and not _terminal_persisted and _stream_cancelled:
                await _persist_terminal_status(
                    "cancelled",
                    reason="stream cancelled or client disconnected",
                )
            # F10/F4 bridge: reset the retirement sink AFTER owned work/close
            # handling, so no quarantined turn-path task registers past this
            # turn's cleanup. ``reset_turn_retirement_sink`` is context-local;
            # an async-generator close in another task context can't reset.
            if _retirement_sink_token is not None:
                try:
                    reset_turn_retirement_sink(_retirement_sink_token)
                except ValueError:
                    pass
            control.inbox.changed = None
            turn_control.unregister(control)
            try:
                steering_inbox.reset(steering_token)
            except ValueError:
                # Same cross-task generator close case as the authority token.
                pass

    async def _release_turn_on_stream_close() -> None:
        """Stale-safe claim release for an unstarted/unfinished stream (F8)."""
        from machina.core.turns import end_turn

        try:
            await end_turn(sid, turn_token)
        except Exception:
            logger.exception("claim release on stream close failed for session %s", session_id)

    return _ClaimGuardedStreamingResponse(
        _ClaimGuardedStream(event_stream(), _release_turn_on_stream_close),
        media_type="text/event-stream",
        headers={
            # Canonical forward name + legacy alias (B4 documents both until a
            # deprecation window; the version value is normative, not prefix).
            "X-Machina-Protocol-Version": str(req.protocolVersion),
            "X-AH-Protocol-Version": str(req.protocolVersion),
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
