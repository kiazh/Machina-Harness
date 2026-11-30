# Maki project spec — compliance matrix

Source: `/Users/shadow/Downloads/MAKI_PROJECT_SPEC.md` (2026-11-30).
This is an evidence index, not a claim that every capability is finished.

| Spec acceptance criterion | Current evidence | State |
|---|---|---|
| Bounded personal activity without an assigned goal | `tests/test_resident_life.py` (77 focused acceptance tests with a scripted provider and disposable PostgreSQL); live calculator cycles on 2026-11-29 | Works, but 3 of 7 live cycles failed (journal-write approval, two unusable proposals) |
| Personal project over days, real artifacts, history | `~/.machina/resident-life/7996765c…js` → `d732fcad…txt`; revisions differ; project `8ddec996…` has engagements, question, observation, reflection | Pass |
| Interests/self-model update from real experiences | `resident_self_updates` rows carry run IDs and revisions; interest strength 0.32, two evidence events | Works; reflection stale since 08:09 |
| Quiet idle and reliable suspension | `presence` gap 3 s at 04:17; idle CPU 0.0–0.7%; profile pause/suspend tests | Pass for idle; a clean unattended day is not yet proven |
| Natural conversation, context, initiative, quiet hours | `tests/test_resident_self.py`, `test_resident_acceptance.py`, QA Talk turns, initiative events | Works; quiet-hours policy needs a live check |
| Multi-step useful work through APIs/browser/GUI | QA approvals and desktop runs; Chrome open/read succeeded with Screen Recording; Gmail compose/send | Works; the final Send click was operator-approved, and the panel-yield fix is in the QA build |
| Authorized email verified, no duplicates after interruption | Gmail “Message sent” receipt; approval/duplicate tests (`test_approval_*`, `test_maki_mail_workflow`) | Sent once; duplicate-after-restart needs a scripted live test |
| Hotel research and authorized booking | No live connector/booking test in this tree | **Gap** |
| Pause/cancel an individual task without erasing continuity | `tests/test_workflow_live_approvals.py`, `test_gateway_operations.py`; QA Pause/Resume/Stop | Pass |
| Restart recovery and uncertain-effect reporting | `test_turn_lifecycle.py`, restart reconciliation, live gateway restarts | Pass for turns; life failures need a stored reason |
| Authority cannot be expanded by prompt/page/agent/goal | `test_resident_delegation_authority.py`, permissions tests, approval-turn scope tests | Pass |
| Notch reflects actual state, readable/accessibility | QA sweep `docs/qa/2026-11-30-ui-feature-sweep.md`; native tests | Six bugs fixed; five visual retests blocked by lock screen |
| Model change preserves identity/history/workspace | Identity/profile/projects live in PostgreSQL; no live model-switch test | **Gap** (durable by construction, unverified live) |

## Eval commands

```bash
# Focused resident/life acceptance (scripted provider + disposable PostgreSQL)
DB="machina_desktop_test_$(openssl rand -hex 16)"; createdb "$DB"
export MACHINA_TEST_DATABASE_URL="postgresql://$(whoami)@localhost:5432/$DB" MACHINA_HISTORY_SQL_TEST=1
./.venv/bin/python -m pytest tests/test_resident_acceptance.py tests/test_maki_harness_handoff.py tests/test_resident_life.py -q
dropdb "$DB"

# Full product gates
./.venv/bin/python -m pytest tests -q
./.venv/bin/python tools/architecture_report.py --check
./.venv/bin/bandit -r machina/ tools/ -ll -s B608
```

## Honest gaps

1. Hotel/booking end-to-end is not implemented or tested.
2. No live model-switch test proves identity continuity (the state is durable, but the criterion is unverified).
3. The personal life cycle fails too often: one `.machina` journal write was misclassified as a security-settings change, and two proposal calls returned no usable plan. The journal carve-out is fixed; the proposal repair is still open.
4. The 24-hour clock must be restarted on a frozen build with no development restarts.
5. Voice push-to-talk, the listening surface, and the final rectangular notch shape are being implemented in the current UI pass; they are not claimed here until the build and E2E evidence land.
