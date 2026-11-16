/* TradeBattle client script. No dependencies, no build step.
   1 count-up of the return figures · 2 countdown to Sunday close
   3 confirmation table · 4 service worker registration */
(function () {
  "use strict";

  var MINUS = "−";

  /* 1. The big return figures count up from 0 once, about 600ms.
        Skipped entirely when the user prefers reduced motion. */
  function signedPercent(value) {
    var rounded = Math.round(value * 100) / 100;
    var sign = rounded > 0 ? "+" : rounded < 0 ? MINUS : "";
    return sign + Math.abs(rounded).toFixed(2) + "%";
  }

  function countUp() {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    document.querySelectorAll("[data-countup]").forEach(function (el) {
      var target = parseFloat(el.getAttribute("data-countup"));
      if (!isFinite(target) || target === 0) return;
      var finalText = el.textContent;  // the server-rendered figure is authoritative
      var started = null;
      el.textContent = signedPercent(0);
      function frame(now) {
        if (started === null) started = now;
        var progress = Math.min((now - started) / 600, 1);
        var eased = 1 - Math.pow(1 - progress, 3);
        if (progress < 1) {
          el.textContent = signedPercent(target * eased);
          window.requestAnimationFrame(frame);
        } else {
          el.textContent = finalText;
        }
      }
      window.requestAnimationFrame(frame);
    });
  }

  /* 2. Countdown to the end of the week. */
  function countdown() {
    var el = document.querySelector("[data-close]");
    if (!el) return;
    var close = Date.parse(el.getAttribute("data-close"));
    if (isNaN(close)) return;
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function tick() {
      var minutes = Math.floor((close - Date.now()) / 60000);
      if (minutes < 0) { el.textContent = "closed"; return; }
      var days = Math.floor(minutes / 1440);
      var hours = Math.floor((minutes % 1440) / 60);
      el.textContent = days + "d " + pad(hours) + "h " + pad(minutes % 60) + "m";
    }
    tick();
    window.setInterval(tick, 30000);
  }

  /* 3. Confirmation table: flagged cells must each be confirmed or corrected
        before the week can be saved. The server enforces the same rule. */
  function confirmTable() {
    var form = document.querySelector("[data-confirm-form]");
    if (!form) return;
    var submit = form.querySelector("[data-submit]");
    var hint = form.querySelector("[data-submit-hint]");
    var counter = document.querySelector("[data-flag-count]");
    var body = form.querySelector("[data-rows]");
    var nextNew = parseInt(form.getAttribute("data-next-new"), 10) || 0;

    function pending() {
      var left = 0;
      form.querySelectorAll("[data-ok]").forEach(function (box) {
        var row = box.closest("tr");
        var deleted = row && row.classList.contains("is-deleted");
        box.required = !deleted;
        if (!deleted && !box.checked) left += 1;
        var cell = box.closest(".cell");
        if (cell) cell.classList.toggle("is-ok", box.checked);
      });
      return left;
    }

    function refresh() {
      var left = pending();
      submit.disabled = left > 0;
      var text = left + (left === 1 ? " cell" : " cells") + " to confirm";
      if (hint) hint.textContent = left > 0 ? text + " before saving" : "";
      if (counter) counter.textContent = text;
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

    refresh();
  }

  /* 4. Service worker: caches the stylesheet, fonts and icons only. */
  function registerWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(function () { /* offline shell is optional */ });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    countUp();
    countdown();
    confirmTable();
    registerWorker();
  });
})();
