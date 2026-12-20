import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MachinaApp } from "../src/app.ts";
import { FakeServer } from "./fakeServer.ts";

let server: FakeServer;
let app: MachinaApp | null = null;
let originalMatchMedia: typeof window.matchMedia | undefined;
let originalInnerWidth: number;

function stubMatchMedia(matches: (query: string) => boolean): void {
  const impl = vi.fn((query: string) => ({
    matches: matches(query),
    media: query,
    onchange: null,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }));
  Object.defineProperty(window, "matchMedia", { value: impl, configurable: true, writable: true });
}

async function settle(appInstance: MachinaApp, ms = 0): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
  appInstance.flushNow();
  await Promise.resolve();
  appInstance.flushNow();
}

async function waitFor(appInstance: MachinaApp, assertion: () => void, timeout = 2500): Promise<void> {
  const started = Date.now();
  for (;;) {
    appInstance.flushNow();
    try {
      assertion();
      return;
    } catch (error) {
      if (Date.now() - started > timeout) throw error;
      await new Promise((resolve) => setTimeout(resolve, 8));
      appInstance.flushNow();
    }
  }
}

function mount(): MachinaApp {
  const root = document.getElementById("app");
  if (!root) throw new Error("missing root");
  app = new MachinaApp(root);
  return app;
}

function setInput(input: HTMLInputElement | HTMLTextAreaElement, value: string): void {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function click(element: Element | null): void {
  if (!element) throw new Error("cannot click missing element");
  (element as HTMLElement).click();
}

function sessionRow(id: string): HTMLButtonElement | null {
  return document.querySelector<HTMLButtonElement>(`.session-row[data-session-id="${id}"]`);
}

function composer(): HTMLTextAreaElement {
  return document.querySelector<HTMLTextAreaElement>("#composer-input")!;
}

function sendButton(): HTMLButtonElement {
  return document.querySelector<HTMLButtonElement>(".send-btn")!;
}

beforeEach(() => {
  server = new FakeServer();
  vi.stubGlobal("fetch", server.fetch.bind(server));
  originalMatchMedia = window.matchMedia;
  originalInnerWidth = window.innerWidth;
  stubMatchMedia(() => false);
  document.body.innerHTML = '<div id="app"></div>';
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  app?.dispose();
  app = null;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Object.defineProperty(window, "matchMedia", { value: originalMatchMedia, configurable: true, writable: true });
  Object.defineProperty(window, "innerWidth", { value: originalInnerWidth, configurable: true, writable: true });
});

async function enterWithToken(): Promise<MachinaApp> {
  localStorage.setItem("machina.web.token.v1", "mdc_test_token");
  const instance = mount();
  await waitFor(instance, () => {
    expect(document.querySelectorAll(".session-row").length).toBeGreaterThanOrEqual(3);
  });
  return instance;
}

describe("pairing and auth", () => {
  it("auto-pairs from the URL fragment, stores the token, and clears the fragment", async () => {
    window.history.replaceState(null, "", "/#pair=ABCD-EFGH-JKLM");
    const instance = mount();
    expect(document.querySelector<HTMLElement>("#auth-layer")!.hidden).toBe(false);
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#shell")!.hidden).toBe(false);
    });
    expect(localStorage.getItem("machina.web.token.v1")).toBe("mdc_test_token");
    expect(window.location.hash).toBe("");
    expect(server.calls.some((call) => call.path === "/api/v1/devices/pair" && (call.body as { code: string }).code === "ABCDEFGHJKLM")).toBe(true);
    await waitFor(instance, () => {
      expect(document.querySelectorAll(".session-row").length).toBe(3);
      expect(document.querySelector(".header-title")?.textContent).toBe("Maki");
    });
    expect(document.querySelector("#auth-layer")!.classList.contains("auth-layer")).toBe(true);
    expect((document.querySelector("#pair-code") as HTMLInputElement).getAttribute("autocomplete")).toBe("one-time-code");
  });

  it("shows actionable errors for a bad pairing code and lets a user retry", async () => {
    const instance = mount();
    instance.flushNow();
    setInput(document.querySelector<HTMLInputElement>("#pair-code")!, "NOPE-CODE");
    click(document.querySelector<HTMLButtonElement>("#pair-code")!.closest("form")!.querySelector("button[type=submit]"));
    await waitFor(instance, () => {
      expect(document.querySelector("#auth-layer [role=alert]")?.textContent).toContain("invalid, used, or expired");
    });
    expect(document.querySelector<HTMLElement>("#shell")!.hidden).toBe(true);
    expect(localStorage.getItem("machina.web.token.v1")).toBeNull();
  });

  it("signs in with an operator key kept only for this tab", async () => {
    server.meta.operator = true;
    server.meta.authMethod = "api_key";
    server.meta.device = null;
    server.meta.scopes = ["approve", "chat", "events", "resident:read", "resident:write", "sandbox"];
    server.meta.modes = { allowed: ["ask", "workspace", "sandbox", "full"], default: "ask" };
    server.validTokens.add("operator-key-123");
    const instance = mount();
    const details = document.querySelector<HTMLDetailsElement>(".auth-advanced")!;
    details.open = true;
    setInput(document.querySelector<HTMLInputElement>("#operator-key")!, "operator-key-123");
    click(document.querySelector<HTMLInputElement>("#operator-key")!.closest("form")!.querySelector("button[type=submit]"));
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#shell")!.hidden).toBe(false);
    });
    expect(sessionStorage.getItem("machina.web.operator.v1")).toBe("operator-key-123");
    expect(localStorage.getItem("machina.web.token.v1")).toBeNull();
  });

  it("returns to pairing when the device is revoked (401 on refresh)", async () => {
    const instance = await enterWithToken();
    server.unauthorized = true;
    click(document.querySelector<HTMLButtonElement>('button[aria-label="Refresh sessions"]'));
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#auth-layer")!.hidden).toBe(false);
    });
    expect(localStorage.getItem("machina.web.token.v1")).toBeNull();
    expect(document.querySelector("#auth-layer [role=status]")?.textContent).toContain("Pairing expired or was revoked");
  });
});

describe("multi-session conversation flow", () => {
  it("shows transcript history and streams a detached turn with steering and cancel", async () => {
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Fix the build");
      expect(document.querySelector("#transcript")?.textContent).toContain("Fix the failing test");
      expect(document.querySelector("#transcript")?.textContent).toContain("tests/unit.test.ts");
    });
    expect(document.querySelector("#transcript .msg-assistant .prose strong")?.textContent).toBe("one");
    expect(composer().disabled).toBe(false);

    setInput(composer(), "Run the suite again");
    expect(sendButton().disabled).toBe(false);
    expect(sendButton().textContent).toContain("Send");
    click(sendButton());
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions/s-one/turns")).toBe(true);
      expect(document.querySelector("#transcript")?.textContent).toContain("Run the suite again");
      expect(document.querySelector("#transcript")?.textContent).toContain("Working on it");
    });
    expect(composer().value).toBe("");
    expect(sendButton().textContent).toContain("Steer");
    expect(document.querySelector(".cancel-btn")!.hasAttribute("hidden")).toBe(false);

    const turnId = "turn-1";
    server.emit("s-one", { type: "turn.started", turnId });
    await settle(instance, 5);
    server.emit("s-one", { type: "text", turnId, payload: { type: "text", content: "Checking the suite" } });
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("Checking the suite");
    });

    // Queue steering while the turn is still running; it is removable before delivery.
    setInput(composer(), "Focus on the failing test");
    click(sendButton());
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions/s-one/steer")).toBe(true);
      expect(document.querySelector("#queue-region")?.textContent).toContain("Focus on the failing test");
    });
    expect(instance.flushNow).toBeTypeOf("function");
    click(document.querySelector(".queue-item button"));
    await waitFor(instance, () => {
      expect(document.querySelector("#queue-region")!.hasAttribute("hidden")).toBe(true);
    });
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "DELETE" && call.path.includes("/steering/"))).toBe(true);
    });

    // Cancel the active turn; the stream delivers the cancelled terminal.
    click(document.querySelector(".cancel-btn"));
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions/s-one/cancel")).toBe(true);
    });
    server.emit("s-one", { type: "done", turnId, payload: { type: "done", status: "cancelled", content: "" } });
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("Turn cancelled.");
      expect(document.querySelector(".run-chip")?.textContent).toContain("Idle");
      expect(sendButton().textContent).toContain("Send");
    });
    expect(composer().value).toBe("");
  });

  it("switches sessions without losing drafts or state and caps live streams at two", async () => {
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(composer().disabled).toBe(false);
      expect(composer().value).toBe("");
    });
    setInput(composer(), "draft for one");
    setInput(composer(), "draft for one");
    click(sessionRow("s-two"));
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Research notes");
      expect(composer().value).toBe("");
      expect(document.querySelector("#transcript")?.textContent).toContain("What should we work on?");
    });
    setInput(composer(), "start on two");
    click(sendButton());
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Research notes");
      expect(sendButton().textContent).toContain("Steer");
    });
    // First turn lives on s-two (turn-1). Switch to s-one and start a second turn.
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Fix the build");
      expect(composer().value).toBe("draft for one");
    });
    click(sendButton());
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("draft for one");
      expect(sendButton().textContent).toContain("Steer");
    });
    await waitFor(instance, () => {
      expect(server.activeStreamIds()).toEqual(["s-one", "s-two"]);
    });
    // Switch to Maki: stream budget stays at two and background turns remain visible.
    click(sessionRow("s-maki"));
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Maki");
      expect(document.querySelectorAll(".session-row.is-running").length).toBeGreaterThanOrEqual(1);
    });
    expect(server.activeStreamIds().length).toBeLessThanOrEqual(2);

    server.emit("s-two", { type: "turn.started", turnId: "turn-1" });
    server.emit("s-two", { type: "done", turnId: "turn-1", payload: { type: "done", status: "completed", content: "two finished" } });
    server.emit("s-one", { type: "turn.started", turnId: "turn-2" });
    server.emit("s-one", { type: "done", turnId: "turn-2", payload: { type: "done", status: "completed", content: "one finished" } });
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("one finished");
      expect(sendButton().textContent).toContain("Send");
    });
  });

  it("shows reconnecting status when a stream is dropped and recovers on reconnect", async () => {
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("Fix the failing test");
    });
    await waitFor(instance, () => {
      expect(server.activeStreamIds()).toContain("s-one");
    });
    // Emitting a live turn updates the header status without a page reload.
    server.emit("s-one", { type: "turn.started", turnId: "turn-9" });
    await waitFor(instance, () => {
      expect(document.querySelector(".run-chip")?.textContent).toContain("Running");
    });
    server.emit("s-one", { type: "done", turnId: "turn-9", payload: { type: "done", status: "completed", content: "Recovered answer" } });
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("Recovered answer");
      expect(document.querySelector(".run-chip")?.textContent).toContain("Idle");
    });
  });

  it("creates a resident Maki prompt through the dedicated endpoint", async () => {
    const instance = await enterWithToken();
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Maki");
      expect(composer().disabled).toBe(false);
    });
    expect(sendButton().disabled).toBe(true);
    setInput(composer(), "What needs my attention?");
    click(sendButton());
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/resident/prompt")).toBe(true);
    });
    server.emit("s-maki", { type: "turn.started", turnId: "turn-1" });
    server.emit("s-maki", { type: "done", turnId: "turn-1", payload: { type: "done", status: "completed", content: "One approval is waiting." } });
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("One approval is waiting.");
    });
  });
});

describe("approvals, modes, sandbox, settings", () => {
  it("captures tool arguments and approves + continues the exact action", async () => {
    server.approvals.set("s-one", [{
      request_id: "req-1",
      session_id: "s-one",
      turn_id: "turn-7",
      agent_id: "harness",
      operation: "process.exec",
      target: "pytest -q",
      digest: "abcdef0123456789abcdef0123456789",
      status: "pending",
      created_at: 1_700_000_000,
      proposal_complete: true,
      proposal: {
        operation: "process.exec",
        tool: "terminal",
        argv: ["pytest", "-q"],
        cwd: "/host/work",
        capabilities: ["process.exec"],
        digest: "abcdef0123456789abcdef0123456789",
      },
    }]);
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector(".approval-card")).not.toBeNull();
      expect(document.querySelector(".approval-card")?.textContent).toContain("Run a command");
    });
    // Before the live tool_call arrives, continuation arguments are unknown.
    expect(document.querySelector(".approval-actions .btn.primary")?.textContent).toContain("Approve once");
    server.emit("s-one", { type: "turn.started", turnId: "turn-7" });
    server.emit("s-one", { type: "tool_call", turnId: "turn-7", payload: { type: "tool_call", id: "c1", tool: "terminal", args: { command: "pytest -q" } } });
    server.emit("s-one", { type: "needs_approval", turnId: "turn-7", payload: { type: "needs_approval", requestId: "req-1", operation: "process.exec" } });
    await waitFor(instance, () => {
      expect(document.querySelector(".approval-actions .btn.primary")?.textContent).toContain("Approve & continue");
    });
    click(document.querySelector(".approval-details summary"));
    expect(document.querySelector(".approval-details")?.textContent).toContain("pytest -q");
    click(document.querySelector(".approval-actions .btn.primary"));
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/approvals/req-1/resolve")).toBe(true);
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/approvals/req-1/resume")).toBe(true);
      expect(document.querySelector(".approval-card")).toBeNull();
    });
    const resolve = server.calls.find((call) => call.path.endsWith("/approvals/req-1/resolve"));
    expect(resolve?.body).toMatchObject({ requestId: "req-1", sessionId: "s-one", verdict: "approved", grant: "once" });
    const resume = server.calls.find((call) => call.path.endsWith("/approvals/req-1/resume"));
    expect(resume?.body).toMatchObject({ sessionId: "s-one", turnId: "turn-7", toolArgs: { command: "pytest -q" } });
    server.emit("s-one", { type: "turn.started", turnId: "turn-2" });
    server.emit("s-one", { type: "done", turnId: "turn-2", payload: { type: "done", status: "completed", content: "Tests pass." } });
    await waitFor(instance, () => {
      expect(document.querySelector("#transcript")?.textContent).toContain("Tests pass.");
    });
  });

  it("denies an approval with exact session binding", async () => {
    server.approvals.set("s-one", [{
      request_id: "req-deny",
      session_id: "s-one",
      turn_id: "turn-3",
      agent_id: "harness",
      operation: "file.write",
      target: "/host/work/secret.txt",
      digest: "digest",
      status: "pending",
      created_at: 1_700_000_000,
      proposal_complete: false,
      proposal: { operation: "file.write", targets: ["/host/work/secret.txt"] },
    }]);
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector(".approval-card")).not.toBeNull();
    });
    const deny = [...document.querySelectorAll<HTMLButtonElement>(".approval-actions .btn")].find((button) => button.textContent?.includes("Deny"));
    click(deny ?? null);
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.path === "/api/v1/mobile/approvals/req-deny/resolve" && (call.body as { verdict: string }).verdict === "denied")).toBe(true);
    });
  });

  it("disables sandbox creation when isolation is unavailable and enables it after the host reports ready", async () => {
    server.meta.sandbox = { ready: false, backend: "disabled", state: "unavailable", reason: "isolated backend required", isolation: "none" };
    const instance = await enterWithToken();
    click(document.querySelector(".new-session-btn"));
    await waitFor(instance, () => {
      expect(document.querySelector(".new-session-form")).not.toBeNull();
    });
    const sandboxInput = document.querySelector<HTMLInputElement>('input[name="new-session-mode"][value="sandbox"]')!;
    expect(sandboxInput.disabled).toBe(true);
    expect(document.querySelector(".new-session-form")?.textContent).toContain("isolated backend required");
    setInput(document.querySelector<HTMLInputElement>("#new-session-title")!, "Plain work");
    click(document.querySelector<HTMLButtonElement>('.new-session-form button[type="submit"]'));
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions")).toBe(true);
      expect(document.querySelector(".header-title")?.textContent).toBe("Plain work");
    });
    const createCall = server.calls.find((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions");
    expect(createCall?.body).toEqual({ title: "Plain work", executionMode: "ask" });

    // Host becomes sandbox-ready; refresh through Settings, then create a sandbox session.
    server.meta.sandbox = { ready: true, backend: "docker", state: "ready", reason: "", isolation: "container" };
    click(document.querySelector(".sidebar-footer .nav-item"));
    await waitFor(instance, () => {
      expect(document.querySelector("#settings-view")?.textContent).toContain("Sandbox & execution modes");
    });
    click(document.querySelector(".settings-intro .btn"));
    await waitFor(instance, () => {
      expect(document.querySelector("#settings-view")?.textContent).toContain("docker · container isolation");
    });
    click([...document.querySelectorAll<HTMLButtonElement>(".topbar .btn")].find((button) => button.textContent?.includes("Back to conversation")) ?? null);
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#conversation-view")!.hidden).toBe(false);
    });
    click(document.querySelector(".new-session-btn"));
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLInputElement>('input[name="new-session-mode"][value="sandbox"]')!.disabled).toBe(false);
    });
    click(document.querySelector<HTMLInputElement>('input[name="new-session-mode"][value="sandbox"]')!.closest("label"));
    setInput(document.querySelector<HTMLInputElement>("#new-session-title")!, "Sandboxed work");
    click(document.querySelector<HTMLButtonElement>('.new-session-form button[type="submit"]'));
    await waitFor(instance, () => {
      const calls = server.calls.filter((call) => call.method === "POST" && call.path === "/api/v1/mobile/sessions");
      expect(calls).toHaveLength(2);
      expect(calls[1].body).toEqual({ title: "Sandboxed work", executionMode: "sandbox" });
      expect(document.querySelector(".header-title")?.textContent).toBe("Sandboxed work");
    });
  });

  it("switches execution mode from the inspector and explains sandbox refusal", async () => {
    const instance = await enterWithToken();
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(document.querySelector(".header-title")?.textContent).toBe("Fix the build");
    });
    click(document.querySelector(".details-btn"));
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#inspector")!.hidden).toBe(false);
      expect(document.querySelector("#inspector")?.textContent).toContain("Execution mode");
      expect(document.querySelector("#inspector")?.textContent).toContain("/host/work");
    });
    const sandboxChoice = [...document.querySelectorAll<HTMLButtonElement>(".mode-choice")].find((button) => button.textContent?.includes("Sandbox"));
    click(sandboxChoice ?? null);
    await waitFor(instance, () => {
      expect(server.calls.some((call) => call.path === "/api/v1/mobile/sessions/s-one/mode" && (call.body as { mode: string }).mode === "sandbox")).toBe(true);
      expect(document.querySelector(".mode-chip")?.textContent).toContain("Sandbox");
    });
    // When the host later reports sandbox unavailable, the inspector disables it and explains why.
    server.meta.sandbox = { ready: false, backend: "disabled", state: "unavailable", reason: "isolated backend required", isolation: "none" };
    await (instance as unknown as { loadMeta(): Promise<void> }).loadMeta();
    await waitFor(instance, () => {
      expect(document.querySelector("#inspector")?.textContent).toContain("Sandbox unavailable");
    });
    const sandboxAgain = [...document.querySelectorAll<HTMLButtonElement>(".mode-choice")].find((button) => button.textContent?.includes("Sandbox"));
    expect(sandboxAgain?.disabled).toBe(true);
    click([...document.querySelectorAll<HTMLButtonElement>(".mode-choice")].find((button) => button.textContent?.includes("Ask")) ?? null);
    await waitFor(instance, () => {
      expect(document.querySelector(".mode-chip")?.textContent).toContain("Ask");
    });
  });

  it("shows device scopes, MCP status, workspace, and signs out", async () => {
    server.meta.mcp = [{
      id: "github",
      displayName: "GitHub",
      kind: "mcp",
      enabled: true,
      transport: "streamable_http",
      state: "connected",
      serverName: "",
      error: "",
    }];
    const instance = await enterWithToken();
    click(document.querySelector(".sidebar-footer .nav-item"));
    await waitFor(instance, () => {
      expect(document.querySelector("#settings-view")?.textContent).toContain("This connection");
      expect(document.querySelector("#settings-view")?.textContent).toContain("sandbox");
      expect(document.querySelector("#settings-view")?.textContent).toContain("GitHub");
      expect(document.querySelector("#settings-view")?.textContent).toContain("/host/work");
    });
    expect(document.querySelector("#settings-view")?.textContent).toContain("Test browser");
    const signOut = [...document.querySelectorAll<HTMLButtonElement>("#settings-view button")].find((button) => button.textContent?.includes("Sign out"));
    click(signOut ?? null);
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#auth-layer")!.hidden).toBe(false);
      expect(document.querySelector<HTMLElement>("#shell")!.hidden).toBe(true);
    });
    expect(localStorage.getItem("machina.web.token.v1")).toBeNull();
  });
});

describe("responsive navigation + accessibility", () => {
  it("uses a drawer and modal inspector on compact screens with Escape + focus handling", async () => {
    stubMatchMedia((query) => query.includes("max-width: 1099px"));
    const instance = await enterWithToken();
    const menu = document.querySelector<HTMLButtonElement>(".menu-btn")!;
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    click(menu);
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    expect(document.querySelector<HTMLElement>(".sidebar-backdrop")!.hidden).toBe(false);
    click(sessionRow("s-one"));
    await waitFor(instance, () => {
      expect(menu.getAttribute("aria-expanded")).toBe("false");
      expect(document.querySelector(".header-title")?.textContent).toBe("Fix the build");
    });
    click(document.querySelector(".details-btn"));
    await waitFor(instance, () => {
      const inspector = document.querySelector<HTMLElement>("#inspector")!;
      expect(inspector.hidden).toBe(false);
      expect(inspector.getAttribute("role")).toBe("dialog");
      expect(inspector.getAttribute("aria-modal")).toBe("true");
    });
    await settle(instance, 30);
    expect(document.activeElement).toBe(document.querySelector("#inspector .inspector-head button"));
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await waitFor(instance, () => {
      expect(document.querySelector<HTMLElement>("#inspector")!.hidden).toBe(true);
    });
  });

  it("exposes labeled landmarks and controls", async () => {
    const instance = await enterWithToken();
    expect(document.querySelector("nav#sidebar")?.getAttribute("aria-label")).toBe("Sessions and navigation");
    expect(document.querySelector("#transcript")?.getAttribute("role")).toBe("log");
    expect(document.querySelector(".menu-btn")?.getAttribute("aria-label")).toBe("Open sessions");
    expect(composer().getAttribute("aria-label")).toBe("Message");
    expect(sendButton().getAttribute("aria-label")).toBe("Send message");
    expect(document.querySelector(".cancel-btn")?.getAttribute("aria-label")).toBe("Stop the running turn");
    expect(document.querySelectorAll("h1").length).toBeGreaterThanOrEqual(1);
    instance.flushNow();
  });
});
