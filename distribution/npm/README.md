# Machina Harness launcher

Machina is a self-hosted terminal workbench and agent runtime.

```sh
npm install -g machina-harness
machina install
```

`machina install` verifies the pinned source
archive, installs into a versioned directory under `MACHINA_HOME`, and starts
guided Setup: native or Docker PostgreSQL, provider authentication, and
optional hosted MCP connectors including Google Workspace, Notion, Linear,
Atlassian, Supabase, Stripe, and more. Run `machina` to reopen the workbench or `machina uninstall` to review removals.

The package has no lifecycle script, so npm 11 never blocks or warns about a
postinstall. Setup runs when you invoke the launcher. Upgrades reuse
the existing `.env`, database, credentials, memory, and sessions without
repeating the prompts.

Run `machina update` (or let an interactive launch or the managed background
service check) to fetch the latest published release, verify its checksums,
and switch to the new runtime. The background service checks periodically and
restarts itself into the updated runtime while the workbench is closed. Set
`MACHINA_AUTO_UPDATE=0` to disable these checks.

The launcher requires Node.js 22.19 or newer. Bun can install the same package.

[Source and installation options](https://github.com/kiazh/Machina-Harness)
