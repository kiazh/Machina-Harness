import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiClient,
  ApiError,
  SseParser,
  UnauthorizedError,
  streamSessionEvents,
  type StreamState,
} from "../src/api.ts";

describe("SseParser", () => {
  it("handles split chunks, CRLF, comments, multi-line data, and ids", () => {
    const parser = new SseParser();
    expect(parser.push(": heartbeat\r\n\r\nid: 7\r\ndata: {\"a\":")).toEqual([]);
    const out = parser.push("1}\r\n\r\nid: 8\ndata: line1\ndata: line2\n\n");
    expect(out).toEqual([
      { id: "7", data: "{\"a\":1}" },
      { id: "8", data: "line1\nline2" },
    ]);
  });

  it("resets the event id after each dispatched message", () => {
    const parser = new SseParser();
    const first = parser.push("id: 3\ndata: one\n\n");
    const second = parser.push("data: two\n\n");
    expect(first[0].id).toBe("3");
    expect(second[0].id).toBeNull();
  });
});

describe("ApiClient", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends bearer auth on mobile routes but not on pairing", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }));
    const client = new ApiClient(() => "mdc_secret", "");
    await client.pair("ABCD");
    await client.meta();
    expect(calls[0].url).toBe("/api/v1/devices/pair");
    expect((calls[0].init?.headers as Record<string, string>).Authorization).toBeUndefined();
    expect(calls[0].init?.body).toBe(JSON.stringify({ code: "ABCD" }));
    expect(calls[1].url).toBe("/api/v1/mobile/meta");
    expect((calls[1].init?.headers as Record<string, string>).Authorization).toBe("Bearer mdc_secret");
    expect(calls[1].init?.credentials).toBe("omit");
  });

  it("maps 401 to UnauthorizedError and structured detail to ApiError", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/mode")) {
        return new Response(
          JSON.stringify({ detail: { type: "sandbox.unavailable", message: "Docker daemon unreachable", reason: "Docker daemon unreachable" } }),
          { status: 409 },
        );
      }
      return new Response(JSON.stringify({ detail: "invalid or missing credentials" }), { status: 401 });
    }));
    const client = new ApiClient(() => "mdc_x");
    await expect(client.listSessions()).rejects.toBeInstanceOf(UnauthorizedError);
    await client.setMode("s1", "sandbox").catch((error: ApiError) => {
      expect(error.status).toBe(409);
      expect(error.code).toBe("sandbox.unavailable");
      expect(error.message).toBe("Docker daemon unreachable");
    });
    expect.assertions(4);
  });

  it("turns network failures into a clear ApiError", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new TypeError("fetch failed");
    }));
    const client = new ApiClient(() => "mdc_x");
    await expect(client.meta()).rejects.toMatchObject({
      status: 0,
      message: "Can't reach the Machina host. Check the connection and try again.",
    });
  });
});

describe("streamSessionEvents", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("rewinds to the last cursor and reconnects after a dropped stream", async () => {
    vi.useFakeTimers();
    const urls: string[] = [];
    let attempt = 0;
    const encoder = new TextEncoder();
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      urls.push(String(input));
      attempt += 1;
      if (attempt === 1) {
        let pulled = 0;
        const stream = new ReadableStream<Uint8Array>({
          pull(controller) {
            pulled += 1;
            if (pulled === 1) {
              controller.enqueue(encoder.encode('id: 5\ndata: {"sessionId":"s1","seq":5,"turnId":"t","type":"text","payload":{"type":"text","content":"hi"},"createdAt":null}\n\n'));
              return;
            }
            controller.error(new TypeError("connection dropped"));
          },
        });
        return new Response(stream, { status: 200 });
      }
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode('id: 6\ndata: {"sessionId":"s1","seq":6,"turnId":"t","type":"done","payload":{"type":"done","status":"completed"},"createdAt":null}\n\n'));
          controller.close();
        },
      });
      return new Response(stream, { status: 200 });
    }));
    const states: StreamState[] = [];
    const events: number[] = [];
    const controller = new AbortController();
    const run = streamSessionEvents("", "mdc_x", "s1", {
      after: 4,
      signal: controller.signal,
      onState: (state) => states.push(state),
      onEvent: (event) => {
        events.push(event.seq);
        if (event.seq === 6) controller.abort();
      },
      onFatal: () => undefined,
      onUnauthorized: () => undefined,
    });
    await vi.advanceTimersByTimeAsync(20_000);
    await run;
    expect(events).toEqual([5, 6]);
    expect(urls[0]).toBe("/api/v1/mobile/sessions/s1/events?after=4");
    expect(urls[1]).toBe("/api/v1/mobile/sessions/s1/events?after=5");
    expect(states).toContain("live");
    expect(states).toContain("reconnecting");
  });

  it("honors Retry-After on 429 and stops on 403/401", async () => {
    vi.useFakeTimers();
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async () => {
      calls += 1;
      if (calls === 1) return new Response("slow down", { status: 429, headers: { "Retry-After": "3" } });
      return new Response(JSON.stringify({ detail: "missing scope" }), { status: 403 });
    }));
    const states: Array<{ state: StreamState; detail?: string }> = [];
    const fatal: ApiError[] = [];
    const controller = new AbortController();
    const run = streamSessionEvents("", "mdc_x", "s1", {
      after: 0,
      signal: controller.signal,
      onState: (state, detail) => states.push({ state, detail }),
      onEvent: () => undefined,
      onFatal: (error) => {
        fatal.push(error);
        controller.abort();
      },
      onUnauthorized: () => undefined,
    });
    await vi.advanceTimersByTimeAsync(2500);
    expect(calls).toBe(1);
    await vi.advanceTimersByTimeAsync(1200);
    await run;
    expect(calls).toBe(2);
    expect(states.some((entry) => entry.detail === "Stream limit reached, retrying…")).toBe(true);
    expect(fatal[0].status).toBe(403);

    const unauthorized = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
    await streamSessionEvents("", "mdc_x", "s1", {
      after: 0,
      signal: new AbortController().signal,
      onState: () => undefined,
      onEvent: () => undefined,
      onFatal: () => undefined,
      onUnauthorized: unauthorized,
    });
    expect(unauthorized).toHaveBeenCalledOnce();
  });
});
