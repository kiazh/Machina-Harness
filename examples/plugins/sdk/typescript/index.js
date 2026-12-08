/**
 * Minimal Machina plugin SDK for Node/TypeScript.
 *
 * The host owns the JSON-RPC transport, capability checks, environment
 * scrubbing, and the approval boundary. A plugin only declares tools and
 * optional observational hook subscriptions. Keep stdout for protocol
 * messages; write debug output to stderr.
 */

import { createInterface } from "node:readline";

/** Lifecycle events the host may send. Hooks are observational only. */
export const HOOK_EVENTS = Object.freeze(["session.start", "session.end"]);

const TOOL_NAME = /^[a-z][a-z0-9_]{0,63}$/;
const MAX_ERROR_CHARS = 500;

export class PluginError extends Error {
  constructor(message) {
    super(message);
    this.name = "PluginError";
  }
}

/**
 * Line-delimited JSON-RPC plugin loop with declared tools and hooks.
 *
 * @example
 * const plugin = new Plugin();
 * plugin.tool("echo", "Return text.", { type: "object" }, ({ text }) => text);
 * plugin.hook("session.start", ({ sessionId }) => console.error(sessionId));
 * await plugin.run();
 */
export class Plugin {
  #tools = new Map();
  #hooks = new Map();
  #input;
  #output;
  #error;

  constructor({ input = process.stdin, output = process.stdout, error = process.stderr } = {}) {
    this.#input = input;
    this.#output = output;
    this.#error = error;
  }

  /**
   * Register one tool. The handler returns text or `{ content, isError }`.
   * Handlers may be synchronous or asynchronous.
   */
  tool(name, description = "", schema = { type: "object" }, handler) {
    if (typeof name !== "string" || !TOOL_NAME.test(name)) {
      throw new PluginError(
        "tool name must start with a lowercase letter and use only a-z, 0-9, or _",
      );
    }
    if (this.#tools.has(name)) {
      throw new PluginError(`duplicate tool: ${name}`);
    }
    if (typeof handler !== "function") {
      throw new PluginError(`tool handler must be a function: ${name}`);
    }
    if (schema === null || typeof schema !== "object" || Array.isArray(schema)) {
      throw new PluginError(`tool schema must be an object: ${name}`);
    }
    this.#tools.set(name, {
      name,
      description: String(description ?? ""),
      inputSchema: schema,
      handler,
    });
    return this;
  }

  /** Subscribe one handler to a fixed lifecycle event. */
  hook(event, handler) {
    if (!HOOK_EVENTS.includes(event)) {
      throw new PluginError(`unknown hook: ${event}`);
    }
    if (this.#hooks.has(event)) {
      throw new PluginError(`duplicate hook: ${event}`);
    }
    if (typeof handler !== "function") {
      throw new PluginError(`hook handler must be a function: ${event}`);
    }
    this.#hooks.set(event, handler);
    return this;
  }

  #send(payload) {
    this.#output.write(`${JSON.stringify(payload)}\n`);
  }

  #sendError(requestId, message) {
    this.#send({
      jsonrpc: "2.0",
      id: requestId,
      error: { code: -32000, message: String(message).slice(0, MAX_ERROR_CHARS) },
    });
  }

  #logHookFailure(event, error) {
    const detail = error instanceof Error ? error.message : String(error);
    this.#error.write(`hook ${event} failed: ${detail}\n`);
  }

  /**
   * Handle one request or notification. Returns false when the process should
   * stop. Hook handlers are dispatched without blocking protocol messages.
   */
  async handle(message) {
    if (message === null || typeof message !== "object" || Array.isArray(message)) {
      return true;
    }
    const method = message.method;
    const requestId = message.id ?? null;
    const params =
      message.params !== null && typeof message.params === "object" && !Array.isArray(message.params)
        ? message.params
        : {};

    if (method === "initialize") {
      const result = {
        tools: [...this.#tools.values()].map(({ handler: _handler, ...tool }) => tool),
      };
      if (this.#hooks.size > 0) {
        result.hooks = [...this.#hooks.keys()];
      }
      this.#send({ jsonrpc: "2.0", id: requestId, result });
      return true;
    }

    if (method === "shutdown") {
      return false;
    }

    if (method === "hook") {
      const event = params.event;
      const handler = this.#hooks.get(event);
      if (handler) {
        try {
          const pending = handler(params.payload ?? {}, event);
          if (pending !== null && typeof pending === "object" && typeof pending.then === "function") {
            pending.catch((error) => this.#logHookFailure(event, error));
          }
        } catch (error) {
          this.#logHookFailure(event, error);
        }
      }
      return true;
    }

    if (method !== "tools/call") {
      if (requestId !== null) {
        this.#sendError(requestId, `unknown method: ${JSON.stringify(method)}`);
      }
      return true;
    }

    const name = String(params.name ?? "");
    const tool = this.#tools.get(name);
    if (tool === undefined) {
      this.#sendError(requestId, `unknown tool: ${JSON.stringify(params.name)}`);
      return true;
    }
    const argumentsValue = params.arguments ?? {};
    if (
      argumentsValue === null ||
      typeof argumentsValue !== "object" ||
      Array.isArray(argumentsValue)
    ) {
      this.#sendError(requestId, "arguments must be an object");
      return true;
    }

    let value;
    try {
      value = await tool.handler(argumentsValue);
    } catch (error) {
      if (error instanceof TypeError) {
        this.#sendError(requestId, `invalid arguments: ${error.message}`);
      } else {
        const detail = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
        this.#sendError(requestId, detail);
      }
      return true;
    }

    const isEnvelope =
      value !== null &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.prototype.hasOwnProperty.call(value, "content");
    const result = isEnvelope
      ? { content: String(value.content ?? ""), isError: Boolean(value.isError ?? false) }
      : { content: String(value) };
    this.#send({ jsonrpc: "2.0", id: requestId, result });
    return true;
  }

  /** Serve stdin until EOF or shutdown; writes JSON responses to stdout. */
  async run() {
    const lines = createInterface({ input: this.#input, crlfDelay: Infinity });
    try {
      for await (const line of lines) {
        if (!line.trim()) {
          continue;
        }
        let message;
        try {
          message = JSON.parse(line);
        } catch {
          continue;
        }
        if (!(await this.handle(message))) {
          return 0;
        }
      }
      return 0;
    } finally {
      lines.close();
    }
  }
}

/** CLI helper: `await main(plugin)`. */
export async function main(plugin) {
  return plugin.run();
}
