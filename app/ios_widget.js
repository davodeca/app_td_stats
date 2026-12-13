// TradeBattle on your iPhone's home screen, through the Scriptable app.
//
// 1. In Scriptable, tap +, paste all of this, and tap the play button once to see it.
// 2. Long-press your home screen, tap Edit, then Add Widget, and choose Scriptable.
//    Pick a size, add it, tap the new widget and set Script to this one.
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

function build(result, family) {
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
  if (!small && data.status) {
    widget.addSpacer(8);
    const status = widget.addText(data.status);
    status.font = Font.systemFont(size - 2);
    status.textColor = colour("dim");
    status.lineLimit = 2;
    status.minimumScaleFactor = 0.8;
  }
  widget.addSpacer(null);
  if (result.old && !lock) {
    text(widget, "Last read " + stamp(data.updated_at) + " · " + result.problem, Font.systemFont(10), "dim");
  }
  return widget;
}

const family = config.runsInWidget ? config.widgetFamily : "medium";
const widget = build(await load(), family);
if (config.runsInWidget) {
  Script.setWidget(widget);
} else {
  await widget.presentMedium();
}
Script.complete();
