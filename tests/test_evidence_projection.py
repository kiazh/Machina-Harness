"""Retrieved-evidence projection: exact and near-duplicate suppression."""

from __future__ import annotations

from machina.core.projection import (
    dedupe_evidence,
    project_evidence,
    suppress_near_duplicates,
)


def _entry(text: str, *, kind: str = "content") -> dict:
    if kind == "summary":
        return {
            "payload": {"content": text},
            "chunk_type": "compression_summary",
        }
    return {"content": text}


def test_exact_duplicates_are_removed() -> None:
    kept, removed = dedupe_evidence(
        [
            _entry("The rent is 780 dollars per month."),
            _entry("The rent is 780 dollars per month."),
        ]
    )

    assert len(kept) == 1
    assert removed == 1


def test_paraphrased_duplicate_is_suppressed() -> None:
    first = _entry(
        "The apartment at 111 Cooper Street costs 780 dollars per month with "
        "utilities included and a four month lease starting in January."
    )
    second = _entry(
        "111 Cooper Street apartment costs 780 dollars per month, includes "
        "utilities, and offers a four month lease starting in January."
    )

    kept, removed = suppress_near_duplicates([first, second])

    assert kept == [first]
    assert removed == 1


def test_distinct_numbers_and_entities_are_preserved() -> None:
    first = _entry(
        "The apartment at 111 Cooper Street costs 780 dollars per month with "
        "utilities included and a four month lease."
    )
    second = _entry(
        "The apartment at 305 Rideau Street costs 995 dollars per month with "
        "utilities included and a four month lease."
    )

    kept, removed = suppress_near_duplicates([first, second])

    assert len(kept) == 2
    assert removed == 0


def test_shared_entities_do_not_suppress_new_or_contradictory_facts() -> None:
    entries = [
        _entry("The apartment at 111 Cooper Street has heating included in the monthly rent."),
        _entry("The apartment at 111 Cooper Street has heating excluded from the monthly rent."),
        _entry("There is a bike locker in the basement of the building at 111 Cooper Street."),
    ]

    assert suppress_near_duplicates(entries) == (entries, 0)


def test_protected_compaction_summaries_are_never_suppressed() -> None:
    first = _entry(
        "Objective: find housing. Constraints: under 1000 dollars. Next: verify "
        "the shortlist and report the caveats.",
        kind="summary",
    )
    second = _entry(
        "Objective: find housing. Constraints: under 1000 dollars. Next: verify "
        "the shortlist and report the caveats.",
        kind="summary",
    )

    kept, removed = suppress_near_duplicates([first, second])

    assert kept == [first, second]
    assert removed == 0


def test_project_evidence_counts_near_duplicates_but_not_omissions() -> None:
    entries = [
        _entry(
            "The apartment at 111 Cooper Street costs 780 dollars per month with "
            "utilities included and a four month lease."
        ),
        _entry(
            "111 Cooper Street apartment costs 780 dollars per month, includes "
            "utilities, and offers a four month lease."
        ),
        _entry(
            "A different candidate at 305 Rideau Street costs 995 dollars per "
            "month and does not include parking."
        ),
    ]

    kept, duplicates, omitted = project_evidence(entries, 10_000)

    assert len(kept) == 2
    assert duplicates == 1
    assert omitted == 0
