"""Deterministic harness-search trial bookkeeping and promotion.

This is the promotion layer for harness-evolution experiments (the
Mismatched Geniuses / "don't train the model, evolve the harness"
direction): candidate harness variants are *proposed* (by an LLM
proposer), *trialled* deterministically, and promoted only under strict,
recomputable rules. Nothing here calls a model; trial metrics arrive as
plain numbers, so every decision is reproducible from the ledger alone.

Rules, by design:

* **3-trial aggregation** — a candidate needs at least
  ``PromotionConfig.trials_required`` trials before it can be promoted;
  fewer is noise, not evidence.
* **Pooled score** — mean trial score, plus an all-pass bonus when every
  trial passed, minus a token-cost penalty priced per 1k mean tokens.
* **Min-delta promotion** — the candidate's pooled score must beat the
  incumbent's by at least ``min_delta``; ties and near-ties stay put.
* **Incumbent recomputation** — the incumbent score is *always* recomputed
  from its raw trial metrics under the current config. A stored score
  (computed under older weights) is never trusted — the stale-weight bug.
* **Contamination guard** — any trial that touched held-out/test items
  disqualifies the candidate outright, whatever the score.
* **Frontier lineage** — promotions form a chain; a candidate whose parent
  was rejected (or is otherwise off-frontier) is recorded as an orphan and
  cannot be promoted until re-parented onto the frontier.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# The proposer model string for harness search. This names the model that
# would *propose* candidate variants in a live loop; it is configuration,
# not a dependency — no test or promotion path ever calls it.
DEFAULT_PROPOSER_MODEL = "opencode-go/muse-ember-1.1-free#max"


@dataclass(frozen=True)
class TrialMetrics:
    """One deterministic trial of a candidate harness."""

    score: float  # primary quality metric (higher is better)
    passed: bool
    tokens: int = 0
    used_held_out: bool = False  # touched held-out/test items


@dataclass(frozen=True)
class Candidate:
    """A proposed harness variant and its raw trial metrics."""

    candidate_id: str
    parent_id: str | None = None
    trials: tuple[TrialMetrics, ...] = ()
    # Historical score under older weights. Carried for provenance only;
    # promotion decisions recompute from `trials` and ignore this value.
    stored_score: float | None = None


@dataclass(frozen=True)
class PromotionConfig:
    trials_required: int = 3
    min_delta: float = 0.02
    all_pass_bonus: float = 0.05
    token_cost_per_1k: float = 0.002  # pooled-score penalty per 1k mean tokens


DEFAULT_PROMOTION_CONFIG = PromotionConfig()


@dataclass(frozen=True)
class Aggregate:
    trials: int
    mean_score: float
    all_pass: bool
    mean_tokens: float
    pooled_score: float


@dataclass(frozen=True)
class PromotionDecision:
    promoted: bool
    reason: str
    candidate: Aggregate | None
    incumbent: Aggregate | None


def aggregate(trials: tuple[TrialMetrics, ...], config: PromotionConfig) -> Aggregate:
    """Pool trial metrics into one comparable score under `config`."""
    if not trials:
        return Aggregate(
            trials=0, mean_score=0.0, all_pass=False, mean_tokens=0.0, pooled_score=0.0
        )
    mean_score = sum(t.score for t in trials) / len(trials)
    mean_tokens = sum(t.tokens for t in trials) / len(trials)
    all_pass = all(t.passed for t in trials)
    pooled = mean_score
    if all_pass:
        pooled += config.all_pass_bonus
    pooled -= config.token_cost_per_1k * (mean_tokens / 1000.0)
    return Aggregate(
        trials=len(trials),
        mean_score=mean_score,
        all_pass=all_pass,
        mean_tokens=mean_tokens,
        pooled_score=pooled,
    )


def _contaminated(candidate: Candidate) -> bool:
    return any(t.used_held_out for t in candidate.trials)


def evaluate_promotion(
    incumbent: Candidate,
    candidate: Candidate,
    config: PromotionConfig = DEFAULT_PROMOTION_CONFIG,
) -> PromotionDecision:
    """Decide whether `candidate` replaces `incumbent` on the frontier.

    The incumbent aggregate is recomputed from its raw trials under the
    current config — ``incumbent.stored_score`` is deliberately ignored.
    """
    candidate_agg = aggregate(candidate.trials, config)
    incumbent_agg = aggregate(incumbent.trials, config)
    if _contaminated(candidate):
        return PromotionDecision(False, "held_out_contamination", candidate_agg, incumbent_agg)
    if _contaminated(incumbent):
        # A contaminated incumbent is not a bar to clear; the candidate is
        # judged on its own evidence (still subject to trial count).
        if candidate_agg.trials < config.trials_required:
            return PromotionDecision(False, "insufficient_trials", candidate_agg, incumbent_agg)
        return PromotionDecision(True, "incumbent_contaminated", candidate_agg, incumbent_agg)
    if candidate_agg.trials < config.trials_required:
        return PromotionDecision(False, "insufficient_trials", candidate_agg, incumbent_agg)
    if incumbent_agg.trials < config.trials_required:
        return PromotionDecision(True, "incumbent_unproven", candidate_agg, incumbent_agg)
    delta = candidate_agg.pooled_score - incumbent_agg.pooled_score
    if delta >= config.min_delta:
        return PromotionDecision(True, "promoted", candidate_agg, incumbent_agg)
    return PromotionDecision(False, "below_min_delta", candidate_agg, incumbent_agg)


@dataclass
class PromotionLedger:
    """Frontier lineage, decisions, and rejected-orphan history."""

    config: PromotionConfig = DEFAULT_PROMOTION_CONFIG
    proposer_model: str = DEFAULT_PROPOSER_MODEL
    _candidates: dict[str, Candidate] = field(default_factory=dict)
    _decisions: dict[str, PromotionDecision] = field(default_factory=dict)
    _champion_id: str | None = None

    def submit(self, candidate: Candidate) -> Candidate:
        self._candidates[candidate.candidate_id] = candidate
        return candidate

    def seed(self, incumbent: Candidate) -> Candidate:
        """Install the initial frontier champion without a promotion trial."""
        self.submit(incumbent)
        self._champion_id = incumbent.candidate_id
        return incumbent

    @property
    def champion(self) -> Candidate | None:
        return self._candidates.get(self._champion_id) if self._champion_id else None

    def is_orphan(self, candidate: Candidate) -> bool:
        """True when the parent chain does not reach the frontier lineage."""
        if candidate.candidate_id == self._champion_id:
            return False
        frontier = set(self.frontier_chain())
        seen: set[str] = set()
        cursor: str | None = candidate.parent_id
        while cursor is not None and cursor not in seen:
            if cursor in frontier:
                return False
            seen.add(cursor)
            parent = self._candidates.get(cursor)
            if parent is None:
                return True
            decision = self._decisions.get(cursor)
            if decision is not None and not decision.promoted:
                return True
            cursor = parent.parent_id
        return True

    def orphans(self) -> tuple[Candidate, ...]:
        """Submitted candidates stacked off-frontier, in submission order."""
        return tuple(
            candidate
            for candidate in self._candidates.values()
            if candidate.candidate_id != self._champion_id
            and candidate.candidate_id not in self._decisions
            and self.is_orphan(candidate)
        )

    def frontier_chain(self) -> tuple[str, ...]:
        """Champion lineage from the seed to the current champion."""
        chain: list[str] = []
        cursor = self._champion_id
        seen: set[str] = set()
        while cursor is not None and cursor not in seen:
            seen.add(cursor)
            chain.append(cursor)
            parent = self._candidates.get(cursor)
            cursor = parent.parent_id if parent else None
        return tuple(reversed(chain))

    def decide(self, candidate_id: str) -> PromotionDecision:
        """Evaluate a submitted candidate against the current champion."""
        candidate = self._candidates[candidate_id]
        champion = self.champion
        if champion is None:
            self.seed(candidate)
            decision = PromotionDecision(
                True, "seeded", aggregate(candidate.trials, self.config), None
            )
            self._decisions[candidate_id] = decision
            return decision
        if candidate_id == champion.candidate_id:
            decision = PromotionDecision(
                False,
                "already_champion",
                aggregate(candidate.trials, self.config),
                aggregate(champion.trials, self.config),
            )
            self._decisions[candidate_id] = decision
            return decision
        if self.is_orphan(candidate):
            decision = PromotionDecision(
                False,
                "orphaned",
                aggregate(candidate.trials, self.config),
                aggregate(champion.trials, self.config),
            )
            self._decisions[candidate_id] = decision
            return decision
        decision = evaluate_promotion(champion, candidate, self.config)
        self._decisions[candidate_id] = decision
        if decision.promoted:
            self._champion_id = candidate_id
        return decision

    def decision_for(self, candidate_id: str) -> PromotionDecision | None:
        return self._decisions.get(candidate_id)
