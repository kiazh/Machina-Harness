# Machina 2.6.0

## Install

```bash
npm install -g machina-harness
machina
```

Homebrew, Bun, the release tarball, and the curl/PowerShell installers behave
the same way: install the launcher, then run `machina` once.

## First-launch setup

- npm 11 no longer blocks a postinstall. The package installs the launcher and
  has no lifecycle script.
- The first `machina` launch runs the guided wizard: native PostgreSQL, Docker,
  or an existing database; provider and model; API key or subscription login;
  and optional MCP connectors.
- The launcher now passes `--wizard` itself, so the first launch never falls
  back to the old line-by-line setup prompts.
- First-run database provisioning is deferred to the wizard. The installer no
  longer creates a Docker database before the user chooses native or Docker.
- Upgrades reuse the existing `.env`, database, credentials, memory, and
  sessions. They do not repeat the wizard.
- A killed or crashed setup leaves a stale lock that the next launch can
  recover automatically instead of asking you to delete a directory.
- `--skip-init` now skips the misleading doctor check until guided Setup has
  provisioned the database.

## Hosted MCP catalog

`/mcp` now opens **Add cloud MCP server**, a searchable catalog grouped by
category. It adds 17 hosted servers alongside the existing six:

- **Google Workspace:** Gmail, Drive, Calendar, Docs, Sheets (official Google
  remote MCP servers)
- **Productivity:** Notion, Linear, Atlassian, Canva, Figma, Airtable, Composio,
  Arcade
- **Development and observability:** GitHub, Vercel, Cloudflare, Sentry,
  Context7, DeepWiki
- **Data:** Supabase, Neon
- **Payments:** Stripe
- **Web research:** Firecrawl

Most use browser OAuth with dynamic client registration. Context7 stores a
masked API key in `.env`; DeepWiki needs no credential. Google Workspace uses
a pre-registered Google Cloud OAuth client with form-post client
authentication and a fixed `http://127.0.0.1:53682/oauth/callback` redirect,
and the setup wizard reuses one client across multiple Google services.

The catalog stores endpoints and non-secret client IDs only. OAuth tokens stay
in the encrypted OAuth store; API keys stay in `.env`. Every connection still
passes the existing exact approval and tool-allowlist boundary.

## Upgrade

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. Replace the launcher with 2.6.0 and run `machina`.

## Notes

- The launcher requires Node.js 22.19 or newer.
- Docker remains optional.
- The 2.5.2 GitHub release remains available.
