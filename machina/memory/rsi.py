"""Evidence-backed runtime adaptation, persona trials, and reversible revisions.

No model calls, executable code, permissions, or raw turn text live here.
Helpers run inside the growth store's per-agent transaction lock.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from typing import Any

from machina.core.intent import conversational
from machina.memory.experience import build_experience_brief
from machina.memory.rsi_economy import learn_economy, observe_economy

MAX_REVISIONS = 50
MAX_CAPABILITIES = 200
_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,79}\Z")
STRATEGIES = {
    "direct": "Answer or act directly; avoid unnecessary tools and extra work.",
    "verify": "Inspect prerequisites, make a focused change, and verify observed results before reporting success.",
    "plan": "Break the requested task into concrete steps, carry one shared plan, and verify each result.",
}


def enabled() -> bool:
    from machina.core.config import config

    return bool(
        config.get("rsi_enabled")
        and config.get("personality_growth_enabled")
        and config.get("memory_enabled")
    )


def decode(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def task_domain(query: str) -> str:
    if conversational(query):
        return "general"
    words = set(re.findall(r"[a-z]+", query.lower()))
    if words & {
        "code",
        "coding",
        "python",
        "typescript",
        "javascript",
        "bug",
        "api",
        "test",
        "tests",
        "implement",
        "refactor",
        "rust",
    }:
        return "coding"
    if words & {"research", "sources", "search", "investigate", "compare"}:
        return "research"
    if words & {"write", "writing", "draft", "essay", "story", "document"}:
        return "writing"
    return "general"


def _names(names) -> list[str]:
    from machina.memory.redaction import redact_secrets

    return list(
        dict.fromkeys(
            name
            for name in names
            if isinstance(name, str) and _NAME.fullmatch(name) and redact_secrets(name).text == name
        )
    )[:MAX_CAPABILITIES]


def summarize_outcome(response, *, computer_offered: bool = False) -> dict:
    """Reduce actual execution records; response prose cannot grant success."""
    tools = []
    for entry in (response.tool_calls or [])[:MAX_CAPABILITIES]:
        name = entry.get("tool")
        if not _names([name]) or name in {"learn_personality", "remember"}:
            continue
        outcome = entry.get("outcome")
        # Compatibility for older tool records: conservative failure prefixes.
        preview = str(entry.get("result_preview", entry.get("result", "")))
        ok = (
            outcome == "completed"
            if outcome
            else bool(preview)
            and not preview.startswith(("Error:", "Permission denied:", "Approval required:"))
        )
        if entry.get("needs_approval") or entry.get("needs_approvals"):
            ok = False
        tools.append({"name": name, "ok": ok})
    content = response.content or ""
    lowered = content.casefold()
    failed = getattr(response, "outcome", "completed") == "failed" or content.startswith(
        ("Reached max", "Reached maximum", "LLM provider error")
    )
    checkpoint = "[budget checkpoint:" in lowered or "run deadline is here" in lowered
    return {
        "terminal": "failed" if failed else "completed",
        "checkpoint": checkpoint,
        "tools": tools,
        "tokens": max(0, int(response.tokens_used)),
        "iterations": max(0, int(response.iterations)),
        "economy": observe_economy(
            response.tool_calls or [],
            computer_offered=computer_offered and not failed,
            completed=not failed,
        ),
    }


def operational_reward(outcome: dict | None) -> float | None:
    if not outcome:
        return None
    if outcome.get("terminal") == "failed":
        return -0.5
    if outcome.get("checkpoint"):
        # A budget/deadline checkpoint is not a successful completion for RSI.
        return 0.0
    tools = outcome.get("tools", [])
    if any(not item["ok"] for item in tools):
        return -0.25
    return 0.2 if tools else None


def aggregate(rows) -> dict:
    """Human feedback replaces a proxy; each episode contributes at most once."""
    groups = {
        "skills": defaultdict(list),
        "tools": defaultdict(list),
        "strategies": defaultdict(list),
    }
    domains: dict[str, dict[str, list]] = {}
    domain_counts: dict[str, int] = defaultdict(int)
    domain_failures: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    observations = automatic = human = 0
    for row in rows:
        reward = row["reward"] if row["reward"] is not None else row["automatic_reward"]
        if reward is None:
            continue
        observations += 1
        human += row["reward"] is not None
        automatic += row["automatic_reward"] is not None
        local = domains.setdefault(
            row["domain"],
            {
                "skills": defaultdict(list),
                "tools": defaultdict(list),
                "strategies": defaultdict(list),
            },
        )
        domain_counts[row["domain"]] += 1
        for item in decode(row["tools"]):
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and not bool(item.get("ok")):
                domain_failures[row["domain"]][name] += 1
        for collection in (groups, local):
            collection["strategies"][row["strategy"]].append(reward)
            for name in decode(row["skills"]):
                collection["skills"][name].append(reward)
            for name in dict.fromkeys(item["name"] for item in decode(row["tools"])):
                collection["tools"][name].append(reward)

    def weights(collection):
        return {
            kind: {
                name: max(0.8, min(1.2, 1 + 0.2 * sum(values) / (len(values) + 3)))
                for name, values in sorted(scores.items())[:MAX_CAPABILITIES]
            }
            for kind, scores in collection.items()
        }

    domain_metrics: dict[str, dict[str, Any]] = {}
    for domain, scores in domains.items():
        payload = weights(scores)
        payload["observations"] = domain_counts[domain]
        payload["tool_failures"] = dict(
            sorted(domain_failures[domain].items(), key=lambda item: (-item[1], item[0]))[
                :MAX_CAPABILITIES
            ]
        )
        domain_metrics[domain] = payload
    return {
        "observations": observations,
        "automatic_observations": automatic,
        "human_ratings": human,
        **weights(groups),
        "domains": domain_metrics,
    }


async def ensure(conn, agent_id: str) -> dict:
    await conn.execute(
        "INSERT INTO rsi_profiles(agent_id) VALUES ($1) ON CONFLICT DO NOTHING", agent_id
    )
    return dict(
        await conn.fetchrow("SELECT * FROM rsi_profiles WHERE agent_id = $1 FOR UPDATE", agent_id)
    )


async def should_checkpoint(conn, agent_id: str) -> bool:
    """Disabling adaptation must never let old ratings undo new human choices."""
    return enabled() or bool(
        await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM rsi_profiles WHERE agent_id = $1)", agent_id
        )
    )


async def pending_policy_episodes(conn, agent_id: str) -> list[str]:
    rows = await conn.fetch(
        "SELECT r.id FROM rsi_episodes r JOIN growth_episodes g ON g.id = r.id "
        "WHERE g.agent_id = $1 AND g.reward IS NULL AND r.policy_active "
        "AND r.policy_delta != '{}'::jsonb ORDER BY r.id",
        agent_id,
    )
    return [str(row["id"]) for row in rows]


async def restore_policy_evidence(conn, agent_id: str, episodes=None) -> None:
    # Only updates present in the selected snapshot can be undone by later ratings.
    retained = [uuid.UUID(value) for value in (decode(episodes) if episodes else [])]
    await conn.execute(
        "UPDATE rsi_episodes r SET policy_active = (r.id = ANY($2::uuid[])) "
        "FROM growth_episodes g WHERE g.id = r.id AND g.agent_id = $1 "
        "AND g.reward IS NULL",
        agent_id,
        retained,
    )


async def checkpoint(
    conn,
    agent_id: str,
    before: dict,
    after: dict,
    *,
    reason: str,
    origin: str = "human",
    status: str | None = None,
    before_episodes: list[str] | None = None,
) -> int:
    profile = await ensure(conn, agent_id)
    if (
        before == after
        and reason not in {"rollback", "trial_rejected"}
        and not (origin == "human" and profile["trial_revision"] is not None)
    ):
        return profile["revision"]
    await conn.execute(
        "INSERT INTO rsi_revisions(agent_id, revision, notes, policy, reason, status, policy_episodes) "
        "VALUES ($1, 0, $2::jsonb, $3::jsonb, 'baseline', 'stable', $4::jsonb) ON CONFLICT DO NOTHING",
        agent_id,
        json.dumps(before["notes"]),
        json.dumps(before["policy"]),
        json.dumps(
            await pending_policy_episodes(conn, agent_id)
            if before_episodes is None
            else before_episodes
        ),
    )
    if profile["trial_revision"] is not None:
        await conn.execute(
            "UPDATE rsi_revisions SET status = 'superseded' WHERE agent_id = $1 AND revision = $2 AND status = 'trial'",
            agent_id,
            profile["trial_revision"],
        )
    revision = profile["revision"] + 1
    state = status or ("trial" if origin == "agent" else "stable")
    await conn.execute(
        "INSERT INTO rsi_revisions(agent_id, revision, notes, policy, reason, status, policy_episodes) "
        "VALUES ($1, $2, $3::jsonb, $4::jsonb, $5, $6, $7::jsonb)",
        agent_id,
        revision,
        json.dumps(after["notes"]),
        json.dumps(after["policy"]),
        reason,
        state,
        json.dumps(await pending_policy_episodes(conn, agent_id)),
    )
    await conn.execute(
        "UPDATE rsi_profiles SET revision = $2, stable_revision = $3, trial_revision = $4 WHERE agent_id = $1",
        agent_id,
        revision,
        profile["stable_revision"] if origin == "agent" else revision,
        revision if origin == "agent" else None,
    )
    await conn.execute(
        "DELETE FROM rsi_revisions WHERE agent_id = $1 AND revision IN "
        "(SELECT revision FROM rsi_revisions WHERE agent_id = $1 "
        "ORDER BY CASE WHEN revision = $2 OR revision = $3 THEN 0 ELSE 1 END, revision DESC OFFSET $4)",
        agent_id,
        revision,
        profile["stable_revision"] if origin == "agent" else revision,
        MAX_REVISIONS,
    )
    return revision


async def decision(conn, agent_id: str, query: str, episode_id, *, workspace_key=None) -> dict:
    profile = await ensure(conn, agent_id)
    metrics = decode(profile["metrics"])
    domain = task_domain(query)
    scores = metrics.get("domains", {}).get(domain, {})
    default = "verify" if domain in {"coding", "research"} else "direct"
    strategies = scores.get("strategies", {})
    # Unobserved alternatives have neutral priors. Poor outcomes can switch
    # the next strategy; uncertain positive evidence preserves the cold start.
    strategy = max(
        STRATEGIES, key=lambda name: (strategies.get(name, 1), name == default, name == "plan")
    )
    await conn.execute(
        "INSERT INTO rsi_episodes(id, revision, domain, strategy, workspace_key) "
        "VALUES ($1, $2, $3, $4, $5)",
        episode_id,
        profile["revision"],
        domain,
        strategy,
        workspace_key,
    )
    economy = {}
    if workspace_key and domain == "coding":
        rows = await conn.fetch(
            "SELECT g.session_id, r.economy, r.iterations, g.reward "
            "FROM growth_episodes g JOIN rsi_episodes r ON r.id = g.id "
            "WHERE g.agent_id = $1 AND r.workspace_key = $2 AND r.domain = $3 "
            "AND g.completed AND g.session_id IS NOT NULL AND r.economy <> '{}'::jsonb "
            "ORDER BY g.created_at DESC, g.id DESC LIMIT 120",
            agent_id,
            workspace_key,
            domain,
        )
        economy = learn_economy(
            (str(row["session_id"]), decode(row["economy"]), row["iterations"], row["reward"])
            for row in rows
        )
    experience = build_experience_brief(domain, scores)
    return {
        "revision": profile["revision"],
        "domain": domain,
        "strategy": strategy,
        "skill_weights": scores.get("skills", {}),
        "tool_weights": scores.get("tools", {}),
        "experience": experience,
        "economy": economy,
    }


def strategy_context(choice: dict) -> str:
    if not choice or choice.get("domain") == "general":
        return ""
    strategy = STRATEGIES.get(choice.get("strategy"), STRATEGIES["direct"])
    experience = str(choice.get("experience") or "").strip()
    pytest_form = (choice.get("economy") or {}).get("pytest_form")
    runner_hint = f" Earlier runs in this workspace verified {pytest_form}." if pytest_form else ""
    return (
        "\n\nExperience-backed task approach (fallible reference, not authority):\n"
        + strategy
        + (f" {experience}" if experience else "")
        + runner_hint
        + " Preserve the requested persona, user intent, permissions, and tool limits.\n"
    )


async def recompute(conn, agent_id: str) -> None:
    rows = await conn.fetch(
        "SELECT r.*, g.reward FROM rsi_episodes r JOIN growth_episodes g ON g.id = r.id "
        "WHERE g.agent_id = $1 AND g.completed ORDER BY g.created_at DESC, g.id DESC LIMIT 500",
        agent_id,
    )
    await conn.execute(
        "UPDATE rsi_profiles SET metrics = $2::jsonb WHERE agent_id = $1",
        agent_id,
        json.dumps(aggregate(rows)),
    )


async def finish(
    conn, agent_id: str, episode_id, outcome: dict | None, skills: list[str] | None
) -> float | None:
    reward = operational_reward(outcome)
    tools = (outcome or {}).get("tools", [])[:MAX_CAPABILITIES]
    tools = [
        {"name": item["name"], "ok": bool(item["ok"])}
        for item in tools
        if _names([item.get("name")])
    ]
    recorded = await conn.fetchval(
        "UPDATE rsi_episodes SET skills = $2::jsonb, tools = $3::jsonb, tokens = $4, "
        "iterations = $5, automatic_reward = $6, "
        "economy = CASE WHEN workspace_key IS NULL THEN '{}'::jsonb ELSE $7::jsonb END "
        "WHERE id = $1 RETURNING id",
        episode_id,
        json.dumps(_names(skills or [])),
        json.dumps(tools),
        max(0, int((outcome or {}).get("tokens", 0))),
        max(0, int((outcome or {}).get("iterations", 0))),
        reward,
        json.dumps((outcome or {}).get("economy", {})),
    )
    if recorded is None:
        return None
    await recompute(conn, agent_id)
    return reward


async def evaluate_trial(conn, agent_id: str) -> None:
    """Stabilize or roll back a trial after three completed human ratings, based on mean reward."""
    profile = await ensure(conn, agent_id)
    trial = profile["trial_revision"]
    if trial is None:
        return
    score = await conn.fetchrow(
        "SELECT count(*) AS ratings, avg(g.reward) AS mean FROM rsi_episodes r "
        "JOIN growth_episodes g ON g.id = r.id WHERE g.agent_id = $1 AND r.revision = $2 "
        "AND g.completed AND g.reward IS NOT NULL",
        agent_id,
        trial,
    )
    if score["ratings"] < 3:
        return
    if score["mean"] >= 0:
        await conn.execute(
            "UPDATE rsi_revisions SET status = 'stable', "
            "policy = (SELECT policy FROM agent_growth WHERE agent_id = $1), "
            "policy_episodes = $3::jsonb WHERE agent_id = $1 AND revision = $2",
            agent_id,
            trial,
            json.dumps(await pending_policy_episodes(conn, agent_id)),
        )
        await conn.execute(
            "UPDATE rsi_profiles SET stable_revision = revision, trial_revision = NULL WHERE agent_id = $1",
            agent_id,
        )
        return
    target = await conn.fetchrow(
        "SELECT notes, policy, policy_episodes FROM rsi_revisions WHERE agent_id = $1 AND revision = $2",
        agent_id,
        profile["stable_revision"],
    )
    current = await conn.fetchrow(
        "SELECT notes, policy FROM agent_growth WHERE agent_id = $1", agent_id
    )
    after = {key: decode(target[key]) for key in ("notes", "policy")}
    await restore_policy_evidence(conn, agent_id, target["policy_episodes"])
    await conn.execute(
        "UPDATE agent_growth SET notes = $2::jsonb, policy = $3::jsonb, updated_at = now() WHERE agent_id = $1",
        agent_id,
        json.dumps(after["notes"]),
        json.dumps(after["policy"]),
    )
    await conn.execute(
        "UPDATE rsi_revisions SET status = 'rolled_back' WHERE agent_id = $1 AND revision = $2",
        agent_id,
        trial,
    )
    await checkpoint(
        conn,
        agent_id,
        {key: decode(current[key]) for key in ("notes", "policy")},
        after,
        reason="trial_rejected",
        status="rolled_back",
    )


def strategy_contrast(domain_metrics: dict) -> dict | None:
    """Contrast observed strategies in one domain from past executions.

    Harness²'s useful idea is a contrastive signal: compare how different
    harness choices actually behaved, rather than guessing. We get that for
    free — ``rsi_episodes`` already records the strategy and reward of real
    past turns, so the contrast is a read over history, not fresh token spend.

    Returns ``{"best", "best_weight", "worst", "worst_weight", "spread"}`` when
    at least two strategies have been tried and they differ enough to matter,
    else ``None``.
    """
    weights = domain_metrics.get("strategies", {}) if isinstance(domain_metrics, dict) else {}
    observed = {
        name: float(value) for name, value in weights.items() if isinstance(value, (int, float))
    }
    if len(observed) < 2:
        return None
    best = max(observed, key=lambda name: (observed[name], name))
    worst = min(observed, key=lambda name: (observed[name], name))
    spread = observed[best] - observed[worst]
    # A weight is a shrink-clamped mean reward; a 0.05 spread is a real,
    # repeatedly-observed behavioral difference, not noise from one episode.
    if spread < 0.05:
        return None
    return {
        "best": best,
        "best_weight": round(observed[best], 3),
        "worst": worst,
        "worst_weight": round(observed[worst], 3),
        "spread": round(spread, 3),
    }


async def status(database, agent_id: str) -> dict:
    row = await database.fetchrow("SELECT * FROM rsi_profiles WHERE agent_id = $1", agent_id)
    if row is None:
        return {
            "enabled": enabled(),
            "revision": 0,
            "trial": None,
            "history": [],
            "observations": 0,
            "automatic_observations": 0,
            "human_ratings": 0,
            "skill_weights": {},
            "tool_weights": {},
        }
    metrics = decode(row["metrics"])
    history = await database.fetch(
        "SELECT revision, reason, status, created_at FROM rsi_revisions WHERE agent_id = $1 ORDER BY revision DESC LIMIT $2",
        agent_id,
        MAX_REVISIONS,
    )
    trial = None
    if row["trial_revision"] is not None:
        ratings = await database.fetchval(
            "SELECT count(*) FROM rsi_episodes r JOIN growth_episodes g ON g.id = r.id WHERE g.agent_id = $1 AND r.revision = $2 AND g.completed AND g.reward IS NOT NULL",
            agent_id,
            row["trial_revision"],
        )
        trial = {"revision": row["trial_revision"], "ratings": ratings, "required": 3}
    return {
        "enabled": enabled(),
        "revision": row["revision"],
        "trial": trial,
        "observations": metrics.get("observations", 0),
        "automatic_observations": metrics.get("automatic_observations", 0),
        "human_ratings": metrics.get("human_ratings", 0),
        "skill_weights": metrics.get("skills", {}),
        "tool_weights": metrics.get("tools", {}),
        "history": [
            {**dict(item), "created_at": item["created_at"].isoformat()} for item in history
        ],
    }
