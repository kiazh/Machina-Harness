"""Portable OpenSpec fixtures. No CLI, credentials, or GitHub connection."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.openspec import context_hint, validate_spec
from machina.tools import file as file_tools
from machina.tools.openspec import openspec_inspect

SPEC = """## Requirements
### Requirement: Retain a draft
The editor SHALL retain the draft.
#### Scenario: Restart
- WHEN the editor restarts
- THEN the draft is restored
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(file_tools, "_BASE_DIR", tmp_path)
    documents = {
        "specs/editor/drafts/spec.md": SPEC,
        "changes/archive/old/specs/editor/spec.md": SPEC,
        "changes/keep-drafts/proposal.md": "## Why\nKeep drafts.",
        "changes/keep-drafts/design.md": "## Approach\nUse the existing editor store.",
        "changes/keep-drafts/tasks.md": (
            "## Tasks\n- [x] Record current behavior\n- [ ] Add restart coverage\n"
            "```md\n- [ ] This is a code example\n```\n"
        ),
        "changes/keep-drafts/specs/editor/drafts/spec.md": SPEC.replace(
            "## Requirements", "## MODIFIED Requirements"
        ),
    }
    for name, content in documents.items():
        path = tmp_path / "openspec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


@pytest.mark.asyncio
async def test_open_spec_inventory_validation_and_issue_drafts(workspace):
    from machina.permissions.policy import build_request, decide
    from machina.permissions.tools import action_for_tool

    request = build_request(
        **action_for_tool("openspec_inspect", {"change": "keep-drafts"}),
        tool="openspec_inspect",
        workspace=str(workspace),
        mode="ask",
    )
    assert decide(request).verdict == "allowed"

    result = json.loads(await openspec_inspect())
    assert result == {"changes": ["keep-drafts"], "specs": ["editor/drafts"], "truncated": False}
    baseline = json.loads(await openspec_inspect(capability="editor/drafts"))
    assert not baseline["errors"] and not baseline["missing"]
    change = json.loads(await openspec_inspect(change="keep-drafts"))
    assert not change["errors"] and not change["missing"]
    assert change["local_task_progress"] == {"completed": 1, "total": 2}
    [draft] = change["github_issue_drafts"]
    assert draft["title"] == "Add restart coverage"
    assert "Task entry: `openspec/changes/keep-drafts/tasks.md#3`" in draft["body"]
    assert "<!-- openspec-task:" in draft["body"]
    assert "Candidate change: `keep-drafts`" in context_hint(workspace, "Implement keep-drafts.")
    assert "Keep drafts." not in context_hint(workspace, "Implement keep-drafts.")
    assert "error" in json.loads(await openspec_inspect(capability="../outside"))


@pytest.mark.asyncio
async def test_invalid_and_incomplete_change(workspace):
    path = workspace / "openspec/changes/keep-drafts"
    (path / "design.md").unlink()
    (path / "specs/editor/drafts/spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Draft retention\nRetain it.\n"
    )
    change = json.loads(await openspec_inspect(change="keep-drafts"))
    assert change["missing"] == ["openspec/changes/keep-drafts/design.md"]
    assert list(change["errors"].values()) == [["Line 2: requirement needs a Scenario heading."]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "replacement", "expected"),
    [
        ("ADDED", {"retain the draft.": "clear the draft."}, "already exists"),
        ("ADDED", {"Retain a draft": "retain   a draft"}, "already exists"),
        ("MODIFIED", {"Retain a draft": "Recover a window"}, "missing from the baseline"),
        ("MODIFIED", {"Scenario: Restart": "Scenario: First launch"}, "drops scenario"),
    ],
)
async def test_open_spec_checks_deltas_against_the_existing_spec(
    workspace, operation, replacement, expected
):
    base = workspace / "openspec/changes/keep-drafts"
    path = base / "specs/editor/drafts/spec.md"
    delta = SPEC.replace("## Requirements", f"## {operation} Requirements")
    for before, after in replacement.items():
        delta = delta.replace(before, after)
    path.write_text(delta)

    report = json.loads(await openspec_inspect(change="keep-drafts"))
    assert expected in " ".join(report["errors"][str(path.relative_to(workspace))])
    assert "openspec/specs/editor/drafts/spec.md" in report["files"]


@pytest.mark.asyncio
async def test_open_spec_resolves_an_already_synced_add_and_a_rename_then_modify(workspace):
    path = workspace / "openspec/changes/keep-drafts/specs/editor/drafts/spec.md"
    path.write_text(SPEC.replace("## Requirements", "## ADDED Requirements"))
    assert not json.loads(await openspec_inspect(change="keep-drafts"))["errors"]

    delta = SPEC.replace("## Requirements", "## MODIFIED Requirements").replace(
        "Retain a draft", "Restore the draft"
    )
    path.write_text(
        delta + "\n## RENAMED Requirements\n"
        "- FROM: `### Requirement: Retain a draft`\n"
        "- TO: `### Requirement: Restore the draft`\n"
    )
    assert not json.loads(await openspec_inspect(change="keep-drafts"))["errors"]


def test_fenced_headings_do_not_validate_an_empty_spec():
    assert validate_spec(f"```md\n{SPEC}```", delta=False)
    assert not validate_spec("## REMOVED Requirements\n### Requirement: Retired\n", delta=True)
    assert validate_spec("## RENAMED Requirements\n- FROM: Old\n", delta=True)
    assert not validate_spec("## RENAMED Requirements\n- FROM: Old\n- TO: New\n", delta=True)


@pytest.mark.asyncio
async def test_missing_delta_requires_an_explicit_opt_out(workspace):
    base = workspace / "openspec/changes/keep-drafts"
    (base / "specs/editor/drafts/spec.md").unlink()
    report = json.loads(await openspec_inspect(change="keep-drafts"))
    assert report["missing"] == ["openspec/changes/keep-drafts/specs/<capability>/spec.md"]
    (base / ".openspec.yaml").write_text("skip_specs: true\n")
    opted_out = json.loads(await openspec_inspect(change="keep-drafts"))
    assert opted_out["missing"] == []


@pytest.mark.asyncio
async def test_published_task_is_linked_once_and_uses_github_status(workspace):
    path = workspace / "openspec/changes/keep-drafts/tasks.md"
    draft_text = "- [ ] Add restart coverage\n"
    path.write_text(draft_text)
    first = json.loads(await openspec_inspect(change="keep-drafts"))
    path.write_text("## Work\n\n" + draft_text)
    moved = json.loads(await openspec_inspect(change="keep-drafts"))
    assert (
        first["github_issue_drafts"][0]["body"].splitlines()[-1]
        == moved["github_issue_drafts"][0]["body"].splitlines()[-1]
    )

    url = "https://github.com/example/project/issues/123"
    path.write_text(f"- [Add restart coverage]({url})\n")
    published = json.loads(await openspec_inspect(change="keep-drafts"))
    assert published["github_issue_drafts"] == []
    assert published["github_issues"] == [{"line": 1, "url": url}]
    assert published["local_task_progress"] == {"completed": 0, "total": 0}

    with path.open("a") as stream:
        stream.write(draft_text)
    duplicate = json.loads(await openspec_inspect(change="keep-drafts"))
    assert duplicate["github_issue_drafts"] == []
    assert "Duplicate task lines: [2]" in duplicate["errors"][str(path.relative_to(workspace))][0]


def test_spec_requests_load_the_shared_workflow_before_a_repo_has_specs(tmp_path):
    assert context_hint(tmp_path, "Fix the typo.") == ""
    hint = context_hint(tmp_path, "Draft a spec for the editor.")
    assert "openspec/changes/<id>/" in hint
    assert "GitHub is authoritative" in hint
    assert "plan_write" in context_hint(tmp_path, "Plan this change.")


def test_duplicate_requirements_are_detected_across_delta_sections():
    first = SPEC.replace("## Requirements", "## ADDED Requirements")
    second = SPEC.replace("## Requirements", "## MODIFIED Requirements").replace(
        "Retain a draft", "retain   a draft"
    )
    errors = validate_spec(first + "\n" + second, delta=True)
    assert len(errors) == 1 and "already listed" in errors[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [["openspec_inspect"], ["mcp_call"]])
async def test_delegated_work_gets_the_same_spec_workflow(workspace, monkeypatch, allowed):
    from machina.core import context_prep
    from machina.core.models import Session

    session = Session(
        id=uuid.uuid4(),
        agent_id="harness",
        model="fixture",
        state={"desktop_workspace_root": str(workspace)},
    )
    monkeypatch.setattr(context_prep.session_manager, "get", AsyncMock(return_value=session))
    monkeypatch.setattr(context_prep.plugin_registry, "dispatch", AsyncMock())
    monkeypatch.setattr(
        context_prep.context_manager, "get_latest_images", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        context_prep, "prepare_continuity", AsyncMock(return_value=([], None, [], None))
    )
    monkeypatch.setattr(context_prep, "make_dynamic_assembler", lambda *_: None)
    monkeypatch.setattr(
        context_prep,
        "build_context_messages",
        lambda system_prompt, *_, **__: [{"role": "system", "content": system_prompt}],
    )
    host = SimpleNamespace(
        agent_id="harness",
        delegated=True,
        provider=SimpleNamespace(model="fixture"),
        system_prompt="Worker profile",
        allowed_tools=allowed,
        _tool_defs=lambda: [],
    )
    _, messages = await context_prep.ContextPreparer(host).prepare(
        session.id, "Implement keep-drafts", include_memory=False, pending_chunks=[]
    )
    prompt = messages[0]["content"]
    assert prompt.startswith("Worker profile")
    assert ("Candidate change: `keep-drafts`" in prompt) is ("openspec_inspect" in allowed)
    assert "The editor SHALL retain the draft." not in prompt


@pytest.mark.asyncio
async def test_large_changes_can_page_drafts_and_linked_issues(workspace):
    path = workspace / "openspec/changes/keep-drafts/tasks.md"
    path.write_text(
        "".join(f"- [ ] Draft {i}\n" for i in range(1, 22))
        + "".join(
            f"- [Issue {i}](https://github.com/example/project/issues/{i})\n" for i in range(1, 66)
        )
    )
    page = json.loads(await openspec_inspect(change="keep-drafts"))
    tail = json.loads(
        await openspec_inspect(
            change="keep-drafts",
            draft_offset=page["next_draft_offset"],
            issue_offset=page["next_issue_offset"],
        )
    )
    assert [draft["title"] for draft in tail["github_issue_drafts"]] == ["Draft 21"]
    assert [entry["url"].rsplit("/", 1)[1] for entry in tail["github_issues"]] == ["65"]
    assert tail["remaining_issue_drafts"] == tail["remaining_github_issues"] == 0
