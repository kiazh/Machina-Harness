# Tests, CI gates, and code quality audit — 2026-11-29

Read-only audit of the repository test suite, the CI gates that judge it, the
architecture ratchet, and the static-analysis/packaging scope. Repo state:
`898eb43f` ("Add the deep-audit plan and motion specification"), with the
notch working-tree changes present but untouched.

**Scope read line by line:** `tests/` (185 test modules + `conftest.py`),
`.github/workflows/ci.yml`, `.github/workflows/release.yml`,
`.github/workflows/evals.yml`, `.github/dependabot.yml`,
`tools/architecture_report.py`, `tools/architecture_baseline.json`,
`tools/dead_code_report.py`, `tools/check_release_artifacts.py`,
`tools/generate_instrumentation_seams.py`, `pyproject.toml`,
`CONTRIBUTING.md`, `docs/MAKI_ACCEPTANCE_HARNESS.md`, the DevTools contract in
`internal/docs/verification/WORKSPACE_TESTING.md` and
`internal/docs/verification/proofs/holistic_fixes_2026-10-15/LANE_T_tests_migration.md`.

No code changes, no baseline changes, no commit. The only file written is this
report.

**Environment caveat.** The local venv is Python 3.14.5; CI pins Python 3.11.
`pytest`, `pytest-asyncio`, `mypy`, `ruff`, `bandit`, `coverage`, and
`hypothesis` match `uv.lock` exactly; only the interpreter differs. The
DevTools checkout is not present in this working tree, so every claim about
"CI" below is about the two commands in `ci.yml`; I cannot inspect what
`Machina-DevTools`' own `run-tests.sh` contains beyond what the repo documents.

---

## 1. Severity summary

| # | Sev | Area | One line |
|---|-----|------|----------|
| F1 | **P0** | CI / tests | 223 DB-backed tests (all of `test_resident_acceptance`, 81% of resident tests, memory store/retriever, archive ordering, mobile, connectors) **never run in any CI job**; the green repo gate covers a different, mostly-unit suite. |
| F2 | **P1** | tests / security | `security/fetch.py` (SSRF-hardened outbound fetch, 225 stmts) and `security/oauth_keys.py` (OAuth master key, 118 stmts) have **0% coverage and no test that even imports them**, while the key docstring claims fake providers are injected in tests. |
| F3 | **P1** | architecture ratchet | The ratchet baseline is stale by **2,837 file-lines, 1,758 method-lines, and 1 import cycle**; new 5,000-line modules, deleted tracked files, and 6× nesting growth pass `--check` (demonstrated in-memory). |
| F4 | **P1** | CLI | Two independent CLI composition roots (`cli/lazy.py::_SPECS`, `cli/_app.py`) are kept in sync by hand; the only test that could catch drift is a tautology (`lazy_app.list_commands() == list(_SPECS)`). |
| F5 | **P1** | flaky test | `test_opencli.py::test_timeout_terminates_the_process_and_session` races a 1 s timeout against interpreter startup; it failed **8/8 consecutive runs under load** and passes alone. |
| F6 | **P1** | CI / installer | `install.ps1` (the advertised Windows entry point) is never parsed, linted, or executed by CI; only a substring test reads it. |
| F7 | **P1** | CI / notch | No CI job builds the Swift notch or runs `notch/test-native.sh`; 6 native test files are `skipif(sys.platform != "darwin")` and the one macOS job runs only 4 Python files. |
| F8 | **P1** | tests / skills | `machina/skills/learning.py` (364 stmts, post-turn auto-apply/revert, enabled by default for auto-apply) has **no in-repo test**. |
| F9 | **P1** | hang budget | No `pytest-timeout` dependency and no `--timeout` in CI; 74 bare `.wait()` calls (25 in `test_gateway_operations.py`) and 17 `subprocess.run` calls without a timeout can burn the 75-minute job budget. |
| F10 | **P1** | unwired feature | `UserProfileStore.record_interaction` is the only writer of `interaction_count`/`topics`, and nothing calls it, so the CLI and `memory.profile` RPC always report `topTopics: []` and count 0. |
| F11 | P2 | dead code | 17 of the 19 `Kept (R4-106)` comments claim "tests drive it"; grep shows **zero callers in this checkout** for those symbols. |
| F12 | P2 | coverage | 44% total line coverage; connectors 23%, RAG 24%, memory 36%, workspace 43%, resident 37%, research 0%, 31 files at exactly 0%. |
| F13 | P2 | mypy | The gate type-checks 13 of 447 files; the rest contain **451 errors in 150 files**, and 16 functions inside the "fully annotated" 13 are unannotated. |
| F14 | P2 | test quality | Six tests assert source text (installer/CLI ordering, `shell=True` absence, release step names) and cannot detect a behavior regression. |
| F15 | P2 | test quality | Tests that pass for the wrong reason: a dead `_append_repair_nudge` binding, a tautological lazy-CLI test, `pytest.raises(Exception)`, and four no-assertion "must not raise" tests. |
| F16 | P2 | duplication (tests) | The same 8-line workspace fixture is copy-pasted in 5 files; the CLI surface is asserted in 2 test files against 2 production tables; acceptance re-asserts unit-level artifact contracts. |
| F17 | P2 | flaky tests | Eight wall-clock assertions (`< 0.1`–`< 2.0` s) and a `time.sleep(1.05)` expiry test; classic shared-runner flakes. |
| F18 | P2 | pytest config | No `[tool.pytest.ini_options]`: the CI marker expression `not ui_integration and not workflow_trial` matches zero in-repo tests, no strict markers, no warnings policy; `oidc`/`browser` tests skip in CI because those extras are not installed. |
| F19 | P2 | static analysis | Bandit skips `integrations/` and globally disables B608, hides 375 low findings, and carries 7 dead `# nosec B108`; ruff selects only 8 rule families and 3 `noqa` comments suppress rules that are not enabled. |
| F20 | P2 | release/evals | `release.yml` runs only the repo smoke suite (no ruff/mypy/ratchet/DevTools) and never checks the wheel entry point or UI/notch version; `evals.yml` floats `promptfoo@latest` and is manual-only. |
| F21 | P2 | stale docs | 16 `tests/*.py` paths named in production docstrings do not exist in this checkout; README says 923 collected tests (actual 1,433) and claims PostgreSQL coverage the repo job does not have. |
| F22 | P2 | dead code | Unreferenced modules (`cli/launcher.py`, `plugins/base.py`), the whole `RevisionCache`/`RevisionRegistry` half of `skills/revisions.py`, and 12 public methods with zero callers. |
| F23 | P2 | duplication (prod) | `complete()` is byte-identical in two providers; `_ensure_embedding_space` is copied between memory store/approval; `_add_intention`/`_add_question` are identical; `DEFAULT_INTERVAL_SECONDS`/`MIN_INTERVAL_SECONDS`, `ARTIFACT_LIMIT`, `EXIT_OK`, `REFRESH_SKEW_SECONDS`, `MAX_STDERR_CHARS`, `DEFAULT_SESSION` are all copied. |
| F24 | P2 | architecture | A single 68-module strongly-connected component spans `core`/`connectors`/`permissions`/`resident`; the ratchet counts only the number of cycles, so membership can grow silently. |
| F25 | P2 | exceptions | 1,047 broad `except Exception` handlers, 129 of them silent `pass`/`continue`; `connectors/oauth.py` alone has 13. |
| F26 | P2 | readability | `orchestrator.delegate` is 672 lines (579 non-blank), `gateway._run_turn` 522, `streaming._stream_session` 487, and four more >300; files reach 2,235 lines. |
| F27 | P2 | test seams | 61 modules bind `db` at import time; tests patch it in 34 places, and the resident acceptance harness must enumerate 9 modules by hand (missing 12 that also bind `db`). |
| F28 | P2 | packaging | Version is duplicated in 3 files with no consistency gate; the 36-skill allowlist is duplicated in the wheel and sdist sections; the sdist omits the installers and Dockerfiles; the generated `instrumentation_seams.py` is imported by nothing and its `--check` is not run. |

**Totals: 1 P0, 9 P1, 18 P2 (28 findings).** No P0 exists in the usual "data
corruption" sense. F1 is P0 for this audit because the repo's own green gate
does not run the behavioral tests for the product's stated definition of done
(`docs/MAKI_AND_HARNESS_DONE.md`).

## 1.1 P0/P1 evidence for the findings previously listed only in the table

**F2 (P1) — untested security boundaries.** `machina/security/fetch.py:211`
`pinned_fetch` (SSRF checks at `:46-79`, streamed caps at `:79-210`) and
`machina/security/oauth_keys.py:81` `get_master_key` have 0% coverage and no
test that imports either module. They are live: `tools/builtins.py:438-442` and
`services.py:710-713` call the fetcher; `connectors/oauth_store.py:227-231`
calls the key source. The `oauth_keys.py:7-9` claim that fake providers are
injected in tests is false. Fix: `tests/test_security_fetch.py` (private IP,
mixed-address DNS, redirect-to-private, header/body caps, slow-drip deadline)
and `tests/test_oauth_keys.py` (env precedence, backend allowlist, plaintext
rejection, keyring timeout, creation race) using fake socket/keyring seams.

**F6 (P1) — the Windows installer is untested.** `install.ps1:1-507` is the
advertised entry point (`README.md:77-80`), but `ci.yml:129-132` only runs
`bash -n` on the two POSIX scripts; no workflow contains `pwsh`/`powershell`.
The only test is the source-text ordering assertion at
`tests/test_browser_setup.py:46-49`; `tests/test_installer_contract.py:34-84`
executes `install.sh` with a fake checkout and has no PowerShell counterpart.
Fix: add a `windows-latest` job that parses the file with
`[System.Management.Automation.Language.Parser]::ParseFile`, runs
`Invoke-ScriptAnalyzer -Severity Error`, and executes a dry-run mode
(`MACHINA_DRY_RUN=1`) against a fake checkout, asserting the same step contract
as the POSIX installer test.

**F7 (P1) — the native notch is never built or tested in CI.**
`notch/test-native.sh:1-9` compiles three Swift sources with three native
checks and runs them; no workflow references it, and `notch/Package.swift:1-15`
only builds the executable. Five `tests/test_notch_*.py` files plus
`tests/test_resident_desktop.py:153` are `skipif(sys.platform != "darwin")`.
The two macOS legs run only 7 Node tests (`ci.yml:285`) and 4 Python files
(`ci.yml:329`). Fix: add a `macos-14` job running `bash notch/test-native.sh`,
`swift build -c release --package-path notch`, and
`pytest tests/test_notch_*.py tests/test_resident_desktop.py -q`.

**F8 (P1) — the learning reviewer has no test.** `machina/skills/learning.py`
(868 lines, 364 stmts, 0%) is wired at `turn_phases.py:349` →
`agent.py:540-543` → `post_turn.py:125-140`. `learning_review_enabled` defaults
false (`config.py:288`), but `learning_review_auto_apply` defaults true with a
5/day cap (`:296-299`), so enabling the flag publishes skills without a human
gate. Tests stub `_schedule_learning_review` (`test_resident_replies.py:171`,
`test_usage_settlement.py:31`, `test_resident_http_e2e.py:128`,
`test_resident_life.py:1177`, `golden/harness.py:592`);
`test_post_turn_memory.py:50-57` checks only task-set plumbing. Fix: fake
registry/provider tests for `review_turn` (trigger gate, duplicate hash, lease
reclaim, daily cap, publish failure compensation, revert/reject); `_validate`
and `LearningPrecisionMetrics` can be tested without a DB.

**F10 (P1) — interaction stats have no writer.** `UserProfile.record_interaction`
(`machina/memory/user_profile.py:139-150`) and `UserProfileStore.record_interaction`
(`:360-415`) are the only writers of `interaction_count`/`topics`/`last_topics`
(`:375`, `:404`) and have zero callers — including the `Kept (R4-106)` comment
at `:138` that claims tests drive them (F11). Readers exist:
`cli/memory.py:254,264-268`, `gateway/features/_common.py:130-136`
(`interactionCount`/`topTopics`), `ui/src/features/settings.ts:43`, default in
`db/schema.sql:419`. The CLI, RPC, and UI therefore always show 0 and no
topics. Fix: call `record_interaction` from post-turn with a bounded topic
(session title or first user message), or delete the fields, readers, and
columns; add a test that a completed turn increments the counter.

---

## 2. What CI actually runs

### 2.1 Gate order and budget

`lint-and-test` (75 min, `ci.yml:37-173`):

| # | Step | Line | Failure meaning |
|---|------|------|-----------------|
| 1 | locked install + `uv lock --check` | 72-89 | dependency drift |
| 2 | `ruff check` | 91-92 | lint |
| 3 | `ruff format --check` | 94-95 | formatting |
| 4 | architecture ratchet | 97-100 | tracked file/method growth |
| 5 | mypy on 13 modules | 102-119 | type errors in the hardened set |
| 6 | bandit (`-ll -s B608`) | 121-127 | medium+ security findings |
| 7 | `bash -n install.sh tools/install-helpers.sh` | 129-132 | shell syntax |
| 8 | `hatchling build` | 134-135 | packaging |
| 9 | wheel/sdist content + isolated import | 137-138 | artifact integrity |
| 10 | SBOM | 140-141 | metadata generation |
| 11 | checkout DevTools at `1e78d3b…` | 143-150 | external suite availability |
| 12 | DevTools `run-tests.sh tests/ -m "not ui_integration and not workflow_trial"` | 152-158 | external suite |
| 13 | repo `pytest tests` + `--cov-fail-under=40` | 160-167 | repo suite |
| 14 | upload `dist/*` | 169-173 | artifact publication (no `if: always()`) |

Other jobs: `ui` (20 min, `ci.yml:175-256`), `keyboard-cross-platform`
(10 min, Windows+macOS, 7 named UI test files), `cross-platform-python` (20 min,
`test_entrypoint`, `test_gateway_branch`, `test_provider_catalog_fast`,
`test_update`), `docker` (20 min, build + `--help` smoke + compose config).

Two structural observations:

- Packaging (steps 8-10) runs **before** either test suite. A red test still
  produces a verified wheel; the job fails only later. That is acceptable for a
  gate but makes "artifact verified" a weaker statement than it reads.
- The repo suite is last. If the DevTools checkout or its suite fails, the repo
  suite never runs and no coverage number is produced. The comment at
  `ci.yml:160-161` says the smoke suite "shares the gateway's in-process state"
  with the external suite; they are separate processes, so that justification
  for the ordering is not accurate (the real reason is that the external suite
  is the authoritative one).

### 2.2 F1 (P0) — the DB-backed suite never runs in CI

`tests/conftest.py:24-33` gates the only PostgreSQL fixture on **two** things:

```python
dsn = os.environ.get("MACHINA_TEST_DATABASE_URL", "")
if not dsn or os.environ.get("MACHINA_HISTORY_SQL_TEST") != "1":
    pytest.skip("requires the disposable local PostgreSQL acceptance harness")
if parts.hostname not in {"localhost", "127.0.0.1", "::1"} or not re.fullmatch(
    r"/machina_desktop_test_[0-9a-f]{32}", parts.path
):
    pytest.fail("PostgreSQL test requires a disposable localhost UUID database")
```

CI sets `MACHINA_TEST_DATABASE_URL=postgresql://…/machina_test`
(`ci.yml:57`, `:194`) and never sets `MACHINA_HISTORY_SQL_TEST`. Therefore:

- every `disposable_postgres` test skips, and
- if someone did set the flag, the DSN name (`machina_test`) would trip the
  `pytest.fail` branch instead of running.

Measured skips (local exact-CI run, `MACHINA_HISTORY_SQL_TEST` unset):

```
232 skipped total
223  requires the disposable local PostgreSQL acceptance harness
  9  platform-specific (Windows / Git Bash / msvcrt)
```

The 223 are concentrated exactly where behavior lives:

| File | Skipped |
|------|---------|
| `tests/test_resident_life.py` | 45 |
| `tests/test_resident_initiative.py` | 16 |
| `tests/test_resident_self.py` | 15 |
| `tests/test_resident.py` | 13 |
| `tests/test_resident_acceptance.py` | 13 |
| `tests/test_resident_delegation_authority.py` | 13 |
| `tests/test_maki_harness_handoff.py` | 13 |
| `tests/test_web_form.py` | 11 |
| `tests/test_archive_ordering.py` | 10 |
| `tests/test_resident_presence.py` | 9 |
| `tests/test_resident_commitment_progress.py` | 8 |
| `tests/test_resident_desktop.py` | 8 |
| `tests/test_maki_worker_coordination.py` | 6 |
| `tests/test_remote_mobile.py` | 6 |
| `tests/test_connector_action_receipts.py` | 4 |
| `tests/test_resident_replies.py` | 4 |
| … | … |

Resident alone: 16 files / 186 test functions, ~162 skipped (81%). The
`tests/test_resident_acceptance.py` file — the deterministic proof described in
`docs/MAKI_ACCEPTANCE_HARNESS.md:1-33` — contributes 13 skips; its remaining
tests are non-DB helpers. The documented harness requires a human to create
`machina_desktop_test_<hex>` and export `MACHINA_HISTORY_SQL_TEST=1`
(`docs/MAKI_ACCEPTANCE_HARNESS.md:28-33`).

Why this is P0 and not "known manual acceptance": `AGENTS.md` points at
`docs/MAKI_AND_HARNESS_DONE.md` as the definition of done, and that document's
completion check is an unattended run. The only automated approximation of it
skips in CI. The green check therefore proves unit-level resident logic, not
the acceptance target. It also means the Postgres service in this job is paid
for but unused by the repo suite (the DevTools suite may use it; that job runs
a different `tests/` directory — see 2.3).

**Fix (concrete):** add a dedicated `db-tests` job (or a step after the smoke
run) that:
1. creates a disposable DB with a UUID name:
   `CREATE DATABASE machina_desktop_test_$(openssl rand -hex 16)`;
2. exports `MACHINA_TEST_DATABASE_URL` pointing at it and
   `MACHINA_HISTORY_SQL_TEST=1`;
3. runs a registered `-m db` subset (add the marker in `conftest.py`) with
   `--timeout=300`;
4. drops the DB in `always()`.

Keep the name/host guard; do not relax it. Also rename
`MACHINA_HISTORY_SQL_TEST` to something like `MACHINA_DISPOSABLE_DB=1`, since
it gates ten subsystems, not just history.

### 2.3 The external suite is a different `tests/` directory

`ci.yml:143-158` checks out `kiazh/Machina-DevTools` into `.ci-devtools`,
runs `bootstrap-links.sh "$MACHINA_REPO"`, then
`bash .ci-devtools/run-tests.sh tests/ …`. Per
`internal/docs/verification/WORKSPACE_TESTING.md:34-46` and
`LANE_T_tests_migration.md:75-93`, `run-tests.sh` is a thin wrapper that runs
`pytest "$@"` **from the DevTools root**. `tests/` is therefore DevTools' own
suite, not this repo's. The symlink list in `LANE_T_tests_migration.md:76`
covers `machina skills research docs ui tools scripts docker-compose.yml
install.sh .env.example` — not `tests/`.

Consequences:

- The repo's 200 tracked test files run exactly once in CI (step 13), and that
  run is the one with 223 DB skips.
- The DevTools suite is pinned to `1e78d3b3c14f164805703491590383b76dfcfec9`
  with no version comment and no automated bump (Dependabot only updates
  `github-actions`, `pip`, `npm`, `docker`; `.github/dependabot.yml:1-28`).
  The "authoritative" suite can therefore rot silently.
- The `-m "not ui_integration and not workflow_trial"` quarantine is meaningful
  only in DevTools; in this repo those markers are undefined and no test uses
  them (see F18).
- The repo's `test_session_history.py`, `test_archive_ordering.py`,
  `test_resident_*` DB tests may be stale duplicates of DevTools tests, or may
  be the only copies. From this checkout it is impossible to tell, which is
  itself a testability defect.

**Fix:** record the DevTools SHA's tag/date in `ci.yml`, add it to Dependabot's
watch list (or a monthly bump issue), and add a repo-side `tests/README.md`
that states which suite is authoritative for which subsystem. If the in-repo
DB tests are the only copies, run them (F1); if DevTools owns them, delete the
in-repo copies rather than leaving them perma-skipped.

### 2.4 F18 (P2) — no pytest configuration

There is no `[tool.pytest.ini_options]` anywhere (`pyproject.toml` ends at
`[tool.ruff.lint.isort]`, line 331-334); the only pytest configuration is
`tests/conftest.py:14-20` (`--update-golden`). Effects:

- `ui_integration` / `workflow_trial` are referenced only at `ci.yml:158` and
  in no test or config, so `-m` filtering in this repo selects everything.
- No `--strict-markers`; a typo in `@pytest.mark.asyncio` or a new marker is
  silent.
- No `filterwarnings` policy; the suite emits 2 Typer/Click deprecations and
  would not notice a new `DeprecationWarning` from production code.
- `pytest-asyncio` runs in strict mode by default, which is fine only because
  all async tests carry `@pytest.mark.asyncio` (532 occurrences).
- CI installs `--extra dev --extra connectors` only (`ci.yml:80`), so
  `test_auth_oidc.py:71,108` and `test_browser_verify.py:26` skip their real
  assertions in CI even though the tests exist.

**Fix:** add

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
markers = ["ui_integration: needs a live gateway", "workflow_trial: LangGraph trial", "db: disposable PostgreSQL"]
filterwarnings = ["error::DeprecationWarning:machina.*"]
```

and add a second CI lane with `--extra oidc --extra browser` (nightly or on
`pyproject.toml` changes).

---

## 3. Coverage inventory by subsystem

Measured with the exact CI test command plus coverage
(`COVERAGE_FILE=/tmp/audit.coverage pytest tests -q -p no:cacheprovider --cov=machina`):
**74,928 statements, 42,096 missed, 44%**. The 40% gate passes with 4 points of
margin. No branch coverage, no per-package floor.

| Area | Stmts | Cover | Test files importing it | Notable untested |
|------|------:|------:|------------------------:|------------------|
| `core/` | 21,917 | 55.2% | 108 | `context.py` 17%, `reducers.py` 17%, `artifacts.py` 16%, `firecrawl_lifecycle.py` 0% (314), `job_scripts.py` 0% (225), `nowplaying*.py` 0% (469) |
| `gateway/` | 5,950 | 46.3% | 47 | `features/skills.py` 13% (409), `features/secrets.py` 15%, `features/jobs.py` 14%, `features/memory.py` 18%, `features/sessions.py` 19%, `features/connector_oauth.py` 11% |
| `api/` | 1,947 | 47.8% | 15 | `routes/mobile.py` 23% (307), `routes/approvals.py` 22%, `routes/jobs.py` 28%, `routes/documents.py` 29%, `routes/memory.py` 29% |
| `connectors/` | 4,679 | 23.4% | 7 | `oauth.py` 7% (897), `oauth_network.py` 8% (586), `mcp_client.py` 9% (633), `oauth_callback.py` 11%, `oauth_store.py` 14% |
| `workspace/` | 5,433 | 43.2% | 11 | `lsp.py` 19% (1,034), `service.py` 19% (981), `quickopen.py` 17%, `intelligence.py` 21%, `files.py` 20% |
| `resident/` | 3,576 | 37.2% | 25 | `life.py` 25% (585), `store.py` 33%, `daemon.py` 34%, `review.py` 0%, `batches.py` 18% |
| `skills/` | 4,689 | 51.5% | 4 | `learning.py` 0% (364), `registry.py` 36%, `planned_steps.py` 39%, `repo_install.py` 30% |
| `memory/` | 3,101 | 35.9% | 8 | `store.py` 20%, `consolidator.py` 21%, `retriever.py` 21%, `user_profile.py` 0% (162), `shared_bus.py` 0%, `forgetting.py` 0% |
| `rag/` | 1,905 | 24.4% | 1 | `chunker.py` 10% (282), `pipeline.py` 17%, `embedder.py` 19% |
| `security/` | 2,258 | 35.9% | 7 | `fetch.py` 0% (225), `oauth_keys.py` 0% (118), `chatgpt_auth.py` 24%, `copilot_auth.py` 22%, `grok_auth.py` 25%, `env_file.py` 26% |
| `cli/` | 3,767 | 29.3% | 17 | `chat.py` 17%, `skills.py` 9%, `sessions.py` 12%, `memory.py` 11%, `maintenance.py` 21% |
| `tools/` | 4,746 | 42.0% | 33 | `terminal.py` 36%, `resident.py` 16%, `repo.py` 15%, `harness.py` 16%, `artifacts.py` 21% |
| `permissions/` | 1,753 | 46.8% | 31 | `policy.py` 42%, `store.py` 31% |
| `db/` | 527 | 45.4% | 31 | `connection.py` 43% |
| `research/` | 1,548 | **0%** | **0** | all six tools |
| `soulspec/` | 788 | 22.0% | 1 | `adapters.py` 11%, `lifecycle.py` 0% |
| `observability/` | 1,178 | 56.1% | 2 | `traces.py` etc. |
| `repomap/` | 198 | 19.7% | 0 | |
| `mcp_server/` | 422 | 27.3% | 1 | |
| `controller/` | 304 | 64.5% | 0 | exercised only through gateway |

31 files sit at exactly 0% (3,923 statements). The largest zero-coverage files:
`research/locomo.py` 456, `core/nowplaying.py` 386, `research/head_to_head.py`
380, `skills/learning.py` 364, `core/firecrawl_lifecycle.py` 314,
`research/benchmark.py` 266, `security/fetch.py` 225, `core/job_scripts.py` 225.

The pattern is consistent: **the newer the feature, the lower the coverage**.
The turn loop and core models are well covered (55-80%); the subsystems added
later (connectors/OAuth, workspace/LSP, resident life, skills learning, RAG)
are 7-40%; research tools are 0%. The CI floor (40%) is satisfied by the
well-covered core and hides all of this.

**Fix:** add `fail_under` per top-level package (e.g. `connectors >= 55`,
`security >= 70`, `resident >= 55`, `skills >= 60`) via a `coverage report
--fail-under` per path, and add the zero-coverage security modules to the
critical list immediately (F2).

---

## 4. Tests that do not test behavior

### 4.1 F14 (P2) — source-text assertions

These read the repository's own source/scripts and assert substrings or
ordering. They detect deletions but not regressions in behavior.

| Test | Line | What it asserts |
|------|------|-----------------|
| `tests/test_installer_contract.py::test_installer_fails_when_schema_is_not_ready` | 14-22 | splits `install.sh` on a marker and asserts `exit 1`/`NOT created` inside the block |
| `tests/test_installer_contract.py::test_release_workflow_checks_the_tag_and_runs_tests` | 87-91 | asserts two **step names** exist in `release.yml`; a broken command inside those steps still passes |
| `tests/test_browser_setup.py::test_full_installers_check_browser_before_installing_ui_dependencies` | 38-49 | string-index ordering of `-m machina.browser_setup`, `pip install -e`, and a UI step in both installers |
| `tests/test_opencli.py::test_no_shell_interpretation` | 113-129 | after a behavioral argv assertion, also asserts `create_subprocess_exec` is in the module and `shell=True` is not |
| `tests/test_ci_workflow.py` | 12-17 | CI references existing UI test files (meta-guard; keep, but extend it — see below) |

`test_notch_*` tests that compile the real Swift source are **not** in this
group; they execute the shipped code.

**Fix:** convert the installer checks into executions (the same file already has
a working fake-checkout runner at `tests/test_installer_contract.py:56-84`; use
it for the failure branch), and make the release check assert the effect (build
the sdist/wheel with a scrambled version and expect the release check to fail)
rather than the step label. `test_ci_workflow.py` should also assert that every
`pytest` invocation in `ci.yml` passes a timeout and that the DB gate is
enabled, so it catches F1/F9 regressions.

### 4.2 F15 (P2) — tests that pass for the wrong reason

1. **`tests/test_repair_gate.py:146-160`** binds the *dead* wrapper
   `BaseReActAgent._append_repair_nudge` (`machina/core/agent.py:399-410`) onto a
   `SimpleNamespace`. The production path calls
   `TurnPhases.append_repair_nudge` (`machina/core/turn_phases.py:115,144`);
   the bound method is never invoked, so the `MethodType` block at lines 154-156
   is inert. The test's real coverage comes from `agent._append_assistant_content`
   and `module.TurnPhases.append_repair_nudge`. The wrapper itself has no
   caller in this checkout. The sibling core/tool audit (F25) reached the same
   conclusion; it is repeated here because it is a test-quality defect and a dead
   production method in one place.
   **Fix:** delete `BaseReActAgent._append_repair_nudge`; patch
   `TurnPhases.append_repair_nudge` in the test and assert it was awaited.
2. **`tests/test_cli_lazy.py:56-57`** —
   `assert lazy_app.list_commands(None) == list(_SPECS)`. `LazyGroup.list_commands`
   is implemented as `list(self._specs)` and `_specs` is set to `dict(_SPECS)` at
   `machina/cli/lazy.py:169`; the assertion cannot fail. See F4 for the real
   parity gap.
3. **`tests/test_harness_jobs.py:231`** — `with pytest.raises(Exception)` around
   `meta_harness.harness_job("status", "missing")`: an `AttributeError` or typo
   passes the test. **Fix:** assert the concrete error type/code.
4. **No-assertion tests** (7): `test_cli_output_markers.py:47`,
   `test_gateway_local_only.py:18`, `test_memory_forgetting.py:35`,
   `test_agent_decomposition.py:9`, `test_resident_token.py:128`,
   `test_tool_argument_limits.py:16,29`. Most are "must not raise" contracts,
   which is legitimate, but `test_agent_decomposition.py:9` only calls a method
   and would pass if the method became a no-op. **Fix:** assert the return value
   or the side effect.

### 4.3 F16 (P2) — duplicated test contracts

- **Workspace fixture, 5 exact copies** (AST-identical):
  `tests/test_review_model.py:15`, `tests/test_review_model_gateway.py:13`,
  `tests/test_changes_reviews.py:14`, `tests/test_changes_hardening.py:17`,
  `tests/test_snapshots.py:13` (the last names it `_snapshot_workspace`). Each
  sets `MACHINA_HOME`, `MACHINA_WORKSPACE_ROOT`, `MACHINA_SNAPSHOTS_ENABLED`.
  **Fix:** `tests/support/workspace.py` fixture.
- **Small helpers, exact copies:** `run_stream` (`test_turn_lifecycle.py:32`,
  `test_turn_transports.py:28`), `_call` (`test_tool_batch_phases.py:66`,
  `test_tool_batch_adversarial.py:41`), `complete`
  (`test_resident_self.py:49`, `test_resident_life.py:113`), `event_payload`
  (`test_resident_initiative.py:559`, `test_gateway_opencode_go.py:19`).
- **CLI surface asserted twice:** `tests/test_cli_command_set.py:24-75`
  hardcodes the ordered command tuple; `tests/test_cli_parity.py:11-33`
  parameterizes 16 help invocations. Both are correct today but duplicate the
  same contract and neither compares against the **lazy** table users actually
  run (F4).
- **Acceptance vs unit overlap:** `tests/test_resident_acceptance.py:325-327`
  re-asserts artifact text/status already covered by
  `tests/test_resident_life.py:285-287`. The acceptance file's value is the
  multi-day/restart scenario, not the artifact assertion; keep it, but do not
  treat it as additional coverage of the same contract.

---

## 5. Flaky, slow, and hang-prone tests

### 5.1 F5 (P1) — `test_opencli` timeout race

`tests/test_opencli.py:133-146`:

```python
await opencli("browser", "state", session="research", timeout=1)
pid = int(fake_opencli["pid"].read_text(encoding="utf-8"))
```

The fake CLI is a Python script (`test_opencli.py:16-46`) that writes its pid
and then sleeps 30 s. Under load, Python startup + interpreter import exceeds
the 1 s deadline, the process is killed before the write, and `read_text` raises
`FileNotFoundError: …/pid`. Observed: **8/8 consecutive failures** while the
full suite ran concurrently; **passes** when idle and in every full-suite run
(1,201 passed). This is a deterministic race, not random noise.

**Fix:** make the child signal readiness before the deadline is armed — e.g.
spawn the fake directly, wait up to 5 s for the pid file, then call `opencli`
with `timeout=1`; or set `timeout=5` and have the fake `sleep(30)`. Assert
termination by `os.kill(pid, 0)` with a bounded poll (already there) rather
than by reading a file the child may not have written.

### 5.2 F17 (P2) — wall-clock assertions

| Test | Line | Bound |
|------|------|-------|
| `test_interop_fast.py::test_cached_snapshot_returns_fast` | 51 | `elapsed_ms < 250` |
| `test_interop_fast.py::test_detect_platform_runs_independent_probes_together` | 124 | `elapsed < 0.30` for two 0.12 s probes |
| `test_harness_communications.py` (contended sqlite write) | 409 | `< 0.3` |
| `test_kiro_gateway.py::test_status_is_fast…` | 369 | `< 0.5` |
| `test_kiro_provider.py::test_preflight_fails_fast` | 211 | `< 0.5` |
| `test_kiro_provider.py` (second preflight) | 349 | `< 0.5` |
| `test_orchestration_plan.py` (parallel start spread) | 401 | `max(starts)-min(starts) < 0.1` |
| `test_delegate_status.py` | 134 | `< 2.0` |

Plus `tests/test_opencode_go.py:245` `time.sleep(1.05)` to cross an expiry
boundary, which adds a full second and depends on wall-clock resolution.

These are legitimate performance contracts but belong in a benchmark lane, not
the correctness gate; on a shared runner a scheduler hiccup fails them.

**Fix:** move them behind `-m perf` (deselected by default), or assert the
structural property (both probes started before either finished via an event)
instead of elapsed time.

### 5.3 F9 (P1) — unbounded waits

- **74 bare `.wait()` calls** with no deadline; worst:
  `tests/test_gateway_operations.py` 25,
  `tests/test_workspace_git_review.py` 10,
  `tests/test_turn_lifecycle.py` 6,
  `tests/test_resident.py` 5,
  `tests/test_delegate_status.py` 3.
  A representative hang: `tests/test_agent_loop_parity.py:179`
  `await streaming.wait()` — if `run_stream` stops emitting the first chunk,
  the test blocks forever.
- **17 `subprocess.run(...)` without `timeout=`**, including `swiftc` (7 notch
  files), `git init/add` (`test_skill_install_durability.py:62-63`), and
  `_run_python` (`test_cli_lazy.py:14`).
- CI has **no per-test timeout**: `pytest-timeout` is not in
  `pyproject.toml:58-66`, is not in `uv.lock`, and `ci.yml:166` passes no
  `--timeout`. A hung test consumes the 75-minute job budget. (The local venv
  has `pytest-timeout` installed, which is why the audit could bound its own
  runs; CI cannot.)
- The full suite is 71-106 s locally; the slowest single test is 8.4 s
  (`test_browser_verify.py::test_real_browser_keeps_redirects…`, a real
  browser). So the 75-minute budget is ~40× headroom for a hang, not a bound.

**Fix:** add `pytest-timeout>=2.3` to dev deps, run `--timeout=120
--timeout-method=thread` in CI, and wrap the fixture-signaled waits in
`asyncio.timeout(...)` (the pattern already exists at
`tests/test_gateway_operations.py:49-51`).

### 5.4 Order dependence

I ran the suite in reverse file order
(`ls tests/test_*.py | sort -r | xargs pytest -q -p no:cacheprovider`):
**1,201 passed, 232 skipped**, identical to the normal order. No order
dependence was observed at file granularity. The process-wide caches that could
cause it are reset by autouse fixtures in the files that need them
(`test_interop_fast.py:14`, `test_harness_jobs.py:16`,
`test_kiro_gateway.py:43`, `test_meta_harness.py:20`, …). This is one of the
healthier parts of the suite. The risk that remains is the `db` monkeypatch
sprawl (F27): a missed module binding would make a test silently use the real
database rather than fail, and that would not show up as order dependence.

---

## 6. Dead code

Reference counts below are `.name` / textual references across
`machina/`, `tests/`, `tools/`, and `ui/src/` in this checkout. Dynamic
dispatch was checked separately; items known to be called via `getattr` are
excluded.

### 6.1 F22 (P2) — unreferenced modules and classes

| Symbol | Location | Evidence |
|--------|----------|----------|
| `machina.cli.launcher` | `machina/cli/launcher.py:1-12` | 12-line compat shim; no importer anywhere (`grep "cli.launcher"` finds only its own docstring and old proof docs). `machina.entrypoint` imports `machina.cli.lazy`; the eager root imports `_app`. |
| `machina.plugins.base` | `machina/plugins/base.py:1-12` | module is a docstring only; `machina/plugins/__init__.py` exports loader/registry only; no importer. |
| `RevisionCache` | `machina/skills/revisions.py:287-351` | 65-line class; never constructed (`grep "RevisionCache("` = 0). Exported in `__all__` (`:88`). |
| `RevisionRegistry` + identity helpers | `machina/skills/revisions.py:187-237` and `content_set_revision` (`:129`), `telemetry_revision` (`:151`), `task_state_revision` (`:164`) | only reachable from `SkillRegistry.revisions` (`registry.py:1084-1101`), which itself has zero callers. `GenerationCounter`/`guarded_publish` remain live for `sections.py:58`. |
| `machina.observability.instrumentation_seams` | generated file, 1-… | imported by nothing except its generator; `--check` is not run in CI or by a test. Currently current, but unguarded. |
| `tools/e2e_gate.py` | 3,007 lines | no reference in `ci.yml`, `tools/`, `tests/`, or product code; only appears in session logs and `internal/` proof docs. |

### 6.2 F22 (P2) — public methods with zero callers

These are not `__dunder__`, not route handlers, not registry/tool functions, and
not `getattr`-dispatched:

| Method | Location | Lines | Consequence |
|--------|----------|------:|-------------|
| `RAGPipeline.index_session_context` | `machina/rag/pipeline.py:926-1038` | 113 | A whole backfill feature with no CLI/RPC entry point. |
| `SkillRegistry.update_skill` | `machina/skills/registry.py:1490-1550` | 61 | Live path is `services.learn_skill`. |
| `PersonaMemoryStore.update_persona` | `machina/memory/persona.py:317-374` | 58 | |
| `UserProfileStore.record_interaction` / `UserProfile.record_interaction` | `machina/memory/user_profile.py:360-415`, `:139-150` | 56+12 | F10: the only writers of interaction stats. |
| `MemoryStore.get_weak_memories` | `machina/memory/store.py:623-666` | 44 | Consolidator uses `evict_weak_memories` instead. |
| `ContextManager.delete_chunks` | `machina/core/context.py:1389-1428` | 40 | |
| `MemoryRetriever.retrieve_by_embedding` | `machina/memory/retriever.py:459-495` | 37 | Oddly listed as an instrumented seam in `instrumentation_seams.py`. |
| `PersonaMemoryStore.search_persona` | `machina/memory/persona.py:238-274` | 37 | |
| `IdentityGate.contain_drift` | `machina/memory/identity.py:421-453` | 33 | |
| `LearningReviewer.precision` | `machina/skills/learning.py:630-657` | 28 | `auto_apply_health` is the live diagnostic. |
| `ImportanceScorer.score_with_breakdown` | `machina/memory/scorer.py:63-90` | 28 | |
| `SkillRegistry.match_triggers` | `machina/skills/registry.py:1109-1130` | 22 | Duplicate of `skills/search.py:539` (F23). |
| `BaseReActAgent._append_repair_nudge` | `machina/core/agent.py:399-410` | 12 | Dead wrapper; see 4.2. |
| `RAGPipeline.get_rag_context` (older duplicate) | `machina/core/context_prep.py:300-309` | 10 | |

Private functions with zero references:

- `machina/services.py:757 _safe_config_bool` (11 lines)
- `machina/core/turns.py:113 _local_reset_for_tests` (9 lines; docstring says
  "test isolation only" but no test calls it)
- `machina/skills/repo_install.py:728 _staging_key` (6 lines)

Dead constants/globals:

- `machina/core/agent.py:137-138` `_GrowthListener` / `_growth_listeners` —
  byte-identical duplicates of `core/agent_support.py:41-42`; the agent copies
  are never appended to. `agent.py:150` `MAX_PENDING_LEARNING_REVIEWS = 16`
  duplicates `core/post_turn.py:30`; the post-turn copy is the one used.
- `machina/core/provider/__init__.py:29` re-exports `caches._cache_clear` with
  "documented test-only seam (tests/conftest.py)"; `tests/conftest.py` has no
  such reference and `_cache_clear` (`caches.py:95`) has no caller.
- `machina/resident/initiative.py:79-80` `ARTIFACT_LIMIT` / `ARTIFACT_FORMATS`
  duplicate `resident/life.py:26-27`.

### 6.3 F11 (P2) — the false `Kept (R4-106)` claims

19 comments say a symbol is retained because tests drive it. Two are true
(`tools/base.py:365 get_tool` used at `tests/test_tools_lazy_loading.py:44`;
`memory/redaction.py:50 was_redacted` used in production). **17 have zero
callers** in this checkout:

`research/workflow_trial.py:103 effect_count` · `connectors/mcp_client.py:799
read_stderr` · `core/metrics.py:223 get_counter` · `core/metrics.py:229
get_error_count` · `core/session.py:201 update_state` · `memory/redaction.py:428
redact_dict` · `memory/redaction.py:498 has_secrets` · `memory/store.py:497
update_importance` · `memory/store.py:549 delete_by_session` ·
`memory/persona.py:376 delete_persona` · `memory/forgetting.py:58 should_forget`
· `memory/forgetting.py:73 get_half_life` · `memory/identity.py:420
contain_drift` · `memory/user_profile.py:138,359 record_interaction` ·
`memory/scorer.py:62 score_with_breakdown` · `db/connection.py:519
initialize_growth_schema`.

If DevTools drives some of these, the comment should name that suite; otherwise
they are dead and the comments are misleading. The `R4-106` label implies a
review decision, but 17/19 are unverified assertions.

**Fix:** delete the dead ones or move the justification to a real test in this
repo; add `tools/dead_code_report.py --include-public` as a non-blocking PR
annotation so new dead public API is visible.

---

## 7. Duplication

### 7.1 F23 (P2) — duplicate implementations

| Duplicate | Locations | Evidence |
|-----------|-----------|----------|
| `complete()` | `machina/core/provider/copilot.py:312-343`, `chatgpt.py:619-650` | 33-line bodies are AST-identical after name normalization; only the error string (`"copilot stream…"` vs `"chatgpt stream…"`) differs. |
| Migration gate | `machina/memory/store.py:73-101`, `machina/memory/approval.py:134-161` | 27-line bodies are near-identical; the approval docstring says "Mirrors `MemoryStore._ensure_embedding_space`". |
| Open-item append | `machina/resident/self_model.py:574-599`, `:616-640` | `_add_intention` and `_add_question` are identical except the trim limit (`MAX_INTENTIONS` vs `MAX_QUESTIONS`). |
| Trigger matching | `machina/skills/registry.py:1109-1130` vs `machina/skills/search.py:517-542` | Both implement whole-token matching with the `c++` example; the registry one compiles a regex per trigger (the search one was rewritten to avoid that for speed) and has no caller. |
| Provider logout CLI | `machina/cli/auth.py:329-355`, `:754-778` | Same 25-line pattern for ChatGPT and Copilot. |
| `_run_bounded` name only | `machina/tools/terminal.py:219`, `machina/core/firecrawl_lifecycle.py:457` | Different contracts; not a true duplicate. Listed to close the name-collision question. |

### 7.2 F23 (P2) — copied constants

| Constant | Copies |
|----------|--------|
| `DEFAULT_INTERVAL_SECONDS = 300`, `MIN_INTERVAL_SECONDS = 5` | `resident/presence.py:26-27`, `resident/daemon.py:29-30`; both clamp to a literal `3_600` independently (`presence.py:104`, `daemon.py:42,48`) |
| `ARTIFACT_LIMIT = 4_096`, `ARTIFACT_FORMATS` | `resident/life.py:26-27`, `resident/initiative.py:79-80` |
| `MAX_PENDING_LEARNING_REVIEWS = 16` | `core/agent.py:150`, `core/post_turn.py:30` |
| `EXIT_OK = 0` | `cli/auth.py:51`, `cli/common.py:25`, `cli/interop.py:38`, `cli/providers.py:51` |
| `REFRESH_SKEW_SECONDS = 120` | `security/chatgpt_auth.py:62`, `security/grok_auth.py:50`, `security/opencode_go_auth.py:41` |
| `MAX_STDERR_CHARS = 8_000` | `mcp_server/__init__.py:94`, `interop.py:123`, `core/harness_jobs.py:29` |
| `DEFAULT_SESSION = "machina"` | `host.py:47`, `host_setup.py:59` |
| `MAX_OUTPUT_CHARS = 64_000` | `tools/terminal.py:31`, `mcp_server/__init__.py:91`, `core/shell_jobs.py:20` (`MAX_TAIL`) |

None of these have a test that asserts the copies stay equal, so they will drift
one edit at a time. The presence/daemon pair is the most dangerous because the
missed-interval arithmetic on restart depends on both agreeing.

### 7.3 F4 (P1) — duplicated CLI surface

- Production entry point: `machina/entrypoint.py:73-75` → `machina/cli/lazy.py`
  → `_SPECS` (line 28-104, 62 commands/groups + help text + module/attribute).
- Eager root: `machina/cli/_app.py:174-190` (groups) and `:211-…` (commands),
  used by `machina.cli.app` and every `tests/test_cli_*.py`.
- Test copy: `tests/test_cli_command_set.py:24-75` (`COMMANDS`, `GROUPS`).

I compared the two production tables programmatically: currently 62 = 47 + 15,
no difference. But the only parity test is the tautology at
`tests/test_cli_lazy.py:56-57`; `test_cli_command_set.py` checks `_app` against
its own hardcoded tuple. A command added to `_app.py` but not `_SPECS` ships a
`machina <cmd>` that the console entry point cannot run, and the suite would
still pass. That is one edit away.

**Fix:** make `_SPECS` the single source; derive the eager root's
`registered_commands`/`registered_groups` from it (or assert equality in
`test_cli_lazy.py` against `_app`), and drop the tuple from
`test_cli_command_set.py` in favor of `set(_SPECS)`.

---

## 8. Code quality

### 8.1 F26 (P2) — oversized files and functions

Largest files (`tools/architecture_report.py --json`): `gateway/server.py` 2,235,
`interop.py` 2,175, `workspace/service.py` 2,108, `ui/src/app.ts` 2,019,
`skills/registry.py` 1,929, `host_setup.py` 1,921, `core/context.py` 1,887,
`workspace/lsp.py` 1,692, `connectors/oauth.py` 1,620,
`resident/self_model.py` 1,575, `resident/life.py` 1,375.

Longest functions with real body mass (not docstrings):

| Function | Lines | Non-blank | Control nodes |
|----------|------:|----------:|--------------:|
| `core/orchestrator.py:291 delegate` | 672 | 579 | 92 |
| `gateway/server.py:1617 _run_turn` | 522 | 375 | 53 |
| `api/routes/streaming.py:43 _stream_session` | 487 | 345 | 39 |
| `interop.py:1804 run_task` | 372 | 346 | 67 |
| `cli/chat.py:112 chat` | 364 | 267 | 46 |
| `cli/chat.py:155 _chat` | 312 | 225 | 43 |
| `tools/terminal.py:401 terminal` | 304 | 239 | 41 |
| `skills/planned_steps.py:487 plan_disclosure` | 305 | 290 | 32 |
| `cli/maintenance.py:407 setup` | 269 | 234 | 40 |
| `connectors/oauth.py:418 _run_operation` | 320 | 301 | 40 |

None of these are in `TRACKED` except `tool_batch.py`; `orchestrator.py` is not
tracked at all and has the single largest method in the repo. `cli/chat.py`
contains two >300-line functions that overlap in purpose (`chat` calls `_chat`),
a mixed abstraction (arg parsing + REPL + streaming render + DB).

**Fix:** split `delegate` by phase (plan, route, dispatch, collect, verify);
extract `_run_turn`/`_stream_session` shared approval/usage translation (7.1);
add `orchestrator.py`, `gateway/server.py`, `api/routes/streaming.py` to the
ratchet only after the split, never before.

### 8.2 F24 (P2) — import cycles

`architecture_report --json` reports 10 cycles, dominated by one 68-module SCC:
`connectors.{execution,management,manager,mcp_client,oauth,service}` +
`core.{agent,agent_factory,orchestrator,prompt,react_*,session,tool_*,turn_*}`
+ `permissions.*` + `resident.{life,runtime,store}` + `services` +
`tools.{agents,builtins,file,rag,web_form}` + `workspace.snapshots`.

`machina/db/lazy.py:1-8` documents the root cause: `machina.db.connection`'s
top-level `config` import runs `machina.core.__init__ → config.load →
machina.memory → …`, so any module on that stack that needs `db` closes the
cycle. `LazyDb` was introduced for `context.py`, `retention.py`,
`semantic_cache.py`, `shadow.py`, but 61 modules still import `db` directly
(F27). The ratchet stores only `cycle_count`; it cannot see the SCC grow from
68 to 200 modules.

**Fix:** move the `Config` singleton out of `machina.core.__init__`'s import
path (or make `core/__init__.py` a pure namespace with `__getattr__` for all
public names, as it already does for `config`), convert the remaining
`from machina.db.connection import db` to `LazyDb`/dependency injection, and
ratchet SCC membership (sorted module list) rather than count.

### 8.3 F25 (P2) — broad exceptions

1047 `except Exception` handlers in `machina/` (447 files). 129 are silent
`pass`/`continue`. The worst concentrations are `services.py` 38,
`connectors/oauth.py` 37, `gateway/server.py` 28, `observability/*` 41,
`core/scheduler.py` 20, `core/runtime.py` 19, `core/orchestrator.py` 18.

Most are deliberate boundary handlers that call `record_failure`; those are
fine. The problematic subset is silent:

- `machina/api/routes/mobile.py:288-291` — a failed profile lookup in
  `mobile_history` is swallowed, so the mobile client silently loses the
  resident id binding.
- `machina/connectors/oauth.py:844-845` — a credential-identity failure during
  auth status silently falls through to the index scan, turning a keyring error
  into "no identity" (13 silent handlers in this file).
- `machina/entrypoint.py:64-67` — project-config failure is advisory by design;
  acceptable, but invisible without `MACHINA_DEBUG`.

**Fix:** add a lint rule (ruff `BLE001`/`S110` or a small AST check) that
requires a `record_failure` or comment on `except Exception: pass`; convert the
two request-path cases to logged failures with a typed fallback.

### 8.4 F27 (P2) — `db` binding sprawl and monkeypatch fragility

61 modules do `from machina.db.connection import db` at import time; 34 test
sites monkeypatch the binding, across 8 module paths. The resident acceptance
harness must enumerate modules by hand:

```python
# tests/test_resident_acceptance.py:91-105
for module_name in (
    "machina.db.connection", "machina.core.usage", "machina.core.session",
    "machina.resident.life", "machina.resident.store",
    "machina.resident.self_model", "machina.resident.initiative",
    "machina.resident.reflection", "machina.resident.rsi",
):
    module = importlib.import_module(module_name)
    monkeypatch.setattr(module, "db", database)
```

`machina/resident/batches.py:16`, `presence.py:22`, `project_guidance.py:102`,
`project_handoffs.py:31`, `review.py:13`, `runtime.py:119`, `daemon.py:154`,
`desktop.py:188` also bind `db` and are not in that list. Today the harness does
not exercise them, but a new call from `life.cycle` into `batches` would make
the acceptance test write to whatever `db` is bound in that module — the real
database if the fixture skipped. The failure mode is silent.

**Fix:** standardize on `LazyDb` (or a `Database` parameter) for all modules
that tests need to substitute; delete the import-time `db` alias. Then a single
`monkeypatch.setattr("machina.db.connection.db", …)` is sufficient.

### 8.5 F21 (P2) — stale docstrings and test references

16 of the 18 `tests/*.py` paths named in production docstrings do not exist in
this checkout:

| Docstring | Missing test |
|-----------|--------------|
| `machina/api/routes/__init__.py:22` | `tests/test_api_route_table.py` (the 16 legacy `/sessions` aliases are unguarded) |
| `machina/core/checkpoint.py:11` | `tests/test_compaction_checkpoint.py` |
| `machina/skills/ports.py:21`, `skills/metadata.py:61`, `skills/registry.py:71,1096`, `core/session_mode.py:32` | `tests/test_architecture_pairs.py` |
| `machina/research/benchmark.py:5,7,63` | `tests/test_replay_harness.py`, `tests/test_retrieval_eval.py`, `tests/test_architecture_layers.py`, `tests/test_s5_prefix_probe.py` |
| `machina/core/prompt.py:…` | `tests/test_review_round2_fixes.py`, `tests/test_v2_triage_hints.py` |
| `machina/controller/wiring.py:46` | `tests/test_comprehensive.py` |
| `machina/core/provider/_log.py` | `tests/test_e1_prompt_cache.py`, `tests/test_fm2_provider.py` |
| `machina/skills/metadata.py:10`, `skills/events.py:20` | `tests/test_skills_metadata.py`, `tests/test_skills_events.py` |
| `machina/memory/redaction.py:308` | usage-example `assert` inside a docstring (not code; fine) |

Also stale/false:
- `machina/cli/launcher.py:5` — "Existing imports … keep working" but no imports
  exist.
- `machina/security/oauth_keys.py:7-9` — "Fake providers are injected in tests;
  no live keyring access happens in automated verification" but no test mentions
  the module.
- `machina/core/provider/__init__.py:29` — "documented test-only seam
  (tests/conftest.py)"; conftest has no such reference.
- `machina/api/app.py:64-66` — "re-exported (patch target)" /
  "re-exported (test attribute)"; no test patches `app.context_manager`,
  `app.session_manager`, or `app.StreamEvent`.
- `machina/api/routes/streaming.py:86-89` — production reads
  `CLAIM_RENEW_INTERVAL_SECONDS` out of `sys.modules["machina.api.app"]` so a
  monkeypatch (`tests/test_turn_transports.py:404`) keeps working. That is a
  test-only production seam implemented through `sys.modules`; a direct
  config/parameter would be honest.

**Fix:** update the references to the DevTools names or delete them; add a
CI grep that fails on `tests/test_*.py` paths that do not exist (a 10-line
`test_docstrings.py` can do it with `Path("tests") / name`).

---

## 9. CI gate specifics

### 9.1 F3 (P1) — the architecture ratchet is stale and blind

The tool is well-intentioned (`tools/architecture_report.py:1-15`) but the
baseline has not been lowered after the decomposition. Measured now:

```
$ .venv/bin/python tools/architecture_report.py --check
architecture ratchet clean
```

Yet the tracked files are far below their recorded sizes:

| File | Baseline | Actual | Slack |
|------|---------:|-------:|------:|
| `ui/src/app.ts` | 3,982 | 2,019 | **1,963** |
| `core/react_phases.py` | 735 | 473 | 262 |
| `ui/src/app/status.ts` | 569 | 435 | 134 |
| `core/context_prep.py` | 415 | 309 | 106 |
| `core/tool_batch.py` | 973 | 883 | 90 |
| `ui/src/app/commands.ts` | 422 | 335 | 87 |
| `core/post_turn.py` | 233 | 164 | 69 |

Total slack: **2,837 file-lines** and **1,758 method-lines**, plus
`cycle_count` 11 vs actual 10. A developer can re-add 1,963 lines to `app.ts`
and the gate stays green.

Structural blind spots, each demonstrated with an in-memory report (no files
touched):

| Probe | Result |
|-------|--------|
| all tracked files removed | `check() -> []` (line 211-212 `continue`s on missing files) |
| new 5,000-line / 4,000-line-method module | `[]` (new modules are measured, never constrained; `TRACKED` is a closed set at line 33-55) |
| `max_nesting` 16 → 99 on a tracked file | `[]` (`max_nesting` is collected and baselined but never compared in `check()`, lines 204-223) |
| add a 500-line method named `brand_new_method`, shrink an existing method by 500 | `[]` (methods are keyed by bare `node.name`, not qualname; a new name is unconstrained, lines 71-74) |
| 68-module SCC grows to 200 | passes (`cycle_count` only, line 219-222) |

Also, `_ts_metrics` (`:78-97`) treats `if`, `for`, `while`, `return`, `switch`
as methods because its regex matches any tab-indented identifier followed by
`(`. The baseline records them as methods
(`tools/architecture_baseline.json`: `"if": 9`, `"while": 11`, `"return": 18`,
`"switch": 108` in `app.ts`), which is noise that can mask real growth.
`_python_edges` (`:100-131`) ignores dynamic `import_module` calls (17 in the
package) and relative imports (only 6, so minor).

**Fix:**
1. Regenerate the baseline in the PR that finished the decomposition; add a CI
   assertion that the baseline equals the current tracked metrics (zero slack),
   not just `current <= baseline`.
2. Add `orchestrator.py`, `gateway/server.py`, `api/routes/streaming.py`,
   `workspace/service.py`, `interop.py` to `TRACKED` after their splits.
3. Compare methods by `Class.method`/qualname and count new methods as errors.
4. Check `max_nesting`.
5. Ratchet the sorted member list of each cycle (or the total SCC size), not
   just the count.
6. Exclude control keywords from the TS method regex.
7. Add a unit test for `check()` that feeds synthetic reports; today the gate
   itself has no test.

### 9.2 F13 (P2) — mypy scope

`ci.yml:102-119` checks 13 files with `--follow-imports=silent
--ignore-missing-imports`. It passes. The rest of the repo does not:

```
$ mypy --follow-imports=silent --ignore-missing-imports machina/
Found 451 errors in 150 files (checked 447 source files)
```

The five largest/central modules alone contribute 38:

```
gateway/server.py 14, tools/harness.py 20, core/job_scripts.py 14,
resident/life.py 11, provider/chatgpt.py 11, cli/maintenance.py 10,
tools/terminal.py 8, tools/agents.py 8, connectors/oauth.py 8, interop.py 7
```

The comment at `ci.yml:103-104` says the 13 "are fully annotated and must stay
that way". They are not fully annotated: 16 functions lack a return or argument
annotation — `core/approval_resume.py` 3/3, `core/agent_support.py` 4/11,
`core/tool_batch.py` 5/29, `core/tool_results.py` 3/9, `core/turn_phases.py`
1/12. mypy's default does not check the bodies of untyped functions, so those
are unguarded.

**Fix:** add `[tool.mypy]` with `disallow_untyped_defs = true` for the ratchet
set (per-module overrides), `check_untyped_defs = true`, and
`warn_unused_ignores = true`; add the five big modules to the list once their
38 errors are fixed (they are real narrowing issues, not noise, per the core
audit).

### 9.3 F19 (P2) — bandit/ruff scope

Bandit (`ci.yml:121-127`) runs `bandit -r machina/ tools/ -ll -s B608`:

- `integrations/harness-bench/install.py` and `entrypoint.sh` are not scanned,
  although ruff scans `integrations/` (`ci.yml:92`).
- `-ll` hides 375 low-severity findings; `B608` is globally disabled (the
  comment says every value is bound, but a global skip also covers future
  string-built SQL).
- 7 `# nosec B108` comments on Docker `--tmpfs /tmp` args
  (`machina/tools/terminal.py:588-596`) are dead: bandit warns "nosec
  encountered (B108), but no failed test on file" on every run.
- No baseline file, so a new medium finding fails the build; that is fine, but
  there is no way to record an accepted risk.

Ruff (`pyproject.toml:322-326`) selects only `E4,E7,E9,F,B904,I,UP`. It misses
`B` (bugbear), `SIM`, `ASYNC`, `PT`, `RUF100`, `S`. Three `noqa` comments
suppress rules that are not enabled:
`machina/tools/browser.py:428 (# noqa: A002)`,
`machina/core/hermes_proxy.py:278,569 (# noqa: SIM115)`.

**Fix:** include `integrations/` in bandit, replace the global `-s B608` with a
baseline entry, delete the dead nosec/noqa, and add `B`, `ASYNC`, `RUF100` to
ruff with targeted ignores (`B008` for Typer defaults).

### 9.4 F20 (P2) — packaging and release checks

- `release.yml:67-68` runs only `pytest tests -q`; no ruff/mypy/architecture/
  bandit, and no DevTools suite. A tag built from a commit whose full CI never
  ran (e.g. a tag on a feature branch) is released with only the smoke suite.
- `release.yml:43-65` checks the tag against `pyproject.toml` and
  `machina/__init__.py`; it does not check `ui/package.json` (currently 2.4.2)
  or `notch/Info.plist`. Three copies of the version can drift.
- `tools/check_release_artifacts.py` verifies content hashes, ECC agent counts,
  and an isolated import, but not the console-script entry point. A wheel whose
  `machina.entrypoint:main` is missing would pass; only the Docker job runs
  `machina --help`, and it builds from source, not the wheel.
- `pyproject.toml:98-182` and `:224-308` duplicate the 36-skill allowlist
  (each with `!skills/x/` and `!skills/x/**`). They are in sync today (36/36);
  the maintenance comment at `:193-195` acknowledges the duplicate.
- The sdist `include` (`:200-223`) omits `install.sh`, `install.ps1`,
  `Dockerfile`, `Dockerfile.sandbox`, while `check_release_artifacts.py`
  requires `docker-compose.yml`. A source archive cannot reproduce the
  one-click install path described in `README.md:80`.
- `tools/generate_instrumentation_seams.py:12-15` documents `--check` and says a
  test may diff it, but neither exists; the generated file is imported by
  nothing.
- `evals.yml:64` runs `npx --yes promptfoo@latest` (floating) and
  `internal/evals/requirements.txt` mixes pins (`ragas==`, `deepeval==`) with
  ranges (`langchain-openai>=0.3`, `datasets>=3.0`). It is
  `workflow_dispatch`-only, so the quality gates never run automatically.

**Fix:** add `ruff/mypy/architecture/DevTools` to `release.yml` (or make
`release.yml` depend on a successful CI run for the same SHA); assert
`importlib.metadata.entry_points(group="console_scripts")` and run
`machina --version` from the wheel in `check_release_artifacts.py`; add a
version-consistency test across `pyproject.toml`, `machina/__init__.py`,
`ui/package.json`, and notch; generate the skills allowlist from one list;
include the installers in the sdist or document why not; run
`generate_instrumentation_seams.py --check` in CI; pin `promptfoo@<version>`.

### 9.5 CI ergonomics

- `upload-artifact` has no `if: always()` (`ci.yml:169-173`), so a failing run
  loses the `dist/` and SBOM that would explain the failure.
- No `fail-fast: false` on the two matrices; a Windows-only failure cancels the
  macOS leg.
- No Python-version matrix: `requires-python = ">=3.11"` but only 3.11 is
  tested. `cross-platform-python` varies OS, not interpreter.
- No scheduled run; a Dependabot bump or a base-image change is caught only on
  the PR, not when an upstream advisory lands.
- The `paths-ignore` list (`ci.yml:6-17`) includes `**/*.md`, which also ignores
  every `skills/**/SKILL.md` — product content that ships in the wheel and
  drives agent behavior. A PR touching only a skill's instructions runs zero
  CI.

**Fix:** `if: always()` on the artifact upload; `fail-fast: false`;
add 3.12/3.13 to one small job; add a weekly `schedule`; narrow `paths-ignore`
so `skills/**` still triggers CI (or add `!skills/**`).

---

## 10. Top 20 dead/duplicate candidates

Ranked by size × confidence. "Refs" = `.name`/textual references in this
checkout outside the definition.

| # | Candidate | Location | Size | Refs | Action |
|---|-----------|----------|-----:|-----:|--------|
| 1 | `tools/e2e_gate.py` — unreferenced tool | `tools/e2e_gate.py:1` | 3,007 lines | 0 | Delete or wire into a documented manual gate |
| 2 | `RAGPipeline.index_session_context` | `machina/rag/pipeline.py:926-1038` | 113 lines | 0 | Delete or expose a CLI/RPC backfill |
| 3 | `RevisionCache` + `RevisionRegistry` + identity helpers | `machina/skills/revisions.py:129-237,287-351` | ~170 lines | 0 | Delete; keep `GenerationCounter`/`guarded_publish` |
| 4 | `SkillRegistry.update_skill` | `machina/skills/registry.py:1490-1550` | 61 | 0 | Delete (live path is `services.learn_skill`) |
| 5 | `PersonaMemoryStore.update_persona` | `machina/memory/persona.py:317-374` | 58 | 0 | Delete if no admin UI plans it |
| 6 | `UserProfileStore/UserProfile.record_interaction` | `machina/memory/user_profile.py:139-150,360-415` | 68 | 0 | Wire into post-turn (F10) or delete with the columns/readers |
| 7 | `MemoryStore.get_weak_memories` | `machina/memory/store.py:623-666` | 44 | 0 | Delete (consolidator uses `evict_weak_memories`) |
| 8 | `ContextManager.delete_chunks` | `machina/core/context.py:1389-1428` | 40 | 0 | Delete or add to admin CLI |
| 9 | `MemoryRetriever.retrieve_by_embedding` | `machina/memory/retriever.py:459-495` | 37 | 0 | Delete; also remove from `instrumentation_seams` |
| 10 | `PersonaMemoryStore.search_persona` | `machina/memory/persona.py:238-274` | 37 | 0 | Delete |
| 11 | `IdentityGate.contain_drift` | `machina/memory/identity.py:421-453` | 33 | 0 | Delete or call from the drift path |
| 12 | `LearningReviewer.precision` | `machina/skills/learning.py:630-657` | 28 | 0 | Delete (`auto_apply_health` is live) |
| 13 | `ImportanceScorer.score_with_breakdown` | `machina/memory/scorer.py:63-90` | 28 | 0 | Delete |
| 14 | `SkillRegistry.match_triggers` (duplicate) | `machina/skills/registry.py:1109-1130` | 22 | 0 | Delete; use `skills/search.py:539` |
| 15 | `machina/cli/launcher.py` compat shim | `machina/cli/launcher.py:1-12` | 12 | 0 | Delete |
| 16 | `machina/plugins/base.py` doc-only module | `machina/plugins/base.py:1-12` | 12 | 0 | Delete or document elsewhere |
| 17 | `BaseReActAgent._append_repair_nudge` | `machina/core/agent.py:399-410` | 12 | 0 prod (1 inert test binding) | Delete; fix `test_repair_gate.py:154` |
| 18 | `_growth_listeners` / `_GrowthListener` / `MAX_PENDING_LEARNING_REVIEWS` duplicates | `machina/core/agent.py:137-138,150` | 3 | 0 | Delete; import from `agent_support`/`post_turn` |
| 19 | `_cache_clear` re-export + `caches._cache_clear` | `machina/core/provider/__init__.py:29`, `core/provider/caches.py:95` | 2 | 0 | Delete |
| 20 | Private dead helpers: `_safe_config_bool`, `_local_reset_for_tests`, `_staging_key` | `services.py:757`, `core/turns.py:113`, `skills/repo_install.py:728` | 26 | 0 | Delete |

Runner-up duplicates (not in the 20 because they are behavior-preserving copies
that could be consolidated): `complete()` in `copilot.py:312`/`chatgpt.py:619`,
`_ensure_embedding_space` in `store.py:73`/`approval.py:134`,
`_add_intention`/`_add_question` in `self_model.py:574/616`,
`EXIT_OK` ×4, `REFRESH_SKEW_SECONDS` ×3, `MAX_STDERR_CHARS` ×3,
`DEFAULT_INTERVAL_SECONDS`/`MIN_INTERVAL_SECONDS` ×2,
`ARTIFACT_LIMIT`/`ARTIFACT_FORMATS` ×2, `DEFAULT_SESSION` ×2, and the 8-line
`_workspace` test fixture ×5.

Test-side cleanup is duplication, not dead code: an AST scan of the 200 tracked
test files (22 fixtures, 206 top-level helpers) found no unused fixture or
helper — the nine single-occurrence helpers are all `@pytest.fixture(autouse=True)`
reset hooks (e.g. `test_harness_jobs.py:16`, `test_interop_fast.py:15`). No test
file lacks a test, no `__pycache__` is tracked, and the 12 `tests/golden/turns/*.json`
files are loaded by scenario name at `tests/test_golden_turns.py:299-309`. So the
list above is complete for this checkout; F16 covers the test-side duplicates.

---

## 11. Checks run

All read-only; no baseline was written, no production file edited.

```
$ .venv/bin/python -m pytest tests -q -p no:cacheprovider
1201 passed, 232 skipped, 2 warnings in 71.20s

$ .venv/bin/python -m pytest tests -q -p no:cacheprovider --timeout=120
1 failed, 1200 passed, 232 skipped in 106.35s
FAILED tests/test_opencli.py::test_timeout_terminates_the_process_and_session
  FileNotFoundError: .../pid at tests/test_opencli.py:140
(the failure reproduced 8/8 while another suite was running; passes when idle)

$ ls tests/test_*.py | sort -r | xargs pytest -q -p no:cacheprovider --timeout=180
1201 passed, 232 skipped in 95.94s        # reverse file order: no order dependence

$ COVERAGE_FILE=/tmp/audit.coverage pytest tests -q -p no:cacheprovider \
    --timeout=180 --cov=machina --cov-report=term
1201 passed, 232 skipped in 81.02s
TOTAL  74928  42096  44%

$ pytest tests -q -p no:cacheprovider -rs      # aggregated skip reasons
232 skipped: 223 "requires the disposable local PostgreSQL acceptance harness";
             9 Windows/Git-Bash/msvcrt

$ .venv/bin/python -m ruff check machina/ tools/ tests/ integrations/
All checks passed!                         # 0.14s, 661 files

$ .venv/bin/python -m ruff format --check machina/ tools/ tests/ integrations/
661 files already formatted

$ .venv/bin/python -m mypy --follow-imports=silent --ignore-missing-imports \
    <the 13 modules in ci.yml:106-119>
Success: no issues found in 13 source files

$ .venv/bin/python -m mypy --follow-imports=silent --ignore-missing-imports machina/
Found 451 errors in 150 files (checked 447 source files)

$ .venv/bin/python -m mypy --follow-imports=silent --ignore-missing-imports \
    machina/core/orchestrator.py machina/gateway/server.py machina/tools/terminal.py \
    machina/workspace/service.py machina/interop.py
Found 38 errors in 5 files

$ .venv/bin/python -m bandit -r machina/ tools/ -ll -s B608
No issues identified.
Total lines of code: 140663; Low: 375; Medium: 0; High: 0;
7 issues skipped via #nosec (B108 in tools/terminal.py:588-596)

$ .venv/bin/python tools/architecture_report.py --check
architecture ratchet clean

$ .venv/bin/python tools/architecture_report.py
Largest files: gateway/server.py 2235, interop.py 2175, workspace/service.py 2108,
ui/src/app.ts 2019, skills/registry.py 1929, host_setup.py 1921, core/context.py 1887
Largest methods: orchestrator.delegate 672, gateway/server._run_turn 522,
streaming._stream_session 487, interop.run_task 372, cli/chat.chat 364
Import cycles: 10 (largest SCC 68 modules)

$ .venv/bin/python - <<'PY'   # baseline drift, in memory
total line slack: 2837; total method-line slack: 1758; cycles 11 -> 10
PY

$ .venv/bin/python - <<'PY'   # ratchet blind spots, in memory (no writes)
all tracked files missing -> []
new 5000-line module -> []
nesting 16 -> 99 -> []
new 500-line method offset by shrinking another -> []
PY

$ .venv/bin/python tools/dead_code_report.py
10 candidate(s) with no textual reference outside their definition
(misses public API and cross-module dynamic dispatch; see §6 for the full list)

$ .venv/bin/python tools/generate_instrumentation_seams.py --check
instrumentation catalog is current
```

Not run / not available:

- `Machina-DevTools` is not checked out here; its suite and `run-tests.sh`
  contents were not executed. The claim that `tests/` in `ci.yml:158` refers to
  the DevTools checkout is based on
  `internal/docs/verification/WORKSPACE_TESTING.md:34-46` and
  `LANE_T_tests_migration.md:75-93`.
- The PostgreSQL acceptance harness was not run: doing so would require
  creating `machina_desktop_test_<hex>` and setting
  `MACHINA_HISTORY_SQL_TEST=1`; the audit rules forbid live-DB writes. The
  skip counts above are the direct measurement of that gap.
- `npm run check` / `npm test` were not run (UI dependency and time scope);
  the UI job is described from `ui/package.json` and `ci.yml`.

---

## 12. Suggested fix order

1. **F1** — add the disposable-DB CI job and a `db` marker. This is the only
   change that makes the green gate mean what it claims. Rename the gate env
   var while there.
2. **F2** — write tests for `security/fetch.py`, `security/oauth_keys.py`, and
   `core/job_scripts.py`; they are small modules with clear seams (fake socket,
   fake keyring, fake subprocess).
3. **F3** — regenerate the architecture baseline in the decomposition PR; add
   the zero-slack equality check, qualname keys, nesting, SCC membership, and a
   unit test for the tool.
4. **F5/F9** — add `pytest-timeout` + `--timeout` to CI, fix the OpenCLI race,
   and bound the fixture-signaled waits.
5. **F4** — collapse the CLI to one table and replace the tautology with a real
   parity assertion.
6. **F6/F7** — add the Windows installer parse/run step and the macOS Swift
   build/native-test job.
7. **F8/F10** — test the learning review loop and wire `record_interaction` (or
   delete the dead field/readers).
8. **F11/F22** — delete the 17 unverified R4-106 symbols and the top-20 list;
   do it in one mechanical PR after a call-site search.
9. **F13/F19** — widen mypy/ruff/bandit scope with ratchets, not big-bang
   fixes.
10. **F12/F16** — raise per-package coverage floors and consolidate the shared
    test fixtures/CLI table.
11. **F20/F28** — harden the release workflow (full gate set, entry-point check,
    version consistency, pinned eval deps).
12. **F21/F24/F27** — the long cleanup: stale docstrings, DB binding, and the
    68-module SCC. Do these after the gates above can prove no regression.
