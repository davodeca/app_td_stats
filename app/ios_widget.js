// TradeBattle on your iPhone's home screen, through the Scriptable app.
//
// 1. In Scriptable, tap +, paste all of this, and tap the play button once to see it.
// 2. Long-press your home screen, tap Edit, then Add Widget, and choose Scriptable.
//    Pick a size, add it, tap the new widget and set Script to this one.
// 3. Four designs, one script: leave Parameter empty for this week, or type
//    standings (weeks won this season), me (your week, in big figures) or countdown.
//    Add the widget again for another design.
//
// This script holds your TradeBattle widget key. The key only reads this week's scores:
// it cannot upload, confirm or change anything. Making a new key in TradeBattle stops it.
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
const MINUTE = 60 * 1000;

function colour(name) {
  return Color.dynamic(new Color(LIGHT[name] || LIGHT.text), new Color(DARK[name] || DARK.text));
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
    text(stack, "Closed", Font.mediumSystemFont(size), "dim");
    return;
  }
  text(stack, "Closes in ", Font.mediumSystemFont(size), "dim");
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

function playerRow(widget, player, size, large) {
  const row = widget.addStack();
  row.layoutHorizontally();
  row.centerAlignContent();
  const dot = row.addStack();
  dot.size = new Size(8, 8);
  dot.cornerRadius = 4;
  dot.backgroundColor = colour(player.color);
  row.addSpacer(7);
  const names = row.addStack();
  names.layoutVertically();
  const weight = player.leading ? Font.semiboldSystemFont(size) : Font.mediumSystemFont(size);
  text(names, player.name, weight, player.color);
  if (large) {
    const won = player.weeks_won === 1 ? "1 week won" : player.weeks_won + " weeks won";
    text(names, won, Font.systemFont(size - 3), "dim");
  }
  row.addSpacer(null);
  const confirmed = player.return_pct !== null && player.return_pct !== undefined;
  text(row, player.return_text,
    confirmed ? Font.semiboldMonospacedSystemFont(size) : Font.systemFont(size - 2), returnColour(player));
}

function message(widget, words, size) {
  text(widget, "TradeBattle", Font.semiboldSystemFont(size + 1), "text");
  widget.addSpacer(6);
  const line = widget.addText(words);
  line.font = Font.systemFont(size - 1);
  line.textColor = colour("dim");
  line.minimumScaleFactor = 0.7;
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
  return new Date(next);
}

// The design asked for in the widget's Parameter field. Anything else is this week.
function design(parameter) {
  const word = String(parameter || "").trim().toLowerCase();
  if (["standings", "season", "table"].indexOf(word) !== -1) return "standings";
  if (["me", "mine", "my week", "you"].indexOf(word) !== -1) return "me";
  if (["countdown", "clock", "time"].indexOf(word) !== -1) return "countdown";
  return "week";
}

function font(name, size) {  // a font Scriptable may not have falls back to the plain one
  return typeof Font[name] === "function" ? Font[name](size) : Font.semiboldSystemFont(size);
}

function build(result, family, chosen) {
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
  else thisWeek(look, data);
  if (chosen !== "me" && chosen !== "countdown") widget.addSpacer(null);  // those two place their own
  if (result.old && !lock) {
    text(widget, "Last read " + stamp(data.updated_at) + " · " + result.problem, Font.systemFont(10), "dim");
  }
  return widget;
}

// This week: each player's return, who leads, the time left.
function thisWeek(look, data) {
  const widget = look.widget, small = look.small, large = look.large, lock = look.lock, size = look.size;
  const head = widget.addStack();
  head.layoutHorizontally();
  head.centerAlignContent();
  text(head, "Week " + data.week.number, Font.semiboldSystemFont(size + 1), "text");
  if (!small) {
    head.addSpacer(null);
    text(head, data.season, Font.systemFont(size - 2), "dim");
  }
  widget.addSpacer(2);
  const time = widget.addStack();
  time.layoutHorizontally();
  closing(time, data.week, size - 2);
  widget.addSpacer(lock ? 2 : (small ? 8 : 10));
  const shown = data.players.slice(0, large ? 8 : (lock ? 2 : 3));
  shown.forEach(function (player, index) {
    if (index > 0) widget.addSpacer(lock ? 1 : (large ? 9 : 6));
    playerRow(widget, player, lock ? 12 : size, large);
  });
  if (!small && data.status) statusLine(widget, data.status, size);
}

function statusLine(widget, words, size) {
  widget.addSpacer(8);
  const status = widget.addText(words);
  status.font = Font.systemFont(size - 2);
  status.textColor = colour("dim");
  status.lineLimit = 2;
  status.minimumScaleFactor = 0.8;
}

function header(look, left, right) {
  const head = look.widget.addStack();
  head.layoutHorizontally();
  head.centerAlignContent();
  text(head, left, Font.semiboldSystemFont(look.size + 1), "text");
  if (right && !look.small) {
    head.addSpacer(null);
    text(head, right, Font.systemFont(look.size - 2), "dim");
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
  header(look, look.lock ? "Weeks won" : "Standings", data.season);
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
    if (index > 0) widget.addSpacer(look.lock ? 1 : (look.large ? 10 : 7));
    const row = widget.addStack();
    row.layoutHorizontally();
    row.centerAlignContent();
    if (!look.lock) {
      text(row, String(place), Font.mediumMonospacedSystemFont(size - 1), "dim");
      row.addSpacer(8);
    }
    const names = row.addStack();
    names.layoutVertically();
    text(names, player.name, place === 1 ? Font.semiboldSystemFont(size) : Font.mediumSystemFont(size), player.color);
    if (!look.small) text(names, "This week " + player.return_text, Font.systemFont(size - 3), "dim");
    row.addSpacer(null);
    text(row, String(player.weeks_won), Font.semiboldMonospacedSystemFont(size + (look.small ? 1 : 3)), "text");
    if (!look.lock) text(row, player.weeks_won === 1 ? " week" : " weeks", Font.systemFont(size - 3), "dim");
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
    text(widget, "Week " + data.week.number, Font.semiboldSystemFont(12), "text");
    text(widget, has(me) ? me.return_text : "No return yet", font("semiboldRoundedSystemFont", 20), returnColour(me));
    return;
  }
  header(look, "My week", "Week " + data.week.number);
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
    text(widget, where, Font.mediumSystemFont(size - 1), "dim");
  } else {
    text(widget, "No return yet", font("semiboldRoundedSystemFont", look.small ? 20 : 24), "text");
    widget.addSpacer(2);
    text(widget, "Tap to submit your week", Font.mediumSystemFont(size - 1), "dim");
  }
  widget.addSpacer(null);
  const time = widget.addStack();
  time.layoutHorizontally();
  closing(time, data.week, size - 2);
  if (!look.small) {
    const others = ranked.filter(function (p) { return p !== me; }).slice(0, look.large ? 7 : 2);
    if (others.length) widget.addSpacer(8);
    others.forEach(function (player, index) {
      if (index > 0) widget.addSpacer(4);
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
    Font.mediumSystemFont(look.lock ? 12 : size - 1), "dim");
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
    text(row, leader.name, Font.semiboldSystemFont(size), leader.color);
    text(row, over ? " won, " : " leads, ", Font.systemFont(size), "dim");
    text(row, leader.return_text, Font.semiboldMonospacedSystemFont(size), returnColour(leader));
  } else {
    text(widget, "Nobody leads yet", Font.systemFont(size), "dim");
  }
  if (!look.small && data.status) statusLine(widget, data.status, size);
}

const family = config.runsInWidget ? config.widgetFamily : "medium";
const widget = build(await load(), family, design(typeof args !== "undefined" ? args.widgetParameter : ""));
if (config.runsInWidget) {
  Script.setWidget(widget);
} else {
  await widget.presentMedium();
}
Script.complete();
