"""Modular optional UI stack guidance and design-playbook injection."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

from machina.core import ui_stacks
from machina.core.assembler import get_token_count
from machina.core.context_prompt import repair_protocol_tail
from machina.core.models import Session
from machina.core.playbooks import PLAYBOOKS, playbook_text, task_playbook
from machina.core.prompt import build_system_prompt
from machina.skills.registry import SkillRegistry
from machina.skills.workflow import plan_workflow
from machina.soulspec.schema import SoulSpec


def _workspace(tmp_path: Path, *, root: dict, packages: dict[str, dict] | None = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "package.json").write_text(json.dumps(root), encoding="utf-8")
    for name, payload in (packages or {}).items():
        directory = tmp_path / "packages" / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "package.json").write_text(json.dumps(payload), encoding="utf-8")
    return tmp_path


def test_registry_entries_are_modular_and_bounded() -> None:
    ids = [stack.id for stack in ui_stacks.UI_STACKS]
    assert len(ids) == len(set(ids))
    assert {"astryx", "ui-sdk"} <= set(ids)
    for stack in ui_stacks.UI_STACKS:
        assert stack.name and stack.description and stack.guidance
        assert stack.prompt_pattern.pattern
        assert get_token_count(stack.guidance) < 80
        assert "Optional UI stacks" not in stack.guidance


def test_prompt_detection_matches_known_stacks_and_ignores_noise() -> None:
    def ids(text: str) -> list[str]:
        return [stack.id for stack in ui_stacks.detect_ui_stacks(text)]

    assert ids("Build this dialog with @ui-sdk/react primitives") == ["ui-sdk"]
    assert ids("Use the UI SDK for the popup") == ["ui-sdk"]
    assert ids("Check vercel-labs/ui behavior") == ["ui-sdk"]
    assert ids("Review our Astryx settings screen") == ["astryx"]
    assert ids("Use astryx docs before editing the component") == ["astryx"]
    assert ids("Build a settings page with plain HTML") == []
    assert ids("astryxian is not a stack") == []
    assert ids("Use @ui-sdk/react and the Astryx design system") == ["astryx", "ui-sdk"]


def test_workspace_manifests_detect_stacks_in_root_and_packages(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        root={"name": "site", "dependencies": {"react": "19.0.0"}},
        packages={"app": {"devDependencies": {"@ui-sdk/react": "0.1.0"}}},
    )
    assert [stack.id for stack in ui_stacks.detect_project_ui_stacks(root)] == ["ui-sdk"]

    astryx_root = _workspace(
        tmp_path / "astryx-site",
        root={"name": "site", "dependencies": {"astryx": "1.0.0"}},
    )
    assert [stack.id for stack in ui_stacks.detect_project_ui_stacks(astryx_root)] == ["astryx"]

    both_root = _workspace(
        tmp_path / "both",
        root={"dependencies": {"@astryx/react": "1.0.0", "@ui-sdk/vue": "0.1.0"}},
    )
    assert [stack.id for stack in ui_stacks.detect_project_ui_stacks(both_root)] == [
        "astryx",
        "ui-sdk",
    ]


def test_workspace_manifest_detection_is_bounded_and_honest(tmp_path: Path) -> None:
    assert ui_stacks.detect_project_ui_stacks(None) == ()
    assert ui_stacks.detect_project_ui_stacks(tmp_path / "missing") == ()
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "package.json").write_text("{not json", encoding="utf-8")
    assert ui_stacks.detect_project_ui_stacks(broken) == ()
    huge = tmp_path / "huge"
    huge.mkdir()
    (huge / "package.json").write_text(
        '{"dependencies": {"@ui-sdk/react": "' + ("x" * 300_000) + '"}}',
        encoding="utf-8",
    )
    assert ui_stacks.detect_project_ui_stacks(huge) == ()


def test_guidance_is_only_returned_for_a_match(tmp_path: Path) -> None:
    assert ui_stacks.optional_stack_guidance("Build a settings page") == ""
    prompt = "Use @ui-sdk/react behavior primitives for the dialog"
    guidance = ui_stacks.optional_stack_guidance(prompt)
    assert "Optional UI stacks" in guidance
    assert "UI SDK (@ui-sdk/*)" in guidance
    assert "Astryx" not in guidance
    assert "when they fit" in guidance
    project = _workspace(tmp_path, root={"dependencies": {"astryx": "1.0.0"}})
    by_project = ui_stacks.optional_stack_guidance("Review the settings screen", workspace=project)
    assert "Astryx:" in by_project
    assert "UI SDK" not in by_project


def test_only_design_playbook_gets_optional_stack_guidance(tmp_path: Path) -> None:
    project = _workspace(tmp_path, root={"dependencies": {"@ui-sdk/react": "0.1.0"}})
    # Ordinary design task without a matching stack: byte-identical base text.
    assert playbook_text("design", "Build a settings page") == PLAYBOOKS["design"]
    assert "UI SDK" not in PLAYBOOKS["design"]
    assert "Astryx" not in PLAYBOOKS["design"]
    # Design task in a matching project receives the modular guidance.
    design = playbook_text("design", "Review the settings screen", workspace=project)
    assert design.startswith(PLAYBOOKS["design"])
    assert "UI SDK (@ui-sdk/*)" in design
    # Non-design tasks never get optional UI-stack guidance.
    assert playbook_text("feature", "Use @ui-sdk/react for the API client") == PLAYBOOKS["feature"]
    assert task_playbook("Use @ui-sdk/react for the API client") == PLAYBOOKS["feature"]
    # Explicit prompt mention is enough for the design playbook.
    by_prompt = task_playbook("Build a settings page with @ui-sdk/react primitives")
    assert by_prompt.startswith(PLAYBOOKS["design"])
    assert "UI SDK (@ui-sdk/*)" in by_prompt


def test_design_review_skill_triggers_include_optional_stacks() -> None:
    registry = SkillRegistry()
    registry.load_all()
    for prompt in (
        "Redesign the Astryx settings panel with accessible controls",
        "Fix the popup focus trap with @ui-sdk/react primitives",
    ):
        matched = {skill.name for skill in registry.match_triggers(prompt)}
        assert "design-review" in matched, prompt
        workflow = plan_workflow(prompt, skills=registry)
        assert "design-review" in [skill.name for skill in workflow.skills]


def test_prompt_and_tail_use_workspace_stack_detection(monkeypatch, tmp_path: Path) -> None:
    project = _workspace(tmp_path, root={"dependencies": {"@ui-sdk/react": "0.1.0"}})
    session = Session(id=uuid.uuid4(), state={"desktop_workspace_root": str(project)})
    session.context_budget = 8000
    soul = SoulSpec(name="t", persona=SoulSpec.Persona(name="t", system_prompt="CORE"))
    message = "Review the settings screen for accessibility"
    prompt = build_system_prompt(
        soul,
        None,
        session,
        message,
        [],
        None,
        "skipped",
        {},
        [],
        set(),
    )
    assert "Harness playbook: design and UI" in prompt
    assert "UI SDK (@ui-sdk/*)" in prompt

    monkeypatch.setattr("machina.core.provider.audit_log", lambda *args, **kwargs: None)
    host = SimpleNamespace(delegated=False, _last_triage=None)
    tail = repair_protocol_tail(host, message, session_id=session.id, session=session)
    assert "Harness playbook: design and UI" in tail
    assert "UI SDK (@ui-sdk/*)" in tail

    # Without the manifest or prompt mention, the tail is exactly the base playbook.
    other = Session(id=uuid.uuid4(), state={"desktop_workspace_root": str(tmp_path / "clean")})
    clean_tail = repair_protocol_tail(host, "Build a settings page", session=other)
    assert clean_tail == PLAYBOOKS["design"]
