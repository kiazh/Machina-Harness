"""Plan graph: pure delta merge, change writing, and task rendering."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from uuid import uuid4

import pytest

from machina.plan import core, service
from machina.tools import file as file_tools

SPEC = """## ADDED Requirements
### Requirement: Retain a draft
The editor SHALL retain the draft.
#### Scenario: Restart
- WHEN the editor restarts
- THEN the draft is restored
"""

BASELINE = """# drafts

## Requirements
### Requirement: Show a draft
The editor SHALL show the draft.
#### Scenario: Open
- WHEN the draft is opened
- THEN it is visible
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(file_tools, "_BASE_DIR", tmp_path)
    monkeypatch.setattr(
        "machina.db.connection.db",
        SimpleNamespace(connected=False),
    )
    return tmp_path


def test_task_keys_are_stable_and_titles_must_be_unique():
    first = core.task_key("Add restart coverage")
    assert first == core.task_key("  add   restart coverage ")
    items = core.normalize_tasks(
        [
            {
                "title": "Add restart coverage",
                "detail": "Restore the draft.",
                "acceptance": ["Restart"],
            },
            "Run the focused tests",
        ]
    )
    assert [item["position"] for item in items] == [0, 1]
    rendered = core.render_tasks(items)
    assert "- [ ] Add restart coverage" in rendered
    assert "  Restore the draft." in rendered
    assert "  - Acceptance: Restart" in rendered
    parsed = core.parse_tasks(rendered)
    assert [item["title"] for item in parsed] == ["Add restart coverage", "Run the focused tests"]
    assert parsed[0]["detail"] == "Restore the draft."
    assert parsed[0]["acceptance"] == ["Restart"]
    checked, changed = core.check_task(rendered, "Add restart coverage")
    assert changed and "- [x] Add restart coverage" in checked
    assert "- [ ] Run the focused tests" in checked
    again, changed = core.check_task(checked, "Add restart coverage")
    assert not changed and again == checked

    with pytest.raises(ValueError, match="unique"):
        core.normalize_tasks(["Same", "same"])


def test_apply_delta_adds_and_modifies_preserving_the_baseline():
    merged = core.apply_delta(BASELINE, SPEC)
    assert "Requirement: Show a draft" in merged
    assert "Requirement: Retain a draft" in merged
    assert merged.count("Requirement:") == 2
    assert "The editor SHALL retain the draft." in merged


def test_apply_delta_removes_and_renames():
    delta = """## RENAMED Requirements
- FROM: `### Requirement: Show a draft`
- TO: `### Requirement: Display a draft`
## REMOVED Requirements
### Requirement: Retain a draft
"""
    baseline = (
        BASELINE
        + """
### Requirement: Retain a draft
The editor SHALL retain the draft.
#### Scenario: Restart
- WHEN the editor restarts
- THEN the draft is restored
"""
    )
    merged = core.apply_delta(baseline, delta)
    assert "Requirement: Display a draft" in merged
    assert "Requirement: Show a draft" not in merged
    assert "Requirement: Retain a draft" not in merged


def test_apply_delta_rejects_a_modification_missing_from_the_baseline():
    delta = """## MODIFIED Requirements
### Requirement: Missing
The editor SHALL fail.
#### Scenario: Missing
- WHEN it runs
- THEN it fails
"""
    with pytest.raises(ValueError, match="missing"):
        core.apply_delta(BASELINE, delta)


@pytest.mark.asyncio
async def test_write_change_creates_reviewable_files(workspace):
    result = await service.write_change(
        "plan-work-graph",
        "Plan work graph",
        "## Why\nWork needs a durable plan.",
        summary="A durable plan index.",
        specs={"planning": SPEC},
        tasks=[{"title": "Add the plan tables", "acceptance": ["Schema exists"]}],
        created_by="test",
    )
    assert result["indexed"] is False
    root = workspace / "openspec" / "changes" / "plan-work-graph"
    assert (root / "proposal.md").read_text().startswith("# Plan work graph")
    assert (root / "specs" / "planning" / "spec.md").exists()
    assert "Add the plan tables" in (root / "tasks.md").read_text()
    assert not (root / ".openspec.yaml").exists()


@pytest.mark.asyncio
async def test_write_change_requires_specs_or_an_explicit_opt_out(workspace):
    with pytest.raises(ValueError, match="skip_specs"):
        await service.write_change(
            "no-spec",
            "No spec",
            "## Why\nA direct change.",
            tasks=["Do it"],
        )
    result = await service.write_change(
        "no-spec",
        "No spec",
        "## Why\nA direct change.",
        tasks=["Do it"],
        skip_specs=True,
    )
    assert result["specs"] == []
    assert (workspace / "openspec/changes/no-spec/.openspec.yaml").exists()


@pytest.mark.asyncio
async def test_write_change_rejects_invalid_delta_specs(workspace):
    with pytest.raises(ValueError, match="invalid"):
        await service.write_change(
            "bad-spec",
            "Bad spec",
            "## Why\nBad.",
            specs={"planning": "### Requirement: No delta\n"},
            tasks=["Do it"],
        )


def test_apply_delta_creates_a_baseline_when_none_exists():
    merged = core.apply_delta("", SPEC)
    assert "## Requirements" in merged
    assert "Requirement: Retain a draft" in merged
    assert "The editor SHALL retain the draft." in merged


@pytest.mark.asyncio
async def test_plan_list_is_scoped_to_the_chat(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    mine = uuid4()
    other = uuid4()
    await store.ensure_change(str(tmp_path), "mine", "Mine", "", session_id=mine)
    await store.ensure_change(str(tmp_path), "other", "Other", "", session_id=other)
    await store.ensure_change(str(tmp_path), "shared", "Shared", "")

    listed = await store.list_changes(str(tmp_path), session_id=mine)
    assert [change["change_id"] for change in listed] == ["mine"]
    assert len(await store.list_changes(str(tmp_path))) == 3


@pytest.mark.asyncio
async def test_plan_write_scopes_the_change_to_the_current_chat(workspace, monkeypatch):
    from machina.tools import plan as plan_tool
    from machina.tools.agents import current_session_id

    captured: dict[str, object] = {}

    async def write_change(*_args, **kwargs):
        captured.update(kwargs)
        return {"change_id": "plan-work-graph"}

    monkeypatch.setattr(plan_tool.service, "write_change", write_change)
    session_id = uuid4()
    token = current_session_id.set(session_id)
    try:
        await plan_tool.plan_write("plan-work-graph", "Plan work graph", "## Why\nWork.")
    finally:
        current_session_id.reset(token)
    assert captured["session_id"] == session_id


@pytest.mark.asyncio
async def test_plan_store_links_a_goal_and_closes_the_change(
    disposable_postgres, tmp_path, monkeypatch
):
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    change = await store.ensure_change(
        str(tmp_path), "demo-change", "Demo change", "A small change."
    )
    key = core.task_key("Implement the slice")
    await store.sync_tasks(
        change["id"],
        [
            {
                "key": key,
                "title": "Implement the slice",
                "detail": "",
                "acceptance": ["It works"],
                "position": 0,
                "completed": False,
            }
        ],
    )
    listed = await store.list_changes(str(tmp_path))
    assert listed[0]["task_count"] == 1
    assert listed[0]["done_count"] == 0
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "pending"

    with pytest.raises(ValueError, match="approve"):
        await store.start_task(task["id"])

    await store.approve(change["id"])
    await disposable_postgres.execute(
        "INSERT INTO resident_profile (profile_key, paused) VALUES ('default', TRUE) "
        "ON CONFLICT (profile_key) DO UPDATE SET paused = TRUE"
    )
    with pytest.raises(ValueError, match="resume Maki"):
        await store.start_task(task["id"])
    await disposable_postgres.execute(
        "UPDATE resident_profile SET paused = FALSE WHERE profile_key = 'default'"
    )
    goal = await store.start_task(task["id"])
    assert goal["id"]
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "running"
    assert task["goal_id"] == goal["id"]

    worker_id = uuid.uuid4()
    await disposable_postgres.execute(
        "UPDATE resident_goals SET heartbeat_worker_id=$1 WHERE id=$2",
        worker_id,
        goal["id"],
    )
    assert await store.worker_finished(worker_id, "complete") == 1
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "review"

    finished = await store.finish_task(task["id"], evidence="focused tests pass")
    assert finished["remaining"] == 0
    current = await store.get_change(str(tmp_path), "demo-change")
    assert current["status"] == "done"
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "done"
    assert task["evidence"] == "focused tests pass"


@pytest.mark.asyncio
async def test_service_approve_start_finish_and_archive(disposable_postgres, tmp_path, monkeypatch):
    monkeypatch.setattr(file_tools, "_BASE_DIR", tmp_path)
    from machina.plan import store as plan_store

    monkeypatch.setattr(plan_store, "db", disposable_postgres)
    result = await service.write_change(
        "plan-work-graph",
        "Plan work graph",
        "## Why\nWork needs a durable plan.",
        specs={"planning": SPEC},
        tasks=[{"title": "Add the plan tables", "acceptance": ["Schema exists"]}],
    )
    assert result["indexed"] is True, result.get("index_error")
    changes = await service.list_changes()
    assert changes[0]["change_id"] == "plan-work-graph"
    detail = await service.detail("plan-work-graph")
    assert detail["status"] == "draft"
    assert detail["proposal"].startswith("# Plan work graph")
    assert detail["specs"][0]["capability"] == "planning"
    [task] = detail["tasks"]
    assert task["acceptance"] == ["Schema exists"]
    with pytest.raises(ValueError, match="approve"):
        await service.start_task(task["id"])

    approved = await service.approve("plan-work-graph")
    assert approved["status"] == "approved"
    rewritten = await service.write_change(
        "plan-work-graph",
        "Plan work graph",
        "## Why\nWork needs a durable plan, revised.",
        specs={"planning": SPEC},
        tasks=[{"title": "Add the plan tables", "acceptance": ["Schema exists"]}],
    )
    assert rewritten["indexed"] is True
    assert (await service.detail("plan-work-graph"))["status"] == "draft"
    await service.approve("plan-work-graph")
    detail = await service.detail("plan-work-graph")
    task = detail["tasks"][0]
    started = await service.start_task(task["id"])
    assert started["goal"]["id"]
    with pytest.raises(ValueError, match="running"):
        await service.write_change(
            "plan-work-graph",
            "Plan work graph",
            "## Why\nDo not edit a running plan.",
            specs={"planning": SPEC},
            tasks=[{"title": "Add the plan tables"}],
        )
    finished = await service.finish_task(task["id"], evidence="focused tests pass")
    assert finished["change"]["status"] == "done"

    archived = await service.archive("plan-work-graph", confirm=True)
    assert archived["archived"] is True
    assert archived["applied"] == ["planning"]
    assert (tmp_path / "openspec" / "specs" / "planning" / "spec.md").exists()
    assert not (tmp_path / "openspec" / "changes" / "plan-work-graph").exists()
    assert list((tmp_path / "openspec" / "changes" / "archive").iterdir())


@pytest.mark.asyncio
async def test_plan_write_tool_returns_the_change_summary(workspace):
    import json

    from machina.core.exceptions import ToolError
    from machina.tools.plan import plan_write

    payload = json.loads(
        await plan_write(
            "plan-tool",
            "Plan tool",
            "## Why\nWrite from a tool.",
            specs={"planning": SPEC},
            tasks=["Write the file"],
        )
    )
    assert payload["change_id"] == "plan-tool"
    assert payload["indexed"] is False
    assert payload["specs"] == ["planning"]

    with pytest.raises(ToolError, match="skip_specs"):
        await plan_write("no-spec", "No spec", "## Why\nNo delta.", tasks=["Do it"])


def test_task_dependencies_render_and_parse():
    items = core.normalize_tasks(
        [
            {"title": "Add the schema"},
            {
                "title": "Add the store",
                "depends_on": ["Add the schema"],
                "agent": "coder",
                "verify": "pytest -q tests/test_plan.py",
            },
        ]
    )
    parsed = core.parse_tasks(core.render_tasks(items))
    assert parsed[1]["depends_on"] == [items[0]["key"]]
    assert parsed[1]["agent"] == "coder"
    assert parsed[1]["verify"] == "pytest -q tests/test_plan.py"
    with pytest.raises(ValueError, match="cycle"):
        core.normalize_tasks(
            [
                {"title": "A", "depends_on": ["B"]},
                {"title": "B", "depends_on": ["A"]},
            ]
        )


@pytest.mark.asyncio
async def test_plan_task_dependencies_block_start(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    change = await store.ensure_change(str(tmp_path), "dep-change", "Dependencies", "")
    first_key = core.task_key("First")
    second_key = core.task_key("Second")
    await store.sync_tasks(
        change["id"],
        [
            {
                "key": first_key,
                "title": "First",
                "detail": "",
                "acceptance": [],
                "depends_on": [],
                "agent": "harness",
                "verify": "",
                "position": 0,
                "completed": False,
            },
            {
                "key": second_key,
                "title": "Second",
                "detail": "",
                "acceptance": [],
                "depends_on": [first_key],
                "agent": "harness",
                "verify": "",
                "position": 1,
                "completed": False,
            },
        ],
    )
    await store.approve(change["id"])
    tasks = await store.list_tasks(change["id"])
    second = next(task for task in tasks if task["task_key"] == second_key)
    assert second["blocked_by"] == ["First"]
    with pytest.raises(ValueError, match="blocked by"):
        await store.start_task(second["id"])
    first = next(task for task in tasks if task["task_key"] == first_key)
    await store.start_task(first["id"])
    await store.finish_task(first["id"], evidence="first done")
    second = next(
        task for task in await store.list_tasks(change["id"]) if task["task_key"] == second_key
    )
    assert second["dependencies_done"] is True
    goal = await store.start_task(second["id"])
    assert goal["id"]


@pytest.mark.asyncio
async def test_plan_task_cancel_and_retry(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import store
    from machina.resident import store as resident_store

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr(resident_store, "db", disposable_postgres)
    change = await store.ensure_change(str(tmp_path), "cancel-change", "Cancel", "")
    key = core.task_key("Try it")
    await store.sync_tasks(
        change["id"],
        [
            {
                "key": key,
                "title": "Try it",
                "detail": "",
                "acceptance": [],
                "depends_on": [],
                "agent": "harness",
                "verify": "",
                "position": 0,
                "completed": False,
            }
        ],
    )
    await store.approve(change["id"])
    [task] = await store.list_tasks(change["id"])
    goal = await store.start_task(task["id"])
    cancelled = await store.cancel_task(task["id"])
    assert cancelled["status"] == "cancelled"
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "cancelled"
    goal_status = await disposable_postgres.fetchval(
        "SELECT status FROM resident_goals WHERE id=$1", __import__("uuid").UUID(goal["id"])
    )
    assert goal_status == "cancelled"

    await store.retry_task(task["id"])
    [task] = await store.list_tasks(change["id"])
    assert task["status"] == "pending" and task["goal_id"] is None
    retried = await store.start_task(task["id"])
    assert retried["id"] and retried["id"] != goal["id"]


@pytest.mark.asyncio
async def test_publish_issues_records_links(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import service as plan_service
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    change = await store.ensure_change(str(tmp_path), "publish-change", "Publish", "")
    key = core.task_key("Publish me")
    await store.sync_tasks(
        change["id"],
        [
            {
                "key": key,
                "title": "Publish me",
                "detail": "",
                "acceptance": [],
                "depends_on": [],
                "agent": "harness",
                "verify": "",
                "position": 0,
                "completed": False,
            }
        ],
    )
    await store.approve(change["id"])
    [task] = await store.list_tasks(change["id"])
    monkeypatch.setattr(
        plan_service.publish,
        "publish_issues",
        lambda *args, **kwargs: [{"taskId": task["id"], "url": "https://github.com/o/r/issues/1"}],
    )
    result = await plan_service.publish_change("publish-change", workspace_root=str(tmp_path))
    assert result["published"][0]["url"].endswith("/issues/1")
    [task] = await store.list_tasks(change["id"])
    assert task["issue_url"].endswith("/issues/1")


@pytest.mark.asyncio
async def test_plans_are_scoped_by_workspace(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import service as plan_service
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr(file_tools, "_BASE_DIR", tmp_path)
    for index, name in enumerate(("one", "two"), start=1):
        root = tmp_path / name
        change = root / "openspec" / "changes" / "shared"
        change.mkdir(parents=True)
        (change / "proposal.md").write_text(f"# Workspace {index}\n\n## Why\nTest.\n")
        (change / "tasks.md").write_text(f"## Tasks\n\n- [ ] Task {index}\n")
        await plan_service.sync_workspace(workspace_root=root)
    changes = await plan_service.list_changes()
    assert len([change for change in changes if change["change_id"] == "shared"]) == 2
    one = await plan_service.detail("shared", str(tmp_path / "one"))
    two = await plan_service.detail("shared", str(tmp_path / "two"))
    assert one["title"] == "Workspace 1"
    assert two["title"] == "Workspace 2"
    assert one["workspace_root"].endswith("/one")
    assert two["workspace_root"].endswith("/two")


@pytest.mark.asyncio
async def test_clear_changes_scopes(disposable_postgres, tmp_path, monkeypatch):
    from machina.plan import store

    monkeypatch.setattr(store, "db", disposable_postgres)

    async def make(change_id, completed):
        change = await store.ensure_change(str(tmp_path), change_id, change_id, "")
        await store.sync_tasks(
            change["id"],
            [
                {
                    "key": core.task_key(f"{change_id}-task"),
                    "title": f"{change_id}-task",
                    "detail": "",
                    "acceptance": [],
                    "depends_on": [],
                    "agent": "harness",
                    "verify": "",
                    "position": 0,
                    "completed": completed,
                }
            ],
        )

    await make("finished", True)
    await make("active", False)
    assert await store.clear_changes(str(tmp_path), scope="finished") == 1
    remaining = await store.list_changes(str(tmp_path))
    assert [change["change_id"] for change in remaining] == ["active"]
    assert await store.clear_changes(str(tmp_path), scope="all") == 1
    assert await store.list_changes(str(tmp_path)) == []
