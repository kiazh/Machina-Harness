# Tasks

- [ ] Add the attempt ledger schema and store with dedupe and scope keys
  - verify: `pytest tests/test_attempt_ledger.py -q`
- [ ] Record failed tool attempts behind a config flag
  - depends on: Add the attempt ledger schema and store with dedupe and scope keys
  - verify: `pytest tests/test_attempt_ledger.py tests/test_tool_batch_phases.py -q`
- [ ] Retrieve and render a bounded do-not-retry block with reason and precondition
  - depends on: Add the attempt ledger schema and store with dedupe and scope keys
  - verify: `pytest tests/test_attempt_ledger.py -q`
- [ ] Inject the block into turn context under a token budget with selection telemetry
  - depends on: Retrieve and render a bounded do-not-retry block with reason and precondition
  - verify: `pytest tests/test_context_retrieval_db.py tests/test_attempt_ledger.py -q`
- [ ] Supersede or expire entries when a success or precondition change invalidates them
  - depends on: Record failed tool attempts behind a config flag
  - verify: `pytest tests/test_attempt_ledger.py -q`
- [ ] Build the trap suite and measure repeat-dead-end false suppression and token overhead
  - depends on: Inject the block into turn context under a token budget with selection telemetry, Supersede or expire entries when a success or precondition change invalidates them
  - verify: `python -m machina.research.attempt_bench --report docs/audit/2026-12-06/attempt-ledger.json`
