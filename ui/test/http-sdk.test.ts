// Live consumer for the generated HTTP/JSON-RPC client. The transport is
// mocked: this test proves the generated methods exist, post canonical
// operation names (not gateway implementation names), and return results.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PLATFORM_CLIENT_METHODS,
  PlatformRpcError,
  createPlatformClient,
  type PlatformClientOperation,
  type PlatformFetch,
  type PlatformFetchInit,
} from "../src/platformClient.ts";

interface RecordedCall {
  url: string;
  init: PlatformFetchInit;
  body: { method: string; params: Record<string, unknown> };
}

function recordingFetch(
  results: Record<string, unknown>,
  calls: RecordedCall[],
): PlatformFetch {
  return async (url, init = {}) => {
    const body = JSON.parse(init.body ?? "{}") as {
      method: string;
      params: Record<string, unknown>;
    };
    calls.push({ url, init, body });
    assert.ok(body.method in results, `unexpected operation ${body.method}`);
    return {
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ result: results[body.method] });
      },
    };
  };
}

test("generated client posts exact canonical operations and returns results", async () => {
  const calls: RecordedCall[] = [];
  const results = {
    "session.prompt": { sessionId: "session-a", turnId: "turn-a", accepted: true },
    "permission.evaluate": { effect: "allow", reason: "read-only tool" },
    "tool.list": { tools: [{ name: "read_file", description: "Read a file" }] },
    "plugin.list": { directory: "/tmp/plugins", plugins: [{ id: "acme.reviewer" }] },
  };
  const client = createPlatformClient({
    baseUrl: "http://127.0.0.1:8765/",
    token: "test-token",
    fetch: recordingFetch(results, calls),
  });

  const prompt = await client.sessionPrompt({ sessionId: "session-a", prompt: "hello" });
  const permission = await client.permissionEvaluate({
    operation: "tool.list",
    target: "read_file",
  });
  const tools = await client.toolList();
  const plugins = await client.pluginList({ sessionId: "session-a" });

  assert.deepEqual(prompt, results["session.prompt"]);
  assert.deepEqual(permission, results["permission.evaluate"]);
  assert.deepEqual(tools, results["tool.list"]);
  assert.deepEqual(plugins, results["plugin.list"]);

  assert.deepEqual(
    calls.map((call) => call.body.method),
    ["session.prompt", "permission.evaluate", "tool.list", "plugin.list"],
  );
  for (const implementationName of [
    "prompt.submit",
    "permissions.evaluate",
    "tools.list",
    "platform.plugins",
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
  assert.equal(calls[0]!.body.params.sessionId, "session-a");
  assert.equal(calls[0]!.body.params.prompt, "hello");
  assert.equal(calls[1]!.body.params.operation, "tool.list");
  assert.deepEqual(calls[3]!.body.params, { sessionId: "session-a" });

  for (const call of calls) {
    assert.equal(call.init.method, "POST");
    assert.equal(call.init.headers?.["content-type"], "application/json");
    assert.equal(call.init.headers?.authorization, "Bearer test-token");
  }
});

test("every canonical core operation has a client method", async () => {
  const calls: RecordedCall[] = [];
  const client = createPlatformClient({
    baseUrl: "https://gateway.example",
    fetch: async (url, init = {}) => {
      const body = JSON.parse(init.body ?? "{}") as {
        method: string;
        params: Record<string, unknown>;
      };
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
    const method = PLATFORM_CLIENT_METHODS[operation];
    assert.equal(typeof client[method], "function", `${operation} -> ${method}`);
    const result = await client[method]();
    assert.deepEqual(result, { echoed: operation });
  }

  assert.deepEqual(
    calls.map((call) => call.body.method),
    operations,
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
