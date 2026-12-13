// Runs static/app.js against stub browser objects (no browser involved) and
// checks when a scoreboard page reloads itself. tests/test_pages.py runs this
// with Node when Node is installed: node tests/js/app_behaviour.js static/app.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");

function makeEnv(live, search, clock, related) {
  const listeners = {};
  const winListeners = {};
  let now = 1_000_000;
  const calls = [];
  const root = { attrs: {}, getAttribute: () => null, setAttribute(k, v) { this.attrs[k] = v; } };
  const document = {
    documentElement: root,
    visibilityState: "visible",
    body: { hasAttribute: (name) => live && name === "data-live", appendChild: () => {} },
    createElement: () => ({ setAttribute: () => {}, classList: { add: () => {}, remove: () => {} } }),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: (sel) => (clock && sel === "[data-close]" ? clock : null),
    querySelectorAll: () => [],
  };
  const window = {
    location: {
      search, pathname: "/week/2026-11-16", hash: "#review",
      reload: () => calls.push("reload"),
      replace: (url) => calls.push("replace " + url),
    },
    addEventListener: (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); },
    matchMedia: () => ({ matches: true }),
    setInterval: () => 0, setTimeout: () => 0, clearTimeout: () => {},
    localStorage: { getItem: () => null, setItem: () => {} },
  };
  const navigator = related ? { getInstalledRelatedApps: () => Promise.resolve(related) } : {};
  const RealDate = Date;
  const FakeDate = function () { return new RealDate(now); };
  FakeDate.now = () => now;
  FakeDate.parse = RealDate.parse;
  new Function("window", "document", "navigator", "Date", src)(window, document, navigator, FakeDate);
  listeners.DOMContentLoaded.forEach((fn) => fn());
  return {
    calls,
    root,
    advance: (ms) => { now += ms; },
    hide: () => { document.visibilityState = "hidden"; listeners.visibilitychange.forEach((fn) => fn()); },
    show: () => { document.visibilityState = "visible"; listeners.visibilitychange.forEach((fn) => fn()); },
    submit: () => (listeners.submit || []).forEach((fn) => fn({ target: { querySelector: () => null } })),
    pageshow: (persisted) => (winListeners.pageshow || []).forEach((fn) => fn({ persisted })),
    hasVisibility: () => !!listeners.visibilitychange,
  };
}

function check(name, cond) { console.log((cond ? "ok   " : "FAIL ") + name); if (!cond) process.exitCode = 1; }

let e = makeEnv(true, "");
e.hide(); e.advance(30_000); e.show();
check("back within a minute: no reload", e.calls.length === 0);
e.hide(); e.advance(61_000); e.show();
check("back after a minute: reload", e.calls.join() === "reload");

e = makeEnv(true, "?review_error=1");
e.hide(); e.advance(120_000); e.show();
check("one-off query dropped on reload", e.calls.join() === "replace /week/2026-11-16#review");

e = makeEnv(true, "");
e.submit(); e.hide(); e.advance(120_000); e.show();
check("form in flight: no reload", e.calls.length === 0);
e.pageshow(true);
check("restored from back-forward cache after a while: reload", e.calls.join() === "reload");

e = makeEnv(true, "");
e.advance(10_000); e.pageshow(true);
check("restored quickly: no reload", e.calls.length === 0);

e = makeEnv(false, "");
check("form pages never listen", !e.hasVisibility() || (e.hide(), e.advance(120_000), e.show(), e.calls.length === 0));

// The week clock in the top bar: "5h 33m left" at every width, the site's own format, and
// "closed" (without "left") once the week is over.
function clockAt(minutesLeft) {
  const left = { hidden: false };
  const clock = {
    text: "",
    getAttribute: () => new Date(1_000_000 + minutesLeft * 60_000 + 30_000).toISOString(),
    set textContent(v) { this.text = v; },
    parentNode: { querySelector: (sel) => (sel === ".tb-left" ? left : null) },
  };
  makeEnv(false, "", clock);
  return { text: clock.text, leftHidden: left.hidden };
}
let c = clockAt(5 * 60 + 33);
check("clock: 5h 33m", c.text === "5h 33m" && !c.leftHidden);
c = clockAt(2 * 1440 + 14 * 60);
check("clock: 2d 14h", c.text === "2d 14h");
c = clockAt(7);
check("clock: the last hour shows minutes alone", c.text === "07m");
c = clockAt(-2);
check("clock: closed hides the word left", c.text === "closed" && c.leftHidden);

// Chrome on Android says whether the TradeBattle app is installed; if it is, the site offers
// no install of its own (two TradeBattles on one phone confused the user, 2026-12-13).
const withApp = makeEnv(false, "", null, [{ platform: "play", id: "com.tradebattle.app" }]);
const withoutApp = makeEnv(false, "", null, []);
setTimeout(() => {
  check("the app on the phone: the site offers no install", withApp.root.attrs["data-app"] === "installed");
  check("no app on the phone: the install offers stay", withoutApp.root.attrs["data-app"] === undefined);
}, 0);
