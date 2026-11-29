# Maki acceptance harness

`tests/test_resident_acceptance.py` is the deterministic proof for Maki's
independent personal life. It exercises the mechanisms in
[MAKI_AND_HARNESS_DONE.md](MAKI_AND_HARNESS_DONE.md) without waiting 24 real
hours.

It does not replace the overnight run. It proves that the durable pieces work
when driven with controlled time and inputs:

- a scripted provider instead of a live model,
- `life._clock` instead of real days,
- the disposable PostgreSQL fixture instead of the operator's database,
- a fresh connection pool, provider, and daemon after restart.

Nothing in the harness edits production code or requires the notch/UI to be
running.

## Run it

The disposable database contract is enforced by `tests/conftest.py`: the DSN
must be a localhost database named `machina_desktop_test_<32 lowercase hex>`.

```bash
cd /Users/shadow/machina
DB="machina_desktop_test_$(uuidgen | tr -d '-' | tr '[:upper:]' '[:lower:]')"
psql -h localhost -d postgres -c "CREATE DATABASE $DB;"
export MACHINA_TEST_DATABASE_URL="postgresql://$(whoami)@localhost:5432/$DB"
export MACHINA_HISTORY_SQL_TEST=1

.venv/bin/python -m pytest tests/test_resident_acceptance.py -q
```

The suite skips when the disposable PostgreSQL fixture is unavailable. It does
not fall back to the operator's database.

To run the adjacent resident regressions with the same harness:

```bash
.venv/bin/python -m pytest \
  tests/test_resident_acceptance.py \
  tests/test_resident_life.py \
  tests/test_resident_self.py \
  tests/test_resident_initiative.py \
  tests/test_maki_worker_coordination.py \
  -q
```

## Coverage map

| Acceptance target | Test |
| --- | --- |
| Multi-day idle run: start, continue, finish, rest; durable artifacts across restart | `test_multi_day_idle_run_advances_one_project_and_rests` |
| Daily token and cost budgets stop inference, next day resets | `test_daily_budget_stops_work_then_resets_the_next_day` |
| Crash mid-cycle: honest interrupted report, no fabricated artifact, no replay | `test_expired_lease_reports_interrupted_work_and_recovers` |
| Two-day suspension: one heartbeat cycle, missed intervals counted but not fabricated | `test_two_day_suspension_coalesces_missed_intervals_into_one_cycle` |
| Self-model learns gradually from saved work; invalid responses cannot invent state | `test_self_model_learns_only_from_saved_work_and_stays_gradual` |
| Decay, operator correction/forget, identity ownership, restart persistence | `test_self_model_bounds_decay_operator_control_and_restart` |
| Reflection cadence, bounded summary, one proposed RSI rule, no auto-activation, identity untouched | `test_reflection_cadence_is_bounded_proposal_only_and_identity_safe` |
| Initiative grounded share-now | `test_initiative_shares_grounded_work_now` |
| Quiet-hours defer, delivery event/status, cooldown, dismissal, restart | `test_initiative_is_grounded_defers_delivers_and_survives_restart` |
| No fabrication from missing/tampered artifacts or ungrounded claims | `test_initiative_never_enqueues_unverified_or_ungrounded_content` |
| Pause/cancel/revoke mid-run stops publication; workers fenced; no authority expansion | `test_pause_cancel_revokes_grants_and_fences_workers_without_publishing` |
| "What did you get up to?" is recoverable from real runs and files, and honest about rest/interruption | `test_what_did_you_get_up_to_is_grounded_and_honest_about_rest` |

## What the restart simulation means

`ResidentHarness.restart()` creates a second `Database` pool against the same
disposable schema, repoints every resident module at it, and closes the first
pool. Tests then read status, projects, artifacts, the self-model, and
initiative rows through the new pool. That proves those values are durable
PostgreSQL/file state rather than in-process cache.

It is not an OS-level process restart. PostgreSQL `now()` still supplies a few
row timestamps (`finished_at`, `created_at`), so the fake clock drives
`life._clock` scheduling and budget-day selection while durable timestamps
remain database-owned.

## Adjacent test clock sensitivity

`tests/test_resident_life.py::test_personal_cycle_offers_one_grounded_initiative_and_rest_is_silent`
builds its fake clock from `datetime.now(UTC).replace(hour=12)`. Between 00:00
and 12:00 UTC that timestamp is ahead of PostgreSQL `now()`. The run window then
cannot match the `llm_usage` row, so admission conservatively falls back to the
full reservation and the second cycle can exceed the default 12,000-token daily
budget. The test passed in the afternoon UTC and failed shortly after UTC
midnight. This is a pre-existing test-clock sensitivity, not a regression from
this harness; the acceptance tests use generous budgets for multi-cycle runs and
use the fake clock explicitly for budget denial.

## Observed behavior to be aware of

A chosen rest does not just move the next check out by one interval. The
admission step has already set `next_at = now + interval`, and the rest commit
adds another interval (`GREATEST(next_at + interval, ...)`). With a four-hour
interval, the next check after a rest is eight hours out. The code documents
this as "at least one full interval" and the tests assert a sane one-to-two
interval window rather than a narrower one. This was recorded while building
the harness; it is not treated as a failure of the acceptance target.
