# MCP OAuth browser certification — final report

Branch `ember/oauth-browser-certification` (commits `48d2c8e`, `1abaf42`,
reviewer formatting `c95db36`, `ff76cdd`, plus this report commit; not
pushed). Everything ran on **loopback fixtures with throwaway credentials**.
No live provider OAuth, no real GitHub token, no external token endpoints,
and nothing was written to `~/.machina` (all state in pytest `tmp_path`).

## What ran (exact commands)

Playwright for Python was installed **outside the repo** into a temp target
dir and driven against the system Google Chrome (headless):

```sh
uv pip install --target <tmp>/pwlib --python .venv/bin/python playwright
export PYTHONPATH=<tmp>/pwlib
export MACHINA_OAUTH_SCREENSHOT_DIR=$PWD/internal/docs/verification/oauth_browser
```

Browser suite, three separate processes:

```sh
.venv/bin/python -m pytest tests/test_oauth_browser_certification.py -q -p no:cacheprovider
# run 1: 7 passed in 15.56s
# run 2: 7 passed in 15.84s
# run 3: 7 passed in 15.21s
```

Multi-MCP lifecycle suite (two separate processes, milestone 3):

```sh
.venv/bin/python -m pytest tests/test_mcp_multi_fixture_lifecycle.py -q
# 4 passed (twice)
```

Full repository suite:

```sh
.venv/bin/python -m pytest -q -p no:cacheprovider
# without Playwright:      1996 passed, 125 skipped
# with PYTHONPATH=<pwlib>: 2002 passed, 119 skipped  (browser tests run instead of skipping)
```

Pinned DevTools OAuth suite (all 20 `*oauth*.py` files; `MACHINA_REPO`
points its conftest at this checkout, so it exercises this branch's code):

```sh
cd <pinned devtools-ci>
MACHINA_REPO=<machina-src> <machina-src>/.venv/bin/python -m pytest tests/*oauth*.py -q
# 226 passed, 9 skipped
```

Ruff on all changed files: clean.

Clean-skip verification (same browser file, no Playwright on `PYTHONPATH`):

```sh
.venv/bin/python -m pytest tests/test_oauth_browser_certification.py -q
# 2 passed, 5 skipped   (fixture-protocol tests still run; browser tests skip)
```

## Browser scenario matrix

Real Chromium clicks the fixture's HTML consent page; Machina's
`OAuthCoordinator` performs discovery, PKCE, exchange, encrypted
persistence, connect/call, refresh, revocation, and reauthorization.

| Scenario | Test | Result | Screenshot |
|---|---|---|---|
| Approve, `client_secret_post` ×3 cycles | `test_browser_login_client_secret_post_repeated` | complete; encrypted store (no token bytes on disk/in status/`mcp.json`); reconnect + `echo` call each cycle | `oauth_browser/client_secret_post-cycle0-consent.png`, `…-cycle0-callback.png` |
| Approve, `client_secret_basic` | `test_browser_login_client_secret_basic` | complete; exchange recorded as basic | `oauth_browser/client_secret_basic-cycle0-callback.png` |
| Deny | `test_browser_denial_cancels_without_persisting` | operation cancelled; `exchange == 0`; state `signed_out`; error page shown | `oauth_browser/deny-denied.png` |
| Invalid `state` at callback | `test_browser_invalid_state_does_not_consume_operation` | error page; exchange == 0; operation still `awaiting_browser`; then explicit cancel | `oauth_browser/invalid-state.png` |
| Refresh after expiry | `test_browser_refresh_and_revoke_and_401_reauthorization` (`expires_in=2`, sleep, reconnect) | refresh counter ≥ 1 via **post**; call succeeds | `oauth_browser/refresh-consent.png` |
| Server-side revocation → 401 path → re-auth | same test | call fails closed (`mutate_effects == 0`, tool-call counter unchanged); fresh browser login completes; `forget(revoke=True)` → `succeeded` | `oauth_browser/reauth-callback.png` |

Screenshots are 9–19 KB fixture pages (consent / callback / error), visually
verified; the only identifier shown is the public fixture `client_id`.

## `client_secret_basic` vs `client_secret_post` evidence

- Coordinator + browser: post exchange recorded (`last_token_auth == client_secret_post`, 3 cycles); basic recorded (`client_secret_basic`, 1 cycle).
- Refresh: post (`test_browser_refresh_…`, fixture asserts method per grant).
- Revocation: post succeeds after the fix below (`last_revoke_auth == client_secret_post`); unauthenticated revoke → `invalid_client`.
- Unit transport tests (`tests/test_oauth_client_auth.py`): post puts
  `client_id`+`client_secret` in the form and no `Authorization` header for
  exchange, refresh, **and revoke**; basic puts only `Authorization: Basic …`
  (no body `client_id`/`client_secret` on revoke).
- **Decision (revoke nit):** body `client_id` on revocation is sent only for
  `client_secret_post`. Basic already identifies the client in the header;
  RFC 6749 §2.3.1 allows one authentication method per request, and a second
  body identity is a mismatch risk with strict providers.

## Refresh / revoke / 401 evidence

See matrix rows 5–6. Additionally: refresh-token rotation is single-use
(reuse → `invalid_grant`); wrong-secret basic exchange → `invalid_client`;
forget performs local retire first, then one bounded remote revoke, and
reports `partial` honestly on failure (observed pre-fix as
`remoteRevocation=failed`, now `succeeded`).

## Bugs found and fixed (each with regression coverage)

1. **Revocation omitted `client_id` for `client_secret_post`**
   (`oauth_network.revoke_token`): providers could not attribute the body
   secret → remote revocation always failed for post clients. Fixed;
   regression: `test_revoke_uses_client_id_with_client_secret_post` +
   real-fixture browser assert; basic direction:
   `test_revoke_basic_omits_body_client_id`.
2. **Denial rendered the success callback page** (`oauth_callback`): a
   provider `error=access_denied` callback showed “Authorization received”.
   Now renders the error page; operation still terminates as cancelled.
   Regression: denial browser test.

## RFC → test mapping

| Requirement | Where verified |
|---|---|
| RFC 6749 §4.1.2.1/§10.6 — validate `redirect_uri` exactly; never redirect to unvalidated URIs | `test_fixture_metadata_and_consent_validation` (wrong redirect → 400 `invalid_redirect_uri`, no redirect) |
| RFC 6749 §10.5/§5.2 — codes short-lived & single-use; `invalid_grant` for expired/reused/mismatched | `test_fixture_token_errors_and_both_client_auth_methods` (reuse, expiry, wrong-redirect exchange) |
| RFC 6749 §2.3.1 — `client_secret_basic` vs `client_secret_post` client auth | browser basic/post tests; `test_oauth_client_auth.py` exchange/refresh/revoke |
| RFC 6749 §6 — refresh-token rotation | fixture rotation-reuse rejection; browser refresh |
| RFC 7009 — revocation endpoint semantics | fixture revoke auth tests; coordinator `forget` revoke (`succeeded`) |
| RFC 7636 §4.2/§4.6 — S256 mandatory; verifier mismatch → `invalid_grant` | fixture: `plain` rejected, wrong verifier → `invalid_grant`; coordinator uses SDK PKCE (browser flows only pass with S256) |
| RFC 7636 §4.4.1 — missing/unsupported challenge method → `invalid_request` | fixture consent validation test |
| RFC 8414 — AS metadata (`issuer`, authorization/token/registration/revocation endpoints, `code_challenge_methods_supported`, `token_endpoint_auth_methods_supported`) | fixture metadata assertions; Machina discovery in every preview (browser + DevTools suites) |
| RFC 9728 §5.1 — `WWW-Authenticate: Bearer resource_metadata=…`; PRM `resource`/`authorization_servers` | fixture PRM assertions + 401 guard header (smoke-verified); discovery-driven preview in browser tests |

Research basis: RFC 7636 full text; RFC 6749 §§2.3.1/4.1/5.2/6/10.5–10.6;
RFC 8414 metadata fields; RFC 9728 §5.1 (fetched/searched during milestone 1).

## Multi-MCP fixtures (milestone 3, summary)

GitHub-shaped (simulated locally: canned repos, `GITHUB_MCP_PAT` header-ref,
26 tools, search pagination, truncation, approval-gated `create_issue`, PAT
redaction asserted), OAuth remote, API-key header, public no-auth, stdio,
and an always-401 broken server — full lifecycle across `ConnectorService`
and the agent `mcp_list`/`mcp_describe`/`mcp_call` path. Details in
`OAUTH_MILESTONE3_REPORT.md`. **GitHub here is a local simulation of the
official preset's shape; no live GitHub API was contacted.**

## Limitations and skip conditions

- Browser tests skip cleanly when Playwright is not importable or
  Chrome/Chromium cannot launch (`MACHINA_TEST_BROWSER_EXECUTABLE` overrides
  the default macOS Chrome path; bundled Chromium also works). Fixture
  protocol tests never need a browser.
- Loopback fixtures only: no live Google/GitHub/Notion/etc. consent, DCR is
  exercised against the fixture, OIDC user login / device-code / DPoP /
  mTLS remain out of scope (see `docs/MCP_OAUTH.md`).
- Screenshots capture fixture pages only (no provider UI); sizes 9–19 KB.
- DevTools suite was run with `MACHINA_REPO` pointing at this branch, per
  that suite's own conftest contract.
