/* TradeBattle client script. No dependencies, no build step. Every page works without it.
   1 count-up of the return figures · 2 countdown to Sunday close
   3 confirmation table · 4 busy buttons · 5 remembered player
   6 tap-to-read explanations · 7 service worker registration
   8 fresh figures when the app comes back to the front · 9 press ripple on buttons
   10 an answer the moment a link is tapped · 11 a clean page swap · 12 Appearance
   13 copy buttons · 14 page changes in place (no new page load) */
(function () {
  "use strict";

  var MINUS = "−";

  /* Less motion: the phone asks for it, or Appearance > Less motion (data-motion on <html>). */
  function lessMotion() {
    var root = document.documentElement;
    if (root && root.getAttribute && root.getAttribute("data-motion") === "reduced") return true;
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  /* Listeners on window that belong to one page: removed when another page is swapped in. */
  var pageListeners = [];
  function keepCookie(name, value) {
    document.cookie = name + "=" + value + "; Max-Age=" + 400 * 24 * 3600 + "; Path=/; SameSite=Lax" +
      (window.location.protocol === "https:" ? "; Secure" : "");
  }
  function onPage(type, fn) {
    window.addEventListener(type, fn);
    pageListeners.push([type, fn]);
  }
  function leavePage() {
    pageListeners.forEach(function (pair) { window.removeEventListener(pair[0], pair[1]); });
    pageListeners = [];
  }

  /* 1. A big return figure moves only when there is news: the first time this device shows it,
        it counts up from 0; when it has changed since the last visit, it counts from the old
        value to the new one; otherwise it simply stands. About 600ms, ease-out. This device's
        last-seen figures live in localStorage. Skipped when the user prefers reduced motion. */
  function signedPercent(value) {
    var rounded = Math.round(value * 100) / 100;
    var sign = rounded > 0 ? "+" : rounded < 0 ? MINUS : "";
    var body = Math.abs(rounded).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return sign + body + "%";
  }

  var SEEN_KEY = "tb-seen-returns";
  var SEEN_LIMIT = 60;  // about a season of weeks for a handful of players

  function readSeen() {
    try {
      var seen = JSON.parse(window.localStorage.getItem(SEEN_KEY) || "{}");
      return seen && typeof seen === "object" ? seen : {};
    } catch (e) {
      return {};
    }
  }

  function writeSeen(seen) {
    var keys = Object.keys(seen);
    keys.slice(0, Math.max(0, keys.length - SEEN_LIMIT)).forEach(function (key) { delete seen[key]; });
    try { window.localStorage.setItem(SEEN_KEY, JSON.stringify(seen)); } catch (e) { /* private mode: no memory */ }
  }

  function countUp() {
    var figures = document.querySelectorAll("[data-countup][data-countup-key]");
    if (!figures.length) return;
    var still = lessMotion();
    var seen = readSeen();
    figures.forEach(function (el) {
      var target = parseFloat(el.getAttribute("data-countup"));
      var key = el.getAttribute("data-countup-key");
      if (!isFinite(target)) return;
      var before = seen[key];
      delete seen[key];       // re-added last, so figures still on screen are the last to be forgotten
      seen[key] = target;
      var from = typeof before === "number" && isFinite(before) ? before : 0;
      if (still || Math.abs(target - from) < 0.005) return;
      var finalText = el.textContent;  // the server-rendered figure is authoritative
      var started = null;
      el.textContent = signedPercent(from);
      function frame(now) {
        if (started === null) started = now;
        var progress = Math.min((now - started) / 600, 1);
        var eased = 1 - Math.pow(1 - progress, 3);
        if (progress < 1) {
          el.textContent = signedPercent(from + (target - from) * eased);
          window.requestAnimationFrame(frame);
        } else {
          el.textContent = finalText;
        }
      }
      window.requestAnimationFrame(frame);
    });
    writeSeen(seen);
  }

  /* 2. Countdown to the end of the week, "5h 33m left" at every width. Same format as
        present.countdown(). It changes the moment a minute runs out, not up to half a minute late. */
  var clockTimer = null;
  function countdown() {
    window.clearTimeout(clockTimer);  // a swapped-in page brings its own clock
    var el = document.querySelector("[data-close]");
    if (!el) return;
    var close = Date.parse(el.getAttribute("data-close"));
    if (isNaN(close)) return;
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function tick() {
      var minutes = Math.floor((close - Date.now()) / 60000);
      if (minutes < 0) {
        el.textContent = "closed";
        var left = el.parentNode && el.parentNode.querySelector && el.parentNode.querySelector(".tb-left");
        if (left) left.hidden = true;  // "closed", not "closed left"
        return false;
      }
      var days = Math.floor(minutes / 1440);
      var hours = Math.floor((minutes % 1440) / 60);
      var mins = pad(minutes % 60) + "m";
      el.textContent = days > 0 ? days + "d " + pad(hours) + "h" : hours > 0 ? hours + "h " + mins : mins;
      return true;
    }
    function loop() {  // wake just after the next whole minute of time left runs out
      if (tick()) clockTimer = window.setTimeout(loop, (close - Date.now()) % 60000 + 250);
    }
    loop();
  }

  /* 3. Confirmation table: flagged cells must each be confirmed or corrected
        before the week can be saved. The server enforces the same rule. */
  function flagSummary(total, left) {  // the same sentence as ConfirmView.flag_summary
    if (total === 0) return "every cell read cleanly";
    var noun = total === 1 ? "cell" : "cells";
    return left > 0 ? left + " of " + total + " flagged " + noun + " to confirm"
                    : "all " + total + " flagged " + noun + " confirmed";
  }

  function confirmTable() {
    var form = document.querySelector("[data-confirm-form]");
    if (!form) return;
    var submit = form.querySelector("[data-submit]");
    var hint = form.querySelector("[data-submit-hint]");
    var counter = document.querySelector("[data-flag-count]");
    var body = form.querySelector("[data-rows]");
    var nextNew = parseInt(form.getAttribute("data-next-new"), 10) || 0;

    var list = document.querySelector("[data-to-check]");

    function waiting() {  // flagged cells not yet confirmed, in page order
      var out = [];
      form.querySelectorAll("[data-ok]").forEach(function (box) {
        var row = box.closest("tr");
        if (!(row && row.classList.contains("is-deleted")) && !box.checked) out.push(box);
      });
      return out;
    }

    function refresh() {
      var total = 0, left = 0;
      form.querySelectorAll("[data-ok]").forEach(function (box) {
        var row = box.closest("tr");
        var deleted = row && row.classList.contains("is-deleted");
        if (!deleted) {
          total += 1;
          if (!box.checked) left += 1;
        }
        var cell = box.closest(".cell");
        if (cell) {
          cell.classList.toggle("is-ok", box.checked);
          var item = list && cell.id && list.querySelector('[data-for="' + cell.id + '"]');
          if (item) item.hidden = box.checked || deleted;
        }
      });
      if (list) list.hidden = left === 0;
      // Save stays pressable: on a phone the doubtful cells can sit off the screen, and a greyed
      // button says nothing about where they are. Pressing it goes to the first one instead.
      if (hint) hint.textContent = left > 0 ? "Save takes you to the " + (left === 1 ? "cell" : left + " cells") + " still to check." : "";
      if (counter) counter.textContent = flagSummary(total, left);
    }

    form.addEventListener("submit", function (event) {
      var boxes = waiting();
      if (!boxes.length) return;
      event.preventDefault();
      var cell = boxes[0].closest(".cell");
      if (hint) hint.textContent = "Check this cell against the picture, then tick confirmed" +
        (boxes.length > 1 ? " (" + boxes.length + " cells left)." : ".");
      cell.scrollIntoView({ block: "center", behavior: lessMotion() ? "auto" : "smooth" });
      var input = cell.querySelector(".cell-input");
      if (input) input.focus({ preventScroll: true });
    });

    form.addEventListener("input", function (event) {
      var input = event.target;
      if (!input.classList.contains("cell-input")) return;
      var box = input.closest(".cell") && input.closest(".cell").querySelector("[data-ok]");
      if (box) box.checked = input.value.trim() !== "";  // correcting a cell confirms it
      refresh();
    });

    form.addEventListener("change", function (event) {
      var target = event.target;
      if (target.hasAttribute("data-delete")) {
        target.closest("tr").classList.toggle("is-deleted", target.checked);
      }
      refresh();
    });

    form.addEventListener("click", function (event) {
      var pick = event.target.closest("[data-pick]");
      if (pick) {
        var cell = pick.closest(".cell");
        cell.querySelector(".cell-input").value = pick.getAttribute("data-pick");
        var tick = cell.querySelector("[data-ok]");
        if (tick) tick.checked = true;
        refresh();
        return;
      }
      var open = event.target.closest("[data-open-row]");
      if (open) {  // a settled order is one line on a phone until its cells are asked for
        var line = open.closest("tr");
        line.classList.add("is-open");
        line.setAttribute("tabindex", "-1");  // the card, not its first field: that would raise the keyboard
        line.focus({ preventScroll: true });
        return;
      }
      if (event.target.closest("[data-add-row]")) {
        // Clone the server-rendered row template and give its fields a fresh key.
        var fragment = form.querySelector("[data-new-row]").content.cloneNode(true);
        var key = "n" + nextNew;
        nextNew += 1;
        fragment.querySelectorAll("[name]").forEach(function (field) {
          field.name = field.name.replace("__KEY__", key);
        });
        var empty = body.querySelector("[data-empty]");
        if (empty) empty.remove();
        var row = fragment.firstElementChild;
        body.appendChild(fragment);
        row.querySelector(".cell-input").focus();
      }
    });

    onPage("pageshow", refresh);
    refresh();
  }

  /* 4. Buttons that start something slow (an upload, a model call) say so and
        cannot be pressed twice. Coming back with the Back button resets them. */
  function busyButtons() {
    document.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;  // the form stopped it (cells still to check)
      var form = event.target;
      var button = event.submitter || form.querySelector("[data-busy]");
      if (!button || !button.hasAttribute("data-busy") || button.hasAttribute("data-idle")) return;
      button.setAttribute("data-idle", button.textContent);
      button.textContent = button.getAttribute("data-busy");
      window.setTimeout(function () { button.disabled = true; }, 0);  // after the browser has taken the submission
    });
    window.addEventListener("pageshow", function () {
      // Only the buttons this set going: a phone's trade cards use data-label for their headings.
      document.querySelectorAll("[data-busy][data-idle]").forEach(function (button) {
        button.textContent = button.getAttribute("data-idle");
        button.removeAttribute("data-idle");
        if (!button.hasAttribute("data-submit")) button.disabled = false;
      });
    });
  }

  /* 5. The submit form remembers which player this phone belongs to. A player
        chosen by a link (?player=) or after an error always wins. */
  function rememberPlayer() {
    var select = document.querySelector("[data-remember]");
    if (!select) return;
    var key = "tradebattle." + select.getAttribute("data-remember");
    try {
      var saved = window.localStorage.getItem(key);
      if (!select.value && saved) {
        Array.prototype.forEach.call(select.options, function (option) {
          if (option.value === saved) select.value = saved;
        });
      }
    } catch (e) { /* storage blocked: nothing to remember */ }
    select.addEventListener("change", function () {
      try { window.localStorage.setItem(key, select.value); } catch (e) { /* ignore */ }
    });
  }

  /* 6. A tap on a badge, a provenance mark, a pip or a status dot shows its
        explanation, which a phone would otherwise never reveal. */
  function tapTips() {
    var selector = ".badge[title], .grade[title], .src-human[title], .src-confirmed[title], .pip[title], .dot[title]";
    var tip = null;
    function hide() {
      if (tip) { tip.remove(); tip = null; }
    }
    document.addEventListener("click", function (event) {
      var target = event.target.closest(selector);
      var same = tip && target && tip.getAttribute("data-for") === target.getAttribute("title");
      hide();
      if (!target || same) return;
      tip = document.createElement("div");
      tip.className = "tip";
      tip.setAttribute("role", "tooltip");
      tip.setAttribute("data-for", target.getAttribute("title"));
      tip.textContent = target.getAttribute("title");
      document.body.appendChild(tip);
      var box = target.getBoundingClientRect();
      var width = tip.offsetWidth;
      var left = Math.max(8, Math.min(box.left, window.innerWidth - width - 8));
      var top = box.bottom + 6;
      if (top + tip.offsetHeight > window.innerHeight - 8) top = Math.max(8, box.top - tip.offsetHeight - 6);
      tip.style.left = left + "px";
      tip.style.top = top + "px";
    });
    window.addEventListener("scroll", hide, { passive: true });
    window.addEventListener("resize", hide);
    document.addEventListener("keydown", function (event) { if (event.key === "Escape") hide(); });
  }

  /* 7. Service worker: caches the stylesheet, fonts and icons only. */
  function registerWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(function () { /* offline shell is optional */ });
    }
  }

  /* 8. A home-screen app has no reload button and iOS keeps it suspended for
        hours, so a scoreboard page (body[data-live]) fetches itself again when
        it comes back to the front after more than a minute away. */
  var shownAt = Date.now();  // when this page was shown (a swapped-in page counts from its swap)
  function freshOnReturn() {
    var STALE_MS = 60 * 1000;
    var hiddenAt = null;
    var submitting = false;  // a form on its way (Generate review) must not be cut short
    shownAt = Date.now();
    function live() { return document.body && document.body.hasAttribute("data-live"); }
    function reload() {
      if (submitting || !live()) return;
      // A one-off message in the query (?saved=1) is not worth showing again.
      var clean = window.location.pathname + window.location.hash;
      if (soft.on) { softGo(new URL(clean, window.location.href), "replace", { fresh: true, keepScroll: true }); return; }
      if (window.location.search) window.location.replace(clean);
      else window.location.reload();
    }
    document.addEventListener("submit", function () { submitting = true; });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "hidden") { hiddenAt = Date.now(); return; }
      if (hiddenAt !== null && Date.now() - hiddenAt > STALE_MS) reload();
    });
    window.addEventListener("pageshow", function (event) {
      if (!event.persisted) return;
      submitting = false;  // back from the page the form led to
      if (Date.now() - shownAt > STALE_MS) reload();
    });
  }

  /* 9. A press on a button sends a ripple out from the finger or the pointer.
        Decoration only: the button works the same without it. */
  function pressRipple() {
    document.addEventListener("pointerdown", function (event) {
      if (lessMotion()) return;  // asked each time: Appearance can change it without a reload
      var button = event.target.closest && event.target.closest(".btn");
      if (!button || button.disabled || event.button > 0) return;
      var box = button.getBoundingClientRect();
      var size = Math.max(box.width, box.height) * 2;
      var ripple = document.createElement("span");
      ripple.className = "ripple";
      ripple.setAttribute("aria-hidden", "true");
      ripple.style.width = ripple.style.height = size + "px";
      ripple.style.left = (event.clientX - box.left - size / 2) + "px";
      ripple.style.top = (event.clientY - box.top - size / 2) + "px";
      button.appendChild(ripple);
      ripple.addEventListener("animationend", function () { ripple.remove(); });
      window.setTimeout(function () { ripple.remove(); }, 1000);  // in case the animation never ran
    });
  }

  // Android Chrome offers to install once it sees the app is installable. Kept from
  // the start: the event can come before the page has finished loading.
  var installOffer = null;
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    installOffer = event;
    var button = document.querySelector("[data-install-button]");
    if (button) button.hidden = false;
  });

  function installGuide() {
    var box = document.querySelector("[data-install]");
    if (!box) return;
    var done = box.querySelector("[data-install-done]");
    var button = box.querySelector("[data-install-button]");
    var standalone = (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches)
      || (window.navigator && window.navigator.standalone === true);
    if (standalone) {
      done.hidden = false;
      return;
    }
    var agent = navigator.userAgent || "";
    box.setAttribute("data-platform", /iPhone|iPad|iPod/.test(agent) ? "ios" : /Android/.test(agent) ? "android" : "other");
    if (installOffer) button.hidden = false;
    button.addEventListener("click", function () {
      if (!installOffer) return;
      installOffer.prompt();
      installOffer.userChoice.then(function () { installOffer = null; button.hidden = true; });
    });
    onPage("appinstalled", function () {
      button.hidden = true;
      done.hidden = false;
    });
  }

  /* The TradeBattle Android app (android/) next to Chrome: Chrome can say whether it is
     installed (the manifest's related_applications, the app's asset_statements). If it is,
     the site offers no install of its own, so nobody ends up with two TradeBattles. */
  function appOnPhone() {
    if (!navigator.getInstalledRelatedApps) return;
    navigator.getInstalledRelatedApps().then(function (apps) {
      var here = (apps || []).some(function (app) { return app.id === "com.tradebattle.app"; });
      if (!here) return;
      document.documentElement.setAttribute("data-app", "installed");
      var note = document.querySelector("[data-app-here]");
      if (note) note.hidden = false;
      var icon = document.querySelector("[data-android-icon]");  // Appearance: switch the app's own icon
      if (icon) icon.hidden = false;
      var button = document.querySelector("[data-install-button]");
      if (button) button.hidden = true;
      var label = document.querySelector(".list-install .list-label");
      if (label) label.textContent = "The app is on this phone";
    }, function () {});
  }

  /* 10. A tap on a link answers at once. Every tab is a new page from the server, so
         between the tap and the next page nothing used to move. Now a thin bar starts across
         the top if the page takes longer than 120ms (always on a cold start), and goes when
         the page is left or comes back from the back button. */
  var bar = null, barTimer = null;
  function barStart() {
    barStop();
    barTimer = window.setTimeout(function () { if (bar) bar.classList.add("is-running"); }, 120);
  }
  function barStop() {
    window.clearTimeout(barTimer);
    if (bar) bar.classList.remove("is-running");
  }
  function barOnPage() {  // a swapped-in page is a new body: put the bar back on it
    if (bar && bar.parentNode !== document.body) document.body.appendChild(bar);
  }

  function navFeedback() {
    bar = document.createElement("div");
    bar.className = "nav-progress";
    bar.setAttribute("aria-hidden", "true");
    document.body.appendChild(bar);
    var stop = barStop;
    document.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var link = event.target.closest && event.target.closest("a[href]");
      if (!link || link.target || link.hasAttribute("download")) return;
      var to = new URL(link.href, window.location.href);
      if (to.origin !== window.location.origin) return;
      if (to.pathname === window.location.pathname && to.search === window.location.search) return;  // same page, maybe #anchor
      barStart();
    });
    window.addEventListener("pageshow", stop);
    window.addEventListener("pagehide", stop);
  }

  /* Glass on every kind of device (app.css, section 9). A blur is the costly part: a phone with
     little memory, or one saving data, gets the bars solid. "Reduce transparency" and "more
     contrast" make every pane solid too. */
  function glassFor() {
    var root = document.documentElement, set = "";
    var asks = ["(prefers-reduced-transparency: reduce)", "(prefers-contrast: more)"].map(function (q) {
      return window.matchMedia ? window.matchMedia(q) : { matches: false };
    });
    function apply() {
      var net = navigator.connection || {};
      var now = asks.some(function (a) { return a.matches; }) ? "solid"
        : navigator.deviceMemory <= 2 || net.saveData ? "bars" : "";
      if (now === set) return;
      set = now;
      if (now) root.setAttribute("data-lite", now); else root.removeAttribute("data-lite");
    }
    asks.forEach(function (a) { if (a.addEventListener) a.addEventListener("change", apply); });
    apply();
  }

  /* 11. A clean page swap. The browser cross-fades the page area and slides the tab pill
         (app.css, section 8). Anything named for that which is scrolled away from where it
         sits on the new page would fly across the screen to get there, so its name is
         dropped just before the snapshot and it simply fades with the rest. Less motion
         skips the transition entirely. */
  function dropScrolledNames() {
    if (window.scrollY < 4) return;
    var moved = [document.querySelector("main")];
    var tabs = document.querySelector(".subnav");
    // On a phone the tabs are a bar fixed to the bottom: it stays put, so its pill may still slide.
    // On a wide screen they stick under the top bar, and stay put just the same.
    if (tabs && ["fixed", "sticky"].indexOf(window.getComputedStyle(tabs).position) < 0) {
      moved.push(tabs, tabs.querySelector("[aria-current] .tab-ink"));
    }
    moved.forEach(function (el) { if (el) el.style.viewTransitionName = "none"; });
  }

  function cleanPageSwap() {
    window.addEventListener("pageswap", function (event) {
      if (!event.viewTransition) return;
      if (lessMotion()) { event.viewTransition.skipTransition(); return; }
      dropScrolledNames();
    });
  }

  /* 12. Appearance: each tap applies at once (the same two cookies the form would set),
         so Save is only needed without JavaScript. */
  function appearanceControls() {
    var form = document.querySelector("[data-appearance]");
    if (!form) return;
    var save = form.querySelector("[data-appearance-save]");
    var status = form.querySelector("[data-appearance-status]");
    if (save) save.hidden = true;
    var setCookie = keepCookie;
    // A tinted theme is light or dark underneath, and brings its own page colour (app/main.py TINTS).
    var TINTS = { midnight: ["dark", "#0A1020"], espresso: ["dark", "#15100D"], sand: ["light", "#F5EEE2"] };
    function themeMetas() {
      // The status bar takes the page's own colour in each style (app/main.py BAR_COLOURS agrees).
      var root = document.documentElement;
      var theme = root.getAttribute("data-theme");
      var BARS = { clean: ["#F2F2F7", "#0B0B0D"], larp: ["#EEF1F4", "#06080B"], glass: ["#ECEEF2", "#0B0B0D"],
        amber: ["#F4EDE0", "#0B0804"], green: ["#ECF3EE", "#040A07"], navy: ["#EBF0F9", "#050A18"] };
      var style = root.getAttribute("data-style");
      var bar = (style === "larp" && BARS[root.getAttribute("data-term")]) || BARS[style] || BARS.glass;
      var tint = style !== "larp" && TINTS[root.getAttribute("data-tint")];
      if (tint) bar = [tint[1], tint[1]];
      var lightBar = bar[0], darkBar = bar[1];
      var head = document.head;
      head.querySelectorAll('meta[name="theme-color"]').forEach(function (m) { m.remove(); });
      var scheme = head.querySelector('meta[name="color-scheme"]');
      if (scheme) scheme.setAttribute("content", theme === "light" ? "light" : theme === "system" ? "light dark" : "dark");
      var colours = theme === "light" ? [[lightBar, ""]] : theme === "system"
        ? [[lightBar, "(prefers-color-scheme: light)"], [darkBar, "(prefers-color-scheme: dark)"]]
        : theme === "black" ? [["#000000", ""]] : [[darkBar, ""]];
      colours.forEach(function (pair) {
        var meta = document.createElement("meta");
        meta.name = "theme-color";
        meta.content = pair[0];
        if (pair[1]) meta.media = pair[1];
        head.appendChild(meta);
      });
    }
    var CHOICES = ["theme", "accent", "text", "motion", "style", "glass", "density", "start", "icon", "icons", "term", "face", "frame", "screen"];
    // LARP is more than colours: its command line, strip and panes come with the page (and
    // static/desk.js with its head), so going to it or from it loads the page once more.
    var drawnFor = document.documentElement.getAttribute("data-style");
    function sameKind(style) { return (style === "larp") === (drawnFor === "larp"); }
    function choose(name, value) {
      document.documentElement.setAttribute(name === "theme" ? "data-tint" : "data-" + name, value);
      if (name === "theme") document.documentElement.setAttribute("data-theme", TINTS[value] ? TINTS[value][0] : value);
      setCookie("tb-" + name, value);
      // An iPhone reads this link when the app is added to the Home Screen (app/main.py icon_file).
      var touch = name === "icon" && document.head.querySelector('link[rel="apple-touch-icon"]');
      if (touch) touch.setAttribute("href", "/static/icons/icon-180" + (value === "graphite" ? "" : "-" + value) + ".png");
      var android = name === "icon" && document.querySelector("[data-android-icon] a");
      if (android) android.setAttribute("href", android.getAttribute("href").replace(/style=\w+/, "style=" + value));
    }
    // The preset that matches every choice it sets is shown as the chosen one.
    function markPreset() {
      form.querySelectorAll("[data-preset]").forEach(function (button) {
        var matches = button.getAttribute("data-look").split(" ").every(function (pair) {
          var part = pair.split(":");
          return document.documentElement.getAttribute(part[0] === "theme" ? "data-tint" : "data-" + part[0]) === part[1];
        });
        button.setAttribute("aria-pressed", matches ? "true" : "false");
      });
    }
    function saved() {
      soft.cache = {};  // pages kept in memory were drawn for the old choice
      themeMetas();
      markPreset();
      if (status) status.textContent = "Saved on this device.";
      if (!sameKind(document.documentElement.getAttribute("data-style"))) {
        saveScroll();
        window.location.reload();
      }
    }
    form.addEventListener("change", function (event) {
      var input = event.target;
      if (!input || input.type !== "radio" || CHOICES.indexOf(input.name) < 0) return;
      choose(input.name, input.value);
      saved();
    });
    // A preset sets several choices in one tap, and Reset sets every choice back to its default;
    // without JavaScript both post like Save does.
    form.addEventListener("click", function (event) {
      var button = event.target.closest && event.target.closest("[data-preset], [data-reset]");
      if (!button) return;
      event.preventDefault();
      button.getAttribute("data-look").split(" ").forEach(function (pair) {
        var part = pair.split(":");
        var radio = form.querySelector('input[name="' + part[0] + '"][value="' + part[1] + '"]');
        if (radio) radio.checked = true;
        choose(part[0], part[1]);
      });
      saved();
    });
    markPreset();
  }

  /* 13. Copy buttons (the widget key): copy the field they name. Without a clipboard the
         button stays hidden and the field can still be selected and copied by hand. */
  function copyButtons() {
    if (!navigator.clipboard || !window.isSecureContext) return;
    document.querySelectorAll("[data-copy]").forEach(function (button) {
      var field = document.getElementById(button.getAttribute("data-copy"));
      if (!field) return;
      var status = button.closest(".field") && button.closest(".field").querySelector("[data-copy-status]");
      button.hidden = false;
      button.addEventListener("click", function () {
        navigator.clipboard.writeText(field.value).then(function () {
          button.textContent = "Copied";
          if (status) status.textContent = "Copied. It is shown only this once.";
        }, function () {
          field.select();
          if (status) status.textContent = "Could not copy. Select the key and copy it by hand.";
        });
      });
    });
  }

  /* 14. Page changes in place. A tap on a link inside the app fetches the next page (already
         on the press, before the finger lifts) and swaps it into this one: title, top bar, tabs
         and page area. The new page area fades and rises in and the tab pill slides across,
         animated here (transform and opacity only) rather than by a view transition: in WebKit,
         the iPhone's engine, a same-document view transition crashed the page in 5 of 12 swaps
         (scripts/check_browser.py, 2026-12-14), and 0 of 12 without one. No new document, so
         no blank frame, no stylesheet or script to read again, and the tab bar never blinks. Pages fetched in
         the last 30 seconds come from memory; while a page sits idle the other tabs are fetched
         ahead. Anything unusual is left to the browser as an ordinary page load: another site,
         a capture or a download, a page that reloads itself, a new version of the app, an error
         reaching the server. Forms are never swapped: sending one is an ordinary page load. */
  var soft = { on: false, cache: {}, inflight: {}, token: 0 };
  var FRESH_MS = 30 * 1000;
  var NOT_PAGES = /^\/(static\/|capture\/|admin\/backup|control\/trades\.csv|sw\.js|manifest\.json|favicon|widget\.json|apple-touch-icon|challenges\/\d+\/proof|pictures\/\d+\/(file|small)|films\/\d+\/(voice|video))/;

  function pageKey(url) { return url.pathname + url.search; }

  function softUrl(href) {
    var to;
    try { to = new URL(href, window.location.href); } catch (e) { return null; }
    if (to.origin !== window.location.origin || NOT_PAGES.test(to.pathname)) return null;
    return to;
  }

  function softLink(event) {
    if (event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return null;
    var link = event.target && event.target.closest && event.target.closest("a[href]");
    if (!link || link.target || link.hasAttribute("download") || link.hasAttribute("data-no-swap")) return null;
    return softUrl(link.href);
  }

  function softLoad(url, fresh) {
    var key = pageKey(url);
    var kept = soft.cache[key];
    if (!fresh && kept && Date.now() - kept.at < FRESH_MS) return Promise.resolve(kept);
    if (!fresh && soft.inflight[key]) return soft.inflight[key];
    var request = window.fetch(url.href, { credentials: "same-origin", headers: { "X-Page-Swap": "1" } })
      .then(function (response) {
        if ((response.headers.get("content-type") || "").indexOf("text/html") !== 0) throw new Error("not a page");
        return response.text().then(function (html) {
          var page = { at: Date.now(), html: html, url: response.url || url.href };
          if (response.ok && !response.redirected) soft.cache[key] = page;
          return page;
        });
      });
    soft.inflight[key] = request;
    request.then(function () { delete soft.inflight[key]; }, function () { delete soft.inflight[key]; });
    return request;
  }

  function saveScroll() {
    try {
      window.history.replaceState(Object.assign({}, window.history.state, { tbScroll: window.scrollY }), "");
    } catch (e) { /* history full or locked: the place on the page is simply not kept */ }
  }

  // Returns false when the page has to be loaded the ordinary way.
  function softShow(page, url, mode, options) {
    var doc = new window.DOMParser().parseFromString(page.html, "text/html");
    var sheet = doc.querySelector('link[rel="stylesheet"]');
    var mine = document.querySelector('link[rel="stylesheet"]');
    if (!doc.body || !sheet || !mine || sheet.getAttribute("href") !== mine.getAttribute("href")) return false;  // a new version
    if (doc.querySelector('meta[http-equiv="refresh"]')) return false;  // the page reloads itself: let it
    var landed = new URL(page.url, window.location.href);
    var address = landed.pathname + landed.search + (landed.hash || url.hash);
    if (mode === "push") {
      saveScroll();
      window.history.pushState({ tb: 1 }, "", address);
    } else if (mode === "replace") {
      window.history.replaceState({ tb: 1 }, "", address);
    }
    var top = options.keepScroll ? window.scrollY : (options.scroll || 0);
    var moving = mode !== "replace" && !lessMotion() && document.visibilityState === "visible";
    var pill = moving ? pillBox() : null;
    function update() {
      leavePage();
      document.title = doc.title;
      Array.prototype.slice.call(document.body.attributes).forEach(function (a) { document.body.removeAttribute(a.name); });
      Array.prototype.forEach.call(doc.body.attributes, function (a) { document.body.setAttribute(a.name, a.value); });
      document.body.replaceChildren.apply(document.body, Array.prototype.slice.call(doc.body.childNodes));
      var anchor = url.hash && document.getElementById(decodeURIComponent(url.hash.slice(1)));
      if (anchor && mode === "push") anchor.scrollIntoView();
      else window.scrollTo(0, top);
      setUpPage(true);
      if (mode === "push") announce(doc.title);
    }
    update();
    if (moving) settleIn(pill);
    return true;
  }

  /* A screen reader hears which page opened. Focus stays where it was: moved by script, WebKit
     draws the keyboard ring around the whole page area after a tap. */
  function announce(title) {
    var say = document.createElement("p");
    say.className = "sr";
    say.setAttribute("aria-live", "polite");
    document.body.appendChild(say);
    window.setTimeout(function () { say.textContent = String(title || "").split(" · ")[0] + " page"; }, 80);
  }

  function pillBox() {
    var ink = document.querySelector(".subnav [aria-current] .tab-ink");
    return ink ? ink.getBoundingClientRect() : null;
  }

  // The new page area fades and rises in; the tab pill slides from where it was to its new tab.
  function settleIn(before) {
    var main = document.querySelector("main");
    if (main && main.animate) {
      main.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],
                   { duration: 240, easing: "cubic-bezier(0.23, 1, 0.32, 1)" });  // --ease
    }
    var ink = document.querySelector(".subnav [aria-current] .tab-ink");
    if (!before || !ink || !ink.animate || !window.DOMMatrixReadOnly) return;
    var now = ink.getBoundingClientRect();
    if (!now.width || !before.width || Math.abs(before.top - now.top) > 24 || Math.abs(before.left - now.left) < 1) return;
    var style = window.getComputedStyle(ink).transform;
    var base = new window.DOMMatrixReadOnly(style && style !== "none" ? style : undefined);
    if (!base.is2D || base.a !== 1 || base.b !== 0 || base.c !== 0 || base.d !== 1) return;  // only a plain shift
    var left = now.left - base.e, top = now.top - base.f;  // the pill's own box, before its shift
    ink.animate([
      { transformOrigin: "0 0", transform: "translate(" + (before.left - left) + "px, " + (before.top - top) + "px) scale(" +
          (before.width / now.width) + ", " + (before.height / now.height) + ")" },
      { transformOrigin: "0 0", transform: "translate(" + base.e + "px, " + base.f + "px)" },
    ], { duration: 300, easing: "cubic-bezier(0.3, 0.8, 0.2, 1)" });
  }

  function softGo(url, mode, options) {
    options = options || {};
    var token = ++soft.token;
    barStart();
    function ordinary() {
      if (mode === "pop") window.location.reload();
      else if (mode === "replace") window.location.replace(url.href);
      else window.location.assign(url.href);
    }
    return softLoad(url, options.fresh).then(function (page) {
      if (token !== soft.token) return;  // another tap came after this one
      barStop();
      if (!softShow(page, url, mode, options)) ordinary();
    }, function () {
      if (token !== soft.token) return;
      barStop();
      ordinary();
    });
  }

  function warmTabs() {
    if (document.querySelector('meta[http-equiv="refresh"]')) return;  // this page reloads itself: no
    if (navigator.connection && navigator.connection.saveData) return;
    var later = window.requestIdleCallback || function (fn) { return window.setTimeout(fn, 800); };
    later(function () {
      if (document.visibilityState !== "visible") return;
      document.querySelectorAll(".subnav a[href]:not([aria-current])").forEach(function (link) {
        var url = softUrl(link.href);
        if (url) softLoad(url).catch(function () {});
      });
    });
  }

  function softNavigation() {
    soft.on = !!(window.fetch && window.DOMParser && window.history && window.history.pushState &&
                 document.body && document.body.replaceChildren && window.URL);
    if (!soft.on) return;
    window.history.scrollRestoration = "manual";
    var state = window.history.state;
    if (!state || !state.tb) window.history.replaceState(Object.assign({}, state, { tb: 1 }), "");
    else if (typeof state.tbScroll === "number") window.scrollTo(0, state.tbScroll);  // back to a page that was reloaded
    soft.current = pageKey(window.location);
    window.addEventListener("pagehide", saveScroll);
    // The press: start fetching before the finger lifts.
    document.addEventListener("pointerdown", function (event) {
      var url = softLink(event);
      if (url && pageKey(url) !== pageKey(window.location)) softLoad(url).catch(function () {});
    }, { passive: true });
    document.addEventListener("click", function (event) {
      var url = softLink(event);
      if (!url) return;
      if (pageKey(url) === pageKey(window.location)) {
        if (url.hash) return;  // a place on this page: the browser scrolls there
        event.preventDefault();
        // The tab you are on: back to the top, as a phone app does; at the top, fresh figures.
        if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: lessMotion() ? "auto" : "smooth" });
        else softGo(url, "replace", { fresh: true });
        return;
      }
      event.preventDefault();
      softGo(url, "push");
    });
    window.addEventListener("popstate", function (event) {
      var url = new URL(window.location.href);
      if (pageKey(url) === soft.current) return;  // only the #place changed
      softGo(url, "pop", { scroll: (event.state && event.state.tbScroll) || 0 });
    });
  }

  /* A page the browser prepared in advance (speculation rules) runs its script before it
     is shown. Wait until it is: a count-up nobody saw would mark the figure as seen. */
  /* 16. Submit a day (templates/submit.html). The chosen day is named under the strip. Chosen
         pictures show as tiles that can be removed one by one, checked for type, size and count
         before anything is sent. Sending shows real progress; if it fails, the pictures stay
         chosen and the reason shows above the button, so nothing has to be picked again.
         Without this script the form is an ordinary upload and the server checks the same. */
  var PICTURE_TYPES = /^(image|video)\//;
  var PICTURE_NAMES = /\.(png|jpe?g|heic|heif|webp|avif|mp4|mov|m4v)$/i;

  /* A player's "More figures" starts open on a wide screen, where the cards sit side by side. */
  function openWide() {
    if (!window.matchMedia || !window.matchMedia("(min-width: 1025px)").matches) return;
    document.querySelectorAll("details[data-open-wide]").forEach(function (box) { box.open = true; });
  }

  function submitDay() {
    var form = document.querySelector("form[data-upload]");
    if (!form) return;
    var picked = form.querySelector("[data-day-picked]");
    form.querySelectorAll('input[name="day"]').forEach(function (radio) {
      radio.addEventListener("change", function () {
        if (!picked || !radio.checked) return;
        picked.textContent = radio.getAttribute("data-day-name") + " \u00b7 ";
        var state = document.createElement("span");
        state.className = "dim";
        state.textContent = radio.getAttribute("data-day-state");
        picked.appendChild(state);
      });
    });
    var input = form.querySelector("input[data-pictures]");
    if (input) { pictureTiles(form, input); pasteAndDrop(form, input); }
    form.addEventListener("submit", function (event) {
      var button = event.submitter;
      if (!button || !button.hasAttribute("data-upload-button") || !window.XMLHttpRequest || !window.FormData) return;
      if (form.querySelector("[data-pics-error]:not([hidden])")) { event.preventDefault(); return; }
      event.preventDefault();
      sendWithProgress(form, button);
    });
  }

  function fileSize(bytes) {
    return bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + " KB" : (bytes / 1024 / 1024).toFixed(1) + " MB";
  }

  function pictureTiles(form, input) {
    var list = form.querySelector("[data-pics]");
    var error = form.querySelector("[data-pics-error]");
    var noTrades = form.querySelector("[data-no-trades]");
    var maxImages = parseInt(input.getAttribute("data-max-images"), 10) || 8;
    var maxBytes = (parseInt(input.getAttribute("data-max-mb"), 10) || 60) * 1024 * 1024;
    var urls = [], round = 0;

    /* Which of these the player sent before, asked by their fingerprint before anything is uploaded. */
    function sayKnown(files, tiles) {
      if (!window.crypto || !crypto.subtle || !window.fetch || !files.length) return;
      var turn = ++round;
      var small = files.filter(function (file) { return file.size <= 25 * 1024 * 1024; });
      Promise.all(small.map(function (file) {
        return file.arrayBuffer().then(function (data) { return crypto.subtle.digest("SHA-256", data); }).then(function (hash) {
          return Array.prototype.map.call(new Uint8Array(hash), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
        });
      })).then(function (hashes) {
        var who = form.querySelector("[name=player_id]");
        return fetch("/pictures/known", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hashes: hashes, player: who ? parseInt(who.value, 10) : 0 }) })
          .then(function (answer) { return answer.ok ? answer.json() : { known: {} }; })
          .then(function (found) {
            if (turn !== round) return;
            hashes.forEach(function (hash, i) {
              var it = found.known[hash];
              if (!it) return;
              var tile = tiles[files.indexOf(small[i])];
              var badge = document.createElement("span");
              badge.className = "pic-known";
              badge.textContent = it.state === "saved" ? "Saved already" : "Sent before";
              badge.title = it.words;
              tile.appendChild(badge);
            });
          });
      }).catch(function () { /* only a hint: the server recognises them again anyway */ });
    }

    function problems(files) {
      var found = [], images = 0, total = 0;
      files.forEach(function (file) {
        total += file.size;
        if (!PICTURE_TYPES.test(file.type) && !PICTURE_NAMES.test(file.name)) {
          found.push(file.name + " is not a picture or a screen recording.");
        }
        if (/^image\//.test(file.type) || /\.(png|jpe?g|heic|heif|webp|avif)$/i.test(file.name)) images += 1;
      });
      if (images > maxImages) found.push("That is " + images + " pictures; up to " + maxImages + " go in one upload. Remove " + (images - maxImages) + ".");
      if (total > maxBytes) found.push("Together these are " + fileSize(total) + "; one upload takes up to " + fileSize(maxBytes) + ".");
      return found;
    }

    function render() {
      urls.forEach(function (url) { URL.revokeObjectURL(url); });
      urls = [];
      list.textContent = "";
      var files = Array.prototype.slice.call(input.files || []);
      var tiles = [];
      files.forEach(function (file, index) {
        var tile = document.createElement("li");
        tile.className = "pic";
        if (/^image\/(png|jpeg|webp|gif)$/.test(file.type)) {
          var img = document.createElement("img");
          var url = URL.createObjectURL(file);
          urls.push(url);
          img.src = url;
          img.alt = "";
          img.decoding = "async";
          tile.appendChild(img);
        } else {
          var kind = document.createElement("span");
          kind.className = "pic-video";
          kind.textContent = /^video\//.test(file.type) ? "Recording" : "Picture";
          tile.appendChild(kind);
        }
        var caption = document.createElement("span");
        caption.className = "pic-size";
        caption.textContent = fileSize(file.size);
        tile.appendChild(caption);
        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "pic-remove";
        remove.setAttribute("aria-label", "Remove " + file.name);
        remove.textContent = "\u00d7";
        remove.addEventListener("click", function () { removeAt(index); });
        tile.appendChild(remove);
        list.appendChild(tile);
        tiles.push(tile);
      });
      sayKnown(files, tiles);
      list.hidden = files.length === 0;
      var found = problems(files);
      error.textContent = found.join(" ");
      error.hidden = found.length === 0;
      input.setAttribute("aria-invalid", found.length ? "true" : "false");
      if (noTrades) noTrades.hidden = files.length > 0;
    }

    function removeAt(index) {
      if (!window.DataTransfer) return;
      var keep = new DataTransfer();
      Array.prototype.forEach.call(input.files, function (file, i) { if (i !== index) keep.items.add(file); });
      input.files = keep.files;
      render();
      input.focus();
    }

    input.addEventListener("change", render);
    render();
  }

  /* A screenshot pasted from the clipboard, or files dropped on the form, join the ones already chosen. */
  function pasteAndDrop(form, input) {
    if (!window.DataTransfer) return;
    var place = form.querySelector("[data-drop]");
    var hint = form.querySelector("[data-drop-hint]");
    if (hint && window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches) hint.hidden = false;

    function add(files) {
      var all = new DataTransfer();
      Array.prototype.forEach.call(input.files, function (file) { all.items.add(file); });
      Array.prototype.forEach.call(files, function (file) { all.items.add(file); });
      input.files = all.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
    function pictures(data) {
      return Array.prototype.filter.call((data && data.files) || [], function (file) {
        return PICTURE_TYPES.test(file.type) || PICTURE_NAMES.test(file.name);
      });
    }
    form.addEventListener("dragover", function (event) {
      if (!event.dataTransfer || Array.prototype.indexOf.call(event.dataTransfer.types, "Files") < 0) return;
      event.preventDefault();
      place.classList.add("is-over");
    });
    form.addEventListener("dragleave", function (event) {
      if (!form.contains(event.relatedTarget)) place.classList.remove("is-over");
    });
    form.addEventListener("drop", function (event) {
      var files = pictures(event.dataTransfer);
      place.classList.remove("is-over");
      if (!files.length) return;
      event.preventDefault();
      add(files);
    });
    /* The listener sits on the page, so it leaves with the form when another page is swapped in. */
    function pasted(event) {
      if (!document.contains(form)) { document.removeEventListener("paste", pasted); return; }
      var files = pictures(event.clipboardData);
      if (!files.length) return;
      event.preventDefault();
      add(files);
    }
    document.addEventListener("paste", pasted);
  }

  function sendWithProgress(form, button) {
    var box = form.querySelector("[data-upload-progress]");
    var bar = box && box.querySelector("[role=progressbar]");
    var fill = box && box.querySelector(".upload-fill");
    var text = box && box.querySelector("[data-upload-text]");
    var old = document.querySelector("[data-upload-errors]");
    if (old) old.remove();
    function show(fraction, words) {
      if (!box) return;
      box.hidden = false;
      var percent = Math.round(fraction * 100);
      bar.setAttribute("aria-valuenow", String(percent));
      fill.style.transform = "scaleX(" + fraction + ")";
      text.textContent = words;
    }
    function failed(message, html) {
      if (box) box.hidden = true;
      button.textContent = button.getAttribute("data-idle") || button.textContent;
      button.removeAttribute("data-idle");
      button.disabled = false;
      var notice = null;
      if (html) {
        var page = new DOMParser().parseFromString(html, "text/html");
        notice = page.querySelector("[data-upload-errors]");
        if (notice) {
          var hint = notice.querySelector("p.dim");
          if (hint) hint.textContent = "Your pictures are still chosen: fix the above and press Send again.";
        }
      }
      if (!notice) {
        notice = document.createElement("div");
        notice.className = "notice notice-error";
        notice.setAttribute("data-upload-errors", "");
        var p = document.createElement("p");
        p.textContent = message;
        notice.appendChild(p);
      }
      notice.setAttribute("role", "alert");
      form.parentNode.insertBefore(notice, form);
      notice.scrollIntoView({ block: "center", behavior: lessMotion() ? "auto" : "smooth" });
    }
    var request = new XMLHttpRequest();
    request.open("POST", form.action);
    request.upload.addEventListener("progress", function (event) {
      if (event.lengthComputable) show(event.loaded / event.total, event.loaded < event.total
        ? "Uploading " + fileSize(event.loaded) + " of " + fileSize(event.total)
        : "Uploaded. Opening the reading page\u2026");
    });
    request.addEventListener("load", function () {
      var to = request.responseURL ? new URL(request.responseURL) : null;
      if (request.status >= 200 && request.status < 300 && to && to.pathname !== "/submit") {
        show(1, "Uploaded. Opening the reading page\u2026");
        window.location.assign(to.href);
      } else if (request.status >= 400 && request.status < 500) {
        failed("Nothing was sent.", request.responseText);
      } else {
        failed("The server could not take the upload (error " + request.status + "). Nothing was sent; your pictures are still chosen. Try again in a minute.");
      }
    });
    request.addEventListener("error", function () {
      failed("The upload did not reach the server. Check your connection; your pictures are still chosen, so press Send again.");
    });
    request.addEventListener("timeout", function () {
      failed("The upload took too long and stopped. Your pictures are still chosen: press Send again, or send fewer at a time.");
    });
    request.timeout = 5 * 60 * 1000;
    show(0, "Starting the upload\u2026");
    request.send(new FormData(form));
  }

  /* 15. Alerts (templates/alerts.html, app/push.py). Turning them on takes a tap, when the
         browser asks for permission; the subscription it makes goes to the server, which then
         sends alerts through the browser's own push service, even with the app closed. */
  function keyBytes(text) {
    var base = text.replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(base + "===".slice((base.length + 3) % 4));
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }

  function postJson(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }

  // After a tap turns alerts on or off: the page again, so its device count and test button follow.
  function alertsAgain(note) {
    var path = "/alerts?note=" + note;
    if (soft.on) softGo(new URL(path, window.location.href), "replace", { fresh: true });
    else window.location.replace(path);
  }

  function alertControls() {
    var box = document.querySelector("[data-push]");
    if (!box || box.hasAttribute("data-push-ready")) return;
    box.setAttribute("data-push-ready", "");
    var state = box.querySelector("[data-push-state]");
    var on = box.querySelector("[data-push-on]");
    var off = box.querySelector("[data-push-off]");
    var hint = box.querySelector("[data-push-hint]");
    function show(mode) {
      box.setAttribute("data-push-mode", mode);
      state.textContent = state.getAttribute("data-text-" + mode) || "";
      on.hidden = mode !== "off" && mode !== "failed";
      off.hidden = mode !== "on";
      if (hint) hint.hidden = on.hidden;
    }
    var standalone = navigator.standalone === true
      || (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      show(/iPhone|iPad|iPod/.test(navigator.userAgent) && !standalone ? "ios" : "unsupported");
      return;
    }
    if (Notification.permission === "denied") { show("blocked"); return; }
    var ready = navigator.serviceWorker.ready;
    ready.then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (!sub) { show("off"); return; }
      show("on");
      // Tell the server again: it may have dropped it, or another player had this device before.
      postJson("/alerts/subscribe", sub.toJSON()).catch(function () {});
    }, function () { show("unsupported"); });

    on.addEventListener("click", function () {
      on.disabled = true;
      Promise.resolve(Notification.requestPermission()).then(function (permission) {
        if (permission !== "granted") { show(permission === "denied" ? "blocked" : "off"); return null; }
        return ready.then(function (reg) {
          var options = { userVisibleOnly: true, applicationServerKey: keyBytes(box.getAttribute("data-push-key")) };
          return reg.pushManager.subscribe(options).catch(function () {
            // One made earlier with another key stands in the way: drop it and subscribe again.
            return reg.pushManager.getSubscription().then(function (old) {
              return (old ? old.unsubscribe() : Promise.resolve()).then(function () {
                return reg.pushManager.subscribe(options);
              });
            });
          });
        }).then(function (sub) {
          return postJson("/alerts/subscribe", sub.toJSON()).then(function (res) {
            show(res.ok ? "on" : "failed");
            if (res.ok) alertsAgain("on");
          });
        });
      }).catch(function () { show("failed"); }).then(function () { on.disabled = false; });
    });

    off.addEventListener("click", function () {
      off.disabled = true;
      ready.then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
        if (!sub) return null;
        var endpoint = sub.endpoint;
        return sub.unsubscribe().then(function () { return postJson("/alerts/unsubscribe", { endpoint: endpoint }); });
      }).then(function () { show("off"); alertsAgain("off"); }, function () { show("on"); })
        .then(function () { off.disabled = false; });
    });
  }

  /* Opening the app counts as reading its alerts: the number on the icon goes, and so do the
     alerts still in the notification shade. */
  function alertsRead() {
    if (document.visibilityState === "hidden") return;
    if (navigator.clearAppBadge) navigator.clearAppBadge().catch(function () {});
    if ("serviceWorker" in navigator && navigator.serviceWorker.controller) {
      navigator.serviceWorker.ready.then(function (reg) {
        return reg.getNotifications ? reg.getNotifications() : [];
      }).then(function (shown) {
        shown.forEach(function (alert) { alert.close(); });
      }).catch(function () {});
    }
  }

  function whenShown(start) {
    if (document.prerendering) document.addEventListener("prerenderingchange", start, { once: true });
    else start();
  }

  /* What each page sets up: on the first load, and again after every page swapped in. */
  // ---- Challenge pages ----------------------------------------------------------------------

  // A finished challenge, or one the trades already meet, opens as a sheet over the page. Closing
  // it with Esc or a tap outside counts as "seen", so it does not come back on the next page.
  function challengeSheet() {
    if (document.querySelector("dialog[data-stage][data-due]")) return;  // the introduction comes first
    var sheet = document.querySelector("dialog.vote-sheet") || document.querySelector("dialog[data-sheet]");
    if (!sheet || !sheet.showModal || sheet.open) return;
    var away = sheet.getAttribute("data-away"), later = sheet.getAttribute("data-later"), answered = false;
    var must = sheet.hasAttribute("data-must");  // the weekly vote, when the admin wants an answer from everyone
    try { if (later && Number(localStorage.getItem("tb-later-" + later)) > Date.now()) return; } catch (e) {}
    function putAway() {
      if (answered) return;
      answered = true;
      if (later) { try { localStorage.setItem("tb-later-" + later, String(Date.now() + 12 * 3600 * 1000)); } catch (e) {} }
      if (!away) return;
      var body = new URLSearchParams();
      if (/found$/.test(away)) body.set("do", "hide");
      fetch(away, { method: "POST", body: body, credentials: "same-origin", redirect: "manual", keepalive: true }).catch(function () {});
    }
    sheet.addEventListener("cancel", function (event) { if (must) event.preventDefault(); else putAway(); });
    var close = sheet.querySelector("[data-close]");
    if (close) close.addEventListener("click", function () { putAway(); sheet.close(); });
    sheet.addEventListener("submit", function () { answered = true; });
    sheet.addEventListener("click", function (event) {
      if (event.target !== sheet || must) return;  // the backdrop belongs to the dialog itself
      putAway();
      sheet.close();
    });
    sheet.showModal();
  }

  // A film (static/film.js) is brought in only where one is. `data-due` opens it over the page;
  // otherwise it waits for a tap, and plays in that same tap, so a phone allows the sound.
  function films() {
    var stage = document.querySelector("dialog[data-stage]");
    if (!stage || !stage.showModal || !stage.animate) return;
    var waiting = 0;
    function bring(tag, name, address, kind) {
      if (document.querySelector(tag + "[data-film-part]")) return;
      var part = document.createElement(tag);
      part.setAttribute("data-film-part", "");
      if (kind) part.rel = kind;
      part[name] = address;
      waiting += 1;
      part.addEventListener("load", function () { waiting -= 1; if (!waiting) ready(); });
      document.head.appendChild(part);
    }
    function ready() {
      if (!document.body.contains(stage) || !window.tbFilm) return;
      var film = window.tbFilm(stage);
      if (stage.hasAttribute("data-due")) film.open(false);
      document.querySelectorAll("[data-film-open], [data-film-play]").forEach(function (button) {
        button.addEventListener("click", function () {
          var sheet = button.closest("dialog[data-sheet]");
          if (sheet) sheet.close();
          film.open(true);
        });
      });
    }
    bring("link", "href", stage.getAttribute("data-css"), "stylesheet");
    bring("script", "src", stage.getAttribute("data-js"));
    if (!waiting) ready();
  }

  /* The firm search answers in place: typing, a choice or a keyword asks the server for the same
     page with that choice and only the part below the form is changed, so the words, the
     scroll position and the ticked plans stay. Without scripts the form and the links do it. */
  function firmFinder() {
    var form = document.querySelector("[data-finder]");
    var live = document.querySelector("[data-finder-live]");
    if (!form || !live || !window.fetch || !window.DOMParser || !window.URLSearchParams) return;
    var box = form.querySelector("[name=q]"), wait = null, turn = 0;
    form.querySelector("[data-finder-go]").hidden = true;

    function ask(address, push, then) {
      var mine = ++turn;
      live.setAttribute("aria-busy", "true");
      window.fetch(address, { credentials: "same-origin", headers: { "X-Page-Swap": "1" } }).then(function (response) {
        if (!response.ok || response.redirected) throw new Error("not the list");
        return response.text();
      }).then(function (html) {
        if (mine !== turn || !document.body.contains(live)) return;  // a later choice is on its way
        var doc = new window.DOMParser().parseFromString(html, "text/html");
        var next = doc.querySelector("[data-finder-live]"), nextForm = doc.querySelector("[data-finder]");
        if (!next || !nextForm) throw new Error("not the list");
        var open = Array.prototype.map.call(live.querySelectorAll("details[data-keep][open]"), function (d) { return d.getAttribute("data-keep"); });
        live.innerHTML = next.innerHTML;
        live.removeAttribute("aria-busy");
        open.forEach(function (name) {
          var box = live.querySelector('details[data-keep="' + name + '"]');
          if (box) box.open = true;
        });
        form.querySelectorAll("input[type=hidden]").forEach(function (input) { input.remove(); });
        nextForm.querySelectorAll("input[type=hidden]").forEach(function (input) { form.appendChild(document.importNode(input, true)); });
        form.querySelectorAll("select").forEach(function (select) {
          var other = nextForm.querySelector('[name="' + select.name + '"]');
          if (other) select.value = other.value;
        });
        if (document.activeElement !== box) box.value = nextForm.querySelector("[name=q]").value;
        window.history[push ? "pushState" : "replaceState"]({ tb: 1 }, "", address);
        soft.current = pageKey(window.location);
        document.dispatchEvent(new CustomEvent("tb-firms"));
        if (then) then();
      }).catch(function () { if (mine === turn) window.location.href = address; });
    }

    function address() {
      var pairs = [];
      new window.FormData(form).forEach(function (value, key) { if (String(value).trim()) pairs.push([key, String(value).trim()]); });
      var words = new window.URLSearchParams(pairs).toString();
      return form.getAttribute("action") + (words ? "?" + words : "");
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      window.clearTimeout(wait);
      box.blur();  // the keyboard goes, the answers show
      ask(address(), true);
    });
    form.querySelectorAll("select").forEach(function (select) {
      select.addEventListener("change", function () { ask(address(), true); });
    });
    box.addEventListener("input", function () {
      window.clearTimeout(wait);
      wait = window.setTimeout(function () { ask(address(), false); }, 260);
    });
    live.addEventListener("click", function (event) {
      if (event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var link = event.target.closest("a[data-live]");
      if (!link) return;
      event.preventDefault();
      if (link.getAttribute("aria-disabled")) return;
      var goal = link.getAttribute("data-live");
      ask(link.href.split("#")[0], true, goal ? function () {
        var part = document.getElementById(goal);
        if (part) part.scrollIntoView({ block: "start", behavior: lessMotion() ? "auto" : "smooth" });
      } : null);
    });
  }

  // Two to four plans ticked: the Compare button says how many and stays in reach. Ticks outlive a new search.
  function compareBar() {
    var form = document.querySelector("[data-compare]");
    if (!form) return;
    var bar = form.querySelector("[data-compare-bar]"), most = Number(form.getAttribute("data-most"));
    if (!bar) return;
    var go = bar.querySelector("[data-compare-go]"), hint = bar.querySelector("[data-compare-hint]"), first = hint.textContent;
    var picked = [];  // [value, name] in the order they were ticked
    function boxes() { return Array.prototype.slice.call(document.querySelectorAll('input[type=checkbox][name=pick]')); }
    function has(value) { return picked.some(function (item) { return item[0] === value; }); }
    function update() {
      var here = {};
      form.querySelectorAll("input[type=hidden]").forEach(function (input) { input.remove(); });
      boxes().forEach(function (box) {
        here[box.value] = true;
        box.checked = has(box.value);
        box.disabled = !box.checked && picked.length >= most;
      });
      picked.forEach(function (item) {  // ticked, and not in the list now on the page
        if (here[item[0]]) return;
        var input = document.createElement("input");
        input.type = "hidden"; input.name = "pick"; input.value = item[0];
        form.appendChild(input);
      });
      go.disabled = picked.length < 2;
      go.textContent = picked.length > 1 ? "Compare " + picked.length : "Compare";
      hint.textContent = picked.length ? picked.map(function (item) { return item[1]; }).join(", ") + (picked.length === 1 ? ". Tick one more." : "") : first;
      bar.classList.toggle("is-ready", picked.length > 0);
    }
    function take(box) {
      picked = picked.filter(function (item) { return item[0] !== box.value; });
      if (box.checked && picked.length < most) picked.push([box.value, box.getAttribute("data-name") || box.value]);
    }
    boxes().forEach(function (box) { if (box.checked) take(box); });
    document.addEventListener("change", function onTick(event) {
      if (!document.body.contains(form)) { document.removeEventListener("change", onTick); return; }
      if (event.target.name !== "pick" || event.target.type !== "checkbox") return;
      take(event.target);
      update();
    });
    document.addEventListener("tb-firms", function onList() {
      if (document.body.contains(form)) update();
      else document.removeEventListener("tb-firms", onList);
    });
    update();
  }

  /* 17. The trade breakdown: what is unfolded on one player's panel is unfolded on all of them,
         and stays that way on this device (app/main.py report_parts draws the page from it). */
  function reportParts() {
    var level = document.querySelector("[data-report-level]");
    if (!level) return;
    var all = Array.prototype.slice.call(document.querySelectorAll("[data-part]"));
    function word(part) { return part.getAttribute("data-part"); }
    function isOn(part) { return part.tagName === "INPUT" ? part.checked : part.open; }
    function put(part, on) { part[part.tagName === "INPUT" ? "checked" : "open"] = on; }
    function settle() {
      var here = all.map(word), on = all.filter(isOn).map(word);
      level.querySelector('[data-level="key"]').setAttribute("aria-pressed", String(!on.length));
      level.querySelector('[data-level="all"]').setAttribute("aria-pressed", String(on.length === all.length));
      return [here, on];
    }
    function keep() {
      var now = settle(), before = (/(?:^|; )tb-report=([a-z.]*)/.exec(document.cookie) || ["", ""])[1].split(".");
      // a part this page has no use for (stops, in a week without one) keeps the choice made elsewhere
      var names = before.filter(function (name) { return name && now[0].indexOf(name) < 0; }).concat(now[1]);
      keepCookie("tb-report", names.filter(function (name, i) { return names.indexOf(name) === i; }).join("."));
      soft.cache = {};
    }
    all.forEach(function (part) {  // setting the others makes each say so in turn, and by then all agree
      part.addEventListener(part.tagName === "INPUT" ? "change" : "toggle", function () {
        all.forEach(function (other) { if (word(other) === word(part)) put(other, isOn(part)); });
        keep();
      });
    });
    level.addEventListener("click", function (event) {
      var button = event.target.closest("[data-level]");
      if (!button) return;
      all.forEach(function (part) { put(part, button.getAttribute("data-level") === "all"); });
      keep();
    });
    level.hidden = false;
    settle();
  }

  /* 18. Admin (templates/admin.html): the box that finds a control by name. Every word typed has
         to be in a control's name, its state or its other names; a group with none left steps aside,
         one with a find unfolds, and all fold back as they were when the box is empty. Enter opens the first one. Without this script the box stays hidden and the page is whole. */
  function controlFinder() {
    var find = document.querySelector("[data-control-find]");
    if (!find) return;
    var box = find.querySelector("input"), none = document.querySelector("[data-control-none]");
    var lists = Array.prototype.slice.call(document.querySelectorAll("[data-find-in]"));
    var was = lists.map(function (list) { return list.open; });
    find.hidden = false;
    function left(list) { return list.querySelectorAll("li[data-find]:not([hidden])"); }
    box.addEventListener("input", function () {
      var words = box.value.toLowerCase().split(/\s+/).filter(Boolean), any = false;
      lists.forEach(function (list, i) {
        list.querySelectorAll("li[data-find]").forEach(function (row) {
          var names = row.getAttribute("data-find");
          row.hidden = !words.every(function (word) { return names.indexOf(word) >= 0; });
        });
        list.hidden = !left(list).length;
        any = any || !list.hidden;
        if (list.tagName === "DETAILS") list.open = words.length ? !list.hidden : was[i];
      });
      none.hidden = any;
    });
    box.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || !box.value.trim()) return;
      var list = lists.filter(function (one) { return !one.hidden; })[0], row = list && left(list)[0];
      if (!row) return;
      event.preventDefault();
      var part = row.querySelector("details");
      if (!part) { row.querySelector("a").click(); return; }
      part.open = true;
      part.querySelector("summary").focus();
    });
  }

  // A choice that is the whole form (Compare's pickers): it goes at once, no button to press.
  function autoForms() {
    document.querySelectorAll("form[data-auto]").forEach(function (form) {
      var go = form.querySelector("[data-auto-go]");
      if (go) go.hidden = true;
      form.addEventListener("change", function () { form.submit(); });
    });
  }

  // The desk's own script (static/desk.js) comes with every page in LARP; in the other styles a
  // board brings it, so no other page pays for it.
  function deskScript() {
    if (window.tbDesk) { window.tbDesk(); return; }
    var board = document.querySelector("[data-board][data-js]");
    if (!board || document.querySelector("script[data-desk-part]")) return;
    var part = document.createElement("script");
    part.setAttribute("data-desk-part", "");
    part.src = board.getAttribute("data-js");
    part.addEventListener("load", function () { if (window.tbDesk) window.tbDesk(); });
    document.head.appendChild(part);
  }

  document.addEventListener("tb-film", function () { soft.cache = {}; });  // pages kept in memory still held the film
  document.addEventListener("tb-board", function () { soft.cache = {}; });  // or the board before a change

  function setUpPage(swapped) {
    if (swapped) {
      shownAt = Date.now();
      soft.current = pageKey(window.location);
      barOnPage();
    }
    appearanceControls();
    whenShown(countUp);
    countdown();
    appOnPhone();
    confirmTable();
    rememberPlayer();
    submitDay();
    openWide();
    installGuide();
    copyButtons();
    alertControls();
    challengeSheet();
    films();
    firmFinder();
    compareBar();
    reportParts();
    controlFinder();
    autoForms();
    if (soft.on) warmTabs();
    deskScript();
  }

  glassFor();  // before the first paint of a slow page, not after it
  document.addEventListener("DOMContentLoaded", function () {
    // iOS applies :active (the tap feedback in app.css) only once a touch listener exists.
    document.addEventListener("touchstart", function () {}, { passive: true });
    softNavigation();  // before the bar's own click listener, which leaves swapped links alone
    navFeedback();
    cleanPageSwap();
    busyButtons();
    tapTips();
    registerWorker();
    alertsRead();
    document.addEventListener("visibilitychange", alertsRead);
    whenShown(freshOnReturn);  // its minute away counts from when the page was shown
    pressRipple();
    setUpPage(false);
  });
})();
