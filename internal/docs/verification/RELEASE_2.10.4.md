# Machina 2.10.4

Readable command reports.

## Command help

`/help` and `/help <command>` now use the same report spacing as the rest of
the Markdown-rendered command output:

- a `Commands by category` heading
- a blank line between category groups
- two spaces between command names, so long lists scan instead of jamming
- a blank line between a command's usage/category and its description
- options rendered as a bullet list instead of indented prose

Example:

```
Commands by category

Chat
  /activity  /changes  /clear  /exit  /help

Sessions
  /delete  /export  /fork  /goal  /new  /recall  /rename  /resume  /search  /sessions
```

`/help <command>` keeps the compact usage, category/aliases, description, and
options, with the same section spacing.

## Verification

- UI: **1493 passed, 6 skipped**.
- TypeScript, ESLint, and the architecture ratchet: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.4.tgz`:
    `fab5d786e76524418c4a6b24e2bbfdf1a7a36b81dd8d316759bd64a9f29ad03d`
  - `machina-setup-source-2.10.4.tar.gz`:
    `6b8779714c815b7050a0bd6855eaf3ed8bcda300df610b6573fbef973a2cd91e`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
