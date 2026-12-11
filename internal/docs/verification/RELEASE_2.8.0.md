# Machina 2.8.0

Token-efficiency release: prefix-stable tool discovery.

## Tool Search and stable invocation

Machina's default surface already deferred extension schemas, but `tool_load`
added newly loaded schemas to the provider tool list on the next step. That
mutated the cached prefix and forced the history to be re-read as uncached
input.

This release adds the MiniMax Code-style split:

- **`tool_search(query)`** ranks deferred tools with BM25 over names,
  descriptions, and parameter names. It returns matching schemas as a tool
  result, not as provider declarations.
- **`tool_invoke(name, arguments)`** is a stable wrapper. The tool batch
  expands it to the target before permission evaluation, so the target's
  validation, effects, and approvals are unchanged.
- The provider tool list stays byte-identical across the turn: core tools plus
  `tool_search` and `tool_invoke`. Only compaction rewrites the window.
- `tool_load` remains available for direct loading, but it is the legacy path
  because it mutates the prefix.
- The search set is captured before dynamic projection, so delegated agents
  cannot discover role-hidden tools.

Measured on the default install: **992** resident tool-schema tokens for 11
tools versus **5,756** for all 73 registered tools — 82.8% smaller. The full
capability catalog stays on demand.

## Ember 1.1 max compatibility

The OpenCode Go `thinking` toggle is only valid for DeepSeek. Ember and other
Go routes reject it with HTTP 400; the provider now omits it unless the model
actually supports the toggle.

## What we adopted from MiniMax Code

The design follows “MiniMax Code: Harness Engineering for Agent Efficiency”
(arXiv 2612.13801, §3.2): deferred schemas travel in conversation results, the
declaration bytes stay frozen, and tool changes do not rewrite the cached
prefix. We did **not** implement their programmatic tool-calling runtime
(`run_code`), asynchronous compaction at 60% of the window, or compact
browser/computer perception; those remain the next token-efficiency targets.

## Verification

- Backend: 2058 passed, 125 skipped.
- Architecture ratchet clean.
- Ruff check and format clean.
- Token budget baseline updated deliberately for the two new resident tools.
- Reproducible launcher and setup-source builds verified.
- Wheel/sdist artifact checks pass.

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
