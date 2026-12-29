// Runs static/app.js against stub browser objects (no browser involved) and checks when a
// big return figure counts: from 0 the first time this device shows it, not at all when it
// has not changed, from the old value when it has, and never when less motion is asked for.
// tests/test_pages.py runs this with Node: node tests/js/countup.js static/app.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");

function visit(store, value, text, reduceMotion) {
  const frames = [];
  const figure = {
    attrs: { "data-countup": String(value), "data-countup-key": "2026-12-07:1" },
    getAttribute(name) { return this.attrs[name]; },
    textContent: text,
  };
  const listeners = {};
  const document = {
    visibilityState: "visible",
    body: { hasAttribute: () => false, appendChild: () => {} },
    createElement: () => ({ setAttribute: () => {}, classList: { add: () => {}, remove: () => {} } }),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: () => null,
    querySelectorAll: (selector) => (selector.includes("data-countup") ? [figure] : []),
  };
  const window = {
    location: { search: "", pathname: "/", hash: "" },
    addEventListener: () => {},
    matchMedia: (query) => ({ matches: reduceMotion && query.includes("motion") }),
    setInterval: () => 0, setTimeout: () => 0, clearTimeout: () => {},
    requestAnimationFrame: (fn) => frames.push(fn),
    localStorage: {
      getItem: (key) => (key in store ? store[key] : null),
      setItem: (key, val) => { store[key] = String(val); },
    },
  };
  new Function("window", "document", "navigator", src)(window, document, {});
  listeners.DOMContentLoaded.forEach((fn) => fn());
  const shown = [];
  let t = 0;
  while (frames.length) {
    frames.shift()(t);
    t += 100;
    shown.push(figure.textContent);
  }
  return { first: shown[0], last: figure.textContent, frames: shown.length };
}

function check(name, ok, detail) {
  console.log((ok ? "ok " : "FAIL ") + name + (ok ? "" : " " + JSON.stringify(detail)));
}

const store = {};
let seen = visit(store, 4.12, "+4.12%", false);
check("first sight counts up from 0", seen.first === "0.00%" && seen.last === "+4.12%" && seen.frames > 1, seen);
seen = visit(store, 4.12, "+4.12%", false);
check("an unchanged figure stands still", seen.frames === 0 && seen.last === "+4.12%", seen);
seen = visit(store, -1.5, "−1.50%", false);
check("a changed figure counts from the old value", seen.first === "+4.12%" && seen.last === "−1.50%", seen);
seen = visit(store, 9, "+9.00%", true);
check("less motion: no count, but the new value is remembered",
  seen.frames === 0 && JSON.parse(store["tb-seen-returns"])["2026-12-07:1"] === 9, seen);
const crowded = {};
for (let i = 0; i < 80; i++) crowded["2026-01-01:" + i] = i;
const full = { "tb-seen-returns": JSON.stringify(crowded) };
visit(full, 1, "+1.00%", false);
const kept = JSON.parse(full["tb-seen-returns"]);
check("the memory stays small and keeps the figure on screen",
  Object.keys(kept).length === 60 && kept["2026-12-07:1"] === 1, Object.keys(kept).length);
