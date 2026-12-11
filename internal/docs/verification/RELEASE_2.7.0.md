# Machina 2.7.0

Minor release for the closed-loop harness optimizer.

## Evolve the harness, not the model

`python -m tools.harness_optimize` now runs a complete propose → trial → promote
loop against a frozen task suite while the model stays fixed.

- **Bounded variants.** A candidate changes exactly one mechanism:
  deliverable gating, forced-edit turns, churn/edit nudges, wrap-up reserves,
  reflection checkpoints, turn/tool caps, or lean tool projection. Values are
  validated against a closed allowlist; there is no arbitrary code, prompt
  text, or permission change.
- **Deterministic promotion.** Three-trial minimum, pooled score with an
  all-pass bonus and token-cost penalty, minimum promotion delta, incumbent
  recomputation from raw trials, contamination rejection, and frontier/orphan
  lineage.
- **Held-out discipline.** Test tasks run only after the search and never enter
  the proposer observation or the promotion ledger.
- **Proposers.** The default proposer is Ember 1.1 max through the OpenCode
  CLI. `--proposer grid` explores every mechanism without a model call;
  `--proposer none` evaluates the baseline only.
- **Runner contract.** Any harness can be optimized through an argv template
  with a frozen suite, per-task verifiers, isolated trial workspaces, and
  bounded stdout/stderr evidence. The default runner is headless
  `machina run`.
- **Artifacts.** `state.json`, `variants/`, `proposals/`, `trials.jsonl`,
  `test_report.json`, and `report.md` are written under the output directory.
  Runs resume from the stored frontier.
- **Apply.** `python -m tools.harness_optimize apply --export` prints the champion
  as `MACHINA_HARNESS_VARIANT`; invalid or absent variants leave the harness
  unchanged.

The optimizer is repo-only maintainer tooling: the wheel and the npm/setup
source archive ship only the tiny variant reader (`machina/core/harness_variant.py`),
not the search loop. See `docs/HARNESS_OPTIMIZATION.md`.

## Harness discipline

- Named deliverables are verified at their exact paths: missing, empty,
  wrong-directory, and scratch-only outputs are detected.
- Relative deliverable paths bind to the session's resolved workspace.
- Unambiguous chunked-write clobbers are reassembled; ambiguous revisions are
  left alone.
- Unmet deliverables produce one bounded completion-adjacent nudge. No hard
  stops and no tool blocking.

## OAuth and browser certification

- Revocation sends `client_id` for `client_secret_post` clients and omits it
  for Basic-authenticated clients, per RFC 7009.
- A denied consent renders an explicit error page.
- Real-browser certification covers consent, callback, refresh, revocation,
  denial, and invalid state.

## Verification

- Backend: 2045 passed, 125 skipped.
- Pinned DevTools OAuth regression suite: 226 passed, 9 skipped.
- Real-browser OAuth certification: 7 passed across 3 consecutive runs.
- Multi-MCP lifecycle: 4 passed across 2 runs.
- Live Ember 1.1 max proposer smoke returned valid one-mechanism proposals
  through the OpenCode JSONL transport.
- End-to-end CLI smoke with a fixture runner promoted a candidate and produced
  the full artifact set; the grid proposer and resume path were exercised.
- End-to-end Machina promotion with a fixed loopback mock model: with the
  deliverable gate disabled the harness failed all 9 dev task trials; the grid
  candidate enabling the gate passed all 9 and was promoted with the token-cost
  penalty applied.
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
sessions. Replace the launcher with 2.7.0 and run `machina`.
