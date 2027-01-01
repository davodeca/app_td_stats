// Runs static/film.js against stub page objects (no browser involved) and checks how a film ends
// (static/film.js, leave): without a question it gives way to the app by itself, with one it waits,
// a video stops where its last part was cut, and the phone's own bar gets its colour back.
// tests/test_films.py runs this with Node: node tests/js/film_ending.js static/film.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
let failed = 0;
function check(name, ok, detail) { if (!ok) { failed += 1; console.log("BAD " + name + " " + JSON.stringify(detail)); } }

function makeNode(extra = {}) {
  const on = {}, classes = new Set(), attrs = {};
  return Object.assign({
    hidden: false, style: {}, value: "0", textContent: "", tagName: "DIV", children: [], on, classes, attrs, animations: [],
    addEventListener(type, fn) { (on[type] = on[type] || []).push(fn); },
    fire(type, event = {}) { (on[type] || []).slice().forEach((fn) => fn.call(this, Object.assign({ target: this, preventDefault() {} }, event))); },
    classList: { add: (...n) => n.forEach((c) => classes.add(c)), remove: (...n) => n.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c), toggle: (c, want) => { if (want) classes.add(c); else classes.delete(c); } },
    getAttribute: (k) => (k in attrs ? attrs[k] : null), setAttribute: (k, v) => { attrs[k] = String(v); },
    removeAttribute: (k) => { delete attrs[k]; }, hasAttribute: (k) => k in attrs,
    appendChild(child) { this.children.push(child); return child; }, querySelector: () => null, querySelectorAll: () => [], focus() {},
    animate(frames, how) { const a = { frames, how, cancelled: false, cancel() { a.cancelled = true; }, pause() {} }; this.animations.push(a); return a; },
  }, extra);
}

function setUp({ ends = null, asks = false, due = true, video = "/films/1/video", motion = "system" } = {}) {
  const env = { sent: [], timers: [], frames: [], video: null, clock: 0 };
  const parts = {};
  for (const name of ["screen", "bar", "run", "time", "start", "poster", "skip", "play", "play-icon", "sound", "poster-art"]) parts[name] = makeNode();
  const leaveButton = makeNode(), choice = makeNode();
  if (asks) parts.end = makeNode({ hidden: true, querySelector: () => choice });
  const metas = ["#F2F2F7", "#0B0B0D"].map((c) => { const m = makeNode(); m.attrs.content = c; return m; });
  const main = makeNode();
  const root = makeNode({
    open: false, isConnected: true, closed: 0,
    showModal() { this.open = true; }, close() { this.open = false; this.closed += 1; },
    querySelector(sel) { const m = /^\[data-([a-z-]+)\]$/.exec(sel); return (m && parts[m[1]]) || null; },
    querySelectorAll(sel) { return sel === "[data-leave], [data-skip]" ? [leaveButton, parts.skip] : []; },
  });
  root.attrs["data-film"] = JSON.stringify({ id: 1, scenes: [], video, ends, skip: true, seen: "/films/1/seen", art: "/art.svg" });
  if (due) root.attrs["data-due"] = "";
  const document = {
    hidden: false, documentElement: makeNode(), activeElement: null, addEventListener() {}, dispatchEvent() {},
    querySelector: (sel) => (sel === "main" ? main : null), querySelectorAll: (sel) => (sel === 'meta[name="theme-color"]' ? metas : []),
    createTextNode: (text) => ({ text }), createElementNS: () => makeNode(),
    createElement: (tag) => { const n = makeNode({ tagName: tag.toUpperCase() }); if (tag === "video") { Object.assign(n, { currentTime: 0, duration: 125.3, volume: 1, paused: true, play() { this.paused = false; return Promise.resolve(); }, pause() { this.paused = true; } }); env.video = n; } return n; },
  };
  document.documentElement.attrs["data-motion"] = motion;
  const window = { addEventListener() {}, matchMedia: () => ({ matches: false }) };
  new Function("window", "document", "fetch", "localStorage", "performance", "requestAnimationFrame", "cancelAnimationFrame", "setTimeout", "clearTimeout", "CustomEvent", src)(
    window, document, (to, how) => { if (how && how.method === "POST") env.sent.push(String(how.body)); return new Promise(() => {}); },
    { getItem: () => null, setItem() {} }, { now: () => env.clock }, (fn) => env.frames.push(fn), () => { env.frames = []; },
    (fn, ms) => env.timers.push([ms, fn]), () => {}, function () {});
  const film = window.tbFilm(root);
  return Object.assign(env, { film, root, parts, metas, main, leaveButton,
    bar: () => metas.map((m) => m.attrs.content).join(),
    at(t) { env.video.currentTime = t; const now = env.frames; env.frames = []; now.forEach((fn) => fn()); } });
}

{ // The film reaches its end: nothing to press, the app is there.
  const e = setUp(); e.film.open(false);
  check("the bar takes the film's colour", e.bar() === "#0c0b0c,#0c0b0c", e.bar());
  e.parts.start.fire("click"); e.at(60);
  check("the place in the film is shown", e.parts.time.textContent === "1:00 / 2:05" && e.parts.run.value === "479", [e.parts.time.textContent, e.parts.run.value]);
  check("skip stays while there is something to skip", !e.root.classes.has("is-ending"), 0);
  e.at(124); check("skip goes near the end", e.root.classes.has("is-ending"), 0);
  e.video.fire("ended");
  const fade = e.root.animations[0];
  check("it leaves by itself", e.root.open && e.root.classes.has("is-leaving") && fade && fade.how.delay + fade.how.duration === 1000, fade);
  check("the picture is dark before the page shows", e.parts.screen.animations[0].how.duration <= fade.how.delay + 150, 0);
  check("the page settles", e.main.animations.length === 1, e.main.animations.length);
  fade.onfinish();
  check("closed once, tidy", e.root.closed === 1 && !e.root.open && fade.cancelled && e.root.classes.size === 0, [...e.root.classes]);
  e.timers.forEach((t) => t[1]()); e.root.fire("pointerdown");
  check("and only once", e.root.closed === 1, e.root.closed);
  check("the bar is the page's again", e.bar() === "#F2F2F7,#0B0B0D", e.bar());
  check("seen to the end", e.sent.join("|") === "do=started&at=0|do=completed&at=100", e.sent);
  e.film.open(true); check("it can be played again", e.root.open && e.bar() === "#000000,#000000" && !e.parts.screen.animations.some((a) => !a.cancelled), e.bar());
}
{ // The last part was cut: the player stops there and takes the sound down before it.
  const e = setUp({ ends: 111.2 }); e.film.open(false); e.parts.start.fire("click");
  e.at(100); check("full sound before", e.video.volume === 1 && e.parts.time.textContent === "1:40 / 1:51", [e.video.volume, e.parts.time.textContent]);
  e.at(110.65); check("the sound goes down", Math.abs(e.video.volume - 0.5) < 0.01, e.video.volume);
  e.at(111.21); check("it stops there", e.video.paused && e.root.classes.has("is-leaving") && e.sent.length === 2, e.sent);
  e.video.fire("ended"); check("one end", e.sent.length === 2, e.sent);
}
{ // A film that leads somewhere asks first.
  const e = setUp({ asks: true }); e.film.open(false); e.parts.start.fire("click"); e.at(125); e.video.fire("ended");
  check("it waits with its question", e.root.open && !e.root.classes.has("is-leaving") && !e.parts.end.hidden, 0);
  e.leaveButton.fire("click"); check("and leaves when told", e.root.classes.has("is-leaving") && e.sent.length === 2, e.sent);
}
{ // Skip, a touch on the way out, and less motion.
  const e = setUp({ motion: "reduced" }); e.film.open(false); e.parts.start.fire("click"); e.at(30); e.parts.skip.fire("click");
  const fade = e.root.animations[0]; check("skip is quick", fade.how.delay + fade.how.duration <= 341, fade.how);
  check("nothing moves with less motion", e.main.animations.length === 0, 0);
  e.root.fire("pointerdown"); check("a touch ends it at once", e.root.closed === 1, 0);
  check("skipped is told", e.sent[1] === "do=skipped&at=24", e.sent);
}
console.log(failed ? failed + " failed" : "ok");
process.exit(failed ? 1 : 0);
