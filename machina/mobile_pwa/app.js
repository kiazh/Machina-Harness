// Minimal paired mobile shell. Talks only to /api/v1/mobile/* with a bearer
// device token stored in localStorage; no API key or credential is embedded.
(function () {
  "use strict";
  const TOKEN_KEY = "machina.deviceToken";
  const state = { token: localStorage.getItem(TOKEN_KEY) || "", sessionId: "", source: null };
  const $ = (id) => document.getElementById(id);

  function showError(message) {
    $("error").textContent = message || "";
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({ Authorization: "Bearer " + state.token }, opts.headers || {});
    if (opts.body && !opts.headers["Content-Type"]) opts.headers["Content-Type"] = "application/json";
    const response = await fetch(path, opts);
    if (response.status === 401) {
      localStorage.removeItem(TOKEN_KEY);
      state.token = "";
      render();
      throw new Error("Device token rejected; pair again.");
    }
    if (!response.ok) {
      let detail = "Request failed (" + response.status + ")";
      try { detail = JSON.stringify(await response.json()); } catch (_e) { /* keep */ }
      throw new Error(detail);
    }
    return response.json();
  }

  function render() {
    const signedIn = Boolean(state.token);
    $("pair").hidden = signedIn;
    $("signed-in").hidden = !signedIn;
    if (signedIn) {
      loadSessions();
      loadApprovals();
    }
  }

  async function loadSessions() {
    try {
      const data = await api("/api/v1/mobile/sessions");
      const list = $("sessions");
      list.textContent = "";
      for (const session of data.sessions || []) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = (session.title || "Session") + " · " + (session.kind || "harness");
        button.addEventListener("click", () => openSession(session.id, session.title || "Session"));
        item.appendChild(button);
        list.appendChild(item);
      }
    } catch (error) { showError(error.message); }
  }

  async function loadApprovals() {
    try {
      const data = await api("/api/v1/mobile/approvals");
      const list = $("approvals");
      list.textContent = "";
      for (const approval of data.approvals || []) {
        const item = document.createElement("li");
        item.textContent = (approval.operation || "action") + " · " + (approval.target || "") + " ";
        for (const verdict of ["approved", "denied"]) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "secondary";
          button.textContent = verdict;
          button.addEventListener("click", async () => {
            try {
              await api("/api/v1/mobile/approvals/" + encodeURIComponent(approval.request_id) + "/resolve", {
                method: "POST",
                body: JSON.stringify({ requestId: approval.request_id, sessionId: approval.session_id, verdict })
              });
              loadApprovals();
            } catch (error) { showError(error.message); }
          });
          item.appendChild(button);
        }
        list.appendChild(item);
      }
    } catch (error) { showError(error.message); }
  }

  async function openSession(sessionId, title) {
    state.sessionId = sessionId;
    $("conversation").hidden = false;
    $("conversation-title").textContent = title;
    let cursor = 0;
    try {
      const history = await api("/api/v1/mobile/sessions/" + sessionId + "/history");
      cursor = history.cursor || 0;
      $("transcript").textContent = (history.history || [])
        .map((entry) => (entry.role || "?") + ": " + (entry.content || "")).join("\n");
    } catch (error) { showError(error.message); }
    historyCursor = cursor;
    streamEvents(cursor);
  }

  let historyCursor = 0;
  function streamEvents(after) {
    if (state.source) state.source.close();
    const url = "/api/v1/mobile/sessions/" + state.sessionId + "/events?after=" + after;
    fetch(url, { headers: { Authorization: "Bearer " + state.token } }).then(async (response) => {
      if (!response.ok || !response.body) throw new Error("event stream unavailable");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";
        for (const frame of frames) {
          const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
          if (!dataLine) continue;
          try {
            const event = JSON.parse(dataLine.slice(6));
            if (typeof event.seq === "number") historyCursor = Math.max(historyCursor, event.seq);
            if (event.type === "text" && event.payload && event.payload.content) {
              $("transcript").textContent += event.payload.content;
            } else if (event.type === "needs_approval") {
              loadApprovals();
            } else if (event.type === "done") {
              $("transcript").textContent += "\n[" + (event.payload.status || "done") + "]";
            }
          } catch (_e) { /* ignore malformed frame */ }
        }
      }
    }).catch((error) => showError(error.message));
  }

  async function enablePush() {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      throw new Error("Push notifications are not available in this browser.");
    }
    const permission = await Notification.requestPermission();
    if (permission !== "granted") throw new Error("Notification permission was not granted.");
    const registration = await navigator.serviceWorker.ready;
    const config = await api("/api/v1/mobile/push/vapid");
    if (!config.configured) throw new Error("Push is not configured on the server (VAPID keys missing).");
    const raw = config.publicKey.replace(/-/g, "+").replace(/_/g, "/");
    const padded = raw + "=".repeat((4 - raw.length % 4) % 4);
    const applicationServerKey = Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
    const subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
    const json = subscription.toJSON();
    await api("/api/v1/mobile/push/subscriptions", {
      method: "POST",
      body: JSON.stringify({ endpoint: json.endpoint, keys: json.keys })
    });
    $("status").textContent = "Push notifications enabled.";
  }

  $("pair-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("");
    try {
      const response = await fetch("/api/v1/devices/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: $("pair-code").value.trim(), label: $("pair-label").value.trim() })
      });
      if (!response.ok) throw new Error("Pairing failed (" + response.status + ")");
      const payload = await response.json();
      state.token = payload.token;
      localStorage.setItem(TOKEN_KEY, state.token);
      render();
    } catch (error) { showError(error.message); }
  });

  $("prompt-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.sessionId) return;
    try {
      const key = (crypto.randomUUID && crypto.randomUUID()) || String(Date.now());
      await api("/api/v1/mobile/sessions/" + state.sessionId + "/turns", {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body: JSON.stringify({ text: $("prompt-text").value })
      });
      $("prompt-text").value = "";
      streamEvents(historyCursor);
    } catch (error) { showError(error.message); }
  });

  $("enable-push").addEventListener("click", () => enablePush().catch((error) => showError(error.message)));
  $("sign-out").addEventListener("click", () => {
    localStorage.removeItem(TOKEN_KEY);
    state.token = "";
    render();
  });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/pwa/sw.js", { scope: "/pwa/" }).catch(() => {});
  }
  render();
})();
