"""Research workers must finish the comparison, not relay a first-page summary.

The operator's 2026-11-30 hotel failure is the exact fixture here: a read that
cut off mid-results and a reply ending with "Want me to send a worker back?".
"""

from __future__ import annotations

from machina.core.delegation_gate import (
    MAX_RESEARCH_CONTINUATIONS,
    is_research_task,
    research_continuation,
    research_gap_summary,
)

OPERATOR_PARTIAL = (
    "I looked for cheap Tokyo hotels. The read cut off mid-results: I saw the first page "
    "of results and a Google AI overview, so I only have a few names and no booking pages. "
    "Want me to send a worker back to finish the comparison?"
)

AI_OVERVIEW_ONLY = (
    "Google's AI overview suggests Shinjuku, Taito, and Chiyoda have cheap hotels around "
    "$60–90 a night. That summary is the answer I have."
)

COMPLETE_TABLE = """Five cheapest real hotels in Tokyo for 2026-12-12 to 2026-12-14,
2 adults, 1 room. All prices are the live 2-night total including taxes and fees.

| # | Hotel | Total | Cancellation | Source |
|---|-------|-------|--------------|--------|
| 1 | Hotel Gracery Shinjuku | ¥31,800 | Free until 2026-12-10 | https://example.com/gracery |
| 2 | Sotetsu Fresa Inn Ginza | ¥34,200 | Free until 2026-12-09 | https://example.com/fresa |
| 3 | Tokyu Stay Shibuya | ¥36,000 | Free until 2026-12-08 | https://example.com/tokyu |
| 4 | Dormy Inn Akihabara | ¥38,400 | Free until 2026-12-10 | https://example.com/dormy |
| 5 | Mitsui Garden Ueno | ¥41,200 | Free until 2026-12-07 | https://example.com/mitsui |

Read live at 2026-11-30 18:05 UTC. What I could not verify: the breakfast fee at
Dormy Inn Akihabara, which the page lists only at check-in."""

MISSING_FACTS = (
    "I can compare hotels, but first I need the dates and number of guests, plus your "
    "nightly budget."
)

APPROVAL_REQUIRED = (
    "I found the hotel and prepared the booking details, but approval is required before "
    "I can reserve the room."
)


def test_research_task_detection_matches_the_brief() -> None:
    assert is_research_task("Find the five cheapest hotels in Tokyo")
    assert is_research_task("Compare options for flights to Osaka")
    assert is_research_task("Research the best restaurants near Shibuya")
    assert is_research_task("Check availability and rates for a rental car")
    assert not is_research_task("Fix the failing parser test")
    assert not is_research_task("find the file that defines the retry helper")
    assert not is_research_task("Compare laptops in offers.txt and save the recommendation")
    assert is_research_task("Read offers.txt and look up the current prices on their websites")
    assert not is_research_task("")


def test_operator_partial_result_gets_a_continuation() -> None:
    follow_up = research_continuation(
        "Find the five cheapest hotels in Tokyo for 2026-12-12 to 2026-12-14",
        OPERATOR_PARTIAL,
        0,
    )
    assert follow_up is not None
    assert "Continue the same assignment" in follow_up
    assert "must not ask whether to continue" in follow_up
    assert "partial or cut off" in research_gap_summary(
        "Find five hotels in Tokyo", OPERATOR_PARTIAL
    )


def test_ai_overview_only_result_gets_a_continuation() -> None:
    follow_up = research_continuation(
        "Find cheap hotels in Tokyo with live prices",
        AI_OVERVIEW_ONLY,
        0,
    )
    assert follow_up is not None
    assert "source URLs" in follow_up


def test_complete_ranked_table_is_accepted() -> None:
    task = (
        "Find the five cheapest real hotels in Tokyo for 2026-12-12 to 2026-12-14, "
        "2 adults, 1 room. Show taxes, cancellation, and links."
    )
    assert research_continuation(task, COMPLETE_TABLE, 0) is None
    assert research_gap_summary(task, COMPLETE_TABLE) is None


def test_missing_user_facts_are_a_real_question_not_a_retry() -> None:
    task = "Find cheap hotels in Tokyo with live prices"
    assert research_continuation(task, MISSING_FACTS, 0) is None
    assert research_gap_summary(task, MISSING_FACTS) is None


def test_approval_requirement_is_a_real_question_not_a_retry() -> None:
    task = "Find cheap hotels in Tokyo with live prices"
    assert research_continuation(task, APPROVAL_REQUIRED, 0) is None
    assert research_gap_summary(task, APPROVAL_REQUIRED) is None


def test_sign_in_and_captcha_are_blockers_not_retries() -> None:
    task = "Compare hotel rates in Tokyo"
    for response in (
        "The booking page asks me to sign in before showing the member rate.",
        "The site requires a CAPTCHA before it will show availability.",
    ):
        assert research_continuation(task, response, 0) is None


def test_member_discount_mention_is_not_a_blocker() -> None:
    response = (
        "Booking.com showed 'Sign in to save 10%', but the public rate is visible. "
        "Hotel A is ¥31,800 for two nights. What I could not verify: the cancellation deadline."
    )
    assert research_continuation("Find five hotels in Tokyo", response, 0) is not None


def test_non_research_task_never_gates() -> None:
    assert research_continuation("Fix the parser test", OPERATOR_PARTIAL, 0) is None
    assert research_gap_summary("Fix the parser test", OPERATOR_PARTIAL) is None


def test_price_list_without_currency_or_links_gets_a_continuation() -> None:
    response = "I found Hotel A and Hotel B in Shinjuku. Both look cheap for those dates."
    follow_up = research_continuation("Find cheap hotels in Tokyo and show prices", response, 0)
    assert follow_up is not None
    assert "currency amount" in follow_up


def test_single_source_url_gets_a_continuation() -> None:
    response = "Hotel A is ¥31,800 for two nights: https://example.com/hotel-a"
    assert research_continuation("Find five hotels in Tokyo", response, 0) is not None


def test_terminal_curl_evidence_is_accepted() -> None:
    response = """Prices pulled with terminal curl (not a browser), 2026-11-30 18:40 UTC.

| Hotel | 2-night total | Source |
|-------|---------------|--------|
| Hotel Gracery Shinjuku | ¥31,800 | https://example.com/gracery |
| Sotetsu Fresa Inn Ginza | ¥34,200 | https://example.com/fresa |
| Tokyu Stay Shibuya | ¥36,000 | https://example.com/tokyu |

Route: `curl -sL <url> | python3 -c ...` for each property page.
What I could not verify: breakfast fees."""
    assert (
        research_continuation("Find five hotels in Tokyo and show live prices", response, 0) is None
    )


def test_continuation_prefers_static_fetch_over_a_browser() -> None:
    follow_up = research_continuation("Find five hotels in Tokyo", OPERATOR_PARTIAL, 0)
    assert follow_up is not None
    assert "terminal/curl or web_extract" in follow_up
    assert "Do not switch to a browser when static HTTP already works" in follow_up


def test_continuations_are_capped_at_two_rounds() -> None:
    task = "Find five hotels in Tokyo"
    assert MAX_RESEARCH_CONTINUATIONS == 2
    assert research_continuation(task, OPERATOR_PARTIAL, 0) is not None
    assert research_continuation(task, OPERATOR_PARTIAL, 1) is not None
    assert research_continuation(task, OPERATOR_PARTIAL, 2) is None
