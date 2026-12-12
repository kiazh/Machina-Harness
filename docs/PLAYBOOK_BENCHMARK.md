# Playbook benchmark

`tools/bench_playbooks.py` is a deterministic, self-verifying task per harness
playbook. It checks task success with code, not an LLM judge, and records the
playbook Machina actually selected from the durable audit trail.

```bash
.venv/bin/python tools/bench_playbooks.py --list
.venv/bin/python tools/bench_playbooks.py --playbooks all \
  --provider opencode-go --model muse-ember-1.1-free --effort max \
  --out /tmp/playbook-bench.json
```

Each row reports:

- expected and selected playbook
- pass/fail from the task's checker
- wall time
- request count, prompt/completion/cache tokens from `machina usage`

The suite is sequential on purpose: all tasks share one database and one
provider account, so parallel runs would contaminate latency and rate-limit
measurements. Each task also has its own timeout (the design build gets 600s);
`--timeout` overrides every task. Set `MACHINA_BENCH_KEEP=1` to keep a task's
temporary workspace for inspection.

## Tasks

| Playbook | Task |
| --- | --- |
| bug-fix | Fix a failing arithmetic test. |
| feature | Add `slugify` with tests. |
| refactor | Extract `discount_for` without changing behavior. |
| perf | Make `sum_squares` linear and keep the result. |
| review | Find the seeded off-by-one in a diff. |
| research | Find the current release code in local docs. |
| explore | Map a small package's entry point and call flow. |
| complex | Add `restock`, fix negative stock, add a regression test. |
| design | Build a small responsive landing page. |
| web | Extract a price from a loopback HTTP fixture. |

## Design autonomy

The design playbook now tells the harness to use `design_extract` or the
`design-taste` skill when a reference URL or screenshot is present, and to
delegate a focused design review with `delegate_task` after the first complete
pass. A reference-design task also routes the `design-taste` skill
automatically. The benchmark verifies the selected playbook, not just the final
file.
