// Machina PWA service worker.
// Caches ONLY the static shell assets under /pwa/. API responses, transcripts,
// approvals, and credentials are never cached; every API request stays
// network-only.
const SHELL_CACHE = "machina-pwa-shell-v1";
const SHELL_ASSETS = [
  "/pwa/",
  "/pwa/app.css",
  "/pwa/app.js",
  "/pwa/manifest.webmanifest",
  "/pwa/icon.svg",
  "/pwa/icon-192.png",
  "/pwa/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== SHELL_CACHE).map((key) => caches.delete(key)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (!url.pathname.startsWith("/pwa/")) return; // API and everything else: network only.
  if (SHELL_ASSETS.includes(url.pathname)) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request))
    );
  }
});

// Web Push payloads carry only ids/kind/static copy (never message content).
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_error) {
    data = {};
  }
  const title = typeof data.title === "string" ? data.title : "Machina";
  const body = typeof data.body === "string" ? data.body : "Open Machina.";
  const options = {
    body,
    tag: typeof data.tag === "string" ? data.tag : "machina",
    data: {
      kind: data.kind || "test",
      sessionId: data.sessionId || "",
      turnId: data.turnId || "",
      approvalId: data.approvalId || ""
    },
    icon: "/pwa/icon-192.png"
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const target = data.sessionId ? `/pwa/?session=${encodeURIComponent(data.sessionId)}` : "/pwa/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if ("focus" in client) {
          client.postMessage({ type: "push-click", data });
          return client.focus();
        }
      }
      return self.clients.openWindow(target);
    })
  );
});
