// Tools: Glücksrad, Teams, Reihenfolge, Würfel, Münze, Zahl, Finger-Auswahl. Läuft komplett im Browser;
// Listen und Einstellungen merkt sich das Handy (localStorage).
(function () {
  // ---- Zufall und Speicher ----
  // Gleichverteilt 0 .. n-1 (ohne die leichte Schieflage von "Zufallszahl modulo n")
  function rnd(n) {
    var limit = Math.floor(4294967296 / n) * n, a = new Uint32Array(1);
    do { crypto.getRandomValues(a); } while (a[0] >= limit);
    return a[0] % n;
  }
  function shuffle(list) {
    var a = list.slice();
    for (var i = a.length - 1; i > 0; i--) { var j = rnd(i + 1), t = a[i]; a[i] = a[j]; a[j] = t; }
    return a;
  }
  function read(key, fallback) {
    try { var v = JSON.parse(localStorage.getItem("fd-tools-" + key)); return v === null ? fallback : v; } catch (e) { return fallback; }
  }
  function write(key, value) { try { localStorage.setItem("fd-tools-" + key, JSON.stringify(value)); } catch (e) {} }
  function buzz(ms) { try { if (navigator.vibrate) navigator.vibrate(ms); } catch (e) {} }
  var calm = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var COLORS = ["#1c64c8", "#e4572e", "#2a9d5c", "#d4a017", "#8e44ad", "#0f9bb3", "#d6336c", "#6c7a1f", "#0b3769", "#b5651d"];
  function strings(v) { return Array.isArray(v) ? v.filter(function (s) { return typeof s === "string" && s; }) : []; }
  window.fdTools = { rnd: rnd, shuffle: shuffle };

  // ---- Liste zum Eintippen (tools/_list.html) ----
  var MAX = 60;
  function listPart(key, twice) {  // twice: darf etwas doppelt drin sein (Glücksrad)?
    return {
      items: strings(read(key, [])).slice(0, MAX), text: "", note: "", busy: false,
      saved: read("lists", {}) || {}, listName: "", people: window.TOOL_PEOPLE || [],
      changed() { write(key, this.items); if (this.onChange) this.onChange(); },
      has(name) { return this.items.some(function (x) { return x.toLowerCase() === name.toLowerCase(); }); },
      put(names) {
        var self = this, double = 0;
        this.note = "";
        names.forEach(function (raw) {
          var n = raw.trim().replace(/\s+/g, " ").slice(0, 40);
          if (!n) return;
          if (!twice && self.has(n)) { double++; return; }
          if (self.items.length >= MAX) { self.note = "That's the maximum: " + MAX + "."; return; }
          self.items.push(n);
        });
        if (double) this.note = double === 1 ? "Already on the list." : double + " are already on the list.";
        this.changed();
      },
      add() { this.put(this.text.split(/[,;\n]/)); this.text = ""; },
      paste(e) {  // eingefügte Listen (z. B. aus WhatsApp): ein Eintrag pro Zeile
        var t = (e.clipboardData && e.clipboardData.getData("text")) || "";
        if (!/\n/.test(t.trim())) return;
        e.preventDefault();
        this.put((this.text + "\n" + t).split(/[,;\r\n]/)); this.text = "";
      },
      remove(i) { this.items.splice(i, 1); this.note = ""; this.changed(); },
      toggle(name) {
        var i = this.items.findIndex(function (x) { return x.toLowerCase() === name.toLowerCase(); });
        if (i >= 0) this.remove(i); else this.put([name]);
      },
      clearAll() { this.items = []; this.note = ""; this.changed(); },
      store() {
        var n = this.listName.trim();
        if (!n) return;
        var all = Object.assign({}, this.saved); all[n] = this.items.slice();
        this.saved = all; this.listName = ""; write("lists", all);
      },
      load(n) { this.items = []; this.put(strings(this.saved[n])); },
      drop(n) { var all = Object.assign({}, this.saved); delete all[n]; this.saved = all; write("lists", all); },
    };
  }

  document.addEventListener("alpine:init", function () {
    // ---- Glücksrad ----
    var SVG = "http://www.w3.org/2000/svg";
    function el(name, attrs, text) {
      var e = document.createElementNS(SVG, name);
      Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = text;
      return e;
    }
    function point(deg, r) { var a = (deg - 90) * Math.PI / 180; return (r * Math.cos(a)).toFixed(3) + " " + (r * Math.sin(a)).toFixed(3); }
    Alpine.data("toolWheel", function () {
      return Object.assign(listPart("wheel", true), {
        winner: null, index: -1, out: false, auto: !!read("wheel-auto", false), angle: 0, history: [],
        ideas: {
          "Yes / No": ["Yes", "No"],
          "What do we play?": ["501", "301", "Cricket", "Around the Clock", "Shanghai", "Killer", "Beer Pong"],
          "Forfeits": ["Next throw with the wrong hand", "Get the next round of drinks", "10 push-ups", "Sing something",
                       "Compliment everyone", "Phone away for 15 minutes", "Tell a bad joke", "Lucky – nothing!"],
        },
        init() {
          var self = this;
          this.$watch("auto", function (v) { write("wheel-auto", v); });
          this.draw();
        },
        onChange() { this.winner = null; this.draw(); },
        useIdea(n) { this.items = this.ideas[n].slice(); this.note = ""; this.changed(); },
        draw() {  // Rad zeichnen: Feld i liegt im Uhrzeigersinn zwischen i*w und (i+1)*w Grad, 0 = oben
          var svg = this.$refs.wheel, n = this.items.length, w = 360 / Math.max(n, 1);
          svg.textContent = "";
          var g = el("g", {});
          if (n < 2) g.appendChild(el("circle", { r: 98, fill: n ? COLORS[0] : "#d9e0ea" }));
          var most = Math.max(3.6, Math.min(9, 230 / Math.max(n, 6) * 0.42 + 3));
          for (var i = 0; i < n; i++) {
            // letztes Feld nie in der Farbe des ersten (sonst verschmelzen sie bei 11, 21 ... Einträgen)
            var c = COLORS[i === n - 1 && i % COLORS.length === 0 && n > 1 ? 5 : i % COLORS.length];
            if (n > 1) g.appendChild(el("path", { d: "M0 0L" + point(i * w, 98) + "A98 98 0 " + (w > 180 ? 1 : 0) + " 1 " + point((i + 1) * w, 98) + "Z",
                                                  fill: c, stroke: "#fff", "stroke-width": n > 30 ? 0.4 : 0.9 }));
            // lange Texte erst kleiner schreiben, dann kürzen
            var t = this.items[i], size = Math.max(Math.min(most, 4.6), Math.min(most, 68 / (t.length * 0.56))), room = Math.floor(68 / (size * 0.56));
            g.appendChild(el("text", { transform: "rotate(" + ((i + 0.5) * w - 90) + ")", x: 93, y: 0, "text-anchor": "end", "dominant-baseline": "central",
                                       fill: "#fff", "font-size": size, "font-weight": 600 }, t.length > room ? t.slice(0, room - 1) + "…" : t));
          }
          g.style.transform = "rotate(" + this.angle + "deg)";
          svg.appendChild(g);
        },
        spin() {
          if (this.busy || this.items.length < 2) return;
          if (this.auto && this.winner !== null && !this.out) this.takeOut();
          if (this.items.length < 2) return;
          var self = this, n = this.items.length, w = 360 / n, i = rnd(n);
          // Der Gewinner steht vorher fest; das Rad hält irgendwo in seinem Feld (nicht genau auf der Kante)
          var inside = (i + 0.08 + 0.84 * rnd(1001) / 1000) * w, from = this.angle, ms = calm ? 300 : 5200;
          var target = from + 360 * (calm ? 0 : 6) + (((-inside - from) % 360) + 360) % 360;
          this.busy = true; this.winner = null; this.out = false; this.note = "";
          var g = this.$refs.wheel.firstChild;
          g.getBoundingClientRect();
          g.style.transition = "transform " + ms + "ms cubic-bezier(0.12, 0.7, 0.12, 1)";
          g.style.transform = "rotate(" + target + "deg)";
          setTimeout(function () {
            g.style.transition = "none";
            self.angle = target % 360;
            g.style.transform = "rotate(" + self.angle + "deg)";
            self.index = i; self.winner = self.items[i]; self.busy = false;
            self.history = [self.winner].concat(self.history).slice(0, 8);
            buzz([80, 60, 160]);
          }, ms + 80);
        },
        takeOut() {  // Gewinner vom Rad nehmen, die Anzeige bleibt stehen
          var w = this.winner;
          this.items.splice(this.index, 1);
          this.changed();
          this.winner = w; this.out = true;
        },
      });
    });

    // ---- Team-Generator ----
    var FUN = ["Treble Trouble", "The Bullseyes", "Bust Brothers", "Cup Crushers", "Double Trouble", "Bounce Outs", "The Big Fish",
               "Last Orders", "Wobbly Elbows", "The Underdogs", "Lucky Leftovers", "Bed & Breakfast", "The Rebounders", "Oche Heroes",
               "Splash Bros", "Madhouse", "The Late Shots", "Island Cups", "The Nine Darters", "No Mercy"];
    Alpine.data("toolTeams", function () {
      var cfg = read("teams-cfg", {}) || {};
      return Object.assign(listPart("names", false), {
        by: cfg.by === "size" ? "size" : "count", n: cfg.n >= 1 && cfg.n <= 20 ? cfg.n : 2, fun: !!cfg.fun, teams: [], round: 0, shared: "",
        init() {
          var self = this, keep = function () { write("teams-cfg", { by: self.by, n: self.n, fun: self.fun }); };
          this.$watch("n", keep); this.$watch("fun", keep);
          this.$watch("by", function (v) { if (v === "count" && self.n < 2) self.n = 2; keep(); });
        },
        onChange() { this.teams = []; },
        count() { return this.by === "count" ? this.n : Math.ceil(this.items.length / this.n); },
        possible() { return this.count() >= 2 && this.items.length >= this.count(); },
        sizes() {  // so gleich groß wie möglich
          var k = this.count(), m = this.items.length, out = [];
          for (var i = 0; i < k; i++) out.push(Math.floor(m / k) + (i < m % k ? 1 : 0));
          return out;
        },
        plan() {
          var m = this.items.length;
          if (m < 2) return "Add at least two players.";
          if (!this.possible()) return this.by === "count" ? "Not enough players for " + this.n + " teams." : "That's only one team.";
          var s = this.sizes(), big = s[0], small = s[s.length - 1], nb = s.filter(function (x) { return x === big; }).length;
          return big === small ? s.length + " teams of " + big : nb + " × " + big + " and " + (s.length - nb) + " × " + small + " players";
        },
        make() {
          if (!this.possible()) return;
          var who = shuffle(this.items), names = this.fun ? shuffle(FUN) : null, at = 0;
          this.teams = this.sizes().map(function (s, i) {
            var t = { name: names ? names[i] : "Team " + (i + 1), players: who.slice(at, at + s) };
            at += s;
            return t;
          });
          this.round++; this.shared = "";
          buzz(60);
        },
        color(i) { return COLORS[i % COLORS.length]; },
        lines() { return this.teams.map(function (t) { return t.name + ": " + t.players.join(", "); }).join("\n"); },
        share() {
          var self = this, text = this.lines();
          if (navigator.share) { navigator.share({ title: "Teams", text: text }).catch(function () {}); return; }
          if (navigator.clipboard) navigator.clipboard.writeText(text).then(function () { self.shared = "✓ Copied"; }, function () { prompt("Copy the teams:", text); });
          else prompt("Copy the teams:", text);
        },
        // Lauter Zweierteams: gleich als Turnier anlegen. Namen mit : & + würde das Turnier-Formular anders lesen.
        pairs() { return this.teams.length >= 2 && this.teams.every(function (t) { return t.players.length === 2 && !/[:&+]/.test(t.players.join("")); }); },
        link(url) {
          var fun = this.fun;
          return url + "?teams=" + encodeURIComponent(this.teams.map(function (t) { return (fun ? t.name + ": " : "") + t.players.join(", "); }).join("\n"));
        },
      });
    });

    // ---- Reihenfolge ----
    Alpine.data("toolOrder", function () {
      return Object.assign(listPart("names", false), {
        result: [], round: 0,
        onChange() { this.result = []; },
        draw() { this.result = shuffle(this.items); this.round++; buzz(60); },
      });
    });

    // ---- Würfel ----
    Alpine.data("toolDice", function () {
      var cfg = read("dice", {}) || {}, sides = [4, 6, 8, 10, 12, 20].indexOf(cfg.sides) >= 0 ? cfg.sides : 6;
      var count = cfg.count >= 1 && cfg.count <= 6 ? cfg.count : 2;
      return {
        sides: sides, count: count, dice: Array(count).fill(sides), busy: false, rolled: false, history: [],
        keep() { write("dice", { sides: this.sides, count: this.count }); this.dice = Array(this.count).fill(this.sides); this.rolled = false; },
        setCount(d) { this.count = Math.max(1, Math.min(6, this.count + d)); this.keep(); },
        setSides(s) { this.sides = s; this.history = []; this.keep(); },
        total() { return this.dice.reduce(function (a, b) { return a + b; }, 0); },
        sum() { return this.dice.length > 1 ? this.dice.join(" + ") + " = " + this.total() : String(this.dice[0]); },
        throwAll() { var s = this.sides; this.dice = this.dice.map(function () { return 1 + rnd(s); }); },
        roll() {
          if (this.busy) return;
          var self = this, left = calm ? 1 : 9;
          this.busy = true;
          (function step() {
            self.throwAll();
            if (--left > 0) { setTimeout(step, 80); return; }
            self.busy = false; self.rolled = true;
            self.history = [self.total()].concat(self.history).slice(0, 12);
            buzz(60);
          })();
        },
      };
    });

    // ---- Münze ----
    Alpine.data("toolCoin", function () {
      return {
        turn: 0, side: "", busy: false, heads: 0, tails: 0,
        flip() {
          if (this.busy) return;
          var self = this, tails = rnd(2) === 1, base = Math.ceil(this.turn / 360) * 360;
          this.busy = true;
          this.turn = base + 1800 + (tails ? 180 : 0);
          setTimeout(function () {
            self.side = tails ? "Tails" : "Heads";
            if (tails) self.tails++; else self.heads++;
            self.busy = false;
            buzz(60);
          }, calm ? 100 : 1500);
        },
      };
    });

    // ---- Zufallszahl ----
    Alpine.data("toolNumber", function () {
      var cfg = Object.assign({ min: 1, max: 100, count: 1, unique: true }, read("number", {}) || {});
      return {
        min: cfg.min, max: cfg.max, count: cfg.count, unique: cfg.unique, result: [], round: 0, error: "",
        draw() {
          var a = this.min, b = this.max, k = this.count, whole = [a, b, k].every(Number.isInteger);
          this.error = "";
          if (!whole || Math.abs(a) > 1e9 || Math.abs(b) > 1e9) { this.error = "Please enter whole numbers up to a billion."; return; }
          if (a > b) { this.min = b; this.max = a; a = this.min; b = this.max; }
          if (k < 1 || k > 50) { this.error = "Draw 1 to 50 numbers."; return; }
          var span = b - a + 1;
          if (this.unique && k > span) { this.error = "There are only " + span + " different numbers in that range."; return; }
          var out = [];
          while (out.length < k) { var v = a + rnd(span); if (!this.unique || out.indexOf(v) < 0) out.push(v); }
          this.result = out; this.round++;
          write("number", { min: a, max: b, count: k, unique: this.unique });
          buzz(40);
        },
      };
    });

    // ---- Finger-Auswahl ----
    Alpine.data("toolFinger", function () {
      var timer = null, clear = null, WAIT = 2500;  // so lange müssen alle Finger ruhig liegen
      return {
        mode: "one", fingers: [], done: false,
        spot(e) { var r = this.$refs.pad.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; },
        restart() {
          var self = this;
          clearTimeout(timer);
          if (this.fingers.length >= 2) timer = setTimeout(function () { self.pick(); }, WAIT);
        },
        down(e) {
          if (this.done) { if (this.fingers.some(function (f) { return f.held; })) return; this.reset(); }
          if (this.fingers.some(function (f) { return f.id === e.pointerId; })) return;
          var used = this.fingers.map(function (f) { return f.color; });
          var color = COLORS.find(function (c) { return used.indexOf(c) < 0; }) || COLORS[0];
          this.fingers.push(Object.assign({ id: e.pointerId, color: color, win: false, held: true }, this.spot(e)));
          this.restart();
        },
        move(e) {
          var f = this.fingers.find(function (x) { return x.id === e.pointerId; });
          if (f && f.held) Object.assign(f, this.spot(e));
        },
        up(e) {
          var self = this;
          if (!this.done) {
            this.fingers = this.fingers.filter(function (f) { return f.id !== e.pointerId; });
            this.restart();
            return;
          }
          var f = this.fingers.find(function (x) { return x.id === e.pointerId; });  // Ergebnis bleibt stehen, bis neu getippt wird
          if (f) f.held = false;
          if (!this.fingers.some(function (x) { return x.held; })) { clearTimeout(clear); clear = setTimeout(function () { self.reset(); }, 4000); }
        },
        pick() {
          if (this.fingers.length < 2) return;
          if (this.mode === "one") this.fingers[rnd(this.fingers.length)].win = true;
          else shuffle(this.fingers.map(function (f, i) { return i; })).forEach(function (i, k) { this.fingers[i].color = COLORS[k % 2]; this.fingers[i].win = true; }, this);
          this.done = true;
          buzz([80, 60, 200]);
        },
        reset() { clearTimeout(timer); clearTimeout(clear); this.fingers = []; this.done = false; },
        message() {
          if (this.done) return this.mode === "one" ? "🎉 Picked!" : "Blue vs. orange!";
          return this.fingers.length < 2 ? "One more finger at least …" : "Hold still …";
        },
      };
    });
  });
})();
