"""The resident's own journal writes never stop an unattended cycle."""

from __future__ import annotations

from pathlib import Path

from machina.permissions.policy import ActionRequest, decide


def _request(target: Path, agent_id: str = "maki-life") -> ActionRequest:
    return ActionRequest(
        operation="file.write",
        mode="workspace",
        agent_id=agent_id,
        session_id="00000000-0000-0000-0000-000000000001",
        workspace_root=str(Path.home() / ".machina" / "resident-life"),
        targets=[str(target)],
        capabilities=["security_settings"],
    )


def test_maki_life_may_write_its_own_journal() -> None:
    target = Path.home() / ".machina" / "resident-life" / "journal.md"
    decision = decide(_request(target))
    assert decision.verdict == "allowed"
    assert "personal workspace" in decision.reason


def test_maki_life_may_not_write_config_or_grants() -> None:
    target = Path.home() / ".machina" / "config.yaml"
    assert decide(_request(target)).verdict != "allowed"


def test_other_agents_get_no_life_workspace_carve_out() -> None:
    target = Path.home() / ".machina" / "resident-life" / "journal.md"
    assert decide(_request(target, agent_id="harness")).verdict != "allowed"
