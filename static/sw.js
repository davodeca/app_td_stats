/* TradeBattle service worker.
   Caches the stylesheet, the fonts and the icons, and nothing else.
   Pages are never cached: a stale result in a competition is worse than a slow
   load, so every navigation and every data request goes to the network. */
const VERSION = "__ASSET_VERSION__";
const CACHE = "tradebattle-static-" + VERSION;
const PRECACHE = [
  "/static/app.css?v=" + VERSION,
  "/static/icons/icon-180.png",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/favicon.ico",
];

function isStaticAsset(url) {
  if (url.origin === self.location.origin) {
    return url.pathname === "/static/app.css"
      || url.pathname.startsWith("/static/icons/")
      || url.pathname === "/favicon.ico"
      || url.pathname === "/apple-touch-icon.png";
  }
  return url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com";
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((name) => name !== CACHE).map((name) => caches.delete(name))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || !isStaticAsset(new URL(request.url))) {
    return; // not ours: the browser fetches it from the network as usual
  }
  event.respondWith(
    caches.open(CACHE).then((cache) =>
      cache.match(request).then((hit) => hit || fetch(request).then((response) => {
        if (response.ok || response.type === "opaque") cache.put(request, response.clone());
        return response;
      }))
    )
  );
});
