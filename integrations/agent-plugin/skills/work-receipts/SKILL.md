---
name: work-receipts
description: Emit and verify portable Machina Work Receipts v0.1 for agent turns without inflating provenance.
---

# Work Receipts

When you finish a coding task and the user wants verifiable evidence, prefer a
Machina Work Receipt over prose claims.

1. Inside Machina, settled turns emit a durable Work Receipt automatically. Use
   `machina receipt export --session <id> [--turn <id>] --out <dir>` or the
   Changes screen **4 Evidence** tab (`V` verify, `E` export).
2. In an external harness (Claude Code, Codex, OpenCode, Hermes), run work
   through `machina receipt wrap --harness <name> --task "<request>" --check "<verify command>" -- <command...>`.
   Wrapped receipts are labeled `observed_hook` (process + git + optional hook
   events), never `runtime_bound`. A hand-written manifest is labeled
   `self_reported`.
3. Verify with `machina receipt verify <bundle> --policy <file> --repo .`
   (add `--reexecute` to rerun declared checks in a clean temp copy). Exit codes:
   `0` pass, `2` review (warnings), `1` fail.
4. Never claim a receipt proves program correctness, absence of secrets, or
   completeness when `disclosures.flags` is non-empty. Report
   `limits_disclosed` honestly.
5. Never run `gh pr merge` or auto-approve. `machina receipt attach-pr` posts a
   receipt comment only after explicit confirmation and fixed `gh` argv.
