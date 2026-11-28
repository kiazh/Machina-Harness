"""Autonomous resident heartbeat.

`/agent start` unpauses Maki and starts this loop. It wakes only when there is
durable work: an active goal or a queued non-screen event. It never starts a
second turn while one is running, and it marks claimed events after submitting
the heartbeat so context observations do not create an infinite wake loop.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from typing import Any

from machina.observability.instrumentation import log_event
from machina.resident import project_handoffs, runtime, store

DEFAULT_INTERVAL_SECONDS = 300
MIN_INTERVAL_SECONDS = 5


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

    def stop(self) -> asyncio.Task | None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            log_event("resident.heartbeat.stop_requested")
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
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # keep the resident alive
                    self.last_error = f"{type(error).__name__}: {error}"[:300]
                    log_event(
                        "resident.heartbeat.tick_failed",
                        level="warning",
                        error=type(error).__name__,
                    )
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self.interval)
                except TimeoutError:
                    pass
                self._wake.clear()
        except asyncio.CancelledError:
            return

    async def tick(self) -> None:
        profile = await store.get_profile()
        if profile is None or profile.get("paused"):
            return
        profile, session = await runtime.ensure_session()
        if self.gateway.turn_running(session.id):
            return
        from machina.db.connection import db

        if db.connected and await project_handoffs.dispatch_due(self.gateway, session.id):
            self.last_tick = datetime.now(UTC).isoformat()
            return
        events = await store.queued_events(limit=10)
        goals = await store.active_goals(limit=5)
        if not events and not goals:
            return

        lines = [
            "AUTONOMOUS HEARTBEAT.",
            f"Current time: {datetime.now(UTC).isoformat()}",
            "You are Maki, running unattended. Take at most one bounded step toward an "
            "active goal or a queued event. Use your grants; leave anything outside a "
            "grant queued for the user. Do not repeat work already done. If nothing "
            "needs action, reply exactly HEARTBEAT_OK and stop.",
        ]
        if goals:
            lines.append("Active goals:")
            for goal in goals:
                detail = str(goal.get("detail") or "").strip()
                lines.append(f"- {goal.get('title')}" + (f": {detail}" if detail else ""))
        if events:
            lines.append("Queued events:")
            for event in events:
                payload = event.get("payload") or {}
                summary = ", ".join(f"{key}={value}" for key, value in payload.items())
                lines.append(f"- {event.get('source')}/{event.get('kind')}: {summary}")
        text = "\n".join(lines)
        try:
            await self.gateway._prompt_submit({"sessionId": str(session.id), "text": text})
        except Exception:
            self.last_error = "heartbeat turn rejected"
            return
        await store.mark_events([str(event["id"]) for event in events], "done")
        self.last_tick = datetime.now(UTC).isoformat()

async def restore(gateway: Any) -> None:
    if os.environ.get("MACHINA_GATEWAY_NO_SCHEDULER"):
        return
    from machina.db.connection import db

    if db.connected and await db.fetchval(
        """
        SELECT NOT p.paused AND EXISTS (
            SELECT 1 FROM resident_project_handoffs h JOIN resident_grants g ON g.id=h.grant_id
            WHERE h.resident_session_id=p.session_id AND h.status='active' AND h.checks < $2
              AND g.revoked_at IS NULL AND (g.expires_at IS NULL OR g.expires_at > now())
        )
        FROM resident_profile p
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
