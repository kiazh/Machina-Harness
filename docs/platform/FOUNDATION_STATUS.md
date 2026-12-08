# Platform foundation status

This file is deliberately blunt: a tested seam is not the same as an integrated
path. Do not present an item as shipped until its consumer is live.

| Item | Wired? | Consumer | Risk if left |
|---|---|---|---|
| Slash-command rename | yes | UI dispatch, help, self-knowledge, docs | User muscle memory only |
| `platform.contract` | yes | gateway method + generated TS + canonical dispatch | None; read-only metadata, every advertised op resolves |
| Canonical operation aliases | yes | gateway dispatch, HTTP turn/control guards, generated TS | None; unknown names still fail closed |
| Canonical event vocabulary | yes | `platform.contract` derives from the live protocol schema | None; no second event model |
| Policy-rule engine | yes | broker `guard` + `/permission rules` + `policy.list` | None; deny/ask/allow are live |
| Plugin manifest validation | yes | `platform.plugins` discovery + `/plugins` | None; manifests parse before execution |
| Plugin execution host | yes | `plugin_call` agent tool + approval broker | Plugin runs as the installing user; capability envelope is not an OS sandbox |
| `local` profile | yes | `platform.contract` topology detection | Docker/native PostgreSQL requires a supported host or an existing server |
| Generated HTTP/SSE client | yes | `packages/contracts/src/client.ts`, `ui/test/http-sdk.test.ts`, generator `--check` | Regenerate when the contract changes |
| Setup wizard | yes | `machina setup --wizard`, Unix/PowerShell installers | OAuth still requires human consent |
| Native PostgreSQL provisioning | yes | installer + `machina.db.native_provision` | Live apt/dnf/pacman paths need fresh-host acceptance |
| Token budget gate | yes | `tools/bench_token_budget.py`, `tests/test_token_bench.py` | Measures text surfaces, not provider templates |
| TypeScript plugin SDK + hooks | yes | `examples/plugins/sdk/typescript`, `tests/test_plugin_runtime.py` | Observational hooks only |

## Hard rules for the next slices

1. **No new public surface without a consumer.** A module, endpoint, or method
   lands with the adapter that uses it and an end-to-end test.
2. **One event schema.** `platform.contract` derives its event vocabulary from
   `machina/protocol/events.json`. Do not add a parallel event model or a
   translation layer that can drift.
3. **No platform metadata in prompts.** Contract/profile/rule/plugin metadata
   stays out of `FEATURES`, the system prompt, and memory extraction unless a
   measured token-budget change is explicitly approved.
4. **One memory path.** Both profiles use the same PostgreSQL `MemoryStore`
   and retrieval interfaces. Do not add a second storage model or memory path.
5. **Rules never authorize execution.** Policy rules produce allow/ask/deny.
   The digest approval and execution claim remain the security boundary.
6. **Delete the old path in the same change that completes the new one.** No
   indefinitely dual-wired REST/RPC/SSE/MCP paths.

## Remaining REST/RPC overlap

- REST `GET /sessions/{id}` builds a bounded `get_chunks` history and redacts
  every entry. Gateway `session.resume` reads the transcript store with a
  different bound and does not apply per-entry redaction. The shapes differ
  materially today, so forcing one serializer would change a public body.
- REST `POST /approvals/{id}/resume` has no gateway continuation method. The
  gateway resolves an approval and the waiting in-process turn continues;
  HTTP must validate and start a streaming continuation itself. The shared
  seam is the durable approval record and digest claim, not a second endpoint.

## Next integration order

1. Fresh-host acceptance for both installers without Docker. Native PostgreSQL
   now has a live macOS acceptance run; Linux package-manager and service paths
   remain.
2. One REST surface over the canonical service. Approvals list/resolve,
   session delete, session edits, and context reads now share the gateway's
   services. Remaining overlap: REST session read/history uses a bounded
   `get_chunks` view while gateway `session.resume` uses the transcript reader,
   and REST approval resume has no gateway continuation equivalent to share.
3. Plugin transforms/tool-schema promotion and ecosystem breadth.
4. Native-provider compaction checkpoints.
5. Head-to-head task suite. A first-request token benchmark is published;
   task success, total tokens, and cost remain unmeasured.
