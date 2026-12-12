#!/usr/bin/env python3
"""Deterministic self-knowledge benchmark (no model, network, or database).

Measures three things against the prompt brief Machina actually builds for a
self-knowledge question:

1. entity coverage - every live tool, provider, surface, mechanism, playbook,
   mode, tool group, and workflow must be named *and* carry the detail a
   correct answer needs (effects, entry point, semantics, or trigger);
2. a 30-question corpus with required facts - the brief must contain every
   fact and the router must take the self-knowledge path;
3. resident cost - deep-brief and compact-brief characters/tokens.

Run against the current checkout:

    .venv/bin/python compare/self-knowledge/bench_self_knowledge.py --label after

The ``before`` snapshot was produced from the pre-deep-model checkout and is
kept beside this script so the comparison stays reproducible without git
archaeology.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import machina.tools  # noqa: E402,F401 - registers every built-in tool
from machina.core.assembler import get_token_count  # noqa: E402
from machina.core.capability_catalog import (  # noqa: E402
    MECHANISMS,
    SURFACES,
    TOOL_GROUPS,
    WORKFLOWS,
)
from machina.core.capability_router import route_prompt  # noqa: E402
from machina.core.playbooks import PLAYBOOKS  # noqa: E402
from machina.core.provider import PROVIDERS  # noqa: E402
from machina.core.self_knowledge import (  # noqa: E402
    capability_context,
    compact_capability_context,
)
from machina.core.self_query import is_self_knowledge_question  # noqa: E402
from machina.core.session_mode import MODES  # noqa: E402
from machina.tools.base import registry  # noqa: E402

HERE = Path(__file__).resolve().parent

#: Each entry lists facts a correct answer needs. They are short canonical
#: markers, not prose assertions, so the check stays deterministic.
QUESTIONS: tuple[dict[str, object], ...] = (
    {
        "q": "What is Machina?",
        "facts": ["single-operator", "coding agent harness", "PostgreSQL", "shared turn engine"],
    },
    {
        "q": "What can you do?",
        "facts": ["inspect", "edit", "verify", "delegate", "review"],
    },
    {
        "q": "What are your limitations?",
        "facts": ["does not guarantee correctness", "cancellation", "no hosted SLA"],
    },
    {
        "q": "What are your non-goals?",
        "facts": ["sentient", "hosted SLA", "comparative benchmark"],
    },
    {
        "q": "How does your turn lifecycle work?",
        "facts": ["TurnLifecycle", "TurnEngine", "owner token", "approval"],
    },
    {
        "q": "What are your surfaces?",
        "facts": ["A2A", "ACP", "remote host", "MCP server"],
    },
    {
        "q": "What is your terminal UI?",
        "facts": ["pi-tui", "editor", "slash commands", "approval"],
    },
    {
        "q": "What is your CLI?",
        "facts": ["Typer", "machina --help", "headless"],
    },
    {
        "q": "What HTTP endpoints do you expose?",
        "facts": ["/health", "/ready", "/metrics", "/rpc"],
    },
    {
        "q": "How does your MCP server work?",
        "facts": ["machina_chat", "machina_delegate_many", "paused_for_approval"],
    },
    {
        "q": "How does your MCP client work?",
        "facts": ["Streamable HTTP", "stdio", "PKCE", "mcp.json"],
    },
    {
        "q": "What tools do you have?",
        "facts": ["73", "read_file", "terminal", "mcp_call"],
    },
    {
        "q": "Which of your tools can write files?",
        "facts": ["write_file", "edit_file", "fs.write", "plan_write"],
    },
    {
        "q": "What tool effects exist?",
        "facts": ["fs.read", "fs.write", "exec", "net", "rag.write"],
    },
    {
        "q": "Which providers do you support?",
        "facts": ["openrouter", "anthropic", "ollama", "19"],
    },
    {
        "q": "What models do you use?",
        "facts": ["model_inventory", "connected inventory", "context window"],
    },
    {
        "q": "How does routing work?",
        "facts": ["planner", "supervisor", "worker", "utility", "multi_model"],
    },
    {
        "q": "What are your cost tiers?",
        "facts": ["low", "balanced", "high", "cost_tier"],
    },
    {
        "q": "How is your usage counted?",
        "facts": ["cache_read", "usage_basis", "accepted", "llm_usage"],
    },
    {
        "q": "What permission modes do you have?",
        "facts": ["ask", "workspace", "sandbox", "full"],
    },
    {
        "q": "How do your approvals work?",
        "facts": ["digest", "one-shot", "base revision", "permission_approvals"],
    },
    {
        "q": "What does your full mode allow?",
        "facts": ["credential", "destructive", "irreversible", "desktop_confirmation"],
    },
    {
        "q": "How does your memory work?",
        "facts": ["provenance", "memory_digest_max_chars", "forget", "pending"],
    },
    {
        "q": "How does your RAG work?",
        "facts": ["pgvector", "hybrid", "reranker", "index_document"],
    },
    {
        "q": "How does your compaction work?",
        "facts": ["compression_threshold", "compression_target_ratio", "checkpoint", "context_read"],
    },
    {
        "q": "How do your artifacts and reducers work?",
        "facts": ["verbatim", "artifact_read", "head_tail", "store-before-publish"],
    },
    {
        "q": "What are your playbooks?",
        "facts": [
            "bug-fix",
            "feature",
            "refactor",
            "perf",
            "review",
            "research",
            "explore",
            "complex",
            "design",
            "web",
        ],
    },
    {
        "q": "How do your skills work?",
        "facts": ["SKILL.md", "catalog-first", "skill_read", "no permissions"],
    },
    {
        "q": "How does your delegation work?",
        "facts": ["75", "max_delegate_concurrency", "peer_message", "usage ledger"],
    },
    {
        "q": "How do your jobs work?",
        "facts": ["interval", "heartbeat", "UTC", "paused_approval"],
    },
    {
        "q": "How does your OpenSpec planning work?",
        "facts": ["plan_write", "openspec_inspect", "archive", "dependency"],
    },
    {
        "q": "How do your plugins work?",
        "facts": ["out-of-process", "plugin_call", "capabilities", "scrubbed"],
    },
    {
        "q": "How does your external harness interop work?",
        "facts": ["OpenCode", "Codex", "Hermes", "harness_delegate"],
    },
    {
        "q": "How do your install and update work?",
        "facts": ["machina install", "machina update", "pin", "backup"],
    },
    {
        "q": "How is your configuration stored?",
        "facts": ["config.yaml", "MACHINA_", "config_set", "secrets"],
    },
    {
        "q": "Can you change yourself?",
        "facts": ["config_set", "propose_improvement", "must not", "permission"],
    },
    {
        "q": "What must you never do?",
        "facts": ["auth files", "self-grant", "fabricate", "weights"],
    },
    {
        "q": "What are your canonical counts?",
        "facts": ["73 tools", "19 providers", "10 playbooks", "75 agents"],
    },
)


def _session():
    class _Session:
        execution_mode = "ask"

    return _Session()


def _brief() -> str:
    from machina.tools.base import registry as live

    return capability_context(
        _session(),
        tool_names=set(live.visible_tools),
        growth_state="active",
        self_query=True,
    )


def _compact() -> str:
    from machina.tools.base import registry as live

    return compact_capability_context(
        _session(), tool_names=set(live.visible_tools), growth_state="active"
    )


def _line_has(text: str, needle: str) -> bool:
    return any(needle in line for line in text.splitlines())


def _named(kind: str, name: str, text: str) -> bool:
    if kind == "playbook":
        return _line_has(text, f"- {name} —") and _line_has(text, "preferred agent")
    if kind == "workflow":
        return any(
            line.startswith("Workflows:") and f"{name} —" in line
            for line in text.splitlines()
        )
    return name in text


def _detailed(kind: str, name: str, text: str) -> bool:
    """True when the brief explains the entity, not only names it."""
    lines = text.splitlines()
    if kind == "tool":
        return any(line.startswith(f"- `{name}` (effects=") for line in lines)
    if kind == "provider":
        return any(f"`{name}`" in line and "—" in line for line in lines)
    if kind == "surface":
        return any(name in line and "entry:" in line for line in lines)
    if kind == "mechanism":
        return any(line.startswith(f"- {name} —") or f"{name} —" in line for line in lines)
    if kind == "playbook":
        return any(line.startswith(f"- {name} —") and "preferred agent" in line for line in lines)
    if kind == "mode":
        return any(line.startswith(f"- {name} —") and "Mode:" in line for line in lines)
    if kind == "group":
        return any(line.startswith(f"{name} (Tools:") for line in lines)
    if kind == "workflow":
        return any(line.startswith("Workflows:") and f"{name} —" in line for line in lines)
    return name in text


def _coverage(text: str) -> dict[str, object]:
    categories = {
        "tools": list(registry.visible_tools),
        "providers": list(PROVIDERS),
        "surfaces": list(SURFACES),
        "mechanisms": list(MECHANISMS),
        "playbooks": list(PLAYBOOKS),
        "modes": list(MODES),
        "tool_groups": list(TOOL_GROUPS),
        "workflows": list(WORKFLOWS),
    }
    kinds = {
        "tools": "tool",
        "providers": "provider",
        "surfaces": "surface",
        "mechanisms": "mechanism",
        "playbooks": "playbook",
        "modes": "mode",
        "tool_groups": "group",
        "workflows": "workflow",
    }
    result: dict[str, object] = {}
    total = 0
    covered = 0
    for category, names in categories.items():
        kind = kinds[category]
        named = sum(1 for name in names if _named(kind, name, text))
        detailed = sum(1 for name in names if _detailed(kind, name, text))
        total += len(names) * 2
        covered += named + detailed
        result[category] = {
            "count": len(names),
            "named": named,
            "detailed": detailed,
            "name_pct": round(100 * named / len(names), 1) if names else 100.0,
            "detail_pct": round(100 * detailed / len(names), 1) if names else 100.0,
        }
    result["overall"] = {
        "score": round(100 * covered / total, 1) if total else 100.0,
        "named": sum(v["named"] for v in result.values() if isinstance(v, dict)),
        "detailed": sum(v["detailed"] for v in result.values() if isinstance(v, dict)),
        "entities": sum(v["count"] for v in result.values() if isinstance(v, dict)),
    }
    return result


def _questions(text: str) -> dict[str, object]:
    rows = []
    passed = 0
    routed = 0
    for item in QUESTIONS:
        question = str(item["q"])
        facts = [str(fact) for fact in item["facts"]]
        missing = [fact for fact in facts if fact.lower() not in text.lower()]
        is_self = is_self_knowledge_question(question)
        route = route_prompt(question)
        route_ok = is_self and route.self_knowledge and not route.playbook and not route.tools
        routed += int(route_ok)
        ok = route_ok and not missing
        passed += int(ok)
        rows.append(
            {
                "question": question,
                "route_ok": route_ok,
                "missing": missing,
                "pass": ok,
            }
        )
    return {
        "passed": passed,
        "total": len(QUESTIONS),
        "routed": routed,
        "pass_pct": round(100 * passed / len(QUESTIONS), 1),
        "rows": rows,
    }


def measure() -> dict[str, object]:
    text = _brief()
    compact = _compact()
    return {
        "deep_brief": {
            "chars": len(text),
            "tokens": get_token_count(text),
        },
        "compact": {
            "chars": len(compact),
            "tokens": get_token_count(compact),
        },
        "coverage": _coverage(text),
        "questions": _questions(text),
        "brief": text,
    }


def _summary(payload: dict[str, object]) -> str:
    coverage = payload["coverage"]["overall"]
    questions = payload["questions"]
    deep = payload["deep_brief"]
    compact = payload["compact"]
    return (
        f"deep={deep['chars']} chars/{deep['tokens']} tokens "
        f"compact={compact['chars']} chars/{compact['tokens']} tokens "
        f"coverage={coverage['score']}% "
        f"QA={questions['passed']}/{questions['total']} "
        f"routed={questions['routed']}/{questions['total']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", choices=("before", "after"), required=True)
    args = parser.parse_args()
    payload = measure()
    (HERE / f"{args.label}_results.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (HERE / f"{args.label}_brief.txt").write_text(payload["brief"], encoding="utf-8")
    print(_summary(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
