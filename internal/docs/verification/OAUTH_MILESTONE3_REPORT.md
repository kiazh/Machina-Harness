# OAuth/MCP milestone 3 — multi-MCP lifecycle (short report)

Branch `ember/oauth-browser-certification`, on top of reviewer commit
`c95db36`. Fixtures are local/loopback simulations; **GitHub is simulated
locally** (canned repositories, fake PAT via `GITHUB_MCP_PAT` header-ref,
no live GitHub API or real token).

## MCP fixtures exercised

| Fixture | Transport/auth | Endpoint shape |
|---|---|---|
| `GitHubShapedFixture` | streamable_http, `Authorization` header-ref (Machina sends `Bearer <ref>`) | `/mcp`, 26 tools incl. `search_repositories` (paginated), `get_file_contents`, `list_issues`, side-effecting `create_issue`, `big_text` |
| `OAuthBrowserFixture` | streamable_http + OAuth (fake issuer) | `/mcp` plus `/auth/{authorize,token,revoke,register}`, PRM + AS metadata |
| `HttpMCPFixture` (api-key) | streamable_http, `X-Api-Key` header-ref | `/mcp` (`ping/echo/mutate/big_text`) |
| `HttpMCPFixture` (public) | streamable_http, no auth | `/mcp` |
| stdio fixture server | stdio (`sys.executable` + fixture script) | `ping/upper/add` |
| `HttpMCPFixture(always_reject)` | streamable_http, always 401 | fails closed |

## Durable suite: `tests/test_mcp_multi_fixture_lifecycle.py` (4 tests)

- GitHub: 3 cycles of configure → connect_and_discover → tools_list (26) →
  describe → agent `mcp_list` paging (offset 20 → 6) → agent `mcp_call`
  `search_repositories` pages 1–3 (7 repos, disjoint) → truncation
  (`big_text` bounded by `result_limit=2048`) → direct `create_issue` →
  disconnect; final cycle removes. Agent-path `create_issue` is blocked by
  the approval gate (`ConnectorToolError`, zero dispatched effects).
  PAT asserted absent from `mcp.json` (named ref present), public
  list/status views, logs (`caplog`), and tool output.
- Inventory: 5 servers configured at once; namespaced tool isolation;
  repeated calls on each healthy server; duplicate configure bumps one
  revision (no duplicate entry); stale `expected_revision` rejected;
  removing `public` leaves the rest intact. Broken server fails closed
  (no CONNECTED connection, empty catalog); wrong PAT fails closed and
  the correct secret recovers in the same inventory.
- OAuth server through `ConnectorService`: httpx consent login
  (`client_secret_post` exchange) → connect/call → disconnect →
  `auto_connect_authorized` reconnect → call → forget+revoke
  (`succeeded`, post) → connect now requires authorization.
- OAuth preview digest changes when configuration revision changes.

## Revoke `client_id` nit — decision

Body `client_id` is now sent **only for `client_secret_post`**. Basic
already identifies the client in the `Authorization` header (RFC 6749
§2.3.1: one auth method per request); a second body identity channel is
redundant and a mismatch risk with strict providers. Regression tests
cover both directions in `tests/test_oauth_client_auth.py` (`post`
includes `client_id`+`client_secret`, no `Authorization`; `basic` sends
`Authorization: Basic …` and no body `client_id`/`client_secret`).

## Runs (this milestone)

- `pytest tests/test_mcp_multi_fixture_lifecycle.py` — 4 passed (twice,
  separate processes).
- `pytest tests/test_oauth_browser_certification.py tests/test_oauth_client_auth.py tests/test_oauth_resource_compatibility.py` (with Playwright temp dir) — 22 passed combined set earlier in milestone; browser tests skip cleanly without Playwright (verified: 5 skipped).
- Full repo suite: **1996 passed, 125 skipped** (baseline 1991 + 5 new tests).
- Pinned DevTools OAuth files (17 files) with `MACHINA_REPO=<this checkout>`:
  **217 passed, 9 skipped**.
- Ruff clean on changed files.

## Not yet done (milestone 4/5)

Repeated (3× separate-process) browser runs with committed screenshot
artifacts, final `OAUTH_BROWSER_CERTIFICATION.md` report with RFC mapping.
