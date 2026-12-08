#!/usr/bin/env node
/**
 * Minimal Machina plugin using the Node/TypeScript SDK.
 *
 * The host sends initialize, tools/call, hook notifications, and shutdown.
 * This plugin declares `tools` and `hooks`; hooks are observational and grant
 * no execution authority. Debug output goes to stderr, never stdout.
 */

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
  ({ text }) => {
    if (typeof text !== "string") {
      throw new TypeError("text must be a string");
    }
    return text;
  },
);

plugin.hook("session.start", ({ sessionId }) => {
  process.stderr.write(`session.start ${sessionId}\n`);
});

plugin.hook("session.end", ({ sessionId }) => {
  process.stderr.write(`session.end ${sessionId}\n`);
});

await plugin.run();
