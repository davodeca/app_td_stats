// TradeBattle on your iPhone's home screen, through the Scriptable app.
//
// 1. In Scriptable, tap +, paste all of this, and tap the play button once to see it.
// 2. Long-press your home screen, tap Edit, then Add Widget, and choose Scriptable.
//    Pick a size, add it, tap the new widget and set Script to this one.
// 3. Leave Parameter empty for this week, or type one design:
//      standings   weeks won this season
//      me          your week, in big figures
//      countdown   the time left
//      desk        the week, your days, your orders and market hours (best in large)
//      fills       your last orders
//      hours       which exchanges are open (regular hours, without holidays)
//      days        your days this week
//    and, if you like, a look after it: terminal (or amber, green, navy) and compact.
//    For example: fills amber compact. Add the widget again for another design.
//
// This script holds your TradeBattle widget key. The key only reads this week's scores and your
// own days and orders: it cannot upload, confirm or change anything. A new key stops this one.
// Made by TradeBattle (Settings, Home-screen widget). Docs: scriptable.app/docs

const SITE = "__TB_SITE__";
const KEY = "__TB_KEY__";

// The app's own colours: Graphite in the dark, white in the light, one colour per player.
const DARK = {
  bg: "#1C1C1E", text: "#F5F5F7", dim: "#98989F", pos: "#30D158", neg: "#FF6961",
  p1: "#E6BB76", p2: "#81C5E8", p3: "#EFA683", p4: "#C4D68C",
};
const LIGHT = {
  bg: "#FFFFFF", text: "#1C1C1E", dim: "#5E5E63", pos: "#187232", neg: "#C42B2B",
  p1: "#8A5D14", p2: "#1D6A93", p3: "#A44D27", p4: "#526C16",
};
// The LARP style's terminals, the same as in the app.
const TERMINALS = {
  slate: { bg: "#06080B", text: "#E6EDF3", dim: "#8E9BA9", head: "#4FC8DD", mark: "#FFB547" },
  amber: { bg: "#0B0804", text: "#FBE3BC", dim: "#B79B70", head: "#FFB454", mark: "#FF9466" },
  green: { bg: "#040A07", text: "#D3F5DF", dim: "#7FAA90", head: "#7FE3A8", mark: "#F0C55A" },
  navy: { bg: "#050A18", text: "#E6EDFB", dim: "#94A5C8", head: "#83B6FF", mark: "#FFC061" },
};
const TERMINAL_SIGNS = { pos: "#2EE6A0", neg: "#FF6B80" };
const MINUTE = 60 * 1000;
let term = null;      // the terminal's colours, when Parameter asks for one
let compact = false;  // rows closer together

function colour(name) {
  if (term) return new Color(term[name] || TERMINAL_SIGNS[name] || DARK[name] || term.text);
  if (name === "head") name = "text";
  if (name === "mark") name = "neg";  // as on the site: a gap to close is red, and amber in a terminal
  return Color.dynamic(new Color(LIGHT[name] || LIGHT.text), new Color(DARK[name] || DARK.text));
}

// Type: the system's font, or its monospaced one in a terminal.
function plain(size) {
  return term ? Font.regularMonospacedSystemFont(size) : Font.systemFont(size);
}

function medium(size) {
  return term ? Font.mediumMonospacedSystemFont(size) : Font.mediumSystemFont(size);
}

function semibold(size) {
  return term ? Font.semiboldMonospacedSystemFont(size) : Font.semiboldSystemFont(size);
}

// A heading, which a terminal writes as the command that prints what follows.
function title(stack, words, command, size) {
  text(stack, term ? "> " + command : words, semibold(size), "head");
}

function pad(n) {
  return (n < 10 ? "0" : "") + n;
}

// "2d 14h", the app's own format for more than a day. Under a day the widget counts down live.
function daysLeft(ms) {
  const minutes = Math.floor(ms / MINUTE);
  return Math.floor(minutes / 1440) + "d " + pad(Math.floor((minutes % 1440) / 60)) + "h";
}

function text(stack, value, font, name) {
  const line = stack.addText(String(value));
  line.font = font;
  line.textColor = colour(name);
  line.lineLimit = 1;
  line.minimumScaleFactor = 0.7;
  return line;
}

async function load() {
  const files = FileManager.local();
  const cache = files.joinPath(files.cacheDirectory(), "tradebattle-widget.json");
  let problem = "Could not reach TradeBattle. Trying again soon.";
  try {
    const request = new Request(SITE + "widget.json");
    request.headers = { Authorization: "Bearer " + KEY, Accept: "application/json" };
    request.timeoutInterval = 25;
    const body = await request.loadString();
    const status = request.response ? request.response.statusCode : 0;
    if (status === 200) {
      const data = JSON.parse(body);
      files.writeString(cache, body);
      return { data: data, problem: "" };
    }
    if (status === 401) {
      return { data: null, problem: "This widget key no longer works. In TradeBattle, open Settings, " +
        "Home-screen widget, and set up the iPhone widget again." };
    }
    problem = "TradeBattle answered " + status + ". Trying again soon.";
  } catch (error) {
    // no network, or the server is waking up: show the last scores this widget read
  }
  if (files.fileExists(cache)) {
    try {
      const data = JSON.parse(files.readString(cache));  // readString gives null for a file it cannot read
      if (data && data.week && data.players) return { data: data, problem: problem, old: true };
    } catch (error) {
      // a damaged copy: say what happened instead
    }
  }
  return { data: null, problem: problem };
}

// "Closes in 5:33:12" (live) or "Closes in 2d 14h", or "Closed".
function closing(stack, week, size) {
  const close = new Date(week.closes_at);
  const left = close.getTime() - Date.now();
  if (week.closed || left <= 0) {
    text(stack, "Closed", medium(size), "dim");
    return;
  }
  text(stack, "Closes in ", medium(size), "dim");
  if (left < 24 * 60 * MINUTE) {
    const timer = stack.addDate(close);
    timer.applyTimerStyle();
    timer.font = Font.mediumMonospacedSystemFont(size);
    timer.textColor = colour("dim");
    timer.lineLimit = 1;
  } else {
    text(stack, daysLeft(left), Font.mediumMonospacedSystemFont(size), "dim");
  }
}

function returnColour(player) {
  if (player.sign === "pos") return "pos";
  if (player.sign === "neg") return "neg";
  return "dim";
}

function rowOf(widget) {
  const row = widget.addStack();
  row.layoutHorizontally();
  row.centerAlignContent();
  return row;
}

function dotOf(row, name) {
  const dot = row.addStack();
  dot.size = new Size(8, 8);
  dot.cornerRadius = 4;
  dot.backgroundColor = colour(name);
  row.addSpacer(7);
}

function gap(roomy) {
  return compact ? Math.max(1, Math.round(roomy / 2)) : roomy;
}

function playerRow(widget, player, size, large) {
  const row = rowOf(widget);
  dotOf(row, player.color);
  const names = row.addStack();
  names.layoutVertically();
  const weight = player.leading ? semibold(size) : medium(size);
  text(names, player.name, weight, player.color);
  if (large) {
    const won = player.weeks_won === 1 ? "1 week won" : player.weeks_won + " weeks won";
    text(names, won, plain(size - 3), "dim");
  }
  row.addSpacer(null);
  const confirmed = player.return_pct !== null && player.return_pct !== undefined;
  text(row, player.return_text,
    confirmed ? Font.semiboldMonospacedSystemFont(size) : plain(size - 2), returnColour(player));
}

function message(widget, words, size) {
  text(widget, "TradeBattle", semibold(size + 1), "text");
  widget.addSpacer(6);
  note(widget, words, size - 1);
}

function stamp(iso) {
  const when = new Date(iso);
  return pad(when.getHours()) + ":" + pad(when.getMinutes());
}

function nextRead(data) {
  let next = Date.now() + 15 * MINUTE;
  if (data && !data.week.closed) {
    const close = new Date(data.week.closes_at).getTime() + MINUTE;  // turn to "Closed" on time
    if (close > Date.now() && close < next) next = close;
  }
  ((data && data.desk && data.desk.sessions) || []).forEach(function (session) {
    const change = sessionNow(session).at;  // an exchange opens or closes: say so on time
    if (change && change.getTime() < next) next = change.getTime() + 1000;
  });
  return new Date(next);
}

// What the widget's Parameter field asks for: a design, and a look. Words it does not know are ignored,
// and no design at all is this week.
const DESIGNS = {
  standings: ["standings", "season", "table"],
  me: ["me", "mine", "you"],
  countdown: ["countdown", "clock", "time"],
  desk: ["desk", "board"],
  fills: ["fills", "orders", "trades"],
  hours: ["hours", "markets", "market"],
  days: ["days"],
};

function asked(parameter) {
  const words = String(parameter || "").toLowerCase().replace("my week", "me").split(/[^a-z]+/);
  const has = function (word) { return words.indexOf(word) !== -1; };
  const chosen = Object.keys(DESIGNS).find(function (name) { return DESIGNS[name].some(has); });
  let look = null;
  if (has("terminal") || has("larp") || has("slate")) look = "slate";
  if (has("amber")) look = "amber";
  if (has("green") || has("phosphor")) look = "green";
  if (has("navy")) look = "navy";
  return { design: chosen || "week", terminal: look, compact: has("compact") };
}

function font(name, size) {  // a font Scriptable may not have falls back to the plain one
  if (term) return Font.semiboldMonospacedSystemFont(size);
  return typeof Font[name] === "function" ? Font[name](size) : semibold(size);
}

function build(result, family, wish) {
  const chosen = wish.design;
  term = wish.terminal ? TERMINALS[wish.terminal] : null;
  compact = wish.compact;
  const widget = new ListWidget();
  widget.backgroundColor = colour("bg");
  widget.url = SITE;
  widget.refreshAfterDate = nextRead(result.data);
  const lock = family === "accessoryRectangular" || family === "accessoryInline" || family === "accessoryCircular";
  if (lock) widget.backgroundColor = Color.clear();
  const small = family === "small" || lock;
  const large = family === "large" || family === "extraLarge" || family === "extraLargePortrait";
  const size = small ? 13 : 14;
  const margin = lock ? 0 : (small ? 14 : 16);
  widget.setPadding(margin, margin, margin, margin);
  const data = result.data;
  if (!data) {
    message(widget, result.problem, size);
    return widget;
  }
  const look = { widget: widget, family: family, lock: lock, small: small, large: large, size: size };
  if (chosen === "standings") standings(look, data);
  else if (chosen === "me") myWeek(look, data);
  else if (chosen === "countdown") countdown(look, data);
  else if (chosen === "week") thisWeek(look, data);
  else if (!data.desk) message(widget, "The Desk is switched off in TradeBattle.", size);
  else if (chosen === "fills") fillsDesign(look, data);
  else if (chosen === "hours") hoursDesign(look, data);
  else if (chosen === "days") daysDesign(look, data);
  else deskDesign(look, data);
  if (chosen !== "me" && chosen !== "countdown") widget.addSpacer(null);  // those two place their own
  if (result.old && !lock) {
    text(widget, "Last read " + stamp(data.updated_at) + " · " + result.problem, plain(10), "dim");
  }
  return widget;
}

// This week: each player's return, who leads, the time left.
function thisWeek(look, data) {
  const widget = look.widget, small = look.small, large = look.large, lock = look.lock, size = look.size;
  const head = widget.addStack();
  head.layoutHorizontally();
  head.centerAlignContent();
  title(head, "Week " + data.week.number, "week " + data.week.number, size + 1);
  if (!small) {
    head.addSpacer(null);
    text(head, data.season, plain(size - 2), "dim");
  }
  widget.addSpacer(2);
  const time = widget.addStack();
  time.layoutHorizontally();
  closing(time, data.week, size - 2);
  widget.addSpacer(lock ? 2 : (small ? 8 : 10));
  const shown = data.players.slice(0, large ? 8 : (lock ? 2 : 3));
  shown.forEach(function (player, index) {
    if (index > 0) widget.addSpacer(lock ? 1 : gap(large ? 9 : 6));
    playerRow(widget, player, lock ? 12 : size, large);
  });
  if (!small && data.status) statusLine(widget, data.status, size);
}

function statusLine(widget, words, size) {
  widget.addSpacer(8);
  const status = widget.addText(words);
  status.font = plain(size - 2);
  status.textColor = colour("dim");
  status.lineLimit = 2;
  status.minimumScaleFactor = 0.8;
}

function header(look, left, right, command) {
  const head = look.widget.addStack();
  head.layoutHorizontally();
  head.centerAlignContent();
  title(head, left, command, look.size + 1);
  if (right && !look.small) {
    head.addSpacer(null);
    text(head, right, plain(look.size - 2), "dim");
  }
}

function ordinal(n) {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return n + "th";
  return n + (["th", "st", "nd", "rd"][n % 10] || "th");
}

function points(value) {
  return Math.abs(value).toFixed(2) + " pts";
}

// Standings: the season so far, by weeks won, with this week's return beside each name.
function standings(look, data) {
  const widget = look.widget, size = look.size;
  header(look, look.lock ? "Weeks won" : "Standings", data.season, "standings");
  widget.addSpacer(look.lock ? 2 : (look.small ? 8 : 10));
  const order = data.players.slice().sort(function (a, b) {
    if (b.weeks_won !== a.weeks_won) return b.weeks_won - a.weeks_won;
    const ar = a.return_pct === null || a.return_pct === undefined ? -Infinity : a.return_pct;
    const br = b.return_pct === null || b.return_pct === undefined ? -Infinity : b.return_pct;
    return br - ar;
  });
  const shown = order.slice(0, look.large ? 8 : (look.lock ? 2 : 3));
  let place = 0;
  shown.forEach(function (player, index) {
    if (index === 0 || player.weeks_won !== shown[index - 1].weeks_won) place = index + 1;
    if (index > 0) widget.addSpacer(look.lock ? 1 : gap(look.large ? 10 : 7));
    const row = widget.addStack();
    row.layoutHorizontally();
    row.centerAlignContent();
    if (!look.lock) {
      text(row, String(place), Font.mediumMonospacedSystemFont(size - 1), "dim");
      row.addSpacer(8);
    }
    const names = row.addStack();
    names.layoutVertically();
    text(names, player.name, place === 1 ? semibold(size) : medium(size), player.color);
    if (!look.small) text(names, "This week " + player.return_text, plain(size - 3), "dim");
    row.addSpacer(null);
    text(row, String(player.weeks_won), Font.semiboldMonospacedSystemFont(size + (look.small ? 1 : 3)), "text");
    if (!look.lock) text(row, player.weeks_won === 1 ? " week" : " weeks", plain(size - 3), "dim");
  });
}

// My week: your return in big figures, where it puts you, and the time left.
function myWeek(look, data) {
  const widget = look.widget, size = look.size;
  const me = data.players.find(function (p) { return p.you; }) || data.players[0];
  const has = function (p) { return p.return_pct !== null && p.return_pct !== undefined; };
  const ranked = data.players.filter(has).sort(function (a, b) { return b.return_pct - a.return_pct; });
  if (!has(me)) widget.url = SITE + "submit";
  if (look.lock) {
    text(widget, "Week " + data.week.number, semibold(12), "text");
    text(widget, has(me) ? me.return_text : "No return yet", font("semiboldRoundedSystemFont", 20), returnColour(me));
    return;
  }
  header(look, "My week", "Week " + data.week.number, "me");
  widget.addSpacer(look.small ? 6 : 8);
  if (has(me)) {
    const figure = widget.addText(me.return_text);
    figure.font = font("boldRoundedSystemFont", look.small ? 32 : 40);
    figure.textColor = colour(returnColour(me));
    figure.lineLimit = 1;
    figure.minimumScaleFactor = 0.5;
    widget.addSpacer(2);
    let where;
    const place = ranked.indexOf(me);
    if (ranked.length === 1) where = "The only return so far";
    else if (place === 0) where = "Leading by " + points(me.return_pct - ranked[1].return_pct);
    else where = ordinal(place + 1) + ", " + points(ranked[0].return_pct - me.return_pct) + " behind " + ranked[0].name;
    text(widget, where, medium(size - 1), "dim");
  } else {
    text(widget, "No return yet", font("semiboldRoundedSystemFont", look.small ? 20 : 24), "text");
    widget.addSpacer(2);
    text(widget, "Tap to submit your week", medium(size - 1), "dim");
  }
  widget.addSpacer(null);
  const time = widget.addStack();
  time.layoutHorizontally();
  closing(time, data.week, size - 2);
  if (!look.small) {
    const others = ranked.filter(function (p) { return p !== me; }).slice(0, look.large ? 7 : 2);
    if (others.length) widget.addSpacer(8);
    others.forEach(function (player, index) {
      if (index > 0) widget.addSpacer(gap(4));
      playerRow(widget, player, size - 1, false);
    });
  }
}

// Countdown: the time left in big figures, and who leads.
function countdown(look, data) {
  const widget = look.widget, size = look.size;
  const close = new Date(data.week.closes_at);
  const left = close.getTime() - Date.now();
  const over = data.week.closed || left <= 0;
  const big = look.lock ? 22 : (look.small ? 30 : 38);
  text(widget, over ? "Week " + data.week.number : "Week " + data.week.number + " closes in",
    medium(look.lock ? 12 : size - 1), "dim");
  widget.addSpacer(look.lock ? 0 : 4);
  if (over) {
    text(widget, "Closed", font("semiboldRoundedSystemFont", big), "text");
  } else if (left < 24 * 60 * MINUTE) {
    const timer = widget.addDate(close);
    timer.applyTimerStyle();
    timer.font = font("semiboldMonospacedSystemFont", big);
    timer.textColor = colour("text");
    timer.lineLimit = 1;
    timer.minimumScaleFactor = 0.5;
  } else {
    text(widget, daysLeft(left), font("semiboldMonospacedSystemFont", big), "text");
  }
  if (look.lock) return;
  widget.addSpacer(null);
  const leader = data.players.find(function (p) { return p.leading; });
  if (leader) {
    const row = widget.addStack();
    row.layoutHorizontally();
    row.centerAlignContent();
    text(row, leader.name, semibold(size), leader.color);
    text(row, over ? " won, " : " leads, ", plain(size), "dim");
    text(row, leader.return_text, Font.semiboldMonospacedSystemFont(size), returnColour(leader));
  } else {
    text(widget, "Nobody leads yet", plain(size), "dim");
  }
  if (!look.small && data.status) statusLine(widget, data.status, size);
}

// ---- The designs that read your own desk

// An exchange now: open or shut, and when that next changes. The script may run long after the server
// answered, so every change that has passed since then is counted.
function sessionNow(session) {
  let open = session.open;
  for (const iso of session.changes) {
    const at = new Date(iso);
    if (at.getTime() > Date.now()) return { open: open, at: at };
    open = !open;
  }
  return { open: open, at: null };
}

// "23:00" today, "Mon 16:30" on another day, on the phone's own clock.
function moment(at) {
  const today = at.toDateString() === new Date().toDateString();
  const day = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][at.getDay()];
  return (today ? "" : day + " ") + pad(at.getHours()) + ":" + pad(at.getMinutes());
}

function rowsThatFit(look, tall) {  // how many lines of a list each size has room for
  const roomy = look.lock ? 2 : (look.large ? (tall || 11) : 4);
  return compact && !look.lock ? roomy + (look.large ? 3 : 1) : roomy;
}

function list(widget, items, draw) {
  items.forEach(function (item, index) {
    if (index > 0) widget.addSpacer(gap(5));
    draw(rowOf(widget), item);
  });
}

function fillRows(look, data, widget, count, short) {
  const size = look.lock ? 12 : look.size - 1;
  if (!data.desk.fills.length) {
    note(widget, "No orders saved yet. Submit a day and they appear here.", size);
    return;
  }
  list(widget, data.desk.fills.slice(0, count), function (row, fill) {
    if (!short) {
      text(row, fill.at, Font.regularMonospacedSystemFont(size - 1), "dim");
      row.addSpacer(8);
    }
    text(row, fill.side === "buy" ? "Buy" : "Sell", medium(size), fill.side === "buy" ? "pos" : "neg");
    text(row, " " + fill.qty + " ", plain(size), "text");
    text(row, fill.symbol, semibold(size), "text");
    row.addSpacer(null);
    text(row, fill.price, Font.regularMonospacedSystemFont(size - 1), "text");
  });
}

function hourRows(look, data, widget, count, short) {
  const size = look.lock ? 12 : look.size - 1;
  const all = data.desk.sessions.map(function (s) { return { session: s, now: sessionNow(s) }; });
  const soonest = function (x) { return x.now.at ? x.now.at.getTime() : Infinity; };
  const shown = count >= all.length ? all : all.slice().sort(function (a, b) {  // open first, then the next to open
    return (b.now.open ? 1 : 0) - (a.now.open ? 1 : 0) || soonest(a) - soonest(b);
  }).slice(0, count);
  list(widget, shown, function (row, line) {
    dotOf(row, line.now.open ? "pos" : "dim");
    text(row, short ? line.session.key : line.session.name, medium(size), line.now.open ? "text" : "dim");
    row.addSpacer(null);
    if (line.now.at) text(row, (line.now.open ? "closes " : "opens ") + moment(line.now.at), plain(size - 1), "dim");
  });
}

const MARKS = { done: ["✓", "pos"], busy: ["…", "mark"], missing: ["!", "mark"], missed: ["×", "neg"], open: ["○", "dim"] };

function dayMarks(look, data, widget) {
  const size = look.lock ? 11 : look.size - 2;
  const row = rowOf(widget);
  data.desk.days.forEach(function (day, index) {
    if (index > 0) row.addSpacer(null);
    const cell = row.addStack();
    cell.layoutVertically();
    const mark = MARKS[day.state] || ["·", "dim"];
    text(cell, day.day.slice(0, look.small || look.half ? 1 : 3), plain(size), "dim");
    text(cell, mark[0], semibold(size + 2), mark[1]);
  });
}

function note(widget, words, size) {
  const line = widget.addText(words);
  line.font = plain(size);
  line.textColor = colour("dim");
  line.minimumScaleFactor = 0.7;
}

// The first day that still asks for something, in words.
function dayToDo(data) {
  const waits = data.desk.days.find(function (d) { return d.state === "missing" || d.state === "busy" || d.state === "open"; });
  return waits ? waits.day + ": " + waits.label : "Every day so far is in";
}

function recordLine(data) {
  const n = data.desk.trades;
  return n ? n + (n === 1 ? " closed trade, " : " closed trades, ") + data.desk.won_pct + "% won" : "No closed trades yet";
}

// Your last orders, the newest first.
function fillsDesign(look, data) {
  look.widget.url = SITE + "desk";
  if (!look.lock) {
    header(look, "Last orders", recordLine(data), "fills");
    look.widget.addSpacer(gap(8));
  }
  fillRows(look, data, look.widget, rowsThatFit(look, 8), look.small);
}

// Which exchanges are open, and when each next changes.
function hoursDesign(look, data) {
  look.widget.url = SITE + "desk";
  if (!look.lock) {
    header(look, "Market hours", "Regular hours", "hours");
    look.widget.addSpacer(gap(8));
  }
  hourRows(look, data, look.widget, rowsThatFit(look), look.small);
}

// Your days this week, and what the next one waits for.
function daysDesign(look, data) {
  look.widget.url = SITE + "submit";
  if (!look.lock) {
    header(look, "Your days", "Week " + data.week.number, "days");
    look.widget.addSpacer(gap(10));
  }
  dayMarks(look, data, look.widget);
  if (look.lock) return;
  look.widget.addSpacer(gap(10));
  text(look.widget, dayToDo(data), medium(look.size), "text");
  look.widget.addSpacer(2);
  text(look.widget, recordLine(data), plain(look.size - 2), "dim");
}

// The Desk: on a large widget the week, your days, your orders and the exchanges, each opening its own page;
// on a medium one the week beside the exchanges; on a small one your days.
function deskDesign(look, data) {
  const widget = look.widget, size = look.size;
  if (look.small) return daysDesign(look, data);
  widget.url = SITE + "desk";
  const week = function (into) {
    const head = rowOf(into);
    title(head, "Week " + data.week.number, "week " + data.week.number, size);
    if (look.large) head.addSpacer(null);
    else head.addSpacer(8);
    closing(head, data.week, size - 3);
    into.addSpacer(gap(6));
    data.players.slice(0, compact ? 4 : 3).forEach(function (player, index) {
      if (index > 0) into.addSpacer(gap(5));
      playerRow(into, player, size - 1, false);
    });
  };
  if (!look.large) {
    const columns = widget.addStack();
    columns.layoutHorizontally();
    const left = columns.addStack();
    left.layoutVertically();
    week(left);
    left.addSpacer(gap(8));
    dayMarks({ size: size - 1, half: true }, data, left);
    columns.addSpacer(18);
    const right = columns.addStack();
    right.layoutVertically();
    title(right, "Market hours", "hours", size);
    right.addSpacer(gap(6));
    hourRows({ size: size - 1 }, data, right, compact ? 5 : 4, true);
    return;
  }
  const part = function (path, words, command, draw) {
    const block = widget.addStack();
    block.layoutVertically();
    block.url = SITE + path;
    if (words) {
      title(block, words, command, size - 1);
      block.addSpacer(gap(5));
    }
    draw(block);
  };
  part("start", "", "", week);
  widget.addSpacer(gap(8));
  part("submit", "", "", function (block) { dayMarks({ size: size - 1 }, data, block); });
  widget.addSpacer(gap(9));
  part("desk", "Last orders", "fills", function (block) { fillRows({ size: size - 1 }, data, block, compact ? 5 : 3, false); });
  widget.addSpacer(gap(9));
  part("desk", "Market hours", "hours", function (block) { hourRows({ size: size - 1 }, data, block, compact ? 5 : 3, false); });
}

const family = config.runsInWidget ? config.widgetFamily : "medium";
const widget = build(await load(), family, asked(typeof args !== "undefined" ? args.widgetParameter : ""));
if (config.runsInWidget) {
  Script.setWidget(widget);
} else {
  await widget.presentMedium();
}
Script.complete();
