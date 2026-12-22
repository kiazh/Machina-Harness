# Machina 2.10.17

Fleet keyboard navigation, nested Esc, text-only selection, durable approval
focus and subagent prompts, self-cleaning context/memory state, subagent reuse,
and Opensky/Freefall-inspired computer-use guardrails.

## What changed

- **Activity › Fleet**: up/down (`j`/`k`) move between card rows preserving the
  column; left/right (`h`/`l`) move linearly. The first `Esc` cancels an inline
  Fleet prompt or returns from detail to the card grid; the second `Esc` closes
  Activity back to Chat.
- **Text selection**: the skin selection highlight wraps only text glyphs;
  spaces, padding, borders, icons and UI chrome never get a background fill,
  and a mouse press on blank background no longer starts a selection.
- **Approval focus**: the keyboard router restores approval-card focus before
  decision keys, the review dock claims focus on click, and typing into the
  composer or moving focus to mode controls cannot freeze or consume decisions.
- **Subagent approvals and reuse**: child permission requests render in the
  visible parent chat, resolve against the child session id, and survive
  navigation/rehydration through `approvals.list` with `includeChildren`.
  Related follow-ups resume idle child chats; settled/failed children are
  cleaned after retention (1440 min), per-parent cap (4), or parent compaction,
  never touching live claims, pending approvals, resident sessions, or user
  sessions.
- **Context/memory self-cleaning**: hourly housekeeping prunes cold derived
  context/archive rows at 90/180 days (summaries, documents, checkpoints and
  Maki's resident session preserved), dedupes/stales/caps memories at
  `memory_max_per_agent` (5000), and never removes Maki's self-model, core
  memory, personal projects, growth notes, or RSI history. Legacy configs with
  explicit zero retention defaults migrate once and persist; later explicit
  zeros are respected. Added `/context cleanup` and `/memory cleanup [all]`
  plus `context.cleanup` / `memory.cleanup` RPCs.
- **Computer-use guardrails**: added `machina/tools/computer_guard.py` with
  deterministic `instant` commands, unique `locate` refs, atomic 1-8 step
  `run` batches, risk labels, a non-blocking acting lock, fresh post-action
  observations, `$last` ref chaining, and change-gated frames. Design credit to
  Opensky and Freefall is recorded in `THIRD_PARTY_NOTICES.md` and
  `docs/BROWSER.md`; Machina's broker and browser permission paths remain
  authoritative.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Python ruff check/format, UI typecheck/tests/lint, architecture ratchet,
  self-model freshness, conformance fixtures, contract checks, token-budget
  check, and packaged-artifact build check pass.
- Local regression run: 2721 Python tests passed (419 skipped), 1581 UI tests
  passed (7 skipped), 49 disposable-PostgreSQL lifecycle/housekeeping/computer
  tests passed.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.17.tgz`: `ef0a6cc17c55d8114d15fdc0b827f0d5ed0ed573be444d2d9bb759219bb97aca`
  - `machina-setup-source-2.10.17.tar.gz`: `5225271bf655931e9067c1a53c5d4b2130aa5b9f424217397af5218ae3c07915`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.17 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
