/* Maki private resident PWA. No dependencies, no inline script, no audio upload. */
(function () {
  "use strict";

  const TOKEN_KEY = "maki.deviceToken.v1";
  const PREFS_KEY = "maki.voicePrefs.v1";
  const IDLE_REFRESH_MS = 7000;
  const ACTIVE_REFRESH_MS = 1800;
  const $ = (id) => document.getElementById(id);
  const TABS = ["now", "approvals", "journal", "settings"];

  function readPrefs() {
    try {
      const raw = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch (_error) {
      return {};
    }
  }

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    status: null,
    approvals: [],
    outbox: [],
    receipts: [],
    history: [],
    historySignature: "",
    historyLoaded: false,
    historyError: "",
    sessionId: "",
    tab: "now",
    awaitingReply: false,
    awaitingSince: 0,
    assistantBaseline: 0,
    pendingEcho: "",
    lastPrompt: "",
    sending: false,
    refreshing: false,
    refreshTimer: null,
    connection: "online",
    voiceServer: null,
    recognition: null,
    listening: false,
    held: false,
    micPermission: "unknown",
    cancelRecognition: false,
    prefs: Object.assign(
      { pushToTalk: true, reducedMotion: false, privacyIndicator: true, voiceOutput: false },
      readPrefs()
    ),
    deferredInstall: null,
    field: null,
  };

  // ─── Presence field: a living dot grid, never a decorative blob ──────────

  class PresenceField {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.width = window.innerWidth;
      this.height = window.innerHeight;
      this.dots = [];
      this.pointer = { x: -9999, y: -9999, active: false };
      this.mode = "pairing";
      this.reduced = false;
      this.started = performance.now();
      this.modeStarted = performance.now();
      this.lastFrame = 0;
      this.raf = 0;
      this.resizeHandler = () => this.resize();
      this.frameHandler = (now) => this.tick(now);
      this.visibilityHandler = () => {
        if (!document.hidden && !this.reduced) this.start();
        else this.draw(performance.now());
      };
    }

    setup() {
      window.addEventListener("resize", this.resizeHandler, { passive: true });
      document.addEventListener("visibilitychange", this.visibilityHandler);
      window.addEventListener(
        "pointermove",
        (event) => {
          this.pointer.x = event.clientX;
          this.pointer.y = event.clientY;
          this.pointer.active = true;
        },
        { passive: true }
      );
      window.addEventListener("pointerleave", () => {
        this.pointer.active = false;
      });
      window.addEventListener(
        "pointerdown",
        (event) => {
          this.pointer.x = event.clientX;
          this.pointer.y = event.clientY;
          this.pointer.active = true;
        },
        { passive: true }
      );
      this.resize();
    }

    resize() {
      const width = Math.max(320, window.innerWidth);
      const height = Math.max(480, window.innerHeight);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.width = width;
      this.height = height;
      this.canvas.width = Math.round(width * dpr);
      this.canvas.height = Math.round(height * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const spacing = width < 700 ? 27 : 34;
      this.dots = [];
      const cols = Math.ceil(width / spacing) + 1;
      const rows = Math.ceil(height / spacing) + 1;
      for (let row = 0; row < rows; row += 1) {
        for (let col = 0; col < cols; col += 1) {
          const index = row * cols + col;
          this.dots.push({
            x: col * spacing + (row % 2 ? spacing * 0.5 : 0),
            y: row * spacing,
            seed: ((Math.sin(index * 12.9898 + col * 78.233) * 43758.5453) % 1 + 1) % 1,
            threshold: ((index * 37 + row * 17 + col * 11) % 100) / 100,
          });
        }
      }
      this.draw(performance.now());
    }

    setMode(mode) {
      if (this.mode === mode) return;
      this.mode = mode;
      this.modeStarted = performance.now();
      if (this.reduced) this.draw(performance.now());
    }

    setReduced(reduced) {
      this.reduced = !!reduced;
      if (this.reduced) {
        if (this.raf) cancelAnimationFrame(this.raf);
        this.raf = 0;
        this.draw(performance.now());
      } else {
        this.start();
      }
    }

    start() {
      if (this.reduced || this.raf) return;
      this.raf = requestAnimationFrame(this.frameHandler);
    }

    tick(now) {
      this.raf = 0;
      if (this.reduced || document.hidden) {
        this.draw(now);
        return;
      }
      if (now - this.lastFrame >= 32) {
        this.lastFrame = now;
        this.draw(now);
      }
      this.raf = requestAnimationFrame(this.frameHandler);
    }

    draw(now) {
      const ctx = this.ctx;
      const width = this.width;
      const height = this.height;
      if (!ctx) return;
      const t = (now - this.started) / 1000;
      const sinceMode = (now - this.modeStarted) / 1000;
      ctx.clearRect(0, 0, width, height);

      const mode = this.mode;
      const isPairing = mode === "pairing";
      const isWorking = mode === "working";
      const isListening = mode === "listening";
      const isResting = mode === "resting";
      const reveal = this.reduced || !isPairing ? 1 : Math.min(1, sinceMode / 1.15);
      const speed = isListening ? 3.4 : isWorking ? 2.4 : isResting ? 0.35 : 0.65;
      const baseAlpha = isPairing ? 0.42 : isWorking ? 0.4 : isListening ? 0.68 : isResting ? 0.16 : 0.28;
      const centerX = width * 0.5;
      const centerY = height * (isListening ? 0.66 : 0.5);
      const pointerRadius = isPairing ? 150 : 120;

      for (let index = 0; index < this.dots.length; index += 1) {
        const dot = this.dots[index];
        let x = dot.x;
        let y = dot.y;
        let strength = 0;

        if (this.pointer.active) {
          const dx = x - this.pointer.x;
          const dy = y - this.pointer.y;
          const distance = Math.hypot(dx, dy);
          if (distance < pointerRadius) {
            strength = Math.pow(1 - distance / pointerRadius, 2);
            const push = strength * 16;
            x += (dx / (distance || 1)) * push;
            y += (dy / (distance || 1)) * push;
          }
        }

        let radius = 0.95;
        let alpha = baseAlpha;
        let lime = false;

        if (isPairing) {
          const dotReveal = Math.max(0, Math.min(1, (reveal - dot.threshold * 0.55) / 0.45));
          if (dotReveal <= 0) continue;
          const wave = Math.sin(t * 0.55 + dot.x * 0.014 + dot.y * 0.02);
          radius = (0.65 + wave * 0.3 + strength * 1.1) * dotReveal;
          alpha = baseAlpha * dotReveal * (0.75 + wave * 0.25) + strength * 0.5;
          lime = strength > 0.22;
        } else if (isWorking) {
          const crest = Math.pow(
            Math.max(0, Math.sin(dot.x * 0.018 - dot.y * 0.014 - t * speed)),
            7
          );
          const wave = Math.sin(t * 0.9 + dot.x * 0.012 + dot.y * 0.018);
          radius = 0.8 + wave * 0.25 + crest * 1.2 + strength * 1.3;
          alpha = baseAlpha + crest * 0.42 + strength * 0.42;
          lime = crest > 0.42 || strength > 0.3;
        } else if (isListening) {
          const distance = Math.hypot(dot.x - centerX, dot.y - centerY);
          const ripple = Math.sin(distance * 0.065 - t * speed);
          const lift = Math.max(0, ripple);
          radius = 0.8 + lift * 1.4 + strength * 1.5;
          alpha = baseAlpha + lift * 0.35 + strength * 0.3;
          lime = lift > 0.28 || strength > 0.22;
        } else if (isResting) {
          const wave = Math.sin(t * speed + dot.x * 0.012);
          radius = 0.75 + wave * 0.16;
          alpha = baseAlpha;
        } else {
          const wave = Math.sin(t * speed + dot.x * 0.016 + dot.y * 0.018);
          radius = 0.85 + wave * 0.35 + strength * 1.4;
          alpha = baseAlpha + Math.max(0, wave) * 0.1 + strength * 0.45;
          lime = strength > 0.24;
        }

        alpha = Math.max(0, Math.min(0.92, alpha));
        radius = Math.max(0.35, Math.min(3.2, radius));
        const color = lime ? "205, 247, 104" : "168, 201, 177";
        ctx.beginPath();
        ctx.fillStyle = "rgba(" + color + ", " + alpha.toFixed(3) + ")";
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  // ─── Small utilities ─────────────────────────────────────────────────────

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function shortId(value, length) {
    const text = String(value || "");
    return text ? text.slice(0, length || 8) : "-";
  }

  function titleCase(value) {
    const text = String(value || "").trim();
    if (!text) return "-";
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  function formatNumber(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "-";
    return Math.round(number).toLocaleString("en-US");
  }

  function formatCompact(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "-";
    if (number >= 1000000) return (number / 1000000).toFixed(1).replace(/\.0$/, "") + "M";
    if (number >= 1000) return (number / 1000).toFixed(1).replace(/\.0$/, "") + "k";
    return String(Math.round(number));
  }

  function formatMoney(micros) {
    const value = Number(micros);
    if (!Number.isFinite(value)) return "-";
    return "$" + (value / 1000000).toFixed(2);
  }

  function formatTime(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  }

  function setStatusLine(node, text, tone) {
    if (!node) return;
    node.textContent = text || "";
    if (tone) node.dataset.tone = tone;
    else delete node.dataset.tone;
  }

  function setConnection(status, label) {
    state.connection = status;
    const node = $("connectionState");
    if (node) {
      node.textContent = label;
      node.dataset.state = status;
    }
    const rail = $("railState");
    if (rail) rail.textContent = label;
  }

  function log(message) {
    const list = $("logList");
    if (!list) return;
    const empty = list.querySelector(".log-empty");
    if (empty) empty.remove();
    const item = document.createElement("li");
    const time = el("span", "log-time", new Date().toLocaleTimeString([], { hour12: false }));
    item.appendChild(time);
    item.appendChild(document.createTextNode(String(message)));
    list.prepend(item);
    while (list.children.length > 12) list.removeChild(list.lastChild);
  }

  function parseErrorDetail(payload) {
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : payload;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object") {
      if (typeof detail.reason === "string") return detail.reason.replace(/_/g, " ");
      if (typeof detail.message === "string") return detail.message;
    }
    return "";
  }

  async function api(path, options) {
    const opts = Object.assign({}, options || {});
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (state.token) headers.Authorization = "Bearer " + state.token;
    let body = opts.body;
    if (body && typeof body !== "string") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    let response;
    try {
      response = await fetch(path, {
        method: opts.method || "GET",
        headers: headers,
        body: body,
        signal: controller.signal,
      });
    } catch (error) {
      const message = error && error.name === "AbortError" ? "Request timed out." : "Could not reach Machina.";
      const wrapped = new Error(message);
      wrapped.network = true;
      throw wrapped;
    } finally {
      clearTimeout(timer);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
    if (response.status === 401) {
      clearToken();
      showPairing("This browser is not paired, or its key expired. Enter a new pairing code.");
    }
    if (!response.ok) {
      const detail = parseErrorDetail(payload) || "Request failed (" + response.status + ").";
      const error = new Error(detail);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function clearToken() {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    if (state.refreshTimer) clearTimeout(state.refreshTimer);
    state.refreshTimer = null;
    state.status = null;
    state.sessionId = "";
    state.approvals = [];
    state.outbox = [];
    state.receipts = [];
    state.history = [];
    state.historyLoaded = false;
    state.historySignature = "";
  }

  // ─── Pairing and app shell visibility ────────────────────────────────────

  function formatPairCode(raw) {
    const clean = String(raw || "")
      .toUpperCase()
      .replace(/[^A-Z0-9]/g, "")
      .slice(0, 24);
    return clean.replace(/(.{4})/g, "$1-").replace(/-$/, "");
  }

  function showPairing(message) {
    const pair = $("pairSection");
    const app = $("appSection");
    if (pair) pair.hidden = false;
    if (app) app.hidden = true;
    document.body.dataset.presence = "pairing";
    document.title = "Maki";
    if (state.field) state.field.setMode("pairing");
    setStatusLine($("pairStatus"), message || "", message ? "error" : undefined);
    if (!message) setPairStatusDefault();
    if (state.refreshTimer) clearTimeout(state.refreshTimer);
    state.refreshTimer = null;
  }

  function setPairStatusDefault() {
    const node = $("pairStatus");
    if (!node) return;
    node.textContent = "";
    delete node.dataset.tone;
  }

  function showApp() {
    const pair = $("pairSection");
    const app = $("appSection");
    if (pair) pair.hidden = true;
    if (app) app.hidden = false;
    const mode = state.status ? presenceModeFor(state.status) : "here";
    document.body.dataset.presence = mode;
    document.title = "Maki";
    if (state.field) state.field.setMode(mode);
  }

  function presenceModeFor(status) {
    if (!status) return "here";
    if (status.paused) return "resting";
    if (status.turnRunning || state.awaitingReply) return "working";
    return "here";
  }

  function applyPresence(status) {
    const word = $("presenceWord");
    const line = $("presenceLine");
    let heading = "Maki is here.";
    let sentence = "Ask for help, hand over a task, or leave a thought for later.";
    if (status && status.paused) {
      heading = "Maki is resting.";
      sentence = "Her heartbeat is paused. Messages stay queued until you resume her on the Mac.";
    } else if (status && (status.turnRunning || state.awaitingReply)) {
      heading = "Maki is working.";
      sentence = "She is in a turn now. If she needs permission, it will appear under Approvals.";
    }
    if (word) word.textContent = heading;
    if (line) line.textContent = sentence;
    const mode = presenceModeFor(status);
    document.body.dataset.presence = mode;
    if (state.field) state.field.setMode(state.listening ? "listening" : mode);
  }

  // ─── Rendering helpers ───────────────────────────────────────────────────

  function appendInlineText(parent, text) {
    const token = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g;
    let cursor = 0;
    let match;
    const source = String(text || "");
    while ((match = token.exec(source)) !== null) {
      if (match.index > cursor) {
        parent.appendChild(document.createTextNode(source.slice(cursor, match.index)));
      }
      const part = match[0];
      if (part.startsWith("`")) {
        parent.appendChild(el("code", "", part.slice(1, -1)));
      } else if (part.startsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = part.slice(2, -2);
        parent.appendChild(strong);
      } else {
        const emphasis = document.createElement("em");
        emphasis.textContent = part.slice(1, -1);
        parent.appendChild(emphasis);
      }
      cursor = token.lastIndex;
    }
    if (cursor < source.length) {
      parent.appendChild(document.createTextNode(source.slice(cursor)));
    }
  }

  function addProseBlocks(container, chunk) {
    if (!chunk || !chunk.trim()) return;
    const lines = chunk.replace(/\r\n/g, "\n").split("\n");
    let list = null;
    let listKind = "";
    let prose = [];
    const flushProse = () => {
      if (!prose.length) return;
      const p = document.createElement("p");
      appendInlineText(p, prose.join("\n").trim());
      if (p.childNodes.length) container.appendChild(p);
      prose = [];
    };
    const closeList = () => {
      list = null;
      listKind = "";
    };
    for (const rawLine of lines) {
      const line = rawLine.replace(/\s+$/, "");
      if (!line.trim()) {
        flushProse();
        closeList();
        continue;
      }
      const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
      const numbered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
      const heading = /^\s*#{1,4}\s+(.*)$/.exec(line);
      if (heading && !list) {
        flushProse();
        const h3 = document.createElement("h3");
        appendInlineText(h3, heading[1]);
        container.appendChild(h3);
        continue;
      }
      if (bullet || numbered) {
        flushProse();
        const kind = bullet ? "ul" : "ol";
        if (!list || listKind !== kind) {
          list = document.createElement(kind);
          listKind = kind;
          container.appendChild(list);
        }
        const li = document.createElement("li");
        appendInlineText(li, (bullet ? bullet[1] : numbered[1]).trim());
        list.appendChild(li);
        continue;
      }
      closeList();
      prose.push(line);
    }
    flushProse();
  }

  function renderRichText(container, content) {
    const text = String(content || "").replace(/\r\n/g, "\n");
    const fence = /```([^\n]*)\n?([\s\S]*?)```/g;
    let cursor = 0;
    let match;
    while ((match = fence.exec(text)) !== null) {
      addProseBlocks(container, text.slice(cursor, match.index));
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = match[2].replace(/\n$/, "");
      pre.appendChild(code);
      container.appendChild(pre);
      cursor = fence.lastIndex;
    }
    addProseBlocks(container, text.slice(cursor));
  }

  function renderBudget(budget) {
    const box = $("budgetBox");
    if (!box) return;
    box.replaceChildren();
    if (!budget || budget.available === false || !budget.remaining || !budget.limits) {
      const message = "Budget unavailable. Resident actions stay blocked until the budget store can be reached.";
      box.appendChild(el("p", "muted", message));
      return;
    }
    const remaining = budget.remaining || {};
    const limits = budget.limits || {};
    const rows = [
      {
        label: "Actions left",
        value: formatNumber(remaining.actions) + " / " + formatNumber(limits.dailyActions),
        ratio: limits.dailyActions > 0 ? remaining.actions / limits.dailyActions : 0,
      },
      {
        label: "Tokens left",
        value: formatCompact(remaining.tokens) + " / " + formatCompact(limits.dailyTokens),
        ratio: limits.dailyTokens > 0 ? remaining.tokens / limits.dailyTokens : 0,
      },
      {
        label: "Cost left",
        value: formatMoney(remaining.costMicros) + " / " + formatMoney(limits.dailyCostMicros),
        ratio: limits.dailyCostMicros > 0 ? remaining.costMicros / limits.dailyCostMicros : 0,
      },
    ];
    for (const row of rows) {
      const wrap = el("div", "budget-row" + (row.ratio <= 0.15 ? " is-low" : ""));
      const label = el("div", "budget-label");
      label.appendChild(el("span", "", row.label));
      label.appendChild(el("strong", "", row.value));
      const track = el("div", "budget-track");
      const fill = el("div", "budget-fill");
      fill.style.width = Math.max(0, Math.min(100, Math.round(row.ratio * 100))) + "%";
      track.appendChild(fill);
      wrap.appendChild(label);
      wrap.appendChild(track);
      box.appendChild(wrap);
    }
  }

  function renderThread() {
    const list = $("threadList");
    if (!list) return;
    const nearBottom =
      list.scrollHeight - list.scrollTop - list.clientHeight < 140 || state.awaitingReply;
    list.replaceChildren();

    const entries = state.history.filter((entry) => {
      if (!entry || typeof entry !== "object") return false;
      const content = typeof entry.content === "string" ? entry.content.trim() : "";
      return Boolean(content || entry.tool);
    });

    if (!entries.length && !state.awaitingReply && !(state.status && state.status.turnRunning)) {
      const empty = el("div", "empty-state");
      empty.appendChild(el("p", "empty-title", state.historyError ? "History is out of reach." : "No words yet."));
      empty.appendChild(
        el(
          "p",
          "muted",
          state.historyError
            ? "This device can still send messages to Maki, but its key cannot read this conversation."
            : "Ask a question, give her a task, or write down the thing you keep meaning to send."
        )
      );
      list.appendChild(empty);
      state.pendingEcho = "";
    } else {
      for (const entry of entries) {
        const role = String(entry.role || "assistant");
        const content = typeof entry.content === "string" ? entry.content : "";
        if (role === "user" && !entry.tool) {
          const article = el("article", "msg msg-user");
          const head = el("header", "msg-head");
          head.appendChild(el("span", "msg-role", "You"));
          const body = el("div", "msg-body");
          renderRichText(body, content);
          article.appendChild(head);
          article.appendChild(body);
          list.appendChild(article);
        } else if (entry.tool || role === "system" || entry.internal) {
          const article = el("article", "msg msg-tool");
          const body = el("div", "msg-body");
          const p = document.createElement("p");
          p.textContent = (entry.tool ? entry.tool + ": " : "") + (content || "tool result");
          body.appendChild(p);
          article.appendChild(body);
          list.appendChild(article);
        } else {
          const article = el("article", "msg msg-assistant");
          const head = el("header", "msg-head");
          const mark = document.createElementNS("http://www.w3.org/2000/svg", "svg");
          mark.setAttribute("class", "msg-mark");
          mark.setAttribute("aria-hidden", "true");
          const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
          use.setAttribute("href", "#i-mark");
          mark.appendChild(use);
          head.appendChild(mark);
          head.appendChild(el("span", "msg-role", "Maki"));
          const body = el("div", "msg-body");
          renderRichText(body, content);
          article.appendChild(head);
          article.appendChild(body);
          list.appendChild(article);
        }
      }

      if (state.pendingEcho) {
        const article = el("article", "msg msg-user");
        const head = el("header", "msg-head");
        head.appendChild(el("span", "msg-role", "You"));
        const body = el("div", "msg-body");
        renderRichText(body, state.pendingEcho);
        article.appendChild(head);
        article.appendChild(body);
        list.appendChild(article);
      }

      if (state.awaitingReply || (state.status && state.status.turnRunning)) {
        const thinking = el("div", "msg-thinking");
        const bars = el("span", "thinking-bars");
        bars.setAttribute("aria-hidden", "true");
        for (let i = 0; i < 3; i += 1) bars.appendChild(document.createElement("i"));
        thinking.appendChild(bars);
        thinking.appendChild(el("span", "", "Maki is thinking..."));
        list.appendChild(thinking);
      }
    }

    const stamp = $("threadStamp");
    if (stamp) {
      stamp.textContent = entries.length ? entries.length + " in view" : "";
    }
    if (nearBottom) list.scrollTop = list.scrollHeight;
  }

  function scrollToLatest() {
    const list = $("threadList");
    if (!list) return;
    if (window.matchMedia("(max-width: 900px)").matches) {
      window.scrollTo({
        top: document.documentElement.scrollHeight,
        behavior: state.prefs.reducedMotion ? "auto" : "smooth",
      });
    } else {
      list.scrollTop = list.scrollHeight;
    }
  }

  function statusChipTone(status) {
    if (status === "sent" || status === "approved") return "ok";
    if (status === "unknown" || status === "failed" || status === "denied" || status === "expired") return "warn";
    return "";
  }

  function outboxStatusLabel(item) {
    switch (item.status) {
      case "pending_approval":
        return "Waiting for approval";
      case "approved":
        return item.approvalExpired ? "Expired" : "Ready to send";
      case "sending":
        return "Sending";
      case "sent":
        return "Sent";
      case "failed":
        return "Rejected";
      case "unknown":
        return "Outcome unknown";
      case "denied":
        return "Denied";
      case "cancelled":
        return "Cancelled";
      default:
        return titleCase(item.status || "unknown");
    }
  }

  function renderApprovals() {
    const list = $("approvalList");
    if (!list) return;
    list.replaceChildren();
    setNavApprovals(state.approvals.length);
    if (!state.approvals.length) {
      const empty = el("div", "empty-state");
      empty.appendChild(el("p", "empty-title", "Nothing is waiting."));
      empty.appendChild(
        el("p", "muted", "When Maki reaches a step that needs your permission, the exact action lands here.")
      );
      list.appendChild(empty);
      return;
    }
    for (const item of state.approvals) {
      const requestId = String(item.request_id || item.requestId || "");
      const row = el("article", "approval-item");
      const head = el("div", "approval-head");
      const heading = el(
        "h3",
        "",
        item.target || item.operation || "Requested action"
      );
      const risk = el("span", "risk-tag", item.operation === "channel.send" ? "Outbound" : "Exact action");
      head.appendChild(heading);
      head.appendChild(risk);
      row.appendChild(head);
      const meta = el(
        "p",
        "approval-meta",
        "Request " +
          shortId(requestId, 12) +
          " / digest " +
          shortId(item.digest, 16) +
          " / session " +
          shortId(item.session_id || (item.sessionId ? String(item.sessionId) : ""), 12)
      );
      row.appendChild(meta);
      const command = item.command || item.content_preview || "";
      if (command) {
        row.appendChild(el("pre", "approval-command", String(command)));
      }
      if (item.operation === "channel.send") {
        row.appendChild(
          el(
            "p",
            "approval-hint",
            "Approving records your decision only. Confirm the one-time send under Outbound messages."
          )
        );
      }
      const actions = el("div", "approval-actions");
      const allow = el("button", "btn btn-approve", "Allow once");
      allow.type = "button";
      allow.addEventListener("click", () => resolveApproval(item, "approved", row));
      const deny = el("button", "btn btn-deny", "Deny");
      deny.type = "button";
      deny.addEventListener("click", () => resolveApproval(item, "denied", row));
      actions.appendChild(allow);
      actions.appendChild(deny);
      row.appendChild(actions);
      list.appendChild(row);
    }
  }

  async function resolveApproval(item, verdict, row) {
    const requestId = item.request_id || item.requestId;
    if (!requestId) return;
    row.classList.add("is-busy");
    try {
      await api("/api/v1/mobile/approvals/" + encodeURIComponent(requestId) + "/resolve", {
        method: "POST",
        body: {
          requestId: requestId,
          sessionId: item.session_id || item.sessionId || null,
          verdict: verdict,
          grant: "once",
        },
      });
      log((verdict === "approved" ? "Approved " : "Denied ") + shortId(requestId, 8));
      await refreshAll();
    } catch (error) {
      row.classList.remove("is-busy");
      row.appendChild(el("p", "item-note", "Could not record that decision: " + error.message));
      log("Approval failed: " + error.message);
    }
  }

  function outboxStatusText(item) {
    switch (item.status) {
      case "pending_approval":
        return "Waiting for explicit human approval before it can be queued for send.";
      case "approved":
        return item.approvalExpired
          ? "The approval expired. This message was not sent."
          : "Approved and waiting for you to confirm the one-time send.";
      case "sending":
        return "A send is already in progress. Do not resend.";
      case "sent":
        return "Sent through the configured transport.";
      case "failed":
        return "The transport rejected this message. It was not sent.";
      case "unknown":
        return "Outcome unknown. It was not retried automatically; check the destination before creating a new request.";
      case "denied":
        return "Denied or expired. Nothing was sent.";
      case "cancelled":
        return "Cancelled before sending.";
      default:
        return titleCase(item.status || "unknown");
    }
  }

  function renderOutbox() {
    const list = $("outboxList");
    if (!list) return;
    list.replaceChildren();
    if (!state.outbox.length) {
      list.appendChild(el("li", "empty-row", "No outbound messages."));
      return;
    }
    for (const item of state.outbox) {
      const row = document.createElement("li");
      const head = el("div", "item-head");
      head.appendChild(el("h3", "item-title", item.channelName || item.channelKind || "Channel"));
      const chip = el("span", "status-chip", outboxStatusLabel(item));
      const tone = statusChipTone(item.status);
      if (tone) chip.dataset.tone = tone;
      head.appendChild(chip);
      row.appendChild(head);
      row.appendChild(el("p", "item-note", outboxStatusText(item)));
      row.appendChild(
        el(
          "p",
          "item-meta",
          "Outbox " +
            shortId(item.id, 8) +
            " / approval " +
            shortId(item.approvalId, 8) +
            " / transport " +
            (item.transport || "local") +
            (item.transportConfigured
              ? " configured"
              : item.transport === "local" || !item.transport
                ? " local spool"
                : " credentials missing")
        )
      );
      row.appendChild(
        el(
          "p",
          "item-meta",
          "Digest " +
            shortId(item.approvalDigest, 16) +
            " / body hash " +
            shortId(item.bodyHash, 16) +
            " / recipient " +
            (item.recipientDigest || "-")
        )
      );
      if (item.status === "approved" && !item.canExecute) {
        let why = "This device cannot send it. It needs the approve scope or a recorded human approval.";
        if (item.approvalExpired) {
          why = "Approval expired. Create a new request and approve it again.";
        } else if (item.channelStatus && item.channelStatus !== "active") {
          why = "Channel is not active. Resume it before sending.";
        } else if (item.approvalStatus && item.approvalStatus !== "approved") {
          why = "The approval is no longer active. Current status: " + item.approvalStatus + ".";
        }
        row.appendChild(el("p", "item-note", why));
      }
      if (item.error) {
        row.appendChild(el("p", "item-note", "Reason: " + String(item.error).replace(/_/g, " ")));
      }
      if (item.status === "approved" && item.canExecute) {
        const actions = el("div", "item-actions");
        const button = el("button", "btn btn-primary", "Send approved message");
        button.type = "button";
        button.addEventListener("click", () => confirmSendOutbox(item, button));
        actions.appendChild(button);
        row.appendChild(actions);
      }
      list.appendChild(row);
    }
  }

  async function confirmSendOutbox(item, button) {
    const summary =
      "Send this exact approved message now?\n\n" +
      "Channel: " +
      (item.channelName || item.channelKind || "channel") +
      "\nOutbox: " +
      String(item.id || "") +
      "\nApproval digest: " +
      String(item.approvalDigest || "") +
      "\nTransport: " +
      (item.transport || "local") +
      "\n\nThis performs the one-time send. If the outcome is unknown it is not retried automatically.";
    if (!window.confirm(summary)) return;
    button.disabled = true;
    setStatusLine($("outboxStatus"), "Sending approved message...");
    try {
      const result = await api(
        "/api/v1/mobile/resident/outbox/" + encodeURIComponent(item.id) + "/execute",
        { method: "POST", body: {} }
      );
      const status = (result && result.status) || "unknown";
      let message = "Outbound message: " + status + ".";
      if (status === "sent") {
        message =
          "Outbound message: sent" +
          (result.already ? " already" : "") +
          (result.transportId ? " / " + result.transportId : "") +
          ".";
      } else if (status === "unknown") {
        message = "Outbound message: unknown. It was not retried automatically. Check the destination before trying again.";
      } else if (status === "failed") {
        message =
          "Outbound message: failed. The transport rejected it" +
          (result.reason ? " (" + String(result.reason).replace(/_/g, " ") + ")" : "") +
          ".";
      } else if (status === "denied" || status === "cancelled") {
        message =
          "Outbound message: " +
          status +
          ". Not sent" +
          (result.reason ? " (" + String(result.reason).replace(/_/g, " ") + ")" : "") +
          ".";
      } else if (status === "pending_approval") {
        message = "Outbound message: pending approval. It still needs explicit human approval.";
      } else if (status === "sending") {
        message = "Outbound message: sending. A send is already in progress and will not be duplicated.";
      }
      setStatusLine($("outboxStatus"), message, status === "sent" ? "ok" : status === "failed" || status === "denied" ? "error" : undefined);
      log("Outbox " + shortId(item.id, 8) + ": " + status);
    } catch (error) {
      setStatusLine($("outboxStatus"), "Could not send: " + error.message, "error");
      log("Outbox send failed: " + error.message);
    } finally {
      try {
        await refreshOutbox();
      } catch (_error) {
        /* status refresh below */
      }
      refreshStatus().catch(() => {});
      refreshReceipts().catch(() => {});
    }
  }

  function renderReceipts() {
    const list = $("receiptList");
    if (!list) return;
    list.replaceChildren();
    if (!state.receipts.length) {
      list.appendChild(el("li", "empty-row", "No receipts yet."));
      return;
    }
    for (const receipt of state.receipts) {
      const row = el("li", "receipt-item");
      row.appendChild(el("span", "receipt-seq", "#" + String(receipt.seq ?? "-")));
      const action = [receipt.kind || "action", receipt.action || "", receipt.outcome || ""]
        .filter(Boolean)
        .join(" ");
      row.appendChild(el("h3", "receipt-title", action));
      const proof =
        receipt.provenance && receipt.provenance.label
          ? receipt.provenance.label
          : "unsigned-local";
      const parts = [];
      if (receipt.createdAt) parts.push(formatTime(receipt.createdAt));
      parts.push(proof);
      if (receipt.approval && receipt.approval.id) {
        parts.push("approval " + shortId(receipt.approval.id, 8));
      }
      row.appendChild(el("p", "receipt-meta", parts.join(" / ")));
      row.appendChild(
        el("p", "receipt-chain", "chain " + (receipt.chainHash ? shortId(receipt.chainHash, 20) + "..." : "-"))
      );
      list.appendChild(row);
    }
  }

  function setNavApprovals(count) {
    const badge = $("navApprovals");
    if (badge) {
      badge.textContent = String(count);
      badge.hidden = !count;
    }
    const cell = $("residentApprovals");
    if (cell) cell.textContent = String(count);
  }

  // ─── Server refresh paths ────────────────────────────────────────────────

  async function refreshStatus() {
    const payload = await api("/api/v1/mobile/resident/status");
    state.status = payload || {};
    if (payload && payload.sessionId) state.sessionId = String(payload.sessionId);
    const name = (payload && payload.name) || "Maki";
    const stateText = payload && payload.paused ? "Paused" : payload && payload.turnRunning ? "Working" : "Available";
    const mode = titleCase((payload && (payload.autonomyMode || payload.executionMode)) || "ask");
    const turn = payload && payload.turnRunning ? "Running" : "Idle";
    const node = (id, value) => {
      const target = $(id);
      if (target) target.textContent = value;
    };
    node("residentName", name);
    node("residentState", stateText);
    node("residentMode", mode);
    node("residentTurn", turn);
    node("residentApprovals", String(payload && payload.pendingApprovals != null ? payload.pendingApprovals : state.approvals.length));
    renderBudget(payload && payload.budget);
    applyPresence(payload);
    if (state.awaitingReply && payload && !payload.turnRunning && Date.now() - state.awaitingSince > 3500) {
      state.awaitingReply = false;
      state.pendingEcho = "";
      applyPresence(payload);
      renderThread();
    }
  }

  async function refreshHistory() {
    if (!state.sessionId) return;
    const payload = await api(
      "/api/v1/mobile/sessions/" + encodeURIComponent(state.sessionId) + "/history?limit=80"
    );
    const history = payload && Array.isArray(payload.history) ? payload.history : [];
    const signature = history
      .map((entry) => String((entry && entry.role) || "") + ":" + String((entry && entry.content) || ""))
      .join("\u0001");
    state.historyError = "";
    if (signature !== state.historySignature) {
      state.history = history;
      state.historySignature = signature;
      renderThread();
    }
    state.historyLoaded = true;
    if (state.pendingEcho) {
      const lastUser = [...history].reverse().find((entry) => entry && entry.role === "user");
      if (lastUser && String(lastUser.content || "").trim() === state.pendingEcho.trim()) {
        state.pendingEcho = "";
        renderThread();
      }
    }
    if (state.awaitingReply) {
      const assistants = history.filter((entry) => entry && entry.role === "assistant").length;
      if (assistants > state.assistantBaseline) {
        state.awaitingReply = false;
        state.pendingEcho = "";
        renderThread();
        applyPresence(state.status);
        scrollToLatest();
      }
    }
  }

  async function refreshApprovals() {
    const payload = await api("/api/v1/mobile/approvals");
    state.approvals = payload && Array.isArray(payload.approvals) ? payload.approvals : [];
    renderApprovals();
  }

  async function refreshOutbox() {
    const payload = await api("/api/v1/mobile/resident/outbox");
    state.outbox = payload && Array.isArray(payload.outbox) ? payload.outbox : [];
    renderOutbox();
  }

  async function refreshReceipts() {
    const payload = await api("/api/v1/mobile/resident/receipts?limit=10");
    state.receipts = payload && Array.isArray(payload.receipts) ? payload.receipts : [];
    const count = payload && payload.count != null ? payload.count : state.receipts.length;
    const cell = $("receiptCount");
    if (cell) cell.textContent = String(count);
    renderReceipts();
  }

  async function refreshVoiceServer() {
    try {
      const payload = await api("/api/v1/mobile/resident/voice");
      state.voiceServer = payload || null;
      if (payload && payload.privacy) {
        const title = $("voiceState");
        if (title && !state.listening) {
          const mode = payload.state && payload.state.ttsMode ? payload.state.ttsMode : "text_only";
          title.dataset.serverVoice = String(mode);
        }
      }
    } catch (error) {
      if (error.status === 401) throw error;
      state.voiceServer = null;
    }
  }

  function scheduleRefresh() {
    if (state.refreshTimer) clearTimeout(state.refreshTimer);
    state.refreshTimer = null;
    if (!state.token) return;
    const active = state.awaitingReply || (state.status && state.status.turnRunning);
    state.refreshTimer = setTimeout(() => {
      if (!state.token) return;
      if (document.hidden) {
        scheduleRefresh();
        return;
      }
      refreshAll();
    }, active ? ACTIVE_REFRESH_MS : IDLE_REFRESH_MS);
  }

  async function refreshAll() {
    if (!state.token || state.refreshing) return;
    state.refreshing = true;
    try {
      await refreshStatus();
      try {
        await refreshHistory();
      } catch (error) {
        if (error.status === 401) throw error;
        state.historyError = error.message || "History unavailable.";
        renderThread();
      }
      const results = await Promise.allSettled([
        refreshApprovals(),
        refreshOutbox(),
        refreshReceipts(),
        refreshVoiceServer(),
      ]);
      const failures = results.filter((result) => result.status === "rejected");
      if (failures.length && failures.every((result) => result.reason && result.reason.status === 401)) {
        return;
      }
      if (failures.length) {
        for (const failure of failures) log("Refresh failed: " + failure.reason.message);
        const network = failures.some((failure) => failure.reason && failure.reason.network);
        setConnection(network ? "offline" : "online", network ? "Connection lost" : "Connected");
      } else {
        setConnection("online", "Connected");
      }
    } catch (error) {
      if (error.status === 401) return;
      setConnection("offline", "Connection lost");
      log("Refresh failed: " + error.message);
    } finally {
      state.refreshing = false;
      scheduleRefresh();
    }
  }

  // ─── Prompting and conversation ──────────────────────────────────────────

  function autoResizePrompt() {
    const box = $("promptText");
    if (!box) return;
    box.style.height = "auto";
    box.style.height = Math.min(180, Math.max(46, box.scrollHeight)) + "px";
  }

  async function promptText(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed) return null;
    return api("/api/v1/mobile/resident/prompt", {
      method: "POST",
      body: { text: trimmed },
    });
  }

  async function sendPrompt(event) {
    event.preventDefault();
    if (state.sending) return;
    const box = $("promptText");
    if (!box) return;
    const text = box.value.trim();
    if (!text) {
      box.focus();
      return;
    }
    const button = $("sendBtn");
    state.sending = true;
    if (button) {
      button.disabled = true;
      button.textContent = "Sending";
    }
    setStatusLine($("promptStatus"), "");
    try {
      const payload = await promptText(text);
      box.value = "";
      autoResizePrompt();
      state.pendingEcho = text;
      state.lastPrompt = text;
      state.awaitingReply = true;
      state.awaitingSince = Date.now();
      state.assistantBaseline = state.history.filter((entry) => entry && entry.role === "assistant").length;
      const turn = payload && payload.turnId ? String(payload.turnId).slice(0, 8) : "";
      log("Sent to Maki" + (turn ? " / turn " + turn : ""));
      setStatusLine($("promptStatus"), "Sent to Maki. Her reply will appear here.", "ok");
      if (state.prefs.voiceOutput) speakLocally("Sent.");
      applyPresence(state.status ? Object.assign({}, state.status, { turnRunning: true }) : { turnRunning: true });
      renderThread();
      scrollToLatest();
      try {
        await refreshHistory();
      } catch (_error) {
        /* the pending echo is already visible */
      }
      scheduleRefresh();
    } catch (error) {
      setStatusLine($("promptStatus"), error.message, "error");
      log("Prompt failed: " + error.message);
    } finally {
      state.sending = false;
      if (button) {
        button.disabled = false;
        button.textContent = "Send";
      }
    }
  }

  // ─── Voice and notifications ─────────────────────────────────────────────

  function micOpen() {
    return state.listening;
  }

  function renderVoiceState() {
    const indicator = $("privacyIndicator");
    const showIndicator = micOpen() && state.prefs.privacyIndicator;
    if (indicator) indicator.hidden = !showIndicator;
    const talk = $("talkBtn");
    if (talk) talk.setAttribute("aria-pressed", state.listening ? "true" : "false");
    document.body.classList.toggle("is-listening", state.listening);
    document.body.classList.toggle("reduce-motion", !!state.prefs.reducedMotion);
    if (state.field) {
      state.field.setReduced(!!state.prefs.reducedMotion);
      state.field.setMode(state.listening ? "listening" : presenceModeFor(state.status));
    }
    let label = "Voice ready";
    if (state.listening) label = "Listening. Release to send.";
    else if (state.micPermission === "denied") label = "Microphone or speech permission denied. Type instead.";
    else if (state.micPermission === "unavailable") label = "Speech recognition is not available in this browser. Type instead.";
    else if (state.micPermission === "requesting") label = "Requesting microphone permission...";
    else if (state.micPermission === "granted") {
      label = state.prefs.pushToTalk ? "Hold the button to talk." : "Tap the button to talk.";
    }
    const node = $("voiceState");
    if (node) node.textContent = label;
  }

  function buildRecognition() {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) return null;
    const recognition = new Recognition();
    recognition.lang = navigator.language || "en-US";
    recognition.continuous = false;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    let finalText = "";
    recognition.onstart = () => {
      state.micPermission = "granted";
      renderVoiceState();
    };
    recognition.onresult = (event) => {
      let interim = "";
      finalText = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const transcript = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += transcript;
        else interim += transcript;
      }
      const box = $("promptText");
      if (box) {
        box.value = (finalText || interim).trim();
        autoResizePrompt();
      }
    };
    recognition.onerror = (event) => {
      const code = event && event.error ? event.error : "error";
      if (code === "not-allowed" || code === "service-not-allowed") state.micPermission = "denied";
      else if (code === "audio-capture" || code === "network") state.micPermission = "unavailable";
      state.listening = false;
      state.cancelRecognition = true;
      state.held = false;
      renderVoiceState();
      log("Voice recognition: " + code);
    };
    recognition.onend = () => {
      const text = finalText.trim();
      const cancelled = state.cancelRecognition;
      stopListening(false);
      if (text && !cancelled) {
        promptText(text)
          .then(() => {
            const box = $("promptText");
            if (box) box.value = "";
            autoResizePrompt();
            log("Sent dictated message to Maki");
            return refreshAll();
          })
          .catch((error) => {
            setStatusLine($("promptStatus"), error.message, "error");
          });
      }
    };
    return recognition;
  }

  function startListening() {
    if (state.listening) return;
    if (!state.recognition) state.recognition = buildRecognition();
    if (!state.recognition) {
      state.micPermission = "unavailable";
      renderVoiceState();
      return;
    }
    state.held = true;
    state.cancelRecognition = false;
    state.micPermission = "requesting";
    const box = $("promptText");
    if (box) box.value = "";
    autoResizePrompt();
    try {
      state.recognition.start();
      state.listening = true;
      renderVoiceState();
    } catch (_error) {
      state.listening = false;
      state.held = false;
      state.micPermission = "unknown";
      renderVoiceState();
    }
  }

  function stopListening(cancel) {
    state.held = false;
    if (!state.listening) {
      renderVoiceState();
      return;
    }
    state.listening = false;
    state.cancelRecognition = !!cancel;
    if (state.recognition) {
      try {
        if (cancel) state.recognition.abort();
        else state.recognition.stop();
      } catch (_error) {
        /* already closing */
      }
    }
    renderVoiceState();
  }

  function talkPressed(event) {
    if (event) event.preventDefault();
    if (!state.prefs.pushToTalk) {
      if (state.listening) stopListening(false);
      else startListening();
      return;
    }
    startListening();
  }

  function talkReleased(event) {
    if (event) event.preventDefault();
    if (state.prefs.pushToTalk) stopListening(false);
  }

  function speakLocally(text) {
    if (!state.prefs.voiceOutput) return;
    if (!("speechSynthesis" in window) || !window.SpeechSynthesisUtterance) return;
    try {
      const utterance = new window.SpeechSynthesisUtterance(String(text).slice(0, 600));
      utterance.lang = navigator.language || "en-US";
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(utterance);
    } catch (_error) {
      /* text remains */
    }
  }

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = window.atob(base64);
    const output = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) output[i] = raw.charCodeAt(i);
    return output;
  }

  async function setupNotifications() {
    const status = $("notifyState");
    if (!("Notification" in window)) {
      if (status) status.textContent = "Notifications are not supported in this browser.";
      return;
    }
    const permission = await Notification.requestPermission();
    if (permission !== "granted") {
      if (status) status.textContent = "Notification permission " + permission + ".";
      return;
    }
    if (status) status.textContent = "Notifications enabled on this device.";
    try {
      const vapid = await api("/api/v1/mobile/push/vapid");
      if (!vapid || !vapid.configured || !vapid.publicKey) {
        if (status) {
          status.textContent =
            "Notifications enabled. Push signing is not configured on the Mac, so alerts appear while this tab is open.";
        }
        return;
      }
      if (!("serviceWorker" in navigator) || !("PushManager" in window)) return;
      const registration = await navigator.serviceWorker.ready;
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(vapid.publicKey),
      });
      const raw = subscription.toJSON();
      await api("/api/v1/mobile/push/subscriptions", {
        method: "POST",
        body: {
          endpoint: raw.endpoint,
          keys: raw.keys,
          expirationTime: raw.expirationTime || null,
        },
      });
      if (status) status.textContent = "Push subscription registered for this device.";
    } catch (error) {
      if (status) status.textContent = "Notifications enabled. Push registration unavailable: " + error.message;
    }
  }

  // ─── Tabs ────────────────────────────────────────────────────────────────

  function selectTab(name, options) {
    const target = TABS.includes(name) ? name : "now";
    state.tab = target;
    document.body.dataset.tab = target;
    for (const button of document.querySelectorAll(".app-nav [role='tab']")) {
      const active = button.dataset.tab === target;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.tabIndex = active ? 0 : -1;
      if (active && options && options.focus) button.focus();
    }
    for (const panel of document.querySelectorAll(".page")) {
      panel.hidden = panel.id !== "tab-" + target;
    }
    if (target === "approvals") {
      refreshApprovals().catch(() => {});
      refreshOutbox().catch(() => {});
    } else if (target === "journal") {
      refreshReceipts().catch(() => {});
    } else if (target === "settings") {
      refreshVoiceServer().catch(() => {});
    }
    if (target === "now") {
      const box = $("promptText");
      if (box && !window.matchMedia("(max-width: 900px)").matches) box.focus();
    }
  }

  // ─── Pairing flow ────────────────────────────────────────────────────────

  async function pairDevice(event) {
    event.preventDefault();
    const codeInput = $("pairCode");
    const labelInput = $("pairLabel");
    const button = $("pairBtn");
    const code = (codeInput && codeInput.value ? codeInput.value : "").trim();
    const label = (labelInput && labelInput.value ? labelInput.value : "").trim() || "Phone";
    if (!code.replace(/[^A-Za-z0-9]/g, "")) {
      setStatusLine($("pairStatus"), "Enter the pairing code from your Mac.", "error");
      if (codeInput) codeInput.focus();
      return;
    }
    setStatusLine($("pairStatus"), "Pairing this device...");
    if (button) {
      button.disabled = true;
      button.textContent = "Pairing";
    }
    try {
      const response = await fetch("/api/v1/devices/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ code: code, label: label }),
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload || !payload.token) {
        const detail = parseErrorDetail(payload) || "This code is invalid, used, or expired.";
        throw new Error(detail);
      }
      state.token = payload.token;
      localStorage.setItem(TOKEN_KEY, payload.token);
      if (codeInput) codeInput.value = "";
      log("Device paired: " + (payload.device && payload.device.label ? payload.device.label : label));
      showApp();
      selectTab("now");
      await refreshAll();
    } catch (error) {
      setStatusLine($("pairStatus"), error.message, "error");
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = "Pair this device";
      }
    }
  }

  function unpair() {
    if (!window.confirm("Unpair this browser and remove its device key?")) return;
    clearToken();
    showPairing("This browser forgot its device key. Revoke the device on your Mac if you want it disabled there too.");
  }

  // ─── Wiring ──────────────────────────────────────────────────────────────

  function bind() {
    const pairForm = $("pairForm");
    if (pairForm) pairForm.addEventListener("submit", pairDevice);
    const pairCode = $("pairCode");
    if (pairCode) {
      pairCode.addEventListener("input", () => {
        const formatted = formatPairCode(pairCode.value);
        if (pairCode.value !== formatted) pairCode.value = formatted;
        setPairStatusDefault();
      });
    }

    const promptForm = $("promptForm");
    if (promptForm) promptForm.addEventListener("submit", sendPrompt);
    const promptBox = $("promptText");
    if (promptBox) {
      promptBox.addEventListener("input", autoResizePrompt);
      promptBox.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          if (promptForm) promptForm.requestSubmit();
        }
      });
    }

    const unpairBtn = $("unpairBtn");
    if (unpairBtn) unpairBtn.addEventListener("click", unpair);
    const refreshBtn = $("refreshBtn");
    if (refreshBtn) refreshBtn.addEventListener("click", () => refreshAll());
    const refreshApprovalsBtn = $("refreshApprovalsBtn");
    if (refreshApprovalsBtn) {
      refreshApprovalsBtn.addEventListener("click", () => {
        refreshApprovals().catch((error) => log("Approvals refresh failed: " + error.message));
      });
    }
    const refreshOutboxBtn = $("refreshOutboxBtn");
    if (refreshOutboxBtn) {
      refreshOutboxBtn.addEventListener("click", () => {
        refreshOutbox().catch((error) => log("Outbox refresh failed: " + error.message));
      });
    }
    const refreshReceiptsBtn = $("refreshReceiptsBtn");
    if (refreshReceiptsBtn) {
      refreshReceiptsBtn.addEventListener("click", () => {
        refreshReceipts().catch((error) => log("Receipts refresh failed: " + error.message));
      });
    }
    const notifyBtn = $("notifyBtn");
    if (notifyBtn) notifyBtn.addEventListener("click", setupNotifications);

    const talk = $("talkBtn");
    if (talk) {
      talk.addEventListener("pointerdown", talkPressed);
      talk.addEventListener("pointerup", talkReleased);
      talk.addEventListener("pointercancel", () => stopListening(true));
      talk.addEventListener("pointerleave", () => {
        if (state.prefs.pushToTalk && state.held) stopListening(false);
      });
      talk.addEventListener("keydown", (event) => {
        if (event.code === "Space" || event.code === "Enter") {
          if (state.prefs.pushToTalk) {
            if (!event.repeat) talkPressed(event);
          } else if (!event.repeat) {
            event.preventDefault();
            talkPressed(event);
          }
        }
      });
      talk.addEventListener("keyup", (event) => {
        if ((event.code === "Space" || event.code === "Enter") && state.prefs.pushToTalk) talkReleased(event);
      });
    }

    const controls = [
      { input: $("pushToTalk"), key: "pushToTalk" },
      { input: $("reduceMotion"), key: "reducedMotion" },
      { input: $("privacyPref"), key: "privacyIndicator" },
      { input: $("voiceOutput"), key: "voiceOutput" },
    ];
    for (const control of controls) {
      const input = control.input;
      if (!input) continue;
      input.checked = !!state.prefs[control.key];
      input.addEventListener("change", (event) => {
        state.prefs[control.key] = !!event.target.checked;
        savePrefs();
        renderVoiceState();
      });
    }
    savePrefs();
    renderVoiceState();

    for (const button of document.querySelectorAll(".app-nav [role='tab']")) {
      button.addEventListener("click", () => selectTab(button.dataset.tab));
    }
    const nav = document.querySelector(".app-nav");
    if (nav) {
      nav.addEventListener("keydown", (event) => {
        const keys = ["ArrowDown", "ArrowRight", "ArrowUp", "ArrowLeft", "Home", "End"];
        if (!keys.includes(event.key)) return;
        event.preventDefault();
        const order = Array.from(nav.querySelectorAll("[role='tab']"));
        const focused = event.target && event.target.closest ? event.target.closest("[role='tab']") : null;
        let index = order.indexOf(focused);
        if (index < 0) index = order.findIndex((item) => item.dataset.tab === state.tab);
        if (event.key === "Home") index = 0;
        else if (event.key === "End") index = order.length - 1;
        else if (event.key === "ArrowDown" || event.key === "ArrowRight") index = (index + 1) % order.length;
        else index = (index - 1 + order.length) % order.length;
        selectTab(order[index].dataset.tab, { focus: true });
      });
    }

    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      state.deferredInstall = event;
      const install = $("installBtn");
      if (install) install.hidden = false;
    });
    const installBtn = $("installBtn");
    if (installBtn) {
      installBtn.addEventListener("click", async () => {
        if (!state.deferredInstall) return;
        state.deferredInstall.prompt();
        state.deferredInstall = null;
        installBtn.hidden = true;
      });
    }
    window.addEventListener("appinstalled", () => {
      const install = $("installBtn");
      if (install) install.hidden = true;
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.token) refreshAll();
    });
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(state.prefs));
    } catch (_error) {
      /* storage can be unavailable in private windows */
    }
    document.body.classList.toggle("reduce-motion", !!state.prefs.reducedMotion);
  }

  async function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    try {
      await navigator.serviceWorker.register("/maki/sw.js", { scope: "/maki/" });
    } catch (_error) {
      /* the shell still works without a service worker */
    }
  }

  function boot() {
    const field = new PresenceField($("makiField"));
    state.field = field;
    field.setup();
    field.setMode("pairing");
    bind();
    field.setReduced(!!state.prefs.reduceMotion);
    registerServiceWorker();
    const initial = location.hash.replace(/^#/, "");
    if (TABS.includes(initial)) state.tab = initial;
    if (state.token) {
      showApp();
      selectTab(state.tab);
      refreshAll();
    } else {
      showPairing("");
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
