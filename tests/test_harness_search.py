"""Deterministic harness-search promotion rules (no live model calls)."""

from __future__ import annotations

import pytest

from tools.harness_optimize.search import (
    DEFAULT_PROPOSER_MODEL,
    Candidate,
    PromotionConfig,
    PromotionLedger,
    TrialMetrics,
    aggregate,
    evaluate_promotion,
)


def _trials(score: float, *, passed: bool = True, tokens: int = 1000, n: int = 3):
    return tuple(TrialMetrics(score=score, passed=passed, tokens=tokens) for _ in range(n))


def _candidate(cid: str, score: float, *, parent: str | None = None, **kwargs):
    return Candidate(candidate_id=cid, parent_id=parent, trials=_trials(score, **kwargs))


def test_default_proposer_model_constant() -> None:
    assert DEFAULT_PROPOSER_MODEL == "opencode-go/muse-ember-1.1-free#max"
    # The ledger carries the same default; it is config, never invoked here.
    assert PromotionLedger().proposer_model == DEFAULT_PROPOSER_MODEL


def test_aggregate_math_all_pass_bonus_and_token_penalty() -> None:
    config = PromotionConfig()
    agg = aggregate(_trials(0.8, tokens=2000), config)
    assert agg.all_pass is True
    # 0.8 + 0.05 bonus - 0.002 * 2 (per-1k token price) = 0.846
    assert agg.pooled_score == pytest.approx(0.846)

    no_bonus = aggregate(
        (TrialMetrics(0.9, True, 0), TrialMetrics(0.9, False, 0), TrialMetrics(0.9, True, 0)),
        config,
    )
    assert no_bonus.all_pass is False
    assert no_bonus.pooled_score == pytest.approx(0.9)


def test_promotion_above_min_delta() -> None:
    incumbent = _candidate("incumbent", 0.80)
    candidate = _candidate("candidate", 0.90)
    decision = evaluate_promotion(incumbent, candidate)
    assert decision.promoted is True
    assert decision.reason == "promoted"
    assert decision.candidate.pooled_score - decision.incumbent.pooled_score >= 0.02


def test_rejection_below_min_delta() -> None:
    incumbent = _candidate("incumbent", 0.80)
    candidate = _candidate("candidate", 0.805)
    decision = evaluate_promotion(incumbent, candidate)
    assert decision.promoted is False
    assert decision.reason == "below_min_delta"


def test_noise_insufficient_trials_and_split_results() -> None:
    incumbent = _candidate("incumbent", 0.80)
    two_trials = Candidate(candidate_id="noisy", trials=_trials(0.99, n=2))
    decision = evaluate_promotion(incumbent, two_trials)
    assert decision.promoted is False
    assert decision.reason == "insufficient_trials"

    split = Candidate(
        candidate_id="split",
        trials=(
            TrialMetrics(1.0, True, 1000),
            TrialMetrics(0.0, False, 1000),
            TrialMetrics(1.0, True, 1000),
        ),
    )
    decision = evaluate_promotion(incumbent, split)
    assert decision.promoted is False
    assert decision.reason == "below_min_delta"


def test_cost_boundary_token_penalty_flips_decision() -> None:
    incumbent = _candidate("incumbent", 0.80, tokens=1000)
    cheap = _candidate("cheap", 0.95, tokens=1000)
    expensive = _candidate("expensive", 0.95, tokens=100_000)
    assert evaluate_promotion(incumbent, cheap).promoted is True
    decision = evaluate_promotion(incumbent, expensive)
    assert decision.promoted is False
    assert decision.reason == "below_min_delta"
    # 0.95 + 0.05 - 0.002*100 = 0.80 pooled, below the incumbent's 0.848.
    assert decision.candidate.pooled_score == pytest.approx(0.80)


def test_incumbent_recomputed_from_raw_trials_stale_weight_ignored() -> None:
    # Stored score claims 0.99 under old weights; raw trials say 0.80.
    incumbent = Candidate(
        candidate_id="incumbent",
        trials=_trials(0.80),
        stored_score=0.99,
    )
    candidate = _candidate("candidate", 0.90)
    decision = evaluate_promotion(incumbent, candidate)
    assert decision.incumbent.pooled_score == pytest.approx(0.848)
    assert decision.promoted is True


def test_stale_low_stored_score_does_not_weaken_incumbent() -> None:
    incumbent = Candidate(
        candidate_id="incumbent",
        trials=_trials(0.95, tokens=0),
        stored_score=0.10,
    )
    candidate = _candidate("candidate", 0.90, tokens=0)
    decision = evaluate_promotion(incumbent, candidate)
    assert decision.incumbent.pooled_score == pytest.approx(1.00)
    assert decision.promoted is False


def test_contamination_rejects_candidate() -> None:
    incumbent = _candidate("incumbent", 0.80)
    contaminated = Candidate(
        candidate_id="dirty",
        trials=(
            TrialMetrics(1.0, True, 100, used_held_out=True),
            TrialMetrics(1.0, True, 100),
            TrialMetrics(1.0, True, 100),
        ),
    )
    decision = evaluate_promotion(incumbent, contaminated)
    assert decision.promoted is False
    assert decision.reason == "held_out_contamination"


def test_contaminated_incumbent_can_be_replaced() -> None:
    incumbent = Candidate(
        candidate_id="incumbent",
        trials=(
            TrialMetrics(0.99, True, 100, used_held_out=True),
            TrialMetrics(0.99, True, 100),
            TrialMetrics(0.99, True, 100),
        ),
    )
    candidate = _candidate("candidate", 0.70)
    decision = evaluate_promotion(incumbent, candidate)
    assert decision.promoted is True
    assert decision.reason == "incumbent_contaminated"


def test_ledger_frontier_lineage() -> None:
    ledger = PromotionLedger()
    ledger.seed(_candidate("a", 0.80))
    ledger.submit(_candidate("b", 0.90, parent="a"))
    assert ledger.decide("b").promoted is True
    ledger.submit(_candidate("c", 0.95, parent="b"))
    assert ledger.decide("c").promoted is True
    assert ledger.frontier_chain() == ("a", "b", "c")
    assert ledger.champion.candidate_id == "c"


def test_orphan_stacking_off_rejected_parent() -> None:
    ledger = PromotionLedger()
    ledger.seed(_candidate("a", 0.80))
    ledger.submit(_candidate("weak", 0.10, parent="a"))
    assert ledger.decide("weak").promoted is False

    ledger.submit(_candidate("child", 0.99, parent="weak"))
    ledger.submit(_candidate("grandchild", 0.99, parent="child"))
    # Both stack as orphans behind the rejected parent, in order.
    assert [c.candidate_id for c in ledger.orphans()] == ["child", "grandchild"]

    decision = ledger.decide("child")
    assert decision.promoted is False
    assert decision.reason == "orphaned"
    assert ledger.champion.candidate_id == "a"
    # The grandchild remains orphaned behind the now-rejected child.
    assert ledger.is_orphan(ledger._candidates["grandchild"]) is True
    assert ledger.decide("grandchild").reason == "orphaned"


def test_descendant_of_former_champion_is_not_orphan() -> None:
    ledger = PromotionLedger()
    ledger.seed(_candidate("a", 0.80))
    ledger.submit(_candidate("b", 0.90, parent="a"))
    assert ledger.decide("b").promoted is True
    # Sibling branch off the former champion stays on the frontier lineage.
    ledger.submit(_candidate("alt", 0.50, parent="a"))
    assert ledger.is_orphan(ledger._candidates["alt"]) is False
    decision = ledger.decide("alt")
    assert decision.reason == "below_min_delta"
