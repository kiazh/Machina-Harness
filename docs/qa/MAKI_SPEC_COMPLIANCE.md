# Maki project spec — compliance matrix

Source: `/Users/shadow/Downloads/MAKI_PROJECT_SPEC.md` (2026-11-30).
This is an evidence index, not a claim that every capability is finished.

| Spec acceptance criterion | Current evidence | State |
|---|---|---|
| Bounded personal activity without an assigned goal | `tests/test_resident_life.py` (79 focused acceptance tests); live calculator cycles on 2026-11-29; journal-write carve-out, one JSON repair, and failure reasons landed | Works; a clean live 24-hour run is still pending |
| Personal project over days, real artifacts, history | `~/.machina/resident-life/7996765c…js` → `d732fcad…txt`; revisions differ; project `8ddec996…` has engagements, question, observation, reflection | Pass |
| Interests/self-model update from real experiences | `resident_self_updates` rows carry run IDs and revisions; interest strength 0.32, two evidence events | Works; reflection stale since 08:09 |
| Quiet idle and reliable suspension | `presence` gap 3 s at 04:17; idle CPU 0.0–0.7%; profile pause/suspend tests | Pass for idle; a clean unattended day is not yet proven |
| Natural conversation, context, initiative, quiet hours | `tests/test_resident_acceptance.py`, `test_resident_initiative.py::test_quiet_hours_defer_without_losing_the_item`, QA Talk turns | Pass (scripted quiet-hours tests + live conversation) |
| Multi-step useful work through APIs/browser/GUI | QA approvals; Chrome open/read succeeded with real Screen Recording; Gmail compose/send; desktop schema preload fixed so workers act instead of looping on tool_load | Works; a click E2E is blocked only by the locked screen |
| Authorized email verified, no duplicates after interruption | Gmail “Message sent” receipt; one-shot approval claim tests (`test_sequence_waits_and_continues_same_action_once_without_replaying_results`, duplicate-resolution rejection) | Pass: sent once, verified, and a consumed approval cannot execute twice |
| Hotel research and authorized booking | No live connector/booking test in this tree | **Gap** |
| Pause/cancel an individual task without erasing continuity | `tests/test_workflow_live_approvals.py`, `test_gateway_operations.py`; QA Pause/Resume/Stop | Pass |
| Restart recovery and uncertain-effect reporting | `test_turn_lifecycle.py`, restart reconciliation, live gateway restarts; life failures now store `resident_life_runs.error` and the Journal shows "Why this cycle stopped" | Pass |
| Authority cannot be expanded by prompt/page/agent/goal | `test_resident_delegation_authority.py`, permissions tests, approval-turn scope tests | Pass |
| Notch reflects actual state, readable/accessibility | QA sweep + final build: top-attached rounded shell (30 pt top/bottom corners, 520→680 per tab), Command–` hold-to-talk with live meter, buddy reactions, clean Talk, 50-toggle stress, all four TCC grants | Built and installed; final physical voice/visual pass blocked by the lock screen |
| Model change preserves identity/history/workspace | `test_resident_self.py::test_model_change_keeps_identity_projects_and_workspace` switches the session model/provider and reloads the durable identity, project, and workspace | Pass (scripted DB test) |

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
3. The personal life cycle's two known failure modes are fixed (journal-write carve-out, one JSON-only repair for a truncated proposal) but not yet proven over a clean 24-hour live run.
4. The 24-hour clock must be restarted on a frozen build with no development restarts.
5. Voice push-to-talk, the listening surface, and the final rectangular notch shape are being implemented in the current UI pass; they are not claimed here until the build and E2E evidence land.
