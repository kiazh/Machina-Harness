"""Routing stays deterministic in random, awkward real-world workspaces."""

from __future__ import annotations

import json
import random
from pathlib import Path

from machina.core.capability_router import route_prompt

PLAYBOOKS = (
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
)

_PROMPTS = {
    "bug-fix": "Fix the failing test in {path}",
    "feature": "Add a slugify helper to {path} and add tests",
    "refactor": "Refactor the duplicated discount logic in {path}",
    "perf": "Make sum_squares in {path} much faster without changing its result",
    "review": "Review {path} for correctness and write review.md",
    "research": "Research the release code in {dir}/docs and cite the source path",
    "explore": "Explore {dir} and write explore.md with the call flow",
    "complex": "In {path}, add restock and fix the negative stock bug; add a regression test",
    "design": "Build a landing page for a coffee shop in {dir}; verify it in a browser",
    "web": "Visit http://127.0.0.1:8000/product.html and extract the price",
}


def _random_workspace(root: Path, rng: random.Random) -> Path:
    names = [
        "rändom project",
        "with spaces",
        "café-Ünicode",
        f"seed-{rng.randrange(10_000)}",
    ]
    path = root
    for name in rng.sample(names, k=2):
        path = path / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("# Random workspace\n", encoding="utf-8")
    (path / "docs").mkdir(exist_ok=True)
    (path / "docs" / "beta.md").write_text("Release: ORBIT-274\n", encoding="utf-8")
    (path / "src.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    return path


def test_all_playbooks_route_in_random_awkward_paths(tmp_path: Path) -> None:
    rng = random.Random(20261212)
    workspace = _random_workspace(tmp_path, rng)
    outputs = []
    for playbook in PLAYBOOKS:
        prompt = _PROMPTS[playbook].format(path=workspace / "src.py", dir=workspace)
        route = route_prompt(prompt)
        assert route.playbook == playbook, (playbook, route.playbook, prompt)
        assert route.tools, playbook
        assert route.ambiguous is False, (playbook, route.clarify)
        assert route.confidence >= 0.5, (playbook, route.confidence)
        outputs.append({"playbook": playbook, "route": route.to_dict()})
    assert len(outputs) == len(PLAYBOOKS)
    json.dumps(outputs)


def test_plain_read_in_random_workspace_gets_no_playbook(tmp_path: Path) -> None:
    workspace = _random_workspace(tmp_path, random.Random(7))
    route = route_prompt(f"Read {workspace / 'README.md'} and summarize it")
    assert route.playbook == ""
    assert route.scope == "read-only"
    assert "read_file" in route.tools
    assert "write_file" not in route.tools


def test_ambiguous_short_prompt_stays_ambiguous_with_a_path(tmp_path: Path) -> None:
    workspace = _random_workspace(tmp_path, random.Random(99))
    route = route_prompt(f"fix it in {workspace}")
    assert route.ambiguous is True
    assert route.playbook == ""
    assert route.tools == ()
