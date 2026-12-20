# Machina Receipts Agent Plugin

This Agent Plugin wires external harnesses to Machina's Work Receipt v0.1
verifier and observation hooks. It is an **alignment package**, not a
certified plugin: it uses the standard `plugin.json` / `mcp.json` / `hooks.json`
layout and a `SKILL.md` so harnesses can import it without a custom protocol.

## What it does

- **MCP tools** (`mcp.json`): exposes the inbound Machina MCP server with
  `receipt_status`, `receipt_verify`, and `receipt_emit`.
- **Observation hook** (`hooks.json` + `hooks/machina_receipt_hook.py`):
  records only event type, hook name, tool name, timestamp, and a hashed
  session id to `~/.machina/receipts/hooks/current.jsonl` (0600). It never
  records prompts, tool arguments, output, paths, or credentials.
- **Skill** (`skills/work-receipts/SKILL.md`): tells the agent how to wrap,
  verify, and report receipts honestly.

## Harness usage

```bash
# Claude Code / Codex / OpenCode / Hermes (any command shape):
machina receipt wrap --harness claude-code \
  --task "Fix parser bug" \
  --hooks-file ~/.machina/receipts/hooks/current.jsonl \
  --check "pytest -q" \
  --out ./receipt-bundle -- claude -p "Fix parser bug"
```

Provenance labels are deliberately conservative:

| Receipt source | `provenance_level` | Meaning |
| --- | --- | --- |
| Machina-native turn lifecycle | `runtime_bound` | Durable turn, broker approvals/claims, tool journal, snapshot, usage |
| External wrap / hook events | `observed_hook` | Process exit, git diff, optional hook events observed; internal approvals not verified |
| Verifier clean-copy rerun | `reexecuted` | Effective level in the verification report after `--reexecute` passes |
| Hand-written external manifest | `self_reported` | Claims only; policy must opt in explicitly |

Copy `hooks.json` and the hook script into the harness hook configuration
(Claude Code uses the same `PreToolUse`/`PostToolUse`/`Stop` event names). No
provider auth or secrets files are read or modified by this plugin.
