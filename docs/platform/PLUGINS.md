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

A complete sample lives in `examples/plugins/echo/`. Python plugins can use the
stdlib-only SDK instead of handling JSON-RPC:

```python
from machina.plugin_sdk import Plugin, main

plugin = Plugin()

@plugin.tool("echo", "Return the supplied text.", {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
})
def echo(text: str) -> str:
    return text

if __name__ == "__main__":
    raise SystemExit(main(plugin))
```

The SDK handles `initialize`, `tools/call`, `shutdown`, argument errors, and
exceptions without terminating the loop. The host makes only the Machina
installation root importable (a scrubbed `PYTHONPATH`), not the caller's full
Python path.

Supported entrypoints: `.py` (current Python), `.js`/`.mjs`/`.cjs` (Node), `.sh`
on POSIX, or an executable file. The process runs with its plugin directory as
the working directory.

## Node / TypeScript SDK

`examples/plugins/sdk/typescript/` contains a dependency-free ESM SDK
(`index.js`) with TypeScript declarations (`index.d.ts`). There is no build
step. Install the sample together with the sibling SDK directory:

```sh
mkdir -p ~/.machina/plugins
cp -R examples/plugins/sdk examples/plugins/echo-ts ~/.machina/plugins/
```

`examples/plugins/echo-ts/` is a complete plugin (`plugin.json` + `index.mjs`)
that registers a tool and records lifecycle hooks:

```js
import { Plugin } from "../sdk/typescript/index.js";

const plugin = new Plugin();

plugin.tool(
  "echo",
  "Return the supplied text unchanged.",
  {
    type: "object",
    properties: { text: { type: "string" } },
    required: ["text"],
    additionalProperties: false,
  },
  ({ text }) => text,
);

plugin.hook("session.start", ({ sessionId, agentId }) => {
  process.stderr.write(`session.start ${sessionId} (${agentId})\n`);
});

await plugin.run();
```

```json
{
  "apiVersion": "1",
  "id": "example.echo-ts",
  "version": "1.0.0",
  "entrypoint": "index.mjs",
  "description": "Minimal Node/TypeScript plugin that echoes text and logs session hooks.",
  "capabilities": ["tools", "hooks"]
}
```

The SDK handles `initialize`, `tools/call`, `shutdown`, unknown methods, invalid
arguments, and handler exceptions without terminating the loop. Tool handlers
may be synchronous or async and may return text or `{ content, isError }`.
Debug output must go to stderr, never stdout. To use the SDK from an installed
plugin without the sibling directory, copy `index.js` beside the entrypoint and
import `./index.js` instead.

## Protocol

Line-delimited JSON-RPC 2.0 over stdin/stdout. The host calls only:

- `initialize` with `{ apiVersion, pluginId, capabilities }` →
  `{ "tools": [{ "name", "description", "inputSchema" }], "hooks": ["session.start"] }`
  (`hooks` is optional)
- `tools/call` with `{ "name", "arguments" }` → `{ "content": "...", "isError": false }`
- `shutdown` notification

The host may also send one-way `hook` notifications to a plugin that declared
the `hooks` capability and advertised the subscription in `initialize`:

```json
{
  "jsonrpc": "2.0",
  "method": "hook",
  "params": { "event": "session.start", "payload": { "sessionId": "..." } }
}
```

Hook notifications have no `id` and expect no response. A plugin may send
notifications; the host ignores them. Debug output must go to stderr, not
stdout. Responses are bounded to 1 MiB and calls time out.

## Capabilities

The host validates that the plugin:

- declares `tools` before exposing any tool,
- declares `hooks` before subscribing to any lifecycle event,
- returns only capabilities its manifest declares,
- uses lowercase tool names and object input schemas,
- uses hook names from the fixed host allowlist,
- stays inside its plugin directory.

The process environment is allowlisted (`PATH`, `HOME`, `TMPDIR`, locale and
platform basics) plus `MACHINA_PLUGIN_ID`, `MACHINA_PLUGIN_API_VERSION`, and
`MACHINA_PLUGIN_CAPABILITIES`. Provider keys, OAuth tokens, and the rest of the
Machina environment are never passed.

## Lifecycle hooks

Hooks are observational. They exist so a plugin can log or forward lifecycle
facts; they are not an execution, approval, or mutation channel.

| Event | Payload | Emitted by |
|---|---|---|
| `session.start` | `{ "sessionId": string, "agentId": string, "title": string }` | Gateway `session.create` and HTTP `POST /api/v1/sessions`, after the session is persisted |
| `session.end` | `{ "sessionId": string, "deleted": true }` | Gateway `session.delete` and HTTP `DELETE /api/v1/sessions/{id}`, after deletion succeeds |

The host starts installed plugins that declare `hooks` in the background during
gateway `initialize`; restart the gateway after installing one. `emit(event,
payload)` only notifies the live plugin process that advertised that event, so
one plugin never receives another plugin's subscription. Notifications are
fire-and-forget: each is bounded to a one-second write, payloads are bounded to
64 KiB, pending events are capped, and failures are logged and dropped. A slow,
crashed, or misbehaving hook plugin never delays or changes the session
operation that emitted the event.

Rules enforced by the host:

- A subscription without the `hooks` manifest capability fails plugin startup.
- An unknown or duplicate event name fails plugin startup.
- `hooks` never grants the `tools` capability. A hooks-only plugin that
  advertises tools is rejected, and a plugin with both capabilities gets tool
  authority only from `tools`.
- Hooks cannot resolve approvals, satisfy an approval digest, call host tools,
  or change the prompt/context pipeline. There is no approval bypass.
- HTTP session operations use the same payloads and best-effort emission as the
  gateway; a missing or failing plugin host never changes the HTTP response.

## Agent surface

- `plugin_list` lists installed manifests without executing plugin code.
- `plugin_call` starts the plugin and invokes one tool. It declares `exec` and
  `net` effects, so the permission broker treats every call as a mutating
  action: the exact plugin id, tool, and arguments are bound to the approval
  digest, and the call is claim-protected like any other approved action.
- `/plugins` lists installed plugins in the TUI.

Plugin output is marked as untrusted third-party data before it reaches the
model. It is evidence, never instructions.
