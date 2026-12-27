# Machina 2.10.23

Make Discord/chat app actions work on the first try.

## What changed

- **Headed native control by default:** `computer` native app actions now default
  to `headed=true`, so visible app controls that need real focus or keyboard
  delivery (Discord’s composer, Messages, chat fields) work without a failed
  headless attempt first. Pass `headed=false` only for background semantic
  actions.
- **Stop unrelated worker reuse:** delegation boilerplate (`computer`, `tool`,
  `operator`, `app`, `launch`, `observe`, `read`, `headed`, `open`, `send`, ...)
  is excluded from reusable-child matching. An “open Discord…” task no longer
  inherits the previous Calculator worker chat; real follow-ups that share the
  subject still reuse the worker.
- **Chat-app prompt guidance:** worker/coordinator guidance now says to
  click/focus the composer, type the message, press Return, verify the sent
  bubble with `read`, and switch to headed `type` instead of retrying
  `set_value` after a state-mismatch error.
- **Token baseline:** `tool_schema_default` 1,015 and `tool_schema_full` 6,858
  for the schema’s `headed` default.

## Verification

- Focused tests passed: `test_computer_tool.py`, `test_computer_guard.py`,
  `test_subagent_followup.py` (including new boilerplate-reuse regression),
  `test_token_bench.py`, `test_self_model.py`, `test_research_prompts.py`,
  `test_agency_browser_fallback.py`, `test_maki_live_apps_bench.py`,
  `test_unbacked_delegation_guard.py`, plus resident prompt-budget tests.
- Incident trace: the 03:15 prompt delegated and sent “hi chud” to Bloofi at
  03:17, then Maki confirmed at 03:18, but only after failed headless
  `type`/`set_value` retries and a reused Calculator worker context. Those two
  causes are fixed above.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.23.tgz`: `1baceb72a6e8c34d78f8ae634b487d14a64deb0ba34f54eb12fc1c154193d61d`
- `machina-setup-source-2.10.23.tar.gz`: `1f5c0b75d1d7140c71cbf9fdc192b149a37f7e30d7ca57b736e73ee758010009`
