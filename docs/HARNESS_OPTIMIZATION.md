# Harness optimization: evolve the harness, not the model

`tools/harness_optimize/loop.py` is the closed loop behind
[`search`](../tools/harness_optimize/search.py): a fixed model, a frozen
task suite, one bounded mechanism change per candidate, deterministic trials,
and promotion only when the pooled score clears a noise-aware margin.

The design follows the “Don’t Train the Model, Evolve the Harness” result:
operational failures (wrong file landing, empty deliverables, runaway turns)
dominate long-horizon losses, and code-level harness fixes transfer better than
model-specific prompt playbooks. Variants therefore change *mechanisms*, not
prompts or weights.

## The loop

```text
freeze suite ──► baseline (3 trials)
                     │
                     ▼
        proposer reads dev evidence
                     │
           one mechanism change
                     │
                     ▼
        candidate (3 dev trials)
                     │
      pooled score + all-pass − tokens
                     │
          delta ≥ min_delta ? promote : reject
                     │
                     ▼
       frontier lineage / orphan history
                     │
                     ▼
     held-out test once (never fed back)
```

Properties:

- **Fixed model.** The suite names the model; variants never change it.
- **One mechanism per candidate.** The proposer sees the champion’s current
  values and must return a different value for exactly one knob.
- **Three trials minimum.** `PromotionConfig.trials_required` defaults to 3.
- **Pooled score.** `mean(score) + all_pass_bonus − token_cost_per_1k ×
  mean_tokens/1000`.
- **Min-delta.** A candidate replaces the champion only when its pooled score
  beats the champion’s *recomputed* score by at least `min_delta` (default
  0.02). Stored historical scores are ignored.
- **Contamination guard.** Any candidate trial marked `used_held_out`
  disqualifies the candidate. The loop itself only runs held-out tasks after
  the search and records them in `test_report.json`; they never enter the
  proposer observation or the promotion ledger.
- **Orphan lineage.** A candidate whose parent was rejected cannot promote
  until re-parented onto the frontier. Rejected history stays auditable.

## Mechanisms

Variants are validated against a closed allowlist in
[`machina/core/harness_variant.py`](../machina/core/harness_variant.py).
There is no arbitrary code, prompt text, or permission change.

| Mechanism | Default | Range | Effect |
| --- | ---: | ---: | --- |
| `deliverable_gate` | true | bool | Verify named output files and emit one nudge |
| `force_edit_turns` | 0 | 0–20 | Disable read/search until a source edit exists |
| `max_churn_writes` | 4 | 2–12 | Rewrites of one file before a reflection nudge |
| `edit_nudge_turns` | 10 | 4–40 | Turns without any edit before the first nudge |
| `wrap_up_turns` | 4 | 1–12 | Turns reserved for convergence |
| `wrap_up_tool_calls` | 10 | 4–40 | Tool calls reserved for convergence |
| `checkpoint_turns` | 60 | 10–120 | Soft reflection checkpoint |
| `max_turns` | 500 | 40–500 | Hard turn cap |
| `max_tool_calls` | 1200 | 80–1200 | Hard tool-call cap |
| `lean_tools` | true | bool | Project only repair-relevant tools |

The active variant is read from `MACHINA_HARNESS_VARIANT` (inline JSON or a
file path). Absent or invalid → the harness is unchanged. The runner exports it
to every trial; `TaskRunPolicy` applies it for that turn. Explicit constructor
arguments still win over a variant.

For a live session, apply the champion with:

```bash
python -m tools.harness_optimize apply --out .machina/harness --export
# export MACHINA_HARNESS_VARIANT='{"mechanisms":{...},"variant_id":"v-..."}'
```

## Suite and runner contract

A suite is a JSON file with `dev` and optional `test` tasks:

```json
{
  "name": "my-harness-suite",
  "model": "opencode-go/muse-ember-1.1-free#max",
  "runner": ["./bin/run-task", "{prompt}"],
  "tasks": [
    {
      "task_id": "write-report",
      "split": "dev",
      "prompt": "Write output/report.md with the findings.",
      "verify": ["test -s output/report.md"],
      "timeout": 600
    },
    {
      "task_id": "write-report-heldout",
      "split": "test",
      "prompt": "Write output/result.md with the findings.",
      "verify": ["test -s output/result.md"],
      "timeout": 600
    }
  ]
}
```

The runner is an argv template, never a shell. Placeholders:
`{prompt}`, `{task_id}`, `{model}`, `{workspace}`, `{trial}`,
`{variant_id}`, `{variant}`. If `{prompt}` is absent, the prompt is appended.
Every run receives:

```text
MACHINA_HARNESS_VARIANT       full variant JSON
MACHINA_HARNESS_TASK_ID       task id
MACHINA_HARNESS_TRIAL         1-based trial number
MACHINA_HARNESS_WORKSPACE     per-trial workspace
MACHINA_HARNESS_MODEL         suite model
```

`verify` commands run in the workspace after the harness exits. Score is the
fraction that pass; a non-zero harness exit or infrastructure failure forces
zero. Tokens are read from `Tokens: N` (Machina’s CLI line) or a JSON
`"tokens": N`. The suite’s `workspace` may point at a fixture directory; each
trial gets a fresh copy.

Machina’s default runner is:

```text
python -m machina run "{prompt}" --mode workspace
```

Benchmark runs need the same provider/database/permission setup as any
headless `machina run`. For tasks that require terminal/network/system effects,
use a runner wrapper that provisions the right grants; the optimizer does not
bypass the permission broker.

## Proposers

- `command` (default) sends the observation to an external model. The default
  argv is `opencode run --format json --archived --model {model} {prompt}` and
  the default model is `DEFAULT_PROPOSER_MODEL`
  (`opencode-go/muse-ember-1.1-free#max`). The parser accepts OpenCode JSONL
  or a plain JSON object.
- `grid` enumerates mechanisms deterministically, no model call. Use it in CI,
  offline runs, or when the proposer is unavailable.
- `none` runs the baseline only.

The proposer sees only dev aggregate scores, history, and the mechanism
catalog. It never sees held-out prompts, task ids, or results.

## CLI

```bash
python -m tools.harness_optimize init --suite suite.json --out .machina/harness
python -m tools.harness_optimize run --out .machina/harness \
  --proposer command --candidates 6 --trials 3
python -m tools.harness_optimize status --out .machina/harness
```

`--baseline variant.json` starts the search from a known-bad harness (for
example, one with the deliverable gate disabled). `--max-consecutive-rejections`
controls the stop rule. Without `--baseline`, the baseline is the default
harness.

```bash
python -m tools.harness_optimize apply --out .machina/harness --export
```

Artifacts under the output directory:

```text
state.json          frontier, variants, candidates, decisions, test report
suite.json          frozen suite copy
variants/*.json     every evaluated variant
proposals/*.json    proposal + rationale per candidate
trials.jsonl        per-task trial evidence
test_report.json    held-out comparison (after search)
report.md           human-readable summary
runs/               per-trial workspaces (unless pruned)
```

`--fresh` clears prior run state. Without it, the loop resumes from the stored
frontier.

## Limits

- A candidate changes one bounded mechanism; prompt text, model weights, and
  permission policy are outside the search space.
- Promotion is only as good as the verifiers. A verifier that passes a hollow
  deliverable will promote a hollow variant.
- Held-out results are descriptive. The loop never iterates on them.
- The default max candidate budget is 6 and the stop rule is three consecutive
  rejections; both are CLI options, not claims about convergence.
- This is not a substitute for task design. Dense, repeatable verifiers are the
  hard part, exactly as in the published harness-optimization work.
