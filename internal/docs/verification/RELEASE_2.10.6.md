# Machina 2.10.6

Cancellation recovery and an honest token-rate counter.

## Cancel no longer leaves the turn stuck

Two races could leave the UI waiting on a turn the gateway never cancelled:

- Cancelling while `prompt.submit` was still pending sent one `prompt.cancel`
  for a turn the gateway had not registered yet, then never retried.
- The gateway checked `_turns` before checking `_starting_turns`, so a cancel
  that landed in the starting window could return `cancelled: false`.

The UI now records the cancel request, re-issues it once the accepted turn id
is known, and retries briefly while the in-flight guard still exists. The
gateway checks the starting-turn registry first, so a cancel during startup is
honoured.

## Generated-token rate

`tok/s` was calculated from total processed tokens (prompt + context + output),
which made local models look hundreds of times faster than their real
generation speed.

Provider completion tokens are now tracked through the turn and included in
the terminal event. The summary shows generated output explicitly and computes
the rate from generated tokens:

```
done in 1m33s · 18 tools · 72k tokens · 2.4k out · 26 tok/s
```

Older streams without a completion breakdown keep the previous fallback.

## Verification

- UI: **1494 passed, 6 skipped**.
- TypeScript, ESLint, architecture ratchet, Python compile, and protocol event
  validation: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.6.tgz`:
    `9307b957b6d89121f7834298f1cee757202d3a1fa687b07062bef94d7f848e1f`
  - `machina-setup-source-2.10.6.tar.gz`:
    `b05e2f688d196f999dd5426d5e9061e2faa93c44fed36776d18b4f3a394601f2`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
