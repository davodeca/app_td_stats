/* TradeBattle client script. No dependencies, no build step. Every page works without it.
   1 count-up of the return figures · 2 countdown to Sunday close
   3 confirmation table · 4 busy buttons · 5 remembered player
   6 tap-to-read explanations · 7 service worker registration
   8 fresh figures when the app comes back to the front · 9 press ripple on buttons */
(function () {
  "use strict";

  var MINUS = "−";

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
    var still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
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

  /* 2. Countdown to the end of the week. Same format as present.countdown(). */
  function countdown() {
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
        return;
      }
      var days = Math.floor(minutes / 1440);
      var hours = Math.floor((minutes % 1440) / 60);
      var mins = pad(minutes % 60) + "m";
      el.textContent = days > 0 ? days + "d " + pad(hours) + "h" : hours > 0 ? hours + "h " + mins : mins;
    }
    tick();
    window.setInterval(tick, 30000);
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

    function refresh() {
      var total = 0, left = 0;
      form.querySelectorAll("[data-ok]").forEach(function (box) {
        var row = box.closest("tr");
        var deleted = row && row.classList.contains("is-deleted");
        box.required = !deleted;
        if (!deleted) {
          total += 1;
          if (!box.checked) left += 1;
        }
        var cell = box.closest(".cell");
        if (cell) cell.classList.toggle("is-ok", box.checked);
      });
      submit.disabled = left > 0;
      if (hint) hint.textContent = left > 0 ? "Confirm the flagged cells to save." : "";
      if (counter) counter.textContent = flagSummary(total, left);
    }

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
        cell.querySelector("[data-ok]").checked = true;
        refresh();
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

    window.addEventListener("pageshow", refresh);
    refresh();
  }

  /* 4. Buttons that start something slow (an upload, a model call) say so and
        cannot be pressed twice. Coming back with the Back button resets them. */
  function busyButtons() {
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var button = event.submitter || form.querySelector("[data-busy]");
      if (!button || !button.hasAttribute("data-busy") || button.hasAttribute("data-label")) return;
      button.setAttribute("data-label", button.textContent);
      button.textContent = button.getAttribute("data-busy");
      window.setTimeout(function () { button.disabled = true; }, 0);  // after the browser has taken the submission
    });
    window.addEventListener("pageshow", function () {
      document.querySelectorAll("[data-label]").forEach(function (button) {
        button.textContent = button.getAttribute("data-label");
        button.removeAttribute("data-label");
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
  function freshOnReturn() {
    if (!document.body.hasAttribute("data-live")) return;
    var STALE_MS = 60 * 1000;
    var loadedAt = Date.now();
    var hiddenAt = null;
    var submitting = false;  // a form on its way (Generate review) must not be cut short
    function reload() {
      if (submitting) return;
      // A one-off message in the query (?saved=1) is not worth showing again.
      if (window.location.search) window.location.replace(window.location.pathname + window.location.hash);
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
      if (Date.now() - loadedAt > STALE_MS) reload();
    });
  }

  /* 9. A press on a button sends a ripple out from the finger or the pointer.
        Decoration only: the button works the same without it. */
  function pressRipple() {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    document.addEventListener("pointerdown", function (event) {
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
    window.addEventListener("appinstalled", function () {
      button.hidden = true;
      done.hidden = false;
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    // iOS applies :active (the tap feedback in app.css) only once a touch listener exists.
    document.addEventListener("touchstart", function () {}, { passive: true });
    countUp();
    countdown();
    confirmTable();
    busyButtons();
    rememberPlayer();
    tapTips();
    registerWorker();
    freshOnReturn();
    pressRipple();
    installGuide();
  });
})();
