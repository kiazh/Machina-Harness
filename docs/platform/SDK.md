# HTTP/JSON-RPC SDK

The platform ships a generated, dependency-free TypeScript client for every
canonical core operation. Most methods use the authenticated JSON-RPC bridge:

```text
POST /api/v1/rpc
{"method": "<canonical operation>", "params": {...}}
-> {"result": ...}
```

JSON-RPC methods send the **canonical** operation name from
`machina/platform/contract.py` (`CORE_OPERATION_METHODS`), never the live
gateway implementation name. For example, `toolList` sends `tool.list`; the
gateway resolves that to `tools.list` at dispatch.

Two operations use dedicated transports because the generic `/rpc` bridge
refuses turn execution by design:

| Method | Transport |
|---|---|
| `sessionPrompt(sessionId, promptParams, options?)` | SSE from `POST /api/v1/sessions/{id}/prompt` |
| `sessionInterrupt(sessionId, options?)` | `POST /api/v1/sessions/{id}/cancel` |

## Generated files

| File | Purpose |
|---|---|
| `packages/contracts/src/client.ts` | Generated client (checked in, do not hand-edit) |
| `ui/src/platformClient.ts` | UI-facing re-export of the generated client |
| `tools/generate_platform_client.py` | Generator and freshness gate |

`@machina/contracts/client` exports the same generated module for package
consumers.

## Usage

```ts
import { createPlatformClient, PlatformRpcError } from "@machina/contracts/client";

const client = createPlatformClient({
  baseUrl: "http://127.0.0.1:8765", // gateway origin; omit for same origin
  token: process.env.MACHINA_API_KEY, // optional bearer token
});

const { sessions } = await client.sessionList<{ sessions: unknown[] }>();
const tools = await client.toolList();
const plugins = await client.pluginList();
```

Every core operation has one lowerCamelCase method (`permission.evaluate` →
`permissionEvaluate`, `session.prompt` → `sessionPrompt`). The generated
`PLATFORM_CLIENT_METHODS` map is the authoritative operation-to-method list.
`client.request` accepts any JSON-RPC canonical operation by name; the two
turn methods are excluded from that type and must use their dedicated methods.

### Streaming a prompt

`sessionPrompt` returns an async iterable of parsed event objects. It reads the
SSE response incrementally, parses `data:` frames, ignores comments and blank
lines, and stops at the terminal `data: [DONE]` frame:

```ts
for await (const event of client.sessionPrompt(sessionId, {
  text: "ship it",
  eventFormat: "native",
})) {
  if (event.type === "text") {
    process.stdout.write(String(event.content ?? ""));
  }
}
```

The response body is read with the standard `ReadableStream` reader. The
injectable transport only gained one optional field for this:

```ts
export interface PlatformFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  text(): Promise<string>;
  /** Required for sessionPrompt; a standard Response.body satisfies it. */
  readonly body?: PlatformReadableStream | null;
}
```

A response without a streamable `body` rejects with a clear error instead of
buffering the stream or falling back to JSON-RPC.

### Interrupting a turn

```ts
const { cancelled } = await client.sessionInterrupt(sessionId);
```

The cancel route calls the gateway's `prompt.cancel` operation and returns its
small JSON result directly.

### Transport injection and per-call options

The transport is injectable, which keeps the client browser-, Node-, and
test-friendly without runtime dependencies:

```ts
const client = createPlatformClient({
  baseUrl: "http://127.0.0.1:8765",
  token: "test-token",
  fetch: async (url, init) => {
    assert.equal(url, "http://127.0.0.1:8765/api/v1/rpc");
    return new Response(JSON.stringify({ result: { ok: true } }), { status: 200 });
  },
});
```

Per-call options can override the token, add headers, or pass an
`AbortSignal`:

```ts
await client.sessionPrompt(
  sessionId,
  { text: "ship it" },
  { token: refreshedToken, signal: controller.signal },
);
```

A non-2xx response throws `PlatformRpcError` with `status` and the gateway
`detail`; successful JSON-RPC calls resolve to the unwrapped `result` payload.

## Changing the contract

1. Edit `CORE_OPERATION_METHODS` in `machina/platform/contract.py`.
2. Regenerate every checked-in surface:

   ```bash
   python tools/generate_platform_contract.py
   python tools/generate_platform_client.py
   python tools/contracts/export_contracts.py
   ```

3. Commit the regenerated files. CI runs
   `python tools/generate_platform_client.py --check`; a stale client fails the
   build. `tests/test_platform_client.py` pins the same freshness check and
   verifies every core operation has a generated method.

Never hand-edit `packages/contracts/src/client.ts`. A contract change without
regeneration leaves the SDK advertising methods the gateway does not serve, or
missing operations it now serves.
