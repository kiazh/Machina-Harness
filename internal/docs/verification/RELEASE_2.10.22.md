# Machina 2.10.22

Make Maki delegate real desktop work, control any native app, and benchmark it
with receipts.

## What changed

- **Coordinator action guard:** a resident coordinator reply that only
  acknowledges or promises work (“On it — opening Discord…”) without calling
  `delegate` now triggers one bounded repair nudge and replan. The old guard
  only caught fabricated `queued <hex>` worker claims.
- **Natural-language browser/search routing:** ambiguous search/browse wording
  goes to the resident LLM instead of the deterministic instant parser. The
  prompts infer the requested site and missing words and navigate to the site's
  encoded search-results URL in the requested browser.
- **Maki desktop fixes:** stable `com.machina.maki` code-signing requirement so
  TCC grants survive rebuilds; permission Settings panes open directly on macOS;
  hover no longer prompts for Screen Recording when capture is unavailable;
  overlay reply text fades out after a read-time hold.
- **Generic native-app control in `computer`:** `list_windows`, `double_click`,
  `focus`, `set_value`, `select`, `check`, `uncheck`, `scroll`, `headed`, and
  full-tree `read` for static text/values (alongside actionable `observe`).
  Headless `launch` no longer sends the policy-denied `--activate` flag.
- **Universal live-app benchmark:** `maki/bench/live_apps.py` drives any app
  through `agent-desktop` from JSON specs: `list --installed`, `inspect`,
  `smoke`, `spec`, `calculator`, and `message`. Every selector resolves from a
  fresh snapshot; tasks pass only on fresh verification; zero model tokens and
  zero retries. See `maki/bench/README.md`.
- **Resident prompts:** workers are told to use `computer` generically for any
  installed app, pass `headed=true` when visible focus is needed, and use
  `read` to verify static results. Coordinator prompt forbids assuming an app
  is unsupported.
- **Token budget:** refreshed checked-in baselines for the compact generic
  schema: `tool_schema_default` 1,011, `tool_schema_full` 6,854,
  `capability_catalog_all` 4,788, `core_system_prompt` 948.

## Verification

- Focused tests: `tests/test_unbacked_delegation_guard.py`,
  `tests/test_maki_live_apps_bench.py`, `tests/test_computer_tool.py`,
  `tests/test_computer_guard.py`, `tests/test_token_bench.py`,
  `tests/test_research_prompts.py`, `tests/test_agency_browser_fallback.py`,
  `tests/test_self_model.py`, `tests/test_maki_dexterity_bench.py` passed.
- `tools/architecture_report.py --check` clean; token budget gate passes.
- Live universal benchmark (headed real app control, 0 tokens, 0 retries):
  - Calculator `47*19+126` → display verified `1,019` (25 actions, 5.27 s).
  - Messages send to a real contact verified in fresh snapshot (10 actions).
  - Discord DM open and send verified in fresh snapshot.
  - Smoke passed for Messages and Discord; catalog found 100 installed bundles.
- Live end-to-end Maki: “open the calculator app, make it show 12 times 12,
  read the display to confirm, and tell me the result” delegated to a worker,
  drove Calculator, verified `12×12`/`144`, and Maki replied “Calculator's open
  and reads 12 × 12 = 144.”

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.22.tgz`: `eef53f2f0068ec880342bc0e7a50a8a60e8c13fc1b691ca6fa95f329496a01d1`
- `machina-setup-source-2.10.22.tar.gz`: `5187b61a818bbae5e9db2ddfdb53c0f6b00634e3e1225c3a212c5c879e8b538b`
