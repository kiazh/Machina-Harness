"""The per-playbook benchmark covers every playbook with a routed prompt."""

from __future__ import annotations

from types import SimpleNamespace

from machina.core.context_prompt import repair_protocol_tail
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
