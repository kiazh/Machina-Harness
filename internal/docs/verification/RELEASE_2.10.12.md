# Machina 2.10.12

GitHub Copilot now has its own subscription model catalog, every sign-in
option resolves its own model catalog, and Copilot session-token exchange
exposes the models a seat is entitled to.

## What changed

- **GitHub Copilot subscription catalog** (`copilot` in `/models`):
  - Live per-account discovery from `GET {api_base}/models` using the VS Code
    Copilot Chat identity headers and the
    `copilot_internal/v2/token` session exchange for `ghu_` device-flow
    tokens. `X-GitHub-Api-Version: 2026-06-01` supplies the per-model
    `billing` metadata used for plan filtering.
  - Rows carry display name, vendor, context window, max output, reasoning
    efforts, and tool support. Non-chat rows (embeddings/decisions),
    policy-disabled models, preview/experimental rows, models restricted to
    other Copilot plans, and `/responses`-only models are filtered out so the
    category lists models the seat and Machina's Chat Completions transport
    can actually call.
  - Plan gates (`billing.restricted_to`) are matched against the account SKU
    from the session exchange; a free-plan SKU (`free_educational_quota`)
    only advertises zero-priced models. Verified live on 2026-12-16: a free
    educational seat's modern paid models return `400 model_not_supported`.
  - Picker path (`fast`) uses the in-process TTL cache or a curated
    Chat-Completions-safe fallback (`gpt-4o`, `gpt-4o-mini`, `gpt-4.1`,
    `gpt-4`) without touching the network; `/models catalog` refreshes live
    and a failure falls back to cache/fallback with an honest `fetchError`.
  - The Copilot provider now exchanges `ghu_` tokens for the `tid=…` session
    token and routes to the exchange `endpoints.api` host (for example
    `api.individual.githubcopilot.com`), matching the identity headers the
    token is scoped to. OAuth-app tokens (`gho_`) and fine-grained PATs still
    use the raw Bearer token; a failed exchange falls back to the raw token
    instead of blocking the turn.
- **Every sign-in catalog is complete**:
  - Grok's subscription catalog now includes every model in
    `grok_auth.MODELS`, including `grok-4.7-build-fast`, which models.dev no
    longer lists, inheriting metadata from the base `grok-4.7` row.
  - Regression coverage asserts the six `/login` options (ChatGPT, Grok,
    Copilot, OpenCode Go, Kiro, Hermes) each resolve a non-empty catalog.
  - `machina providers models [PROVIDER]` now serves every built-in through
    the gateway catalog layer (Copilot, Grok, OpenCode Go, Kiro, Hermes and
    direct models.dev families) instead of only ChatGPT/Hermes/named
    providers; `--json` mirrors the gateway payload.
  - The UI curated fallback includes Copilot rows for older gateways.
- Version bumped to 2.10.12 (Python package, npm launcher, UI, lockfile).

## Verification

- New catalog/session suite: **13 passed** (normalization and plan/free-price
  gates, cache/fallback/live picker paths, session exchange + caching +
  fallback, provider session routing, Grok completeness, sign-in catalog
  audit, CLI Copilot catalog output)
- Focused repo tests: **45 passed** (catalog, context-window catalog,
  provider catalog fast path, self-model, entrypoint)
- UI: `node --test test/features.test.ts` **165 passed**, `npm run typecheck`
  and eslint on changed files clean
- Pinned external catalog/Copilot tests:
  **84 passed** (`test_copilot_provider.py`, `test_copilot_auth.py`,
  `test_model_catalog_copilot_2026_10_15.py`, `test_models_dev_snapshot.py`,
  `test_context_windows.py`, `test_model_context_limits.py`,
  `test_gateway_providers.py`, `test_auth_subscriptions.py`); pinned CLI /
  architecture layers / model catalog tests: **61 passed**; repo CLI parity:
  **16 passed**
- Full pinned external suite: focused Copilot/transport/catalog/CLI/
  architecture suites passed locally (84 + 45 + 61); the full suite runs in
  CI on the release commit (the two Docker-daemon tests need Docker running,
  which is stopped on the release machine after native-DB cleanup)
- Repository smoke suite: **2,244 passed, 140 skipped**; coverage 52.38%
  (gate: 40%)
- Release artifacts rebuilt reproducibly:
  - `machina-harness-2.10.12.tgz`:
    `f43f8eb2ed077be4debfdd02d9da2eedf2685b625caf01738fc1a660a6efd89e`
  - `machina-setup-source-2.10.12.tar.gz`:
    `654b97b93b426daf5df70dab6547e433b7eab57be85c1f6105995aa6a4b4fd27`

## Install

```bash
npm install -g machina-harness@latest
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. `machina update` or the launch check can move an existing install to
2.10.12.
