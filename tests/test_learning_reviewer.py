"""Focused tests for the post-turn learning reviewer (F8)."""

from __future__ import annotations

import pytest

from machina.skills.learning import (
    LearningPrecisionMetrics,
    LearningReviewer,
    compute_accepted_usage_rate,
    compute_auto_apply_revert_rate,
    compute_auto_apply_suppressed,
    compute_learning_precision,
)


def test_compute_learning_precision_empty_history_returns_none_ratios() -> None:
    metrics = compute_learning_precision([])

    assert metrics == LearningPrecisionMetrics(
        review_attempts=0,
        proposals=0,
        accepted=0,
        rejected=0,
        pending=0,
        no_skill=0,
        errors=0,
        acceptance_rate=None,
        precision=None,
        recall_proxy=None,
    )


def test_compute_learning_precision_counts_and_ratios() -> None:
    metrics = compute_learning_precision(
        ["approved", "rejected", "pending", "none", "error", "reviewing"]
    )

    assert metrics.review_attempts == 5
    assert metrics.proposals == 3
    assert metrics.accepted == 1
    assert metrics.rejected == 1
    assert metrics.pending == 1
    assert metrics.no_skill == 1
    assert metrics.errors == 1
    assert metrics.acceptance_rate == pytest.approx(1 / 3)
    assert metrics.precision == pytest.approx(0.5)
    assert metrics.recall_proxy == pytest.approx(3 / 5)


def test_compute_learning_precision_pending_only_has_unknown_precision() -> None:
    metrics = compute_learning_precision(["pending", "pending"])

    assert metrics.proposals == 2
    assert metrics.acceptance_rate == 0.0
    assert metrics.precision is None
    assert metrics.recall_proxy == 1.0


def test_compute_accepted_usage_rate() -> None:
    assert compute_accepted_usage_rate([], {}) is None
    assert compute_accepted_usage_rate([None, ""], {}) is None
    assert compute_accepted_usage_rate(["a", "b"], {"a": 1}) == pytest.approx(0.5)
    assert compute_accepted_usage_rate(["a", "b"], {"a": 2, "b": 3}) == 1.0


def test_compute_auto_apply_revert_rate_and_suppression() -> None:
    assert compute_auto_apply_revert_rate([]) is None
    assert compute_auto_apply_revert_rate(["approved", "approved"]) == 0.0
    assert compute_auto_apply_revert_rate(["approved", "reverted"]) == pytest.approx(0.5)

    assert compute_auto_apply_suppressed([]) is False
    assert compute_auto_apply_suppressed(["approved"] * 9 + ["reverted"]) is False
    statuses = ["approved"] * 6 + ["reverted"] * 4
    assert len(statuses) == 10
    assert compute_auto_apply_suppressed(statuses) is True


def test_learning_reviewer_validate_rejects_bad_candidates() -> None:
    reviewer = LearningReviewer(registry=object())  # registry unused by _validate

    assert reviewer._validate(None) is None
    assert reviewer._validate({"name": "Bad Name"}) is None
    assert (
        reviewer._validate({"name": "ok-name", "description": "x", "content": "y", "triggers": []})
        is None
    )


def test_learning_reviewer_validate_accepts_clean_candidate() -> None:
    reviewer = LearningReviewer(registry=object())
    candidate = {
        "name": "deploy-checklist",
        "description": "Checklist for safe deploys",
        "triggers": ["deploy", "release"],
        "content": "1. Run tests\n2. Check migrations\n3. Deploy",
    }

    normalized = reviewer._validate(candidate)

    assert normalized is not None
    name, description, triggers, content = normalized
    assert name == "deploy-checklist"
    assert description == "Checklist for safe deploys"
    assert triggers == ["deploy", "release"]
    assert "Run tests" in content


@pytest.mark.asyncio
async def test_learning_reviewer_precision_reports_empty_history(
    disposable_postgres, monkeypatch
) -> None:
    from machina.skills import learning as learning_mod

    monkeypatch.setattr(learning_mod, "db", disposable_postgres)

    class _Registry:
        def load_all(self) -> None:
            return None

        def list_skills(self):
            return []

    reviewer = LearningReviewer(registry=_Registry())
    report = await reviewer.precision("agent-test")

    assert report["review_attempts"] == 0
    assert report["proposals"] == 0
    assert report["precision"] is None
    assert report["usage_rate"] is None
    assert report["auto_applied"] == 0
    assert report["auto_apply_suppressed"] is False


@pytest.mark.asyncio
async def test_learning_reviewer_list_and_reject_flow(disposable_postgres, monkeypatch) -> None:
    from machina.skills import learning as learning_mod

    monkeypatch.setattr(learning_mod, "db", disposable_postgres)

    session_id = await disposable_postgres.fetchval(
        """
        INSERT INTO sessions (agent_id, title)
        VALUES ($1, $2)
        RETURNING id
        """,
        "agent-test",
        "learning-test",
    )
    review_id = await disposable_postgres.fetchval(
        """
        INSERT INTO learning_reviews
            (session_id, agent_id, turn_hash, status, name, description, triggers, content)
        VALUES ($1, $2, $3, 'pending', $4, $5, $6::jsonb, $7)
        RETURNING id
        """,
        session_id,
        "agent-test",
        "hash-1",
        "deploy-checklist",
        "Checklist for safe deploys",
        '["deploy"]',
        "1. Run tests\n2. Deploy",
    )

    reviewer = LearningReviewer(registry=object())
    reviews = await reviewer.list_reviews("agent-test")
    assert len(reviews) == 1
    assert reviews[0]["id"] == str(review_id)
    assert reviews[0]["status"] == "pending"

    rejected = await reviewer.reject(review_id, agent_id="agent-test")
    assert rejected["status"] == "rejected"

    with pytest.raises(PermissionError):
        await reviewer.reject(review_id, agent_id="someone-else")
