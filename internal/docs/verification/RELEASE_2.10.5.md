# Machina 2.10.5

Finished turns collapse their work.

## Work collapse

Previously only turns with three or more tools collapsed into a work row.
Short turns with one or two tools stayed fully expanded, which left tool loads
and thoughts spread through the chat.

Now every finished turn keeps its intermediate thoughts and tools inside one
row:

```
+ 2 tools, 1 thought
```

- Click the `+` row to expand it.
- `Ctrl+O` toggles the newest finished turn.
- The final answer and the `done in …` summary stay outside the row.
- Historical replay uses the same collapsed shape.
- Expansion still shows each tool's outcome, including unknown/interrupted
  states.

## Verification

- UI: **1493 passed, 6 skipped**.
- TypeScript, ESLint, and the architecture ratchet: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.5.tgz`:
    `da9ee6c73a705c042d7e402f9933fd35881e9d66bc571ce1cccf8e6594b6c04f`
  - `machina-setup-source-2.10.5.tar.gz`:
    `7c51649d693458cf770f4dbe8e5ace65440e4000522a09c87d8757e2d3b9668f`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
