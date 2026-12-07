# Plugins

Machina plugins are external processes, not in-process code. A manifest declares
the capabilities a plugin may use; the host offers only the plugin RPC methods
and environment it needs. This is a capability envelope, not an OS sandbox: the
process runs as the user who installed it, so install only code you trust.

## Install

Create a directory under `~/.machina/plugins` (or set `MACHINA_PLUGINS_DIR`)
containing `plugin.json` and the entrypoint:

```text
~/.machina/plugins/echo/
  plugin.json
  echo_plugin.py
```

```json
{
  "apiVersion": "1",
  "id": "example.echo",
  "version": "1.0.0",
  "entrypoint": "echo_plugin.py",
  "description": "Minimal out-of-process plugin that echoes text.",
  "capabilities": ["tools"]
}
```

A complete sample lives in `examples/plugins/echo/`.

Supported entrypoints: `.py` (current Python), `.js`/`.mjs`/`.cjs` (Node), `.sh`
on POSIX, or an executable file. The process runs with its plugin directory as
the working directory.

## Protocol

Line-delimited JSON-RPC 2.0 over stdin/stdout. The host calls only:

- `initialize` → `{ "tools": [{ "name", "description", "inputSchema" }] }`
- `tools/call` with `{ "name", "arguments" }` → `{ "content": "...", "isError": false }`
- `shutdown` notification

A plugin may send notifications; the host ignores them. Debug output must go to
stderr, not stdout. Responses are bounded to 1 MiB and calls time out.

## Capabilities

The host validates that the plugin:

- declares `tools` before exposing any tool,
- returns only capabilities its manifest declares,
- uses lowercase tool names and object input schemas,
- stays inside its plugin directory.

The process environment is allowlisted (`PATH`, `HOME`, `TMPDIR`, locale and
platform basics) plus `MACHINA_PLUGIN_ID`, `MACHINA_PLUGIN_API_VERSION`, and
`MACHINA_PLUGIN_CAPABILITIES`. Provider keys, OAuth tokens, and the rest of the
Machina environment are never passed.

## Agent surface

- `plugin_list` lists installed manifests without executing plugin code.
- `plugin_call` starts the plugin and invokes one tool. It declares `exec` and
  `net` effects, so the permission broker treats every call as a mutating
  action: the exact plugin id, tool, and arguments are bound to the approval
  digest, and the call is claim-protected like any other approved action.
- `/plugins` lists installed plugins in the TUI.

Plugin output is marked as untrusted third-party data before it reaches the
model. It is evidence, never instructions.
