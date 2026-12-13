// Push alerts in the browser, against stub browser objects (no browser involved):
// static/sw.js shows each alert, counts the unread ones on the app icon and opens the alert's page;
// static/app.js turns alerts on and off on the Alerts page.
// tests/test_push.py runs it: node tests/js/push_alerts.js static/sw.js static/app.js
const fs = require("fs");
const worker = fs.readFileSync(process.argv[2], "utf8");
const page = fs.readFileSync(process.argv[3], "utf8");

function check(name, cond) { console.log((cond ? "ok   " : "FAIL ") + name); if (!cond) process.exitCode = 1; }
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// ---------------------------------------------------------------------------
// The service worker
// ---------------------------------------------------------------------------

function workerEnv(windows) {
  const listeners = {};
  const shown = [];
  const opened = [];
  const self = {
    location: { origin: "https://tb.example" },
    registration: {
      showNotification(title, options) {
        for (const n of shown) if (options.tag && n.options.tag === options.tag) n.closed = true;
        shown.push({ title, options, closed: false });
        return Promise.resolve();
      },
      getNotifications: () => Promise.resolve(shown.filter((n) => !n.closed)),
    },
    navigator: {
      badge: null,
      setAppBadge(count) { this.badge = count; return Promise.resolve(); },
      clearAppBadge() { this.badge = 0; return Promise.resolve(); },
    },
    clients: {
      matchAll: () => Promise.resolve(windows),
      openWindow: (url) => { opened.push(url); return Promise.resolve(); },
    },
    addEventListener: (type, fn) => { listeners[type] = fn; },
    skipWaiting: () => Promise.resolve(),
  };
  new Function("self", "caches", "fetch", worker)(self, {}, () => Promise.reject(new Error("offline")));
  async function fire(type, event) {
    const pending = [];
    listeners[type](Object.assign({ waitUntil: (p) => pending.push(p) }, event));
    await Promise.all(pending);
  }
  const data = (value) => ({ data: { json: () => (typeof value === "string" ? JSON.parse(value) : value) } });
  return { self, shown, opened, fire, data };
}

async function workerChecks() {
  let w = workerEnv([]);
  await w.fire("push", w.data({ title: "Ann passed you", body: "Week 1: Ann +3.00%, you +2.00%.",
                                url: "/week/2026-11-09", tag: "passed-1", kind: "overtaken" }));
  const first = w.shown[0];
  check("an alert shows with its words, the app icon and the status-bar badge",
    first.title === "Ann passed you" && first.options.body === "Week 1: Ann +3.00%, you +2.00%."
    && first.options.icon === "/static/icons/icon-192.png" && first.options.badge === "/static/icons/badge-96.png"
    && first.options.tag === "passed-1" && first.options.data.url === "/week/2026-11-09");
  check("the app icon counts it", w.self.navigator.badge === 1);
  await w.fire("push", w.data({ title: "Sam passed you", tag: "passed-1", url: "/" }));
  check("a newer alert with the same tag replaces the older one", w.self.navigator.badge === 1);
  await w.fire("push", w.data({ title: "Week 1: Ann won", tag: "results-1", url: "/week/2026-11-09" }));
  check("a different alert adds to the count", w.self.navigator.badge === 2);

  for (const url of ["https://evil.example/", "//evil.example/x", "javascript:alert(1)", 42]) {
    await w.fire("push", w.data({ title: "x", url, tag: "u" }));
  }
  check("an alert only ever opens a page of this site",
    w.shown.slice(-4).every((n) => n.options.data.url === "/"));
  await w.fire("push", w.data("not json"));
  await w.fire("push", { data: null });
  check("a message it cannot read still shows, as TradeBattle",
    w.shown.slice(-2).every((n) => n.title === "TradeBattle" && n.options.body === ""));

  const navigated = [];
  const open = { url: "https://tb.example/history", focus() { return Promise.resolve(this); },
                 navigate: (url) => { navigated.push(url); return Promise.resolve(); } };
  w = workerEnv([{ url: "https://other.example/", focus: () => Promise.resolve() }, open]);
  await w.fire("push", w.data({ title: "Week 1 closes tonight", url: "/submit", tag: "closing-1" }));
  const alert = w.shown[0];
  let closed = false;
  await w.fire("notificationclick", { notification: { data: alert.options.data, close: () => { closed = true; alert.closed = true; } } });
  check("a tap closes the alert and takes the open app to its page",
    closed && navigated.join() === "https://tb.example/submit" && w.opened.length === 0);
  check("and the count on the icon goes down", w.self.navigator.badge === 0);

  w = workerEnv([]);
  await w.fire("notificationclick", { notification: { data: { url: "/week/2026-11-09" }, close: () => {} } });
  check("with the app closed, a tap opens it on the alert's page",
    w.opened.join() === "https://tb.example/week/2026-11-09");
  await w.fire("push", w.data({ title: "a", tag: "a" }));
  w.shown[0].closed = true;
  await w.fire("notificationclose", {});
  check("swiping an alert away recounts the icon", w.self.navigator.badge === 0);
}

// ---------------------------------------------------------------------------
// The Alerts page
// ---------------------------------------------------------------------------

const KEY = Buffer.concat([Buffer.from([4]), Buffer.alloc(64, 7)]).toString("base64url");

function element(attrs) {
  const listeners = {};
  return {
    attrs: Object.assign({}, attrs), hidden: "hidden" in (attrs || {}), disabled: false, textContent: "",
    getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    hasAttribute(name) { return name in this.attrs; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ preventDefault() {} })); },
  };
}

function pageEnv({ supported = true, iphone = false, permission = "default", answer = "granted",
                   existing = null, failFirst = false } = {}) {
  const state = element({ "data-push-state": "", "data-text-off": "off text", "data-text-on": "on text",
    "data-text-blocked": "blocked text", "data-text-ios": "ios text", "data-text-unsupported": "unsupported text",
    "data-text-failed": "failed text" });
  const on = element({ "data-push-on": "", hidden: "" });
  const off = element({ "data-push-off": "", hidden: "" });
  const hint = element({ "data-push-hint": "", hidden: "" });
  const box = element({ "data-push": "", "data-push-key": KEY });
  box.querySelector = (sel) => ({ "[data-push-state]": state, "[data-push-on]": on, "[data-push-off]": off,
                                  "[data-push-hint]": hint })[sel] || null;
  const posts = [];
  const log = [];
  let current = existing;
  let refusals = failFirst ? 1 : 0;
  function subscription(endpoint) {
    return { endpoint, toJSON: () => ({ endpoint, keys: { p256dh: "p", auth: "a" } }),
             unsubscribe() { log.push("unsubscribe " + endpoint); current = null; return Promise.resolve(true); } };
  }
  if (existing) current = subscription(existing);
  const reg = {
    pushManager: {
      getSubscription: () => Promise.resolve(current),
      subscribe(options) {
        log.push(["subscribe", options.userVisibleOnly, options.applicationServerKey.length,
                  options.applicationServerKey[0], options.applicationServerKey[1]].join(" "));
        if (refusals > 0) { refusals -= 1; return Promise.reject(new Error("InvalidStateError")); }
        current = subscription("https://fcm.googleapis.com/fcm/send/new");
        return Promise.resolve(current);
      },
    },
    getNotifications: () => Promise.resolve([]),
  };
  const listeners = {};
  const document = {
    documentElement: element({}), visibilityState: "visible",
    body: { hasAttribute: () => false, appendChild: () => {} },
    createElement: () => ({ setAttribute: () => {}, classList: { add: () => {}, remove: () => {} } }),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: (sel) => (sel === "[data-push]" ? box : null),
    querySelectorAll: () => [],
  };
  const window = {
    location: { search: "", pathname: "/alerts", hash: "", replace(url) { log.push("go " + url); } },
    addEventListener: () => {}, matchMedia: () => ({ matches: false }),
    setInterval: () => 0, setTimeout: () => 0, clearTimeout: () => {},
    localStorage: { getItem: () => null, setItem: () => {} },
  };
  if (supported) window.PushManager = function PushManager() {};
  if (supported) window.Notification = function Notification() {};
  const navigator = { userAgent: iphone ? "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X)" : "Mozilla/5.0 (Linux; Android 15)" };
  if (supported) {
    navigator.serviceWorker = { ready: Promise.resolve(reg), register: () => Promise.resolve(reg), controller: null };
  }
  const Notification = {
    permission,
    requestPermission: () => { log.push("asked"); Notification.permission = answer; return Promise.resolve(answer); },
  };
  const fetch = (url, options) => {
    posts.push({ url, body: JSON.parse(options.body), method: options.method, credentials: options.credentials });
    return Promise.resolve({ ok: true });
  };
  new Function("window", "document", "navigator", "Notification", "fetch", page)(window, document, navigator, Notification, fetch);
  listeners.DOMContentLoaded.forEach((fn) => fn());
  return { box, state, on, off, hint, posts, log };
}

async function pageChecks() {
  let p = pageEnv({ supported: false, iphone: true });
  await flush();
  check("Safari on iPhone is told alerts live in the Home Screen app", p.state.textContent === "ios text" && p.on.hidden);
  p = pageEnv({ supported: false });
  await flush();
  check("a browser without push says so", p.state.textContent === "unsupported text" && p.on.hidden);
  p = pageEnv({ permission: "denied" });
  await flush();
  check("blocked notifications say where to allow them", p.state.textContent === "blocked text" && p.on.hidden);

  p = pageEnv();
  await flush();
  check("alerts off: the one button and its hint show", p.state.textContent === "off text" && !p.on.hidden
    && p.off.hidden && !p.hint.hidden && p.log.length === 0);
  p.on.click();
  await flush(); await flush(); await flush();
  check("a tap asks for permission, then subscribes with the server's key",
    p.log[0] === "asked" && p.log[1] === "subscribe true 65 4 7");
  check("the subscription goes to the server, with the sign-in cookie",
    p.posts.length === 1 && p.posts[0].url === "/alerts/subscribe" && p.posts[0].method === "POST"
    && p.posts[0].credentials === "same-origin" && p.posts[0].body.endpoint === "https://fcm.googleapis.com/fcm/send/new");
  check("and the page says alerts are on", p.state.textContent === "on text" && p.on.hidden && !p.off.hidden);
  check("then shows itself again, so the device count and the test button follow",
    p.log[p.log.length - 1] === "go /alerts?note=on");

  p.off.click();
  await flush(); await flush(); await flush();
  check("turning off drops the subscription here and on the server",
    p.log.includes("unsubscribe https://fcm.googleapis.com/fcm/send/new")
    && p.posts[1].url === "/alerts/unsubscribe" && p.posts[1].body.endpoint === "https://fcm.googleapis.com/fcm/send/new"
    && p.state.textContent === "off text" && p.log[p.log.length - 1] === "go /alerts?note=off");

  p = pageEnv({ answer: "denied" });
  await flush();
  p.on.click();
  await flush(); await flush();
  check("refusing permission subscribes nothing", p.posts.length === 0 && p.state.textContent === "blocked text"
    && !p.log.some((l) => l.startsWith("go ")));

  p = pageEnv({ existing: "https://web.push.apple.com/old" });
  await flush(); await flush();
  check("alerts already on: the page says so and tells the server again",
    p.state.textContent === "on text" && p.posts.length === 1 && p.posts[0].body.endpoint === "https://web.push.apple.com/old"
    && !p.log.some((l) => l.startsWith("go ")));

  p = pageEnv({ failFirst: true });
  await flush();
  p.on.click();
  await flush(); await flush(); await flush(); await flush();
  check("a subscription made with another key is replaced", p.log.filter((l) => l.startsWith("subscribe")).length === 2
    && p.state.textContent === "on text");
}

workerChecks().then(pageChecks).catch((error) => { console.log("FAIL " + error.stack); process.exitCode = 1; });
