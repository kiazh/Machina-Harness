# DB, schema, and performance audit — 2026-11-29

Read-only audit of `machina/db/`, schema init/migrations, and query/perf behavior in `machina/core/`, `machina/resident/`, `machina/api/`, `machina/gateway/`, `machina/memory/`, and `machina/observability/`. No code was changed; no live DB writes were made; no gateway was started.

## Method

- Static read of DDL (`machina/db/*.sql`), pool/runtime (`machina/db/connection.py`, `lifecycle.py`, `core/runtime.py`), and hot query paths.
- Live read-only inspection captured earlier in this session before local Postgres became unavailable (`127.0.0.1:5432 - no response` at report-write time): `SET default_transaction_read_only=on`; PG 16.15, pgvector 0.8.7, pg_trgm; `schema_meta.runtime_schema_version=2026-11-29.1`; 56 tables; 7 connections (1 active, 6 idle).
- Live stats/EXPLAIN captured earlier: `pg_stat_user_tables/indexes`, `pg_indexes`, `EXPLAIN (COSTS OFF)` and planner-flag probes. Claims depending on live stats are labeled **[live]**; structural claims are **[static]**.

## Severity summary

| Severity | Count | Key themes |
|---|---:|---|
| P0 | 0 | No confirmed data-loss/corruption bug found in this pass |
| P1 | 7 | Missing/ineffective hot indexes, per-event write amplification, schema drift, startup DDL churn, lock-order deadlock risk, unbounded retention/migration work |
| P2 | 9 | Bloat, cache invalidation, pagination/offset, duplicate schema definitions, observability gaps |

## Hot-query / index table

| Query / path | Evidence | Index exists? | Verdict |
|---|---|---|---|
| `sessions` list: `WHERE status=$1 ORDER BY last_activity DESC, id DESC LIMIT/OFFSET` (`core/session.py:564-583`) | **[live]** planner used Seq Scan+Sort despite `idx_sessions_status_last_activity`/`idx_sessions_active_last_activity` present (`schema.sql:75-79`); 52 sessions. | Yes, but not used at current size / ordering mismatch risk | P2 now, P1 at scale; verify `ORDER BY` matches index incl. `id DESC`. |
| `session_store.search` FTS on title (`core/session.py:432-437`) | **[live]** Seq Scan. | No GIN/tsvector index on `sessions.title`. | P1 for search growth; add generated `tsvector` + GIN. |
| `turn_events.append` session lock + `MAX(seq)` + INSERT + periodic DELETE (`core/turn_events.py:60-110`) | **[static]** 3 statements per event under `sessions FOR UPDATE`; prune every 500 events. `turn_events_pkey(session_id,seq)` supports MAX. | PK yes. | P1 write amplification on token/event hot path. |
| `turn_events.latest_seq` `MAX(seq)` (`turn_events.py:172-182`) | **[live]** PK usable. | PK yes. | OK. |
| `usage_store.summary` aggregate over `llm_usage` by session/agent with ancestor GIN containment (`core/usage.py:730-770`) | **[live]** `idx_llm_usage_session_status`, `idx_llm_usage_agent_status`, `idx_llm_usage_ancestor_*` used. | Yes. | OK; watch row growth. |
| `usage_store.totals()` full aggregate (`core/usage.py:845-861`) called by `/metrics` (`api/routes/health.py:53`) | **[live]** Seq Scan over `llm_usage` (2515 rows). | No covering aggregate/index; query is full-table. | P1 when scraped frequently; cache or maintain counters. |
| `context_chunks` transcript/recent (`core/context.py:815+`, eviction `1647+`) | **[live]** `idx_context_chunks_session_created_event` Index Only Scan when forced; `idx_context_chunks_session` used for SUM. | Yes. | OK. |
| `context_archive` FTS/lookup (`core/context.py:1551+`) | **[live]** 0 rows, 177 MB table, 166 MB `idx_context_archive_embedding`, 51,214 dead-tuple-like bloat signature / autovacuum not effective enough; `idx_context_archive_embedding` unused. | Indexes exist. | P1 bloat/vacuum. |
| `semantic_cache` prune by `workspace_root, created_at` (`core/optimization/semantic_cache.py:324-337`) | **[live]** Seq Scan+Sort. | No index on `(workspace_root, created_at)`. | P2 now (0 rows), P1 if enabled. |
| `resident_events` recent/frontmost (`resident/store.py:623-639`) | **[live]** `idx_resident_events_frontmost` exists; recent-events query ordered by `created_at DESC LIMIT $1` seq-scanned/sorted (4330 rows, 51,214 seq scans observed). | Partial frontmost yes; no `created_at DESC` index for general recent query. | P1. |
| `jobs` claim due (`core/scheduler.py:345-359`) | **[static/live]** `idx_jobs_due(next_run_at) WHERE enabled` exists; claim also filters `paused_for_approval IS NULL AND status <> 'paused_approval'` and orders `next_run_at`. 61,457 seq scans with 0 rows reported. | Partial exists. | P2 index shape; P2 seq-scan counter inflated by empty table/autovacuum stats. |
| `resident_project_handoffs` due CTE (`resident/project_handoffs.py:80-99`) | **[live]** 30,259 seq scans, 0 rows; index `idx_resident_project_handoffs_due(resident_session_id,next_check_at) WHERE status='active'` exists (`resident_schema.sql:220`). | Yes. | P2; polling cadence should avoid hot empty-table scans. |
| Session recall/title scan paths (`core/session_recall.py`) | **[live]** Seq Scan on sessions title recall. | No FTS/trgm index. | P1 with growth. |

## P1 findings

### P1-1: Schema drift — DB has columns missing from `machina/db/*.sql`
- **Evidence [live+static]**: Live DB columns absent from all DDL files: `context_archive.original_event_seq`, `context_archive.original_order_known`; `optimization_shadow_events.estimated_savings_usd`; `semantic_cache_entries.authority_fingerprint`, `semantic_cache_entries.input_revision`, `semantic_cache_entries.mode`. Code reads/writes these fields (`core/context.py:203,847,849,1546`; `core/session.py:518-525`; `core/request_projection.py:287,365,947,1000,1064`; `optimization/shadow.py` / CLI refs). Grep of `machina/db/*.sql` and `machina/db/connection.py` migrations shows no DDL for the semantic-cache/optimization-shadow columns.
- **Impact**: Fresh install/restore from DDL can diverge from running production; schema replay, migration tests, and disaster recovery are unreliable. "Idempotent migration" is incomplete.
- **Fix**: Add additive migrations in `db/schema.sql` (or appropriate runtime migration blocks in `db/connection.py`) for all four drifted column sets; add a schema-drift test comparing live/introspected columns to DDL + runtime migrations.

### P1-2: `turn_events.append` write amplification on hot event path
- **Evidence [static]**: `turn_events.append` does `SELECT ... FOR UPDATE` on session, `MAX(seq)`, `INSERT turn_events`, and periodic `DELETE` retention per `_PRUNE_EVERY` (`core/turn_events.py:60-110`). It is called for turn/event persistence; failures are caught in some callers causing silent loss (see gateway audit F6, separate report).
- **Impact**: Per-event DB round trips and session-row lock contention on busy sessions; can stall concurrent session writers.
- **Fix**: Use a per-session sequence/counter column or `INSERT ... RETURNING` with monotonic seq allocated atomically; move retention to async/background vacuum job; avoid locking the `sessions` row for append-only event writes.

### P1-3: Startup DDL churn / lock pressure on every boot
- **Evidence [static]**: `core/runtime.py:108,167` runs `db.initialize_runtime_schema()` on startup/refresh. `db/connection.py:495-517` checks `schema_meta` version but still executes all `_RUNTIME_SCHEMA_FILES` SQL when version differs; several schema files contain `DROP CONSTRAINT IF EXISTS`/`ADD CONSTRAINT` or column drops on every run: `image_context_schema.sql` drops/re-adds `session_image_context_images_msgpack_check`; `connector_receipts_schema.sql` drops/re-adds status check; `soulspec_schema.sql` and `schema.sql` drop `agents.max_iterations`; `resident/delegation/schema` contain multiple DROP/ADD patterns. `schema.sql` itself notes a one-time guarded migration for session status normalization.
- **Impact**: ACCESS EXCLUSIVE/revalidation lock windows during boot, avoidable startup latency, and risk under concurrent deploys.
- **Fix**: Make runtime schema files fully idempotent and cheap: guard DROP/ADD by catalog checks or versioned one-time migrations; keep `_RUNTIME_SCHEMA_VERSION` bump discipline; avoid reapplying unchanged files.

### P1-4: `usage_store.totals()` full-table scan on Prometheus scrape
- **Evidence [live+static]**: `/metrics` calls `usage_store.totals()` whenever DB connected (`api/routes/health.py:53-69`). `totals()` runs full aggregate over `llm_usage` (`core/usage.py:845-861`). Live EXPLAIN showed Seq Scan; table 2515 rows now, grows with every LLM call.
- **Impact**: Scrape-induced DB load scales with `llm_usage` size; can contend with request-path writes.
- **Fix**: Maintain counters in a small stats table/materialized view refreshed periodically, or cache totals with TTL; exclude from high-frequency scrape or compute incrementally.

### P1-5: Missing indexes for observed hot scans
- **Evidence [live]**: `sessions` title search Seq Scan (no FTS/GIN index). `resident_events` recent query ordered by `created_at DESC` had 51,214 seq scans / Seq Scan+Sort. `semantic_cache_entries` prune `WHERE workspace_root=$2 ORDER BY created_at ASC OFFSET $1` has no supporting index. `session_recall` title scan Seq Scan.
- **Impact**: Latency and CPU growth proportional to table size on user-facing/read paths.
- **Fix**: Add `CREATE INDEX CONCURRENTLY` (or migration equivalent): GIN on `to_tsvector('english', coalesce(title,''))` for sessions search; `resident_events(created_at DESC, id DESC)`; `semantic_cache_entries(workspace_root, created_at ASC, id)`; evaluate `sessions(status,last_activity DESC,id DESC)` to match list query exactly.

### P1-6: Lock-order deadlock risk across resident life/grants/profile/sessions
- **Evidence [static]**: `_admit` locks `resident_life` row `FOR UPDATE`, then `resident_profile` `FOR UPDATE`, then reads grant (`resident/life.py:429-446`). `_allowed(lock=True)` builds a query over `l,p,g,r,s` and applies `FOR UPDATE OF l,p,g,r FOR SHARE OF s` (`life.py:855-868`). `resident/runtime.reply` takes `resident_profile` and `sessions FOR SHARE`. Other paths mutate grants/profile/runs.
- **Impact**: Concurrent life admission, heartbeat, grant mutation, or session claim can deadlock or stall; deadlocks manifest as hung resident cycles/turns.
- **Fix**: Document and enforce a single lock order (e.g., `sessions -> resident_profile -> resident_life -> resident_grants -> resident_life_runs`), use `FOR UPDATE` only where mutation needed, keep transactions short and avoid awaits on external work while holding row locks.

### P1-7: `context_archive` severe bloat / ineffective reuse path
- **Evidence [live]**: `context_archive` 0 rows, total 177 MB, `idx_context_archive_embedding` 166 MB, FTS index 7.9 MB. This indicates prior deletes without effective vacuum/reindex. Archive/resurrect/evict paths insert/delete rows (`core/context.py:1450-1528,1647-1841`).
- **Impact**: Disk bloat, index maintenance overhead, backup/restore cost; can degrade planner stats and autovacuum behavior.
- **Fix**: Run `VACUUM (ANALYZE)`/`REINDEX` during maintenance; add periodic bloat monitor; consider partitioning or dropping/rebuilding embedding index if archive embeddings unused; ensure autovacuum thresholds are appropriate for bursty archive tables.

## P2 findings

| ID | Finding | Evidence | Fix |
|---|---|---|---|
| P2-1 | Per-chunk eviction fallback loops open transactions per row | `core/context.py:1768-1841` executemany batch; on failure retries row-by-row with acquire+transaction+archive+delete per row. | Cap fallback concurrency, add jittered retry, keep failure accounting; consider marking bad rows. |
| P2-2 | Session cache invalidation is local TTLCache only | `core/session.py` uses TTLCache(maxsize=128, ttl=60), `_cache_invalidate` local. Multi-process/gateway workers can observe stale session for up to TTL. | Acceptable if single-process; otherwise add version/epoch check or pubsub invalidation. |
| P2-3 | `memory/graph.ingest` and related memory paths can be N+1 per entity | `memory/graph.py` ingests entities/mentions/edges; per-entity lookups/inserts in loops (static inspection). | Batch upserts with UNNEST/CTE and bounded entity counts. |
| P2-4 | `retention.prune_expired` issues unbounded DELETE per table | `core/retention.py:48-52` deletes all rows older than cutoff in one statement. | Chunk deletes by `ctid`/time window, `LIMIT` batches, vacuum/analyze after large prunes. |
| P2-5 | `semantic_cache` invalidation/prune can be broad and offset-based | `semantic_cache.py:324-337` deletes by `ORDER BY created_at ASC OFFSET $1`; invalidation by session/workspace can scan. | Add supporting index; avoid OFFSET delete by selecting IDs/cutoff timestamp. |
| P2-6 | `session_store.list_sessions` uses OFFSET pagination | `core/session.py:564-583` LIMIT/OFFSET on mutable ordering. | Use keyset pagination `(last_activity,id)` for large histories. |
| P2-7 | Duplicate DDL definitions risk divergence | `turn_events` and `client_devices` appear in `schema.sql` and `remote_schema.sql` (static). | Keep one canonical definition; other file should only additive migration guards. |
| P2-8 | `device_tokens.verify` updates `last_used_at` on request path | `api/device_tokens.py` verify path performs SELECT+UPDATE (static). | Debounce last-used updates (e.g., only if stale > N minutes) or write asynchronously. |
| P2-9 | Pool/acquire defaults may hide saturation | `db/connection.py` pool defaults `min_size=2,max_size=10,command_timeout=30`, acquire timeout default 10s (`acquire` signature). No `statement_timeout`/`idle_in_transaction_session_timeout` observed. | Expose metrics for pool waits/timeouts; set server-side `statement_timeout`/`idle_in_transaction_session_timeout` appropriately for request paths. |

## Lock / hang notes

- **Turn claim renewal**: `TurnOwnership.start_renewal` / `renewal_loop` handles lost ownership; `turns.py` claim/release must always run on teardown. Risk is operational if renewal task cancelled without close — audited in core-turn report; DB side uses claim expiry.
- **Advisory locks**: `usage_store.reserve` takes per-scope `pg_advisory_xact_lock(hashtextextended(...))` in fixed order (`core/usage.py:485-492`) — good. `memory/consolidator` uses dedicated connection + xact advisory lock (`memory/consolidator.py:284-300`) — avoids pool self-deadlock; good.
- **Long tx + awaits**: eviction fallback and some archive paths open transactions around row work; ensure no network/LLM awaits inside tx. Static review found row-by-row tx but no obvious external awaits inside `conn.transaction()` blocks sampled.
- **Runtime schema lock**: `initialize_runtime_schema` takes `pg_advisory_xact_lock('machina:runtime_migrations',0)` and runs DDL files in a transaction (`db/connection.py:495-517`) — safe against concurrent migration runners but can block startup on lock contention.

## Bloat / vacuum

- **[live]** `context_archive`: 177 MB total, 166 MB embedding index, 0 rows. Action: `VACUUM (ANALYZE) context_archive; REINDEX TABLE context_archive;` during maintenance window.
- **[live]** `llm_usage`: 2515 rows, 439 dead, last autovacuum 2026-11-27 — monitor growth.
- **[live]** `permission_grants`: 49 dead, last autovacuum 2026-10-17 — check autovacuum thresholds.
- **[live]** `resident_events`: 4330 rows, 340 dead, 51,214 seq scans — add index and confirm retention policy.

## Concrete next fixes (smallest-first)

1. Add missing DDL/runtime migrations for the four drifted column sets (P1-1).
2. Add `resident_events(created_at DESC, id DESC)` and session title FTS GIN indexes with concurrent migration strategy (P1-5).
3. Cache or precompute `/metrics` usage totals; avoid full `llm_usage` aggregate per scrape (P1-4).
4. Guard/reshape startup DDL to eliminate per-boot DROP/ADD where possible (P1-3).
5. Plan `turn_events.append` redesign to remove session-row lock + per-event retention delete from hot path (P1-2).

## Read-only command log (high level)

```sql
SET default_transaction_read_only=on;
SELECT version(); SELECT extname, extversion FROM pg_extension;
SELECT * FROM schema_meta;
SELECT relname, n_live_tup, n_dead_tup, seq_scan, idx_scan, last_autovacuum, pg_total_relation_size(...) FROM pg_stat_user_tables ...;
SELECT indexrelname, idx_scan, pg_size_pretty(...) FROM pg_stat_user_indexes ...;
EXPLAIN (COSTS OFF) ...; -- hot queries, with enable_seqscan/bitmapscan toggles
SELECT column_name FROM information_schema.columns ...; -- drift comparison
```

No mutations were executed. All live inspection used read-only transaction or read-only statements.
