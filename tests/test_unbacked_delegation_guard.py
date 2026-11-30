"""Prose cannot claim a queued worker unless the turn called delegate."""

from __future__ import annotations

from machina.core.react_phases import _claims_unbacked_delegation


def test_queued_claim_without_delegate_is_flagged() -> None:
    assert _claims_unbacked_delegation("Queued (`7c1d4bc4`) — Chrome is opening.", [])


def test_queued_claim_with_delegate_is_not_flagged() -> None:
    content = "Queued (`7c1d4bc4`) — Chrome is opening."
    assert not _claims_unbacked_delegation(content, [{"tool": "delegate"}])


def test_normal_replies_are_not_flagged() -> None:
    assert not _claims_unbacked_delegation("Nothing is running yet.", [])
    assert not _claims_unbacked_delegation("That worker finished earlier.", [])
    assert not _claims_unbacked_delegation("", [])


def test_other_tools_do_not_count_as_delegation() -> None:
    content = "Queued (`7c1d4bc4`) — Chrome is opening."
    assert _claims_unbacked_delegation(content, [{"tool": "resident_desktop_run"}])
