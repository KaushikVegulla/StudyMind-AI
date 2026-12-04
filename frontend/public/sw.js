/* StudyMind service worker (Batch 4, Gap 5) — hand-written, no
 * dependencies.
 *
 * Strategy:
 * - App shell + static assets (same origin): cache-first, so the
 *   installed app opens instantly and offline.
 * - Navigations: network-first, falling back to the cached shell
 *   when offline.
 * - /api/* (any origin — the API may live on another host): network
 *   only. API responses are NEVER cached: study data must never be
 *   served stale, and answers are per-question anyway.
 *
 * Bump SHELL_CACHE on any shell change so old caches are dropped on
 * activate. Vite's hashed /assets/* files are cached at runtime
 * under their exact URLs, so a new deploy's new hashes simply miss
 * the old cache and are fetched fresh.
 */
const SHELL_CACHE = "studymind-shell-v1";
const SHELL_URLS = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon-maskable-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL_URLS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;

  const url = new URL(request.url);

  // API: network only, never cached (see header note).
  if (url.pathname.startsWith("/api/")) return;

  // Navigations: fresh page when online, cached shell when offline.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).catch(() => caches.match("/index.html"))
    );
    return;
  }

  // Same-origin static assets: cache-first, then network (and keep
  // a copy for next time).
  if (url.origin === self.location.origin) {
    event.respondWith(
      caches.match(request).then((hit) => hit || fetch(request).then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(SHELL_CACHE).then((cache) => cache.put(request, copy));
        }
        return res;
      }))
    );
  }
  // Cross-origin non-API requests are left to the browser.
});
