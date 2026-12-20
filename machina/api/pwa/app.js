/* Maki private resident PWA shell. No dependencies, no inline script, no audio upload. */
(function () {
  "use strict";

  const TOKEN_KEY = "maki.deviceToken.v1";
  const PREFS_KEY = "maki.voicePrefs.v1";
  const $ = (id) => document.getElementById(id);

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    status: null,
    approvals: [],
    outbox: [],
    receipts: [],
    voiceServer: null,
    recognition: null,
    listening: false,
    held: false,
    micPermission: "unknown",
    prefs: Object.assign(
      { pushToTalk: true, reducedMotion: false, privacyIndicator: true, voiceOutput: false },
      JSON.parse(localStorage.getItem(PREFS_KEY) || "{}")
    ),
    deferredInstall: null,
    refreshTimer: null,
  };

  function log(message) {
    const item = document.createElement("li");
    item.textContent = new Date().toLocaleTimeString() + " · " + message;
    const list = $("logList");
    list.prepend(item);
    while (list.children.length > 12) list.removeChild(list.lastChild);
  }

  function setText(id, value) {
    const node = $(id);
    if (node) node.textContent = value == null || value === "" ? "—" : String(value);
  }

  function savePrefs() {
    localStorage.setItem(PREFS_KEY, JSON.stringify(state.prefs));
    document.body.classList.toggle("reduce-motion", !!state.prefs.reducedMotion);
  }

  function authHeaders(extra) {
    const headers = Object.assign({ "Content-Type": "application/json" }, extra || {});
    if (state.token) headers["Authorization"] = "Bearer " + state.token;
    return headers;
  }

  async function api(path, options) {
    const opts = Object.assign({}, options || {});
    opts.headers = authHeaders(opts.body ? {} : {});
    if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
    const response = await fetch(path, opts);
    let payload = null;
    try { payload = await response.json(); } catch (_error) { payload = null; }
    if (response.status === 401) {
      clearToken();
      showPairing("This device is not paired or its token expired. Enter a new pairing code.");
    }
    if (!response.ok) {
      const detail = payload && payload.detail ? payload.detail : payload;
      const message = typeof detail === "string" ? detail : detail && detail.reason ? detail.reason : "request failed (" + response.status + ")";
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function clearToken() {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    if (state.refreshTimer) clearInterval(state.refreshTimer);
    state.refreshTimer = null;
  }

  function showPairing(message) {
    $("pairSection").hidden = false;
    $("appSection").hidden = true;
    setText("pairStatus", message || "");
    if (state.token) {
      $("pairSection").hidden = true;
      $("appSection").hidden = false;
    }
  }

  function showApp() {
    $("pairSection").hidden = true;
    $("appSection").hidden = false;
    if (!state.refreshTimer) state.refreshTimer = setInterval(() => { if (!document.hidden) refreshAll(); }, 8000);
  }

  /* ── Pairing ─────────────────────────────────────────────── */
  async function pairDevice(event) {
    event.preventDefault();
    const code = $("pairCode").value.trim();
    const label = $("pairLabel").value.trim() || "Phone";
    if (!code) return;
    setText("pairStatus", "Pairing…");
    try {
      const response = await fetch("/api/v1/devices/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: code, label: label }),
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload || !payload.token) {
        const detail = payload && payload.detail ? payload.detail : "Pairing failed";
        throw new Error(typeof detail === "string" ? detail : detail.reason || "Pairing failed");
      }
      state.token = payload.token;
      localStorage.setItem(TOKEN_KEY, payload.token);
      $("pairCode").value = "";
      log("Device paired: " + (payload.device && payload.device.label ? payload.device.label : label));
      showApp();
      await refreshAll();
    } catch (error) {
      setText("pairStatus", error.message);
    }
  }

  function unpair() {
    clearToken();
    showPairing("This browser forgot its device token. Unpair the device on the computer if you also want the server token revoked.");
  }

  /* ── Status, approvals, receipts ─────────────────────────── */
  async function refreshStatus() {
    const payload = await api("/api/v1/mobile/resident/status");
    state.status = payload;
    setText("residentName", payload.name);
    setText("residentState", payload.paused ? "Paused" : payload.turnRunning ? "Working" : "Available");
    setText("residentMode", payload.autonomyMode);
    setText("residentTurn", payload.turnRunning ? "Running" : "Idle");
    setText("residentApprovals", payload.pendingApprovals);
    const budget = payload.budget && payload.budget.remaining ? payload.budget.remaining : null;
    if (budget) {
      const limits = payload.budget.limits || {};
      $("budgetBox").textContent = "Today (" + (payload.budget.day || "") + "): " + budget.actions + " actions · " +
        budget.tokens + " tokens · $" + (budget.costMicros / 1000000).toFixed(2) + " cost remaining of limits " +
        (limits.dailyActions != null ? limits.dailyActions + " actions" : "enforced");
    } else {
      $("budgetBox").textContent = "Budget status unavailable — resident actions fail closed until the budget store is reachable.";
    }
  }

  async function refreshApprovals() {
    const payload = await api("/api/v1/mobile/approvals");
    state.approvals = (payload && payload.approvals) || [];
    const list = $("approvalList");
    list.replaceChildren();
    setText("residentApprovals", state.approvals.length);
    if (!state.approvals.length) {
      const empty = document.createElement("li");
      empty.textContent = "No pending approvals.";
      list.appendChild(empty);
      return;
    }
    for (const item of state.approvals) {
      const li = document.createElement("li");
      const title = document.createElement("strong");
      title.textContent = (item.operation || "action") + " · " + (item.target || "");
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = "Digest " + String(item.digest || "").slice(0, 16) + "… · session " + (item.session_id || item.sessionId || "");
      li.append(title, meta);
      if (item.operation === "channel.send") {
        const hint = document.createElement("div");
        hint.className = "meta";
        hint.textContent = "Approving records your decision only. Confirm the one-time send under Outbound messages.";
        li.appendChild(hint);
      }
      if (item.command) {
        const cmd = document.createElement("div");
        cmd.className = "cmd";
        cmd.textContent = item.command;
        li.appendChild(cmd);
      } else if (item.content_preview) {
        const preview = document.createElement("div");
        preview.className = "cmd";
        preview.textContent = item.content_preview;
        li.appendChild(preview);
      }
      const actions = document.createElement("div");
      actions.className = "actions";
      for (const verdict of ["approved", "denied"]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = verdict === "approved" ? "primary" : "ghost danger";
        button.textContent = verdict === "approved" ? "Allow once" : "Deny";
        button.addEventListener("click", () => resolveApproval(item, verdict, button));
        actions.appendChild(button);
      }
      li.appendChild(actions);
      list.appendChild(li);
    }
  }

  async function resolveApproval(item, verdict, button) {
    const requestId = item.request_id || item.requestId;
    if (!requestId) return;
    button.disabled = true;
    try {
      await api("/api/v1/mobile/approvals/" + encodeURIComponent(requestId) + "/resolve", {
        method: "POST",
        body: { requestId: requestId, sessionId: item.session_id || item.sessionId || null, verdict: verdict, grant: "once" },
      });
      log((verdict === "approved" ? "Approved " : "Denied ") + requestId.slice(0, 8));
      await refreshAll();
    } catch (error) {
      log("Approval failed: " + error.message);
      button.disabled = false;
    }
  }

  async function refreshReceipts() {
    const payload = await api("/api/v1/mobile/resident/receipts?limit=10");
    state.receipts = (payload && payload.receipts) || [];
    setText("receiptCount", payload && payload.count != null ? payload.count : state.receipts.length);
    const list = $("receiptList");
    list.replaceChildren();
    if (!state.receipts.length) {
      const empty = document.createElement("li");
      empty.textContent = "No receipts yet.";
      list.appendChild(empty);
      return;
    }
    for (const receipt of state.receipts) {
      const li = document.createElement("li");
      const title = document.createElement("strong");
      title.textContent = "#" + receipt.seq + " · " + (receipt.kind || "action") + " · " + (receipt.action || "") + " · " + (receipt.outcome || "");
      const meta = document.createElement("div");
      meta.className = "meta";
      const proof = receipt.provenance && receipt.provenance.label ? receipt.provenance.label : "unsigned-local";
      meta.textContent = (receipt.createdAt ? new Date(receipt.createdAt).toLocaleString() + " · " : "") + proof +
        (receipt.approval && receipt.approval.id ? " · approval " + String(receipt.approval.id).slice(0, 8) : "");
      const chain = document.createElement("div");
      chain.className = "meta";
      chain.textContent = "chain " + String(receipt.chainHash || "").slice(0, 16) + "…";
      li.append(title, meta, chain);
      list.appendChild(li);
    }
  }

  /* ── Outbound messages: approval is explicit, sending is a second explicit step ── */
  function outboxStatusText(item) {
    switch (item.status) {
      case "pending_approval": return "Waiting for explicit human approval";
      case "approved": return item.approvalExpired ? "Approval expired — not sent" : "Approved — waiting for you to confirm send";
      case "sending": return "Send in progress — do not resend";
      case "sent": return "Sent";
      case "failed": return "Not sent (definitely rejected)";
      case "unknown": return "Outcome unknown — not retried automatically; check the destination before creating a new request";
      case "denied": return "Not sent (denied or expired)";
      case "cancelled": return "Cancelled";
      default: return item.status || "unknown";
    }
  }

  async function refreshOutbox() {
    const payload = await api("/api/v1/mobile/resident/outbox");
    state.outbox = (payload && payload.outbox) || [];
    const list = $("outboxList");
    list.replaceChildren();
    if (!state.outbox.length) {
      const empty = document.createElement("li");
      empty.textContent = "No outbound channel messages.";
      list.appendChild(empty);
      return;
    }
    for (const item of state.outbox) {
      const li = document.createElement("li");
      li.dataset.outboxId = item.id;
      const title = document.createElement("strong");
      title.textContent = (item.channelName || item.channelKind || "channel") + " · " + outboxStatusText(item);
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = "Outbox " + String(item.id || "").slice(0, 8) + "… · approval " +
        String(item.approvalId || "").slice(0, 8) + "… · transport " + (item.transport || "local") +
        (item.transportConfigured
          ? " (configured)"
          : (item.transport === "local" || !item.transport ? " (local spool)" : " (credentials missing)"));
      const proof = document.createElement("div");
      proof.className = "meta";
      proof.textContent = "Digest " + String(item.approvalDigest || "").slice(0, 16) + "… · body hash " +
        String(item.bodyHash || "").slice(0, 16) + "… · recipient " + (item.recipientDigest || "—");
      li.append(title, meta, proof);
      if (item.status === "approved" && !item.canExecute) {
        const why = document.createElement("div");
        why.className = "meta";
        why.textContent = item.approvalExpired
          ? "Approval expired. Create a new request and approve it again."
          : (item.channelStatus && item.channelStatus !== "active"
            ? "Channel is not active. Resume/re-enable it before sending."
            : (item.approvalStatus && item.approvalStatus !== "approved"
              ? "The approval is no longer active (status: " + item.approvalStatus + ")."
              : "This device cannot send it (approve scope or a recorded human approval is required)."));
        li.appendChild(why);
      }
      if (item.error) {
        const err = document.createElement("div");
        err.className = "meta";
        err.textContent = "Reason: " + String(item.error).replace(/_/g, " ");
        li.appendChild(err);
      }
      if (item.status === "approved" && item.canExecute) {
        const actions = document.createElement("div");
        actions.className = "actions";
        const button = document.createElement("button");
        button.type = "button";
        button.className = "primary";
        button.textContent = "Send approved message";
        button.addEventListener("click", () => confirmSendOutbox(item, button));
        actions.appendChild(button);
        li.appendChild(actions);
      }
      list.appendChild(li);
    }
  }

  async function confirmSendOutbox(item, button) {
    const summary = "Send this exact approved message now?\n\n" +
      "Channel: " + (item.channelName || item.channelKind || "channel") + "\n" +
      "Outbox: " + String(item.id || "") + "\n" +
      "Approval digest: " + String(item.approvalDigest || "") + "\n" +
      "Transport: " + (item.transport || "local") + "\n\n" +
      "This performs the one-time send. If the outcome is unknown it will not be retried automatically.";
    if (!window.confirm(summary)) return;
    button.disabled = true;
    setText("outboxStatus", "Sending approved message…");
    try {
      const result = await api("/api/v1/mobile/resident/outbox/" + encodeURIComponent(item.id) + "/execute", {
        method: "POST",
        body: {},
      });
      const status = (result && result.status) || "unknown";
      let message = "Outbound message: " + status;
      if (status === "sent") {
        message = "Sent" + (result.already ? " already" : "") + (result.transportId ? " · " + result.transportId : "") + ".";
      } else if (status === "unknown") {
        message = "Outcome unknown — not retried automatically. Check the destination before creating a new approval.";
      } else if (status === "failed") {
        message = "Not sent — the transport rejected it" + (result.reason ? " (" + result.reason.replace(/_/g, " ") + ")" : "") + ".";
      } else if (status === "denied" || status === "cancelled") {
        message = "Not sent — " + (result.reason || status).replace(/_/g, " ") + ".";
      } else if (status === "pending_approval") {
        message = "This message still needs explicit human approval.";
      } else if (status === "sending") {
        message = "A send is already in progress; it will not be duplicated.";
      }
      setText("outboxStatus", message);
      log("Outbox " + String(item.id || "").slice(0, 8) + ": " + status);
    } catch (error) {
      setText("outboxStatus", "Could not send: " + error.message);
      log("Outbox send failed: " + error.message);
    } finally {
      try { await refreshOutbox(); } catch (_error) { /* status refresh below */ }
      refreshStatus().catch(() => {});
      refreshReceipts().catch(() => {});
    }
  }

  async function refreshVoiceServer() {
    try {
      state.voiceServer = await api("/api/v1/mobile/resident/voice");
      renderVoiceState();
    } catch (error) {
      state.voiceServer = null;
    }
  }

  async function refreshAll() {
    if (!state.token) return;
    try {
      await refreshStatus();
      await Promise.all([refreshApprovals(), refreshOutbox(), refreshReceipts(), refreshVoiceServer()]);
    } catch (error) {
      if (error.status !== 401) log("Refresh failed: " + error.message);
    }
  }

  /* ── Prompting ───────────────────────────────────────────── */
  async function promptText(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed) return;
    const payload = await api("/api/v1/mobile/resident/prompt", { method: "POST", body: { text: trimmed } });
    log("Sent to Maki · turn " + String((payload && payload.turnId) || "").slice(0, 8));
    setText("promptStatus", "Sent. Maki will reply in the conversation on your paired surfaces.");
    if (state.prefs.voiceOutput) speakLocally("Sent.");
  }

  async function sendPrompt(event) {
    event.preventDefault();
    const box = $("promptText");
    const text = box.value;
    if (!text.trim()) return;
    try {
      await promptText(text);
      box.value = "";
    } catch (error) {
      setText("promptStatus", error.message);
    }
  }

  /* ── Voice: push-to-talk, explicit permission, privacy indicator ── */
  function micOpen() { return state.listening; }

  function renderVoiceState() {
    const indicator = $("privacyIndicator");
    const showIndicator = micOpen() && state.prefs.privacyIndicator;
    indicator.hidden = !showIndicator;
    $("talkBtn").setAttribute("aria-pressed", state.listening ? "true" : "false");
    document.body.classList.toggle("reduce-motion", !!state.prefs.reducedMotion);
    let label = "Voice idle";
    if (state.listening) label = "Listening… release to send";
    else if (state.micPermission === "denied") label = "Microphone or speech permission denied — type instead.";
    else if (state.micPermission === "unavailable") label = "On-device speech recognition is unavailable in this browser — type instead.";
    else if (state.micPermission === "requesting") label = "Requesting microphone permission…";
    else if (state.micPermission === "granted") label = state.prefs.pushToTalk ? "Hold to talk ready" : "Tap to talk ready";
    setText("voiceState", label);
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
      $("promptText").value = (finalText || interim).trim();
    };
    recognition.onerror = (event) => {
      const code = event && event.error ? event.error : "error";
      if (code === "not-allowed" || code === "service-not-allowed") state.micPermission = "denied";
      else if (code === "audio-capture" || code === "network") state.micPermission = "unavailable";
      stopListening(false);
      renderVoiceState();
      log("Voice recognition: " + code);
    };
    recognition.onend = () => {
      const text = finalText.trim();
      stopListening(false);
      renderVoiceState();
      if (text) {
        promptText(text).then(() => { $("promptText").value = ""; }).catch((error) => setText("promptStatus", error.message));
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
    state.micPermission = "requesting";
    setText("promptText", "");
    try {
      state.recognition.start();
      state.listening = true;
      renderVoiceState();
    } catch (error) {
      state.listening = false;
      state.micPermission = "unknown";
      renderVoiceState();
    }
  }

  function stopListening(cancel) {
    state.held = false;
    if (!state.listening) { renderVoiceState(); return; }
    state.listening = false;
    if (cancel && state.recognition) {
      try { state.recognition.abort(); } catch (_error) { /* ignore */ }
    } else if (state.recognition) {
      try { state.recognition.stop(); } catch (_error) { /* ignore */ }
    }
    renderVoiceState();
  }

  function talkPressed(event) {
    if (event) event.preventDefault();
    if (!state.prefs.pushToTalk) {
      if (state.listening) stopListening(false); else startListening();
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
    } catch (_error) { /* graceful fallback: text remains */ }
  }

  /* ── Notifications / push-friendly surface ───────────────── */
  async function setupNotifications() {
    const status = $("notifyState");
    if (!("Notification" in window)) {
      status.textContent = "Notifications are not supported in this browser.";
      return;
    }
    const permission = await Notification.requestPermission();
    if (permission !== "granted") {
      status.textContent = "Notification permission " + permission + ".";
      return;
    }
    status.textContent = "Notifications enabled on this device.";
    try {
      const vapid = await api("/api/v1/mobile/push/vapid");
      if (!vapid || !vapid.configured || !vapid.publicKey) {
        status.textContent = "Notifications enabled; server push signing is not configured, so alerts appear while the app is running.";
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
        body: { endpoint: raw.endpoint, keys: raw.keys, expirationTime: raw.expirationTime || null },
      });
      status.textContent = "Push subscription registered for this device.";
    } catch (error) {
      status.textContent = "Notifications enabled; push registration unavailable: " + error.message;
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

  /* ── Wiring ──────────────────────────────────────────────── */
  function bind() {
    $("pairForm").addEventListener("submit", pairDevice);
    $("unpairBtn").addEventListener("click", unpair);
    $("refreshBtn").addEventListener("click", refreshAll);
    $("refreshApprovalsBtn").addEventListener("click", () => refreshApprovals().catch((e) => log(e.message)));
    $("refreshOutboxBtn").addEventListener("click", () => refreshOutbox().catch((e) => log(e.message)));
    $("refreshReceiptsBtn").addEventListener("click", () => refreshReceipts().catch((e) => log(e.message)));
    $("promptForm").addEventListener("submit", sendPrompt);
    $("notifyBtn").addEventListener("click", setupNotifications);

    const talk = $("talkBtn");
    talk.addEventListener("pointerdown", talkPressed);
    talk.addEventListener("pointerup", talkReleased);
    talk.addEventListener("pointercancel", () => stopListening(true));
    talk.addEventListener("pointerleave", () => { if (state.prefs.pushToTalk && state.held) stopListening(false); });
    talk.addEventListener("keydown", (event) => {
      if (event.code === "Space" || event.code === "Enter") {
        if (state.prefs.pushToTalk) { if (!event.repeat) talkPressed(event); }
        else if (!event.repeat) { event.preventDefault(); talkPressed(event); }
      }
    });
    talk.addEventListener("keyup", (event) => {
      if ((event.code === "Space" || event.code === "Enter") && state.prefs.pushToTalk) talkReleased(event);
    });

    $("pushToTalk").checked = !!state.prefs.pushToTalk;
    $("reduceMotion").checked = !!state.prefs.reducedMotion;
    $("privacyPref").checked = !!state.prefs.privacyIndicator;
    $("voiceOutput").checked = !!state.prefs.voiceOutput;
    $("pushToTalk").addEventListener("change", (e) => { state.prefs.pushToTalk = e.target.checked; savePrefs(); renderVoiceState(); });
    $("reduceMotion").addEventListener("change", (e) => { state.prefs.reducedMotion = e.target.checked; savePrefs(); renderVoiceState(); });
    $("privacyPref").addEventListener("change", (e) => { state.prefs.privacyIndicator = e.target.checked; savePrefs(); renderVoiceState(); });
    $("voiceOutput").addEventListener("change", (e) => { state.prefs.voiceOutput = e.target.checked; savePrefs(); });
    savePrefs();

    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      state.deferredInstall = event;
      $("installBtn").hidden = false;
    });
    $("installBtn").addEventListener("click", async () => {
      if (!state.deferredInstall) return;
      state.deferredInstall.prompt();
      state.deferredInstall = null;
      $("installBtn").hidden = true;
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden && state.token) refreshAll(); });
  }

  async function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    try { await navigator.serviceWorker.register("/maki/sw.js", { scope: "/maki/" }); }
    catch (_error) { /* PWA shell still works without a service worker */ }
  }

  document.addEventListener("DOMContentLoaded", () => {
    bind();
    registerServiceWorker();
    if (state.token) {
      showApp();
      refreshAll();
    } else {
      showPairing("");
    }
  });
})();
