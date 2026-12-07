# Platform foundation status

This file is deliberately blunt: a tested seam is not the same as an integrated
path. Do not present an item as shipped until its consumer is live.

| Item | Wired? | Consumer | Risk if left |
|---|---|---|---|
| Slash-command rename | yes | UI dispatch, help, self-knowledge, docs | User muscle memory only |
| `platform.contract` | yes | gateway method + generated TS contract | None; read-only metadata |
| Canonical event adapter | no | tests only | Dead code and a second event model |
| Policy-rule engine | no | tests only | Rules that do not guard anything |
| Plugin manifest validation | no | tests only | A plugin ABI with no loader |
| `local` profile | no | contract matrix only | Clients planning around a runtime that does not exist |

## Hard rules for the next slices

1. **No new public surface without a consumer.** A module, endpoint, or method
   lands with the adapter that uses it and an end-to-end test.
2. **One authoritative store.** The canonical event adapter translates at the
   boundary; it must not create a second durable event log or transcript.
3. **No platform metadata in prompts.** Contract/profile/rule/plugin metadata
   stays out of `FEATURES`, the system prompt, and memory extraction unless a
   measured token-budget change is explicitly approved.
4. **No second memory path.** The local profile, if added, must implement the
   existing `MemoryStore`/retrieval interfaces and pass the same fencing,
   provenance, quarantine, and projection tests.
5. **Rules never authorize execution.** Policy rules produce allow/ask/deny.
   The digest approval and execution claim remain the security boundary.
6. **Delete the old path in the same change that completes the new one.** No
   indefinitely dual-wired REST/RPC/SSE/MCP paths.

## Next integration order

1. Canonical event adapter → live SSE/gateway emission + client consumption.
2. Policy rules → broker `guard` with allow/ask/deny → approval/claim tests.
3. Plugin host → discovery, manifest loading, capability enforcement, sample plugin.
4. Local profile → embedded storage adapter + same contract suite.
5. OpenCode-compatible client/plugin adapter only after the contract is live.
