// CineVault mobile: keeps the page itself available offline-fast; the catalogue, posters and videos always come
// from the server (videos downloaded into the app live in its private storage, see dl-worker.js).
const CACHE = "cv-m-v2";
const SHELL = ["/m/", "/m/m.js", "/m/m.css", "/m/dl-worker.js", "/m/manifest.webmanifest", "/m/icon-192.png"];

self.addEventListener("install", e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).catch(() => {}));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || e.request.headers.has("Range") || url.origin !== location.origin || !url.pathname.startsWith("/m/")) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.status === 200) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request)));
});
