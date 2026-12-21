// In-memory mock of the hosted mobile facade for DOM tests.
// Implements the wire shapes + an SSE hub so reconnect/streaming are testable.

import type {
  HistoryEntry,
  MobileApproval,
  MobileMeta,
  MobileSession,
  MobileTurnEvent,
  SteerItem,
} from "../src/types.ts";

export interface RecordedCall {
  method: string;
  path: string;
  body: unknown;
  headers: Record<string, string>;
}

const encoder = new TextEncoder();

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function errorResponse(status: number, detail: unknown): Response {
  return jsonResponse({ detail }, status);
}

export class FakeServer {
  sessions: MobileSession[] = [];
  histories = new Map<string, HistoryEntry[]>();
  events = new Map<string, MobileTurnEvent[]>();
  approvals = new Map<string, MobileApproval[]>();
  steering = new Map<string, SteerItem[]>();
  residentStatus = {
    sessionId: "s-maki",
    name: "Maki",
    paused: false,
    autonomyMode: "ask",
    sharedMemory: true,
    executionMode: "ask",
    model: "test-model",
    provider: "test",
    pendingApprovals: 0,
    turnRunning: false,
  };
  meta: MobileMeta = {
    version: "2.10.12-test",
    principal: "http://",
    authMethod: "device",
    operator: false,
    scopes: ["approve", "chat", "events", "resident:read", "resident:write", "sandbox"],
    device: {
      id: "dev-1",
      principal: "http",
      label: "Test browser",
      scopes: ["approve", "chat", "events", "resident:read", "resident:write", "sandbox"],
      createdAt: "2026-12-19T00:00:00Z",
      lastUsedAt: null,
      revokedAt: null,
      expiresAt: "2027-01-18T00:00:00Z",
    },
    modes: { allowed: ["ask", "sandbox"], default: "ask" },
    sandbox: { ready: true, backend: "docker", state: "ready", reason: "", isolation: "container" },
    workspace: { root: "/host/work" },
    model: { provider: "test", model: "test-model" },
    mcp: [],
  };
  contextChunks: Array<{ id: string; type: string; agent: string; tokens: number; createdAt: string | null; preview: string }> = [];
  contextTokens = 1200;
  contextBudget = 8000;
  contextGoal = "";
  artifacts: Array<Record<string, unknown>> = [];
  calls: RecordedCall[] = [];
  pairCodes = new Set(["ABCDEFGHJKLM", "TESTCODE1234"]);
  validTokens = new Set(["mdc_test_token"]);
  unauthorized = false;
  private streamControllers = new Map<string, Set<ReadableStreamDefaultController<Uint8Array>>>();
  private seq = new Map<string, number>();
  private turnCounter = 0;
  private pendingPrompts = new Map<string, string>();

  activeStreamIds(): string[] {
    return [...this.streamControllers.entries()]
      .filter(([, controllers]) => controllers.size > 0)
      .map(([id]) => id)
      .sort();
  }

  constructor() {
    this.sessions = [
      this.makeSession({ id: "s-maki", title: "Maki", kind: "resident", agent: "maki-life" }),
      this.makeSession({ id: "s-one", title: "Fix the build", kind: "harness", agent: "harness", lastActivity: new Date(Date.now() - 60_000).toISOString() }),
      this.makeSession({ id: "s-two", title: "Research notes", kind: "harness", agent: "harness", lastActivity: new Date(Date.now() - 3_600_000).toISOString() }),
    ];
    this.histories.set("s-one", [
      { role: "user", content: "Fix the failing test" },
      { role: "assistant", content: "I found **one** failing test in `tests/unit.test.ts`." },
    ]);
    this.histories.set("s-two", []);
    this.histories.set("s-maki", []);
  }

  makeSession(overrides: Partial<MobileSession>): MobileSession {
    return {
      id: "s-x",
      title: "Session",
      kind: "harness",
      agent: "harness",
      status: "active",
      model: "test-model",
      provider: "test",
      lastActivity: new Date().toISOString(),
      parentSessionId: null,
      isFork: false,
      executionMode: "ask",
      running: false,
      activeTurnId: null,
      pendingApprovals: 0,
      lastEventSeq: 0,
      queuedSteering: 0,
      ...overrides,
    };
  }

  session(id: string): MobileSession {
    const found = this.sessions.find((item) => item.id === id);
    if (!found) throw new Error(`missing session ${id}`);
    return found;
  }

  private latestSeq(id: string): number {
    return Math.max(this.seq.get(id) ?? 0, ...(this.events.get(id) ?? []).map((event) => event.seq), 0);
  }

  emit(sessionId: string, input: { type: string; turnId?: string; payload?: Record<string, unknown> }): MobileTurnEvent {
    const seq = this.latestSeq(sessionId) + 1;
    this.seq.set(sessionId, seq);
    const event: MobileTurnEvent = {
      sessionId,
      seq,
      turnId: input.turnId ?? "turn-1",
      type: input.type,
      payload: input.payload ?? { type: input.type },
      createdAt: new Date().toISOString(),
    };
    const list = this.events.get(sessionId) ?? [];
    list.push(event);
    this.events.set(sessionId, list);
    const session = this.sessions.find((item) => item.id === sessionId);
    if (session) {
      session.lastEventSeq = seq;
      if (input.type === "turn.started") {
        session.running = true;
        session.activeTurnId = event.turnId;
      }
      if (input.type === "done") {
        session.running = false;
        session.activeTurnId = null;
        const prompt = this.pendingPrompts.get(sessionId);
        const history = this.histories.get(sessionId) ?? [];
        if (prompt) history.push({ role: "user", content: prompt });
        const content = typeof event.payload.content === "string" ? event.payload.content : "";
        const status = String(event.payload.status ?? "completed");
        if (content && status !== "cancelled" && status !== "failed") {
          history.push({ role: "assistant", content });
        }
        this.histories.set(sessionId, history);
        this.pendingPrompts.delete(sessionId);
      }
    }
    const controllers = this.streamControllers.get(sessionId);
    if (controllers) {
      const chunk = encoder.encode(`id: ${seq}\ndata: ${JSON.stringify(event)}\n\n`);
      for (const controller of [...controllers]) {
        try {
          controller.enqueue(chunk);
        } catch {
          controllers.delete(controller);
        }
      }
    }
    return event;
  }

  private authorized(init?: RequestInit): boolean {
    if (this.unauthorized) return false;
    const headers = new Headers(init?.headers);
    const token = (headers.get("authorization") ?? "").replace(/^Bearer\s+/i, "");
    return this.validTokens.has(token);
  }

  private pushStream(sessionId: string, controller: ReadableStreamDefaultController<Uint8Array>, after: number, signal?: AbortSignal | null): void {
    const set = this.streamControllers.get(sessionId) ?? new Set();
    this.streamControllers.set(sessionId, set);
    const replay = (this.events.get(sessionId) ?? []).filter((event) => event.seq > after);
    if (replay.length) {
      controller.enqueue(
        encoder.encode(replay.map((event) => `id: ${event.seq}\ndata: ${JSON.stringify(event)}\n\n`).join("")),
      );
    }
    set.add(controller);
    signal?.addEventListener("abort", () => {
      set.delete(controller);
      try {
        controller.close();
      } catch {
        // already closed
      }
    });
  }

  async fetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
    const isRequest = typeof Request !== "undefined" && input instanceof Request;
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(rawUrl, "http://localhost");
    const path = url.pathname;
    const method = (init.method ?? (isRequest ? (input as Request).method : "GET") ?? "GET").toUpperCase();
    let body: unknown = undefined;
    const rawBody = init.body ?? (isRequest ? await (input as Request).clone().text().catch(() => "") : undefined);
    if (typeof rawBody === "string" && rawBody) {
      try {
        body = JSON.parse(rawBody);
      } catch {
        body = rawBody;
      }
    }
    const headers: Record<string, string> = {};
    new Headers(init.headers ?? (isRequest ? (input as Request).headers : undefined)).forEach((value, key) => {
      headers[key.toLowerCase()] = value;
    });
    this.calls.push({ method, path: path + url.search, body, headers });
    const requestSignal = isRequest ? (input as Request).signal : undefined;

    if (method === "POST" && path === "/api/v1/devices/pair") {
      const payload = (body ?? {}) as { code?: string; label?: string };
      const code = String(payload.code ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "");
      if (!this.pairCodes.has(code)) {
        return errorResponse(404, "pairing code is invalid, used, or expired");
      }
      this.pairCodes.delete(code);
      const token = "mdc_test_token";
      this.validTokens.add(token);
      return jsonResponse({
        device: { ...this.meta.device, label: payload.label ?? "This browser" },
        token,
      });
    }

    if (!this.authorized(init)) {
      return errorResponse(401, "invalid or missing credentials");
    }

    if (method === "GET" && path === "/api/v1/mobile/meta") {
      return jsonResponse(this.meta);
    }
    if (method === "GET" && path === "/api/v1/mobile/sessions") {
      return jsonResponse({
        sessions: this.sessions.map((session) => ({ ...session })),
        residentSessionId: "s-maki",
      });
    }
    if (method === "POST" && path === "/api/v1/mobile/sessions") {
      const payload = (body ?? {}) as { title?: string; executionMode?: string; workspace?: string };
      const mode = payload.executionMode ?? "ask";
      if (mode === "sandbox" && !this.meta.sandbox.ready) {
        return errorResponse(409, {
          type: "sandbox.unavailable",
          message: this.meta.sandbox.reason || "sandbox unavailable",
          reason: this.meta.sandbox.reason,
        });
      }
      if (mode === "full" && !this.meta.operator) {
        return errorResponse(403, "a paired device cannot enable full-mode host authority");
      }
      this.turnCounter += 1;
      const created = this.makeSession({
        id: `s-new-${this.turnCounter}`,
        title: payload.title ?? "",
        executionMode: mode,
        workspaceRoot: payload.workspace,
      });
      this.sessions.unshift(created);
      this.histories.set(created.id, []);
      return jsonResponse({ session: created, sandbox: mode === "sandbox" ? this.meta.sandbox : null }, 201);
    }
    let match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/mode$/.exec(path);
    if (match && method === "POST") {
      const session = this.session(decodeURIComponent(match[1]));
      const mode = String((body as { mode?: string })?.mode ?? "");
      if (mode === "sandbox" && !this.meta.sandbox.ready) {
        return errorResponse(409, { type: "sandbox.unavailable", message: this.meta.sandbox.reason || "sandbox unavailable" });
      }
      if (!this.meta.operator && !this.meta.modes.allowed.includes(mode)) {
        return errorResponse(403, `mode ${mode} is not allowed for this device`);
      }
      session.executionMode = mode;
      return jsonResponse({ session: { ...session }, mode, sandbox: mode === "sandbox" ? this.meta.sandbox : null });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/history$/.exec(path);
    if (match && method === "GET") {
      const id = decodeURIComponent(match[1]);
      const session = this.session(id);
      return jsonResponse({
        session: { ...session },
        history: this.histories.get(id) ?? [],
        cursor: this.latestSeq(id),
      });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/events$/.exec(path);
    if (match && method === "GET") {
      const id = decodeURIComponent(match[1]);
      if (!this.sessions.some((item) => item.id === id)) return errorResponse(404, "session not found");
      const after = Number(url.searchParams.get("after") ?? 0) || 0;
      const signal = init.signal ?? requestSignal;
      const stream = new ReadableStream<Uint8Array>({
        start: (controller) => this.pushStream(id, controller, after, signal),
      });
      return new Response(stream, { status: 200, headers: { "content-type": "text/event-stream" } });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/turns$/.exec(path);
    if (match && method === "POST") {
      const id = decodeURIComponent(match[1]);
      const session = this.session(id);
      this.turnCounter += 1;
      const turnId = `turn-${this.turnCounter}`;
      session.running = true;
      session.activeTurnId = turnId;
      this.pendingPrompts.set(id, String((body as { text?: string })?.text ?? ""));
      return jsonResponse({ sessionId: id, turnId, cursor: this.latestSeq(id) }, 202);
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/cancel$/.exec(path);
    if (match && method === "POST") {
      const id = decodeURIComponent(match[1]);
      const session = this.session(id);
      return jsonResponse({ sessionId: id, cancelled: session.running, turnId: session.activeTurnId });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/steer$/.exec(path);
    if (match && method === "POST") {
      const id = decodeURIComponent(match[1]);
      const item: SteerItem = { id: `steer-${Date.now()}`, text: String((body as { text?: string })?.text ?? "") };
      const items = [...(this.steering.get(id) ?? []), item];
      this.steering.set(id, items);
      return jsonResponse({ queued: true, id: item.id, items });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/steering$/.exec(path);
    if (match && method === "GET") {
      const id = decodeURIComponent(match[1]);
      return jsonResponse({ items: this.steering.get(id) ?? [] });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/steering\/([^/]+)$/.exec(path);
    if (match && method === "DELETE") {
      const id = decodeURIComponent(match[1]);
      const itemId = decodeURIComponent(match[2]);
      const items = (this.steering.get(id) ?? []).filter((item) => item.id !== itemId);
      this.steering.set(id, items);
      return jsonResponse({ removed: true, items });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/context$/.exec(path);
    if (match && method === "GET") {
      const id = decodeURIComponent(match[1]);
      const session = this.session(id);
      return jsonResponse({
        session: { ...session },
        chunks: this.contextChunks,
        totalTokens: this.contextTokens,
        budget: this.contextBudget,
        goal: this.contextGoal,
      });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)\/artifacts$/.exec(path);
    if (match && method === "GET") {
      return jsonResponse({ artifacts: this.artifacts });
    }
    match = /^\/api\/v1\/mobile\/sessions\/([^/]+)$/.exec(path);
    if (match && method === "PATCH") {
      const session = this.session(decodeURIComponent(match[1]));
      session.title = String((body as { title?: string })?.title ?? session.title);
      return jsonResponse({ session: { ...session } });
    }
    if (method === "GET" && path === "/api/v1/mobile/approvals") {
      const sessionId = url.searchParams.get("sessionId");
      const list = sessionId ? (this.approvals.get(sessionId) ?? []) : [...this.approvals.values()].flat();
      return jsonResponse({ approvals: list });
    }
    match = /^\/api\/v1\/mobile\/approvals\/([^/]+)\/resolve$/.exec(path);
    if (match && method === "POST") {
      const requestId = decodeURIComponent(match[1]);
      const payload = body as { sessionId: string; verdict: string; grant?: string };
      const list = this.approvals.get(payload.sessionId) ?? [];
      const index = list.findIndex((item) => item.request_id === requestId);
      if (index === -1) return errorResponse(404, "approval not found");
      if (payload.verdict === "approved") {
        this.approvals.set(payload.sessionId, list.filter((item) => item.request_id !== requestId));
      }
      return jsonResponse({
        approval: { requestId, status: payload.verdict },
        event: { type: "approval.resolved", requestId, sessionId: payload.sessionId, turnId: "turn", status: payload.verdict },
        continuation: payload.verdict === "approved" ? `/api/v1/approvals/${requestId}/resume` : null,
        mobileContinuation: payload.verdict === "approved" ? `/api/v1/mobile/approvals/${requestId}/resume` : null,
      });
    }
    match = /^\/api\/v1\/mobile\/approvals\/([^/]+)\/resume$/.exec(path);
    if (match && method === "POST") {
      const payload = body as { sessionId: string; turnId: string; toolArgs: Record<string, unknown> };
      this.turnCounter += 1;
      const session = this.session(payload.sessionId);
      session.running = true;
      session.activeTurnId = `turn-${this.turnCounter}`;
      return jsonResponse({ sessionId: payload.sessionId, turnId: `turn-${this.turnCounter}`, cursor: this.latestSeq(payload.sessionId) }, 202);
    }
    if (method === "POST" && path === "/api/v1/mobile/resident/prompt") {
      this.turnCounter += 1;
      const turnId = `turn-${this.turnCounter}`;
      this.pendingPrompts.set("s-maki", String((body as { text?: string })?.text ?? ""));
      this.session("s-maki").running = true;
      this.session("s-maki").activeTurnId = turnId;
      return jsonResponse({ sessionId: "s-maki", turnId, cursor: this.latestSeq("s-maki") }, 202);
    }
    if (method === "GET" && path === "/api/v1/mobile/resident/status") {
      return jsonResponse(this.residentStatus);
    }
    return errorResponse(404, `no fake route for ${method} ${path}`);
  }
}
