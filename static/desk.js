/* The desk: the command line, the clocks, the board of widgets and the simulated market. LARP has
   it on every page (templates/base.html); in the other styles the board brings it (app.js,
   deskScript). The commands are answered by the server from saved data (app/terminal.py). The
   market is made here, by chance, from the player's last fill: it asks the server nothing and
   saves nothing. */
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
    var greeting = box.querySelector("[data-cli-greeting]");
    if (greeting && !kept.started) {  // it starts up once a tab
      if (!lessMotion()) greeting.classList.add("is-starting");
      kept.started = true;
      store(kept);
    }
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
          if (answer.ms !== undefined) {
            say({ t: "exit " + answer.status + ", " + answer.rows + (answer.rows === 1 ? " row, " : " rows, ") + answer.ms + " ms", c: "end" });
          }
          store(kept);
          out.hidden = false;
          bottom();
          if (answer.again) again();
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

  // The board changed, or a choice of this device did: the page as it is now.
  function again() {
    document.dispatchEvent(new CustomEvent("tb-board"));
    window.location.reload();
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
    document.querySelectorAll("[data-now]").forEach(function (el) {
      var now = new Date(), text;
      try { text = now.toLocaleTimeString("en-GB", { timeZone: el.getAttribute("data-now"), hour12: false }); } catch (e) { text = now.toTimeString().slice(0, 8); }
      el.textContent = text;
    });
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

  /* ---- 3. The board: each change is a small form that works on its own. Here the same form is sent
     without leaving the page, and a widget can be dragged by its grip. ---- */
  var lastMove = Date.now(), REST = 30 * 60000;  // half an hour without a touch: the widgets rest too
  ["pointerdown", "keydown", "scroll"].forEach(function (kind) {
    document.addEventListener(kind, function () { lastMove = Date.now(); }, { passive: true, capture: true });
  });
  function awake() { return document.visibilityState === "visible" && Date.now() - lastMove < REST; }

  // The server's answer is the whole page; only the board in it is taken over.
  function take(html, from) {
    var board = document.querySelector("[data-board]");
    var fresh = new window.DOMParser().parseFromString(html, "text/html").querySelector("[data-board]");
    if (!board || !fresh) throw new Error("not the board");
    var open = Array.prototype.map.call(board.querySelectorAll("details[data-keep][open]"), function (d) { return d.getAttribute("data-keep"); });
    var at = window.scrollY, was = from && from.closest("[data-widget]"), top = was && was.getBoundingClientRect().top;
    board.innerHTML = fresh.innerHTML;
    open.forEach(function (name) {
      var box = board.querySelector('details[data-keep="' + name + '"]');
      if (box) box.open = true;
    });
    // What was touched stays under the finger, and keeps the focus.
    var now = was && document.getElementById(was.id);
    window.scrollTo(0, now ? at + now.getBoundingClientRect().top - top : at);
    var name = from && from.getAttribute("name"), value = from && from.getAttribute("value");
    if (value === "remove") { name = "do"; value = "undo"; now = null; }  // the next key press must not remove another
    var again = name && (now || board).querySelector('[name="' + name + '"][value="' + value + '"]:not(:disabled)');
    if (again && from.offsetParent === null) again.focus({ preventScroll: true });
    document.dispatchEvent(new CustomEvent("tb-board"));
    setUp();
  }
  function send(body, from) {
    var board = document.querySelector("[data-board]");
    board.setAttribute("aria-busy", "true");
    return window.fetch("/desk/board", { method: "POST", body: body, credentials: "same-origin", headers: { "X-Page-Swap": "1" } })
      .then(function (response) { return response.text(); })
      .then(function (html) { take(html, from); })
      .catch(function () { window.location.reload(); })  // signed out, or no connection: the page says which
      .then(function () { board.removeAttribute("aria-busy"); });
  }

  function boardForms() {
    document.querySelectorAll("form[data-board-form]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        var pressed = event.submitter || form.querySelector("[type=submit]");
        event.preventDefault();
        event.stopPropagation();  // app.js would mark the button busy and wait for a new page
        var body = new URLSearchParams(new FormData(form));
        if (pressed && pressed.name) body.set(pressed.name, pressed.value);
        send(body, pressed);
      });
    });
    document.querySelectorAll("form[data-note]").forEach(function (form) {
      var said = form.querySelector("[data-note-said]"), timer = 0;
      function keep() {
        window.clearTimeout(timer);
        timer = 0;
        said.textContent = "Saving";
        window.fetch("/desk/board", { method: "POST", body: new URLSearchParams(new FormData(form)), credentials: "same-origin", headers: { "X-Page-Swap": "1" } })
          .then(function (response) { said.textContent = response.ok && response.url.indexOf("/login") < 0 ? "Saved" : "Not saved"; document.dispatchEvent(new CustomEvent("tb-board")); })
          .catch(function () { said.textContent = "Not saved. Check the connection."; });
      }
      form.querySelector("button").hidden = true;  // it saves itself a moment after the last letter
      form.addEventListener("submit", function (event) { event.preventDefault(); event.stopPropagation(); keep(); });
      form.addEventListener("input", function () { said.textContent = ""; window.clearTimeout(timer); timer = window.setTimeout(keep, 900); });
      form.addEventListener("focusout", function () { if (timer) keep(); });
    });
  }

  /* Dragging: the widget changes place as the pointer passes the others, which slide aside. */
  function dragging() {
    var grid = document.querySelector("[data-editing] [data-board-grid]");
    if (!grid || !window.PointerEvent) return;
    grid.querySelectorAll("[data-grip]").forEach(function (grip) {
      grip.addEventListener("pointerdown", function (event) {
        if (event.button || !event.isPrimary) return;
        event.preventDefault();
        var mine = grip.closest("[data-widget]"), start = places(), y = event.clientY, x = event.clientX, roll = 0, lately = 0;
        function places() { return Array.prototype.slice.call(grid.querySelectorAll("[data-widget]")); }
        // The others move round the one being dragged: taken out of the page itself, it would lose the pointer.
        function put(other, after) {
          var next = after ? mine.nextElementSibling : other, mark = after ? mine : mine.nextSibling, one;
          do {
            one = next;
            next = one.nextElementSibling;
            grid.insertBefore(one, mark);
          } while (after ? one !== other : next !== mine);
        }
        function over() {
          if (Date.now() - lately < 140) return;  // let the last change settle before the next one
          var under = document.elementFromPoint(x, y), other = under && under.closest && under.closest("[data-widget]");
          if (!other || other === mine || !grid.contains(other)) return;
          var after = !!(mine.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING);
          var me = mine.getBoundingClientRect(), box = other.getBoundingClientRect();
          // Past its middle, so two widgets of different sizes never swap back and forth under a still finger.
          var beside = Math.min(me.bottom, box.bottom) - Math.max(me.top, box.top) > Math.min(me.height, box.height) / 2;
          var past = beside ? x - (box.left + box.right) / 2 : y - (box.top + box.bottom) / 2;
          if (after ? past < 0 : past > 0) return;
          var was = places().map(function (w) { return [w, w.getBoundingClientRect()]; });
          put(other, after);
          lately = Date.now();
          if (lessMotion()) return;
          was.forEach(function (pair) {
            var now = pair[0].getBoundingClientRect(), dx = pair[1].left - now.left, dy = pair[1].top - now.top;
            if (pair[0] !== mine && pair[0].animate && (dx || dy)) {
              pair[0].animate([{ transform: "translate(" + dx + "px, " + dy + "px)" }, { transform: "none" }], { duration: 180, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
            }
          });
        }
        function move(event) { x = event.clientX; y = event.clientY; over(); }
        function near() {  // close to an edge, the page rolls
          var edge = 90, by = y < edge ? y - edge : y > window.innerHeight - edge ? y - window.innerHeight + edge : 0;
          if (by) { window.scrollBy(0, by / 6); over(); }
          roll = window.requestAnimationFrame(near);
        }
        function stop(event) {
          window.cancelAnimationFrame(roll);
          grip.removeEventListener("pointermove", move);
          grip.removeEventListener("pointerup", stop);
          grip.removeEventListener("pointercancel", stop);
          mine.classList.remove("is-moving");
          document.documentElement.classList.remove("is-dragging");
          var now = places(), to = now.indexOf(mine);
          if (start.indexOf(mine) === to) return;
          var body = new URLSearchParams();
          body.set("do", "place");
          body.set("id", mine.getAttribute("data-widget"));
          body.set("to", to);
          send(body, grip);
        }
        grip.setPointerCapture(event.pointerId);
        mine.classList.add("is-moving");
        document.documentElement.classList.add("is-dragging");
        grip.addEventListener("pointermove", move);
        grip.addEventListener("pointerup", stop);
        grip.addEventListener("pointercancel", stop);
        roll = window.requestAnimationFrame(near);
      });
    });
  }

  /* A widget that refreshes itself is drawn again by the server, while somebody is looking. */
  var due = {};
  window.setInterval(function () {
    if (!awake()) return;
    document.querySelectorAll("[data-widget][data-every]").forEach(function (old) {
      var every = parseInt(old.getAttribute("data-every"), 10) * 1000, id = old.getAttribute("data-widget");
      if (!due[id]) due[id] = Date.now() + every;
      if (Date.now() < due[id] || old.contains(document.activeElement)) return;
      due[id] = Date.now() + every;
      window.fetch("/desk/widget/" + id, { credentials: "same-origin", headers: { "X-Page-Swap": "1" } }).then(function (response) {
        if (!response.ok || response.redirected) throw new Error("gone");
        return response.text();
      }).then(function (html) {
        var fresh = new window.DOMParser().parseFromString(html, "text/html").querySelector("[data-widget]");
        if (!fresh || !document.body.contains(old)) return;
        var list = old.querySelector(".term, .table-scroll, .exec-log"), at = list ? list.scrollTop : 0;
        fresh = document.importNode(fresh, true);
        old.replaceWith(fresh);
        list = fresh.querySelector(".term, .table-scroll, .exec-log");
        if (list) list.scrollTop = at;
        clocks();
      }).catch(function () { /* the next turn asks again */ });
    });
  }, 1000);

  /* The position size, as you type: the same sum as app/terminal.py `sized`. */
  function usd(value) { return "$" + value.toLocaleString("en-US", { minimumFractionDigits: value % 1 ? 2 : 0, maximumFractionDigits: 2 }); }
  function sizers() {
    document.querySelectorAll("[data-sizer]").forEach(function (form) {
      var part = function (name) { return form.querySelector("[data-sizer-" + name + "]"); };
      function number(name) { return parseFloat(part(name).value.replace(/\s/g, "").replace(/,(?=\d{3}(\D|$))/g, "").replace(",", ".")); }
      function sum() {
        var pick = part("symbol").selectedOptions[0], whole = pick.hasAttribute("data-whole");
        var one = number("stop") * parseFloat(pick.getAttribute("data-point")), most = number("balance") * number("risk") / 100;
        var good = one > 0 && most > 0 && isFinite(one) && isFinite(most);
        var size = good ? Math.floor(most / one * (whole ? 1 : 100) + 1e-9) / (whole ? 1 : 100) : 0;
        part("size").textContent = good ? size.toLocaleString("en-US") : "0";
        part("unit").textContent = pick.value;
        part("says").textContent = !good ? "Fill in the stop, the risk and the balance" : size ? usd(size * one) + " at risk, " + usd(one) + " each" : "One already risks " + usd(one);
      }
      form.addEventListener("submit", function (event) { event.preventDefault(); event.stopPropagation(); });
      form.addEventListener("input", sum);
      form.addEventListener("change", sum);
    });
  }

  /* Connection: one small request every few seconds to an address that does nothing else. */
  function pings() {
    document.querySelectorAll("[data-ping]").forEach(function (box) {
      if (box.pinging) return;
      box.pinging = true;
      var every = parseInt(box.getAttribute("data-ping"), 10) * 1000, times = [], lost = 0, count = 0;
      var out = box.querySelector("[data-ping-lines]") || (box.hasAttribute("data-ping-lines") ? box : null);
      function said() {
        var good = times.filter(function (t) { return t !== null; });
        var middle = good.length ? Math.round(good.reduce(function (a, b) { return a + b; }, 0) / good.length) : 0;
        return good.length ? "min " + Math.min.apply(null, good) + ", mean " + middle + ", max " + Math.max.apply(null, good) + " ms" + (lost ? ", " + lost + " lost" : "") : "No answer";
      }
      function show(ms) {
        count += 1;
        times.push(ms);
        if (ms === null) lost += 1;
        if (times.length > 24) times.shift();
        if (out) {
          var wait = out.querySelector("[data-ping-wait]");
          if (wait) wait.remove();
          draw(out, ms === null ? { t: "seq=" + count + " no answer", c: "neg" } : { t: "seq=" + count + " status=200 time=" + ms + " ms", c: ms > 800 ? "warn" : "" });
          while (out.childElementCount > 14) out.removeChild(out.firstElementChild);
          return;
        }
        var bars = box.querySelector("[data-ping-bars]"), top = Math.max.apply(null, times.concat([120]));
        box.querySelector("[data-ping-now]").textContent = ms === null ? "–" : ms;
        box.querySelector("[data-ping-said]").textContent = said();
        bars.textContent = "";
        times.forEach(function (t, i) {
          var bar = document.createElementNS("http://www.w3.org/2000/svg", "rect"), high = t === null ? 32 : Math.max(2, t / top * 32);
          bar.setAttribute("x", i * 5); bar.setAttribute("width", 3.5); bar.setAttribute("y", 32 - high); bar.setAttribute("height", high);
          if (t === null) bar.setAttribute("class", "is-lost"); else if (t > 800) bar.setAttribute("class", "is-slow");
          bars.appendChild(bar);
        });
      }
      function ask() {
        if (!document.body.contains(box)) { window.clearInterval(timer); return; }
        if (!awake()) return;
        var began = performance.now();
        window.fetch("/healthz", { cache: "no-store", credentials: "omit" }).then(function (response) {
          show(response.ok ? Math.max(1, Math.round(performance.now() - began)) : null);
        }).catch(function () { show(null); });
      }
      var timer = window.setInterval(ask, every);
      ask();
    });
  }

  /* ---- 4. The simulated market. An order book of ten prices a side: orders are added and taken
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
    button.addEventListener("click", function () {
      on = !on;
      box.setAttribute("data-feed", on ? "on" : "off");
      document.cookie = "tb-feed=" + (on ? "on" : "off") + "; Max-Age=" + 400 * 24 * 3600 + "; Path=/; SameSite=Lax" + (window.location.protocol === "https:" ? "; Secure" : "");
      document.dispatchEvent(new CustomEvent("tb-board"));
      run();
    });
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
    boardForms();
    dragging();
    sizers();
    pings();
    marketFeed();
  }
  window.tbDesk = setUp;  // app.js calls it for the first page and for every page swapped in after it
  window.setInterval(function () {  // a clock with seconds is in the strip; without it the minutes are enough
    if (document.visibilityState === "visible" && (document.querySelector("[data-now]") || new Date().getSeconds() % 15 === 0)) clocks();
  }, 1000);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") clocks(); });
})();
