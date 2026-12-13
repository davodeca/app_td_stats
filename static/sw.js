/* TradeBattle service worker.
   Shows push alerts (app/push.py) with their count on the app icon.
   Caches the stylesheet and the icons, and nothing else (the font is the phone's own).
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
  return url.origin === self.location.origin && (
    url.pathname === "/static/app.css"
    || url.pathname.startsWith("/static/icons/")
    || url.pathname === "/favicon.ico"
    || url.pathname === "/apple-touch-icon.png");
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


/* Push alerts: the server's message (encrypted for this device) becomes a notification; a newer
   one with the same tag replaces the older. The app icon shows how many are unread. */
function countOnIcon() {
  return self.registration.getNotifications().then((shown) => {
    const nav = self.navigator;
    if (!nav || !("setAppBadge" in nav)) return undefined;
    return shown.length ? nav.setAppBadge(shown.length) : nav.clearAppBadge();
  }).catch(() => undefined);
}

function sitePath(url) {  // only a path on this site: an alert never opens another one
  return typeof url === "string" && url.startsWith("/") && !url.startsWith("//") ? url : "/";
}

self.addEventListener("push", (event) => {
  let alert = {};
  try {
    alert = event.data ? event.data.json() : {};
  } catch (error) {
    alert = {};
  }
  const title = typeof alert.title === "string" && alert.title ? alert.title : "TradeBattle";
  const options = {
    body: typeof alert.body === "string" ? alert.body : "",
    icon: "/static/icons/icon-192.png",
    badge: "/static/icons/badge-96.png",
    data: { url: sitePath(alert.url) },
  };
  if (typeof alert.tag === "string" && alert.tag) options.tag = alert.tag;
  event.waitUntil(self.registration.showNotification(title, options).then(countOnIcon));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(sitePath(event.notification.data && event.notification.data.url), self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      const open = windows.find((client) => new URL(client.url).origin === self.location.origin);
      if (!open) return self.clients.openWindow(target);
      return open.focus().then((client) => (client && "navigate" in client ? client.navigate(target) : client))
        .catch(() => self.clients.openWindow(target));
    }).then(countOnIcon)
  );
});

self.addEventListener("notificationclose", (event) => {
  event.waitUntil(countOnIcon());
});
