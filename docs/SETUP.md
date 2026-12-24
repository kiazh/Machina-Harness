# Setup

Machina setup is one action:

```bash
machina setup --wizard
```

On a real terminal the wizard uses arrow-key menus for database mode,
provider, and authentication; piped/non-TTY runs keep numbered prompts.
Everything else —
writing `.env` at `0600`, provisioning the managed database, applying the
schema, and verifying the result — is automatic. If the post-setup database
check fails, setup exits nonzero instead of reporting success.

## The three questions

### 1. Database mode

| Choice | Meaning | Durable value |
| --- | --- | --- |
| `auto` (default) | Prefer Machina's managed Docker PostgreSQL container when Docker is available and the URL is the owned local `machina` database. Otherwise use the configured native/external `DATABASE_URL` untouched. | `MACHINA_DB_BACKEND=auto` |
| `docker` | Machina owns a managed `machina-db` Docker container. The wizard seeds the default loopback URL; `machina init` creates/starts the container if needed. | `MACHINA_DB_BACKEND=docker` |
| `native` | Use a PostgreSQL server you installed on this machine. The wizard asks for its `DATABASE_URL`; Machina never starts, creates, or stops it. | `MACHINA_DB_BACKEND=native` |
| `existing` | Use the supplied `DATABASE_URL` exactly as-is: hosted, network, or already-running PostgreSQL. Machina never provisions or manages it. | `MACHINA_DB_BACKEND=existing` |

`MACHINA_DB_BACKEND` is non-secret and is written to `.env` through
`machina.security.env_file`. Choose `existing` when the URL already exists;
the wizard keeps it and does not prompt.

`machina.db.lifecycle` reads the same preference: `native` and `existing`
disable managed-container start/create/stop, while an explicit `docker`
choice selects the managed container even if an old `MACHINA_DB_MANAGE=0`
remains. `auto` keeps the legacy opt-out.

### 2. Provider, model, and authentication

The provider menu comes from `provider_names()` (built-ins plus any
user-added named providers). The model default comes from the selected
provider's spec; Enter keeps it.

Where a provider supports more than one route, the wizard asks for one:

- **API key** — prompted with hidden input, stored through
  `machina.security.env_file` in the provider's documented env key
  (`OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, ...). A saved
  key is kept when Enter is pressed, and is never echoed.
- **Existing subscription** — only offered where Machina has a real
  `machina auth` flow: ChatGPT, GitHub Copilot, xAI Grok, and OpenCode Go.
  The wizard calls those existing callbacks; on decline, timeout, or failure
  it prints the exact retry command and does not claim sign-in succeeded.
  Keyless local routes (Ollama, Hermes, `custom`) need no prompt.

### 3. Starter connectors (optional)

The wizard shows `machina.connectors.catalog.connector_catalog()` — Composio,
Arcade, GitHub, Firecrawl, and Vercel — and accepts a comma-separated
multi-select by number or id. Enter selects none.

- **Secret starter** (GitHub): hidden prompt, then the catalog's exact env key
  (`GITHUB_MCP_PAT`) and the connector config are saved. A blank secret saves
  nothing and reports it as not configured.
- **Gateway URL starter** (Arcade): validates the documented shape
  (`https://api.arcade.dev/mcp/gw_...`), then saves the endpoint.
- **OAuth starter** (Composio, Firecrawl, Vercel): saves the connector config
  only. It does **not** run OAuth, create tokens, or claim a connection.

Selection never contacts a provider, installs a package, or starts a process.
For OAuth starters, the exact next step is printed:

```text
Open `/mcp` in the TUI and authorize <name>.
```

## Non-interactive behavior

```bash
machina setup --non-interactive
machina setup --wizard --non-interactive
```

Both paths are prompt-free and safe:

- database mode is `auto`, or the existing `MACHINA_DB_BACKEND` if already
  saved;
- existing `DATABASE_URL`, provider/model, and API keys are preserved;
- no connector configuration is written;
- generated local keys are only created by the interactive wizard.

The installer can pass decisions explicitly without prompting:

```bash
machina setup --non-interactive --db-backend docker
machina setup --non-interactive --db-backend native --provider openai --model gpt-example
```

`--db-backend` sets the value explicitly. When it is omitted, non-interactive
setup preserves an existing `MACHINA_DB_BACKEND` value (or uses `auto`).

## Installer contract

The installer honors the same durable preference:

1. Read `MACHINA_DB_BACKEND` from the environment or the written `.env`
   (`auto` when absent).
2. `docker` — ensure Docker is available and let `machina init` own the
   `machina-db` container.
3. `native` — ensure the native PostgreSQL service and the `DATABASE_URL`
   are ready; never create a Machina Docker container.
4. `existing` — validate/use `DATABASE_URL` only; never install, start, stop,
   or replace the database.
5. `auto` — use the managed Docker container when possible; otherwise leave
   the native/external database untouched.

`machina init` performs the schema work in every mode and exits nonzero on
failure. The installer must not report success before that check passes.

## Human-only consent

These steps cannot be automated and are always handed to the human:

- provider subscription OAuth/device approval (ChatGPT, Copilot, Grok,
  OpenCode Go);
- MCP OAuth approval in `/mcp` (Composio, Firecrawl, Vercel);
- any third-party captcha or browser verification.

Machina opens the existing auth flow when it can; when a flow is declined or
interrupted, the wizard prints the exact command or `/mcp` step and records
the pending state rather than faking a connection.

## After setup

```bash
machina doctor      # installation and capability checks
machina status      # database, runtime, and provider status
machina             # open the TUI
```

Connector connection health is reported by `/mcp`; a saved OAuth starter is
configured but not connected until the human authorizes it there.

## Updates

Clean source checkouts fast-forward `origin/main` at interactive launch. Package
installs check the published release at interactive launch, via
`machina update`, and in the detached `machina service` background process.
When the workbench is closed, the managed service checks periodically, installs
the verified release, and restarts itself into the new runtime. Set
`MACHINA_AUTO_UPDATE=0` to disable launch and background update checks; the
managed-service cadence defaults to 900 seconds and can be overridden with
`MACHINA_AUTO_UPDATE_INTERVAL_SECONDS` (and
`MACHINA_AUTO_UPDATE_INITIAL_DELAY_SECONDS` for startup).

## Guided uninstall

`machina uninstall` shows an inventory first, then offers three modes:

- `everything` — removes every present item: PATH/shim, virtualenv, `.env`,
  local config/data (`~/.machina`), the managed Docker database, the Postgres
  database, Homebrew PostgreSQL if present, and the source checkout.
- `choose` — asks one yes/no question per item, with data and the checkout
  kept by default.
- `cancel` — exits without deleting anything.

Nothing is removed until the final confirmation. `everything` requires typing
`DELETE`; `choose` uses a final yes/no confirmation. Piped/non-TTY callers
keep the historical per-item prompts without the interactive mode menu. A pip
install directory is never treated as a source checkout, so it is not deleted
wholesale.
