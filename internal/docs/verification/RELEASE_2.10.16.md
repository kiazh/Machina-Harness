# Machina 2.10.16

Fleet card layout, Maki notch packaging/relaunch, and live memory edits/lessons.

## What changed

- **Activity › Fleet cards**: two-column card grid (single column when narrow) with
  name, what it is doing, permissions needed, steer/run guidance, and `Enter`
  to open the full evidence/actions view. Prompt/confirm inputs use a focused
  overlay card. Live job/ACP updates, selection keys, mouse clicks/wheel, and
  confirmed actions are preserved.
- **Maki's notch packaged again**: additive desktop setup runs after installer
  auto-setup when the schema is ready (`MACHINA_SCHEMA_READY=1`), and the setup
  source archive now ships `notch/` + `signing.sh`, so `machina setup` / updates
  can rebuild and launch `~/Applications/MachinaNotch.app`.
- **`/memory` menu**: full-screen tabs for Stored memories, Learned notes
  (growth preferences/style/lessons), and Pending approvals. Supports click and
  keyboard navigation, add, edit content/category/importance, forget, search,
  category filter, approve/reject, refresh, and shows RSI revision; each write
  reloads immediately and is visible to the next turn without restart.
- **Memory correctness**: explicit writes are embedded; edits redact/re-embed
  and rebuild entity graph mentions/edges; approval submissions keep a vector
  and redaction metadata. Temporal attention (`machina/memory/attention.py`)
  breaks relevance ties using recency, importance, and access count.
- **Repeated-failure lessons**: `machina/memory/lessons.py` captures repeated
  failed tool calls as compact redacted growth lessons (no extra provider call)
  and refreshes RSI proposals; no lesson for a single transient failure.
- **Contracts/verification**: added `memory.update` to the gateway and generated
  contract files; feature coverage updated (317 gateway methods). Added
  regression tests for store edits/graph/embeddings, lessons, attention, notch
  setup schema-ready handling, memory menu, and Fleet cards.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Python ruff check/format, UI typecheck/tests/lint (1579 tests), architecture
  ratchet, self-model freshness, conformance fixtures, contract export check,
  and packaged-artifact build check pass.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.16.tgz`: `726ae9ecd16156e61abc0e34c8fbbed1c46d4ff5e097915607ff2eb0cd0ca870`
  - `machina-setup-source-2.10.16.tar.gz`: `68055f536c53c7b84c8ee8e38ea8460bdae52aed58132095f962ad5f84ba8718`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.16 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
