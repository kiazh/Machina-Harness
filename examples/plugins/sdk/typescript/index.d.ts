/**
 * Type definitions for the Machina Node/TypeScript plugin SDK.
 *
 * Runtime is plain ESM (`index.js`), so TypeScript users need no build step:
 * import the JavaScript entrypoint and keep these types alongside it.
 */

export type HookEvent = "session.start" | "session.end";

export declare const HOOK_EVENTS: readonly HookEvent[];

export interface ToolSchema {
  type?: string;
  properties?: Record<string, unknown>;
  required?: string[];
  additionalProperties?: boolean;
  [key: string]: unknown;
}

export interface ToolResult {
  content: string;
  isError?: boolean;
}

export type ToolArguments = Record<string, unknown>;

export type ToolHandler = (
  args: ToolArguments,
) => string | ToolResult | Promise<string | ToolResult>;

export type HookHandler = (
  payload: Record<string, unknown>,
  event: HookEvent,
) => void | Promise<void>;

export interface HookPayload {
  sessionId: string;
  agentId?: string;
  title?: string;
  deleted?: boolean;
  [key: string]: unknown;
}

export interface Writable {
  write(chunk: string): unknown;
}

export interface Readable {
  [Symbol.asyncIterator](): AsyncIterator<string | Uint8Array>;
}

export interface PluginOptions {
  input?: Readable;
  output?: Writable;
  error?: Writable;
}

export declare class PluginError extends Error {}

export declare class Plugin {
  constructor(options?: PluginOptions);
  tool(
    name: string,
    description?: string,
    schema?: ToolSchema,
    handler?: ToolHandler,
  ): this;
  hook(event: HookEvent, handler: HookHandler): this;
  handle(message: unknown): Promise<boolean>;
  run(): Promise<number>;
}

export declare function main(plugin: Plugin): Promise<number>;
