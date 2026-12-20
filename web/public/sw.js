// Machina web shell service worker: makes the app installable without ever
// caching conversations, transcripts, approvals, or credentials. Every request
// stays network-only; the worker only claims clients.
self.addEventListener("install", () => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener("fetch", () => {
  // Intentionally no respondWith(): default browser network handling, no cache.
});
