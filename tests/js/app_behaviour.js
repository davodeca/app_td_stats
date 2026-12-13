// Runs static/app.js against stub browser objects (no browser involved) and
// checks when a scoreboard page reloads itself. tests/test_pages.py runs this
// with Node when Node is installed: node tests/js/app_behaviour.js static/app.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");

function makeEnv(live, search, clock) {
  const listeners = {};
  const winListeners = {};
  let now = 1_000_000;
  const calls = [];
  const document = {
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
  const navigator = {};
  const RealDate = Date;
  const FakeDate = function () { return new RealDate(now); };
  FakeDate.now = () => now;
  FakeDate.parse = RealDate.parse;
  new Function("window", "document", "navigator", "Date", src)(window, document, navigator, FakeDate);
  listeners.DOMContentLoaded.forEach((fn) => fn());
  return {
    calls,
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

// The week clock in the top bar: the finer unit sits in its own span, which a narrow phone
// hides, so it reads "6h left" there. Same format as present.countdown().
function clockAt(minutesLeft) {
  const fine = { textContent: "" };
  const left = { hidden: false };
  let lead = "", hasFine = false;
  const clock = {
    getAttribute: () => new Date(1_000_000 + minutesLeft * 60_000 + 30_000).toISOString(),
    querySelector: (sel) => (sel === ".tb-count-fine" ? fine : null),
    set textContent(v) { lead = v; hasFine = false; },
    appendChild: (child) => { hasFine = child === fine; },
    parentNode: { querySelector: (sel) => (sel === ".tb-left" ? left : null) },
  };
  makeEnv(false, "", clock);
  return { lead, fine: hasFine ? fine.textContent : null, leftHidden: left.hidden };
}
let c = clockAt(6 * 60 + 1);
check("clock: 6h, with 01m in the span a phone hides", c.lead === "6h" && c.fine === " 01m" && !c.leftHidden);
c = clockAt(2 * 1440 + 14 * 60);
check("clock: 2d, with 14h in the span", c.lead === "2d" && c.fine === " 14h");
c = clockAt(7);
check("clock: the last hour shows minutes alone", c.lead === "07m" && c.fine === "");
c = clockAt(-2);
check("clock: closed hides the word left", c.lead === "closed" && c.fine === "" && c.leftHidden);
