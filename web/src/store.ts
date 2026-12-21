// Pure client state: per-session runtime cache, turn-event reducer, formatting.
// Keeping this module DOM-free makes multi-session + reconnect behavior testable.

import type {
  ArtifactMeta,
  HistoryEntry,
  MobileApproval,
  MobileContextView,
  MobileSession,
  MobileTurnEvent,
  MobileTurnEvent as TurnEvent,
  SteerItem,
} from "./types.ts";

export interface UiToolCall {
  id: string;
  name: string;
  args?: unknown;
  result?: string;
  outcome?: string;
  status: "running" | "done" | "failed" | "paused";
}

export interface UiUsage {
  tokens?: number;
  iterations?: number;
  toolCalls?: number;
}

export interface UiUserMessage {
  id: string;
  kind: "user";
  content: string;
  pending?: boolean;
}

export interface UiAssistantMessage {
  id: string;
  kind: "assistant";
  content: string;
  streaming?: boolean;
  turnId?: string;
  status?: string;
  reason?: string;
  tools?: UiToolCall[];
  usage?: UiUsage;
}

export interface UiSystemMessage {
  id: string;
  kind: "system";
  content: string;
  level: "info" | "warning" | "error";
}

export type UiMessage = UiUserMessage | UiAssistantMessage | UiSystemMessage;

export interface LiveTurn {
  turnId: string;
  text: string;
  tools: UiToolCall[];
  startedAt: number;
  status: "working" | "stopping";
  error: string | null;
  usage: UiUsage;
}

export interface PendingTurn {
  turnId: string | null;
  prompt: string;
  /** Optimistic user message id, when this client sent the turn. */
  messageId: string | null;
}

export type StreamUiState = "idle" | "connecting" | "live" | "reconnecting" | "error";

export interface SessionRuntime {
  session: MobileSession;
  messages: UiMessage[];
  historyLoaded: boolean;
  historyLoading: boolean;
  historyError: string | null;
  cursor: number;
  live: LiveTurn | null;
  pending: PendingTurn | null;
  steering: SteerItem[];
  approvals: MobileApproval[];
  approvalsLoaded: boolean;
  approvalsLoading: boolean;
  approvalsError: string | null;
  approvalBusy: Record<string, boolean>;
  approvalError: string | null;
  pausedToolArgs: Record<string, Record<string, unknown>>;
  streamState: StreamUiState;
  streamDetail: string | null;
  streamError: string | null;
  context: MobileContextView | null;
  contextLoading: boolean;
  contextError: string | null;
  artifacts: ArtifactMeta[] | null;
  artifactsLoading: boolean;
  artifactsError: string | null;
  modeBusy: boolean;
  modeError: string | null;
  draft: string;
  sending: boolean;
  cancelling: boolean;
  error: string | null;
  notice: string | null;
  lastEventAt: number | null;
  needsHistoryReconcile: boolean;
  residentNote?: string | null;
}

export function createRuntime(session: MobileSession): SessionRuntime {
  return {
    session: { ...session },
    messages: [],
    historyLoaded: false,
    historyLoading: false,
    historyError: null,
    cursor: 0,
    live: session.running && session.activeTurnId
      ? {
        turnId: session.activeTurnId,
        text: "",
        tools: [],
        startedAt: Date.now(),
        status: "working",
        error: null,
        usage: {},
      }
      : null,
    pending: null,
    steering: [],
    approvals: [],
    approvalsLoaded: false,
    approvalsLoading: false,
    approvalsError: null,
    approvalBusy: {},
    approvalError: null,
    pausedToolArgs: {},
    streamState: "idle",
    streamDetail: null,
    streamError: null,
    context: null,
    contextLoading: false,
    contextError: null,
    artifacts: null,
    artifactsLoading: false,
    artifactsError: null,
    modeBusy: false,
    modeError: null,
    draft: "",
    sending: false,
    cancelling: false,
    error: null,
    notice: null,
    lastEventAt: null,
    needsHistoryReconcile: false,
    residentNote: null,
  };
}

export function mergeSession(
  runtime: SessionRuntime,
  incoming: MobileSession,
): MobileSession {
  const live = runtime.live;
  const pending = runtime.pending;
  const running = Boolean(incoming.running || live || pending);
  const activeTurnId = running
    ? (live?.turnId ?? incoming.activeTurnId ?? runtime.session.activeTurnId ?? pending?.turnId ?? null)
    : null;
  return {
    ...runtime.session,
    ...incoming,
    running,
    activeTurnId,
    pendingApprovals: incoming.pendingApprovals,
  };
}

export function isRunning(runtime: SessionRuntime): boolean {
  return Boolean(runtime.live || runtime.pending || runtime.session.running);
}

export function historyToMessages(history: HistoryEntry[]): UiMessage[] {
  const out: UiMessage[] = [];
  history.forEach((entry, index) => {
    const content = typeof entry.content === "string" ? entry.content : "";
    const role = String(entry.role ?? "").toLowerCase();
    if (role === "user") {
      if (!content) return;
      out.push({ id: `h-${index}`, kind: "user", content });
      return;
    }
    if (role === "assistant" || role === "tool") {
      const text = content || (entry.tool ? `Used ${entry.tool}` : "");
      if (!text) return;
      out.push({
        id: `h-${index}`,
        kind: "assistant",
        content: text,
        streaming: false,
        tools: entry.tool ? [{ id: `h-tool-${index}`, name: entry.tool, status: "done" }] : [],
      });
      return;
    }
    if (!content) return;
    out.push({
      id: `h-${index}`,
      kind: "system",
      content,
      level: entry.internal ? "info" : "info",
    });
  });
  return out;
}

export function normalizeSteerItems(value: unknown): SteerItem[] {
  if (!Array.isArray(value)) return [];
  const items: SteerItem[] = [];
  for (const raw of value) {
    if (!raw || typeof raw !== "object") continue;
    const record = raw as Record<string, unknown>;
    if (typeof record.id !== "string" || typeof record.text !== "string") continue;
    items.push({
      id: record.id,
      text: record.text,
      retained: record.retained === true,
    });
  }
  return items;
}

export type Effect =
  | "transcript"
  | "composer"
  | "header"
  | "sidebar"
  | "approvals"
  | "steering"
  | "reconcile"
  | "state";

export interface ApplyResult {
  applied: boolean;
  effects: Effect[];
}

function ensureLive(runtime: SessionRuntime, turnId: string): LiveTurn {
  if (!runtime.live) {
    runtime.live = {
      turnId,
      text: "",
      tools: [],
      startedAt: Date.now(),
      status: "working",
      error: null,
      usage: {},
    };
  } else if (turnId && runtime.live.turnId !== turnId) {
    runtime.live.turnId = turnId;
  }
  return runtime.live;
}

function eventTurnId(event: TurnEvent, payload: Record<string, unknown>): string {
  if (typeof payload.turnId === "string" && payload.turnId) return payload.turnId;
  return event.turnId || "";
}

function upsertMessage(runtime: SessionRuntime, message: UiMessage): void {
  const index = runtime.messages.findIndex((item) => item.id === message.id);
  if (index === -1) runtime.messages.push(message);
  else runtime.messages[index] = message;
}

function usageFromPayload(payload: Record<string, unknown>, live: LiveTurn | null): UiUsage {
  const usage: UiUsage = {};
  if (typeof payload.tokens === "number" && Number.isFinite(payload.tokens)) {
    usage.tokens = payload.tokens;
  } else if (live?.usage.tokens) {
    usage.tokens = live.usage.tokens;
  }
  if (typeof payload.iterations === "number") usage.iterations = payload.iterations;
  if (typeof payload.toolCalls === "number") usage.toolCalls = payload.toolCalls;
  return usage;
}

function finishPending(runtime: SessionRuntime, turnId: string): boolean {
  const pending = runtime.pending;
  if (!pending) return false;
  const matches = !pending.turnId || !turnId || pending.turnId === turnId;
  if (!matches) return false;
  if (pending.messageId) {
    const message = runtime.messages.find((item) => item.id === pending.messageId);
    if (message && message.kind === "user") message.pending = false;
  }
  runtime.pending = null;
  return true;
}

/**
 * Apply one replayable SSE event exactly once (dedupe by monotonic `seq`).
 * Mutates `runtime` and returns which UI regions and follow-up reads are stale.
 */
export function applyTurnEvent(
  runtime: SessionRuntime,
  event: MobileTurnEvent,
  now: number = Date.now(),
): ApplyResult {
  if (typeof event.seq !== "number" || event.seq <= runtime.cursor) {
    return { applied: false, effects: [] };
  }
  runtime.cursor = event.seq;
  runtime.lastEventAt = now;
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  const turnId = eventTurnId(event, payload);
  const type = event.type;

  switch (type) {
    case "turn.started": {
      finishPending(runtime, turnId);
      if (!runtime.pending || runtime.pending.turnId !== turnId) {
        if (runtime.pending && runtime.pending.turnId !== turnId) runtime.pending = null;
      }
      runtime.live = {
        turnId,
        text: "",
        tools: [],
        startedAt: now,
        status: "working",
        error: null,
        usage: {},
      };
      runtime.session.running = true;
      runtime.session.activeTurnId = turnId;
      runtime.streamError = null;
      return {
        applied: true,
        effects: ["transcript", "composer", "header", "sidebar", "state"],
      };
    }
    case "text": {
      const live = ensureLive(runtime, turnId);
      live.text += typeof payload.content === "string" ? payload.content : "";
      runtime.session.running = true;
      return { applied: true, effects: ["transcript", "composer"] };
    }
    case "tool_call": {
      const live = ensureLive(runtime, turnId);
      const name = typeof payload.tool === "string" && payload.tool ? payload.tool : "tool";
      const id = typeof payload.id === "string" && payload.id
        ? payload.id
        : `${name}-${live.tools.length + 1}`;
      const args = payload.args;
      if (args && typeof args === "object" && !Array.isArray(args)) {
        runtime.pausedToolArgs[name] = args as Record<string, unknown>;
      }
      const existing = live.tools.find((tool) => tool.id === id);
      if (existing) {
        existing.name = name;
        existing.args = args;
        existing.status = "running";
      } else {
        live.tools.push({ id, name, args, status: "running" });
      }
      runtime.session.running = true;
      return { applied: true, effects: ["transcript", "composer"] };
    }
    case "tool_result": {
      const live = ensureLive(runtime, turnId);
      const name = typeof payload.tool === "string" && payload.tool ? payload.tool : "tool";
      const id = typeof payload.id === "string" && payload.id ? payload.id : "";
      const outcome = typeof payload.outcome === "string" ? payload.outcome : "";
      const isError = payload.isError === true;
      let status: UiToolCall["status"] = "done";
      if (isError || ["error", "failed", "denied", "cancelled"].includes(outcome)) status = "failed";
      else if (outcome.includes("approval") || outcome === "pending") status = "paused";
      let tool = id
        ? live.tools.find((item) => item.id === id)
        : undefined;
      if (!tool) {
        tool = [...live.tools].reverse().find((item) => item.name === name && item.status === "running");
      }
      if (!tool) {
        tool = { id: id || `${name}-${live.tools.length + 1}`, name, status };
        live.tools.push(tool);
      }
      tool.result = typeof payload.result === "string" ? payload.result : String(payload.result ?? "");
      tool.outcome = outcome;
      tool.status = status;
      return { applied: true, effects: ["transcript"] };
    }
    case "token_usage": {
      const live = ensureLive(runtime, turnId);
      if (typeof payload.tokens === "number") {
        live.usage.tokens = (live.usage.tokens ?? 0) + payload.tokens;
      }
      return { applied: true, effects: ["transcript"] };
    }
    case "needs_approval": {
      ensureLive(runtime, turnId);
      return { applied: true, effects: ["approvals", "transcript"] };
    }
    case "steering.queued": {
      if (Array.isArray(payload.items)) {
        runtime.steering = normalizeSteerItems(payload.items);
        return { applied: true, effects: ["composer", "steering"] };
      }
      return { applied: true, effects: ["steering"] };
    }
    case "error": {
      const live = ensureLive(runtime, turnId);
      live.error = typeof payload.message === "string" && payload.message
        ? payload.message
        : "The turn failed.";
      return { applied: true, effects: ["transcript", "composer"] };
    }
    case "turn.ownership_lost": {
      const live = ensureLive(runtime, turnId);
      live.error = "Turn ownership moved to another worker; this stream stopped.";
      return { applied: true, effects: ["transcript", "composer"] };
    }
    case "turn.cleanup_pending": {
      const live = ensureLive(runtime, turnId);
      live.error = "Cleanup is pending; the host will reconcile this turn.";
      return { applied: true, effects: ["transcript", "composer"] };
    }
    case "done": {
      const status = typeof payload.status === "string" && payload.status ? payload.status : "completed";
      const live = runtime.live;
      const liveMatches = !live || !turnId || live.turnId === turnId;
      finishPending(runtime, turnId);
      const finalText = typeof payload.content === "string" && payload.content
        ? payload.content
        : (live && liveMatches ? live.text : "");
      const tools = live && liveMatches
        ? live.tools.map((tool) => ({
          ...tool,
          status: tool.status === "running"
            ? (status === "completed" ? "done" as const : "failed" as const)
            : tool.status,
        }))
        : [];
      const usage = usageFromPayload(payload, live && liveMatches ? live : null);
      const reason = typeof payload.reason === "string" ? payload.reason : "";
      if (liveMatches) runtime.live = null;
      if (status === "completed") {
        if (finalText || tools.length) {
          upsertMessage(runtime, {
            id: `turn-${turnId || runtime.cursor}`,
            kind: "assistant",
            content: finalText,
            streaming: false,
            turnId,
            status,
            tools,
            usage,
          });
        }
      } else if (status === "cancelled") {
        if (finalText) {
          upsertMessage(runtime, {
            id: `turn-${turnId || runtime.cursor}`,
            kind: "assistant",
            content: finalText,
            streaming: false,
            turnId,
            status,
            tools,
            usage,
          });
        }
        upsertMessage(runtime, {
          id: `sys-${turnId || runtime.cursor}`,
          kind: "system",
          content: "Turn cancelled.",
          level: "info",
        });
      } else if (status === "failed") {
        if (finalText) {
          upsertMessage(runtime, {
            id: `turn-${turnId || runtime.cursor}`,
            kind: "assistant",
            content: finalText,
            streaming: false,
            turnId,
            status,
            reason,
            tools,
            usage,
          });
        }
        upsertMessage(runtime, {
          id: `sys-${turnId || runtime.cursor}`,
          kind: "system",
          content: (live && liveMatches && live.error) || reason || "The turn failed.",
          level: "error",
        });
      } else {
        if (finalText) {
          upsertMessage(runtime, {
            id: `turn-${turnId || runtime.cursor}`,
            kind: "assistant",
            content: finalText,
            streaming: false,
            turnId,
            status,
            reason,
            tools,
            usage,
          });
        }
        upsertMessage(runtime, {
          id: `sys-${turnId || runtime.cursor}`,
          kind: "system",
          content: reason || (status === "aborted" ? "Turn interrupted before completion." : `Turn ended: ${status}`),
          level: "warning",
        });
      }
      runtime.session.running = false;
      runtime.session.activeTurnId = null;
      runtime.session.lastEventSeq = Math.max(runtime.session.lastEventSeq ?? 0, event.seq);
      runtime.session.pendingApprovals = runtime.session.pendingApprovals ?? 0;
      runtime.steering = [];
      runtime.needsHistoryReconcile = true;
      runtime.error = null;
      return {
        applied: true,
        effects: [
          "transcript",
          "composer",
          "header",
          "sidebar",
          "approvals",
          "steering",
          "reconcile",
          "state",
        ],
      };
    }
    case "approval.resolved":
      return { applied: true, effects: ["approvals"] };
    default:
      return { applied: true, effects: [] };
  }
}

/** At most `max` SSE streams per device: selected first, then live sessions. */
export function computeDesiredStreams(
  selectedId: string | null,
  runtimes: Map<string, SessionRuntime>,
  max = 2,
): string[] {
  const desired: string[] = [];
  if (selectedId && runtimes.has(selectedId)) desired.push(selectedId);
  const running = [...runtimes.values()]
    .filter((runtime) => runtime.session.id !== selectedId && isRunning(runtime))
    .sort((a, b) => {
      const aTime = Date.parse(a.session.lastActivity ?? "") || a.lastEventAt || 0;
      const bTime = Date.parse(b.session.lastActivity ?? "") || b.lastEventAt || 0;
      return bTime - aTime;
    });
  for (const runtime of running) {
    if (desired.length >= max) break;
    desired.push(runtime.session.id);
  }
  return desired.slice(0, Math.max(1, max));
}

/** A finished turn only replaces local messages if the snapshot is at least as new. */
export function historySnapshotIsFresh(runtime: SessionRuntime, snapshotCursor: number): boolean {
  return snapshotCursor >= runtime.cursor;
}

// ─── formatting helpers ────────────────────────────────────────────────────

export function titleForSession(session: MobileSession): string {
  const title = (session.title || "").trim();
  if (title) return title;
  return session.kind === "resident" ? "Maki" : "Untitled session";
}

export function modeLabel(mode: string): string {
  switch ((mode || "ask").toLowerCase()) {
    case "workspace":
      return "Workspace";
    case "sandbox":
      return "Sandbox";
    case "full":
      return "Full host";
    default:
      return "Ask";
  }
}

export function modeDescription(mode: string): string {
  switch ((mode || "ask").toLowerCase()) {
    case "workspace":
      return "Routine project edits run without asking; sensitive actions still need approval.";
    case "sandbox":
      return "Commands run inside an isolated backend with no host fallback.";
    case "full":
      return "No-approval host authority for this session, including credentials and destructive actions.";
    default:
      return "The agent asks before sensitive actions.";
  }
}

export function formatRelativeTime(value: string | null | undefined, now: number = Date.now()): string {
  if (!value) return "";
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return "";
  const diff = time - now;
  if (diff > 0) {
    const ahead = Math.floor(diff / 1000);
    if (ahead < 60) return "in under a minute";
    const aheadMinutes = Math.floor(ahead / 60);
    if (aheadMinutes < 60) return `in ${aheadMinutes}m`;
    const aheadHours = Math.floor(aheadMinutes / 60);
    if (aheadHours < 24) return `in ${aheadHours}h`;
    return `in ${Math.floor(aheadHours / 24)}d`;
  }
  const seconds = Math.floor(Math.max(0, -diff) / 1000);
  if (seconds < 10) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days <= 7) return `${days}d ago`;
  try {
    return new Date(time).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  } catch {
    return `${days}d ago`;
  }
}

export function formatClockTime(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return "";
  const date = typeof value === "number" ? new Date(value < 10_000_000_000 ? value * 1000 : value) : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

export function formatTokens(value: number | null | undefined): string {
  const count = Number(value ?? 0);
  if (!Number.isFinite(count)) return "0";
  if (Math.abs(count) >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (Math.abs(count) >= 10_000) return `${(count / 1000).toFixed(1)}k`;
  return Math.round(count).toLocaleString();
}

export function formatBytes(value: number | null | undefined): string {
  const bytes = Number(value ?? 0);
  if (!Number.isFinite(bytes) || bytes < 1024) return `${Math.max(0, Math.round(bytes || 0))} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatDuration(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${seconds % 60}s`;
}

export function shortId(value: string | null | undefined, length = 8): string {
  const text = String(value ?? "");
  return text.length > length ? text.slice(0, length) : text;
}

export function normalizePairCode(raw: string): string {
  return String(raw ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

export function extractPairFromHash(hash: string): string | null {
  const cleaned = String(hash ?? "").replace(/^#/, "");
  if (!cleaned) return null;
  for (const part of cleaned.split("&")) {
    const [key, ...rest] = part.split("=");
    if (key !== "pair") continue;
    let value = rest.join("=");
    try {
      value = decodeURIComponent(value);
    } catch {
      // Keep the raw fragment if percent-decoding fails.
    }
    const normalized = normalizePairCode(value);
    return normalized || null;
  }
  return null;
}

export function isTerminalStatus(status: string | null | undefined): boolean {
  return ["completed", "failed", "cancelled", "aborted"].includes(String(status ?? ""));
}
