#!/usr/bin/env python3
"""Generate the dependency-free TypeScript HTTP client for the platform contract.

The client is derived from ``CORE_OPERATION_METHODS``: every core operation gets
exactly one typed method. JSON-RPC operations send their *canonical* operation
name to ``POST /api/v1/rpc``; the gateway resolves canonical names at dispatch.

Two operations have dedicated transports because the generic RPC bridge refuses
turn execution by design:

- ``session.prompt`` consumes SSE from ``POST /api/v1/sessions/{id}/prompt``.
- ``session.interrupt`` calls ``POST /api/v1/sessions/{id}/cancel``.

The output is checked in so JavaScript and TypeScript clients do not need a
Python toolchain. CI verifies it with ``--check``; regenerate after any contract
change:

    python tools/generate_platform_client.py
    python tools/generate_platform_client.py --check
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Final

from machina.platform.contract import CONTRACT_VERSION, CORE_OPERATION_METHODS

ROOT: Final = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT: Final = ROOT / "packages" / "contracts" / "src" / "client.ts"

SSE_OPERATION: Final = "session.prompt"
CANCEL_OPERATION: Final = "session.interrupt"
TRANSPORT_SPECIFIC_OPERATIONS: Final = frozenset({SSE_OPERATION, CANCEL_OPERATION})

_IDENTIFIER: Final = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def method_name(operation: str) -> str:
    """Map a dotted canonical operation to a lowerCamelCase method name.

    ``session.prompt`` -> ``sessionPrompt``. Names are generated, never
    hand-maintained, so adding a core operation cannot silently omit a method.
    """
    parts = operation.split(".")
    name = parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])
    if not _IDENTIFIER.fullmatch(name):
        raise SystemExit(f"cannot derive a TypeScript method name from {operation!r}")
    return name


def client_methods() -> dict[str, str]:
    """Return canonical operation -> generated method, rejecting collisions."""
    methods = {operation: method_name(operation) for operation in CORE_OPERATION_METHODS}
    if len(set(methods.values())) != len(methods):
        raise SystemExit("canonical operations collide after camelCase conversion")
    missing = TRANSPORT_SPECIFIC_OPERATIONS - set(methods)
    if missing:
        raise SystemExit(
            "transport-specific operations are missing from CORE_OPERATION_METHODS: "
            + ", ".join(sorted(missing))
        )
    return dict(sorted(methods.items()))


def _interface_method(operation: str, method: str) -> str:
    if operation == SSE_OPERATION:
        return (
            f"  /** Streams canonical `{operation}` as parsed SSE events. */\n"
            f"  {method}(sessionId: string, promptParams: PlatformParams, "
            f"options?: PlatformRequestOptions): AsyncIterable<PlatformEvent>;"
        )
    if operation == CANCEL_OPERATION:
        return (
            f"  /** Calls canonical `{operation}` through the session cancel route. */\n"
            f"  {method}(sessionId: string, "
            f"options?: PlatformRequestOptions): Promise<PlatformCancelResult>;"
        )
    return (
        f"  /** Calls canonical `{operation}` over POST /api/v1/rpc. */\n"
        f"  {method}<T = unknown>(params?: PlatformParams, "
        f"options?: PlatformRequestOptions): Promise<T>;"
    )


def _implementation_method(operation: str, method: str) -> str:
    if operation == SSE_OPERATION:
        return (
            f"    {method}: async function* (\n"
            f"      sessionId: string,\n"
            f"      promptParams: PlatformParams,\n"
            f"      callOptions: PlatformRequestOptions = {{}},\n"
            f"    ): AsyncGenerator<PlatformEvent> {{\n"
            f"      const response = await send(\n"
            f"        `${{baseUrl}}/api/v1/sessions/${{encodeURIComponent(sessionId)}}/prompt`,\n"
            f"        promptParams,\n"
            f"        callOptions,\n"
            f'        "text/event-stream",\n'
            f"      );\n"
            f"      if (!response.ok) {{\n"
            f"        throw platformError(response.status, await readPayload(response));\n"
            f"      }}\n"
            f"      yield* readSseEvents(response);\n"
            f"    }},"
        )
    if operation == CANCEL_OPERATION:
        return (
            f"    {method}: async (\n"
            f"      sessionId: string,\n"
            f"      callOptions: PlatformRequestOptions = {{}},\n"
            f"    ): Promise<PlatformCancelResult> => {{\n"
            f"      const response = await send(\n"
            f"        `${{baseUrl}}/api/v1/sessions/${{encodeURIComponent(sessionId)}}/cancel`,\n"
            f"        {{}},\n"
            f"        callOptions,\n"
            f"      );\n"
            f"      return (await readJson(response)) as PlatformCancelResult;\n"
            f"    }},"
        )
    return (
        f"    {method}: <T = unknown>(\n"
        f"      params: PlatformParams = {{}},\n"
        f"      callOptions: PlatformRequestOptions = {{}},\n"
        f"    ) => request<T>({json.dumps(operation)}, params, callOptions),"
    )


def render() -> str:
    methods = client_methods()
    operations = json.dumps(list(methods), indent=2)
    method_map = json.dumps(methods, indent=2)
    special_literals = " | ".join(
        json.dumps(operation) for operation in sorted(TRANSPORT_SPECIFIC_OPERATIONS)
    )
    interface_methods = "\n".join(
        _interface_method(operation, method) for operation, method in methods.items()
    )
    implementation_methods = "\n".join(
        _implementation_method(operation, method) for operation, method in methods.items()
    )
    return f"""// Generated by tools/generate_platform_client.py from machina/platform/contract.py.
// Do not edit by hand. Regenerate after any contract change:
//     python tools/generate_platform_client.py
// CI runs the same generator with --check and fails on drift.

/** Canonical contract version this client was generated from. */
export const PLATFORM_CLIENT_CONTRACT_VERSION = {json.dumps(CONTRACT_VERSION)};

/** Canonical operations exposed by this client. */
export const PLATFORM_CLIENT_OPERATIONS = {operations} as const;
export type PlatformClientOperation = (typeof PLATFORM_CLIENT_OPERATIONS)[number];

/** Operations dispatched through POST /api/v1/rpc. */
export type PlatformJsonRpcOperation = Exclude<
  PlatformClientOperation,
  {special_literals}
>;

/** Canonical operation name -> generated client method. */
export const PLATFORM_CLIENT_METHODS = {method_map} as const;
export type PlatformClientMethod = (typeof PLATFORM_CLIENT_METHODS)[PlatformClientOperation];

/** Parameters forwarded to the gateway. Domain shapes live in the contract types. */
export type PlatformParams = Record<string, unknown>;

/** One parsed JSON object from an SSE `data:` frame. */
export type PlatformEvent = Record<string, unknown>;

/** Result of cancelling the active turn for one session. */
export interface PlatformCancelResult {{
  cancelled: boolean;
}}

/** One read from an injectable byte stream. */
export interface PlatformStreamReadResult {{
  done: boolean;
  value?: Uint8Array;
}}

/** Minimal reader shape satisfied by `ReadableStreamDefaultReader<Uint8Array>`. */
export interface PlatformStreamReader {{
  read(): Promise<PlatformStreamReadResult>;
  cancel?(reason?: unknown): Promise<void>;
  releaseLock?(): void;
}}

/** Minimal byte-stream shape satisfied by the standard `ReadableStream`. */
export interface PlatformReadableStream {{
  getReader(): PlatformStreamReader;
}}

/** The only parts of the fetch response this client reads. */
export interface PlatformFetchResponse {{
  readonly ok: boolean;
  readonly status: number;
  text(): Promise<string>;
  /** Present for SSE responses; `sessionPrompt` requires it. */
  readonly body?: PlatformReadableStream | null;
}}

/** Request shape used by the injectable transport. */
export interface PlatformFetchInit {{
  method?: string;
  headers?: Record<string, string>;
  body?: string;
  signal?: AbortSignal;
}}

/** Minimal transport; the global fetch and Node's fetch satisfy it. */
export type PlatformFetch = (
  url: string,
  init?: PlatformFetchInit,
) => Promise<PlatformFetchResponse>;

/** Per-call transport options. */
export interface PlatformRequestOptions {{
  /** Override the client token for this call; null sends no Authorization. */
  token?: string | null;
  /** Caller abort signal forwarded to fetch. */
  signal?: AbortSignal;
  /** Extra headers merged over the client defaults. */
  headers?: Record<string, string>;
}}

/** Client construction options. */
export interface PlatformClientOptions extends PlatformRequestOptions {{
  /** Gateway origin such as "http://127.0.0.1:8765". Defaults to same origin. */
  baseUrl?: string;
  /** Caller-supplied fetch. Defaults to the global fetch when available. */
  fetch?: PlatformFetch;
}}

/** A non-2xx response from the HTTP API or JSON-RPC bridge. */
export class PlatformRpcError extends Error {{
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {{
    super(message);
    this.name = "PlatformRpcError";
    this.status = status;
    this.detail = detail;
  }}
}}

export interface PlatformClient {{
  /** Normalized gateway origin (no trailing slash). */
  readonly baseUrl: string;
  /** Absolute JSON-RPC endpoint: `{{baseUrl}}/api/v1/rpc`. */
  readonly endpoint: string;
  /** Call a JSON-RPC operation by canonical name. */
  request<T = unknown>(
    operation: PlatformJsonRpcOperation,
    params?: PlatformParams,
    options?: PlatformRequestOptions,
  ): Promise<T>;
{interface_methods}
}}

function asRecord(value: unknown): value is Record<string, unknown> {{
  return typeof value === "object" && value !== null && !Array.isArray(value);
}}

async function readPayload(response: PlatformFetchResponse): Promise<unknown> {{
  const raw = await response.text();
  if (!raw) {{
    return undefined;
  }}
  try {{
    return JSON.parse(raw);
  }} catch {{
    return raw;
  }}
}}

function platformError(status: number, payload: unknown): PlatformRpcError {{
  const detail = asRecord(payload) && "detail" in payload ? payload.detail : payload;
  const message =
    typeof detail === "string" && detail
      ? detail
      : `platform request failed with HTTP ${{status}}`;
  return new PlatformRpcError(status, message, detail);
}}

async function readJson(response: PlatformFetchResponse): Promise<unknown> {{
  const payload = await readPayload(response);
  if (!response.ok) {{
    throw platformError(response.status, payload);
  }}
  return payload;
}}

function takeSseFrame(buffer: string): {{ frame: string; rest: string }} | null {{
  const match = /\\r?\\n\\r?\\n/.exec(buffer);
  if (!match) {{
    return null;
  }}
  return {{
    frame: buffer.slice(0, match.index),
    rest: buffer.slice(match.index + match[0].length),
  }};
}}

function sseData(frame: string): string | null {{
  const values: string[] = [];
  for (const line of frame.split(/\\r?\\n/)) {{
    if (!line || line.startsWith(":")) {{
      continue;
    }}
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    if (field !== "data") {{
      continue;
    }}
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) {{
      value = value.slice(1);
    }}
    values.push(value);
  }}
  return values.length ? values.join("\\n") : null;
}}

function parseSseEvent(payload: string): PlatformEvent {{
  let parsed: unknown;
  try {{
    parsed = JSON.parse(payload);
  }} catch {{
    throw new Error(`invalid SSE JSON: ${{payload.slice(0, 200)}}`);
  }}
  if (!asRecord(parsed)) {{
    throw new Error("SSE data must be a JSON object");
  }}
  return parsed;
}}

async function* readSseEvents(
  response: PlatformFetchResponse,
): AsyncGenerator<PlatformEvent> {{
  const body = response.body;
  if (!body || typeof body.getReader !== "function") {{
    throw new Error(
      "platform SSE response body is not streamable; enable streaming fetch for sessionPrompt",
    );
  }}
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {{
    while (true) {{
      const {{ done, value }} = await reader.read();
      if (value) {{
        buffer += decoder.decode(value, {{ stream: true }});
      }}
      let part = takeSseFrame(buffer);
      while (part) {{
        buffer = part.rest;
        const payload = sseData(part.frame);
        if (payload !== null) {{
          if (payload.trim() === "[DONE]") {{
            return;
          }}
          yield parseSseEvent(payload);
        }}
        part = takeSseFrame(buffer);
      }}
      if (done) {{
        break;
      }}
    }}
    buffer += decoder.decode();
    if (buffer.trim()) {{
      const payload = sseData(buffer);
      if (payload !== null && payload.trim() !== "[DONE]") {{
        yield parseSseEvent(payload);
      }}
    }}
  }} finally {{
    try {{
      await reader.cancel?.();
    }} catch {{
      // The consumer already stopped; cancellation is best-effort.
    }}
    reader.releaseLock?.();
  }}
}}

/**
 * Build a client for the canonical core operations.
 *
 * JSON-RPC methods post `{{method: canonicalName, params}}` to `/api/v1/rpc`.
 * `sessionInterrupt` uses the session cancel route, and `sessionPrompt` consumes
 * SSE from the session prompt route. The optional bearer token is sent as
 * `Authorization` only when present.
 */
export function createPlatformClient(options: PlatformClientOptions = {{}}): PlatformClient {{
  const baseUrl = (options.baseUrl ?? "").replace(/\\/+$/, "");
  const endpoint = `${{baseUrl}}/api/v1/rpc`;
  const clientToken = options.token ?? null;
  const clientHeaders = options.headers ?? {{}};
  const clientSignal = options.signal;
  const transport = options.fetch ?? (globalThis.fetch as PlatformFetch | undefined);

  if (typeof transport !== "function") {{
    throw new Error("createPlatformClient requires a fetch implementation");
  }}

  const send = async (
    url: string,
    body: unknown,
    requestOptions: PlatformRequestOptions,
    accept?: string,
  ): Promise<PlatformFetchResponse> => {{
    const token = requestOptions.token === undefined ? clientToken : requestOptions.token;
    const headers: Record<string, string> = {{
      "content-type": "application/json",
      ...(accept ? {{ accept }} : {{}}),
      ...clientHeaders,
      ...requestOptions.headers,
    }};
    if (token) {{
      headers.authorization = `Bearer ${{token}}`;
    }}
    const signal = requestOptions.signal ?? clientSignal;
    return transport(url, {{
      method: "POST",
      headers,
      body: JSON.stringify(body),
      ...(signal ? {{ signal }} : {{}}),
    }});
  }};

  const request = async <T = unknown>(
    operation: PlatformJsonRpcOperation,
    params: PlatformParams = {{}},
    requestOptions: PlatformRequestOptions = {{}},
  ): Promise<T> => {{
    const payload = await readJson(
      await send(endpoint, {{ method: operation, params }}, requestOptions),
    );
    if (asRecord(payload) && "result" in payload) {{
      return payload.result as T;
    }}
    return payload as T;
  }};

  return {{
    baseUrl,
    endpoint,
    request,
{implementation_methods}
  }};
}}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail on drift without writing")
    args = parser.parse_args()
    expected = render()
    if args.check:
        actual = args.output.read_text(encoding="utf-8") if args.output.is_file() else ""
        if actual != expected:
            raise SystemExit(f"{args.output} is stale; run tools/generate_platform_client.py")
        print(f"{args.output} is current")
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(expected, encoding="utf-8")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
