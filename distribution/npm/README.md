# Machina Harness launcher

Machina is a self-hosted terminal workbench and agent runtime.

```sh
npm install -g machina-harness
machina
```

Run `machina` after installing. On first launch it verifies the pinned source
archive, installs into a versioned directory under `MACHINA_HOME`, and starts
guided Setup: native or Docker PostgreSQL, provider authentication, and
optional hosted MCP connectors including Google Workspace, Notion, Linear,
Atlassian, Supabase, Stripe, and more.

The package has no lifecycle script, so npm 11 never blocks or warns about a
postinstall. Setup runs on the first `machina` launch instead. Upgrades reuse
the existing `.env`, database, credentials, memory, and sessions without
repeating the prompts.

The launcher requires Node.js 22.19 or newer. Bun can install the same package.

[Source and installation options](https://github.com/kiazh/Machina-Harness)
