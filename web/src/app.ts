// Hosted Machina web client controller.
//
// One DOM shell with region renderers fed by per-session runtimes. Streams are
// capped client-side to the server's per-device budget (selected session +
// live background sessions); switching sessions never drops cached state, and
// reconnect uses the persisted event cursor (`seq`).

import {
  ApiClient,
  ApiError,
  UnauthorizedError,
  isAbortError,
  streamSessionEvents,
} from "./api.ts";
import { brandMark, icon } from "./icons.ts";
import { appendInline, renderMarkdown } from "./markdown.ts";
import {
  applyTurnEvent,
  computeDesiredStreams,
  createRuntime,
  extractPairFromHash,
  formatBytes,
  formatClockTime,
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
  type SessionRuntime,
  type UiMessage,
  type UiToolCall,
} from "./store.ts";
import type {
  MobileApproval,
  MobileMeta,
  MobileResidentStatus,
  MobileSession,
  MobileTurnEvent,
} from "./types.ts";

type Child = Node | string | number | null | undefined | false | Child[];

function appendChildren(parent: Node, children: Child[]): void {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      appendChildren(parent, child as Child[]);
    } else if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }
}

function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props?: Record<string, unknown> | null,
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  if (props) {
    for (const [key, raw] of Object.entries(props)) {
      if (raw === null || raw === undefined) continue;
      if (key === "class") {
        el.className = String(raw);
        continue;
      }
      if (key === "text") {
        el.textContent = String(raw);
        continue;
      }
      if (key === "dataset" && typeof raw === "object") {
        Object.assign(el.dataset, raw as Record<string, string>);
        continue;
      }
      if (key === "on" && typeof raw === "object") {
        for (const [eventName, handler] of Object.entries(raw as Record<string, EventListener>)) {
          el.addEventListener(eventName, handler);
        }
        continue;
      }
      if (key === "for") {
        el.setAttribute("for", String(raw));
        continue;
      }
      if (key === "aria" && typeof raw === "object") {
        for (const [name, value] of Object.entries(raw as Record<string, unknown>)) {
          if (value === null || value === undefined) continue;
          el.setAttribute(`aria-${name}`, String(value));
        }
        continue;
      }
      if (key.startsWith("aria-") || key.startsWith("data-") || key === "role") {
        el.setAttribute(key, raw === true ? "" : raw === false ? "false" : String(raw));
        continue;
      }
      if (raw === true) {
        if (key in el && typeof (el as unknown as Record<string, unknown>)[key] === "boolean") {
          (el as unknown as Record<string, unknown>)[key] = true;
        } else {
          el.setAttribute(key, "");
        }
        continue;
      }
      if (raw === false) {
        if (key in el && typeof (el as unknown as Record<string, unknown>)[key] === "boolean") {
          (el as unknown as Record<string, unknown>)[key] = false;
        }
        continue;
      }
      if (key in el) {
        const current = (el as unknown as Record<string, unknown>)[key];
        if (typeof current !== "function" && typeof current !== "object") {
          try {
            (el as unknown as Record<string, unknown>)[key] = raw;
            continue;
          } catch {
            // Fall back to an attribute below.
          }
        }
      }
      el.setAttribute(key, String(raw));
    }
  }
  appendChildren(el, children);
  return el;
}

function safeStorage(kind: "local" | "session"): Storage | null {
  try {
    return kind === "local" ? window.localStorage : window.sessionStorage;
  } catch {
    return null;
  }
}

/** Pairing token lives in localStorage; operator keys only for this tab. */
export class TokenStore {
  private readonly local: Storage | null;
  private readonly session: Storage | null;
  private readonly localKey = "machina.web.token.v1";
  private readonly sessionKey = "machina.web.operator.v1";
  private memoryPair: string | null = null;
  private memoryOperator: string | null = null;

  constructor(local: Storage | null = safeStorage("local"), session: Storage | null = safeStorage("session")) {
    this.local = local;
    this.session = session;
  }

  get pairToken(): string | null {
    try {
      return this.local?.getItem(this.localKey) ?? this.memoryPair;
    } catch {
      return this.memoryPair;
    }
  }

  get operatorKey(): string | null {
    try {
      return this.session?.getItem(this.sessionKey) ?? this.memoryOperator;
    } catch {
      return this.memoryOperator;
    }
  }

  get token(): string | null {
    return this.pairToken || this.operatorKey;
  }

  setPairToken(token: string): void {
    this.memoryPair = token;
    try {
      this.local?.setItem(this.localKey, token);
    } catch {
      // Private-mode storage failures keep the in-memory token for this tab.
    }
  }

  setOperatorKey(key: string): void {
    this.memoryOperator = key;
    try {
      this.session?.setItem(this.sessionKey, key);
    } catch {
      // ignore
    }
  }

  clear(): void {
    this.memoryPair = null;
    this.memoryOperator = null;
    try {
      this.local?.removeItem(this.localKey);
      this.session?.removeItem(this.sessionKey);
    } catch {
      // ignore
    }
  }
}

type AuthState = "booting" | "unauthenticated" | "authenticated";
type ViewName = "workspace" | "settings";
type Region =
  | "auth"
  | "sidebar"
  | "newSession"
  | "header"
  | "transcript"
  | "approvals"
  | "composer"
  | "inspector"
  | "settings"
  | "banner";

interface StreamHandle {
  controller: AbortController;
}

const SELECTED_KEY = "machina.web.session.v1";
const THEME_KEY = "machina.web.theme.v1";
const MAX_STREAMS = 2;
const POLL_MS = 5000;

function isCompactSidebar(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(max-width: 1099px)").matches;
}

function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function operationLabel(operation: string): string {
  const labels: Record<string, string> = {
    "process.exec": "Run a command",
    "file.write": "Write a file",
    "file.read": "Read a file",
    "network.fetch": "Fetch a URL",
    "tool.mcp_call": "Call an MCP tool",
  };
  return labels[operation] ?? operation.replace(/^tool\./, "").replace(/[._]/g, " ");
}

function toolStatusText(tool: UiToolCall): string {
  switch (tool.status) {
    case "running":
      return "Running";
    case "failed":
      return "Failed";
    case "paused":
      return "Needs approval";
    default:
      return tool.outcome ? `Done · ${tool.outcome}` : "Done";
  }
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.message || fallback;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

function codePointPreview(value: unknown): string {
  if (value === undefined) return "";
  try {
    return typeof value === "string" ? value : JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export class MachinaApp {
  private readonly root: HTMLElement;
  private readonly baseUrl: string;
  private readonly tokenStore: TokenStore;
  private readonly api: ApiClient;
  private readonly storage: Storage | null;

  private authState: AuthState = "booting";
  private authCode = "";
  private authKey = "";
  private authError: string | null = null;
  private authNotice: string | null = null;
  private authBusy = false;
  private authStatus = "";
  private savedSelectedId: string | null = null;
  private themePreference: "auto" | "light" | "dark" = "auto";

  private meta: MobileMeta | null = null;
  private metaError: string | null = null;
  private sessions: MobileSession[] = [];
  private residentSessionId: string | null = null;
  private residentStatus: MobileResidentStatus | null = null;
  private runtimes = new Map<string, SessionRuntime>();
  private selectedId: string | null = null;
  private view: ViewName = "workspace";
  private sessionsLoaded = false;
  private sessionsLoading = false;
  private globalError: string | null = null;
  private online = true;

  private sidebarOpen = false;
  private inspectorOpen = false;
  private newSessionOpen = false;
  private newSessionTitle = "";
  private newSessionWorkspace = "";
  private newSessionMode: string = "ask";
  private newSessionBusy = false;
  private newSessionError: string | null = null;

  private streams = new Map<string, StreamHandle>();
  private dirty = new Set<Region>();
  private frameHandle: number | null = null;
  private pollHandle: number | null = null;
  private pendingTimers = new Set<number>();
  private forceScroll = false;
  private resizeListener: (() => void) | null = null;
  private mediaListener: ((event: MediaQueryListEvent) => void) | null = null;
  private themeMedia: MediaQueryList | null = null;
  private disposed = false;

  // Auth layer refs
  private authLayer!: HTMLDivElement;
  private authCodeForm!: HTMLFormElement;
  private authCodeInput!: HTMLInputElement;
  private authCodeSubmit!: HTMLButtonElement;
  private authErrorEl!: HTMLDivElement;
  private authNoticeEl!: HTMLDivElement;
  private authStatusEl!: HTMLParagraphElement;
  private authKeyForm!: HTMLFormElement;
  private authKeyInput!: HTMLInputElement;
  private authKeySubmit!: HTMLButtonElement;
  private authAdvanced!: HTMLDetailsElement;

  // Shell refs
  private shell!: HTMLDivElement;
  private sidebar!: HTMLElement;
  private sidebarBackdrop!: HTMLDivElement;
  private closeSidebarBtn!: HTMLButtonElement;
  private newSessionBtn!: HTMLButtonElement;
  private newSessionRegion!: HTMLDivElement;
  private sessionList!: HTMLDivElement;
  private refreshSessionsBtn!: HTMLButtonElement;
  private settingsNavBtn!: HTMLButtonElement;
  private themeBtn!: HTMLButtonElement;
  private deviceLine!: HTMLDivElement;
  private menuBtn!: HTMLButtonElement;
  private headerTitleRegion!: HTMLDivElement;
  private headerActions!: HTMLDivElement;
  private banner!: HTMLDivElement;
  private conversationView!: HTMLElement;
  private transcript!: HTMLDivElement;
  private approvalsRegion!: HTMLDivElement;
  private composerRoot!: HTMLDivElement;
  private queueRegion!: HTMLDivElement;
  private composerNotice!: HTMLDivElement;
  private composerError!: HTMLDivElement;
  private composerInput!: HTMLTextAreaElement;
  private cancelBtn!: HTMLButtonElement;
  private sendBtn!: HTMLButtonElement;
  private sendLabel!: HTMLSpanElement;
  private composerHint!: HTMLDivElement;
  private settingsView!: HTMLElement;
  private inspector!: HTMLElement;
  private inspectorBackdrop!: HTMLDivElement;
  private detailsButton: HTMLButtonElement | null = null;
  private inspectorCloseBtn: HTMLButtonElement | null = null;

  constructor(root: HTMLElement, options: { baseUrl?: string } = {}) {
    this.root = root;
    this.baseUrl = options.baseUrl ?? "";
    this.tokenStore = new TokenStore();
    this.storage = safeStorage("local");
    this.api = new ApiClient(() => this.tokenStore.token, this.baseUrl);
    this.buildAuthLayer();
    this.buildShell();
    this.bindGlobalEvents();
    this.root.replaceChildren(this.authLayer, this.shell);
    this.applyTheme();
    void this.boot();
  }

  // ─── helpers ─────────────────────────────────────────────────────────────

  private mark(...regions: Region[]): void {
    for (const region of regions) this.dirty.add(region);
    this.flushSoon();
  }

  private markAll(): void {
    this.mark(
      "auth",
      "sidebar",
      "newSession",
      "header",
      "transcript",
      "approvals",
      "composer",
      "inspector",
      "settings",
      "banner",
    );
  }

  private flushSoon(): void {
    if (this.disposed) return;
    if (this.frameHandle !== null) return;
    if (typeof window.requestAnimationFrame === "function") {
      this.frameHandle = window.requestAnimationFrame(() => {
        this.frameHandle = null;
        this.renderDirty();
      });
    } else {
      this.frameHandle = window.setTimeout(() => {
        this.frameHandle = null;
        this.renderDirty();
      }, 16) as unknown as number;
    }
  }

  /** Synchronously flush queued region renders (used by tests and boot). */
  flushNow(): void {
    if (this.frameHandle !== null) {
      if (typeof window.cancelAnimationFrame === "function") window.cancelAnimationFrame(this.frameHandle);
      else window.clearTimeout(this.frameHandle);
      this.frameHandle = null;
    }
    this.renderDirty();
  }

  private renderDirty(): void {
    if (!this.dirty.size) return;
    const regions = new Set(this.dirty);
    this.dirty.clear();
    for (const region of regions) {
      try {
        switch (region) {
          case "auth":
            this.renderAuth();
            break;
          case "sidebar":
            this.renderSidebar();
            break;
          case "newSession":
            this.renderNewSession();
            break;
          case "header":
            this.renderHeader();
            this.updateDocumentTitle();
            break;
          case "transcript":
            this.renderTranscript();
            break;
          case "approvals":
            this.renderApprovals();
            break;
          case "composer":
            this.updateComposer();
            break;
          case "inspector":
            this.renderInspector();
            break;
          case "settings":
            this.renderSettings();
            break;
          case "banner":
            this.renderBanner();
            break;
        }
      } catch (error) {
        console.error(`Machina render failed for ${region}`, error);
      }
    }
  }

  private addTimer(callback: () => void, ms: number): number {
    const handle = window.setTimeout(() => {
      this.pendingTimers.delete(handle);
      if (!this.disposed) callback();
    }, ms);
    this.pendingTimers.add(handle);
    return handle;
  }

  private activeRuntime(): SessionRuntime | null {
    if (!this.selectedId) return null;
    return this.runtimes.get(this.selectedId) ?? null;
  }

  private runtimeFor(sessionId: string): SessionRuntime {
    let runtime = this.runtimes.get(sessionId);
    if (!runtime) {
      const session = this.sessions.find((item) => item.id === sessionId);
      if (!session) throw new Error(`unknown session ${sessionId}`);
      runtime = createRuntime(session);
      this.runtimes.set(sessionId, runtime);
    }
    return runtime;
  }

  private orderedSessions(): MobileSession[] {
    return this.sessions.map((session) => this.runtimes.get(session.id)?.session ?? session);
  }

  // ─── theme ───────────────────────────────────────────────────────────────

  private bindTheme(): void {
    let stored: string | null = null;
    try {
      stored = this.storage?.getItem(THEME_KEY) ?? null;
    } catch {
      stored = null;
    }
    this.themePreference = stored === "light" || stored === "dark" ? stored : "auto";
    if (typeof window.matchMedia === "function") {
      this.themeMedia = window.matchMedia("(prefers-color-scheme: dark)");
      this.mediaListener = () => {
        if (this.themePreference === "auto") this.applyTheme();
      };
      if (typeof this.themeMedia.addEventListener === "function") {
        this.themeMedia.addEventListener("change", this.mediaListener);
      }
    }
  }

  private resolvedTheme(): "light" | "dark" {
    if (this.themePreference === "light" || this.themePreference === "dark") return this.themePreference;
    const dark = this.themeMedia?.matches
      ?? (typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    return dark ? "dark" : "light";
  }

  private applyTheme(): void {
    const resolved = this.resolvedTheme();
    document.documentElement.dataset.theme = resolved;
    document.documentElement.dataset.themePreference = this.themePreference;
    this.updateThemeButton();
  }

  private cycleTheme(): void {
    const order: Array<"auto" | "light" | "dark"> = ["auto", "light", "dark"];
    const next = order[(order.indexOf(this.themePreference) + 1) % order.length];
    this.themePreference = next;
    try {
      this.storage?.setItem(THEME_KEY, next);
    } catch {
      // ignore
    }
    this.applyTheme();
  }

  private updateThemeButton(): void {
    if (!this.themeBtn) return;
    const label = this.themePreference === "auto" ? "Auto" : this.themePreference === "light" ? "Light" : "Dark";
    this.themeBtn.replaceChildren(
      icon(this.themePreference === "dark" ? "moon" : this.themePreference === "light" ? "sun" : "monitor", 16),
      h("span", { class: "theme-label", text: `Theme: ${label}` }),
    );
    this.themeBtn.setAttribute("aria-label", `Change theme (currently ${label})`);
  }

  // ─── global events / boot / auth ─────────────────────────────────────────

  private bindGlobalEvents(): void {
    this.online = typeof navigator === "undefined" ? true : navigator.onLine !== false;
    this.bindTheme();
    window.addEventListener("online", () => {
      this.online = true;
      this.mark("banner", "header", "transcript");
      this.restartStreams();
      void this.refreshAll();
    });
    window.addEventListener("offline", () => {
      this.online = false;
      this.mark("banner", "header");
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        void this.refreshAll({ quiet: true });
      }
    });
    window.addEventListener("hashchange", () => {
      if (this.authState === "authenticated") return;
      const code = extractPairFromHash(window.location.hash);
      if (!code) return;
      this.clearPairHash();
      this.showAuth({ code, busy: true, status: "Pairing with the host…" });
      void this.pairWithCode(code);
    });
    this.resizeListener = () => {
      this.updateOverlayState();
      if (!isCompactSidebar()) {
        this.sidebarOpen = false;
        this.updateOverlayState();
      }
    };
    window.addEventListener("resize", this.resizeListener);
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (this.inspectorOpen && isCompactSidebar()) {
        event.preventDefault();
        this.setInspectorOpen(false);
      } else if (this.sidebarOpen && isCompactSidebar()) {
        event.preventDefault();
        this.setSidebarOpen(false);
      }
    });
    this.pollHandle = window.setInterval(() => {
      if (document.hidden || this.authState !== "authenticated" || !this.tokenStore.token) return;
      void this.refreshSessions();
      const runtime = this.activeRuntime();
      if (runtime) {
        if (runtime.session.kind === "resident") void this.refreshResidentStatus();
        if (runtime.session.pendingApprovals > 0) void this.refreshApprovals(runtime.session.id);
        if (isRunning(runtime) && runtime.steering.length === 0) void this.refreshSteering(runtime.session.id);
      }
    }, POLL_MS);
  }

  private async boot(): Promise<void> {
    try {
      this.savedSelectedId = this.storage?.getItem(SELECTED_KEY) ?? null;
    } catch {
      this.savedSelectedId = null;
    }
    const pair = extractPairFromHash(window.location.hash);
    if (pair) {
      this.clearPairHash();
      this.showAuth({ code: pair, busy: true, status: "Pairing with the host…" });
      await this.pairWithCode(pair);
      return;
    }
    if (this.tokenStore.token) {
      this.enterApp();
      return;
    }
    this.showAuth();
  }

  private clearPairHash(): void {
    try {
      const { pathname, search } = window.location;
      window.history.replaceState(null, "", `${pathname}${search}`);
    } catch {
      // ignore
    }
  }

  private showAuth(options: { code?: string; busy?: boolean; status?: string; notice?: string | null; error?: string | null } = {}): void {
    this.authState = "unauthenticated";
    this.authCode = options.code ?? this.authCode;
    this.authBusy = options.busy ?? false;
    this.authStatus = options.status ?? "";
    if (options.notice !== undefined) this.authNotice = options.notice;
    if (options.error !== undefined) this.authError = options.error;
    if (this.authCodeInput) this.authCodeInput.value = this.authCode;
    this.authLayer.hidden = false;
    this.shell.hidden = true;
    this.renderAuth();
  }

  private renderAuth(): void {
    const visible = this.authState !== "authenticated";
    this.authLayer.hidden = !visible;
    if (!visible) return;
    this.authCodeInput.value = this.authCode;
    this.authCodeInput.disabled = this.authBusy;
    this.authCodeSubmit.disabled = this.authBusy;
    this.authCodeSubmit.textContent = this.authBusy ? "Pairing…" : "Pair this device";
    this.authKeySubmit.disabled = this.authBusy;
    this.authKeyInput.disabled = this.authBusy;
    this.authErrorEl.hidden = !this.authError;
    this.authErrorEl.textContent = this.authError ?? "";
    this.authNoticeEl.hidden = !this.authNotice;
    this.authNoticeEl.textContent = this.authNotice ?? "";
    this.authStatusEl.hidden = !this.authStatus;
    this.authStatusEl.textContent = this.authStatus;
    this.authLayer.dataset.busy = this.authBusy ? "true" : "false";
  }

  private async pairWithCode(code: string): Promise<void> {
    this.authBusy = true;
    this.authError = null;
    this.authNotice = null;
    this.authStatus = "Pairing with the host…";
    this.renderAuth();
    try {
      const result = await this.api.pair(code);
      this.tokenStore.setPairToken(result.token);
      this.authBusy = false;
      this.authStatus = "";
      this.clearPairHash();
      this.enterApp();
    } catch (error) {
      this.authBusy = false;
      this.authStatus = "";
      this.authNotice = null;
      this.authError = errorMessage(error, "Could not pair this device.");
      this.renderAuth();
      this.authCodeInput.focus();
    }
  }

  private async signInWithOperatorKey(): Promise<void> {
    const key = this.authKey.trim();
    if (!key) {
      this.authError = "Paste an operator API key first.";
      this.renderAuth();
      return;
    }
    this.authBusy = true;
    this.authError = null;
    this.authNotice = null;
    this.authStatus = "Checking the key with the host…";
    this.renderAuth();
    const probe = new ApiClient(() => key, this.baseUrl);
    try {
      await probe.meta();
      this.tokenStore.setOperatorKey(key);
      this.authKey = "";
      this.authBusy = false;
      this.authStatus = "";
      this.enterApp();
    } catch (error) {
      this.authBusy = false;
      this.authStatus = "";
      if (error instanceof UnauthorizedError || (error instanceof ApiError && error.status === 403)) {
        this.authError = "That operator key was rejected by the host.";
      } else {
        this.authError = errorMessage(error, "Could not reach the host.");
      }
      this.renderAuth();
    }
  }

  private handleUnauthorized(notice = "Pairing expired or was revoked. Pair this device again."): void {
    if (this.authState === "unauthenticated") return;
    this.tokenStore.clear();
    this.shutdownWorkspace();
    this.showAuth({ busy: false, notice, error: null, status: "" });
  }

  private shutdownWorkspace(): void {
    this.stopAllStreams();
    this.meta = null;
    this.metaError = null;
    this.sessions = [];
    this.residentSessionId = null;
    this.residentStatus = null;
    this.runtimes.clear();
    this.selectedId = null;
    this.view = "workspace";
    this.sessionsLoaded = false;
    this.sessionsLoading = false;
    this.globalError = null;
    this.sidebarOpen = false;
    this.inspectorOpen = false;
    this.newSessionOpen = false;
    this.newSessionError = null;
    this.newSessionBusy = false;
    this.detailsButton = null;
    this.inspectorCloseBtn = null;
  }

  private signOut(): void {
    const notice = "Signed out on this browser. Revoke the device on the host to end its access.";
    this.tokenStore.clear();
    this.shutdownWorkspace();
    this.showAuth({ busy: false, notice, error: null, status: "" });
  }

  private enterApp(): void {
    this.shutdownWorkspace();
    this.authState = "authenticated";
    this.authLayer.hidden = true;
    this.shell.hidden = false;
    this.online = typeof navigator === "undefined" ? true : navigator.onLine !== false;
    this.newSessionMode = "ask";
    this.markAll();
    this.flushNow();
    void this.loadMeta();
    void this.refreshSessions({ initial: true });
  }

  private handleApiError(error: unknown, fallback: string): string {
    if (error instanceof UnauthorizedError) {
      this.handleUnauthorized();
      return "";
    }
    return errorMessage(error, fallback);
  }

  // ─── mark / session lifecycle / streams ─────────────────────────────────

  private async refreshAll(options: { quiet?: boolean } = {}): Promise<void> {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    if (!this.meta || !options.quiet) void this.loadMeta();
    await this.refreshSessions();
    const runtime = this.activeRuntime();
    if (runtime) {
      void this.refreshApprovals(runtime.session.id);
      void this.refreshSteering(runtime.session.id);
      if (runtime.session.kind === "resident") void this.refreshResidentStatus();
    }
  }

  private async loadMeta(): Promise<void> {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    try {
      const meta = await this.api.meta();
      this.meta = meta;
      this.metaError = null;
      const allowed = meta.modes.allowed;
      if (!allowed.includes(this.newSessionMode)) this.newSessionMode = meta.modes.default;
      if (!allowed.includes(this.newSessionMode)) this.newSessionMode = "ask";
      if (this.newSessionMode === "sandbox" && !meta.sandbox.ready) this.newSessionMode = "ask";
      this.mark("sidebar", "header", "inspector", "settings", "composer", "newSession", "banner");
      if (meta.scopes.includes("resident:read")) {
        void this.refreshResidentStatus();
        const runtime = this.activeRuntime();
        if (runtime?.session.kind === "resident") void this.refreshApprovals(runtime.session.id);
      }
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      this.metaError = errorMessage(error, "Could not load host settings.");
      this.mark("sidebar", "settings", "inspector", "banner");
    }
  }

  private async refreshSessions(options: { initial?: boolean } = {}): Promise<void> {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    if (!this.sessionsLoaded) {
      this.sessionsLoading = true;
      this.mark("sidebar", "transcript");
    }
    try {
      const list = await this.api.listSessions();
      this.sessionsLoaded = true;
      this.sessionsLoading = false;
      this.globalError = null;
      this.residentSessionId = list.residentSessionId;
      const previousSelected = this.selectedId;
      this.sessions = list.sessions;
      for (const session of list.sessions) {
        const existing = this.runtimes.get(session.id);
        if (existing) {
          const merged = mergeSession(existing, session);
          existing.session = merged;
          if (merged.running && merged.activeTurnId && !existing.live && !existing.pending) {
            existing.live = {
              turnId: merged.activeTurnId,
              text: "",
              tools: [],
              startedAt: Date.now(),
              status: "working",
              error: null,
              usage: {},
            };
          }
        } else {
          this.runtimes.set(session.id, createRuntime(session));
        }
      }
      if (!this.selectedId) {
        const saved = this.savedSelectedId;
        const preferred = saved && this.runtimes.has(saved)
          ? saved
          : (this.residentSessionId && this.runtimes.has(this.residentSessionId)
            ? this.residentSessionId
            : (list.sessions[0]?.id ?? null));
        if (preferred) this.selectSession(preferred, { focus: false });
      } else if (!this.runtimes.has(this.selectedId)) {
        this.selectedId = null;
        this.markAll();
      }
      if (previousSelected === this.selectedId && this.selectedId) {
        const runtime = this.runtimes.get(this.selectedId);
        if (runtime) {
          this.mark("sidebar", "header", "transcript", "composer", "approvals");
          if (runtime.session.pendingApprovals > 0 && isRunning(runtime)) {
            void this.refreshApprovals(this.selectedId);
          }
        }
      } else {
        this.mark("sidebar", "header", "transcript", "composer", "approvals", "newSession");
      }
      this.syncStreams();
      this.updateDocumentTitle();
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      this.sessionsLoading = false;
      this.globalError = errorMessage(error, "Could not load sessions.");
      this.mark("sidebar", "transcript", "banner");
    }
    if (options.initial) this.flushNow();
  }

  private selectSession(sessionId: string, options: { focus?: boolean } = {}): void {
    if (!this.runtimes.has(sessionId)) return;
    const changed = this.selectedId !== sessionId;
    this.selectedId = sessionId;
    this.view = "workspace";
    this.savedSelectedId = sessionId;
    try {
      this.storage?.setItem(SELECTED_KEY, sessionId);
    } catch {
      // ignore
    }
    if (changed) {
      this.forceScroll = true;
      this.setSidebarOpen(false);
    }
    const runtime = this.runtimeFor(sessionId);
    if (!runtime.historyLoaded) void this.ensureHistory(sessionId);
    void this.refreshApprovals(sessionId);
    void this.refreshSteering(sessionId);
    if (runtime.session.kind === "resident") void this.refreshResidentStatus();
    if (this.inspectorOpen) {
      void this.loadContext(sessionId);
      void this.loadArtifacts(sessionId);
    }
    this.syncStreams();
    this.markAll();
    this.flushNow();
    if (options.focus !== false && changed) {
      const heading = this.headerTitleRegion.querySelector<HTMLElement>("h1");
      heading?.focus({ preventScroll: true });
    }
  }

  private async ensureHistory(sessionId: string): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || runtime.historyLoading || runtime.historyLoaded) return;
    runtime.historyLoading = true;
    runtime.historyError = null;
    this.mark("transcript", "composer", "header");
    try {
      const data = await this.api.history(sessionId, 200);
      runtime.session = mergeSession(runtime, data.session);
      runtime.messages = historyToMessages(data.history);
      runtime.cursor = Math.max(runtime.cursor, data.cursor);
      runtime.historyLoaded = true;
      runtime.historyLoading = false;
      runtime.historyError = null;
      if (
        runtime.session.running
        && runtime.session.activeTurnId
        && !runtime.live
        && !runtime.pending
      ) {
        runtime.live = {
          turnId: runtime.session.activeTurnId,
          text: "",
          tools: [],
          startedAt: Date.now(),
          status: "working",
          error: null,
          usage: {},
        };
      }
      if (runtime.session.pendingApprovals > 0) void this.refreshApprovals(sessionId);
      if (runtime.session.queuedSteering > 0 || isRunning(runtime)) void this.refreshSteering(sessionId);
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === sessionId) this.sessions[index] = runtime.session;
      }
      this.mark("transcript", "composer", "header", "sidebar", "approvals");
      this.syncStreams();
      if (this.selectedId === sessionId) this.forceScroll = true;
      this.updateDocumentTitle();
    } catch (error) {
      runtime.historyLoading = false;
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      runtime.historyError = errorMessage(error, "Could not load this conversation.");
      this.mark("transcript", "composer");
    }
  }

  private async reconcileHistory(sessionId: string): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || !runtime.historyLoaded) return;
    runtime.needsHistoryReconcile = false;
    try {
      const data = await this.api.history(sessionId, 200);
      if (runtime.live || runtime.pending) return;
      if (!historySnapshotIsFresh(runtime, data.cursor)) return;
      const localNotes = runtime.messages.filter(
        (message) => message.kind === "system" && message.id.startsWith("sys-"),
      );
      runtime.messages = historyToMessages(data.history);
      for (const note of localNotes) {
        if (!runtime.messages.some((message) => message.id === note.id)) runtime.messages.push(note);
      }
      runtime.cursor = Math.max(runtime.cursor, data.cursor);
      runtime.session = mergeSession(runtime, data.session);
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === sessionId) this.sessions[index] = runtime.session;
      }
      if (runtime.context) void this.loadContext(sessionId, true);
      this.mark("transcript", "header", "sidebar", "composer");
      this.syncStreams();
    } catch (error) {
      if (error instanceof UnauthorizedError) this.handleUnauthorized();
    }
  }

  private syncStreams(): void {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    const desiredAll = computeDesiredStreams(this.selectedId, this.runtimes, MAX_STREAMS);
    const readyIds = desiredAll.filter((id) => this.runtimes.get(id)?.historyLoaded);
    for (const id of [...this.streams.keys()]) {
      if (!readyIds.includes(id)) this.closeStream(id);
    }
    for (const id of readyIds) {
      if (!this.streams.has(id)) {
        const runtime = this.runtimes.get(id);
        if (runtime) this.openStream(id, runtime);
      }
    }
    for (const id of desiredAll) {
      const runtime = this.runtimes.get(id);
      if (runtime && !runtime.historyLoaded && !runtime.historyLoading) void this.ensureHistory(id);
    }
  }

  private openStream(sessionId: string, runtime: SessionRuntime): void {
    const controller = new AbortController();
    this.streams.set(sessionId, { controller });
    runtime.streamState = runtime.streamState === "idle" ? "connecting" : "connecting";
    runtime.streamDetail = null;
    runtime.streamError = null;
    void streamSessionEvents(this.baseUrl, this.tokenStore.token, sessionId, {
      after: runtime.cursor,
      signal: controller.signal,
      onState: (state, detail) => {
        if (this.streams.get(sessionId)?.controller !== controller) return;
        runtime.streamState = state;
        runtime.streamDetail = detail ?? null;
        if (state === "live") runtime.streamError = null;
        this.mark("header", "transcript", "banner");
      },
      onEvent: (event) => {
        if (this.streams.get(sessionId)?.controller !== controller) return;
        this.handleStreamEvent(sessionId, event);
      },
      onFatal: (error) => {
        if (this.streams.get(sessionId)?.controller !== controller) return;
        runtime.streamState = "error";
        runtime.streamError = error.message;
        this.mark("header", "transcript", "banner");
      },
      onUnauthorized: () => {
        if (this.streams.get(sessionId)?.controller !== controller) return;
        this.handleUnauthorized();
      },
    }).catch((error) => {
      if (isAbortError(error)) return;
      if (this.streams.get(sessionId)?.controller !== controller) return;
      runtime.streamState = "error";
      runtime.streamError = errorMessage(error, "The event stream failed.");
      this.mark("header", "transcript", "banner");
    }).finally(() => {
      if (this.streams.get(sessionId)?.controller === controller) {
        this.streams.delete(sessionId);
      }
    });
  }

  private closeStream(sessionId: string): void {
    const handle = this.streams.get(sessionId);
    if (!handle) return;
    this.streams.delete(sessionId);
    handle.controller.abort();
  }

  private stopAllStreams(): void {
    for (const id of [...this.streams.keys()]) this.closeStream(id);
  }

  private restartStreams(): void {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    for (const runtime of this.runtimes.values()) {
      if (runtime.streamState === "reconnecting" || runtime.streamState === "error") {
        runtime.streamState = "idle";
      }
    }
    this.stopAllStreams();
    this.syncStreams();
  }

  private handleStreamEvent(sessionId: string, event: MobileTurnEvent): void {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime) return;
    const result = applyTurnEvent(runtime, event);
    if (!result.applied) return;
    const effects = new Set(result.effects);
    if (effects.has("state")) {
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === sessionId) this.sessions[index] = runtime.session;
      }
    }
    if (effects.has("transcript")) this.mark("transcript");
    if (effects.has("composer")) this.mark("composer");
    if (effects.has("header")) this.mark("header");
    if (effects.has("sidebar")) this.mark("sidebar");
    if (effects.has("approvals")) {
      this.mark("approvals");
      if (event.type === "needs_approval" || event.type === "done" || event.type === "approval.resolved") {
        void this.refreshApprovals(sessionId);
      }
    }
    if (effects.has("steering")) {
      this.mark("composer");
      if (event.type === "steering.queued" && !Array.isArray(event.payload?.items)) {
        void this.refreshSteering(sessionId);
      }
    }
    if (effects.has("reconcile")) void this.reconcileHistory(sessionId);
    if (effects.has("state")) {
      this.syncStreams();
      this.updateDocumentTitle();
    }
    if (sessionId !== this.selectedId && (effects.has("approvals") || effects.has("sidebar"))) {
      this.mark("sidebar");
    }
  }

  // ─── actions: sessions, modes, approvals, steering, cancel ──────────────

  private openNewSessionForm(): void {
    this.newSessionOpen = true;
    this.newSessionError = null;
    const meta = this.meta;
    const allowed = meta?.modes.allowed ?? ["ask"];
    const preferred = meta?.modes.default ?? "ask";
    const usable = allowed.includes(preferred)
      && !(preferred === "sandbox" && !meta?.sandbox.ready);
    this.newSessionMode = usable ? preferred : "ask";
    this.mark("newSession");
    this.setSidebarOpen(true);
    this.addTimer(() => {
      this.newSessionRegion.querySelector<HTMLInputElement>("input[name='session-title']")?.focus();
    }, 30);
  }

  private closeNewSessionForm(): void {
    this.newSessionOpen = false;
    this.newSessionError = null;
    this.mark("newSession");
  }

  private async submitNewSession(): Promise<void> {
    if (this.newSessionBusy) return;
    const meta = this.meta;
    const mode = this.newSessionMode;
    if (mode === "sandbox" && !meta?.sandbox.ready) {
      this.newSessionError = `Sandbox is unavailable: ${meta?.sandbox.reason || "no isolated backend is ready."}`;
      this.mark("newSession");
      return;
    }
    this.newSessionBusy = true;
    this.newSessionError = null;
    this.mark("newSession");
    try {
      const result = await this.api.createSession({
        title: this.newSessionTitle.trim() || undefined,
        executionMode: mode,
        workspace: this.newSessionWorkspace.trim() || undefined,
      });
      const runtime = createRuntime(result.session);
      this.runtimes.set(result.session.id, runtime);
      this.sessions = [result.session, ...this.sessions.filter((item) => item.id !== result.session.id)];
      this.newSessionBusy = false;
      this.newSessionOpen = false;
      this.newSessionTitle = "";
      this.newSessionWorkspace = "";
      this.newSessionError = null;
      this.selectSession(result.session.id);
      this.mark("sidebar", "newSession", "header", "transcript", "composer");
    } catch (error) {
      const message = this.handleApiError(error, "Could not create the session.");
      this.newSessionBusy = false;
      if (message) this.newSessionError = message;
      this.mark("newSession");
    }
  }

  private async changeMode(runtime: SessionRuntime, mode: string): Promise<void> {
    if (runtime.modeBusy) return;
    if ((runtime.session.executionMode || "ask") === mode) return;
    const meta = this.meta;
    if (mode === "sandbox" && !meta?.sandbox.ready) {
      runtime.modeError = `Sandbox is unavailable: ${meta?.sandbox.reason || "no isolated backend is ready."}`;
      this.mark("inspector");
      return;
    }
    runtime.modeBusy = true;
    runtime.modeError = null;
    this.mark("inspector");
    try {
      const result = await this.api.setMode(runtime.session.id, mode);
      runtime.session = mergeSession(runtime, result.session);
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === runtime.session.id) this.sessions[index] = runtime.session;
      }
      runtime.modeBusy = false;
      runtime.notice = `Mode set to ${modeLabel(mode)}.`;
      this.mark("inspector", "header", "sidebar", "composer", "transcript");
      void this.loadMeta();
    } catch (error) {
      const message = this.handleApiError(error, "Could not change the execution mode.");
      runtime.modeBusy = false;
      if (message) runtime.modeError = message;
      if (error instanceof ApiError && error.code === "sandbox.unavailable") void this.loadMeta();
      this.mark("inspector");
    }
  }

  private async refreshApprovals(sessionId: string): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || this.authState !== "authenticated") return;
    const meta = this.meta;
    if (meta && !meta.scopes.includes("approve")) {
      runtime.approvals = [];
      runtime.approvalsLoaded = true;
      return;
    }
    if (runtime.approvalsLoading) return;
    runtime.approvalsLoading = true;
    try {
      const data = await this.api.approvals(sessionId);
      runtime.approvals = data.approvals.filter((item) => item.status === "pending");
      runtime.approvalsLoaded = true;
      runtime.approvalsError = null;
      runtime.session.pendingApprovals = runtime.approvals.length;
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === sessionId) this.sessions[index] = runtime.session;
      }
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      runtime.approvalsError = errorMessage(error, "Could not load approvals.");
    } finally {
      runtime.approvalsLoading = false;
    }
    this.mark("approvals", "sidebar", "header");
  }

  private async resolveApproval(
    runtime: SessionRuntime,
    approval: MobileApproval,
    verdict: "approved" | "denied",
    grant: "once" | "session",
  ): Promise<void> {
    const requestId = approval.request_id;
    if (runtime.approvalBusy[requestId]) return;
    runtime.approvalBusy[requestId] = true;
    runtime.approvalError = null;
    this.mark("approvals");
    try {
      const result = await this.api.resolveApproval(requestId, {
        sessionId: runtime.session.id,
        verdict,
        grant,
      });
      runtime.approvals = runtime.approvals.filter((item) => item.request_id !== requestId);
      runtime.session.pendingApprovals = Math.max(0, runtime.session.pendingApprovals - 1);
      if (verdict === "denied") {
        runtime.notice = "Action denied.";
      } else if (result.approval.status === "approved") {
        const tool = approval.proposal?.tool;
        const args = tool ? runtime.pausedToolArgs[tool] : undefined;
        if (tool && approval.turn_id && approval.proposal_complete && args) {
          const accepted = await this.api.resumeApproval(requestId, {
            sessionId: runtime.session.id,
            turnId: approval.turn_id,
            toolArgs: args,
          });
          runtime.pending = null;
          runtime.live = {
            turnId: accepted.turnId,
            text: "",
            tools: [],
            startedAt: Date.now(),
            status: "working",
            error: null,
            usage: {},
          };
          runtime.session.running = true;
          runtime.session.activeTurnId = accepted.turnId;
          runtime.notice = "Approved. Continuing the exact action…";
          this.forceScroll = true;
          this.syncStreams();
        } else {
          runtime.notice = grant === "session" ? "Approved for this session." : "Approved once.";
        }
      } else {
        runtime.notice = `Approval closed: ${result.approval.status}.`;
      }
      runtime.error = null;
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === runtime.session.id) this.sessions[index] = runtime.session;
      }
      this.mark("approvals", "sidebar", "header", "composer", "transcript");
      this.addTimer(() => {
        if (this.runtimes.get(runtime.session.id) === runtime) void this.refreshApprovals(runtime.session.id);
      }, 400);
    } catch (error) {
      const message = this.handleApiError(error, "Could not resolve this approval.");
      if (message) runtime.approvalError = message;
      if (runtime.session.id) void this.refreshApprovals(runtime.session.id);
    } finally {
      delete runtime.approvalBusy[requestId];
      this.mark("approvals");
    }
  }

  private async refreshSteering(sessionId: string): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || this.authState !== "authenticated") return;
    try {
      const data = await this.api.steering(sessionId);
      runtime.steering = normalizeSteerItems(data.items);
      this.mark("composer");
    } catch (error) {
      if (error instanceof UnauthorizedError) this.handleUnauthorized();
    }
  }

  private async refreshResidentStatus(): Promise<void> {
    if (this.authState !== "authenticated" || !this.tokenStore.token) return;
    const meta = this.meta;
    if (meta && !meta.scopes.includes("resident:read")) return;
    try {
      this.residentStatus = await this.api.residentStatus();
      this.mark("inspector", "header", "sidebar");
    } catch (error) {
      if (error instanceof UnauthorizedError) this.handleUnauthorized();
    }
  }

  private async loadContext(sessionId: string, force = false): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || runtime.contextLoading) return;
    if (runtime.context && !force) return;
    runtime.contextLoading = true;
    runtime.contextError = null;
    this.mark("inspector");
    try {
      const data = await this.api.context(sessionId, 100);
      runtime.context = data;
      runtime.contextError = null;
      if (data.session) runtime.session = mergeSession(runtime, data.session);
      this.mark("inspector");
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      runtime.contextError = errorMessage(error, "Could not load session context.");
      this.mark("inspector");
    } finally {
      runtime.contextLoading = false;
    }
  }

  private async loadArtifacts(sessionId: string, force = false): Promise<void> {
    const runtime = this.runtimes.get(sessionId);
    if (!runtime || runtime.artifactsLoading) return;
    if (runtime.artifacts && !force) return;
    runtime.artifactsLoading = true;
    runtime.artifactsError = null;
    this.mark("inspector");
    try {
      const data = await this.api.artifacts(sessionId, 50);
      runtime.artifacts = data.artifacts;
      runtime.artifactsError = null;
      this.mark("inspector");
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        this.handleUnauthorized();
        return;
      }
      runtime.artifactsError = errorMessage(error, "Could not load artifacts.");
      this.mark("inspector");
    } finally {
      runtime.artifactsLoading = false;
    }
  }

  private setSidebarOpen(open: boolean): void {
    this.sidebarOpen = open;
    this.updateOverlayState();
    if (open && isCompactSidebar()) {
      this.addTimer(() => this.closeSidebarBtn.focus({ preventScroll: true }), 20);
    } else if (!open && isCompactSidebar() && this.menuBtn) {
      // Only restore focus when the drawer was covering the page and the
      // active element is now hidden inside it.
      if (this.sidebar.contains(document.activeElement)) this.menuBtn.focus({ preventScroll: true });
    }
  }

  private setInspectorOpen(open: boolean): void {
    this.inspectorOpen = open;
    this.updateOverlayState();
    if (open) {
      const runtime = this.activeRuntime();
      if (runtime) {
        void this.loadContext(runtime.session.id);
        void this.loadArtifacts(runtime.session.id);
      }
      this.addTimer(() => this.inspectorCloseBtn?.focus({ preventScroll: true }), 20);
    } else if (this.detailsButton) {
      this.detailsButton.focus({ preventScroll: true });
    }
    this.mark("inspector", "header");
  }

  private updateOverlayState(): void {
    if (!this.shell) return;
    const compact = isCompactSidebar();
    this.shell.classList.toggle("sidebar-open", this.sidebarOpen);
    this.shell.classList.toggle("has-inspector", this.inspectorOpen && this.view === "workspace" && Boolean(this.selectedId));
    this.sidebarBackdrop.hidden = !(this.sidebarOpen && compact);
    this.inspectorBackdrop.hidden = !(this.inspectorOpen && compact);
    this.menuBtn?.setAttribute("aria-expanded", String(this.sidebarOpen));
    if (this.detailsButton) {
      this.detailsButton.setAttribute("aria-expanded", String(this.inspectorOpen));
    }
    const modalInspector = this.inspectorOpen && compact;
    try {
      (this.sidebar as HTMLElement & { inert: boolean }).inert = modalInspector;
      (this.conversationView.parentElement as HTMLElement & { inert: boolean } | null)!.inert = modalInspector;
    } catch {
      // `inert` is unsupported only in very old browsers; focus management still works.
    }
  }

  // ─── composer actions ────────────────────────────────────────────────────

  private async submitComposer(): Promise<void> {
    const runtime = this.activeRuntime();
    if (!runtime || runtime.sending || !runtime.historyLoaded || this.view !== "workspace") return;
    const text = runtime.draft.trim();
    if (!text) return;
    if (isRunning(runtime)) await this.sendSteer(runtime, text);
    else await this.sendTurn(runtime, text);
  }

  private async sendTurn(runtime: SessionRuntime, text: string): Promise<void> {
    runtime.sending = true;
    runtime.error = null;
    runtime.notice = null;
    this.mark("composer");
    try {
      const accepted = runtime.session.kind === "resident"
        ? await this.api.residentPrompt(text)
        : await this.api.startTurn(runtime.session.id, text);
      const messageId = `local-${accepted.turnId || Date.now()}`;
      runtime.messages.push({ id: messageId, kind: "user", content: text, pending: true });
      runtime.pending = { turnId: accepted.turnId, prompt: text, messageId };
      runtime.live = {
        turnId: accepted.turnId,
        text: "",
        tools: [],
        startedAt: Date.now(),
        status: "working",
        error: null,
        usage: {},
      };
      runtime.session.running = true;
      runtime.session.activeTurnId = accepted.turnId;
      runtime.draft = "";
      runtime.sending = false;
      runtime.error = null;
      runtime.notice = null;
      this.forceScroll = true;
      for (const [index, session] of this.sessions.entries()) {
        if (session.id === runtime.session.id) this.sessions[index] = runtime.session;
      }
      this.mark("transcript", "composer", "header", "sidebar", "approvals");
      this.syncStreams();
      this.updateDocumentTitle();
    } catch (error) {
      runtime.sending = false;
      const message = this.handleApiError(error, "Could not send the message.");
      if (message) {
        runtime.error = error instanceof ApiError && error.status === 409
          ? "This session is already running. Press Steer to queue your message."
          : message;
      }
      if (error instanceof ApiError && error.status === 409) {
        void this.refreshSessions();
      }
      this.mark("composer", "transcript");
    }
  }

  private async sendSteer(runtime: SessionRuntime, text: string): Promise<void> {
    runtime.sending = true;
    runtime.error = null;
    runtime.notice = null;
    this.mark("composer");
    try {
      const result = await this.api.steer(runtime.session.id, text);
      runtime.draft = "";
      runtime.steering = normalizeSteerItems(result.items);
      runtime.sending = false;
      runtime.notice = "Steering queued. The agent applies it at the next safe step.";
      this.addTimer(() => {
        if (runtime.notice === "Steering queued. The agent applies it at the next safe step.") {
          runtime.notice = null;
          this.mark("composer");
        }
      }, 4500);
      this.mark("composer");
    } catch (error) {
      runtime.sending = false;
      const message = this.handleApiError(error, "Could not queue steering.");
      if (message) {
        runtime.error = error instanceof ApiError && error.status === 409
          ? "The turn finished before your steering arrived. Press Send to start a new turn."
          : message;
      }
      if (error instanceof ApiError && error.status === 409) {
        void this.refreshSessions();
        void this.reconcileHistory(runtime.session.id);
      }
      this.mark("composer");
    }
  }

  private async cancelActiveTurn(): Promise<void> {
    const runtime = this.activeRuntime();
    if (!runtime || runtime.cancelling || !isRunning(runtime)) return;
    runtime.cancelling = true;
    runtime.error = null;
    if (runtime.live) runtime.live.status = "stopping";
    this.mark("composer", "transcript");
    try {
      const turnId = runtime.live?.turnId ?? runtime.session.activeTurnId ?? undefined;
      const result = await this.api.cancelTurn(runtime.session.id, turnId ?? null);
      runtime.cancelling = false;
      if (!result.cancelled) {
        runtime.notice = "Nothing was running.";
        void this.refreshSessions();
        void this.reconcileHistory(runtime.session.id);
      } else {
        runtime.notice = "Stopping the turn…";
        this.addTimer(() => {
          if (this.runtimes.get(runtime.session.id) === runtime) {
            void this.refreshSessions();
            if (runtime.streamState !== "live") void this.reconcileHistory(runtime.session.id);
          }
        }, 1500);
      }
      this.mark("composer", "transcript", "header", "sidebar");
    } catch (error) {
      runtime.cancelling = false;
      const message = this.handleApiError(error, "Could not stop the turn.");
      if (message) runtime.error = message;
      this.mark("composer", "transcript");
    }
  }

  private async removeSteeringItem(runtime: SessionRuntime, itemId: string): Promise<void> {
    runtime.error = null;
    try {
      const result = await this.api.removeSteering(runtime.session.id, itemId);
      runtime.steering = normalizeSteerItems(result.items);
      this.mark("composer");
    } catch (error) {
      const message = this.handleApiError(error, "Could not remove that steering message.");
      if (message) runtime.error = message;
      this.mark("composer");
    }
  }

  // ─── DOM: auth layer ─────────────────────────────────────────────────────

  private buildAuthLayer(): void {
    const codeLabel = h("label", { class: "field-label", for: "pair-code", text: "Pairing code" });
    this.authCodeInput = h("input", {
      id: "pair-code",
      name: "pairing-code",
      class: "text-input code-input",
      type: "text",
      inputmode: "text",
      autocomplete: "one-time-code",
      autocapitalize: "characters",
      spellcheck: false,
      placeholder: "ABCD-EFGH-JKLM",
      maxlength: 32,
      "aria-describedby": "pair-code-hint",
    });
    this.authCodeInput.addEventListener("input", () => {
      this.authCode = this.authCodeInput.value;
    });
    this.authCodeSubmit = h("button", {
      class: "btn primary btn-block",
      type: "submit",
      text: "Pair this device",
    });
    this.authErrorEl = h("div", { class: "inline-alert error", role: "alert", hidden: true });
    this.authNoticeEl = h("div", { class: "inline-alert info", role: "status", hidden: true });
    this.authStatusEl = h("p", { class: "auth-status", role: "status", "aria-live": "polite", hidden: true });
    this.authCodeForm = h(
      "form",
      {
        class: "auth-form",
        novalidate: true,
        on: {
          submit: (event: Event) => {
            event.preventDefault();
            const code = normalizePairCode(this.authCode);
            if (code.length < 4) {
              this.authError = "Enter the pairing code shown by `machina web` on the host.";
              this.renderAuth();
              this.authCodeInput.focus();
              return;
            }
            this.authCode = code;
            void this.pairWithCode(code);
          },
        },
      },
      h("div", { class: "field" }, codeLabel, this.authCodeInput, h("p", {
        class: "field-hint",
        id: "pair-code-hint",
        text: "On the host, run `machina web` and open the printed link, or type its one-time code here. Codes work once and expire after five minutes.",
      })),
      this.authCodeSubmit,
    );

    this.authKeyInput = h("input", {
      id: "operator-key",
      name: "operator-key",
      class: "text-input",
      type: "password",
      autocomplete: "off",
      spellcheck: false,
      placeholder: "Operator API key",
    });
    this.authKeyInput.addEventListener("input", () => {
      this.authKey = this.authKeyInput.value;
    });
    this.authKeySubmit = h("button", {
      class: "btn secondary btn-block",
      type: "submit",
      text: "Sign in with key",
    });
    this.authKeyForm = h(
      "form",
      {
        class: "auth-form",
        novalidate: true,
        on: {
          submit: (event: Event) => {
            event.preventDefault();
            void this.signInWithOperatorKey();
          },
        },
      },
      h("div", { class: "field" },
        h("label", { class: "field-label", for: "operator-key", text: "Operator API key" }),
        this.authKeyInput,
        h("p", {
          class: "field-hint",
          text: "Kept only in this browser tab. Operator keys carry full host authority; prefer a pairing code on phones.",
        }),
      ),
      this.authKeySubmit,
    );
    this.authAdvanced = h(
      "details",
      { class: "auth-advanced" },
      h("summary", { text: "Use an operator API key instead" }),
      this.authKeyForm,
    );

    const hero = h(
      "div",
      { class: "auth-hero" },
      h("div", { class: "auth-brand" }, brandMark(34), h("span", { class: "wordmark", text: "Machina" })),
      h("h1", { id: "auth-title", class: "auth-title", text: "Your agent workspace, wherever you are." }),
      h("p", {
        class: "auth-lede",
        text: "Pair this browser with the Machina host to follow sessions, steer running work, approve sensitive actions, and run isolated sandbox sessions.",
      }),
      h("ul", { class: "auth-points" },
        h("li", null, icon("layers", 16), h("span", { text: "Every session in one place, live over SSE with reconnect." })),
        h("li", null, icon("steer", 16), h("span", { text: "Queue steering or stop a run without losing the transcript." })),
        h("li", null, icon("shield", 16), h("span", { text: "Scoped device tokens, revocable on the host at any time." })),
      ),
    );
    const card = h(
      "section",
      { class: "auth-card", "aria-labelledby": "auth-card-title" },
      h("h2", { id: "auth-card-title", class: "auth-card-title", text: "Pair this device" }),
      this.authNoticeEl,
      this.authErrorEl,
      this.authCodeForm,
      h("div", { class: "auth-divider", role: "presentation" }, h("span", { text: "or" })),
      this.authAdvanced,
      this.authStatusEl,
    );
    this.authLayer = h(
      "div",
      { id: "auth-layer", class: "auth-layer" },
      h("main", { class: "auth-main" }, hero, card),
      h("footer", { class: "auth-footer", text: "Machina stays on your host. This page only talks to the same origin." }),
    );
  }

  // ─── DOM: shell ──────────────────────────────────────────────────────────

  private buildShell(): void {
    // Sidebar
    this.closeSidebarBtn = h("button", {
      class: "icon-btn sidebar-close",
      type: "button",
      "aria-label": "Close sessions drawer",
      on: { click: () => this.setSidebarOpen(false) },
    }, icon("close"));
    this.newSessionBtn = h("button", {
      class: "btn primary btn-block new-session-btn",
      type: "button",
      on: { click: () => this.openNewSessionForm() },
    }, icon("plus", 16), h("span", { text: "New session" }));
    this.newSessionRegion = h("div", { id: "new-session-region", class: "new-session-region" });
    this.refreshSessionsBtn = h("button", {
      class: "icon-btn subtle",
      type: "button",
      "aria-label": "Refresh sessions",
      title: "Refresh sessions",
      on: { click: () => { void this.refreshSessions(); } },
    }, icon("refresh", 16));
    this.sessionList = h("div", { id: "session-list", class: "session-list", role: "list" });
    this.settingsNavBtn = h("button", {
      class: "nav-item",
      type: "button",
      on: { click: () => this.openSettings() },
    }, icon("settings", 18), h("span", { text: "Settings & connections" }));
    this.themeBtn = h("button", {
      class: "nav-item theme-toggle",
      type: "button",
      on: { click: () => this.cycleTheme() },
    });
    this.deviceLine = h("div", { class: "device-line" });
    this.sidebar = h(
      "nav",
      { id: "sidebar", class: "sidebar", "aria-label": "Sessions and navigation" },
      h("div", { class: "brand-row" },
        h("div", { class: "brand" }, brandMark(26), h("span", { class: "wordmark", text: "Machina" })),
        this.closeSidebarBtn,
      ),
      h("div", { class: "sidebar-top" }, this.newSessionBtn, this.newSessionRegion),
      h("div", { class: "sidebar-scroll" },
        h("div", { class: "section-row" },
          h("h2", { class: "section-label", text: "Sessions" }),
          this.refreshSessionsBtn,
        ),
        this.sessionList,
      ),
      h("div", { class: "sidebar-footer" }, this.settingsNavBtn, this.themeBtn, this.deviceLine),
    );
    this.sidebarBackdrop = h("div", {
      class: "backdrop sidebar-backdrop",
      hidden: true,
      on: { click: () => this.setSidebarOpen(false) },
    });

    // Workspace column
    this.menuBtn = h("button", {
      class: "icon-btn menu-btn",
      type: "button",
      "aria-label": "Open sessions",
      "aria-controls": "sidebar",
      "aria-expanded": "false",
      on: { click: () => this.setSidebarOpen(true) },
    }, icon("menu"));
    this.headerTitleRegion = h("div", { class: "header-title-region" });
    this.headerActions = h("div", { class: "header-actions" });
    this.banner = h("div", { id: "banner", class: "banner", role: "status", "aria-live": "polite", hidden: true });
    this.transcript = h("div", {
      id: "transcript",
      class: "transcript",
      role: "log",
      "aria-live": "polite",
      "aria-relevant": "additions text",
      "aria-label": "Conversation transcript",
      tabindex: 0,
    });
    this.approvalsRegion = h("div", { id: "approvals-region", class: "approvals-region", "aria-live": "polite" });

    // Composer (built once; textarea focus/caret must survive streaming renders)
    this.queueRegion = h("div", { id: "queue-region", class: "queue-region", hidden: true });
    this.composerNotice = h("div", { id: "composer-notice", class: "composer-notice", role: "status", hidden: true });
    this.composerError = h("div", { id: "composer-error", class: "composer-error", role: "alert", hidden: true });
    this.composerInput = h("textarea", {
      id: "composer-input",
      class: "composer-input",
      rows: 1,
      placeholder: "Message the agent…",
      autocomplete: "off",
      spellcheck: true,
      "aria-label": "Message",
      "aria-describedby": "composer-hint",
    });
    this.composerInput.addEventListener("input", () => {
      const runtime = this.activeRuntime();
      if (runtime) runtime.draft = this.composerInput.value;
      this.updateComposerButtons();
    });
    this.composerInput.addEventListener("keydown", (event: KeyboardEvent) => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      const coarse = typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse)").matches;
      if (coarse) return;
      event.preventDefault();
      void this.submitComposer();
    });
    this.cancelBtn = h("button", {
      class: "icon-btn cancel-btn",
      type: "button",
      "aria-label": "Stop the running turn",
      title: "Stop turn",
      hidden: true,
      on: { click: () => void this.cancelActiveTurn() },
    }, icon("stop", 16));
    this.sendLabel = h("span", { class: "send-label", text: "Send" });
    this.sendBtn = h("button", {
      class: "btn primary send-btn",
      type: "button",
      disabled: true,
      on: { click: () => void this.submitComposer() },
    }, this.sendLabel, icon("send", 16));
    this.composerHint = h("div", {
      id: "composer-hint",
      class: "composer-hint",
      text: "Enter to send · Shift+Enter for a new line",
    });
    this.composerRoot = h(
      "div",
      { id: "composer", class: "composer" },
      this.queueRegion,
      this.composerNotice,
      this.composerError,
      h("div", { class: "composer-box" }, this.composerInput, h("div", { class: "composer-actions" }, this.cancelBtn, this.sendBtn)),
      this.composerHint,
    );
    this.conversationView = h(
      "section",
      { id: "conversation-view", class: "conversation-view", "aria-label": "Conversation" },
      this.transcript,
      this.approvalsRegion,
      this.composerRoot,
    );
    this.settingsView = h("section", { id: "settings-view", class: "settings-view", "aria-label": "Settings and connections", hidden: true });

    // Inspector
    this.inspectorBackdrop = h("div", {
      class: "backdrop inspector-backdrop",
      hidden: true,
      on: { click: () => this.setInspectorOpen(false) },
    });
    this.inspector = h("aside", { id: "inspector", class: "inspector", "aria-label": "Session details", hidden: true });

    this.shell = h(
      "div",
      { id: "shell", class: "app-shell", hidden: true },
      this.sidebarBackdrop,
      this.sidebar,
      h("div", { class: "workspace-column" },
        h("header", { class: "topbar" },
          this.menuBtn,
          this.headerTitleRegion,
          this.headerActions,
        ),
        this.banner,
        h("div", { class: "main-region" }, this.conversationView, this.settingsView),
      ),
      this.inspectorBackdrop,
      this.inspector,
    );
  }

  private openSettings(): void {
    this.view = "settings";
    this.setSidebarOpen(false);
    this.markAll();
    this.flushNow();
    void this.loadMeta();
    void this.refreshSessions();
    const heading = this.headerTitleRegion.querySelector<HTMLElement>("h1");
    heading?.focus({ preventScroll: true });
  }

  private backToConversation(): void {
    this.view = "workspace";
    this.markAll();
    this.flushNow();
    this.setInspectorOpen(false);
  }

  // ─── renderers: sidebar / new session / banner ──────────────────────────

  private renderSidebar(): void {
    this.sidebar.dataset.view = this.view;
    this.settingsNavBtn.classList.toggle("is-active", this.view === "settings");
    if (this.view === "settings") this.settingsNavBtn.setAttribute("aria-current", "page");
    else this.settingsNavBtn.removeAttribute("aria-current");
    this.updateThemeButton();
    const meta = this.meta;
    if (meta?.device) {
      this.deviceLine.replaceChildren(icon("lock", 14), h("span", { text: meta.device.label || "Paired device" }));
    } else if (meta) {
      this.deviceLine.replaceChildren(icon("lock", 14), h("span", { text: "Operator API key" }));
    } else {
      this.deviceLine.replaceChildren(icon("lock", 14), h("span", { text: "Connecting to host…" }));
    }

    const rows = this.orderedSessions();
    if (this.sessionsLoading && !this.sessionsLoaded) {
      this.sessionList.replaceChildren(
        h("div", { class: "skeleton-list", "aria-busy": "true", "aria-label": "Loading sessions" },
          h("div", { class: "skeleton-row" }),
          h("div", { class: "skeleton-row short" }),
          h("div", { class: "skeleton-row" }),
        ),
      );
      return;
    }
    if (!rows.length) {
      this.sessionList.replaceChildren(
        h("div", { class: "sidebar-empty" },
          h("p", { class: "sidebar-empty-title", text: "No sessions yet" }),
          h("p", { class: "sidebar-empty-copy", text: "Start a session to give the agent its first task." }),
          h("button", { class: "btn secondary btn-block", type: "button", on: { click: () => this.openNewSessionForm() } },
            icon("plus", 16), h("span", { text: "Start a session" }),
          ),
        ),
      );
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const session of rows) {
      const runtime = this.runtimes.get(session.id);
      const active = this.selectedId === session.id && this.view === "workspace";
      const running = Boolean(runtime ? isRunning(runtime) : session.running);
      const approvals = session.pendingApprovals ?? 0;
      const relative = formatRelativeTime(session.lastActivity);
      const metaLine = h("div", { class: "session-meta" },
        session.kind === "resident"
          ? h("span", { class: "session-kind" }, icon("sparkles", 12), h("span", { text: "Maki" }))
          : h("span", { class: `mode-chip mode-${session.executionMode || "ask"}` },
            session.executionMode === "sandbox" ? icon("shield", 12) : null,
            h("span", { text: modeLabel(session.executionMode) }),
          ),
        running
          ? h("span", { class: "session-running" }, h("span", { class: "pulse-dot", "aria-hidden": "true" }), h("span", { text: "Running" }))
          : (relative ? h("span", { class: "session-time", text: relative }) : null),
        approvals > 0
          ? h("span", { class: "session-alert" }, icon("alert", 12), h("span", { text: `${approvals} approval${approvals === 1 ? "" : "s"}` }))
          : null,
      );
      const button = h(
        "button",
        {
          type: "button",
          class: `session-row${active ? " is-active" : ""}${running ? " is-running" : ""}`,
          role: "listitem",
          "aria-current": active ? "true" : undefined,
          dataset: { sessionId: session.id },
          on: { click: () => this.selectSession(session.id) },
        },
        h("span", { class: "session-title", text: titleForSession(session) }),
        metaLine,
      );
      fragment.appendChild(button);
    }
    this.sessionList.replaceChildren(fragment);
  }

  private renderNewSession(): void {
    this.newSessionBtn.hidden = this.newSessionOpen;
    this.newSessionRegion.hidden = !this.newSessionOpen;
    if (!this.newSessionOpen) {
      this.newSessionRegion.replaceChildren();
      return;
    }
    const meta = this.meta;
    const allowed = meta?.modes.allowed ?? ["ask"];
    const sandboxReady = Boolean(meta?.sandbox.ready);
    const sandboxReason = meta?.sandbox.reason || "No isolated sandbox backend is ready on the host.";
    const modes = allowed.length ? allowed : ["ask"];
    const modeOptions = modes.map((mode) => {
      const disabled = mode === "sandbox" && !sandboxReady;
      const input = h("input", {
        type: "radio",
        name: "new-session-mode",
        value: mode,
        checked: this.newSessionMode === mode,
        disabled,
        on: {
          change: () => {
            this.newSessionMode = mode;
            this.updateNewSessionModeHint();
          },
        },
      });
      return h("label", {
        class: `mode-option${this.newSessionMode === mode ? " is-selected" : ""}${disabled ? " is-disabled" : ""}`,
        dataset: { mode },
      }, input, h("span", { class: "mode-option-text" },
        h("span", { class: "mode-option-name" }, this.modeIcon(mode), h("span", { text: modeLabel(mode) })),
        h("span", { class: "mode-option-desc", text: modeDescription(mode) }),
      ));
    });
    const titleInput = h("input", {
      id: "new-session-title",
      name: "session-title",
      class: "text-input",
      type: "text",
      maxlength: 200,
      placeholder: "Optional title",
      autocomplete: "off",
      value: this.newSessionTitle,
    });
    titleInput.addEventListener("input", () => {
      this.newSessionTitle = titleInput.value;
    });
    const workspaceInput = h("input", {
      id: "new-session-workspace",
      name: "session-workspace",
      class: "text-input",
      type: "text",
      maxlength: 500,
      placeholder: "Host default (relative folder)",
      autocomplete: "off",
      spellcheck: false,
      value: this.newSessionWorkspace,
    });
    workspaceInput.addEventListener("input", () => {
      this.newSessionWorkspace = workspaceInput.value;
    });
    const form = h(
      "form",
      {
        class: "new-session-form",
        novalidate: true,
        on: {
          submit: (event: Event) => {
            event.preventDefault();
            void this.submitNewSession();
          },
        },
      },
      h("h2", { class: "new-session-heading", text: "New session" }),
      h("div", { class: "field" },
        h("label", { class: "field-label", for: "new-session-title", text: "Title" }),
        titleInput,
      ),
      h("fieldset", { class: "field mode-fieldset" },
        h("legend", { class: "field-label", text: "Execution mode" }),
        h("div", { class: "mode-options" }, modeOptions),
        h("p", { class: "field-hint", id: "new-session-mode-hint", "aria-live": "polite" }),
        !sandboxReady && modes.includes("sandbox")
          ? h("p", { class: "field-hint warn", text: `Sandbox unavailable: ${sandboxReason}` })
          : null,
      ),
      h("details", { class: "advanced-disclosure" },
        h("summary", { text: "Workspace folder" }),
        h("div", { class: "field" },
          h("label", { class: "field-label", for: "new-session-workspace", text: "Subfolder inside the host workspace" }),
          workspaceInput,
          h("p", {
            class: "field-hint",
            text: meta?.operator
              ? "Relative to the host workspace root, or an absolute folder inside it. Leave empty for the root."
              : "A relative folder inside the host workspace. Leave empty for the workspace root.",
          }),
        ),
      ),
      this.newSessionError
        ? h("div", { class: "inline-alert error", role: "alert", text: this.newSessionError })
        : null,
      h("div", { class: "form-actions" },
        h("button", { class: "btn primary", type: "submit", disabled: this.newSessionBusy, text: this.newSessionBusy ? "Creating…" : "Create session" }),
        h("button", { class: "btn ghost", type: "button", on: { click: () => this.closeNewSessionForm() }, text: "Cancel" }),
      ),
    );
    this.newSessionRegion.replaceChildren(form);
    this.updateNewSessionModeHint();
    for (const option of this.newSessionRegion.querySelectorAll<HTMLLabelElement>(".mode-option")) {
      const input = option.querySelector<HTMLInputElement>("input");
      option.classList.toggle("is-selected", Boolean(input?.checked));
    }
  }

  private modeIcon(mode: string): Node {
    if (mode === "sandbox") return icon("shield", 15);
    if (mode === "full") return icon("alert", 15);
    if (mode === "workspace") return icon("terminal", 15);
    return icon("lock", 15);
  }

  private updateNewSessionModeHint(): void {
    const hint = this.newSessionRegion.querySelector<HTMLElement>("#new-session-mode-hint");
    if (hint) hint.textContent = modeDescription(this.newSessionMode);
  }

  private openInspector(): void {
    this.setInspectorOpen(!this.inspectorOpen);
  }

  // ─── renderers: header / banner / transcript / approvals / composer ─────

  private renderHeader(): void {
    this.shell.dataset.view = this.view;
    const workspaceVisible = this.view === "workspace";
    this.conversationView.hidden = !workspaceVisible;
    this.settingsView.hidden = workspaceVisible;
    this.composerRoot.hidden = !workspaceVisible || !this.selectedId;
    const runtime = this.activeRuntime();

    if (!workspaceVisible) {
      this.headerTitleRegion.replaceChildren(
        h("h1", { class: "header-title", tabindex: -1, text: "Settings & connections" }),
      );
      this.headerActions.replaceChildren(
        h("button", {
          class: "btn secondary back-btn",
          type: "button",
          "aria-label": "Back to conversation",
          on: { click: () => this.backToConversation() },
        },
          icon("back", 16),
          h("span", { class: "wide-only", text: "Back to conversation" }),
          h("span", { class: "compact-only", text: "Back" }),
        ),
      );
      return;
    }
    if (!runtime) {
      this.headerTitleRegion.replaceChildren(
        h("h1", { class: "header-title", tabindex: -1, text: "Machina" }),
      );
      this.headerActions.replaceChildren();
      return;
    }
    const session = runtime.session;
    const mode = session.executionMode || "ask";
    const running = isRunning(runtime);
    const statusText = runtime.live?.status === "stopping"
      ? "Stopping…"
      : runtime.session.activeTurnId && running
        ? "Running"
        : running
          ? "Starting…"
          : session.kind === "resident"
            ? (this.residentStatus?.paused ? "Paused" : "Ready")
            : "Idle";
    const streamNotice = runtime.streamState === "reconnecting"
      ? (runtime.streamDetail || "Reconnecting…")
      : runtime.streamState === "connecting"
        ? "Connecting…"
        : runtime.streamState === "error"
          ? (runtime.streamError || "Stream disconnected")
          : "";
    this.headerTitleRegion.replaceChildren(
      h("h1", { class: "header-title", id: "session-title", tabindex: -1, text: titleForSession(session) }),
      h("div", { class: "header-meta" },
        h("span", { class: `chip mode-chip mode-${mode}`, title: modeDescription(mode) },
          mode === "sandbox" ? icon("shield", 13) : null,
          h("span", { text: modeLabel(mode) }),
        ),
        session.kind === "resident"
          ? h("span", { class: "chip kind-chip" }, icon("sparkles", 13), h("span", { text: "Maki" }))
          : null,
        h("span", { class: `run-chip${running ? " is-running" : ""}`, role: "status" },
          running ? h("span", { class: "pulse-dot", "aria-hidden": "true" }) : h("span", { class: "idle-dot", "aria-hidden": "true" }),
          h("span", { text: statusText }),
        ),
        session.pendingApprovals > 0
          ? h("span", { class: "chip chip-warn" }, icon("alert", 13), h("span", { text: `${session.pendingApprovals} pending` }))
          : null,
        streamNotice && runtime.streamState !== "live"
          ? h("span", {
            class: `stream-chip stream-${runtime.streamState}`,
            role: "status",
            title: streamNotice,
          }, icon(runtime.streamState === "error" ? "alert" : "refresh", 13), h("span", { text: streamNotice }))
          : null,
      ),
    );
    const detailsBtn = h("button", {
      class: "btn secondary details-btn",
      type: "button",
      "aria-expanded": String(this.inspectorOpen),
      "aria-controls": "inspector",
      on: { click: () => this.openInspector() },
    }, icon("info", 16), h("span", { text: "Details" }));
    this.detailsButton = detailsBtn;
    const actions: Node[] = [];
    if (runtime.streamState === "error") {
      actions.push(h("button", {
        class: "btn ghost",
        type: "button",
        on: { click: () => this.restartStreams() },
      }, icon("refresh", 16), h("span", { text: "Reconnect" })));
    }
    actions.push(detailsBtn);
    this.headerActions.replaceChildren(...actions);
    this.updateOverlayState();
  }

  private renderBanner(): void {
    const items: Node[] = [];
    if (!this.online) {
      items.push(h("div", { class: "banner-item offline" }, icon("wifiOff", 16), h("span", { text: "You're offline. Machina will reconnect when the network returns." })));
    }
    if (this.globalError) {
      items.push(h("div", { class: "banner-item error" }, icon("alert", 16), h("span", { text: this.globalError }),
        h("button", { class: "btn small secondary", type: "button", on: { click: () => { void this.refreshAll(); } }, text: "Retry" }),
      ));
    }
    if (this.metaError) {
      items.push(h("div", { class: "banner-item error" }, icon("alert", 16), h("span", { text: `Host settings: ${this.metaError}` }),
        h("button", { class: "btn small secondary", type: "button", on: { click: () => { void this.loadMeta(); } }, text: "Retry" }),
      ));
    }
    if (!items.length) {
      this.banner.hidden = true;
      this.banner.replaceChildren();
      return;
    }
    this.banner.hidden = false;
    this.banner.replaceChildren(...items);
  }

  private renderTranscript(): void {
    if (this.view !== "workspace") return;
    const el = this.transcript;
    const runtime = this.activeRuntime();
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 140;
    if (!runtime) {
      if (this.sessionsLoading && !this.sessionsLoaded) {
        el.replaceChildren(h("div", { class: "transcript-loading", "aria-busy": "true", "aria-label": "Loading" },
          h("div", { class: "skeleton-bubble" }),
          h("div", { class: "skeleton-bubble short" }),
        ));
        return;
      }
      el.replaceChildren(this.emptyState());
      return;
    }
    if (runtime.historyLoading && !runtime.historyLoaded) {
      el.replaceChildren(h("div", { class: "transcript-loading", "aria-busy": "true", "aria-label": "Loading conversation" },
        h("div", { class: "skeleton-line short" }),
        h("div", { class: "skeleton-bubble" }),
        h("div", { class: "skeleton-line short" }),
        h("div", { class: "skeleton-bubble short" }),
      ));
      return;
    }
    if (runtime.historyError && !runtime.historyLoaded) {
      el.replaceChildren(h("div", { class: "state-card error-card", role: "alert" },
        icon("alert", 22),
        h("h2", { text: "Couldn't load this conversation" }),
        h("p", { text: runtime.historyError }),
        h("button", {
          class: "btn primary",
          type: "button",
          on: { click: () => { runtime.historyError = null; void this.ensureHistory(runtime.session.id); } },
        }, icon("refresh", 16), h("span", { text: "Retry" })),
      ));
      return;
    }
    const fragment = document.createDocumentFragment();
    if (!runtime.messages.length && !runtime.live) {
      fragment.appendChild(this.conversationEmptyState(runtime));
    } else {
      for (const message of runtime.messages) {
        fragment.appendChild(this.renderMessage(message, runtime));
      }
      if (runtime.live) fragment.appendChild(this.renderLiveTurn(runtime));
    }
    el.replaceChildren(fragment);
    if (this.forceScroll || nearBottom) {
      el.scrollTop = el.scrollHeight;
    }
    this.forceScroll = false;
  }

  private emptyState(): HTMLElement {
    return h("div", { class: "state-card welcome-card" },
      brandMark(44),
      h("h2", { text: "Start a session" }),
      h("p", {
        text: "Give the agent a task, then follow its work, steer it mid-turn, and approve anything sensitive from here.",
      }),
      h("button", { class: "btn primary", type: "button", on: { click: () => this.openNewSessionForm() } },
        icon("plus", 16), h("span", { text: "New session" }),
      ),
    );
  }

  private conversationEmptyState(runtime: SessionRuntime): HTMLElement {
    const suggestions = runtime.session.kind === "resident"
      ? [
        "What are you working on right now?",
        "Summarize what changed since yesterday.",
        "Check for anything that needs my approval.",
      ]
      : [
        "Inspect this workspace and summarize its architecture.",
        "Run the test suite and fix what fails.",
        "List the open TODOs and propose a short plan.",
      ];
    return h("div", { class: "state-card welcome-card" },
      h("div", { class: "welcome-mark" }, runtime.session.kind === "resident" ? icon("sparkles", 26) : brandMark(40)),
      h("h2", { text: runtime.session.kind === "resident" ? "Talk to Maki" : "What should we work on?" }),
      h("p", {
        text: runtime.session.kind === "resident"
          ? "Maki is your resident companion. Replies stream here, and approvals show up inline."
          : "Type a message below to start a turn. You can queue steering while it runs or stop it at any time.",
      }),
      h("div", { class: "suggestion-list", role: "group", "aria-label": "Suggested prompts" },
        suggestions.map((text) => h("button", {
          class: "suggestion",
          type: "button",
          on: {
            click: () => {
              const current = this.activeRuntime();
              if (!current) return;
              current.draft = text;
              this.composerInput.value = text;
              this.updateComposerButtons();
              this.composerInput.focus();
            },
          },
        }, icon("sparkles", 14), h("span", { text })),
        ),
      ),
    );
  }

  private renderMessage(message: UiMessage, runtime: SessionRuntime): HTMLElement {
    if (message.kind === "user") {
      return h("article", { class: `msg msg-user${message.pending ? " is-pending" : ""}`, dataset: { messageId: message.id } },
        h("div", { class: "msg-user-body" },
          h("div", { class: "msg-body user-text", text: message.content }),
          h("div", { class: "msg-user-meta" },
            message.pending ? h("span", { class: "pending-tag", text: "Sending…" }) : null,
            h("span", { class: "sr-only", text: "You" }),
          ),
        ),
      );
    }
    if (message.kind === "system") {
      const iconName = message.level === "error" ? "alert" : message.level === "warning" ? "alert" : "info";
      return h("div", {
        class: `sys-note sys-${message.level}`,
        role: message.level === "error" ? "alert" : "status",
        dataset: { messageId: message.id },
      }, icon(iconName, 15), h("span", { text: message.content }));
    }
    const roleName = runtime.session.kind === "resident" ? "Maki" : "Machina";
    const body = h("div", { class: "msg-body prose" });
    if (message.tools?.length) body.appendChild(this.renderToolList(message.tools));
    if (message.content) {
      if (message.streaming) {
        appendInline(body, message.content);
      } else {
        body.appendChild(renderMarkdown(message.content));
      }
    }
    const footer = this.renderAssistantFooter(message, roleName);
    return h("article", {
      class: `msg msg-assistant${message.streaming ? " is-streaming" : ""}${message.status && message.status !== "completed" ? ` status-${message.status}` : ""}`,
      dataset: { messageId: message.id },
    },
      h("div", { class: "msg-assistant-head" },
        h("span", { class: `avatar${runtime.session.kind === "resident" ? " avatar-maki" : ""}`, "aria-hidden": "true" },
          runtime.session.kind === "resident" ? icon("sparkles", 14) : brandMark(22),
        ),
        h("span", { class: "msg-role", text: roleName }),
        message.status && message.status !== "completed"
          ? h("span", { class: `chip status-chip status-${message.status}`, text: message.status === "cancelled" ? "Cancelled" : message.status === "failed" ? "Failed" : message.status === "aborted" ? "Interrupted" : message.status })
          : null,
      ),
      body,
      footer,
    );
  }

  private renderAssistantFooter(message: { content: string; status?: string; usage?: { tokens?: number; iterations?: number; toolCalls?: number }; streaming?: boolean; turnId?: string }, roleName: string): HTMLElement | null {
    if (message.streaming) return null;
    const items: Node[] = [];
    if (message.usage?.tokens) items.push(h("span", { class: "msg-meta-item", text: `${formatTokens(message.usage.tokens)} tokens` }));
    if (message.usage?.toolCalls) items.push(h("span", { class: "msg-meta-item", text: `${message.usage.toolCalls} tool${message.usage.toolCalls === 1 ? "" : "s"}` }));
    if (message.content) {
      const copyBtn = h("button", {
        class: "copy-btn msg-copy",
        type: "button",
        "aria-label": `Copy ${roleName} reply`,
        on: {
          click: () => {
            const done = (ok: boolean) => {
              copyBtn.textContent = ok ? "Copied" : "Copy failed";
              this.addTimer(() => { copyBtn.textContent = "Copy"; }, 1500);
            };
            const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
            if (clipboard?.writeText) clipboard.writeText(message.content).then(() => done(true)).catch(() => done(false));
            else done(false);
          },
        },
      }, "Copy");
      items.push(copyBtn);
    }
    if (!items.length) return null;
    return h("div", { class: "msg-footer" }, items);
  }

  private renderToolList(tools: UiToolCall[]): HTMLElement {
    const list = h("div", { class: "tool-list", role: "list", "aria-label": "Tool activity" });
    for (const tool of tools) {
      const statusText = toolStatusText(tool);
      const summaryIcon = tool.status === "running"
        ? h("span", { class: "tool-spinner", "aria-hidden": "true" })
        : icon(tool.status === "failed" ? "alert" : tool.status === "paused" ? "shield" : "check", 14);
      const detailsChildren: Node[] = [];
      if (tool.args !== undefined) {
        detailsChildren.push(h("div", { class: "tool-field" }, h("span", { class: "tool-field-label", text: "Arguments" }), h("pre", { tabindex: 0, text: codePointPreview(tool.args) })));
      }
      if (tool.result !== undefined && tool.result !== "") {
        detailsChildren.push(h("div", { class: "tool-field" }, h("span", { class: "tool-field-label", text: tool.status === "failed" ? "Error" : "Output" }), h("pre", { tabindex: 0, text: tool.result })));
      }
      if (!detailsChildren.length) {
        detailsChildren.push(h("p", { class: "field-hint", text: tool.status === "running" ? "Waiting for the tool to finish…" : "No details were recorded." }));
      }
      list.appendChild(h("details", {
        class: "tool-row",
        role: "listitem",
        open: tool.status === "failed",
        dataset: { status: tool.status },
      },
        h("summary", { class: "tool-summary" },
          h("span", { class: "tool-icon" }, summaryIcon),
          h("span", { class: "tool-name", text: tool.name }),
          h("span", { class: "tool-status", text: statusText }),
          icon("chevronDown", 14),
        ),
        h("div", { class: "tool-body" }, detailsChildren),
      ));
    }
    return list;
  }

  private renderLiveTurn(runtime: SessionRuntime): HTMLElement {
    const live = runtime.live;
    if (!live) return h("div", { hidden: true });
    const roleName = runtime.session.kind === "resident" ? "Maki" : "Machina";
    const body = h("div", { class: "msg-body prose" });
    if (live.tools.length) body.appendChild(this.renderToolList(live.tools));
    if (live.text) {
      const textWrap = h("div", { class: "live-text" });
      appendInline(textWrap, live.text);
      body.appendChild(textWrap);
    } else if (!live.error) {
      body.appendChild(h("p", { class: "thinking" },
        h("span", { class: "thinking-dots", "aria-hidden": "true" }, h("span"), h("span"), h("span")),
        h("span", { text: live.status === "stopping" ? "Stopping the turn…" : "Working on it…" }),
      ));
    }
    if (live.error) {
      body.appendChild(h("div", { class: "inline-alert error", role: "alert", text: live.error }));
    }
    const statusBits: string[] = [];
    if (live.status === "stopping") statusBits.push("Stopping…");
    if (runtime.streamState === "reconnecting") statusBits.push(runtime.streamDetail || "Reconnecting to stream…");
    if (runtime.streamState === "connecting") statusBits.push("Connecting to stream…");
    if (live.usage.tokens) statusBits.push(`${formatTokens(live.usage.tokens)} tokens`);
    return h("article", { class: "msg msg-assistant is-streaming", "aria-busy": live.status === "working" ? "true" : "false" },
      h("div", { class: "msg-assistant-head" },
        h("span", { class: `avatar${runtime.session.kind === "resident" ? " avatar-maki" : ""}`, "aria-hidden": "true" },
          runtime.session.kind === "resident" ? icon("sparkles", 14) : brandMark(22),
        ),
        h("span", { class: "msg-role", text: roleName }),
        h("span", { class: "streaming-tag", text: live.status === "stopping" ? "Stopping" : "Live" }),
      ),
      body,
      statusBits.length ? h("div", { class: "msg-footer" }, statusBits.map((text) => h("span", { class: "msg-meta-item", text }))) : null,
    );
  }

  private renderApprovals(): void {
    const region = this.approvalsRegion;
    const runtime = this.activeRuntime();
    if (this.view !== "workspace" || !runtime) {
      region.hidden = true;
      region.replaceChildren();
      return;
    }
    const approvals = runtime.approvals.filter((item) => item.status === "pending");
    if (!approvals.length && !runtime.approvalError) {
      region.hidden = true;
      region.replaceChildren();
      return;
    }
    region.hidden = false;
    const fragment = document.createDocumentFragment();
    for (const approval of approvals) {
      const proposal = approval.proposal ?? {};
      const tool = typeof proposal.tool === "string" ? proposal.tool : "";
      const captured = tool ? runtime.pausedToolArgs[tool] : undefined;
      const canResume = Boolean(approval.proposal_complete && tool && approval.turn_id && captured);
      const busy = Boolean(runtime.approvalBusy[approval.request_id]);
      const titleId = `approval-title-${approval.request_id}`;
      const details: Child[] = [];
      const argv = proposal.argv?.length ? proposal.argv.join(" ") : "";
      if (argv) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Command" }), h("dd", null, h("code", { text: argv }))));
      if (proposal.shell) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Shell" }), h("dd", null, h("code", { text: proposal.shell }))));
      if (proposal.cwd) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Working directory" }), h("dd", null, h("code", { text: proposal.cwd }))));
      if (proposal.targets?.length) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Targets" }), h("dd", null, h("code", { text: proposal.targets.join(", ") }))));
      if (proposal.network?.length) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Network" }), h("dd", null, h("code", { text: proposal.network.join(", ") }))));
      if (proposal.capabilities?.length) details.push(h("div", { class: "approval-field" }, h("dt", { text: "Capabilities" }), h("dd", null, h("code", { text: proposal.capabilities.join(", ") }))));
      details.push(h("div", { class: "approval-field" }, h("dt", { text: "Digest" }), h("dd", null, h("code", { title: approval.digest, text: shortId(approval.digest, 16) }))));
      const preview = approval.content_preview || proposal.shell || "";
      const card = h("section", { class: "approval-card", role: "group", "aria-labelledby": titleId },
        h("div", { class: "approval-head" },
          h("span", { class: "approval-icon", "aria-hidden": "true" }, icon("shield", 20)),
          h("div", { class: "approval-heading" },
            h("h2", { id: titleId, class: "approval-title", text: "Approval needed" }),
            h("p", { class: "approval-op", text: `${operationLabel(approval.operation)}${tool ? ` · ${tool}` : ""}` }),
          ),
          h("span", { class: "chip chip-warn", text: "Waiting" }),
        ),
        approval.target ? h("p", { class: "approval-target", text: approval.target }) : null,
        h("details", { class: "approval-details" },
          h("summary", { text: "Review exact action" }),
          h("dl", { class: "approval-grid" }, details),
          preview ? h("pre", { class: "approval-preview", tabindex: 0, text: preview }) : null,
        ),
        h("div", { class: "approval-actions" },
          h("button", {
            class: "btn primary",
            type: "button",
            disabled: busy,
            on: { click: () => void this.resolveApproval(runtime, approval, "approved", "once") },
          }, icon("check", 16), h("span", { text: busy ? "Working…" : (canResume ? "Approve & continue" : "Approve once") })),
          h("button", {
            class: "btn secondary",
            type: "button",
            disabled: busy,
            on: { click: () => void this.resolveApproval(runtime, approval, "approved", "session") },
          }, h("span", { text: "Approve for session" })),
          h("button", {
            class: "btn ghost danger-text",
            type: "button",
            disabled: busy,
            on: { click: () => void this.resolveApproval(runtime, approval, "denied", "once") },
          }, h("span", { text: "Deny" })),
        ),
        !canResume
          ? h("p", { class: "field-hint", text: "This view doesn't have the original tool arguments needed to continue automatically. Approving records the decision; the agent can then retry the step." })
          : null,
      );
      fragment.appendChild(card);
    }
    if (runtime.approvalError) {
      fragment.appendChild(h("div", { class: "inline-alert error approval-error", role: "alert", text: runtime.approvalError }));
    }
    region.replaceChildren(fragment);
  }

  private updateComposer(): void {
    const runtime = this.activeRuntime();
    const visible = this.view === "workspace" && Boolean(runtime);
    this.composerRoot.hidden = !visible;
    if (!runtime || !visible) {
      this.queueRegion.hidden = true;
      this.composerNotice.hidden = true;
      this.composerError.hidden = true;
      return;
    }
    if (this.composerInput.value !== runtime.draft) this.composerInput.value = runtime.draft;
    const running = isRunning(runtime);
    const resident = runtime.session.kind === "resident";
    this.composerInput.placeholder = !runtime.historyLoaded
      ? "Loading conversation…"
      : running
        ? "Steer the running turn…"
        : resident
          ? "Message Maki…"
          : "Message the agent…";
    this.composerInput.setAttribute("aria-label", running ? "Steer the running turn" : "Message");
    this.composerInput.disabled = !runtime.historyLoaded;
    this.composerError.hidden = !runtime.error;
    this.composerError.textContent = runtime.error ?? "";
    this.composerNotice.hidden = !runtime.notice;
    this.composerNotice.textContent = runtime.notice ?? "";
    this.composerHint.textContent = running
      ? "The turn is running. Enter queues steering for the next safe step; Stop cancels it."
      : "Enter to send · Shift+Enter for a new line";
    // Steering queue
    const activeSteering = runtime.steering.filter((item) => !item.retained);
    if (activeSteering.length && (running || runtime.steering.length > 0)) {
      this.queueRegion.hidden = false;
      const chips = activeSteering.map((item) => h("li", { class: "queue-item" },
        icon("steer", 14),
        h("span", { class: "queue-text", title: item.text, text: item.text }),
        h("button", {
          class: "icon-btn tiny",
          type: "button",
          "aria-label": `Remove queued steering: ${item.text.slice(0, 48)}`,
          title: "Remove steering",
          on: { click: () => void this.removeSteeringItem(runtime, item.id) },
        }, icon("close", 13)),
      ));
      this.queueRegion.replaceChildren(
        h("span", { class: "queue-label", text: "Queued steering" }),
        h("ul", { class: "queue-list" }, chips),
      );
    } else {
      this.queueRegion.hidden = true;
      this.queueRegion.replaceChildren();
    }
    this.cancelBtn.hidden = !running;
    this.cancelBtn.disabled = runtime.cancelling;
    this.cancelBtn.setAttribute("aria-label", runtime.cancelling ? "Stopping the turn" : "Stop the running turn");
    this.cancelBtn.title = runtime.cancelling ? "Stopping…" : "Stop turn";
    this.updateComposerButtons();
  }

  private updateComposerButtons(): void {
    const runtime = this.activeRuntime();
    if (!runtime) return;
    const running = isRunning(runtime);
    const hasText = runtime.draft.trim().length > 0;
    const ready = runtime.historyLoaded && hasText && !runtime.sending;
    this.sendBtn.disabled = !ready;
    this.sendBtn.classList.toggle("is-steer", running);
    this.sendLabel.textContent = runtime.sending ? (running ? "Queuing…" : "Sending…") : running ? "Steer" : "Send";
    this.sendBtn.setAttribute("aria-label", running ? "Queue steering" : "Send message");
    this.sendBtn.replaceChildren(this.sendLabel, icon(running ? "steer" : "send", 16));
  }

  // ─── renderers: settings / inspector ────────────────────────────────────

  private renderSettings(): void {
    if (this.view !== "settings") return;
    const meta = this.meta;
    const host = this.settingsView;
    if (!meta) {
      host.replaceChildren(
        h("div", { class: "settings-page" },
          h("div", { class: "state-card", "aria-busy": "true" },
            h("h2", { text: "Loading host settings…" }),
            h("div", { class: "skeleton-line" }),
            h("div", { class: "skeleton-line short" }),
          ),
          this.metaError
            ? h("div", { class: "inline-alert error", role: "alert", text: this.metaError })
            : null,
          h("button", { class: "btn secondary", type: "button", on: { click: () => { void this.loadMeta(); } } }, icon("refresh", 16), h("span", { text: "Retry" })),
        ),
      );
      return;
    }
    const sandbox = meta.sandbox;
    const sandboxStateClass = sandbox.ready ? "ok" : sandbox.state === "degraded" ? "warn" : "error";
    const sandboxBadge = sandbox.ready ? "Ready" : sandbox.state === "degraded" ? "Degraded" : "Unavailable";
    const scopeDescriptions: Record<string, string> = {
      chat: "Read sessions, start turns, steer, cancel",
      events: "Follow live/replayed turn events",
      approve: "Review and resolve approvals",
      "resident:read": "See Maki's status",
      "resident:write": "Talk to Maki",
      sandbox: "Run sessions pinned to isolated sandbox mode",
    };
    const device = meta.device;
    const deviceLabel = device ? (device.label || "Paired device") : "Operator API key";
    const scopeChips = meta.scopes.map((scope) => h("li", {
      class: "scope-chip",
      title: scopeDescriptions[scope] ?? scope,
    }, h("code", { text: scope }), h("span", { text: scopeDescriptions[scope] ?? "" })));

    const mcpRows = meta.mcp.length
      ? meta.mcp.map((server) => h("li", { class: "mcp-row" },
        h("div", { class: "mcp-main" },
          h("span", { class: "mcp-name", text: server.displayName || server.id }),
          h("span", { class: "mcp-meta", text: `${server.transport || "mcp"} · ${server.enabled ? "enabled" : "disabled"}${server.serverName ? ` · ${server.serverName}` : ""}` }),
          server.error ? h("span", { class: "mcp-error", text: server.error }) : null,
        ),
        h("span", { class: `state-chip state-${server.error ? "error" : server.state === "connected" ? "ok" : "idle"}`, text: server.state || "disconnected" }),
      ))
      : [h("li", { class: "empty-line", text: "No MCP servers are configured on the host. Manage them on the host with /mcp." })];

    host.replaceChildren(
      h("div", { class: "settings-page" },
        h("div", { class: "settings-intro" },
          h("p", { text: "Read-only view of this connection and the host. Provider secrets and credentials never cross this page." }),
          h("button", { class: "btn secondary", type: "button", on: { click: () => { void this.refreshAll(); } } }, icon("refresh", 16), h("span", { text: "Refresh" })),
        ),
        h("section", { class: "settings-section", "aria-labelledby": "settings-connection" },
          h("h2", { id: "settings-connection", text: "This connection" }),
          h("div", { class: "settings-row" },
            h("div", null,
              h("p", { class: "settings-value", text: deviceLabel }),
              h("p", { class: "settings-caption", text: device
                ? `Paired device${device.expiresAt ? ` · expires ${formatRelativeTime(device.expiresAt)}` : ""}`
                : `${meta.authMethod === "oidc" ? "OIDC operator" : "Operator API key"} · full host authority` }),
            ),
            h("span", { class: "state-chip state-ok", text: "Connected" }),
          ),
          h("ul", { class: "scope-list", "aria-label": "Granted scopes" }, scopeChips),
          h("div", { class: "settings-actions" },
            h("button", { class: "btn secondary", type: "button", on: { click: () => this.signOut() } }, icon("logout", 16), h("span", { text: "Sign out on this browser" })),
          ),
          h("p", { class: "field-hint", text: "Signing out forgets the credential in this browser. To end access remotely, revoke the device on the host." }),
        ),
        h("section", { class: "settings-section", "aria-labelledby": "settings-sandbox" },
          h("h2", { id: "settings-sandbox", text: "Sandbox & execution modes" }),
          h("div", { class: "settings-row" },
            h("div", null,
              h("p", { class: "settings-value", text: sandbox.ready ? `${sandbox.backend} · ${sandbox.isolation} isolation` : "Isolated execution is not available" }),
              h("p", { class: "settings-caption", text: sandbox.ready
                ? "Sandbox sessions run terminal commands inside the isolated backend."
                : "Sandbox sessions are refused server-side. Nothing falls back to host execution." }),
            ),
            h("span", { class: `state-chip state-${sandboxStateClass}`, text: sandboxBadge }),
          ),
          !sandbox.ready && sandbox.reason ? h("p", { class: "inline-alert warn", text: sandbox.reason }) : null,
          h("p", { class: "settings-caption", text: `Modes allowed for this credential: ${meta.modes.allowed.map(modeLabel).join(", ")}. Default: ${modeLabel(meta.modes.default)}.` }),
        ),
        h("section", { class: "settings-section", "aria-labelledby": "settings-host" },
          h("h2", { id: "settings-host", text: "Host" }),
          h("dl", { class: "settings-grid" },
            h("div", null, h("dt", { text: "Workspace root" }), h("dd", null, h("code", { class: "break-all", text: meta.workspace.root || "Not set" }))),
            h("div", null, h("dt", { text: "Default model" }), h("dd", { text: `${meta.model.provider || "default"} · ${meta.model.model || "default"}` })),
            h("div", null, h("dt", { text: "Version" }), h("dd", { text: `Machina v${meta.version}` })),
          ),
        ),
        h("section", { class: "settings-section", "aria-labelledby": "settings-mcp" },
          h("h2", { id: "settings-mcp", text: "Connections & MCP" }),
          h("p", { class: "settings-caption", text: "Configured MCP servers on the host. This page is read-only; manage servers from the host terminal." }),
          h("ul", { class: "mcp-list" }, mcpRows),
        ),
      ),
    );
  }

  private renderInspector(): void {
    const runtime = this.activeRuntime();
    const visible = this.inspectorOpen && this.view === "workspace" && Boolean(runtime);
    this.inspector.hidden = !visible;
    this.inspectorBackdrop.hidden = !(visible && isCompactSidebar());
    if (!visible || !runtime) {
      this.inspector.replaceChildren();
      this.inspectorCloseBtn = null;
      this.updateOverlayState();
      return;
    }
    const session = runtime.session;
    const meta = this.meta;
    const allowed = meta?.modes.allowed ?? ["ask"];
    const currentMode = session.executionMode || "ask";
    const sandboxReady = Boolean(meta?.sandbox.ready);
    const isResident = session.kind === "resident";
    const workspaceRoot = meta?.workspace.root
      ? (session.workspaceRoot ? `${meta.workspace.root.replace(/\/+$/, "")}/${session.workspaceRoot}` : meta.workspace.root)
      : (session.workspaceRoot || "Host default");

    const closeBtn = h("button", {
      class: "icon-btn",
      type: "button",
      "aria-label": "Close session details",
      on: { click: () => this.setInspectorOpen(false) },
    }, icon("close"));
    this.inspectorCloseBtn = closeBtn;

    const header = h("div", { class: "inspector-head" },
      h("h2", { class: "inspector-title", text: "Session details" }),
      closeBtn,
    );

    const sessionSection = h("section", { class: "inspector-section", "aria-labelledby": "insp-session" },
      h("h3", { id: "insp-session", text: "Session" }),
      h("div", { class: "detail-status" },
        h("span", { class: `run-chip${isRunning(runtime) ? " is-running" : ""}` },
          isRunning(runtime) ? h("span", { class: "pulse-dot", "aria-hidden": "true" }) : h("span", { class: "idle-dot", "aria-hidden": "true" }),
          h("span", { text: isRunning(runtime) ? "Running" : "Idle" }),
        ),
        runtime.session.activeTurnId
          ? h("span", { class: "detail-caption", text: `Turn ${shortId(runtime.session.activeTurnId, 12)}` })
          : null,
      ),
      h("dl", { class: "settings-grid" },
        h("div", null, h("dt", { text: "Agent" }), h("dd", { text: session.agent || "harness" })),
        h("div", null, h("dt", { text: "Model" }), h("dd", { text: `${session.provider || "default"} · ${session.model || "default"}` })),
        h("div", null, h("dt", { text: "Last activity" }), h("dd", { text: formatRelativeTime(session.lastActivity) || "Unknown" })),
        h("div", null, h("dt", { text: "Session ID" }), h("dd", null, h("code", { class: "break-all", title: session.id, text: shortId(session.id, 12) }))),
        h("div", null, h("dt", { text: "Workspace" }), h("dd", null, h("code", { class: "break-all", text: workspaceRoot }))),
      ),
      isResident && this.residentStatus
        ? h("p", { class: "field-hint", text: `Maki: ${this.residentStatus.paused ? "paused" : "active"} · autonomy ${this.residentStatus.autonomyMode ?? "ask"} · ${this.residentStatus.pendingApprovals} pending approval(s)` })
        : null,
    );

    let modeSection: HTMLElement;
    if (isResident) {
      modeSection = h("section", { class: "inspector-section", "aria-labelledby": "insp-mode" },
        h("h3", { id: "insp-mode", text: "Execution mode" }),
        h("p", { class: "mode-readout" }, h("span", { class: `mode-chip mode-${currentMode}` }, h("span", { text: modeLabel(currentMode) })),
          h("span", { class: "field-hint", text: "Maki's execution mode is managed on the host." }),
        ),
      );
    } else {
      const choices = (allowed.length ? allowed : ["ask"]).map((mode) => {
        const disabled = runtime.modeBusy || (mode === "sandbox" && !sandboxReady);
        return h("button", {
          type: "button",
          class: `mode-choice${mode === currentMode ? " is-active" : ""}`,
          "aria-pressed": String(mode === currentMode),
          disabled,
          title: mode === "sandbox" && !sandboxReady
            ? `Sandbox unavailable: ${meta?.sandbox.reason || "no isolated backend"}`
            : modeDescription(mode),
          on: { click: () => { void this.changeMode(runtime, mode); } },
        }, h("span", { class: "mode-choice-name" }, this.modeIcon(mode), h("span", { text: modeLabel(mode) })));
      });
      modeSection = h("section", { class: "inspector-section", "aria-labelledby": "insp-mode" },
        h("h3", { id: "insp-mode", text: "Execution mode" }),
        h("div", { class: "mode-choices", role: "group", "aria-label": "Execution mode" }, choices),
        h("p", { class: "field-hint", text: modeDescription(currentMode) }),
        !sandboxReady && allowed.includes("sandbox")
          ? h("p", { class: "field-hint warn", text: `Sandbox unavailable: ${meta?.sandbox.reason || "no isolated backend is ready."}` })
          : null,
        runtime.modeBusy ? h("p", { class: "field-hint", role: "status", text: "Updating mode…" }) : null,
        runtime.modeError ? h("div", { class: "inline-alert error", role: "alert", text: runtime.modeError }) : null,
      );
    }

    // Context section
    let contextBody: Child;
    if (runtime.contextLoading && !runtime.context) {
      contextBody = h("div", { class: "inspector-loading", "aria-busy": "true" }, h("div", { class: "skeleton-line" }), h("div", { class: "skeleton-line short" }));
    } else if (runtime.contextError && !runtime.context) {
      contextBody = h("div", { class: "inspector-error", role: "alert" }, h("p", { text: runtime.contextError }),
        h("button", { class: "btn small secondary", type: "button", on: { click: () => void this.loadContext(session.id, true) }, text: "Retry" }),
      );
    } else if (runtime.context) {
      const ctx = runtime.context;
      const chunks = ctx.chunks.slice(0, 12).map((chunk) => h("li", { class: "context-row" },
        h("div", { class: "context-row-head" },
          h("span", { class: "context-type", text: chunk.type.replace(/_/g, " ") }),
          h("span", { class: "context-tokens", text: `${formatTokens(chunk.tokens)} tok` }),
        ),
        h("p", { class: "context-preview", text: chunk.preview || "(empty)" }),
      ));
      contextBody = h("div", { class: "context-body" },
        h("div", { class: "context-usage" },
          h("progress", { max: Math.max(1, ctx.budget), value: Math.min(ctx.totalTokens, Math.max(1, ctx.budget)), "aria-label": "Context window usage" }),
          h("span", { class: "context-counts", text: `${formatTokens(ctx.totalTokens)} / ${formatTokens(ctx.budget)} tokens` }),
        ),
        ctx.goal ? h("p", { class: "context-goal", text: `Goal: ${ctx.goal}` }) : null,
        chunks.length ? h("ul", { class: "context-list" }, chunks) : h("p", { class: "empty-line", text: "No context chunks yet." }),
        ctx.chunks.length > 12 ? h("p", { class: "field-hint", text: `Showing 12 of ${ctx.chunks.length} recent chunks.` }) : null,
      );
    } else {
      contextBody = h("p", { class: "empty-line", text: "Open details to load session context." });
    }
    const contextSection = h("section", { class: "inspector-section", "aria-labelledby": "insp-context" },
      h("div", { class: "inspector-section-head" },
        h("h3", { id: "insp-context", text: "Context" }),
        h("button", { class: "icon-btn tiny", type: "button", "aria-label": "Refresh context", title: "Refresh context", on: { click: () => void this.loadContext(session.id, true) } }, icon("refresh", 14)),
      ),
      contextBody,
    );

    // Artifacts section
    let artifactsBody: Child;
    if (runtime.artifactsLoading && !runtime.artifacts) {
      artifactsBody = h("div", { class: "inspector-loading", "aria-busy": "true" }, h("div", { class: "skeleton-line" }), h("div", { class: "skeleton-line short" }));
    } else if (runtime.artifactsError && !runtime.artifacts) {
      artifactsBody = h("div", { class: "inspector-error", role: "alert" }, h("p", { text: runtime.artifactsError }),
        h("button", { class: "btn small secondary", type: "button", on: { click: () => void this.loadArtifacts(session.id, true) }, text: "Retry" }),
      );
    } else if (runtime.artifacts) {
      artifactsBody = runtime.artifacts.length
        ? h("ul", { class: "artifact-list" }, runtime.artifacts.map((artifact) => h("li", { class: "artifact-row" },
          h("div", { class: "artifact-head" },
            h("span", { class: "artifact-kind", text: artifact.kind || "artifact" }),
            h("span", { class: `state-chip state-${artifact.status === "ready" || artifact.complete ? "ok" : "idle"}`, text: artifact.status || "stored" }),
          ),
          h("p", { class: "artifact-summary", text: artifact.summary || shortId(artifact.artifact_id, 12) }),
          h("p", { class: "artifact-meta", text: `${formatBytes(artifact.content_bytes)} · ~${formatTokens(artifact.token_estimate)} tokens${artifact.created_at ? ` · ${formatClockTime(artifact.created_at)}` : ""}` }),
        )))
        : h("p", { class: "empty-line", text: "No artifacts yet. Long tool output is stored here when the agent produces it." });
    } else {
      artifactsBody = h("p", { class: "empty-line", text: "Open details to load artifacts." });
    }
    const artifactsSection = h("section", { class: "inspector-section", "aria-labelledby": "insp-artifacts" },
      h("div", { class: "inspector-section-head" },
        h("h3", { id: "insp-artifacts", text: "Artifacts" }),
        h("button", { class: "icon-btn tiny", type: "button", "aria-label": "Refresh artifacts", title: "Refresh artifacts", on: { click: () => void this.loadArtifacts(session.id, true) } }, icon("refresh", 14)),
      ),
      artifactsBody,
    );

    this.inspector.replaceChildren(
      header,
      h("div", { class: "inspector-scroll" }, sessionSection, modeSection, contextSection, artifactsSection),
    );
    this.inspector.dataset.modal = isCompactSidebar() ? "true" : "false";
    if (isCompactSidebar()) {
      this.inspector.setAttribute("role", "dialog");
      this.inspector.setAttribute("aria-modal", "true");
    } else {
      this.inspector.removeAttribute("role");
      this.inspector.removeAttribute("aria-modal");
    }
    this.updateOverlayState();
  }

  // ─── misc ────────────────────────────────────────────────────────────────

  private updateDocumentTitle(): void {
    if (this.authState !== "authenticated") {
      document.title = "Machina";
      return;
    }
    const runtime = this.activeRuntime();
    if (this.view === "settings") {
      document.title = "Settings · Machina";
      return;
    }
    if (!runtime) {
      document.title = "Machina";
      return;
    }
    const title = titleForSession(runtime.session);
    document.title = `${isRunning(runtime) ? "● " : ""}${title} · Machina`;
  }

  /** Cancel the bell-style polling timer when embedded in tests. */
  dispose(): void {
    this.disposed = true;
    this.stopAllStreams();
    if (this.pollHandle !== null) window.clearInterval(this.pollHandle);
    if (this.frameHandle !== null) window.clearTimeout(this.frameHandle);
    for (const handle of this.pendingTimers) window.clearTimeout(handle);
    this.pendingTimers.clear();
    if (this.resizeListener) window.removeEventListener("resize", this.resizeListener);
    if (this.themeMedia && this.mediaListener && typeof this.themeMedia.removeEventListener === "function") {
      this.themeMedia.removeEventListener("change", this.mediaListener);
    }
  }
}

export const __testing = { prefersReducedMotion };
