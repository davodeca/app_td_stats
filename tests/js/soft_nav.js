// Runs static/app.js against stub browser objects (no browser involved) and checks the page
// changes in place (app.js, section 14): a tap fetches the next page and swaps it into this
// one, a press starts the fetch early, recent pages come from memory, and anything unusual
// is left to the browser as an ordinary page load.
// tests/test_pages.py runs this with Node: node tests/js/soft_nav.js static/app.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const ORIGIN = "https://example.test";
const SHEET = "/static/app.css?v=1";

// A served page, written as JSON so the stub DOMParser can read it back.
function page(title, extra = {}) {
  return JSON.stringify(Object.assign({ title, sheet: SHEET, refresh: false, attrs: [], nodes: [title] }, extra));
}

function makeEnv({ motion = "system", scrollY = 0, routes = {} } = {}) {
  const listeners = {};
  const winListeners = {};
  const log = { fetches: [], pushed: [], replaced: [], assigned: [], replacedLoad: [], reloads: 0,
                transitions: 0, animations: 0, scrolls: [], idle: [] };
  const bodyAttrs = {};
  const body = {
    nodes: ["first page"],
    get attributes() { return Object.keys(bodyAttrs).map((name) => ({ name, value: bodyAttrs[name] })); },
    hasAttribute: (name) => name in bodyAttrs,
    setAttribute: (name, value) => { bodyAttrs[name] = value; },
    removeAttribute: (name) => { delete bodyAttrs[name]; },
    appendChild: () => {},
    replaceChildren(...nodes) { this.nodes = nodes; },
  };
  const main = { style: {}, setAttribute: () => {}, focus: () => {}, animate: () => { log.animations += 1; } };
  const tabLinks = ["/", "/submit", "/breakdown", "/history"].map((p) => ({ href: ORIGIN + p }));
  const document = {
    title: "This week",
    visibilityState: "visible",
    body,
    documentElement: { getAttribute: (name) => (name === "data-motion" ? motion : null) },
    createElement: () => ({ setAttribute: () => {}, classList: { add: () => {}, remove: () => {} } }),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: (sel) => (sel === 'link[rel="stylesheet"]' ? { getAttribute: () => SHEET } : sel === "main" ? main : null),
    querySelectorAll: (sel) => (sel.startsWith(".subnav a[href]") ? tabLinks.filter((l) => !l.href.endsWith(win.location.pathname) || win.location.pathname !== "/" || l.href !== ORIGIN + "/") : []),
    getElementById: () => null,
    startViewTransition: (update) => { log.transitions += 1; update(); return {}; },
  };
  function setLocation(path) {
    const url = new URL(path, ORIGIN);
    Object.assign(win.location, { href: url.href, pathname: url.pathname, search: url.search, hash: url.hash });
  }
  const win = {
    scrollY,
    location: {
      origin: ORIGIN, href: ORIGIN + "/", pathname: "/", search: "", hash: "",
      assign: (url) => log.assigned.push(new URL(url).pathname),
      replace: (url) => log.replacedLoad.push(new URL(url, ORIGIN).pathname),
      reload: () => { log.reloads += 1; },
    },
    history: {
      state: null,
      pushState(state, _t, url) { this.state = state; setLocation(url); log.pushed.push(url); },
      replaceState(state, _t, url) { this.state = state; if (url) { setLocation(url); log.replaced.push(url); } },
    },
    scrollTo: (a, b) => { log.scrolls.push(typeof a === "object" ? a : { top: b }); if (typeof a !== "object") win.scrollY = b; },
    addEventListener: (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); },
    removeEventListener: (type, fn) => { winListeners[type] = (winListeners[type] || []).filter((f) => f !== fn); },
    getComputedStyle: () => ({ position: "fixed" }),
    matchMedia: () => ({ matches: false }),
    setTimeout: () => 1, clearTimeout: () => {}, setInterval: () => 0,
    requestIdleCallback: (fn) => log.idle.push(fn),
    URL,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: (url) => {
      const path = new URL(url).pathname;
      log.fetches.push(path);
      const route = routes[path];
      if (!route) return Promise.reject(new TypeError("offline"));
      if (route.wait) return route.wait.then(() => respond(route, url));
      return Promise.resolve(respond(route, url));
    },
    DOMParser: function () {
      this.parseFromString = (html) => {
        const spec = JSON.parse(html);
        return {
          title: spec.title,
          body: { attributes: spec.attrs, childNodes: spec.nodes },
          querySelector: (sel) => (sel === 'link[rel="stylesheet"]' ? { getAttribute: () => spec.sheet }
            : sel === 'meta[http-equiv="refresh"]' ? (spec.refresh ? {} : null) : null),
        };
      };
    },
  };
  function respond(route, url) {
    return {
      ok: (route.status || 200) < 400, redirected: !!route.to,
      url: route.to ? ORIGIN + route.to : url,
      headers: { get: () => route.type || "text/html; charset=utf-8" },
      text: () => Promise.resolve(route.html),
    };
  }
  new Function("window", "document", "navigator", "URL", src)(win, document, {}, URL);
  listeners.DOMContentLoaded.forEach((fn) => fn());
  function event(href, attrs = {}) {
    const link = { href: new URL(href, ORIGIN).href, target: attrs.target || "", hasAttribute: (n) => n in attrs };
    return {
      button: 0, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; },
      target: { closest: (sel) => (sel === "a[href]" ? link : null) },
    };
  }
  return {
    log, body, document, win,
    press: (href, attrs) => (listeners.pointerdown || []).forEach((fn) => fn(event(href, attrs))),
    tap: (href, attrs) => { const e = event(href, attrs); (listeners.click || []).forEach((fn) => fn(e)); return e; },
    back: (state) => (winListeners.popstate || []).forEach((fn) => fn({ state })),
  };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
function check(name, cond, detail) {
  console.log((cond ? "ok   " : "FAIL ") + name + (cond ? "" : " " + JSON.stringify(detail)));
  if (!cond) process.exitCode = 1;
}

const ROUTES = {
  "/": { html: page("This week", { attrs: [{ name: "data-live", value: "" }] }) },
  "/history": { html: page("History", { attrs: [{ name: "data-live", value: "" }] }) },
  "/breakdown": { html: page("Breakdown") },
  "/settings": { html: page("Settings") },
  "/submit/7/confirm": { html: page("Reading", { refresh: true }) },
  "/keys": { html: page("Keys", { sheet: "/static/app.css?v=2" }) },
  "/feedback": { html: "x", type: "application/json" },
  "/expired": { html: page("Sign in"), to: "/login?next=/expired" },
};

(async () => {
  let e = makeEnv({ routes: ROUTES });
  const tapped = e.tap("/history");
  await settle();
  check("a tap on a tab is handled in place", tapped.defaultPrevented && e.log.assigned.length === 0);
  check("the next page is fetched and swapped in", e.log.fetches.join() === "/history" && e.body.nodes.join() === "History");
  check("title, address and body attributes follow the new page",
    e.document.title === "History" && e.log.pushed.join() === "/history" && e.body.hasAttribute("data-live"));
  check("faded in, at the top of the new page, with no view transition (they crash WebKit)",
    e.log.animations === 1 && e.log.transitions === 0 && e.log.scrolls.some((s) => s.top === 0));

  e = makeEnv({ routes: ROUTES });
  e.press("/breakdown");
  check("the press starts the fetch before the finger lifts", e.log.fetches.join() === "/breakdown");
  e.tap("/breakdown");
  await settle();
  check("the tap uses the fetch the press started", e.log.fetches.length === 1 && e.body.nodes.join() === "Breakdown");
  e.tap("/settings");
  await settle();
  e.tap("/breakdown");
  await settle();
  check("a page fetched in the last 30 seconds comes from memory",
    e.log.fetches.join() === "/breakdown,/settings" && e.body.nodes.join() === "Breakdown");

  for (const [path, why] of [["/submit/7/confirm", "a page that reloads itself"], ["/keys", "a new version of the app"],
                             ["/feedback", "an answer that is not a page"], ["/offline", "no connection"]]) {
    e = makeEnv({ routes: ROUTES });
    e.tap(path);
    await settle();
    check(why + ": an ordinary page load", e.log.assigned.join() === path && e.log.pushed.length === 0 && e.body.nodes.join() === "first page");
  }

  e = makeEnv({ routes: ROUTES });
  const kept = [e.tap("/capture/3"), e.tap("/admin/backup", { download: "" }), e.tap("/history", { target: "_blank" }),
                e.tap("https://elsewhere.test/page"), e.tap("/#review")];
  await settle();
  check("captures, downloads, new tabs, other sites and #places are left to the browser",
    kept.every((ev) => !ev.defaultPrevented) && e.log.fetches.length === 0);

  e = makeEnv({ routes: ROUTES, motion: "reduced" });
  e.tap("/history");
  await settle();
  check("less motion: swapped without moving", e.log.animations === 0 && e.body.nodes.join() === "History");

  e = makeEnv({ routes: ROUTES, scrollY: 900 });
  e.tap("/");
  await settle();
  check("the tab you are on, scrolled down: back to the top, nothing fetched",
    e.log.fetches.length === 0 && e.log.scrolls.some((s) => s.top === 0 && s.behavior === "smooth"));
  e.win.scrollY = 0;
  e.tap("/");
  await settle();
  check("the tab you are on, at the top: fresh figures in place", e.log.fetches.join() === "/" && e.log.pushed.length === 0);

  e = makeEnv({ routes: ROUTES });
  e.tap("/history");
  await settle();
  e.win.history.replaceState({ tb: 1 }, "", "/");
  e.back({ tb: 1, tbScroll: 640 });
  await settle();
  check("back: the earlier page in place, at the place it was left",
    e.body.nodes.join() === "This week" && e.log.pushed.length === 1 && e.log.scrolls.some((s) => s.top === 640));

  e = makeEnv({ routes: ROUTES });
  e.tap("/expired");
  await settle();
  check("signed out meanwhile: the sign-in page, at its own address",
    e.body.nodes.join() === "Sign in" && e.log.pushed.join() === "/login?next=/expired");

  let release;
  const slow = Object.assign({}, ROUTES, { "/history": { html: page("History"), wait: new Promise((r) => { release = r; }) } });
  e = makeEnv({ routes: slow });
  e.tap("/history");
  e.tap("/breakdown");
  await settle();
  release();
  await settle();
  check("two quick taps: the last one wins", e.body.nodes.join() === "Breakdown" && e.log.pushed.join() === "/breakdown");

  e = makeEnv({ routes: ROUTES });
  check("an idle page fetches the other tabs ahead", e.log.idle.length === 1);
  e.log.idle[0]();
  await settle();
  check("only the tabs you are not on", e.log.fetches.sort().join() === "/breakdown,/history,/submit");
})();
