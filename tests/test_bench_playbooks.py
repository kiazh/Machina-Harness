"""The per-playbook benchmark covers every playbook with a routed prompt."""

from __future__ import annotations

from types import SimpleNamespace

from machina.core.context_prompt import repair_protocol_tail
from machina.core.playbooks import PLAYBOOKS, task_playbook_name
from tools.bench_playbooks import BENCH_PLAYBOOKS, _tasks


def test_benchmark_has_one_task_per_playbook_and_the_prompt_routes_there() -> None:
    tasks = _tasks()
    try:
        assert {task.playbook for task in tasks} == BENCH_PLAYBOOKS
        assert len(tasks) == len(BENCH_PLAYBOOKS)
        for task in tasks:
            assert task_playbook_name(task.prompt) == task.playbook, task.playbook
    finally:
        for task in tasks:
            if task.server is not None:
                task.server.shutdown()


def test_every_benchmark_prompt_injects_its_playbook(monkeypatch) -> None:
    # The audit event only proves a name was selected. This proves the text
    # actually reaches the task-critical prompt tail for every playbook.
    monkeypatch.setattr("machina.core.provider.audit_log", lambda *args, **kwargs: None)
    host = SimpleNamespace(delegated=False, _last_triage=None)
    tasks = _tasks()
    try:
        for task in tasks:
            tail = repair_protocol_tail(host, task.prompt)
            assert PLAYBOOKS[task.playbook] in tail, task.playbook
    finally:
        for task in tasks:
            if task.server is not None:
                task.server.shutdown()


def test_benchmark_prompts_do_not_name_the_playbook_or_native_tools() -> None:
    # The whole point is autonomous routing: the task text must not tell the
    # harness which playbook, skill, or deferred tool to use.
    forbidden = ("playbook", "design_extract", "design-taste", "delegate_task", "harness_playbook")
    tasks = _tasks()
    try:
        for task in tasks:
            lowered = task.prompt.lower()
            for name in forbidden:
                assert name not in lowered, f"{task.playbook} prompt names {name!r}"
    finally:
        for task in tasks:
            if task.server is not None:
                task.server.shutdown()


def test_plain_reference_prompt_routes_design_and_taste_without_tool_names() -> None:
    from machina.skills.registry import SkillRegistry
    from machina.skills.workflow import plan_workflow

    prompt = (
        "Build a small landing page for a coffee shop inspired by "
        "https://kiarad.dev/. Deliver index.html, styles.css, script.js, README.md."
    )
    assert "design-taste" not in prompt
    assert "design_extract" not in prompt
    assert task_playbook_name(prompt) == "design"
    registry = SkillRegistry()
    registry.load_all()
    workflow = plan_workflow(prompt, skills=registry)
    assert "design-taste" in [skill.name for skill in workflow.skills]


def test_design_checker_ignores_svg_namespace_inside_a_data_uri() -> None:
    from tools.bench_playbooks import _has_remote_runtime

    html = (
        '<link rel="icon" href="data:image/svg+xml,'
        "%3Csvg xmlns='http://www.w3.org/2000/svg'%3E%3C/svg%3E\">"
    )
    assert _has_remote_runtime(html, "") is False


def test_design_checker_still_rejects_remote_runtime_resources() -> None:
    from tools.bench_playbooks import _has_remote_runtime

    assert _has_remote_runtime('<script src="https://cdn.test/a.js"></script>', "") is True
    assert _has_remote_runtime("", "body{background:url(https://cdn.test/a.png)}") is True
    assert _has_remote_runtime("", '@import url("//cdn.test/a.css");') is True
