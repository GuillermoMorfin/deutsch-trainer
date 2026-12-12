// Service worker: app shell cached for offline use; API is network-first with cached fallback.
const CACHE = "trainer-v38";
const SHELL = ["/", "/static/styles.css", "/static/theme.css", "/static/dark.css", "/static/app.js", "/static/icon.svg", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  // Network first so data and code stay fresh; cache is the offline fallback.
  e.respondWith(
    fetch(req, { cache: "no-cache" })  // revalidate with the server so updates show up immediately
      .then((res) => {
        if (res.ok) caches.open(CACHE).then((c) => c.put(req, res.clone()));
        return res;
      })
      // API: last cached answer, else a clear JSON error (never the HTML start page, which can't be parsed)
      .catch(() => caches.match(req).then((r) => r || (url.pathname.startsWith("/api/")
        ? new Response(JSON.stringify({ detail: "offline" }), { status: 503, headers: { "Content-Type": "application/json" } })
        : caches.match("/"))))
  );
});
