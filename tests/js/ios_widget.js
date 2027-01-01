// Runs app/ios_widget.js against stand-ins for the Scriptable API it uses, as documented at
// scriptable.app/docs/reference (ListWidget, WidgetStack, WidgetText, WidgetDate, Request,
// FileManager, Color, Font, Size, config, Script). Prints "ok <check>" per check; exits 1 on a failure.
// Usage: node tests/js/ios_widget.js app/ios_widget.js
"use strict";
const fs = require("fs");
const vm = require("vm");

const SITE = "https://example.test/";
const KEY = "tbw_" + "k".repeat(43);
const SOURCE = fs.readFileSync(process.argv[2], "utf8")
  .replace('"__TB_SITE__"', JSON.stringify(SITE))
  .replace('"__TB_KEY__"', JSON.stringify(KEY));

let failures = 0;
function check(name, condition) {
  if (condition) console.log("ok " + name);
  else { failures += 1; console.log("FAIL " + name); }
}

function container(kind) {
  return {
    kind: kind, children: [], padding: null, layout: "horizontal",
    addText(value) { const t = { kind: "text", text: value }; this.children.push(t); return t; },
    addStack() { const s = container("stack"); this.children.push(s); return s; },
    addSpacer(length) { const s = { kind: "spacer", length: length }; this.children.push(s); return s; },
    addDate(date) {
      const d = { kind: "date", date: date, style: "date", applyTimerStyle() { this.style = "timer"; } };
      this.children.push(d); return d;
    },
    setPadding(top, leading, bottom, trailing) { this.padding = [top, leading, bottom, trailing]; },
    layoutHorizontally() { this.layout = "horizontal"; },
    layoutVertically() { this.layout = "vertical"; },
    centerAlignContent() { this.align = "center"; },
  };
}

function flat(node, out) {
  out = out || [];
  for (const child of node.children || []) {
    if (child.kind === "text") out.push(child);
    if (child.kind === "date") out.push(Object.assign({ text: child.style === "timer" ? "[timer]" : "[date]" }, child));
    if (child.kind === "stack") flat(child, out);
  }
  return out;
}

async function run(scenario) {
  const seen = { request: null, widget: null, presented: false, completed: false };
  const files = scenario.files || {};
  class Color {
    constructor(hex) { this.hex = hex; }
    static dynamic(light, dark) { return { light: light.hex, dark: dark.hex }; }
    static clear() { return { clear: true }; }
  }
  const Font = new Proxy({}, { get: (_, name) => (size) => ({ font: name, size: size }) });
  class Request {
    constructor(url) { this.url = url; this.headers = {}; seen.request = this; }
    async loadString() {
      if (scenario.throws) throw new Error("The Internet connection appears to be offline.");
      this.response = { statusCode: scenario.status };
      return scenario.body;
    }
  }
  const context = {
    console: console,
    Color: Color, Font: Font,
    Size: class { constructor(width, height) { this.width = width; this.height = height; } },
    ListWidget: function () {
      const widget = container("widget");
      widget.presentMedium = async () => { seen.presented = true; };
      seen.widget = widget;
      return widget;
    },
    Request: Request,
    FileManager: {
      local: () => ({
        cacheDirectory: () => "/cache",
        joinPath: (a, b) => a + "/" + b,
        fileExists: (path) => path in files,
        readString: (path) => (path in files ? files[path] : null),
        writeString: (path, content) => { files[path] = content; },
      }),
    },
    config: { runsInWidget: !scenario.inApp, widgetFamily: scenario.inApp ? null : (scenario.family || "small") },
    Script: { setWidget: (w) => { seen.set = w; }, complete: () => { seen.completed = true; } },
    Date: Date, Math: Math, JSON: JSON, String: String, Object: Object, Error: Error,
  };
  if ("parameter" in scenario) context.args = { widgetParameter: scenario.parameter };
  await vm.runInNewContext("(async () => {\n" + SOURCE + "\n})()", context);
  seen.files = files;
  seen.texts = flat(seen.widget).map((t) => t.text);
  seen.items = flat(seen.widget);
  return seen;
}

function payload(minutesLeft, extra) {
  return Object.assign({
    version: 1, season: "Season 1",
    week: { number: 10, start: "2026-12-07", end: "2026-12-13", closed: minutesLeft <= 0,
            closes_at: new Date(Date.now() + minutesLeft * 60000).toISOString(), left: "ignored" },
    players: [
      { name: "David", color: "p1", hex: "#E6BB76", state: "confirmed", return_pct: 3.2, return_text: "+3.20%",
        sign: "pos", leading: true, weeks_won: 4, you: true },
      { name: "Sam", color: "p2", hex: "#81C5E8", state: "confirmed", return_pct: -1.05, return_text: "−1.05%",
        sign: "neg", leading: false, weeks_won: 1, you: false },
    ],
    status: "David leads by 4.25 percentage points",
    updated_at: "2026-12-13T16:05:00+00:00",
  }, extra || {});
}

(async () => {
  // 1. A small widget, under a day left: a live timer, both players in their colours
  const live = await run({ status: 200, body: JSON.stringify(payload(5 * 60 + 33)) });
  check("reads widget.json with the key in a Bearer header",
    live.request.url === SITE + "widget.json" && live.request.headers.Authorization === "Bearer " + KEY);
  check("the key is in no address", live.request.url.indexOf(KEY) === -1);
  check("small: week, closing time and both players",
    ["Week 10", "Closes in ", "[timer]", "David", "+3.20%", "Sam", "−1.05%"].every((t) => live.texts.includes(t)));
  const timer = live.items.find((t) => t.text === "[timer]");
  check("under a day the time left counts down live to Sunday's close",
    timer && Math.abs(timer.date.getTime() - (Date.now() + (5 * 60 + 33) * 60000)) < 5000);
  const david = live.items.find((t) => t.text === "David");
  check("a player's name is in their colour, light and dark",
    david.textColor.light === "#8A5D14" && david.textColor.dark === "#E6BB76" && david.font.font === "semiboldSystemFont");
  const gain = live.items.find((t) => t.text === "+3.20%");
  const loss = live.items.find((t) => t.text === "−1.05%");
  check("gains green and losses red, in figures that line up",
    gain.textColor.dark === "#30D158" && loss.textColor.dark === "#FF6961" && gain.font.font === "semiboldMonospacedSystemFont");
  check("small leaves out the season and the status line",
    !live.texts.includes("Season 1") && !live.texts.some((t) => t.indexOf("leads by") !== -1));
  check("the last good answer is kept for when there is no signal", "/cache/tradebattle-widget.json" in live.files);
  check("asks again within a quarter of an hour, and a tap opens the site",
    live.widget.refreshAfterDate - Date.now() <= 15 * 60000 + 1000 && live.widget.url === SITE);
  check("in a widget it sets the widget and completes", live.set === live.widget && live.completed && !live.presented);

  // 2. A medium widget, days left: "2d 14h", the season and the status line
  const days = await run({ family: "medium", status: 200, body: JSON.stringify(payload(2 * 1440 + 14 * 60 + 20)) });
  check("over a day the time left reads 2d 14h", days.texts.includes("2d 14h") && !days.texts.includes("[timer]"));
  check("medium shows the season and who leads",
    days.texts.includes("Season 1") && days.texts.includes("David leads by 4.25 percentage points"));

  // 3. A closed week, and a refresh that waits for the close
  const closed = await run({ status: 200, body: JSON.stringify(payload(-5)) });
  check("a closed week says Closed", closed.texts.includes("Closed") && !closed.texts.includes("Closes in "));
  const soon = await run({ status: 200, body: JSON.stringify(payload(4)) });
  check("a week about to close is read again just after the close",
    soon.widget.refreshAfterDate - Date.now() <= 5 * 60000 + 1000);

  // 4. Large: weeks won, and more than three players
  const many = payload(300);
  many.players.push({ name: "Cleo", color: "p3", return_pct: null, return_text: "No return yet", sign: "none",
                      leading: false, weeks_won: 0 });
  many.players.push({ name: "Dan", color: "p4", return_pct: null, return_text: "No return yet", sign: "none",
                      leading: false, weeks_won: 0 });
  const large = await run({ family: "large", status: 200, body: JSON.stringify(many) });
  check("large shows every player and their weeks won",
    ["Cleo", "Dan", "4 weeks won", "1 week won", "0 weeks won"].every((t) => large.texts.includes(t)));
  const small4 = await run({ family: "small", status: 200, body: JSON.stringify(many) });
  check("small shows the first three", small4.texts.includes("Cleo") && !small4.texts.includes("Dan"));
  const waiting = large.items.find((t) => t.text === "No return yet");
  check("no return yet is quiet text", waiting.textColor.dark === "#98989F" && waiting.font.font === "systemFont");

  // 5. A key that no longer works
  const refused = await run({ status: 401, body: '{"error": "This widget key does not work any more."}' });
  check("a refused key says how to fix it",
    refused.texts.some((t) => t.indexOf("no longer works") !== -1 && t.indexOf("set up the iPhone widget again") !== -1)
    && !refused.texts.includes("David"));

  // 6. No signal: the last scores, marked as such; with nothing kept, a plain message
  const offline = await run({ throws: true, files: Object.assign({}, live.files) });
  check("without a signal it shows the last scores it read",
    offline.texts.includes("David") && offline.texts.some((t) => t.indexOf("Last read ") === 0 && t.indexOf("Could not reach") !== -1));
  const nothing = await run({ throws: true });
  check("without a signal or a kept copy it says so",
    nothing.texts.some((t) => t.indexOf("Could not reach TradeBattle") === 0));
  const broken = await run({ status: 503, body: "{}", files: { "/cache/tradebattle-widget.json": "null" } });
  check("a server error with a damaged copy says what the server answered",
    broken.texts.some((t) => t.indexOf("TradeBattle answered 503") === 0));

  // 7. The lock screen, and a run inside the app
  const lock = await run({ family: "accessoryRectangular", status: 200, body: JSON.stringify(many) });
  check("the lock screen gets a clear background and two players",
    lock.widget.backgroundColor.clear && lock.texts.includes("Sam") && !lock.texts.includes("Cleo"));
  const app = await run({ inApp: true, status: 200, body: JSON.stringify(payload(300)) });
  check("run in the app it shows a medium preview", app.presented && !app.set && app.completed);

  // 8. The other designs, chosen in the widget's Parameter field
  const body = JSON.stringify(payload(5 * 60 + 33));
  const odd = await run({ parameter: "banana", status: 200, body: body });
  check("an unknown parameter gives this week", odd.texts.includes("Week 10") && odd.texts.includes("Closes in "));

  const table = await run({ parameter: " Standings ", status: 200, body: body });
  check("standings: by weeks won, with the count beside each name",
    table.texts.includes("Standings") && table.texts.indexOf("David") < table.texts.indexOf("Sam")
    && table.texts.includes("4") && table.texts.includes(" weeks") && table.texts.includes(" week"));
  check("standings small leaves out this week's returns", !table.texts.some((t) => t.indexOf("This week") === 0));
  const tableMedium = await run({ parameter: "standings", family: "medium", status: 200, body: body });
  check("standings medium adds the season and each player's week",
    tableMedium.texts.includes("Season 1") && tableMedium.texts.includes("This week +3.20%")
    && tableMedium.texts.includes("This week −1.05%"));
  const tied = payload(300);
  tied.players[1].weeks_won = 4;
  const level = await run({ parameter: "standings", status: 200, body: JSON.stringify(tied) });
  check("a tie shares the place", level.texts.filter((t) => t === "1").length === 2 && !level.texts.includes("2"));

  const mine = await run({ parameter: "me", status: 200, body: body });
  const figure = mine.items.find((t) => t.text === "+3.20%");
  check("my week: my return in big figures, in its colour",
    figure && figure.font.font === "boldRoundedSystemFont" && figure.font.size === 32 && figure.textColor.dark === "#30D158");
  check("my week: where it puts me, and the time left",
    mine.texts.includes("My week") && mine.texts.includes("Leading by 4.25 pts") && mine.texts.includes("[timer]")
    && mine.widget.url === SITE);
  const second = payload(300);
  second.players[0].you = false;
  second.players[1].you = true;
  const behind = await run({ parameter: "me", status: 200, body: JSON.stringify(second) });
  check("second place says how far behind, and behind whom",
    behind.texts.includes("−1.05%") && behind.texts.includes("2nd, 4.25 pts behind David"));
  const none = payload(300);
  none.players[0].return_pct = null;
  none.players[0].return_text = "No return yet";
  none.players[0].sign = "none";
  const empty = await run({ parameter: "me", status: 200, body: JSON.stringify(none) });
  check("with no return yet, a tap opens Submit",
    empty.texts.includes("No return yet") && empty.texts.includes("Tap to submit your week")
    && empty.widget.url === SITE + "submit");
  const mineMedium = await run({ parameter: "me", family: "medium", status: 200, body: body });
  check("my week medium lists the others", mineMedium.texts.includes("Sam") && mineMedium.texts.includes("Week 10"));
  const mineLock = await run({ parameter: "me", family: "accessoryRectangular", status: 200, body: body });
  check("my week on the lock screen: the week and my figure",
    mineLock.texts.join("|") === "Week 10|+3.20%" && mineLock.widget.backgroundColor.clear);

  const clock = await run({ parameter: "countdown", status: 200, body: body });
  const big = clock.items.find((t) => t.text === "[timer]");
  check("countdown: a big live timer under a day",
    clock.texts[0] === "Week 10 closes in" && big && big.font.size === 30
    && Math.abs(big.date.getTime() - (Date.now() + (5 * 60 + 33) * 60000)) < 5000);
  check("countdown: who leads, in their colour",
    clock.texts.includes("David") && clock.texts.includes(" leads, ") && clock.texts.includes("+3.20%"));
  const far = await run({ parameter: "countdown", status: 200, body: JSON.stringify(payload(2 * 1440 + 14 * 60 + 20)) });
  check("countdown over a day reads 2d 14h", far.texts.includes("2d 14h") && !far.texts.includes("[timer]"));
  const done = await run({ parameter: "countdown", family: "medium", status: 200, body: JSON.stringify(payload(-5)) });
  check("countdown after the close: Closed, and who won",
    done.texts.includes("Closed") && done.texts.includes(" won, ") && done.texts[0] === "Week 10"
    && done.texts.includes("David leads by 4.25 percentage points"));
  const nobody = payload(300);
  nobody.players.forEach((p) => { p.leading = false; });
  const open = await run({ parameter: "countdown", status: 200, body: JSON.stringify(nobody) });
  check("countdown with nobody ahead says so", open.texts.includes("Nobody leads yet"));

  // 9. The designs that read the player's own desk, and the terminal look
  const hour = (h) => new Date(Date.now() + h * 3600000 + 60000).toISOString();
  const states = [["Mon", "done", "Submitted"], ["Tue", "done", "No trades"], ["Wed", "missing", "Missing"],
                  ["Thu", "open", "Not sent yet"], ["Fri", "upcoming", "Upcoming"]];
  const withDesk = payload(2 * 1440 + 14 * 60 + 20, { desk: {
    days: states.map(([day, state, label]) => ({ day, state, label })), trades: 23, won_pct: 61,
    fills: Array.from({ length: 8 }, (_, i) => ({ at: (29 - i) + " Dec 16:42", side: i % 2 ? "sell" : "buy", qty: "2",
                                                 symbol: i ? "MNQ" : "AAPL", price: "2145" + i + ".25" })),
    sessions: [
      { key: "NYSE", name: "New York", open: false, changes: [hour(3), hour(9)] },
      { key: "LSE", name: "London", open: true, changes: [hour(-1), hour(20)] },   // shut since the server answered
      { key: "XETR", name: "Frankfurt", open: true, changes: [hour(0.1), hour(20)] },
    ] } });
  const deskBody = JSON.stringify(withDesk);
  const fills = await run({ parameter: "fills", family: "medium", status: 200, body: deskBody });
  check("fills: time, side in its colour, size, symbol and price, the newest first",
    ["29 Dec 16:42", "Buy", " 2 ", "AAPL", "21450.25"].every((t) => fills.texts.includes(t))
    && fills.items.find((t) => t.text === "Buy").textColor.dark === "#30D158"
    && fills.texts.filter((t) => t === "MNQ").length === 3 && fills.widget.url === SITE + "desk");
  check("fills medium says how many trades closed, and no money", fills.texts.includes("23 closed trades, 61% won"));
  const fillsLarge = await run({ parameter: "orders", family: "large", status: 200, body: deskBody });
  check("fills large shows all eight", fillsLarge.texts.filter((t) => t === "MNQ").length === 7);
  const hours = await run({ parameter: "hours", family: "medium", status: 200, body: deskBody });
  const london = hours.items.find((t) => t.text === "London"), frankfurt = hours.items.find((t) => t.text === "Frankfurt");
  check("hours: an exchange that shut since the answer reads as shut",
    london.textColor.dark === "#98989F" && frankfurt.textColor.dark === "#F5F5F7"
    && hours.texts.filter((t) => t.indexOf("opens ") === 0).length === 2 && hours.texts.filter((t) => t.indexOf("closes ") === 0).length === 1);
  check("hours: says they are regular hours, and reads again when one changes",
    hours.texts.includes("Regular hours") && hours.widget.refreshAfterDate - Date.now() <= 8 * 60000);
  const week = await run({ parameter: "days", status: 200, body: deskBody });
  check("days: a mark for each, and what the first open one waits for",
    week.texts.filter((t) => t === "✓").length === 2 && week.texts.includes("!") && week.texts.includes("Wed: Missing")
    && week.widget.url === SITE + "submit");
  const whole = await run({ parameter: "desk", family: "large", status: 200, body: deskBody });
  check("desk large: the week, the days, the orders and the exchanges",
    ["Week 10", "David", "✓", "Last orders", "AAPL", "Market hours", "New York"].every((t) => whole.texts.includes(t)));
  check("desk large: each part opens its own page",
    whole.widget.children.filter((c) => c.kind === "stack").map((c) => c.url.replace(SITE, "")).join() === "start,submit,desk,desk");
  const pair = await run({ parameter: "desk", family: "medium", status: 200, body: deskBody });
  check("desk medium: the week beside the exchanges", ["Week 10", "Sam", "Market hours", "NYSE"].every((t) => pair.texts.includes(t)));
  const off = await run({ parameter: "desk", status: 200, body: JSON.stringify(payload(300)) });
  check("with the Desk switched off it says so", off.texts.includes("The Desk is switched off in TradeBattle."));
  const termed = await run({ parameter: "fills amber compact", family: "medium", status: 200, body: deskBody });
  const command = termed.items.find((t) => t.text === "> fills");
  check("a terminal: the command, its colours and a monospaced face throughout",
    command && command.textColor.hex === "#FFB454" && termed.widget.backgroundColor.hex === "#0B0804"
    && termed.items.every((t) => t.font.font.indexOf("Monospaced") !== -1));
  check("compact fits one more row", termed.texts.filter((t) => t === "MNQ").length === 4);
  const plainTerm = await run({ parameter: "terminal", family: "medium", status: 200, body: deskBody });
  check("terminal alone is this week in Slate",
    plainTerm.texts.includes("> week 10") && plainTerm.widget.backgroundColor.hex === "#06080B" && plainTerm.texts.includes("+3.20%"));
  for (const family of ["small", "medium", "large", "accessoryRectangular"]) {
    for (const design of ["", "standings", "me", "countdown", "desk", "fills", "hours", "days"]) {
      const seen = await run({ parameter: design + " navy", family: family, status: 200, body: deskBody });
      if (!seen.texts.length || seen.texts.some((t) => /undefined|null|NaN/.test(t))) {
        check("every design at every size: " + design + " " + family, false);
      }
    }
  }
  check("every design draws at every size", true);

  process.exit(failures ? 1 : 0);
})().catch((error) => { console.log("FAIL threw " + (error && error.stack || error)); process.exit(1); });
