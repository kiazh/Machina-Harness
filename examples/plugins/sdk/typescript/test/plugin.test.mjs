import assert from "node:assert/strict";
import { Readable } from "node:stream";
import { test } from "node:test";

import { HOOK_EVENTS, Plugin, PluginError } from "../index.js";

function makePlugin() {
  const lines = [];
  const errors = [];
  const plugin = new Plugin({
    output: { write: (chunk) => lines.push(chunk) },
    error: { write: (chunk) => errors.push(chunk) },
  });
  const responses = () => lines.map((line) => JSON.parse(line));
  return { plugin, lines, errors, responses };
}

test("initialize advertises tools and hook subscriptions", async () => {
  const { plugin, responses } = makePlugin();
  plugin.tool(
    "echo",
    "Return text.",
    { type: "object", properties: { text: { type: "string" } } },
    ({ text }) => text,
  );
  plugin.hook("session.start", () => {});

  assert.equal(await plugin.handle({ jsonrpc: "2.0", id: 1, method: "initialize" }), true);

  const [response] = responses();
  assert.equal(response.id, 1);
  assert.deepEqual(response.result.tools, [
    {
      name: "echo",
      description: "Return text.",
      inputSchema: { type: "object", properties: { text: { type: "string" } } },
    },
  ]);
  assert.deepEqual(response.result.hooks, ["session.start"]);
});

test("tools/call returns text and envelopes", async () => {
  const { plugin, responses } = makePlugin();
  plugin.tool("echo", "", { type: "object" }, ({ text }) => text);
  plugin.tool("fail", "", { type: "object" }, () => ({ content: "boom", isError: true }));

  await plugin.handle({
    jsonrpc: "2.0",
    id: 2,
    method: "tools/call",
    params: { name: "echo", arguments: { text: "from the sdk" } },
  });
  await plugin.handle({
    jsonrpc: "2.0",
    id: 3,
    method: "tools/call",
    params: { name: "fail", arguments: {} },
  });

  const [echo, failure] = responses();
  assert.deepEqual(echo.result, { content: "from the sdk" });
  assert.deepEqual(failure.result, { content: "boom", isError: true });
});

test("invalid arguments, unknown tools, and exceptions are reported without stopping", async () => {
  const { plugin, responses } = makePlugin();
  plugin.tool("echo", "", { type: "object" }, ({ text }) => text);
  plugin.tool("boom", "", { type: "object" }, () => {
    throw new Error("kaboom");
  });
  plugin.tool("type", "", { type: "object" }, () => {
    throw new TypeError("text is required");
  });

  await plugin.handle({
    jsonrpc: "2.0",
    id: 4,
    method: "tools/call",
    params: { name: "echo", arguments: [] },
  });
  await plugin.handle({
    jsonrpc: "2.0",
    id: 5,
    method: "tools/call",
    params: { name: "missing", arguments: {} },
  });
  await plugin.handle({
    jsonrpc: "2.0",
    id: 6,
    method: "tools/call",
    params: { name: "boom", arguments: {} },
  });
  await plugin.handle({
    jsonrpc: "2.0",
    id: 7,
    method: "tools/call",
    params: { name: "type", arguments: {} },
  });

  const [argumentsError, unknownTool, failure, typeError] = responses();
  assert.match(argumentsError.error.message, /arguments must be an object/);
  assert.match(unknownTool.error.message, /unknown tool/);
  assert.match(failure.error.message, /Error: kaboom/);
  assert.match(typeError.error.message, /invalid arguments: text is required/);
  assert.equal(await plugin.handle({ jsonrpc: "2.0", id: 8, method: "initialize" }), true);
});

test("hook notifications reach only the subscribed handler", async () => {
  const { plugin, responses } = makePlugin();
  const start = [];
  const end = [];
  plugin.hook("session.start", (payload) => start.push(payload));
  plugin.hook("session.end", (payload) => end.push(payload));

  await plugin.handle({
    jsonrpc: "2.0",
    method: "hook",
    params: { event: "session.start", payload: { sessionId: "s-1" } },
  });
  await plugin.handle({
    jsonrpc: "2.0",
    method: "hook",
    params: { event: "turn.before", payload: { sessionId: "s-1" } },
  });

  assert.deepEqual(start, [{ sessionId: "s-1" }]);
  assert.deepEqual(end, []);
  assert.deepEqual(responses(), []);
});

test("hook registration is limited to the fixed event allowlist", () => {
  const { plugin } = makePlugin();
  assert.deepEqual([...HOOK_EVENTS], ["session.start", "session.end"]);
  assert.throws(() => plugin.hook("turn.before", () => {}), PluginError);
  plugin.hook("session.start", () => {});
  assert.throws(() => plugin.hook("session.start", () => {}), /duplicate hook/);
});

test("tool registration validates names and duplicates", () => {
  const { plugin } = makePlugin();
  assert.throws(() => plugin.tool("Echo", "", {}, () => ""), /lowercase/);
  plugin.tool("echo", "", {}, () => "");
  assert.throws(() => plugin.tool("echo", "", {}, () => ""), /duplicate tool/);
  assert.throws(() => plugin.tool("ok", "", [], () => ""), /schema must be an object/);
});

test("run serves a stream until shutdown", async () => {
  const written = [];
  const plugin = new Plugin({
    input: Readable.from([
      `${JSON.stringify({ jsonrpc: "2.0", id: 10, method: "initialize" })}\n`,
      "not json\n",
      `${JSON.stringify({
        jsonrpc: "2.0",
        id: 11,
        method: "tools/call",
        params: { name: "echo", arguments: { text: "looped" } },
      })}\n`,
      `${JSON.stringify({ jsonrpc: "2.0", method: "shutdown" })}\n`,
      `${JSON.stringify({ jsonrpc: "2.0", id: 12, method: "initialize" })}\n`,
    ]),
    output: { write: (chunk) => written.push(chunk) },
  });
  plugin.tool("echo", "", { type: "object" }, ({ text }) => text);
  plugin.hook("session.end", () => {});

  assert.equal(await plugin.run(), 0);
  const messages = written.map((line) => JSON.parse(line));
  assert.deepEqual(messages.map((message) => message.id), [10, 11]);
  assert.deepEqual(messages[1].result, { content: "looped" });
});
