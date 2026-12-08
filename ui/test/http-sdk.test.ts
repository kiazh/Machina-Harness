// Live consumer for the generated HTTP client. JSON-RPC operations are mocked
// at /api/v1/rpc; the two transport-specific operations are mocked at their
// real REST/SSE routes.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PLATFORM_CLIENT_METHODS,
  PlatformRpcError,
  createPlatformClient,
  type PlatformClientOperation,
  type PlatformFetch,
  type PlatformFetchInit,
  type PlatformFetchResponse,
  type PlatformJsonRpcOperation,
} from "../src/platformClient.ts";

interface RecordedCall {
  url: string;
  init: PlatformFetchInit;
  body: Record<string, unknown>;
}

function recordingFetch(
  results: Record<string, unknown>,
  calls: RecordedCall[],
): PlatformFetch {
  return async (url, init = {}) => {
    const body = JSON.parse(init.body ?? "{}") as Record<string, unknown>;
    calls.push({ url, init, body });
    const method = String(body.method);
    assert.ok(method in results, `unexpected operation ${method}`);
    return {
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ result: results[method] });
      },
    };
  };
}

function streamResponse(chunks: readonly string[]): PlatformFetchResponse {
  const encoder = new TextEncoder();
  return {
    ok: true,
    status: 200,
    async text() {
      return "";
    },
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(encoder.encode(chunk));
        }
        controller.close();
      },
    }),
  };
}

test("JSON-RPC methods post exact canonical operations and return results", async () => {
  const calls: RecordedCall[] = [];
  const results = {
    "permission.evaluate": { effect: "allow", reason: "read-only tool" },
    "tool.list": { tools: [{ name: "read_file", description: "Read a file" }] },
    "plugin.list": { directory: "/tmp/plugins", plugins: [{ id: "acme.reviewer" }] },
    "session.list": { sessions: [{ id: "session-a" }] },
  };
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765/",
    token: "test-token",
    fetch: recordingFetch(results, calls),
  });

  const permission = await client.permissionEvaluate({
    operation: "tool.list",
    target: "read_file",
  });
  const tools = await client.toolList();
  const plugins = await client.pluginList({ sessionId: "session-a" });
  const sessions = await client.sessionList({ limit: 10 });

  assert.deepEqual(permission, results["permission.evaluate"]);
  assert.deepEqual(tools, results["tool.list"]);
  assert.deepEqual(plugins, results["plugin.list"]);
  assert.deepEqual(sessions, results["session.list"]);

  assert.deepEqual(
    calls.map((call) => call.body.method),
    ["permission.evaluate", "tool.list", "plugin.list", "session.list"],
  );
  for (const implementationName of [
    "permissions.evaluate",
    "tools.list",
    "platform.plugins",
    "sessions.list",
  ]) {
    assert.ok(
      !calls.some((call) => call.body.method === implementationName),
      `must not send the implementation name ${implementationName}`,
    );
  }

  assert.deepEqual(
    calls.map((call) => call.url),
    Array.from({ length: 4 }, () => "http://127.0.0.1:8765/api/v1/rpc"),
  );
  assert.deepEqual(calls[0]!.body.params, {
    operation: "tool.list",
    target: "read_file",
  });
  assert.deepEqual(calls[3]!.body.params, { limit: 10 });

  for (const call of calls) {
    assert.equal(call.init.method, "POST");
    assert.equal(call.init.headers?.["content-type"], "application/json");
    assert.equal(call.init.headers?.authorization, "Bearer test-token");
  }
});

test("sessionInterrupt uses the dedicated authenticated cancel route", async () => {
  const calls: RecordedCall[] = [];
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "test-token",
    fetch: async (url, init = {}) => {
      calls.push({
        url,
        init,
        body: JSON.parse(init.body ?? "{}") as Record<string, unknown>,
      });
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ cancelled: true });
        },
      };
    },
  });

  const result = await client.sessionInterrupt("session-a");

  assert.deepEqual(result, { cancelled: true });
  assert.equal(calls[0]!.url, "http://127.0.0.1:8765/api/v1/sessions/session-a/cancel");
  assert.equal(calls[0]!.init.method, "POST");
  assert.deepEqual(calls[0]!.body, {});
  assert.equal(calls[0]!.init.headers?.["content-type"], "application/json");
  assert.equal(calls[0]!.init.headers?.authorization, "Bearer test-token");
});

test("sessionPrompt streams parsed SSE events from the prompt route", async () => {
  const calls: RecordedCall[] = [];
  const chunks = [
    ": keepalive\n\n",
    'data: {"type":"text","content":"hel',
    'lo"}\n\n',
    "event: token_usage\n",
    'data: {"type":"token_usage","tokens":3}\n\n',
    'data: {"type":"done","content":"hello","tokens":3}\n\n',
    "data: [DONE]\n\n",
  ];
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "sse-token",
    fetch: async (url, init = {}) => {
      calls.push({
        url,
        init,
        body: JSON.parse(init.body ?? "{}") as Record<string, unknown>,
      });
      return streamResponse(chunks);
    },
  });

  const events: Array<Record<string, unknown>> = [];
  for await (const event of client.sessionPrompt("session-a", {
    text: "hello",
    eventFormat: "native",
  })) {
    events.push(event);
  }

  assert.deepEqual(events, [
    { type: "text", content: "hello" },
    { type: "token_usage", tokens: 3 },
    { type: "done", content: "hello", tokens: 3 },
  ]);
  assert.equal(calls[0]!.url, "http://127.0.0.1:8765/api/v1/sessions/session-a/prompt");
  assert.equal(calls[0]!.init.method, "POST");
  assert.equal(calls[0]!.body.method, undefined, "prompt params are not a JSON-RPC envelope");
  assert.deepEqual(calls[0]!.body, { text: "hello", eventFormat: "native" });
  assert.equal(calls[0]!.init.headers?.accept, "text/event-stream");
  assert.equal(calls[0]!.init.headers?.authorization, "Bearer sse-token");
});

test("sessionPrompt reports a clear error when the body is not streamable", async () => {
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765",
    fetch: async () => ({
      ok: true,
      status: 200,
      async text() {
        return "";
      },
    }),
  });

  await assert.rejects(
    client.sessionPrompt("session-a", { text: "hello" })[Symbol.asyncIterator]().next(),
    /body is not streamable/,
  );
});

test("every canonical core operation has a client method", async () => {
  const calls: RecordedCall[] = [];
  const client = createPlatformClient({
    baseUrl: "https://gateway.example",
    fetch: async (url, init = {}) => {
      const body = JSON.parse(init.body ?? "{}") as Record<string, unknown>;
      calls.push({ url, init, body });
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ result: { echoed: body.method } });
        },
      };
    },
  });

  const operations = Object.keys(PLATFORM_CLIENT_METHODS) as PlatformClientOperation[];
  for (const operation of operations) {
    assert.equal(
      typeof client[PLATFORM_CLIENT_METHODS[operation]],
      "function",
      `${operation} -> ${PLATFORM_CLIENT_METHODS[operation]}`,
    );
  }

  const rpcOperations = operations.filter(
    (operation): operation is PlatformJsonRpcOperation =>
      operation !== "session.prompt" && operation !== "session.interrupt",
  );
  for (const operation of rpcOperations) {
    const method = PLATFORM_CLIENT_METHODS[operation];
    const result = await client[method]();
    assert.deepEqual(result, { echoed: operation });
  }

  assert.deepEqual(
    calls.map((call) => call.body.method),
    rpcOperations,
  );
});

test("the auth token is optional and overridable per call", async () => {
  const seen: Array<string | undefined> = [];
  const client = createPlatformClient({
    fetch: async (_url, init = {}) => {
      seen.push(init.headers?.authorization);
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ result: {} });
        },
      };
    },
  });

  await client.toolList();
  await client.toolList({}, { token: "per-call" });
  await client.toolList({}, { token: null });

  assert.deepEqual(seen, [undefined, "Bearer per-call", undefined]);
});

test("non-2xx responses become PlatformRpcError with the gateway detail", async () => {
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765",
    fetch: async () => ({
      ok: false,
      status: 403,
      async text() {
        return JSON.stringify({ detail: "control-plane methods are local only" });
      },
    }),
  });

  await assert.rejects(
    client.configSet({ key: "model", value: "test" }),
    (error: unknown) => {
      assert.ok(error instanceof PlatformRpcError);
      assert.equal(error.status, 403);
      assert.equal(error.message, "control-plane methods are local only");
      assert.equal(error.detail, "control-plane methods are local only");
      return true;
    },
  );
});

test("the runtime fetch satisfies the injectable transport contract", () => {
  const transport: PlatformFetch = fetch;
  assert.equal(typeof transport, "function");
});
