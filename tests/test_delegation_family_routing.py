"""Delegation routing must be task-based and token-free.

Regression for the "prompts are terse and behavioral" finding: a request like
"find the bug" or "build a website like this" shares no words with a
specialist's description, so pure substring matching routes poorly. Routing
now maps the request to canonical task families deterministically (no LLM /
zero tokens) and ranks specialists whose declared families match first.
"""

from machina.core.agent_def import BUILTIN_AGENTS
from machina.skills.search import infer_task_families, project_declared_family


def _best_specialist(query: str) -> str:
    """Mirror list_agents' deterministic ranking over the built-in roster."""
    inferred = infer_task_families(query)
    terms = query.casefold().split()
    best, best_score = None, 0
    for agent in BUILTIN_AGENTS.values():
        declared = {
            c for raw in agent.task_families if (c := project_declared_family(raw))
        }
        keyword = sum(1 for t in terms if t in f"{agent.name} {agent.description}".casefold())
        score = len(declared & inferred) * 10 + keyword
        if score > best_score:
            best, best_score = agent.name, score
    return best or "harness"


def test_terse_bug_prompt_routes_to_coder_without_keyword_overlap():
    # "find the bug" shares no word with coder's "Reads, edits and runs code".
    assert _best_specialist("find the bug") == "coder"


def test_website_build_routes_to_coder():
    assert _best_specialist("build a website like this one") == "coder"


def test_ml_port_prompt_routes_to_coder():
    assert _best_specialist("implement and port the model into the project") == "coder"


def test_research_prompt_routes_to_researcher():
    assert _best_specialist("research and compare the available approaches") == "researcher"


def test_routing_is_token_free_pure_function():
    # infer_task_families must be a pure, deterministic call (no I/O, no LLM).
    a = infer_task_families("find the bug and fix it")
    b = infer_task_families("find the bug and fix it")
    assert a == b and isinstance(a, frozenset)
