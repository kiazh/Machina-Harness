# Context OS

Context OS is Machina's portable, local-first context and memory product: a standalone
deterministic engine, a crash-safe SQLite store, a **stateless MCP 2026-07-28 server**
(dual-era with legacy `initialize` clients) over stdio and loopback Streamable HTTP, a
CLI (`machina context-os ...`), and an **Agent Plugins 1.0.0/1.1.0** package usable from
Claude Code, Codex, OpenCode, and generic MCP clients.

It packages Machina's receipt compaction, structured checkpoints, exact artifact recovery,
session-scoped recall, and provenance memory digest/remember/recall without requiring
PostgreSQL, Docker, a provider key, or network access. Everything is local by default;
the only state is the local store.

## Quick start

```bash
# 1. Configure non-secret local defaults (0600, never stores keys or tokens)
machina context-os configure --project demo --session work \
  --store ~/.machina/context-os/store/context_os.sqlite3

# 2. Check the installation (store integrity, permissions, bundled plugins)
machina context-os doctor

# 3. Stdio MCP server (for Claude Code/Codex/OpenCode or any MCP host)
machina context-os serve --transport stdio

# 4. Or loopback Streamable HTTP with a scoped bearer token
machina context-os pair --project demo --session work --label laptop
machina context-os serve --transport http --port 8765 \
  --token-file ~/.machina/context-os/token-demo-work
```

Data tools (`--json` on every command for automation):

```bash
machina context-os status --json          # config summary, store health, scopes, counts
machina context-os inspect --project demo # metadata/ids/counts only (no content dump)
machina context-os export --output backup.json   # atomic 0600 JSON export (no token hashes)
machina context-os delete --project demo --session work --yes
machina context-os delete --all --yes
```

The store keeps only SHA-256 token hashes. The bearer token plaintext is written once to a
0600 token file by `pair` and is never printed or stored in `config.json` or the database.

## Tools

Ten stateless tools (deterministic order; `tools/list` is paginated 5 per page with cached
TTL hints). All accept optional `project`/`session` scope labels (pinned by tokens), bound
inputs and outputs, redact recognized secrets before persistence, and disclose omissions.

| Tool | Purpose | Bounds and recovery |
| --- | --- | --- |
| `context_checkpoint` | Save/activate a validated checkpoint: verbatim task brief (bounded 1600 chars keeping both ends), objective, expected artifact, constraints, read-only scope, findings with exact counts, open questions, next action. Deterministic id/digest; idempotent. | `findings` ≤ 30, `constraints` ≤ 20, strings ≤ 500; rendered text bounded by `max_chars`. Later compressions fold the active checkpoint automatically. |
| `context_compress` | Compress `content` **or** structured `entries` (`user`, `assistant`, `tool`, `result`, `memory`, `system`, `note`, `chunk`) into deterministic receipts, a pinned ledger (artifacts, targets, failures, outcomes, notes), and the active checkpoint within `budget_chars`. Returns `compression_id`, artifact ids, omission counts, and a tier-L2 headline. | `budget_chars` 640–8000 (default 3000); ≤200 entries, ≤400,000 chars each; receipts deduped/capped at 64; whole-line atomic packing; results > 1,200 chars retained as artifacts with pointers. `mode="adaptive"` uses `adaptive.l1/l2` plus a fallback ledger and falls back to receipts if the summary is empty/invalid. |
| `context_decompress` | Recover by `compression_id`: `exact` returns the stored (redacted) source, `L1` the receipts/ledger view, `L2` the headline. | Character-paged with `limit` (≤20,000) and revision-bound `cursor`; stale or cross-tier cursors fail closed. |
| `context_search` | Deterministic lexical search over stored chunks in scope; returns chunk ids, scores, snippets, scan/match counts, and continuation cursor. | `query` ≤ 2,000; `limit` ≤ 20; cursor bound to scope id + generation + query + kind, invalidated by writes. |
| `context_read` | Exact character-paged read of one chunk in scope. | Revision-bound cursor; envelope bounded by `max_chars`. |
| `artifact_read` | Exact character-paged read of an immutable retained artifact (compression source or oversized tool result). | Revision-bound cursor; header includes offsets, total, revision hash, source/session labels. |
| `artifact_search` | Case-insensitive literal search (default, exact character positions) or ranked token search across scoped artifacts; scans at most 50 artifacts per page and returns a cursor. | Empty page never implies absence while `next_cursor` exists; single-artifact scope is definitive when complete; match lines are atomic. |
| `memory_digest` | Query-conditioned digest over provenance memories: duplicate collapse, MMR or top-k selection, bounded facts/chars, explicit `[+N omitted]`, per-fact source provenance and scope labels, optional adaptive dates (dates only for temporal queries). | `max_items` ≤ 12 (default 6), `max_chars` 120–4000 (default 1200). |
| `memory_remember` | Store a provenance-tagged memory (`preference|decision|fact|event|transient`) with source label; redacts secrets; identical normalized content in the same scope is idempotent. | Content ≤ 4,000 chars; importance 0–1. |
| `memory_recall` | Deterministic lexical + importance recall with provenance labels and scope-epoch-bound cursor paging. | `limit` ≤ 20; stale cursors after writes. |

Every result carries a bounded text block and compact `structuredContent`. Tool errors are
returned as MCP tool results with `isError: true` and a stable `code` (`invalid_argument`,
`not_found`, `scope_denied`, `stale_cursor`, `invalid_cursor`, `read_only_token`,
`store_corrupt`, ...). Omission disclosure lines are always present in compressed views:
`[omitted receipts=K of N; ledger_items=L; checkpoint_truncated=...; adaptive_truncated=...]`
and `[exact source: context_decompress(compression_id=...)]`.

### Reversibility and tiers

- **L0/exact**: the redacted source is stored in the compression record and its source
  artifact; `context_decompress(tier="exact")` pages reproduce it byte-for-byte.
- **L1**: the deterministic receipts + pinned ledger + checkpoint view (also the
  model-visible result of `context_compress`).
- **L2**: a compact deterministic headline, or the validated `adaptive.l2` supplied in
  adaptive mode.
- **Adaptive mode**: the model may write `adaptive.l1`/`adaptive.l2`; the server always
  appends the deterministic fallback ledger and falls back to receipts when the summary is
  empty/whitespace. Exact recovery never depends on the summary.

Chunk, artifact, compression, checkpoint, and memory ids are deterministic content/scope
hash pointers (`ch_`, `art_`, `cx_`, `ck_`, `mem_` + 24/23 hex chars). Redaction is applied
before persistence (stored sources are the redacted bytes); exact recovery means exact
recovery of what was stored.

## Stateless MCP 2026-07-28 server

`python -m machina.context_os.server` (also launched by the plugin wrapper) implements the
2026-07-28 stateless core and serves legacy handshake clients from the same process
without relying on connection state.

- **No `initialize` requirement / no sessions**: every modern request carries
  `_meta["io.modelcontextprotocol/protocolVersion"]` (`"2026-07-28"`) and
  `_meta["io.modelcontextprotocol/clientCapabilities"]` (plus optional `clientInfo`).
  Requests are independent; the server never mints `Mcp-Session-Id`. HTTP GET/DELETE on
  `/mcp` return 405.
- **Discovery and cache hints**: `server/discover` returns `resultType: "complete"`,
  `supportedVersions: ["2026-07-28"]`, `capabilities: {"tools": {}}`, `instructions`,
  `ttlMs: 300000`, `cacheScope: "public"`, and
  `_meta["io.modelcontextprotocol/serverInfo"]`. `tools/list` also returns `ttlMs` and
  `cacheScope`. Every result includes `resultType` and `serverInfo` metadata.
- **Dual-era legacy compatibility**: requests without modern `_meta` may use legacy
  `initialize` (negotiates `2025-11-25`, `2025-06-18`, or `2025-03-26`), `ping`,
  `notifications/initialized`, `tools/list`, and `tools/call`. Legacy results omit 2026
  result modifiers. A modern request calling legacy-only methods (`initialize`, `ping`,
  `tasks/*`, `resources/*`, `subscriptions/listen`, ...) receives `-32601` (HTTP 404).
- **Streamable HTTP**: single `POST /mcp` endpoint; responses are `application/json`
  (SSE is not needed because this server sends no request-scoped notifications).
  `GET /healthz` is a public minimal liveness endpoint. Modern HTTP POSTs must carry
  `MCP-Protocol-Version`, `Mcp-Method`, and (for `tools/call`) `Mcp-Name` headers matching
  the JSON-RPC body (base64 sentinel `=?base64?...?=` decoded for non-ASCII values);
  mismatches return HTTP 400 with `HeaderMismatch` (-32020). `Origin` headers must be
  loopback origins (otherwise 403). JSON bodies are capped at 2 MiB (413), Content-Length
  is required (411), Content-Type must be `application/json` (415).
- **Error codes**: JSON-RPC `-32700/-32600/-32601/-32602/-32603`; MCP `-32020`
  (HeaderMismatch), `-32022` (UnsupportedProtocolVersion with `data.supported` and
  `data.requested`); application transport codes outside the reserved range: `-31001`
  auth required (401), `-31003` forbidden (403), `-31013` payload too large (413),
  `-31029` rate limited (429), `-31053` concurrency saturated (503), `-31008` request
  timeout (504).
- **Pagination/cursors**: opaque `v1.` base64url JSON cursors. `tools/list` cursors bind
  the catalog hash and offset; search/recall/artifact-search cursors bind scope id,
  scope generation, query/filter hash, and offset/match index; read/decompress cursors
  bind content revision hash and offset. Tampered/malformed cursors return
  `invalid_cursor`; valid cursors from a different scope/query/generation/revision return
  `stale_cursor` (writes bump the scope generation, invalidating paged search cursors).
- **Concurrency, timeouts, cancellation**: concurrent requests are handled on bounded
  worker threads with SQLite WAL + busy retries; HTTP requests time out (default 15s) with
  a 504 JSON-RPC error and set the request cancellation event; stdio supports
  `notifications/cancelled` (cancelled requests produce no response) and duplicate
  in-flight ids are rejected. Tool work checks cancellation between phases.
- **Tasks extension and MRTR**: this server performs fast local operations, does not
  advertise `io.modelcontextprotocol/tasks`, and never returns `CreateTaskResult` or
  `input_required`. MRTR retry fields (`inputResponses`, `requestState`) on `tools/call`
  are accepted opaquely for forward compatibility.
- **Auth and scopes**: HTTP requires `Authorization: Bearer <token>`; tokens are scoped to
  one project and one session, optionally `--all-sessions`, and optionally `--read-only`
  (`memory_remember`, `context_compress`, `context_checkpoint` return `read_only_token`).
  Cross-project or cross-session tool arguments return `scope_denied` without leaking
  existence of other scopes; ids are looked up with `(project, session)` predicates.
  Stdio is local process-boundary trust with configurable default project/session.
- **Rate/size limits**: per-token sliding-window rate limit (default 240 requests/60s),
  bounded concurrency (default 32), 2 MiB line/body cap, 400,000-char content cap,
  2,000-char query cap, 20,000-char read-envelope cap, 8,000-char compression budget.
- **Local-only default**: HTTP refuses non-loopback binds unless `--allow-non-loopback`
  is passed explicitly; token files must be 0600; token/config files are created 0600 in
  0700 directories.

## Agent Plugin package

The bundled plugin lives inside the installable package at:

- `machina/context_os/agent_plugins/v1_1_0/` — Agent Plugins **1.1.0** (manifest, skill,
  portable `mcp.json`, portable `hooks.json` with `SessionStart`, launcher, plus native
  Claude Code compatibility shims `.claude-plugin/plugin.json` and `.mcp.json`).
- `machina/context_os/agent_plugins/v1_0_0/` — Agent Plugins **1.0.0** variant for clients
  whose schema set only recognizes the 1.0.0 identifiers (e.g. Codex 0.173–0.179). No
  portable hooks; identical skill and launcher.

```bash
machina context-os plugin validate machina/context_os/agent_plugins/v1_1_0
machina context-os plugin install --target ~/.local/share/machina-context-os/plugin
machina context-os plugin install --version 1.0.0 --target ~/.local/share/machina-context-os/plugin-1.0
```

Installation validates the source, copies files atomically without executing any plugin or
repository code, and re-validates the copy. The validator enforces the closed manifest
schema (unknown top-level fields are warnings, other violations fatal), immediate-child
`skills/*/SKILL.md` discovery and Agent Skills frontmatter rules, closed `mcp.json`
stdio/streamable-http/sse variants, placeholder/containment rules for `command`, `cwd`,
and package paths (including symlink escapes), closed `hooks.json` 1.1 handlers, non-secret
config (rejects credential-like env keys/values and Authorization/Cookie headers), and
loopback/HTTPS URL rules. Invalid individual servers/skills/hooks are skipped with
warnings while valid components still load.

Client differences and limitations:

- **Agent Plugins 1.1 clients** load root `plugin.json`, `skills/`, `mcp.json`, and
  `hooks.json` directly. The portable `SessionStart` hook emits bounded guidance JSON.
- **Codex-style 1.0 clients**: root `plugin.json` selects Agent Plugins 1.0.0; load the
  `v1_0_0` package. A 1.1.0 manifest is rejected rather than silently downgraded. Portable
  hook declaration is client-specific; this package relies on the skill and MCP server.
- **Claude Code**: native plugin loading uses `.claude-plugin/plugin.json`, `skills/`, and
  `.mcp.json` (expanding `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`). Claude Code does
  not read root `plugin.json`/`mcp.json`/`hooks.json`; those remain for Agent Plugins
  clients. Installed copies outside a checkout need a Python with Machina installed
  (`MACHINA_CONTEXT_OS_PYTHON` is honored by the launcher).
- **OpenCode**: OpenCode's plugin API loads executable JS/TS modules; it has no native
  root Agent Plugins loader. Use its MCP config with command
  `[<plugin>/scripts/context-os-mcp, "--transport", "stdio"]` and env
  `MACHINA_CONTEXT_OS_STORE=<plugin-data>/store/context_os.sqlite3`, and point Agent
  Skills discovery at `skills/context-os/SKILL.md`. The fixture test normalizes the
  unmodified portable `mcp.json` into this shape.
- The launcher (`scripts/context-os-mcp`) searches `MACHINA_CONTEXT_OS_PYTHON`,
  `VIRTUAL_ENV`, a nearby checkout `.venv`, and `python3`/`python` for an interpreter that
  can import `machina.context_os`; on Windows a POSIX shell is required (not validated
  here).
- Fixture tests emulate these documented loader contracts; they are not live runs of
  installed Claude Code/Codex/OpenCode binaries.

## Store and recovery

SQLite in WAL mode with `synchronous=FULL`, 0600 file permissions inside a 0700 directory,
and one `BEGIN IMMEDIATE` transaction per write (compression + chunks + artifacts,
checkpoint activation, memory, delete, token operations are atomic). Reads use
thread-local connections; lock contention retries briefly. Idempotent duplicate ids return
`duplicate: true` without bumping the scope generation. A corrupted/non-SQLite/schema-
mismatched store fails closed with `store_corrupt` / `store_schema` (doctor exits nonzero)
instead of being silently recreated. Export writes atomically to 0600 files and never
exports token hashes. The Lean model records crash semantics: staging only touches a
pending buffer, crashing drops pending rows and preserves committed rows, committing moves
the whole batch, recovery is idempotent, and schema compatibility is preserved.

## Evals

`python tools/eval_context_os.py` (results checked in at
`verification/context_os_eval_results.json`) runs deterministic fixed-clock fixtures with
no provider/database/network: incident triage (huge multiline tool log), code review
(multi-turn tool transcript with oversized results), research notes (Unicode/CRLF content),
and a provenance memory digest workload. Token counts use the deterministic estimate
`ceil(chars/4)`; latency is informational and host dependent.

Observed result (this checkout):

| Workload | Full tokens | View tokens | Token savings | View quality | Full-context quality | Naive truncation quality | Exact recovery | Search/read recovery |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| incident_triage | 7840 | 438 | 94.4% | 1.00 | 1.00 | 0.00 | 1.00 | 1.00 |
| code_review | 4718 | 414 | 91.2% | 1.00 | 1.00 | 0.20 | 1.00 | 1.00 |
| research_unicode | 3813 | 308 | 91.9% | 1.00 | 0.75 | 0.50 | 1.00 | 1.00 |
| memory_digest | 295 | 171 | 42.0% | 1.00 | 1.00 | 0.60 | n/a | n/a |
| **Aggregate** | | | **92.0%** | **1.00** | **0.94** | **0.33** | **1.00** | **1.00** |

The raw full-context baseline for `research_unicode` lacks the structured expected-artifact
field that the checklist question asks about, which the checkpoint supplies; on the other
workloads view quality is equal. Naive head-truncation to the same character budget saves the
same tokens but loses middle/late facts (0.33 average). Omission disclosures and pointers
matched the engine selection on every budget-sweep page (640/1000/2400/6000), adaptive
mode and empty-summary fallback passed, source artifacts equaled exact decompression, and
empty/multiline/Unicode/large round-trips were exact. These are small synthetic fixtures,
not a claim of live frontier-model quality or universal production savings.

## Verification and limits

```bash
verification/run_verification.sh --lean-only   # Lean build + MachinaTests + fixture golden
.venv/bin/python -m pytest -q tests/test_context_os_*.py
.venv/bin/python tools/eval_context_os.py
```

`verification/lean/MachinaVerification/ContextOS.lean` proves (without `sorry`/`axiom`/
`native_decide`): exact compress/decompress roundtrip and view/tier independence, paged
read bounds/roundtrip, adaptive fallback, budget packing cost/subset/pointer/omission
invariants and all-fit completeness, digest omission/budget accounting, checkpoint
validity and instruction precedence, token scope authorization (project and pinned-session
containment), cursor validity/invalidation and page bounds, protocol metadata rejection
rules and tools-only capability discovery, and crash/restart store recovery atomicity and
idempotence. Python conformance fixtures (`context_os.*`) cross-check concrete engine,
tool, protocol, and store outputs against the Lean models.

Honest remaining limits:

- Local single-machine SQLite store only; no hosted multi-tenant service, OAuth/OIDC, or
  key rotation UI. Bearer tokens are local files; put HTTP behind a TLS reverse proxy if
  exposed beyond loopback.
- Lexical search/recall and MMR digest only; no embeddings or semantic reranking.
- Redaction covers common credential patterns before persistence but cannot catch every
  encoded or transformed secret; treat the store like any local sensitive data.
- Python worker threads cannot be force-killed on timeout; cancellation is cooperative
  and bounded work + input caps keep operations fast. HTTP cancellation on client
  disconnect is best effort (stdio `notifications/cancelled` is fully wired).
- No MCP tasks extension, server-initiated notifications/subscriptions, resources/prompts,
  or SSE streaming; MRTR fields are accepted but never requested.
- The plugin wrapper needs Python 3.11+ with Machina installed; Windows wrapper paths are
  not validated here.
- Eval quality is a deterministic keyword/needle check over synthetic fixtures, not a
  live-model blinded benchmark.
