/* Maki PWA service worker: caches the static shell only, never API data. */
"use strict";

const CACHE_NAME = "maki-shell-v3";
const SHELL = [
  "/maki/",
  "/maki/app.js",
  "/maki/styles.css",
  "/maki/bricolage-grotesque.woff2",
  "/maki/manifest.webmanifest",
  "/maki/icon-192.png",
  "/maki/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // Approvals, receipts, transcripts, and tokens stay network-only.
  if (url.pathname.startsWith("/api/")) return;
  if (url.pathname === "/maki/" || url.pathname === "/maki/index.html") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const copy = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put("/maki/", copy));
          return response;
        })
        .catch(() => caches.match("/maki/"))
    );
    return;
  }
  if (url.pathname.startsWith("/maki/")) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request).then((response) => {
        const copy = response.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
        return response;
      }))
    );
  }
});

self.addEventListener("push", (event) => {
  let data = { title: "Maki", body: "An approval or reply is waiting." };
  try {
    if (event.data) {
      const parsed = event.data.json();
      if (parsed && typeof parsed === "object") {
        data.title = typeof parsed.title === "string" ? parsed.title.slice(0, 80) : data.title;
        data.body = typeof parsed.body === "string" ? parsed.body.slice(0, 240) : data.body;
      }
    }
  } catch (_error) { /* keep generic body; push payload never contains secrets */ }
  event.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body,
      icon: "/maki/icon-192.png",
      badge: "/maki/icon-192.png",
      tag: "maki-resident",
      data: { url: "/maki/" },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = "/maki/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if (client.url.includes("/maki/") && "focus" in client) return client.focus();
      }
      return self.clients.openWindow ? self.clients.openWindow(target) : undefined;
    })
  );
});
