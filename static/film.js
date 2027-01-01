/* The films (app/films.py): the introduction and the short ones about new features.

   One clock drives everything. A scene is drawn from its words and one drawing of
   static/films/art.svg, and every movement is an animation that is never started, only set to the
   film's time, so pausing, going back and one exact picture at any moment come for free. The
   sound runs on the same clock: the narrator line by line over one continuous piece of music
   (film.track), or over three loops on top of each other, turned up and down with the scenes, and
   the drop where the cuts begin. Without sound (not
   allowed, not there, turned off) the words in the pictures say it alone. */
(function () {
  "use strict";
  var LOOP = 15, LOOP_IN = 0.15;  // scripts/make_film_music.py: a round of the music, and where inside the file it starts
  var MOVE = 0.42;  // seconds a scene takes to come in
  var EASE = "cubic-bezier(.72, 0, .16, 1)", OUT = "cubic-bezier(.16, 1, .3, 1)";
  var LEVELS = { 1: [0.9, 0, 0], 2: [0.75, 0.75, 0], 3: [0.55, 0.7, 0.62], 4: [0, 0, 0] };
  var SPOKEN = 0.34, UNDER = 0.3;  // the music steps back while the narrator speaks: the loops, the one piece
  var COMES = [["0 100%", "0 -22%"], ["100% 0", "-22% 0"], ["0 -100%", "0 22%"], ["-100% 0", "22% 0"]];
  var ICONS = { pause: "M8 5v14M16 5v14", play: "M8 5l11 7-11 7z" };
  var art = null;

  function reduced() {
    return document.documentElement.getAttribute("data-motion") === "reduced"
      || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function drawings(address) {
    if (!art) {
      art = fetch(address, { credentials: "same-origin" }).then(function (r) { return r.text(); }).then(function (text) {
        return new DOMParser().parseFromString(text, "image/svg+xml");
      });
      art.catch(function () { art = null; });
    }
    return art;
  }

  function drawing(doc, name) {
    var group = doc && name && doc.getElementById(name);
    if (!group) return null;
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 400 400");
    svg.setAttribute("class", "film-art");
    svg.setAttribute("aria-hidden", "true");
    svg.appendChild(document.importNode(group, true));
    svg.firstChild.removeAttribute("id");
    return svg;
  }

  // What a part of a drawing does, from its data-m. `long` is the scene's length in seconds.
  function moves(part, long) {
    var deg = part.getAttribute("data-deg") || 90;
    switch (part.getAttribute("data-m")) {
      case "turn": return [[{ transform: "rotate(0deg)" }, { transform: "rotate(" + deg + "deg)" }], long, "linear"];
      case "rise": return [[{ transform: "scaleY(0)" }, { transform: "scaleY(1)" }], 0.5, OUT];
      case "wide": return [[{ transform: "scaleX(0)" }, { transform: "scaleX(1)" }], 0.45, OUT];
      case "pop": return [[{ transform: "scale(0)" }, { transform: "scale(1)" }], 0.35, "cubic-bezier(.3, 1.5, .5, 1)"];
      case "draw": return [[{ strokeDashoffset: 1.02 }, { strokeDashoffset: 0 }], Math.min(1.4, long * 0.6), "cubic-bezier(.6, 0, .2, 1)"];
      case "fall": return [[{ transform: "scale(2.6)", opacity: 0 }, { transform: "scale(1)", opacity: 1, offset: 0.62 }, { transform: "scale(1.03)", opacity: 1, offset: 0.76 }, { transform: "scale(1)", opacity: 1 }], 0.42, "cubic-bezier(.7, 0, .9, .4)"];
      case "beam": return [[{ transform: "translateY(26px)" }, { transform: "translateY(352px)" }], Math.max(1.4, long * 0.8), "cubic-bezier(.45, 0, .55, 1)"];
      case "slip": return [[{ transform: "translateY(-120px)" }, { transform: "translateY(0)", offset: 0.45 }, { transform: "translateY(0)", offset: 0.6 }, { transform: "translateY(150px)" }], Math.min(2.2, long * 0.7), "ease-in-out"];
      case "tilt": return [[{ transform: "rotate(-9deg)" }, { transform: "rotate(5deg)" }, { transform: "rotate(-2.5deg)" }, { transform: "rotate(0deg)" }], 1.8, "ease-in-out"];
      case "deal": return [[{ transform: "scale(1.7) rotate(24deg)", opacity: 0 }, { transform: "none", opacity: 1 }], 0.42, OUT];
      case "lift": return [[{ transform: "translateY(150px)" }, { transform: "translateY(0)" }], 0.7, OUT];
      case "near": return [[{ transform: "scale(.72)" }, { transform: "scale(1.06)" }], long, "linear"];
      case "flash": return [[{ opacity: 0 }, { opacity: 0.95, offset: 0.2 }, { opacity: 0 }], 0.4, "ease-out"];
    }
    return null;
  }

  function Film(root) {
    var film = JSON.parse(root.getAttribute("data-film")), scenes = film.scenes;
    var find = function (name) { return root.querySelector("[data-" + name + "]"); };
    var screen = find("screen"), bar = find("bar"), run = find("run"), time = find("time");
    var total = scenes.length ? scenes[scenes.length - 1].to : 0;
    var built = [], pictures = null, clip = null;
    var now = 0, playing = false, begun = false, over = false, left = false, mark = 0, tick = 0, awake = 0;
    var sound = read("sound") !== "0";
    var ctx = null, buffers = {}, sources = [], master = null, ctxFrom = 0, loads = null, tones = null;

    function read(name) { try { return localStorage.getItem("tb-film-" + name); } catch (e) { return null; } }
    function keep(name, on) { try { localStorage.setItem("tb-film-" + name, on ? "1" : "0"); } catch (e) {} }

    function tell(what) {
      var body = new URLSearchParams();
      body.set("do", what);
      body.set("at", String(Math.round(100 * (total ? now / total : 0))));
      fetch(film.seen, { method: "POST", body: body, credentials: "same-origin", keepalive: true }).catch(function () {});
      document.dispatchEvent(new CustomEvent("tb-film"));
    }

    // The phone's own bar above the page takes the film's colour while the film is up.
    function tone(colour) {
      if (!tones) tones = [].map.call(document.querySelectorAll('meta[name="theme-color"]'), function (m) { return [m, m.getAttribute("content")]; });
      tones.forEach(function (pair) { pair[0].setAttribute("content", colour || pair[1]); });
      if (!colour) tones = null;
    }

    // ---- Pictures ------------------------------------------------------------------------------

    function line(text) {
      var row = document.createElement("span"), inner = document.createElement("span");
      row.className = "film-line";
      text.split("*").forEach(function (piece, i) {
        if (!piece) return;
        var node = i % 2 ? document.createElement("em") : document.createTextNode(piece);
        if (i % 2) node.textContent = piece;
        inner.appendChild(node);
      });
      row.appendChild(inner);
      return row;
    }

    function animate(node, frames, begin, long, ease) {
      var a = node.animate(frames, { duration: Math.max(1, long * 1000), delay: begin * 1000, fill: "both", easing: ease || "linear" });
      a.pause();
      return a;
    }

    function build(i) {
      if (built[i]) return built[i];
      var scene = scenes[i], long = scene.to - scene.from, still = reduced(), fast = scene.mood === 4;
      var node = document.createElement("div"), inner = document.createElement("div"), block = document.createElement("div");
      node.className = "film-scene is-" + scene.tone;
      inner.className = "film-in" + (scene.art && pictures ? (i % 2 ? " is-flip" : "") : " is-words");
      block.className = "film-words";
      scene.show.forEach(function (text) { block.appendChild(line(text)); });
      inner.appendChild(block);
      var picture = drawing(pictures, scene.art), acts = [];
      if (picture) {
        var box = document.createElement("div");
        box.className = "film-art-box";
        box.appendChild(picture);
        inner.appendChild(box);
      }
      node.appendChild(inner);
      screen.appendChild(node);
      fit(block, inner);

      var come = COMES[i % 4], end = long;
      if (i && !still && !fast) acts.push(animate(node, [{ translate: come[0] }, { translate: "0 0" }], 0, MOVE, EASE));
      else if (i && still) acts.push(animate(node, [{ opacity: 0 }, { opacity: 1 }], 0, 0.25));
      if (i + 1 < scenes.length && !still && scenes[i + 1].mood !== 4) acts.push(animate(inner, [{ translate: "0 0" }, { translate: COMES[(i + 1) % 4][1] }], end, MOVE, EASE));
      if (!still) {
        acts.push(animate(inner, fast ? [{ scale: 1.14 }, { scale: 1.02, offset: 0.3 }, { scale: 1 }] : [{ scale: 1 }, { scale: 1.055 }], 0, fast ? Math.min(long, 1.2) : long + MOVE, fast ? OUT : "linear"));
        var talk = scene.cue ? scene.cue[1] : long * 0.6, weight = scene.show.map(function (t) { return t.length + 3; });
        var all = weight.reduce(function (a, b) { return a + b; }, 0), past = 0;
        block.querySelectorAll(".film-line > span").forEach(function (span, n) {
          var at = fast ? 0.02 * n : 0.16 + (n ? talk * 0.86 * past / all : 0);
          past += weight[n];
          acts.push(animate(span, [{ transform: "translateY(112%)" }, { transform: "translateY(0)" }], at, fast ? 0.16 : 0.5, OUT));
        });
        if (picture) {
          acts.push(animate(picture, fast ? [{ transform: "scale(1.25)" }, { transform: "scale(1)" }]
            : [{ transform: "translate(" + (i % 2 ? -14 : 14) + "%, 6%) rotate(" + (i % 2 ? -5 : 5) + "deg)" }, { transform: "none" }], fast ? 0 : 0.06, fast ? 0.3 : 0.85, OUT));
          picture.querySelectorAll("[data-m]").forEach(function (part) {
            var move = moves(part, long);
            if (!move) return;
            var at = Number(part.getAttribute("data-at") || 0) * (fast ? 0.5 : Math.min(long, 3.2)) + (fast ? 0 : 0.2);
            if (/^(turn|near|beam)$/.test(part.getAttribute("data-m"))) at = 0;
            acts.push(animate(part, move[0], at, move[1], move[2]));
          });
        }
      }
      built[i] = { node: node, acts: acts };
      return built[i];
    }

    // Every line as wide as the block allows, none more than twice the smallest, all of them together no taller than it.
    function fit(block, inner) {
      var rows = Array.prototype.slice.call(block.children);
      if (!rows.length) return;
      block.style.width = "100%";
      var wide = block.clientWidth, style = getComputedStyle(inner);
      var tall = inner.classList.contains("is-words") || root.clientWidth > root.clientHeight
        ? inner.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom)
        : (inner.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom)) * 0.46;
      var sizes = rows.map(function (row) {
        row.style.fontSize = "100px";
        return 100 * wide / Math.max(1, row.firstChild.getBoundingClientRect().width) * 0.985;
      });
      var least = Math.min.apply(null, sizes);
      sizes = sizes.map(function (size) { return Math.min(size, least * 1.9, tall * 0.62); });
      var sum = sizes.reduce(function (a, b) { return a + b * 1.03; }, 0), scale = Math.min(1, tall * 0.94 / sum);
      rows.forEach(function (row, n) { row.style.fontSize = (sizes[n] * scale).toFixed(1) + "px"; });
    }

    function at(t) {
      for (var i = scenes.length - 1; i > 0; i--) if (scenes[i].from <= t) return i;
      return 0;
    }

    function show(t) {
      now = Math.max(0, Math.min(t, total));
      root.classList.toggle("is-ending", total > 0 && total - now < 2);
      if (!clip) draw();
      if (document.activeElement !== run || playing) run.value = String(Math.round(1000 * now / (total || 1)));
      time.textContent = clockwise(now) + " / " + clockwise(total);
    }

    function draw() {
      var i = at(now), scene = scenes[i], before = i && now - scene.from < MOVE && scene.mood !== 4 ? i - 1 : -1;
      build(i);
      if (i + 1 < scenes.length && scenes[i + 1].from - now < 0.6) build(i + 1);  // ready before it is needed
      built.forEach(function (made, n) {
        if (!made) return;
        var on = n === i || n === before;
        made.node.hidden = !on;
        if (n < i - 2 || n > i + 2) { made.node.remove(); built[n] = null; return; }
        if (on) made.acts.forEach(function (a) { a.currentTime = (now - scenes[n].from) * 1000; });
      });
    }

    function clockwise(s) { s = Math.round(s); return Math.floor(s / 60) + ":" + ("0" + s % 60).slice(-2); }

    // ---- Sound ----------------------------------------------------------------------------------

    function load() {
      if (loads) return loads;
      var list = {};
      if (film.voice) list.voice = film.voice;
      if (film.track) list.track = film.track.url;
      Object.keys(film.music || {}).forEach(function (name) { list[name] = film.music[name]; });
      loads = Promise.all(Object.keys(list).map(function (name) {
        return fetch(list[name], { credentials: "same-origin" }).then(function (r) {
          if (!r.ok) throw new Error(name);
          return r.arrayBuffer();
        }).then(function (data) { buffers[name] = data; }).catch(function () {});
      }));
      return loads;
    }

    function decode() {
      return Promise.all(Object.keys(buffers).map(function (name) {
        if (!(buffers[name] instanceof ArrayBuffer)) return null;
        return new Promise(function (done) {
          ctx.decodeAudioData(buffers[name], function (b) { buffers[name] = b; done(); }, function () { delete buffers[name]; done(); });
        });
      }));
    }

    function hush() {
      sources.forEach(function (s) { try { s.stop(); } catch (e) {} s.disconnect(); });
      sources = [];
    }

    function source(name, out) {
      if (!(buffers[name] instanceof AudioBuffer)) return null;
      var s = ctx.createBufferSource();
      s.buffer = buffers[name];
      s.connect(out);
      sources.push(s);
      return s;
    }

    // One piece under the whole film: back while the narrator speaks, up between the lines, and on
    // after the last picture until its part is over.
    function play(t, zero, when) {
      var level = ctx.createGain(), s = source("track", level), round = film.track.round, last = scenes[scenes.length - 1];
      if (!s) return;
      var stop = Math.max(total, film.track.until), from = t;
      level.connect(master);
      level.gain.setValueAtTime(t ? 0 : 0.8, ctx.currentTime);
      scenes.forEach(function (scene) {
        if (scene.to <= t) return;
        level.gain.setTargetAtTime(scene.cue ? UNDER : 0.8, when(scene.from + (scene.cue ? 0.12 : 0)), 0.09);
        if (scene.cue) level.gain.setTargetAtTime(scene === last ? 0.9 : 0.62, when(scene.from + 0.22 + scene.cue[1]), 0.14);
      });
      if (stop < s.buffer.duration - 0.5 || round) level.gain.setTargetAtTime(0, when(stop), 0.45);
      if (round) {
        s.loop = true;
        s.loopStart = round[0];
        s.loopEnd = round[1];
        if (t > round[1]) from = round[0] + (t - round[0]) % (round[1] - round[0]);
      }
      if (from < s.buffer.duration) s.start(zero, from);
      if (round) s.stop(when(stop + 3));
    }

    // Everything still to come, from `t` on, laid out on the sound clock.
    function lay(t) {
      hush();
      var zero = ctx.currentTime + 0.06;
      ctxFrom = zero - t;
      var when = function (s) { return Math.max(zero, ctxFrom + s); };
      if (film.track) play(t, zero, when);
      ["still", "pulse", "drive"].forEach(function (name, n) {
        var level = ctx.createGain(), s = source(name, level);
        if (!s) return;
        level.connect(master);
        s.loop = true;
        s.loopStart = LOOP_IN;
        s.loopEnd = LOOP_IN + LOOP;
        level.gain.setValueAtTime(0, ctx.currentTime);
        scenes.forEach(function (scene) {
          if (scene.to <= t) return;
          var full = (LEVELS[scene.mood] || LEVELS[1])[n], soft = scene.mood === 4 ? 0.03 : 0.35;
          level.gain.setTargetAtTime(full * (scene.cue ? SPOKEN : 0.8), when(scene.from), soft);
          if (scene.cue) level.gain.setTargetAtTime(full * 0.8, when(scene.from + 0.22 + scene.cue[1]), 0.18);
        });
        level.gain.setTargetAtTime(0, when(total - 0.4), 0.25);
        s.start(zero, LOOP_IN + (t % LOOP));
      });
      var voice = ctx.createGain(), hits = ctx.createGain(), drop = scenes.find(function (s) { return s.mood === 4; });
      voice.gain.value = 1.5;
      hits.gain.value = 0.55;
      voice.connect(master);
      hits.connect(master);
      scenes.forEach(function (scene, n) {
        if (scene.cue) {
          var from = scene.from + 0.22, late = Math.max(0, t - from), s = late < scene.cue[1] && source("voice", voice);
          if (s) s.start(when(from), scene.cue[0] + late, scene.cue[1] - late);
        }
        if (n && scene.from >= t && scene.mood < 4 && scene.tone !== scenes[n - 1].tone && scene.mood !== scenes[n - 1].mood) {
          var hit = source("hit", hits);
          if (hit) hit.start(when(scene.from));
        }
      });
      if (!drop) return;
      var big = ctx.createGain(), bang = t < drop.from + 13 && source("drop", big);
      big.gain.value = 0.85;
      big.connect(master);
      if (bang) bang.start(when(drop.from), Math.max(0, t - drop.from));
      var rise = t < drop.from - 1.9 && source("rise", hits);
      if (rise) rise.start(when(drop.from - 1.86));
    }

    function audible() { return ctx && ctx.state === "running" && sources.length > 0; }

    // ---- Playing --------------------------------------------------------------------------------

    function frame() {
      if (!playing) return;
      if (!root.isConnected) { playing = false; tone(); if (ctx) { hush(); ctx.close(); } return; }  // the page was swapped away
      if (clip) {
        now = clip.currentTime;
        total = film.ends || clip.duration || total;
        show(now);
        if (film.ends && now >= film.ends) return finish();
        if (film.ends) clip.volume = Math.max(0, Math.min(1, (film.ends - now) / 1.1));  // an iPhone keeps its own volume
      }
      else {
        var t = audible() ? ctx.currentTime - ctxFrom : now + (performance.now() - mark) / 1000;
        mark = performance.now();
        show(t < now && now - t < 0.3 ? now : t);
        if (now >= total) return finish();
      }
      tick = requestAnimationFrame(frame);
    }

    function icon() {
      find("play-icon").setAttribute("d", playing ? ICONS.pause : ICONS.play);
      find("play").setAttribute("aria-label", playing ? "Pause" : "Play");
      root.classList.toggle("is-playing", playing);
    }

    function go() {
      if (over) { over = false; now = 0; choices(false); if (ctx && ctx.state !== "closed") lay(0); }
      playing = true;
      mark = performance.now();
      if (clip) clip.play().catch(function () {});
      else if (ctx) ctx.resume();
      icon();
      cancelAnimationFrame(tick);
      tick = requestAnimationFrame(frame);
      stir();
    }

    function hold() {
      playing = false;
      cancelAnimationFrame(tick);
      if (clip) clip.pause();
      else if (ctx) ctx.suspend();
      icon();
    }

    function seek(t) {
      if (over) { over = false; choices(false); }
      if (clip) { clip.currentTime = t; now = t; return; }
      if (ctx) lay(t);
      mark = performance.now();
      show(t);
    }

    function begin() {
      if (begun) return;
      begun = true;
      var start = find("start");
      start.setAttribute("aria-busy", "true");
      tell("started");
      if (film.video) {
        clip = document.createElement("video");
        clip.src = film.video;
        clip.setAttribute("playsinline", "");
        clip.preload = "auto";
        clip.muted = !sound;
        clip.addEventListener("ended", finish);
        screen.appendChild(clip);
        root.classList.add("is-clip");
        tone("#000000");
        return stage();
      }
      try {
        ctx = new (window.AudioContext || window.webkitAudioContext)();  // inside the tap, or a phone keeps it silent
        ctx.resume();
        master = ctx.createGain();
        master.gain.value = sound ? 1 : 0;
        var limit = ctx.createDynamicsCompressor();  // voice, three loops and a hit together may pass full scale
        limit.threshold.value = -5;
        limit.knee.value = 4;
        limit.ratio.value = 12;
        limit.attack.value = 0.003;
        limit.release.value = 0.12;
        var last = ctx.createGain();
        last.gain.value = 0.78;  // the limiter makes up what it takes, and a little more
        master.connect(limit);
        limit.connect(last);
        last.connect(ctx.destination);
      } catch (e) { ctx = null; }
      var ready = ctx ? load().then(decode) : Promise.resolve(), waited = false;
      Promise.race([ready, new Promise(function (r) { setTimeout(function () { waited = true; r(); }, 4000); })]).then(function () {
        if (left) return;
        if (ctx) lay(0);
        stage();
        if (waited) ready.then(function () { if (!left && ctx) lay(now); });  // a slow line: the sound joins later
      });
    }

    function stage() {
      find("start").removeAttribute("aria-busy");
      find("poster").hidden = true;
      bar.hidden = false;
      find("skip").hidden = !(film.skip || !root.hasAttribute("data-due"));
      find("skip").textContent = root.hasAttribute("data-due") ? "Skip" : "Close";
      go();
    }

    function finish() {
      if (over) return;
      over = true;
      playing = false;
      now = total;
      cancelAnimationFrame(tick);
      if (clip) clip.pause();
      tell("completed");
      if (!find("end")) return leave(1000);
      icon();
      find("skip").hidden = true;
      choices(true);
      find("end").querySelector("button, a").focus({ preventScroll: true });
    }

    function choices(on) { if (find("end")) find("end").hidden = !on; }

    function close() {
      if (left) return;
      if (!over && (begun || root.hasAttribute("data-due"))) tell("skipped");
      leave(340);
    }

    // The way back into the app: the picture goes dark, then the dark thins out while the page under it
    // settles into place, so the two are never read over each other. After the last picture there is
    // nothing to press; a touch on the way only makes it quicker.
    function leave(long) {
      left = true;
      playing = false;
      cancelAnimationFrame(tick);
      if (clip) clip.pause();
      quiet();
      root.classList.add("is-leaving");
      var page = document.querySelector("main"), gone = false, clear = [{ opacity: 1 }, { opacity: 0 }];
      var dark = [screen, find("poster")].map(function (part) { return part.animate(clear, { duration: long * 0.4, easing: "ease-out", fill: "forwards" }); });
      var fade = root.animate(clear, { delay: long * 0.3, duration: long * 0.7, easing: "cubic-bezier(.3, .2, .3, 1)", fill: "both" });
      if (page && !reduced()) page.animate([{ transform: "translateY(16px)" }, { transform: "none" }], { delay: long * 0.3, duration: long, easing: OUT, fill: "backwards" });
      setTimeout(tone, long * 0.3);
      function done() {
        if (gone) return;
        gone = true;
        tone();
        root.close();
        dark.concat(fade).forEach(function (a) { a.cancel(); });
        root.classList.remove("is-leaving", "is-ending", "is-playing", "is-awake", "is-clip");
      }
      fade.onfinish = done;
      setTimeout(done, long + 500);  // a page in the background may hold the animation back
      root.addEventListener("pointerdown", done, { once: true });
    }

    function quiet() {  // the music leaves, it is not cut
      var going = ctx;
      if (!going || going.state === "closed") return;
      master.gain.cancelScheduledValues(going.currentTime);
      master.gain.setTargetAtTime(0, going.currentTime, 0.09);
      if (going.state === "suspended") going.close(); else setTimeout(function () { going.close(); }, 450);
    }

    function again() {  // the same stage, opened a second time on its own page
      left = false; begun = false; over = false; now = 0; ctx = null; loads = null; buffers = {}; built = []; clip = null;
      screen.textContent = "";
      find("poster").hidden = false; choices(false); bar.hidden = true; find("skip").hidden = true;
    }

    function stir() {
      root.classList.add("is-awake");
      clearTimeout(awake);
      awake = setTimeout(function () { root.classList.remove("is-awake"); }, 2600);
    }

    // ---- Hands ----------------------------------------------------------------------------------

    find("start").addEventListener("click", begin);
    root.querySelectorAll("[data-leave], [data-skip]").forEach(function (b) { b.addEventListener("click", close); });
    root.querySelectorAll("[data-end] a").forEach(function (a) { a.addEventListener("click", function () { quiet(); tone(); }); });
    find("play").addEventListener("click", function () { if (playing) hold(); else go(); });
    find("sound").addEventListener("click", function () {
      sound = !sound;
      keep("sound", sound);
      this.setAttribute("aria-pressed", String(sound));
      if (clip) clip.muted = !sound;
      if (master) master.gain.setTargetAtTime(sound ? 1 : 0, ctx.currentTime, 0.05);
    });
    find("sound").setAttribute("aria-pressed", String(sound));
    run.addEventListener("input", function () { seek(total * Number(run.value) / 1000); });
    screen.addEventListener("click", function () {
      if (!begun || over) return;
      if (playing && !root.classList.contains("is-awake")) return stir();
      if (playing) hold(); else go();
    });
    root.addEventListener("pointermove", function (e) { if (e.pointerType === "mouse") stir(); });
    root.addEventListener("cancel", function (event) {
      event.preventDefault();
      if (film.skip || !root.hasAttribute("data-due") || over) close();
    });
    root.addEventListener("keydown", function (event) {
      if (!begun || event.target === run) return;
      if (event.key === " " && event.target.tagName !== "BUTTON") { event.preventDefault(); if (playing) hold(); else go(); }
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") { event.preventDefault(); seek(Math.max(0, Math.min(total - 0.1, now + (event.key === "ArrowRight" ? 5 : -5)))); }
      stir();
    });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) return;
      if (playing) hold(); else if (over && !left) quiet();
    });
    window.addEventListener("resize", function () {
      if (clip || !begun) return;
      built.forEach(function (made) { if (made) made.node.remove(); });
      built = [];
      show(now);
    });

    this.open = function (at_once) {
      if (left) again();
      if (!root.open) root.showModal();
      tone("#0c0b0c");
      if (at_once) begin();
      else if (root.hasAttribute("data-due")) load();
      drawings(film.art).then(function (doc) {
        pictures = doc;
        var poster = drawing(doc, scenes.length ? (scenes.find(function (s) { return s.art; }) || {}).art : "figure"), box = find("poster-art");
        if (poster && !box.firstChild) box.appendChild(poster);
        if (begun) { built.forEach(function (made) { if (made) made.node.remove(); }); built = []; if (!clip) show(now); }
      }).catch(function () {});
    };
    this.show = function (t) { begun = true; find("poster").hidden = true; show(t); };  // one picture, for the checks
    this.total = function () { return total; };
    this.state = function () { return { now: now, playing: playing, over: over, sound: audible(), sources: sources.length, ctx: ctx && ctx.state }; };
  }

  window.tbFilm = function (root) {
    if (!root.tbFilm) root.tbFilm = new Film(root);
    return root.tbFilm;
  };
})();
