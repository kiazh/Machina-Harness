"""Human-gated self-improvement proposals (Activity > RSI panel).

The agent writes improvement candidates into ``rsi_proposals``; nothing runs
until a human accepts one from the Activity > RSI panel. Accept schedules the
proposal; the next launch drains the schedule, spawning one apply subagent per
scheduled proposal through the ordinary orchestrator (so every actual edit
still passes the permission broker). Decline discards it. Each applied proposal
records the ``rsi_revision`` it produced, which the Versions panel can roll
back through the existing :meth:`GrowthStore.rollback`.

Invariants this module holds:

- No edit happens here. This module only reads/writes proposal rows and asks
  the orchestrator to run an apply task. The edit itself is a normal tool call
  under the broker, exactly like any other agent action.
- ``skill``/``note``/``strategy`` proposals commit as ordinary reversible
  revisions. ``harness`` proposals are marked as trials and carry a self-check
  contract the apply subagent must honor; a failed self-check auto-reverts.
- Bounds: titles, rationale and diffs are length-capped at the store boundary;
  the pending list is bounded; declined/applied rows are pruned past a cap.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

MAX_TITLE = 160
MAX_RATIONALE = 2_000
MAX_DIFF = 40_000
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_PENDING = 64
MAX_HISTORY = 200
KINDS = frozenset({"skill", "note", "strategy", "harness"})

# The apply subagent is a normal delegated worker. Its task text carries the
# full contract: what to change, the proposed body, and — for harness edits —
# the self-check-and-revert requirement.
_APPLY_AGENT = "worker"


def _clip(value: Any, limit: int) -> str:
    text = "" if value is None else str(value)
    return text[:limit]


def _decode(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _row(record: Any) -> dict[str, Any]:
    data = dict(record)
    data["id"] = str(data["id"])
    if data.get("source_session_id") is not None:
        data["source_session_id"] = str(data["source_session_id"])
    data["payload"] = _decode(data.get("payload")) or {}
    for key in ("created_at", "decided_at", "applied_at"):
        value = data.get(key)
        if isinstance(value, datetime):
            data[key] = value.isoformat()
    return data


class ProposalStore:
    """CRUD and lifecycle for human-gated RSI proposals."""

    def __init__(self, database=None):
        self._database = database

    @property
    def db(self):
        if self._database is not None:
            return self._database
        from machina.db.connection import database

        return database

    async def _ensure_agent(self, conn, agent_id: str) -> None:
        # The FK target must exist before a proposal can reference it. The
        # growth row is created lazily elsewhere; mirror that here so a
        # proposal written before any turn still lands.
        from machina.memory.growth import growth_store

        await growth_store._ensure(conn, agent_id)  # noqa: SLF001 — shared owner lock

    async def create(
        self,
        agent_id: str,
        *,
        kind: str,
        title: str,
        rationale: str = "",
        payload: dict[str, Any] | None = None,
        diff: str = "",
        origin: str = "turn",
        source_session_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        if origin not in ("turn", "autonomous"):
            raise ValueError("origin must be 'turn' or 'autonomous'")
        title = _clip(title, MAX_TITLE).strip()
        if not title:
            raise ValueError("title is required")
        encoded = json.dumps(payload or {})
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("payload too large")
        proposal_id = uuid.uuid4()
        async with self.db.acquire() as conn, conn.transaction():
            await self._ensure_agent(conn, agent_id)
            await conn.execute(
                "INSERT INTO rsi_proposals "
                "(id, agent_id, kind, title, rationale, payload, diff, origin, source_session_id) "
                "VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9)",
                proposal_id,
                agent_id,
                kind,
                title,
                _clip(rationale, MAX_RATIONALE),
                encoded,
                _clip(diff, MAX_DIFF),
                origin,
                source_session_id,
            )
            await self._prune(conn, agent_id)
            record = await conn.fetchrow("SELECT * FROM rsi_proposals WHERE id=$1", proposal_id)
        return _row(record)

    async def _prune(self, conn, agent_id: str) -> None:
        # Keep the pending list bounded (oldest pending beyond the cap is
        # dropped) and keep finished history bounded separately.
        await conn.execute(
            "DELETE FROM rsi_proposals WHERE id IN ("
            "  SELECT id FROM rsi_proposals WHERE agent_id=$1 AND status='pending' "
            "  ORDER BY created_at DESC OFFSET $2)",
            agent_id,
            MAX_PENDING,
        )
        await conn.execute(
            "DELETE FROM rsi_proposals WHERE id IN ("
            "  SELECT id FROM rsi_proposals WHERE agent_id=$1 "
            "  AND status IN ('applied','declined','failed') "
            "  ORDER BY COALESCE(applied_at, decided_at, created_at) DESC OFFSET $2)",
            agent_id,
            MAX_HISTORY,
        )

    async def list(self, agent_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
        async with self.db.acquire() as conn:
            if status:
                rows = await conn.fetch(
                    "SELECT * FROM rsi_proposals WHERE agent_id=$1 AND status=$2 "
                    "ORDER BY created_at DESC LIMIT $3",
                    agent_id,
                    status,
                    MAX_PENDING + MAX_HISTORY,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM rsi_proposals WHERE agent_id=$1 "
                    "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'scheduled' THEN 1 "
                    "WHEN 'applying' THEN 2 ELSE 3 END, created_at DESC LIMIT $2",
                    agent_id,
                    MAX_PENDING + MAX_HISTORY,
                )
        return [_row(record) for record in rows]

    async def accept(self, agent_id: str, proposal_id: uuid.UUID) -> dict[str, Any] | None:
        """Schedule a pending proposal for apply on next launch (idempotent)."""
        async with self.db.acquire() as conn, conn.transaction():
            record = await conn.fetchrow(
                "UPDATE rsi_proposals SET status='scheduled', decided_at=now() "
                "WHERE id=$1 AND agent_id=$2 AND status='pending' RETURNING *",
                proposal_id,
                agent_id,
            )
        return _row(record) if record else None

    async def decline(self, agent_id: str, proposal_id: uuid.UUID) -> bool:
        async with self.db.acquire() as conn, conn.transaction():
            record = await conn.fetchrow(
                "UPDATE rsi_proposals SET status='declined', decided_at=now() "
                "WHERE id=$1 AND agent_id=$2 AND status IN ('pending','scheduled') RETURNING id",
                proposal_id,
                agent_id,
            )
        return record is not None

    async def scheduled(self, agent_id: str) -> list[dict[str, Any]]:
        async with self.db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM rsi_proposals WHERE agent_id=$1 AND status='scheduled' "
                "ORDER BY created_at",
                agent_id,
            )
        return [_row(record) for record in rows]

    async def _claim_for_apply(self, agent_id: str, proposal_id: uuid.UUID) -> dict | None:
        """Flip exactly one scheduled proposal to 'applying' (crash-safe once)."""
        async with self.db.acquire() as conn, conn.transaction():
            record = await conn.fetchrow(
                "UPDATE rsi_proposals SET status='applying' "
                "WHERE id=$1 AND agent_id=$2 AND status='scheduled' RETURNING *",
                proposal_id,
                agent_id,
            )
        return _row(record) if record else None

    async def _finish_apply(
        self,
        agent_id: str,
        proposal_id: uuid.UUID,
        *,
        ok: bool,
        revision: int | None = None,
        error: str = "",
    ) -> None:
        async with self.db.acquire() as conn, conn.transaction():
            await conn.execute(
                "UPDATE rsi_proposals SET status=$3, applied_revision=$4, error=$5, applied_at=now() "
                "WHERE id=$1 AND agent_id=$2 AND status='applying'",
                proposal_id,
                agent_id,
                "applied" if ok else "failed",
                revision,
                _clip(error, MAX_RATIONALE),
            )

    def _apply_task(self, proposal: dict[str, Any]) -> str:
        """The contract text handed to the apply subagent."""
        payload = proposal.get("payload") or {}
        lines = [
            "You are applying a human-accepted self-improvement proposal.",
            f"Kind: {proposal['kind']}",
            f"Title: {proposal['title']}",
        ]
        if proposal.get("rationale"):
            lines.append(f"Rationale: {proposal['rationale']}")
        if payload.get("target"):
            lines.append(f"Target: {payload['target']}")
        if payload.get("instruction"):
            lines.append(f"Instruction: {payload['instruction']}")
        if proposal.get("diff"):
            lines.append("Proposed change:\n" + proposal["diff"])
        lines.append(
            "Make exactly this change through the normal file/skill tools. "
            "Verify the result before reporting success."
        )
        if proposal["kind"] == "harness":
            lines.append(
                "This edits the harness itself. After the change, run a self-check: "
                "confirm the harness still starts a turn, lists tools, and can roll back. "
                "If the self-check fails, revert the change and report failure. Do not "
                "leave the harness in a state where it cannot show this panel."
            )
        return "\n".join(lines)

    async def drain_scheduled(self, agent_id: str) -> list[dict[str, Any]]:
        """Launch-time apply: one subagent per scheduled proposal, in order.

        Returns a per-proposal outcome list. Called once early on launch, after
        the database is ready and before the resident heartbeat starts, so an
        accepted proposal "takes place on next launch" as specified.
        """
        from machina.memory.rsi import enabled as rsi_enabled

        results: list[dict[str, Any]] = []
        for proposal in await self.scheduled(agent_id):
            claimed = await self._claim_for_apply(agent_id, uuid.UUID(proposal["id"]))
            if not claimed:
                continue
            revision: int | None = None
            error = ""
            ok = False
            # Harness self-edits are guarded: snapshot the source first, run a
            # fresh-interpreter self-check after, and revert if it breaks the
            # loop. Non-harness kinds skip this (they touch no harness source).
            is_harness = claimed["kind"] == "harness"
            snapshot = None
            if is_harness:
                from machina.memory.harness_guard import HarnessSnapshot

                snapshot = HarnessSnapshot.capture()
            try:
                from machina.core.orchestrator import orchestrator

                run = await orchestrator.run_sequential(
                    [(_APPLY_AGENT, self._apply_task(claimed))],
                    parent_session_id=None,
                )
                outcome = run[0] if run else None
                if isinstance(outcome, BaseException):
                    error = f"{type(outcome).__name__}: {outcome}"
                else:
                    status = getattr(outcome, "status", None) or (
                        outcome.get("status") if isinstance(outcome, dict) else None
                    )
                    # Only a fully completed apply counts. A paused approval
                    # ('waiting_approval') or an error leaves the proposal
                    # unapplied so it can be retried or re-accepted.
                    ok = status == "complete"
                    if not ok:
                        error = (
                            "apply paused for approval; re-run to finish"
                            if status == "waiting_approval"
                            else "apply subagent did not complete the change"
                        )
                # Guard harness edits with the shadow self-check-and-revert.
                if ok and is_harness and snapshot is not None:
                    from machina.memory.harness_guard import selfcheck

                    passed, detail = selfcheck()
                    if not passed:
                        reverted = snapshot.revert()
                        ok = False
                        error = (
                            "harness self-check failed; reverted "
                            f"{len(reverted)} file(s): {detail}"
                        )
                # Record a revision so the Versions panel can roll back. For
                # weight-free kinds this snapshots current notes/policy as the
                # accepted checkpoint; harness/skill edits are reversible via it
                # plus the workspace change history.
                if ok and rsi_enabled():
                    revision = await self._checkpoint_applied(agent_id, claimed)
            except Exception as exc:  # pragma: no cover - defensive launch guard
                error = f"{type(exc).__name__}: {exc}"
                ok = False
                if is_harness and snapshot is not None:
                    try:
                        snapshot.revert()
                    except Exception:  # pragma: no cover
                        pass
            await self._finish_apply(
                agent_id,
                uuid.UUID(claimed["id"]),
                ok=ok,
                revision=revision,
                error=error,
            )
            results.append(
                {"id": claimed["id"], "title": claimed["title"], "ok": ok, "error": error}
            )
        return results

    async def _open_titles(self, agent_id: str) -> set[str]:
        """Titles of proposals that are still pending/scheduled or recently
        decided, so the autonomous proposer never re-files the same idea."""
        async with self.db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT title FROM rsi_proposals WHERE agent_id=$1 "
                "AND (status IN ('pending','scheduled','applying') "
                "     OR created_at > now() - interval '7 days')",
                agent_id,
            )
        return {str(row["title"]) for row in rows}

    async def propose_autonomous(self, agent_id: str, *, max_new: int = 2) -> list[dict[str, Any]]:
        """Deterministically mine recent RSI outcomes for improvement signals.

        No model call. Reads the per-domain ``tool_failures`` the RSI aggregate
        already computes and files a bounded number of 'skill' proposals for
        tools that fail repeatedly in a domain. Idempotent: an idea already
        pending, scheduled, or filed in the last week is skipped. Nothing is
        applied — each proposal still waits for a human in Activity > RSI.
        """
        from machina.memory.rsi import enabled as rsi_enabled

        if not rsi_enabled():
            return []
        async with self.db.acquire() as conn:
            profile = await conn.fetchrow(
                "SELECT metrics FROM rsi_profiles WHERE agent_id=$1", agent_id
            )
        if profile is None:
            return []
        metrics = _decode(profile["metrics"]) or {}
        domains = metrics.get("domains", {})
        if not isinstance(domains, dict):
            return []
        # Rank (domain, tool) by failure count; a tool must fail at least twice
        # in a domain with enough observations to be worth a proposal.
        candidates: list[tuple[int, str, str]] = []
        for domain, payload in domains.items():
            if not isinstance(payload, dict):
                continue
            if int(payload.get("observations", 0)) < 3:
                continue
            failures = payload.get("tool_failures", {})
            if not isinstance(failures, dict):
                continue
            for tool, count in failures.items():
                if isinstance(count, int) and count >= 2 and isinstance(tool, str):
                    candidates.append((count, str(domain), tool))
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))

        # Second signal: contrast the strategies actually tried in a domain
        # (Harness²-style, but read from past executions — no token spend). If
        # one observed strategy clearly beat another, propose adopting it.
        from machina.memory.rsi import strategy_contrast

        strategy_signals: list[tuple[float, str, dict]] = []
        for domain, payload in domains.items():
            if not isinstance(payload, dict):
                continue
            if int(payload.get("observations", 0)) < 4:
                continue
            contrast = strategy_contrast(payload)
            if contrast is not None:
                # Rank by how large and how low-scoring the gap is: a big spread
                # where the worst option is genuinely poor is the best evidence.
                strategy_signals.append((-contrast["spread"], str(domain), contrast))
        strategy_signals.sort(key=lambda item: (item[0], item[1]))

        if not candidates and not strategy_signals:
            return []

        seen = await self._open_titles(agent_id)
        created: list[dict[str, Any]] = []
        for count, domain, tool in candidates:
            if len(created) >= max_new:
                break
            title = f"Harden {tool} use in {domain} tasks"
            if title in seen:
                continue
            rationale = (
                f"{tool} failed {count} times in recent {domain} work. Consider a "
                f"skill or strategy note that adds a precondition check or a single "
                f"retry before relying on {tool}, so repeat failures stop recurring."
            )
            try:
                proposal = await self.create(
                    agent_id,
                    kind="strategy",
                    title=title,
                    rationale=rationale,
                    payload={
                        "target": f"strategy:{domain}",
                        "instruction": (
                            f"Add guidance for {domain} tasks on using {tool} more "
                            f"reliably (precondition check or one retry)."
                        ),
                        "signal": {"domain": domain, "tool": tool, "failures": count},
                    },
                    origin="autonomous",
                )
            except ValueError:
                continue
            seen.add(title)
            created.append(proposal)

        for _rank, domain, contrast in strategy_signals:
            if len(created) >= max_new:
                break
            best = contrast["best"]
            worst = contrast["worst"]
            title = f"Prefer the '{best}' strategy for {domain} tasks"
            if title in seen:
                continue
            rationale = (
                f"Across past {domain} work, the '{best}' strategy outscored "
                f"'{worst}' (observed weights {contrast['best_weight']} vs "
                f"{contrast['worst_weight']}, a {contrast['spread']} gap). The "
                f"evidence is from executions that already happened; consider "
                f"defaulting {domain} tasks to '{best}'."
            )
            try:
                proposal = await self.create(
                    agent_id,
                    kind="strategy",
                    title=title,
                    rationale=rationale,
                    payload={
                        "target": f"strategy:{domain}",
                        "instruction": (
                            f"Default {domain} tasks to the '{best}' strategy; it "
                            f"has the best observed outcomes in this domain."
                        ),
                        "signal": {"domain": domain, "contrast": contrast},
                    },
                    origin="autonomous",
                )
            except ValueError:
                continue
            seen.add(title)
            created.append(proposal)
        return created

    async def _checkpoint_applied(self, agent_id: str, proposal: dict[str, Any]) -> int | None:
        from machina.memory import rsi

        async with self.db.acquire() as conn, conn.transaction():
            current = await conn.fetchrow(
                "SELECT notes, policy FROM agent_growth WHERE agent_id=$1 FOR UPDATE",
                agent_id,
            )
            if current is None:
                return None
            if not await rsi.should_checkpoint(conn, agent_id):
                return None
            state = {"notes": _decode(current["notes"]), "policy": _decode(current["policy"])}
            # Harness edits are trials (self-check gated); others commit stable.
            origin = "agent" if proposal["kind"] == "harness" else "human"
            return await rsi.checkpoint(
                conn,
                agent_id,
                state,
                state,
                reason=f"proposal:{proposal['kind']}",
                origin=origin,
            )


proposal_store = ProposalStore()

__all__ = ["ProposalStore", "proposal_store"]
