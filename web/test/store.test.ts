import { describe, expect, it } from "vitest";
import {
  applyTurnEvent,
  computeDesiredStreams,
  createRuntime,
  extractPairFromHash,
  formatBytes,
  formatRelativeTime,
  formatTokens,
  historySnapshotIsFresh,
  historyToMessages,
  isRunning,
  mergeSession,
  modeDescription,
  modeLabel,
  normalizePairCode,
  normalizeSteerItems,
  shortId,
  titleForSession,
} from "../src/store.ts";
import type { MobileSession, MobileTurnEvent } from "../src/types.ts";

function session(overrides: Partial<MobileSession> = {}): MobileSession {
  return {
    id: "s1",
    title: "Demo",
    kind: "harness",
    agent: "harness",
    status: "active",
    model: "m",
    provider: "p",
    lastActivity: "2026-12-19T10:00:00Z",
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

function event(seq: number, type: string, payload: Record<string, unknown> = {}, turnId = "turn-a"): MobileTurnEvent {
  return { sessionId: "s1", seq, turnId, type, payload: { type, ...payload }, createdAt: null };
}

describe("turn event reducer", () => {
  it("streams text, tool calls, usage and finalizes the canonical done content once", () => {
    const runtime = createRuntime(session());
    runtime.pending = { turnId: null, prompt: "Fix it", messageId: "local-1" };
    runtime.messages.push({ id: "local-1", kind: "user", content: "Fix it", pending: true });

    expect(applyTurnEvent(runtime, event(1, "turn.started")).effects).toContain("transcript");
    expect(runtime.pending).toBeNull();
    expect(runtime.messages[0]).toMatchObject({ kind: "user", pending: false });
    expect(runtime.live?.turnId).toBe("turn-a");

    applyTurnEvent(runtime, event(2, "text", { content: "Hello " }));
    applyTurnEvent(runtime, event(3, "text", { content: "world" }));
    expect(runtime.live?.text).toBe("Hello world");

    applyTurnEvent(runtime, event(4, "tool_call", { id: "c1", tool: "terminal", args: { command: "pytest" } }));
    applyTurnEvent(runtime, event(5, "tool_result", { id: "c1", tool: "terminal", result: "1 failed", isError: false, outcome: "error" }));
    expect(runtime.live?.tools[0]).toMatchObject({ name: "terminal", status: "failed", result: "1 failed" });
    expect(runtime.pausedToolArgs.terminal).toEqual({ command: "pytest" });

    applyTurnEvent(runtime, event(6, "token_usage", { tokens: 40 }));
    expect(runtime.live?.usage.tokens).toBe(40);

    const done = applyTurnEvent(runtime, event(7, "done", {
      status: "completed",
      content: "Hello world — fixed.",
      tokens: 120,
      iterations: 2,
      toolCalls: 1,
    }));
    expect(done.effects).toContain("reconcile");
    expect(runtime.live).toBeNull();
    expect(runtime.session.running).toBe(false);
    const assistant = runtime.messages.find((message) => message.kind === "assistant");
    expect(assistant).toMatchObject({
      content: "Hello world — fixed.",
      status: "completed",
      usage: { tokens: 120, iterations: 2, toolCalls: 1 },
      streaming: false,
    });
    expect((assistant as { tools?: unknown[] }).tools).toHaveLength(1);
  });

  it("deduplicates by monotonic seq", () => {
    const runtime = createRuntime(session());
    expect(applyTurnEvent(runtime, event(3, "text", { content: "a" })).applied).toBe(true);
    expect(applyTurnEvent(runtime, event(3, "text", { content: "a" })).applied).toBe(false);
    expect(applyTurnEvent(runtime, event(2, "text", { content: "old" })).applied).toBe(false);
    expect(runtime.live?.text).toBe("a");
    expect(runtime.cursor).toBe(3);
  });

  it("records cancelled and failed terminals with one clear note", () => {
    const runtime = createRuntime(session());
    applyTurnEvent(runtime, event(1, "turn.started"));
    applyTurnEvent(runtime, event(2, "text", { content: "partial" }));
    applyTurnEvent(runtime, event(3, "done", { status: "cancelled", content: "" }));
    expect(runtime.live).toBeNull();
    expect(runtime.messages.some((message) => message.kind === "assistant" && message.content === "partial" && message.status === "cancelled")).toBe(true);
    expect(runtime.messages.some((message) => message.kind === "system" && message.content === "Turn cancelled.")).toBe(true);
    expect(runtime.messages.filter((message) => message.kind === "system")).toHaveLength(1);

    const failed = createRuntime(session({ id: "s2" }));
    applyTurnEvent(failed, event(1, "turn.started", {}, "turn-b"));
    applyTurnEvent(failed, event(2, "error", { message: "provider timed out" }, "turn-b"));
    expect(failed.live?.error).toBe("provider timed out");
    applyTurnEvent(failed, event(3, "done", { status: "failed", reason: "turn timed out" }, "turn-b"));
    expect(failed.live).toBeNull();
    expect(failed.messages.some((message) => message.kind === "system" && message.level === "error" && message.content === "provider timed out")).toBe(true);
  });

  it("handles external turns without inventing a user message", () => {
    const runtime = createRuntime(session({ running: true, activeTurnId: "turn-x" }));
    expect(runtime.live?.turnId).toBe("turn-x");
    runtime.cursor = 10;
    applyTurnEvent(runtime, event(11, "done", { status: "completed", content: "from the host" }, "turn-x"));
    expect(runtime.messages.filter((message) => message.kind === "user")).toHaveLength(0);
    expect(runtime.messages.some((message) => message.kind === "assistant" && message.content === "from the host")).toBe(true);
  });

  it("tracks queued steering from replay events and ignores malformed items", () => {
    const runtime = createRuntime(session());
    applyTurnEvent(runtime, event(1, "steering.queued", { items: [{ id: "a", text: "focus", retained: false }, { nope: true }] }));
    expect(runtime.steering).toEqual([{ id: "a", text: "focus", retained: false }]);
    expect(normalizeSteerItems("bad")).toEqual([]);
    expect(normalizeSteerItems([{ id: 1, text: "x" }])).toEqual([]);
  });
});

describe("sessions, history, and stream planning", () => {
  it("maps history entries and hides empty ones", () => {
    const messages = historyToMessages([
      { role: "user", content: "hi" },
      { role: "assistant", content: "hello" },
      { role: "system", content: "" },
      { role: "assistant", content: "", tool: "terminal" },
      { role: "tool", content: "output", tool: "file" },
    ]);
    expect(messages.map((message) => message.kind)).toEqual(["user", "assistant", "assistant", "assistant"]);
    expect(messages[2]).toMatchObject({ content: "Used terminal" });
    expect(messages[3]).toMatchObject({ content: "output" });
  });

  it("keeps optimistic running state when a poll snapshot lags", () => {
    const runtime = createRuntime(session());
    runtime.live = { turnId: "live-1", text: "", tools: [], startedAt: 0, status: "working", error: null, usage: {} };
    const merged = mergeSession(runtime, session({ running: false, activeTurnId: null, pendingApprovals: 2 }));
    expect(merged.running).toBe(true);
    expect(merged.activeTurnId).toBe("live-1");
    expect(merged.pendingApprovals).toBe(2);
    expect(isRunning(runtime)).toBe(true);
  });

  it("caps desired streams at two, selected first then live sessions", () => {
    const runtimes = new Map<string, ReturnType<typeof createRuntime>>();
    const a = createRuntime(session({ id: "a", running: true, lastActivity: "2026-12-19T10:00:00Z" }));
    const b = createRuntime(session({ id: "b", running: true, lastActivity: "2026-12-19T11:00:00Z" }));
    const c = createRuntime(session({ id: "c", running: true, lastActivity: "2026-12-19T12:00:00Z" }));
    c.live = { turnId: "t", text: "", tools: [], startedAt: 0, status: "working", error: null, usage: {} };
    const d = createRuntime(session({ id: "d", running: false }));
    runtimes.set("a", a);
    runtimes.set("b", b);
    runtimes.set("c", c);
    runtimes.set("d", d);
    expect(computeDesiredStreams("d", runtimes, 2)).toEqual(["d", "c"]);
    expect(computeDesiredStreams("a", runtimes, 2)).toEqual(["a", "c"]);
    expect(computeDesiredStreams(null, runtimes, 2)).toEqual(["c", "b"]);
  });

  it("only applies reconciled history when the snapshot is at least as new", () => {
    const runtime = createRuntime(session());
    runtime.cursor = 9;
    expect(historySnapshotIsFresh(runtime, 8)).toBe(false);
    expect(historySnapshotIsFresh(runtime, 9)).toBe(true);
    expect(historySnapshotIsFresh(runtime, 10)).toBe(true);
  });
});

describe("formatting + pairing helpers", () => {
  it("normalizes codes, extracts pair fragments, and ignores other hashes", () => {
    expect(normalizePairCode("abcd-efgh jklm")).toBe("ABCDEFGHJKLM");
    expect(extractPairFromHash("#pair=abcd-efgh-jklm")).toBe("ABCDEFGHJKLM");
    expect(extractPairFromHash("#foo=1&pair=TEST%2DCODE")).toBe("TESTCODE");
    expect(extractPairFromHash("#other")).toBeNull();
    expect(extractPairFromHash("")).toBeNull();
  });

  it("formats relative times, tokens, bytes, ids, and mode copy", () => {
    const now = Date.parse("2026-12-19T12:00:00Z");
    expect(formatRelativeTime("2026-12-19T11:59:30Z", now)).toBe("30s ago");
    expect(formatRelativeTime("2026-12-19T11:55:00Z", now)).toBe("5m ago");
    expect(formatRelativeTime("2026-12-19T10:00:00Z", now)).toBe("2h ago");
    expect(formatRelativeTime(null, now)).toBe("");
    expect(formatRelativeTime("2027-01-18T12:00:00Z", now)).toBe("in 30d");
    expect(formatRelativeTime("2026-12-19T12:05:00Z", now)).toBe("in 5m");
    expect(formatTokens(999)).toBe("999");
    expect(formatTokens(12_500)).toBe("12.5k");
    expect(formatTokens(2_000_000)).toBe("2.0M");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KB");
    expect(shortId("abcdef1234567890", 6)).toBe("abcdef");
    expect(modeLabel("sandbox")).toBe("Sandbox");
    expect(modeDescription("sandbox")).toContain("isolated backend");
    expect(titleForSession(session({ title: "" }))).toBe("Untitled session");
    expect(titleForSession(session({ title: "", kind: "resident" }))).toBe("Maki");
  });
});
