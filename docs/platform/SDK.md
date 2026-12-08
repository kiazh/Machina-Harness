# HTTP/JSON-RPC SDK

The platform ships a generated, dependency-free TypeScript client for every
canonical core operation. It talks to the same authenticated HTTP bridge used by
the desktop and mobile clients:

```text
POST /api/v1/rpc
{"method": "<canonical operation>", "params": {...}}
-> {"result": ...}
```

The client always sends the **canonical** operation name from
`machina/platform/contract.py` (`CORE_OPERATION_METHODS`), never the live
gateway implementation name. For example, `sessionPrompt` sends
`session.prompt`; the gateway resolves that to `prompt.submit` at dispatch.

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

Every core operation has one lowerCamelCase method (`session.prompt` →
`sessionPrompt`, `permission.evaluate` → `permissionEvaluate`). The generated
`PLATFORM_CLIENT_METHODS` map is the authoritative operation-to-method list, and
`client.request` accepts any canonical operation by name.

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
  { sessionId, prompt: "ship it" },
  { token: refreshedToken, signal: controller.signal },
);
```

A non-2xx response throws `PlatformRpcError` with `status` and the gateway
`detail`; successful calls resolve to the unwrapped `result` payload.

The generic `/rpc` bridge refuses turn execution (`session.prompt`,
`session.interrupt`) so long-running turns keep their streaming endpoint. The
generated methods still exist for contract completeness and for gateways or
tests that expose those operations; use the session prompt stream for a live
turn.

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
