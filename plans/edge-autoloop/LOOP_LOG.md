# Edge Loop Log

## Iteration 0 — 2026-12-07 — foundation and boundary cleanup

Slice: canonical contract, profiles, policy-rule evaluator, plugin manifest,
command surface, contract introspection, boundary guards.

User outcome: one vocabulary and one contract; no-alias `/mode` vs
`/permission`; clients can read the contract without prompt cost.

Live consumer: `platform.contract` gateway method; generated TypeScript
contract; UI command surface.

Tests added: `tests/test_platform_contract.py`,
`tests/test_platform_boundaries.py`; DevTools self-knowledge and route-table
suites pass. Full repo suite: 1724 passed, 12 skipped. UI: 1453 tests, 0 fail.

Metrics: no prompt or memory code touched; boundary test forbids platform
metadata in prompt/compaction/memory modules. No baseline token change.

Old path deleted: unwired canonical event adapter removed before merge; legacy
slash-command aliases removed (explicit product decision).

CI: green. Merged: `aa54c9ae`.

Next: Phase A, slice 1 — canonical event adapter wired to live SSE/gateway
emission, with a real turn conformance test and one client consumer.

## Iteration 1 — 2026-12-07 — policy rules guard the live broker

Slice: ordered `policy_rules` from user config -> `PermissionBroker.guard`,
read-only `policy.list`, `/permission rules`.

User outcome: operators can auto-allow routine actions, force review, or hard
deny without weakening the digest approval and execution claim.

Live consumer: broker guard; `policy.list`; `/permission rules`.

Tests added: `tests/test_policy_rules_broker.py`; DevTools pin `7506541`.
Full repo suite at merge: 1724 passed, 12 skipped; UI: 1455 tests, 0 fail.

Metrics: no prompt/compaction/memory path touched. Rules add no per-turn model
tokens; only guarded actions pay the local evaluation cost.

Old path deleted: none; the previous risk decision remains the base layer.

CI: green. Merged: `3dd28e1d`.

Next: local profile with PostgreSQL kept.

## Iteration 2 — 2026-12-07 — local profile is real, PostgreSQL stays

Slice: keep the canonical PostgreSQL store; derive `local` from loopback
topology and `server` from an external host; report the active profile from
`platform.contract`; advertise vector search and fenced claims locally.

User outcome: one local profile that is honest about its guarantees, without a
second SQL model.

Live consumer: `platform.contract`; capability matrix; generated TypeScript.

Tests added: profile topology/override tests; DevTools server-profile
selection. Full repo suite: 1648 passed, 116 skipped; UI 1455/0 fail.

Metrics: no prompt or memory change. Local keeps the same memory and vector
path as server, so no second implementation exists to drift.

Old path deleted: the `server`-only hardcode in `platform.contract`.

CI: green. Merged: `16ad3379`.

Next: one event schema.

## Iteration 3 — 2026-12-07 — one live event schema

Slice: derive `EVENT_TYPES` and the event contract version from
`machina/protocol/events.json`; delete the unused seq/version envelope.

User outcome: `platform.contract` can no longer advertise event names the SSE
stream does not emit.

Live consumer: SSE/HTTP protocol validation; generated TypeScript; UI.

Tests added: event vocabulary equality; HTTP-stream frames validate against the
shared schema; DevTools compatibility window pin `6460c62`. Full repo suite:
1635 passed, 116 skipped; UI 1455/0 fail.

Metrics: no prompt or memory change; one less event model and zero translation
layer.

Old path deleted: `EventEnvelope`, `event_envelope`, `validate_event`, and the
`session.*` vocabulary in `platform.contract`.

CI: green. Merged: `76187415`.

Next: canonical operations must resolve to live methods.

## Iteration 4 — 2026-12-07 — canonical operations are callable

Slice: `coreOperations` is exactly the set with a live gateway method;
`coreOperationMethods` is reported; `plannedOperations` is separate; canonical
names resolve at gateway dispatch and before HTTP guards. Adds live
`session.get`, `tool.list`, and maps `session.compact`.

User outcome: a client can call the contract's operation names instead of
guessing transport method names.

Live consumer: gateway dispatch; HTTP RPC bridge; generated TypeScript.

Tests added: `tests/test_contract_operations.py`; registry-method existence
ratchet; HTTP alias guard. Full repo suite: 1648 passed, 116 skipped; UI
1455/0 fail.

Metrics: no prompt or memory change; canonical aliases add no model tokens.

Old path deleted: the fictional core-operation list; planned operations are no
longer advertised as callable.

CI: green. Merged: `2cdf9a01`.

Next: plugin execution host.

## Iteration 5 — 2026-12-07 — plugins execute out of process

Slice: bounded JSON-RPC plugin host, allowlisted environment, manifest
capability checks, tool/schema validation, timeouts, process cleanup;
`plugin_list` and approval-gated `plugin_call`; `/plugins`; sample echo plugin.

User outcome: install a plugin directory, list it, and run a tool through the
same approval boundary as any other mutating action.

Live consumer: `plugin_call` agent tool (exec/net effects + exact args in the
digest); `/plugins`; `platform.plugins`.

Tests added: `tests/test_plugin_runtime.py` (capability denial, secret scrub,
timeout, errors, broker mapping); UI `/plugins` test. Full repo suite: 1648
passed, 116 skipped; UI 1455/0 fail.

Metrics: two tool names added to the capability catalog; no prompt, compaction,
or memory path change. Plugin calls are approval-gated and do not add model
tokens unless used.

Old path deleted: none; this replaces the "manifest only" dead end.

CI: local full suite green (1660 passed, 116 skipped; UI 1455/0 fail); GitHub Actions new-run queue returned startup_failure, while the previous main CI run was green. Merged: `13e429e1`.

Next: HTTP SDK generation, plugin SDK/hooks, native provider checkpoints,
artifact/workspace operations, token benchmark.

## Iteration 6 — 2026-12-07 — remaining contract reads become live

Slice: `permission.evaluate` as a side-effect-free preview of the broker's risk
decision and ordered rules; `approval.get` scoped to its owning session;
`agent.get` for one definition.

User outcome: clients can explain a permission verdict before asking, fetch one
approval card, and read one agent without listing everything.

Live consumer: gateway methods; canonical operation map; HTTP RPC bridge.

Tests added: preview/guard parity cases (allow, deny, risk capability, full
mode), session-scoped approval reads, agent lookup. Full repo suite: 1666
passed, 116 skipped.

Metrics: no prompt/compaction/memory change. The preview creates no approval,
claim, or execution stamp.

Old path deleted: none; the preview shares the broker's rule application.

CI: green. Merged: `0f5119a9`.

Next: workspace and artifact operations.

## Iteration 7 — 2026-12-07 — workspace and artifact resources

Slice: `workspace.get` returns truth-only workspace facts (root label, trust,
epoch, profile states, mirror counts) for the open workspace id;
`artifact.list` returns session-scoped metadata newest first; `artifact.get`
returns one session-scoped metadata record. Neither returns file or artifact
content.

User outcome: clients can enumerate and inspect retained evidence and workspace
state without scraping tools or the filesystem.

Live consumer: gateway methods; canonical operation map; generated contracts.

Tests added: workspace fact scoping/refusal; artifact list/get session scoping
and error mapping. Full repo suite: 1668 passed, 116 skipped.

Metrics: no prompt/compaction/memory change; metadata only, bounded pages.

Old path deleted: the planned-operation set is now empty.

CI: green. Merged: workspace `263044b1`; artifacts `0fca514f`.

Next: native PostgreSQL provisioning, HTTP SDK generation, plugin SDK/hooks,
token benchmark.

## Iteration 8 — 2026-12-08 — Python plugin SDK and external conformance

Slice: stdlib-only `Plugin` SDK for out-of-process Python plugins; the shipped
echo plugin uses it; the host makes only the Machina installation root
importable to plugin processes; DevTools pins the complete core-operation map
and the SDK sample end to end.

User outcome: plugin authors declare tools with a decorator instead of
hand-writing JSON-RPC, while capability checks and approval gating stay in the
host.

Live consumer: `example.echo` sample; `plugin_call`; DevTools conformance.

Tests added: SDK sample through the host, invalid-argument recovery, every core
operation resolves to a live gateway method. Full repo suite: 1670 passed, 116
skipped. External suite: DevTools `714c6981`.

Metrics: no prompt/compaction/memory change; the SDK is external-plugin code
and adds no core import.

Old path deleted: the hand-written sample JSON-RPC loop.

CI: green. Merged: `9911cfe7`; CI pin `a710a42c`.

Next: native PostgreSQL provisioning, generated HTTP/client SDK, plugin hooks
and TypeScript SDK, fixed token benchmark.

## Iteration 9 — 2026-12-08 — generated HTTP/SSE client

Slice: generated TypeScript client for every canonical operation, JSON-RPC for
normal methods, a real session cancel route, SSE consumption for
`session.prompt`, generator `--check`, and a mocked-fetch consumer test.

User outcome: clients can use one generated surface instead of hand-writing
transport calls.

Live consumer: `ui/test/http-sdk.test.ts`; generated contract freshness in CI.
Full repo suite: 1790 passed, 116 skipped; UI 1455/0 fail.

CI: green. Merged: `2d22ba81`; external route table pinned in DevTools
`9064f6b4`.

## Iteration 10 — 2026-12-08 — token budget gate

Slice: deterministic offline benchmark for the resident prompt, capability
index/catalog, tool schemas, compaction, and memory digest; pinned ceilings and
pytest regression gate.

User outcome: token efficiency is measurable and cannot drift silently.

Full repo suite: 1790 passed, 116 skipped. CI: green. Merged: `87e7f240`.

## Iteration 11 — 2026-12-08 — native PostgreSQL + one-action install

Slice: native PostgreSQL fallback (Homebrew/apt/dnf/pacman), package planning
tests, pgvector verification, 0600 DATABASE_URL, setup auto-run, doctor gate,
and TTY launch. No SQLite or second data model.

Live consumer: `install.sh`; `machina.db.native_provision`; installer tests.
CI: green. Merged: `213f4691`; external installer tests pinned in DevTools
`88424ef4`.

## Iteration 12 — 2026-12-08 — setup wizard choices

Slice: `machina setup --wizard` asks database mode, provider/model plus API key
or subscription login, and starter MCP/connector selection including Composio
and Airtable. Non-interactive mode preserves values and never prompts. Installer
asks the DB choice early and runs the wizard when a terminal is available.

Live consumer: `machina setup`; installer; lifecycle `MACHINA_DB_BACKEND`.
Full repo suite: 1790 passed, 116 skipped. CI: green. Merged: `f68f7c40`.

Next: live native-provisioning acceptance on fresh Linux/macOS hosts, REST
surface unification, plugin ecosystem transforms, native-provider compaction,
and a real head-to-head token/success benchmark.

## Iteration 13 — 2026-12-08 — remove the empty planning surface

Slice: with every advertised core operation live, delete `PLANNED_OPERATIONS`,
`is_planned_operation`, `plannedOperations`, and the test-only
`PolicySet.evaluate`. No consumer remained.

Full repo suite: 1790 passed, 116 skipped; UI 1457/0 fail. CI: green.
Merged: `a1eed6dc`.

## Iteration 14 — 2026-12-08 — Windows one-action finish

Slice: PowerShell installer runs setup automatically after the schema is ready
(wizard on an interactive desktop, non-interactive otherwise), then doctor,
then launches the TUI. Skipped-init keeps one actionable line.

CI: <pending>. Merged: <pending>.
