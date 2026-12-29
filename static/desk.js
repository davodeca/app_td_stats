/* The desk (LARP only; templates/base.html adds this file in that style): the command line, the
   session clocks, the link time and the simulated market. The commands are answered by the server
   from saved data (app/desk.py). The market is made here, by chance, from the player's last fill:
   it asks the server nothing and saves nothing. */
(function () {
  "use strict";

  var STORE = "tb-cli";
  var KEEP_LINES = 120, KEEP_COMMANDS = 50;

  function lessMotion() {
    return document.documentElement.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  /* ---- 1. The command line. Its lines and its history last as long as the tab (sessionStorage),
     so a page change keeps the conversation. ---- */
  function recall() {
    try { return JSON.parse(window.sessionStorage.getItem(STORE)) || {}; } catch (e) { return {}; }
  }
  function store(kept) {
    kept.lines = (kept.lines || []).slice(-KEEP_LINES);
    kept.typed = (kept.typed || []).slice(-KEEP_COMMANDS);
    try { window.sessionStorage.setItem(STORE, JSON.stringify(kept)); } catch (e) { /* private window: it lasts for this page */ }
  }

  function draw(out, line) {
    var p = document.createElement("p");
    p.className = "cli-line" + (line.c ? " is-" + line.c : "");
    if (line.h) {
      var a = document.createElement("a");
      a.href = line.h;
      a.textContent = line.t;
      p.appendChild(a);
    } else {
      p.textContent = line.t;
    }
    out.appendChild(p);
  }

  function commandLine() {
    var box = document.querySelector("[data-cli]");
    if (!box) return;
    var form = box.querySelector("form"), input = box.querySelector("input"), out = box.querySelector("[data-cli-out]");
    var opener = document.querySelector("[data-cli-open]");
    var pane = box.classList.contains("is-pane");
    var words = (box.getAttribute("data-words") || "").split(" ");
    var kept = recall();
    var place = (kept.typed || []).length, unsent = "", busy = false;
    (kept.lines || []).forEach(function (line) { draw(out, line); });

    function bottom() { out.scrollTop = out.scrollHeight; }
    function open(on) {
      if (pane) return;
      box.classList.toggle("is-open", on);
      out.hidden = !on || !out.childElementCount;
      if (opener) opener.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) bottom();
      kept.open = on;
      store(kept);
    }
    function say(line) {
      kept.lines = (kept.lines || []).concat([line]);
      draw(out, line);
      while (out.childElementCount > KEEP_LINES) out.removeChild(out.firstElementChild);
    }
    if (pane) bottom();
    else if (kept.open && window.matchMedia("(min-width: 761px)").matches) open(true);

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var typed = input.value.trim();
      if (!typed || busy) return;
      kept.typed = (kept.typed || []).filter(function (t) { return t !== typed; }).concat([typed]);
      place = kept.typed.length;
      input.value = "";
      if (/^clear$/i.test(typed)) {
        kept.lines = [];
        out.textContent = "";
        out.hidden = !pane;
        store(kept);
        return;
      }
      busy = true;
      say({ t: typed, c: "cmd" });
      open(true);
      bottom();
      var body = new URLSearchParams();
      body.set("q", typed);
      window.fetch("/desk/run", { method: "POST", body: body, credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (response) {
          if ((response.headers.get("content-type") || "").indexOf("application/json") !== 0) throw new Error("signed out");
          return response.json();
        })
        .then(function (answer) {
          busy = false;
          (answer.lines || []).forEach(say);
          store(kept);
          out.hidden = false;
          bottom();
          if (answer.again) window.location.reload();
          else if (answer.go) visit(answer.go);
        })
        .catch(function () {
          busy = false;
          say({ t: "No answer from the server. Check the connection, or sign in again.", c: "warn" });
          store(kept);
          bottom();
        });
    });

    input.addEventListener("keydown", function (event) {
      var typed = kept.typed || [];
      if (event.key === "ArrowUp" && typed.length) {
        event.preventDefault();
        if (place === typed.length) unsent = input.value;
        place = Math.max(0, place - 1);
        input.value = typed[place];
      } else if (event.key === "ArrowDown" && place < typed.length) {
        event.preventDefault();
        place += 1;
        input.value = place === typed.length ? unsent : typed[place];
      } else if (event.key === "Tab" && !event.shiftKey && input.value && input.value.indexOf(" ") < 0) {
        var start = input.value.toLowerCase();
        var fits = words.filter(function (w) { return w.indexOf(start) === 0 && w !== start; });
        if (!fits.length) return;  // nothing to finish: Tab moves on, as everywhere
        event.preventDefault();
        if (fits.length === 1) input.value = fits[0] + " ";
        else { say({ t: fits.join("  "), c: "dim" }); open(true); bottom(); }
      } else if (event.key === "Escape") {
        input.blur();
        open(false);
      }
    });
    input.addEventListener("focus", function () { open(true); });
    if (opener) {
      opener.setAttribute("role", "button");
      opener.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        var on = !box.classList.contains("is-open");
        open(on);
        if (on) input.focus();
      });
    }
  }

  // Through a real link, so the page changes in place like any other tap (app.js, 14).
  function visit(path) {
    var link = document.createElement("a");
    link.href = path;
    link.className = "sr";
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  // "/" or Ctrl+K puts the cursor in the command line from anywhere on the page.
  document.addEventListener("keydown", function (event) {
    var at = event.target, writing = at && (/^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName) || at.isContentEditable);
    var slash = event.key === "/" && !writing && !event.ctrlKey && !event.metaKey && !event.altKey;
    var palette = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && String(event.key).toLowerCase() === "k";
    var input = (slash || palette) && document.querySelector("[data-cli] input");
    if (!input) return;
    event.preventDefault();
    input.focus();
  });

  /* ---- 2. The clocks count down, and the strip shows how long the server took to answer. ---- */
  function wait(ms) {
    var minutes = Math.max(0, Math.floor(ms / 60000)), hours = Math.floor(minutes / 60), days = Math.floor(hours / 24);
    if (days) return days + "d " + (hours % 24) + "h";
    return hours ? hours + "h " + ("0" + (minutes % 60)).slice(-2) + "m" : minutes + "m";
  }
  function clocks() {
    document.querySelectorAll("[data-until]").forEach(function (el) {
      var text = wait(new Date(el.getAttribute("data-until")) - Date.now());
      if (el.textContent !== text) el.textContent = text;
    });
  }
  function link() {
    var box = document.querySelector("[data-link]"), at = document.querySelector("[data-link-ms]");
    if (!box || !at || !window.performance || !performance.getEntriesByType) return;
    var asked = performance.getEntriesByType("resource").filter(function (e) {
      return e.initiatorType === "fetch" && e.name.indexOf(window.location.origin) === 0 && e.responseStart > 0;
    }).pop() || performance.getEntriesByType("navigation")[0];
    if (!asked || !(asked.responseStart > 0)) return;
    at.textContent = Math.max(1, Math.round(asked.responseStart - (asked.requestStart || asked.startTime))) + " ms";
    box.hidden = false;
  }

  /* ---- 3. The simulated market. An order book of ten prices a side: orders are added and taken
     back at random, market orders eat the best price, and the price moves when a level runs out.
     That is what gives the tape bursts, quiet spells and a price that walks the way a real one
     does. A weak pull keeps it near the fill it started from. ---- */
  var LEVELS = 10, SHOWN = 7, POINTS = 150, STEP_MS = 260;
  var running = null;

  function chance(p) { return Math.random() < p; }
  function normal() { return Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(2 * Math.PI * Math.random()); }
  function lot(mean) { return Math.max(1, Math.round(mean * Math.exp(normal() * 0.6))); }

  function Market(option) {
    this.tick = parseFloat(option.getAttribute("data-tick"));
    this.point = parseFloat(option.getAttribute("data-point"));
    this.places = parseInt(option.getAttribute("data-places"), 10);
    this.home = Math.round(parseFloat(option.getAttribute("data-price")) / this.tick);
    this.bid = this.home - 1;
    this.pace = 0;  // the log of how busy it is
    this.lean = 0;
    this.bids = []; this.asks = []; this.prints = []; this.line = [];
    for (var i = 0; i < LEVELS; i++) { this.bids.push(lot(9 + 3 * i)); this.asks.push(lot(9 + 3 * i)); }
    this.position = 0; this.average = 0; this.realised = 0;
    for (var n = 0; n < POINTS * 3; n++) this.step(Date.now() - (POINTS * 3 - n) * STEP_MS);
    this.opened = this.line[0];
  }
  Market.prototype.price = function (ticks) {
    return (ticks * this.tick).toLocaleString("en-US", { minimumFractionDigits: this.places, maximumFractionDigits: this.places });
  };
  Market.prototype.take = function (side, size, at) {  // +1 a buyer lifts the offer, -1 a seller hits the bid
    var book = side > 0 ? this.asks : this.bids, other = side > 0 ? this.bids : this.asks;
    var price = side > 0 ? this.bid + 1 : this.bid;
    this.prints.unshift({ at: at, side: side, size: Math.min(size, book[0]), price: price });
    if (this.prints.length > 40) this.prints.pop();
    book[0] -= size;
    if (book[0] <= 0) {  // the level is gone: the price moves one step and new orders fill the space behind it
      book.shift();
      book.push(lot(9 + 3 * LEVELS));
      other.unshift(lot(4));
      other.pop();
      this.bid += side;
      this.lean = this.lean * 0.6 + side * 0.4;
    }
  };
  Market.prototype.step = function (at) {
    this.pace = this.pace * 0.985 + normal() * 0.11 + (chance(0.004) ? 1.4 : 0);
    this.lean *= 0.97;
    var events = Math.min(14, Math.round(3 * Math.exp(this.pace) * Math.random() * 2));
    var pull = Math.max(-0.12, Math.min(0.12, (this.home - this.bid) / 900));
    for (var i = 0; i < events; i++) {
      var draw = Math.random(), level = Math.floor(Math.random() * Math.random() * LEVELS), book = chance(0.5) ? this.bids : this.asks;
      if (draw < 0.42) this.take(chance(0.5 + this.lean * 0.12 + pull) ? 1 : -1, lot(2.2), at);
      else if (draw < 0.76) book[level] += lot(3);
      else book[level] = Math.max(1, book[level] - lot(3));
    }
    this.line.push(this.bid + 0.5);
    if (this.line.length > POINTS) this.line.shift();
  };
  Market.prototype.order = function (side) {  // practice: filled at the other side's best price
    if (side === 0) side = -this.position;
    var way = side > 0 ? 1 : -1;
    for (var n = Math.abs(side); n > 0; n--) {
      var price = way > 0 ? this.bid + 1 : this.bid;
      if (this.position * way >= 0) {
        this.average = (this.average * Math.abs(this.position) + price) / (Math.abs(this.position) + 1);
      } else {
        this.realised += (price - this.average) * -way * this.tick * this.point;
      }
      this.position += way;
      if (!this.position) this.average = 0;
    }
  };
  Market.prototype.open = function () {  // at the price it could be closed for
    if (!this.position) return 0;
    var out = this.position > 0 ? this.bid : this.bid + 1;
    return (out - this.average) * this.position * this.tick * this.point;
  };

  function money(value) {
    var cents = Math.round(value * 100) / 100;
    var text = Math.abs(cents).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (cents > 0 ? "+$" : cents < 0 ? "−$" : "$") + text;
  }
  function cell(tag, name, text) {
    var el = document.createElement(tag);
    el.className = name;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function marketFeed() {
    if (running) { running(); running = null; }
    var box = document.querySelector("[data-feed]");
    if (!box) return;
    var part = function (name) { return box.querySelector("[data-feed-" + name + "]"); };
    var pick = part("pick"), last = part("last"), move = part("move"), button = part("switch"), book = part("book"),
        prints = part("prints"), line = part("line"), position = part("pos"), ticket = part("ticket");
    var market = new Market(pick.selectedOptions[0]);
    var on = box.getAttribute("data-feed") === "on" && !lessMotion();
    var seen = true, timer = 0;

    var rows = [];
    for (var r = 0; r < SHOWN * 2; r++) {  // offers from the top down, then bids
      var row = cell("div", "book-row " + (r < SHOWN ? "is-ask" : "is-bid"));
      row.bar = row.appendChild(cell("span", "book-bar"));
      row.price = row.appendChild(cell("span", "book-price"));
      row.size = row.appendChild(cell("span", "book-size"));
      book.appendChild(row);
      rows.push(row);
    }

    function show() {
      var most = 1, i;
      for (i = 0; i < SHOWN; i++) most = Math.max(most, market.asks[i], market.bids[i]);
      rows.forEach(function (row, r) {
        var ask = r < SHOWN, level = ask ? SHOWN - 1 - r : r - SHOWN, size = (ask ? market.asks : market.bids)[level];
        row.price.textContent = market.price(ask ? market.bid + 1 + level : market.bid - level);
        row.size.textContent = size;
        row.bar.style.transform = "scaleX(" + (size / most).toFixed(3) + ")";
      });
      prints.textContent = "";
      market.prints.slice(0, 12).forEach(function (p) {
        var item = cell("li", "print " + (p.side > 0 ? "is-buy" : "is-sell"));
        item.appendChild(cell("span", "print-time", new Date(p.at).toTimeString().slice(0, 8)));
        item.appendChild(cell("span", "print-price", market.price(p.price)));
        item.appendChild(cell("span", "print-size", p.size));
        prints.appendChild(item);
      });
      var low = Math.min.apply(null, market.line), high = Math.max.apply(null, market.line), room = Math.max(8, high - low);
      var middle = (low + high) / 2;
      line.setAttribute("d", market.line.map(function (v, i) {
        return (i ? "L" : "M") + (i * 300 / (POINTS - 1)).toFixed(1) + " " + (60 - (v - middle) / room * 104).toFixed(1);
      }).join(""));
      var traded = market.prints[0] ? market.prints[0].price : market.bid;
      var change = (traded - market.opened) * market.tick;
      last.textContent = market.price(traded);
      move.textContent = (change > 0 ? "+" : change < 0 ? "−" : "") + Math.abs(change).toFixed(market.places);
      move.className = "feed-move" + (change > 0 ? " pos" : change < 0 ? " neg" : "");
      practice();
    }
    function practice() {
      var result = market.realised + market.open();
      var held = market.position ? (market.position > 0 ? "long " : "short ") + Math.abs(market.position) + " at " + market.price(market.average) : "flat";
      var text = "Practice: " + held + (market.position || market.realised ? ", " + money(result) : "");
      if (position.textContent !== text) position.textContent = text;
      position.className = "feed-pos" + (result > 0 ? " pos" : result < 0 ? " neg" : "");
    }
    function beat() {
      if (!document.contains(box)) { stop(); return; }
      market.step(Date.now());
      show();
    }
    function run() {
      var go = on && seen && document.visibilityState === "visible";
      if (go && !timer) timer = window.setInterval(beat, STEP_MS);
      if (!go && timer) { window.clearInterval(timer); timer = 0; }
      button.textContent = on ? "Pause" : "Start";
    }
    function stop() {
      window.clearInterval(timer);
      timer = 0;
      document.removeEventListener("visibilitychange", run);
      if (watcher) watcher.disconnect();
    }
    var watcher = window.IntersectionObserver && new IntersectionObserver(function (entries) {
      seen = entries[entries.length - 1].isIntersecting;  // off the screen it costs nothing
      run();
    });
    if (watcher) watcher.observe(box);
    document.addEventListener("visibilitychange", run);
    button.hidden = false;
    ticket.hidden = false;
    button.addEventListener("click", function () { on = !on; run(); });
    pick.addEventListener("change", function () { market = new Market(pick.selectedOptions[0]); show(); });
    ticket.addEventListener("click", function (event) {
      var order = event.target.closest && event.target.closest("[data-feed-order]");
      if (!order) return;
      market.order(parseInt(order.getAttribute("data-feed-order"), 10));
      practice();
    });
    show();
    run();
    running = stop;
  }

  function setUp() {
    commandLine();
    clocks();
    link();
    marketFeed();
  }
  window.tbDesk = setUp;  // app.js calls it for the first page and for every page swapped in after it
  window.setInterval(function () { if (document.visibilityState === "visible") clocks(); }, 15000);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") clocks(); });
})();
