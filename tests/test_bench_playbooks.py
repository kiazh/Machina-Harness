"""The per-playbook benchmark covers every playbook with a routed prompt."""

from __future__ import annotations

from machina.core.playbooks import PLAYBOOKS, task_playbook_name
from tools.bench_playbooks import _tasks


def test_benchmark_has_one_task_per_playbook_and_the_prompt_routes_there() -> None:
    tasks = _tasks()
    try:
        assert {task.playbook for task in tasks} == set(PLAYBOOKS)
        assert len(tasks) == len(PLAYBOOKS)
        for task in tasks:
            assert task_playbook_name(task.prompt) == task.playbook, task.playbook
    finally:
        for task in tasks:
            if task.server is not None:
                task.server.shutdown()
