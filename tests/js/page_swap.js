// Runs static/app.js against stub browser objects (no browser involved) and checks the
// page swap and the answer to a tap: less motion skips the transition, a scrolled page
// drops the names that would fly across the screen, and a tap on a link starts the bar.
// tests/test_pages.py runs this with Node: node tests/js/page_swap.js static/app.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");

function element(name) {
  return { name, style: {}, setAttribute: () => {}, classList: { add: () => {}, remove: () => {} } };
}

function makeEnv({ motion = "system", scrollY = 0, tabBar = "static" } = {}) {
  const listeners = {};
  const winListeners = {};
  const timers = [];
  const main = element("main");
  const ink = element("ink");
  const tabs = Object.assign(element("tabs"), { position: tabBar, querySelector: () => ink });
  const document = {
    visibilityState: "visible",
    documentElement: { getAttribute: (attr) => (attr === "data-motion" ? motion : null) },
    body: { hasAttribute: () => false, appendChild: () => {} },
    createElement: () => element("bar"),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: (selector) => (selector === "main" ? main : selector === ".subnav" ? tabs : null),
    querySelectorAll: () => [],
  };
  const window = {
    scrollY,
    location: { search: "", pathname: "/", hash: "", origin: "https://example.test", href: "https://example.test/" },
    addEventListener: (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); },
    getComputedStyle: (el) => ({ position: el.position || "static" }),
    matchMedia: () => ({ matches: false }),
    setInterval: () => 0, clearTimeout: () => {},
    setTimeout: (fn, ms) => { timers.push(ms); return timers.length; },
    localStorage: { getItem: () => null, setItem: () => {} },
  };
  new Function("window", "document", "navigator", "URL", src)(window, document, {}, URL);
  listeners.DOMContentLoaded.forEach((fn) => fn());
  return {
    main, tabs, ink, timers,
    swap: () => {
      const transition = { skipped: false, skipTransition() { this.skipped = true; } };
      (winListeners.pageswap || []).forEach((fn) => fn({ viewTransition: transition }));
      return transition;
    },
    tap: (href, extra = {}) => (listeners.click || []).forEach((fn) => fn(Object.assign({
      button: 0, defaultPrevented: false,
      target: { closest: (selector) => (selector === "a[href]" ? { href, target: "", hasAttribute: () => false } : null) },
    }, extra))),
  };
}

function check(name, cond) { console.log((cond ? "ok   " : "FAIL ") + name); if (!cond) process.exitCode = 1; }

let e = makeEnv({ motion: "reduced", scrollY: 500 });
check("less motion: the swap is skipped", e.swap().skipped === true);

e = makeEnv({ scrollY: 0 });
e.swap();
check("at the top: every name stays", !("viewTransitionName" in e.main.style) && !("viewTransitionName" in e.tabs.style));

e = makeEnv({ scrollY: 600 });
e.swap();
check("scrolled on a computer: page, tabs and pill fade instead of flying",
  e.main.style.viewTransitionName === "none" && e.tabs.style.viewTransitionName === "none" && e.ink.style.viewTransitionName === "none");

e = makeEnv({ scrollY: 600, tabBar: "fixed" });
e.swap();
check("scrolled on a phone: the fixed tab bar keeps its sliding pill",
  e.main.style.viewTransitionName === "none" && !("viewTransitionName" in e.tabs.style) && !("viewTransitionName" in e.ink.style));

e = makeEnv();
e.tap("https://example.test/history");
check("a tap on another page starts the bar after 120ms", e.timers.includes(120));

e = makeEnv();
e.tap("https://elsewhere.test/");
e.tap("https://example.test/#top");
e.tap("https://example.test/history", { metaKey: true });
check("other sites, the same page and new-tab clicks start nothing", !e.timers.includes(120));
