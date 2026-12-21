// HTTP + SSE client for the narrow mobile facade. No RPC, no host secrets.
// Every request carries the paired device token (or an operator key the user
// explicitly pasted on this tab); tokens never appear in URLs.

import type {
  ArtifactMeta,
  ExecutionMode,
  HistoryEntry,
  MobileApproval,
  MobileApprovalResolveResult,
  MobileContextView,
  MobileMeta,
  MobileResidentStatus,
  MobileSession,
  MobileSessionHistory,
  MobileSessionList,
  MobileTurnAccepted,
  MobileTurnEvent,
  PairResult,
  SteerItem,
} from "./types.ts";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  code: string | null;

  constructor(status: number, message: string, detail: unknown = null, code: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

export class UnauthorizedError extends ApiError {
  constructor(message = "Your session is no longer valid. Pair this device again.") {
    super(401, message, null, "unauthorized");
    this.name = "UnauthorizedError";
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    error instanceof DOMException && error.name === "AbortError"
  ) || (error instanceof Error && error.name === "AbortError");
}

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => (typeof item === "object" && item && "msg" in item ? String((item as { msg: unknown }).msg) : ""))
      .filter(Boolean);
    if (parts.length) return parts.join("; ");
  }
  if (detail && typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === "string" && record.message.trim()) return record.message;
    if (typeof record.reason === "string" && record.reason.trim()) return record.reason;
    if (typeof record.type === "string" && record.type.trim()) return record.type;
  }
  return fallback;
}

async function parseError(response: Response): Promise<ApiError> {
  let detail: unknown = null;
  let text = "";
  try {
    text = await response.text();
    if (text) {
      const parsed: unknown = JSON.parse(text);
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        detail = (parsed as { detail: unknown }).detail;
      } else {
        detail = parsed;
      }
    }
  } catch {
    detail = text || null;
  }
  const fallback = `Request failed (HTTP ${response.status})`;
  const message = detailMessage(detail, fallback);
  if (response.status === 401) {
    return new UnauthorizedError(
      typeof detail === "string" && detail ? "Pairing expired or was revoked. Pair this device again." : message,
    );
  }
  const code =
    detail && typeof detail === "object" && "type" in detail
      ? String((detail as { type: unknown }).type)
      : null;
  return new ApiError(response.status, message, detail, code);
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
  auth?: boolean;
}

export class ApiClient {
  private readonly baseUrl: string;
  private readonly token: () => string | null;

  constructor(token: () => string | null, baseUrl = "") {
    this.token = token;
    this.baseUrl = baseUrl.replace(/\/+$/, "");
  }

  private headers(auth: boolean, hasBody: boolean): Record<string, string> {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (hasBody) headers["Content-Type"] = "application/json";
    if (auth) {
      const credential = this.token();
      if (credential) headers.Authorization = `Bearer ${credential}`;
    }
    return headers;
  }

  async request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const auth = options.auth !== false;
    const hasBody = options.body !== undefined;
    let response: Response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        method: options.method ?? "GET",
        headers: this.headers(auth, hasBody),
        body: hasBody ? JSON.stringify(options.body) : undefined,
        signal: options.signal,
        credentials: "omit",
        cache: "no-store",
      });
    } catch (error) {
      if (isAbortError(error)) throw error;
      throw new ApiError(0, "Can't reach the Machina host. Check the connection and try again.");
    }
    if (!response.ok) throw await parseError(response);
    if (response.status === 204) return undefined as T;
    const text = await response.text();
    if (!text) return undefined as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new ApiError(response.status, "The host returned an unexpected response.");
    }
  }

  // ─── pairing (unauthenticated by necessity) ──────────────────────────────
  pair(code: string, label?: string): Promise<PairResult> {
    return this.request<PairResult>("/api/v1/devices/pair", {
      method: "POST",
      body: { code, ...(label ? { label } : {}) },
      auth: false,
    });
  }

  // ─── mobile facade ───────────────────────────────────────────────────────
  meta(): Promise<MobileMeta> {
    return this.request<MobileMeta>("/api/v1/mobile/meta");
  }

  listSessions(): Promise<MobileSessionList> {
    return this.request<MobileSessionList>("/api/v1/mobile/sessions");
  }

  createSession(input: {
    title?: string;
    executionMode?: ExecutionMode | string;
    workspace?: string;
  }): Promise<{ session: MobileSession; sandbox: { ready: boolean } | null }> {
    return this.request("/api/v1/mobile/sessions", { method: "POST", body: input });
  }

  updateSession(sessionId: string, title: string): Promise<{ session: MobileSession }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      body: { title },
    });
  }

  setMode(
    sessionId: string,
    mode: ExecutionMode | string,
  ): Promise<{ session: MobileSession; mode: string }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/mode`, {
      method: "POST",
      body: { mode },
    });
  }

  history(sessionId: string, limit = 200): Promise<MobileSessionHistory> {
    return this.request(
      `/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/history?limit=${limit}`,
    );
  }

  startTurn(sessionId: string, text: string): Promise<MobileTurnAccepted> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/turns`, {
      method: "POST",
      body: { text },
    });
  }

  residentPrompt(text: string): Promise<MobileTurnAccepted> {
    return this.request("/api/v1/mobile/resident/prompt", { method: "POST", body: { text } });
  }

  residentStatus(): Promise<MobileResidentStatus> {
    return this.request<MobileResidentStatus>("/api/v1/mobile/resident/status");
  }

  cancelTurn(sessionId: string, turnId?: string | null): Promise<{ cancelled: boolean; turnId: string | null }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/cancel`, {
      method: "POST",
      body: turnId ? { turnId } : {},
    });
  }

  steer(sessionId: string, text: string): Promise<{ queued: boolean; id: string; items: SteerItem[] }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/steer`, {
      method: "POST",
      body: { text },
    });
  }

  steering(sessionId: string): Promise<{ items: SteerItem[] }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/steering`);
  }

  removeSteering(sessionId: string, itemId: string): Promise<{ removed: boolean; items: SteerItem[] }> {
    return this.request(
      `/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/steering/${encodeURIComponent(itemId)}`,
      { method: "DELETE" },
    );
  }

  approvals(sessionId?: string): Promise<{ approvals: MobileApproval[] }> {
    const query = sessionId ? `?sessionId=${encodeURIComponent(sessionId)}` : "";
    return this.request(`/api/v1/mobile/approvals${query}`);
  }

  resolveApproval(
    requestId: string,
    input: { sessionId: string; verdict: "approved" | "denied"; grant: "once" | "session" },
  ): Promise<MobileApprovalResolveResult> {
    return this.request(`/api/v1/mobile/approvals/${encodeURIComponent(requestId)}/resolve`, {
      method: "POST",
      body: {
        requestId,
        sessionId: input.sessionId,
        verdict: input.verdict,
        grant: input.grant,
      },
    });
  }

  resumeApproval(
    requestId: string,
    input: { sessionId: string; turnId: string; toolArgs: Record<string, unknown> },
  ): Promise<MobileTurnAccepted> {
    return this.request(`/api/v1/mobile/approvals/${encodeURIComponent(requestId)}/resume`, {
      method: "POST",
      body: { sessionId: input.sessionId, turnId: input.turnId, toolArgs: input.toolArgs },
    });
  }

  context(sessionId: string, limit = 100): Promise<MobileContextView> {
    return this.request<MobileContextView>(
      `/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/context?limit=${limit}`,
    );
  }

  artifacts(sessionId: string, limit = 50): Promise<{ artifacts: ArtifactMeta[] }> {
    return this.request(`/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/artifacts?limit=${limit}`);
  }
}

// ─── SSE parsing + resilient event stream ──────────────────────────────────

export interface SseMessage {
  id: string | null;
  data: string;
}

/** Incremental SSE parser: handles CRLF, multi-line data, comments, and ids. */
export class SseParser {
  private buffer = "";
  private dataLines: string[] = [];
  private id: string | null = null;

  push(chunk: string): SseMessage[] {
    this.buffer += chunk;
    const messages: SseMessage[] = [];
    let newline = this.buffer.indexOf("\n");
    while (newline !== -1) {
      let line = this.buffer.slice(0, newline);
      this.buffer = this.buffer.slice(newline + 1);
      if (line.endsWith("\r")) line = line.slice(0, -1);
      newline = this.buffer.indexOf("\n");
      if (line === "") {
        if (this.dataLines.length) {
          messages.push({ id: this.id, data: this.dataLines.join("\n") });
          this.dataLines = [];
        }
        this.id = null;
        continue;
      }
      if (line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      let value = colon === -1 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "data") this.dataLines.push(value);
      else if (field === "id") this.id = value;
      // event / retry fields are intentionally ignored: every payload is JSON
      // carrying its own `type`.
    }
    return messages;
  }
}

export type StreamState = "connecting" | "live" | "reconnecting" | "error";

export interface StreamHandlers {
  after: number;
  signal: AbortSignal;
  onState(state: StreamState, detail?: string): void;
  onEvent(event: MobileTurnEvent): void;
  onFatal(error: ApiError): void;
  onUnauthorized(): void;
}

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function retryDelay(attempt: number, retryAfterSeconds?: number): number {
  if (retryAfterSeconds && Number.isFinite(retryAfterSeconds)) {
    return Math.min(30_000, Math.max(1000, retryAfterSeconds * 1000));
  }
  const base = Math.min(8000, 800 * 2 ** Math.min(attempt, 4));
  return base + Math.floor(Math.random() * 250);
}

function headerSeconds(response: Response, name: string): number | undefined {
  const raw = response.headers.get(name);
  if (!raw) return undefined;
  const value = Number(raw);
  return Number.isFinite(value) ? value : undefined;
}

/**
 * Follow `/events?after=<cursor>` with reconnect + backoff.
 *
 * Resolves only when the signal aborts or the server returns a fatal status
 * (401/403/404). Every event is de-duplicated by the caller via `seq`.
 */
export async function streamSessionEvents(
  baseUrl: string,
  token: string | null,
  sessionId: string,
  handlers: StreamHandlers,
): Promise<void> {
  const base = baseUrl.replace(/\/+$/, "");
  const url = `${base}/api/v1/mobile/sessions/${encodeURIComponent(sessionId)}/events`;
  let cursor = handlers.after;
  let attempt = 0;
  let first = true;
  while (!handlers.signal.aborted) {
    handlers.onState(first ? "connecting" : "reconnecting");
    let response: Response;
    try {
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      if (token) headers.Authorization = `Bearer ${token}`;
      response = await fetch(`${url}?after=${cursor}`, {
        headers,
        signal: handlers.signal,
        credentials: "omit",
        cache: "no-store",
      });
    } catch (error) {
      if (handlers.signal.aborted || isAbortError(error)) return;
      first = false;
      handlers.onState("reconnecting");
      await abortableSleep(retryDelay(attempt++), handlers.signal);
      continue;
    }
    if (response.status === 401) {
      handlers.onUnauthorized();
      return;
    }
    if (response.status === 403 || response.status === 404) {
      handlers.onFatal(await parseError(response));
      return;
    }
    if (!response.ok) {
      first = false;
      const retryAfter = headerSeconds(response, "Retry-After");
      const detail =
        response.status === 429 ? "Stream limit reached, retrying…" : "Reconnecting…";
      handlers.onState("reconnecting", detail);
      await abortableSleep(retryDelay(attempt++, retryAfter ?? (response.status === 429 ? 5 : undefined)), handlers.signal);
      continue;
    }
    if (!response.body) {
      first = false;
      handlers.onState("reconnecting");
      await abortableSleep(retryDelay(attempt++), handlers.signal);
      continue;
    }
    first = false;
    attempt = 0;
    handlers.onState("live");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const parser = new SseParser();
    let sawEvent = false;
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const text = decoder.decode(value, { stream: true });
        for (const message of parser.push(text)) {
          if (message.data === "[DONE]") continue;
          let parsed: unknown;
          try {
            parsed = JSON.parse(message.data);
          } catch {
            continue;
          }
          if (!parsed || typeof parsed !== "object") continue;
          const event = parsed as MobileTurnEvent;
          if (typeof event.seq === "number" && typeof event.type === "string") {
            cursor = Math.max(cursor, event.seq);
            sawEvent = true;
            attempt = 0;
            handlers.onEvent(event);
          }
        }
      }
    } catch (error) {
      if (handlers.signal.aborted || isAbortError(error)) return;
    }
    if (handlers.signal.aborted) return;
    handlers.onState("reconnecting", sawEvent ? "Reconnecting…" : undefined);
    if (!sawEvent) attempt += 1;
    await abortableSleep(retryDelay(attempt++), handlers.signal);
  }
}

// Keep the history entry type reachable for tests importing from api.ts.
export type { HistoryEntry };
