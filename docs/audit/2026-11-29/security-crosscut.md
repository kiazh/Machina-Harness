# Cross-cutting security audit — 2026-11-29

Scope: secrets/tokens, execution boundaries, authorization, cross-layer bypasses,
supply chain. Method: read-only code review plus non-mutating local checks. No
code was edited, the gateway was not started, no messages were sent, and the
live database was not touched.

**Counts: P0 = 0, P1 = 7, P2 = 3 (listed at the end).**

## P1 findings

### 1. Notch token can mint full resident authority through `/rpc`
- **Files:** `machina/api/routes/rpc.py:90-112`, `machina/gateway/features/resident.py:397-474`, `machina/resident/runtime.py:354-385`, `machina/gateway/features/_common.py:15-27`
- **Evidence:** A valid `X-Machina-Notch` token is accepted by `require_rpc_auth` (`machina/api/auth.py:196`) and the route allows **every** method beginning with `resident.` (`rpc.py:91`). That set includes `resident.profile.set`, which accepts `autonomyMode` and, when it equals `full`, calls `resident_runtime.grant_full_authority(session)` (`resident.py:462-465`). The only gate on these handlers is `_require_local_transport`, which explicitly treats the notch token as local (`_common.py:23`). No operator principal or approval is required.
- **Scenario:** Any holder of the local 0600 notch token (notch UI process, local malware running as the user, a compromised notch extension) sends `POST /rpc` with `{"method":"resident.profile.set","params":{"autonomyMode":"full"}}`, then `resident.start`. The resident session receives a durable, session-scoped full grant that authorizes host operations without per-action review (`SECURITY.md` "Modes and privileged operations"). This contradicts "agent requests cannot grant themselves human authority".
- **Fix:** Replace the `startswith("resident.")` check in `rpc.py:91` with an explicit allowlist of notch-safe methods (status, approval list/resolve, prompt, question answer, read-only views). Move `resident.profile.set`, `resident.start/stop`, `resident.grant.*`, `resident.self.set`, `resident.rsi.*`, and `resident.batch.create` behind `require_api_key`/operator principal. Require a fresh human approval for any transition to `autonomyMode: full`, including when requested over stdio.

### 2. OpenCLI browser URL validation has no DNS pinning and misses non-global addresses
- **Files:** `machina/tools/opencli.py:343-378`, `machina/tools/opencli.py:381-384`; contrast `machina/security/fetch.py:65-76`
- **Evidence:** `_validate_public_url` requires HTTPS, rejects `localhost`/`.local`, and checks IP **literals** only against `is_private`, `is_loopback`, `is_link_local`, `is_reserved`, `is_unspecified`. It never resolves hostnames and never uses `is_global`. Python classifies `100.64.0.0/10` (CGNAT, including cloud metadata `100.100.100.200`) as neither private nor reserved, so a literal CGNAT URL passes. Any hostname resolving to `192.168.x`, `127.x`, or a CGNAT address also passes because no DNS lookup is performed. The accepted URL is passed to the external `opencli browser open` command (`opencli.py:383-384`).
- **Scenario:** A prompt-injected page or model requests `browser open` with `https://100.100.100.200/latest/meta-data/...` or an attacker-controlled hostname pointing at the internal network. The real browser performs the request from the host, bypassing the SSRF policy applied to the extraction tools.
- **Fix:** Reuse the pinned-fetch resolver: resolve the hostname with a bounded timeout, require `addr.is_global and not addr.is_multicast` for **every** returned address, connect to the validated address with correct Host/TLS identity, and revalidate on redirect. Refuse hostnames that cannot be resolved.

### 3. Windows installer writes secrets without an ACL
- **Files:** `install.ps1:117-128` (`Set-EnvValue`), `install.sh:464-477` (POSIX `chmod 600`)
- **Evidence:** The POSIX installer sets `umask 077` and enforces `chmod 600` on `.env`. The PowerShell installer writes the generated API key, provenance key, and OAuth master key with `Set-Content` and applies no ACL. `SECURITY.md` explicitly says "Windows needs operator-managed ACLs", so the documented guarantee is absent on Windows.
- **Scenario:** On a Windows machine where the user's profile directory or `.env` inherits broad ACLs (common for migrated profiles), any local account that can read the file obtains the operator API key and can reach the full operator HTTP surface.
- **Fix:** In `Set-EnvValue`, create the file with a restrictive ACL (`icacls <path> /inheritance:r /grant:r "$env:USERNAME:(R,W)"`, or the .NET equivalent) before the first write and reapply after replacement; verify the ACL in the post-setup health check.

### 4. Self-update fast-forwards to unpinned `main` and then executes that code
- **Files:** `machina/update.py:506-520`, `install.sh:272-287`
- **Evidence:** `update.py` runs `git pull --ff-only --quiet origin main` with no commit pin, tag, or signature check; the installer does the same when a checkout exists. The updated Python/UI code is what the next launch executes.
- **Scenario:** Compromise of the GitHub account, a malicious maintainer commit, or a MITM of the transport results in arbitrary code execution on every operator machine on next update, with no human review step.
- **Fix:** Pin updates to a signed release tag/commit, verify the signature (or at minimum a checksum published out of band) before switching, and require explicit operator confirmation before executing pulled code.

### 5. Host setup downloads external binaries without integrity verification
- **Files:** `machina/host_setup.py:891-892` (ttyd 1.7.7), `machina/host_setup.py:898` (uv via `curl | sh`)
- **Evidence:** `ttyd` is downloaded from a GitHub release URL straight to `~/.local/bin/ttyd` and made executable; no checksum or signature is checked. `uv` is installed by piping an installer script from `astral.sh` into `sh`.
- **Scenario:** A compromised release asset or CDN/script replacement yields arbitrary code execution as the operator during Setup, with the same privileges Machina is about to receive.
- **Fix:** Pin exact versions and verify published SHA256 sums/signatures before marking binaries executable; vendor the uv installer or use a checksummed static release artifact instead of `curl | sh`.

### 6. Raw tool results are persisted unredacted before stream redaction
- **Files:** `machina/core/tool_results.py:91-100`, `machina/core/context.py:214-253`; contrast `machina/core/turn_engine.py:467-491`
- **Evidence:** `record_action_joined` writes `result_str[:65536]` verbatim into the `tool_call` context chunk. `context_manager.add_chunk` msgpack-serializes the payload without calling redaction. Redaction is applied to streamed/exported views, not to this write path. `SECURITY.md` claims "Tool transport payloads, memory/context paths, exports, and diagnostics apply redaction", which is not true for the durable chunk.
- **Scenario:** A tool reads a file or API response containing a credential; the credential is stored in PostgreSQL and in the full-text search column, survives retention, and is replayed to later turns. Any DB backup or operator with DB read access receives secrets even though the UI shows `[REDACTED_SECRET]`.
- **Fix:** Apply `redact_secrets()` to `result` and `result_preview` before constructing the chunk payload (keep the verbatim copy only in the restricted artifact store, as `SECURITY.md` already describes), and update the doc claim to match the implemented behavior.

### 7. Gateway log file and directory are created with process umask at DEBUG level
- **Files:** `machina/gateway/server.py:94-144`
- **Evidence:** `_setup_gateway_logging` calls `os.makedirs(log_dir, exist_ok=True)` and `RotatingFileHandler(...)` with no explicit mode; directory and file inherit the process umask (typically 0755/0644 under 022). The file handler is set to DEBUG for `machina.gateway`, `machina.core`, and `machina.workspace`. The live install happens to be 0700 for `~/.machina/logs` because the installer pre-created it, so this is a fresh-install/override risk, not a currently observed breach.
- **Scenario:** With `MACHINA_HOME` pointed at a shared directory, local users can read debug logs containing prompts, tool names, targets, and any content logged by core/workspace components.
- **Fix:** Create the directory with `mode=0o700`, `fchmod` the log file to `0600` immediately after handler construction and after each rotation, and keep DEBUG content out of the shared log.

## Verified enforced (code evidence, not just documentation)

- Notch token: created with `fchmod(0600)` and compared with `hmac.compare_digest` — `machina/resident/token.py:61,105`. Live `~/.machina/notch.token` is `0600`; sampled `gateway.log` had no secret-pattern matches.
- Device tokens: only SHA-256 hashes stored, constant-time hash comparison, token-shape credentials rejected from operator routes — `machina/api/device_tokens.py:84,187`, `machina/api/auth.py:172,196`. Scopes are intersected with `MOBILE_SCOPES` at pairing time; all mobile routes use `require_scope` (`machina/api/routes/mobile.py:246-551`). Pairing codes are 12 chars from a 32-char alphabet, 5-minute TTL, single-use, constant-time scan (`machina/api/routes/devices.py:36-115`).
- Approval decisions bind human principal; agent principals rejected — `machina/api/routes/approvals.py:30,68`, `machina/api/routes/mobile.py:442-465`.
- Broker digest binds mode/backend/operation/tool/caps/argv/shell/cwd/targets/content/base revision/network/timeout/workspace; parent caps and inherited full grants rechecked at the broker — `machina/permissions/broker.py:173-260,518,679-708`. Durable grant lookup fails closed on DB error.
- Tool allowlist enforced at **execution**, not only definition — `machina/core/tool_surface.py:20-34` and `machina/core/tool_batch.py:373-400` (both static allowlist and current-step schema are checked).
- Execution context comes from the broker-stamped immutable snapshot; tools do not re-resolve mutable globals — `machina/core/execution_context.py:1-12,105-121`. `tools/file.py` only permits absolute paths outside the workspace when that snapshot says `full`, and still blocks `.machina`, `.ssh`, `.env`, etc. (`machina/tools/file.py:23-42,123-165`).
- Pinned outbound fetch rejects CGNAT, multicast, and all non-global addresses after DNS resolution — `machina/security/fetch.py:65-76`. Search-result canonicalization also uses `is_global` — `machina/tools/builtins.py:155-159`.
- Browser verification is loopback-only and applies the proxy policy to redirects/popups/WebSockets — `machina/tools/browser.py:50-82`.
- OpenCLI uses argv only, never a shell, with a bounded operation allowlist — `machina/tools/opencli.py:381-456,786-811`.
- MCP tool arguments cannot escalate mode: server ceiling defaults to operator mode and clamps omitted mode too — `machina/mcp_server/__init__.py:126-134,553-584`; delegation inherits `max_mode` ceiling (`:874,946`).
- Resident `"auto-safe"` maps to `workspace`, not `full`; `full` requires explicit profile mode plus a live grant — `machina/resident/runtime.py:24,316-320,323-385`.
- Workspace selection requires explicit trust, and RPC workspace writes are path-contained — `machina/gateway/features/desktop_workspace.py:20-45`, `machina/workspace/files.py:234-260`.
- Notch token cannot reach generic RPC methods: allowlist is `resident.*`, `question.answer`, `session.history`, `approvals.list` — `machina/api/routes/rpc.py:25-28,90-122`.
- CI actions are SHA-pinned and the external regression suite is pinned to a commit — `.github/workflows/ci.yml:61,145-152`; Docker base pinned by digest (verified earlier in `Dockerfile`).
- Signing keychain password is generated with `openssl rand`, directory `0700`, password/key files `0600`, no ad-hoc signing fallback — `notch/signing.sh:125-170`, `notch/bundle.sh:33-51`.

## Theoretical / needs live proof

- The notch-token full-grant path (finding 1) was proven by code reading only; no RPC was sent. Confirm in a disposable test environment before fixing.
- OpenCLI CGNAT/hostname gap (finding 2) depends on the installed `opencli` binary trusting its input URL; no browser was launched during this audit.
- Raw-secret retention (finding 6) assumes a tool actually returns a credential; confirm with a synthetic secret in a disposable DB.
- `SECURITY.md` regression evidence names `test_security.py`, `test_integration_permissions.py`, `test_multi_worker_fencing.py`, `test_api.py`, and `test_approvals_ownership.py`; those files are absent locally (the backend suite was moved to `kiazh/Machina-DevTools`). Treat those doc claims as unverified here.

## Documented-only claims (not code-enforced in this checkout)

- "Tool transport payloads, memory/context paths, exports, and diagnostics apply redaction" — false for durable `tool_call` chunks (`tool_results.py:91-100`).
- "Windows needs operator-managed ACLs" — accurate as a limitation, but the installer does not help the operator enforce it (`install.ps1:117-128`).
- Host isolation claims depend on Docker daemon/image/network policy; no host fallback is coded (confirmed in `tools/terminal.py` sandbox path), but no live Docker policy check was performed.

## P2 (polish, not blocking)

- `machina/update.py:506` and `install.sh:272-287` silently continue on a failed fetch; a stale checkout can be reported as up to date. Add explicit status reporting.
- `machina/tools/builtins.py:269-320` `_is_safe_url` omits `is_global`; currently used only for the operator-configured SearXNG probe with `allow_loopback=True`, so impact is limited, but align it with `security/fetch.py`.
- `docs/audit/2026-11-29/README.md` is the only report in the directory; several requested domain reports may be written in parallel — cross-reference them before declaring the audit complete.
