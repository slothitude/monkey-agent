/* LEGION Document Intelligence — service worker (PWA shell).
   Cache-first for the app shell; the /v1 API is always network (live data,
   honest errors — never served stale from cache). */
const SHELL = [
  "/",
  "/manifest.webmanifest",
  "/icon.svg",
];
const CACHE = "docintel-shell-v1";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.pathname.startsWith("/v1/") || e.request.method !== "GET") {
    return; // live API: straight to the network, honest failures
  }
  e.respondWith(
    caches.match(e.request, { ignoreSearch: true }).then(
      (hit) => hit || fetch(e.request).then((resp) => {
        const copy = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
        return resp;
      }).catch(() => caches.match("/"))
    )
  );
});
