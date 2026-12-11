# Machina 2.6.3

Release for OAuth certification fixes and harness discipline.

## Harness discipline

Machina now verifies that named deliverables actually land, and decides
harness-search promotions deterministically.

- **Deliverable verification.** When a task names an explicit output file,
  Machina tracks successful writes, checks the named path at completion, and
  reports `missing`, `empty`, `wrong_directory`, or `scratch_only`. Vague
  prompts and ordinary chat extract no contract.
- **One bounded nudge.** Unmet deliverables produce a single completion-adjacent
  nudge. It never stops a turn or blocks a tool.
- **Workspace binding.** Relative deliverable paths resolve against the
  session's pinned workspace, not the process working directory.
- **Chunked-write recovery.** Successive full-file writes that were meant as
  appends are reassembled only when the evidence is unambiguous; revisions are
  left untouched.
- **Harness-search promotion.** Trial bookkeeping supports 3-trial aggregation,
  pooled score with all-pass bonus and token-cost penalty, min-delta promotion,
  incumbent recomputation from raw trials (no stale weights), a held-out
  contamination guard, and frontier/orphan lineage. `DEFAULT_PROPOSER_MODEL`
  names Ember 1.1 max as configuration only; promotion paths never call a
  model.

See `docs/HARNESS_DISCIPLINE.md`.

## OAuth and browser certification

- OAuth revocation sends `client_id` for `client_secret_post` clients and omits
  it for Basic-authenticated clients, per RFC 7009.
- A denied consent now renders an explicit error page instead of a blank
  callback.
- Real-browser certification covers consent, callback, refresh, revocation,
  denial, and invalid state across repeated runs.

## Verification

- Backend: 2025 passed, 125 skipped.
- Pinned DevTools OAuth regression suite: 226 passed, 9 skipped.
- Real-browser OAuth certification: 7 passed across 3 consecutive runs.
- Multi-MCP lifecycle: 4 passed across 2 runs.
- Ruff check and format clean.

## Install

```bash
npm install -g machina-harness
machina
```

The npm package has no lifecycle script; the first `machina` launch runs
guided Setup. Homebrew, Bun, the release tarball, and the PowerShell installer
behave the same way.

## Upgrade

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. Replace the launcher with 2.6.3 and run `machina`.

This release includes the Ember OAuth fixes that were not in 2.6.2.
