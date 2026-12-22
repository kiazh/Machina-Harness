# Deployment and recovery

The v1.0.0 gate requires code checks plus an identified staging deployment,
provider provisioning, monitoring/alert delivery, and a verified restore. Current
evidence is in [the completion ledger](internal/docs/archive/plans/PRODUCTION_COMPLETION_PROGRESS.md).
Use [SECURITY.md](SECURITY.md) for boundaries and limitations.

## Configuration contract

For normal settings: per-call/session override → `MACHINA_<KEY>` → documented
legacy variable → YAML configuration → default. Secret settings use the same
overrides/environment precedence, followed by mounted `<ENV_NAME>_FILE`, then the
configured Vault/AWS backend. YAML credential fields are ignored; an explicitly
selected invalid mounted file fails rather than falling through to another key.
Dotenv fills absent environment values and never overrides real environment.
Backend credentials cache for 60 seconds; operator rotation invalidates that
cache, and new provider instances resolve current values. Existing requests may
finish with the credential they originally acquired.

The installer pins the checkout to a release tag and writes
`MACHINA_UPDATE_PIN` to the installed commit; auto-update refuses any other
`origin/main`. To move to a new release, reinstall from its tag or update the
pin explicitly after verifying the signed release.

Do not put credentials in YAML, command arguments, image layers, prompts, tool
arguments, or monitoring labels. Use process environment, ACL-protected mounted
files, Vault, or AWS Secrets Manager. `MACHINA_ENV_FILE` selects the operator-managed
dotenv path. Secret updates validate/persist before activating; failed writes
preserve the previous live setting. Configure only trusted backend endpoints.

| Requirement | Setting/check |
|---|---|
| PostgreSQL 16+ | `DATABASE_URL` or `MACHINA_DATABASE_URL`; dedicated application role; encrypt remote transport and limit network access. |
| Extensions | `vector`, `pg_trgm`; install with an administrative role before using a restricted runtime role. |
| Test isolation | `MACHINA_TEST_DATABASE_URL` must name a separate test database. Never point it at production. |
| Provider | `MACHINA_PROVIDER`, `MACHINA_MODEL`, matching provider key, or operator-configured Ollama service. |
| HTTP authorization | `MACHINA_API_KEY`; terminate TLS at a trusted edge. `/health` and `/ready` are public; `/metrics` requires authentication. Machina is single-operator: every API-key holder and allowlisted OIDC subject acts as the same operator with shared sessions and memory. When OIDC is enabled, `MACHINA_OIDC_ALLOWED_SUBJECTS` must list the operator subjects; an empty allowlist fails closed, and more than one subject refuses startup unless `MACHINA_OIDC_MULTI_OPERATOR=1` explicitly accepts the shared workspace (there is no per-user isolation). Host mutation over `/rpc` remains on the local terminal channel. |
| Local gateway | `MACHINA_GATEWAY_TOKEN`; TUI launcher provisions its own token. Do not publish unauthenticated stdio transport. |
| Provenance | `MACHINA_PROVENANCE_KEY`, distinct from API/provider keys. |
| MCP OAuth | `MACHINA_OAUTH_MASTER_KEY` (base64 of exactly 32 bytes) on headless/Docker hosts with no allowlisted OS keyring; without it OAuth reports `storage_unavailable`. State lives under `~/.machina/oauth/` (directory 0700, files 0600) or the OS keyring (`Machina/MCP-OAuth`). |
| Workspace | `MACHINA_WORKSPACE_ROOT`; provision separate trusted script root with `MACHINA_SCRIPTS_DIR`. |
| Docker sandbox | Working daemon and built `Dockerfile.sandbox` image; inspect approved mounts/network policy. Absence refuses sandbox execution. The sandbox needs the host Docker daemon: inside the Compose deployment the app container has neither the CLI nor the socket mount, so `sandbox` mode is unavailable there by design (fail-closed) — run sandbox mode from a host install. |
| Search | Optional operator-controlled `SEARXNG_URL`; internet fetching still enforces per-hop address/deadline restrictions. |
| HTTP rate limit | `MACHINA_HTTP_RATE_LIMIT`, default 120 requests/minute per transport peer per worker; 0 disables. Enforce a deployment-wide limit at the trusted edge. |
| Usage budgets | Session/agent token/request limits under `MACHINA_USAGE_*`; defaults 0 (unlimited). Set explicit production budgets. |
| Timeouts | `MACHINA_TURN_TIMEOUT` 300 seconds compute; `MACHINA_APPROVAL_TIMEOUT` 300 seconds wait. Both validate 1–3600. |
| Ownership | Turn TTL 360 seconds; renew every 30 seconds. Mutation TTL 120 seconds. Scheduler lease 300 seconds, periodically renewed. |

## Install, upgrade, and rollback

Use a pinned release artifact and locked UI dependencies. Python 3.11+ and Node
22.19+ are required for the current TUI. A non-editable Python wheel supplies the
Python runtime and built-in skills; set `MACHINA_UI_DIR` to a matching checkout's `ui/`
and run `npm ci --ignore-scripts --prefix ui` for the TUI. Keep the UI and backend
from the same release; the TUI negotiates protocol v2, while legacy clients that
omit `protocolVersion` retain v1. See [the wire contract](communications/ui-gateway-protocol.md).

Docker Compose renamed its application-home volume from `ahhome` to
`machina-home`. Following the project default, the old volume's physical name is
`<compose-project>_ahhome` and the new one is `<compose-project>_machina-home`
(usually `machina_*`). Carry state over once while `app` is stopped:

```bash
docker compose stop app
docker volume create machina_machina-home
docker run --rm -v machina_ahhome:/from:ro -v machina_machina-home:/to alpine \
  sh -c 'cp -a /from/. /to/'
docker compose up -d
# keep machina_ahhome until the new deployment is verified, then remove it.
```

The `ahhome:` entry stays declared for one release as a documented legacy alias
(not mounted); it can be deleted in the release after the next one.

Before upgrade: stop accepting work; drain or stop active workers; capture a
consistent backup and record artifact/config versions. Run `machina init` using an
operator migration role. Schema application is an atomic transaction and can be
repeated. The gateway, CLI, and runtime apply additive runtime migrations at
startup (`initialize_runtime_schema`: growth, delegation, image-context, and
soulspec tables, under an advisory lock); a failed upgrade fails closed instead
of serving traffic. The base schema still requires `machina init`: deploying code that
references new base-schema columns without running `machina init` first fails at turn time
(`UndefinedColumnError` on first write), not at boot — always migrate before
starting new workers. Legacy modes migrate to `ask`; execution claims remain separate from
session business status. Action digests are version 3 (workspace identity, the
shell payload, and the write target's base revision are bound); approvals
persisted under v1/v2 digests never resume and require fresh review. Preserve
provider/backend configuration separately.

Verify `/health`, `/ready`, authenticated `/metrics`, TUI and HTTP chat, approval
resume, memory/RAG, interval/heartbeat/cron/script jobs, and cancellation before
allowing production traffic. Exercise a competing worker and stale-token finish.
Confirm no sensitive payload appears in exported logs or audit records.

Rollback means stop/drain the new runtime, restore the verified database backup
into a replacement database, reinstall the prior pinned runtime/UI artifacts,
and restore the matching configuration. Do not attempt a destructive in-place
reverse migration. Never run old and new workers against an unverified schema.
Keep the failed database read-only for diagnosis until retention policy permits
disposal. Recheck readiness and representative flows before switching traffic.

## Backup and restore

Use PostgreSQL `pg_dump -Fc` with a client compatible with the server. Set
`PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE` and an ACL-protected password file or
secret-provisioned `PGPASSWORD`; omit credentials from command arguments/logs.
Back up the whole application database, not only transcript tables. Store dumps
encrypted off-host with access auditing and checksums. Back up non-secret config,
trusted scripts/policy, deployment manifests, and references to separately
provisioned secrets. Never copy provider keys into a dump or release artifact.

For each release, restore into an isolated database with both extensions and
matching roles using `pg_restore --exit-on-error --single-transaction`. Compare
session, context, memory, approval, job, and usage counts plus representative
record digests. Re-run initialization and smoke tests on the restored database.
Verify that no stale claimed job or turn resumes automatically without fencing
and review. Record backup checksum, restore duration, tested application version,
and recovery point/time in the deployment record. A dump command succeeding is
insufficient evidence until the restore and application checks pass.

The operator must choose backup frequency, retention, RPO/RTO, encryption keys,
and an off-host destination. This repository does not silently choose a
production retention policy or claim an external backup has been verified.

## Monitoring, audit, and retention

Probe `/health` for liveness and `/ready` for DB/schema availability. Readiness
does not prove that a provider, Docker daemon, or external search service works.
Scrape authenticated `/metrics` with a secret file or protected bearer credential.
The application exposes operation counts/latencies and durable usage aggregates.
Provider, approval, cleanup, claim-loss, RAG, and scheduler diagnostics use bounded
operation names, IDs and counts; never put conversation content in labels.

Alert on unavailable readiness, repeated provider errors/429s, claim loss,
cleanup timeout/late failure, audit persistence failures/dropped entries,
budget exhaustion, scheduler lease loss, and failed jobs. For example, the
exported `machina_operations_total{operation="audit.persistence.failed"}`
counter should produce an alert when its increase over five minutes is nonzero,
and `audit.spill.failed` should alert because it means a dropped event could not
even reach the local spill file. First verify the selected metric labels
against a staging scrape. Send a controlled test failure through the configured
alert path and confirm delivery and recovery.

Gateway logs rotate at 5 MiB with three backups per gateway log file (about
20 MiB including the current file). Multiple processes writing the same
rotating file need an operator-managed collector or separate process log paths.
Protect `~/.machina/logs`; exception messages are scrubbed, and audit events
exclude raw prompts/completions/tool payloads. The audit writer is best effort
(no blocking backpressure), but a dropped event is no longer lost silently:
queue overflow, shutdown/before-start drops, and failed SQL writes append one
sanitized JSON object per line to `<machina_home>/logs/audit-spill.jsonl`
(survives a restart; `audit.queue.dropped*`, `audit.spill.written` and
`audit.spill.failed` counters report the path). The spill is bounded: at 10 MiB
the previous generation rotates to `audit-spill.jsonl.1` (one generation, so
disk use is capped at roughly twice the limit); an oversized single record is
still written once. If the file cannot be written, the old metrics/log-only
behavior applies. Include the spill file in log shipping/retention and alert on
`audit.spill.failed`, which means an event may exist only in process logs.
The scheduler's hourly housekeeping prunes operational rows according to
`audit_retention_days` (default 365), `usage_retention_days` (730),
`optimization_shadow_retention_days` (30), and `artifact_retention_days` (30);
set any of them to `0` to keep that table forever. It also self-cleans cold
derived context chunks and archive rows after `context_retention_days` (90)
and `context_archive_retention_days` (180), weak/duplicate/over-cap memories
above `memory_max_per_agent` (5000), and settled/failed delegated child chats
after `subagent_retention_minutes` (1440) or above `subagent_max_retained` (4)
per parent; set a retention period to `0` to disable that age expiry. Summaries,
checkpoints, documents, pending approvals, live/claimed workers, and Maki's
resident session are preserved. User sessions, durable transcripts, approvals,
jobs, Maki's self-model and resident core memory, growth notes, RSI history, and
personal projects are never removed by this cleanup. Related follow-ups reuse
an idle child chat before a new one is spawned, and compacting a parent retires
its idle children immediately. `session_retention_days` above `0` remains an
explicit opt-in to delete inactive sessions after that age. Operators can run
`/context cleanup` and `/memory cleanup [all]` (or the corresponding
`context.cleanup` / `memory.cleanup` RPCs) to invoke the bounded sweeps now.

Deleting a chat manually removes that session's transcript chunks and archive,
artifacts, approvals, jobs, steering, cache, pending memories, and
delegation/session metadata. The usage ledger stays for ancestor/child budget
accounting and is bounded by `usage_retention_days`. A live or resumable child session is an independent
run and keeps its own transcript and budgets when its parent is deleted; the
parent link is cleared. Approved memories and RSI/growth evidence survive. PostgreSQL vacuum,
Prometheus retention, and backups remain operator policy. Restrict log readers and verify redaction with synthetic
credentials before enabling external log shipping.

## Incident recovery

On DB failure, stop new effects and investigate connectivity/readiness. Failed
claim renewal cancels work; failed release leaves `turn.cleanup_pending` rather
than a success event. Restore DB access and inspect owner/expiry metadata before
takeover. Stop any still-running failed worker first when it may own uncontrolled
external effects. Do not manually clear another live owner's claim.

For a hung provider or task, use progress stages to distinguish waiting for
provider, running tool, joining optional work, closing clients, and releasing
ownership. Bounded observation retains resistant work; shutdown cannot guarantee
termination. Stop the process/container when necessary, then let leases expire.
Inspect script children/containers before restarting jobs. Resume an approved
HTTP action using its request/session/original-turn binding; never replay a
consumed approval or regenerate a changed action under the old approval.

## Release record

Record artifact hashes, supported platform test results, schema upgrade/rollback
evidence, real gateway/UI checks, provider provisioning, sandbox availability,
staging smoke results, alert delivery, log redaction/retention, and actual backup
restore evidence. Release `v1.0.0` only when every required gate is verified.

## End-to-end acceptance gate

Run `.venv/bin/python tools/e2e_gate.py` against a test database to exercise the real journeys and write a proof under `internal/docs/verification/proofs/`. Use `--journeys j1,j5` for a subset and `--db-url` only when the target database name does not contain `test`.
