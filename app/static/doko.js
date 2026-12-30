// Doppelkopf: Rechnung im Rundenformular (dieselbe wie in app/doko.py) und der Kartentisch.
(function () {
  document.addEventListener("alpine:init", function () {
    // ---- Punkteblock: Runde eintragen ----
    Alpine.data("dokoRound", function () {
      var k = window.DOKO.keep, LEVELS = ["", "Under 90", "Under 60", "Under 30", "Black"], SAYS = ["", "", "no 90", "no 60", "no 30", "black"];
      return {
        names: window.DOKO.names, play: k.play, re: k.re, winner: k.winner, level: k.level, say_re: k.say_re, say_kontra: k.say_kontra,
        fox: k.fox, doko: k.doko, charlie: k.charlie, factor: k.factor, pitter: k.pitter, hand: k.manual !== "", manual: k.manual, busy: false,
        toggle(list, i, max, e) {
          var at = list.indexOf(i);
          if (at >= 0) list.splice(at, 1);
          else if (list.length < max) list.push(i);
          else if (max === 2) { list.shift(); list.push(i); }
          else e.target.checked = false;
          if (list === this.play) this.re = this.re.filter(function (x) { return list.indexOf(x) >= 0; });
        },
        ready() { return this.play.length >= 4 && this.re.length > 0 && !!this.winner && (!this.hand || (this.manual !== "" && this.manual >= 0)); },
        parts() {
          if (this.hand) return [["Entered by hand", Number(this.manual) || 0]];
          var solo = this.re.length === 1, won = this.winner === "re", out = [["Won", 1]], self = this;
          if (!won && !solo) out.push(["Against the old ones", 1]);
          for (var i = 1; i <= this.level; i++) out.push([LEVELS[i], 1]);
          [["Re", this.say_re], ["Kontra", this.say_kontra]].forEach(function (p) {
            if (p[1]) out.push([p[0] + " announced", 2]);
            if (p[1] > 1) out.push([p[0] + ": " + SAYS[p[1]] + " announced", p[1] - 1]);
          });
          if (!solo) [["fox", "Fox caught"], ["doko", "Doppelkopf"], ["charlie", "Charlie"]].forEach(function (x) {
            self[x[0]].forEach(function (n, side) { if (n) out.push([x[1] + (n > 1 ? " ×" + n : "") + (side ? " (Kontra)" : " (Re)"), n * ((side === 0) === won ? 1 : -1)]); });
          });
          return out;
        },
        points() {
          var v = this.parts().reduce(function (a, p) { return a + p[1]; }, 0) * (this.hand ? 1 : this.factor) * (this.winner === "re" ? 1 : -1), re = this.re, n = this.play.length;
          return this.play.slice().sort().map(function (p) {
            var own = re.indexOf(p) >= 0 ? v * (re.length === 1 ? n - 1 : 1) : -v;
            return [p, window.DOKO.count === "zero" ? own : Math.max(own, 0)];
          });
        },
      };
    });

    // ---- Kartentisch ----
    var NAME = { C: "clubs", S: "spades", H: "hearts", D: "diamonds", A: "Ace", T: "10", K: "King", Q: "Queen", J: "Jack", 9: "9" };
    Alpine.data("dokoTable", function () {
      var T = window.DOKO_TABLE, N = T.names.length, url = "/doko/games/" + T.id, timer = null, poll = null;
      return {
        s: T.s, names: T.names, busy: false, error: "", pick: -1, saying: false, last: false, speech: {}, sweep: "",
        shown: T.s.plays.length, cleared: true,  // so viele Karten sind schon zu sehen; die übrigen werden nacheinander gelegt
        init() {
          var self = this;
          this.schedule();
          document.addEventListener("visibilitychange", function () { if (!document.hidden) self.fetchState(); });
        },
        // Stand holen: selten, wenn ich dran bin, sonst alle 1,5 Sekunden
        schedule() {
          var self = this;
          clearTimeout(poll);
          poll = setTimeout(function () { if (document.hidden || self.busy) self.schedule(); else self.fetchState(); }, this.myTurn() ? 5000 : 1500);
        },
        fetchState() {
          var self = this;
          fetch(url + "/state?v=" + this.s.v, { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; })
            .then(function (d) { if (d && !self.busy) self.take(d); }).catch(function () {}).then(function () { self.schedule(); });
        },
        take(d) {
          if (d.same) { this.s.stuck = d.stuck; return; }
          if (d.v < this.s.v) return;
          if (d.status !== "live") { location.reload(); return; }
          var fresh = d.plays.length < this.shown || d.round !== this.s.round && d.phase !== "done";
          if (fresh) { this.shown = 0; this.cleared = true; this.sweep = ""; }
          var said = d.says.slice(fresh ? 0 : this.s.says.length), opened = this.s.phase === "bid" && d.phase === "play";
          if (d.plays.length !== this.s.plays.length || fresh) { this.pick = -1; this.last = false; }
          if (!d.can_say.length) this.saying = false;
          this.s = d;
          if (opened && d.soloist !== null) this.speak(d.soloist, d.solo || "💍 Wedding");
          said.forEach(function (x) { this.speak(x[0], x[2] === "bock" ? "Bock" : this.sayName(x[2], x[1])); }, this);
          this.deal();
        },
        speak(seat, text) {  // Sprechblase für ein paar Sekunden
          var self = this;
          this.speech[seat] = text + "!";
          setTimeout(function () { if (self.speech[seat] === text + "!") self.speech[seat] = ""; }, 3500);
        },
        deal() {  // die nächste noch nicht gezeigte Karte legen; volle Stiche kurz liegen lassen
          var self = this;
          if (timer || (this.shown >= this.s.plays.length && this.cleared)) return;
          var full = this.shown % N === 0 && !this.cleared;
          timer = setTimeout(function () {
            timer = null;
            if (full && !self.sweep) self.sweep = "to-" + self.place(self.s.winners[self.shown / N - 1]);  // Stich zum Gewinner schieben
            else if (full) { self.cleared = true; self.sweep = ""; }
            else if (self.shown < self.s.plays.length) { self.shown++; self.cleared = self.shown % N !== 0; }
            self.deal();
          }, full ? (this.sweep ? 350 : 1150) : this.shown % N === 0 ? 250 : 600);
        },
        settled() { return this.shown >= this.s.plays.length && (this.cleared || this.shown % N !== 0); },
        act(what, value) {
          if (this.busy) return;
          var self = this, f = new FormData();
          f.append("what", what); f.append("value", value === undefined ? "" : value);
          if (what === "play") f.append("n", this.s.plays.length);
          this.busy = true; this.error = "";
          fetch(url + "/act", { method: "POST", body: f }).then(function (r) { if (!r.ok) throw 0; return r.json(); })
            .then(function (d) { self.busy = false; self.error = d.error || ""; self.take(d); if (what === "play" && !d.error) self.now(); })
            .catch(function () { self.busy = false; self.error = "No connection – try again."; })
            .then(function () { self.pick = -1; self.schedule(); });
        },
        now() { this.sweep = ""; if (timer) { clearTimeout(timer); timer = null; } if (this.shown < this.s.plays.length) { this.shown++; this.cleared = this.shown % N !== 0; } this.deal(); },
        soloName(b) { return T.solos[b.slice(5)]; },
        solo(e) { var v = e.target.value, n = e.target.selectedOptions[0].text; e.target.value = ""; if (v && confirm("Play a " + n + " alone against the others?")) this.act("bid", v); },
        // ---- eigene Karten ----
        myTurn() { return this.s.me !== null && this.s.turn === this.s.me && this.settled(); },
        tap(i, c) {
          if (this.pick === i && this.myTurn()) { this.act("play", c); return; }
          this.error = this.myTurn() && !this.s.legal.includes(c) ? "You have to follow suit." : "";
          this.pick = this.error ? -1 : this.pick === i ? -1 : i;
        },
        // ---- Anzeige ----
        place(seat) { return (N === 5 ? ["bottom", "left", "tl", "tr", "right"] : ["bottom", "left", "top", "right"])[(seat - (this.s.me === null ? 0 : this.s.me) + N) % N]; },
        trick() {
          var full = this.shown % N === 0, start = this.last ? Math.floor(this.shown / N) * N - N : full && this.cleared ? this.shown : Math.floor((this.shown - 1) / N) * N;
          var part = this.s.plays.slice(Math.max(start, 0), this.last ? start + N : this.shown), win = part.length === N ? this.s.winners[start / N] : null;
          return part.map(function (p, i) { return { seat: p[0], card: p[1], k: start + i + p[1], best: p[0] === win }; });
        },
        actor() {
          if (this.s.phase !== "play" || !this.settled()) return this.shown < this.s.plays.length && this.cleared ? this.s.plays[this.shown][0] : null;
          return this.s.turn;
        },
        left(seat) { return this.s.size - this.s.plays.slice(0, this.shown).filter(function (p) { return p[0] === seat; }).length; },
        tricksOf(seat) { return this.s.winners.slice(0, Math.floor(this.shown / N)).filter(function (w) { return w === seat; }).length; },
        info(seat) {
          var t = this.s.totals[seat];
          if (this.s.phase === "bid") return (this.s.decided[seat] ? "✓ ready" : "… thinking") + " · " + t;
          var n = this.tricksOf(seat);
          return n + (n === 1 ? " trick · " : " tricks · ") + (t > 0 ? "+" : "") + t;
        },
        party(seat) { return this.settled() ? this.s.known[seat] || (seat === this.s.me ? this.s.party : null) : seat === this.s.me ? this.s.party : null; },
        badge(seat) {
          var p = this.party(seat), said = this.s.says.filter(function (x) { return x[0] === seat; }).pop();
          return said ? "📣 " + this.sayName(said[2], said[1]) : p === "re" ? "Re" : p === "kontra" ? "Kontra" : "";
        },
        sayName(level, party) { if (level === "bock") return "Bock ×2"; party = party || this.s.party; return level === 1 ? (party === "re" ? "Re" : "Kontra") : T.says[level]; },
        title() {
          var b = this.s.bock_round;
          return [this.kindName(), b && this.s.phase !== "done" ? "🔥 Bock ×" + b.factor + " (" + b.left + " left)" : "", this.s.says.some(function (x) { return x[2] === "bock"; }) ? "📣 ×2" : ""].filter(Boolean).join(" · ");
        },
        kindName() {
          if (this.s.solo) return this.names[this.s.soloist] + ": " + this.s.solo;
          if (this.s.kind === "wedding") return "💍 " + this.names[this.s.soloist] + (this.s.searching ? " looks for a partner" : "");
          return this.s.kind === "silent" && this.s.phase !== "done" ? "you play a secret solo" : "";
        },
        hint() { return this.s.phase === "bid" ? "The cards are dealt" + (N === 5 ? " – the two ♥10 are Re" : "") : ""; },
        message() {
          if (this.error) return this.error;
          if (this.showResult()) return "";
          if (this.last) return "The last trick";
          if (this.s.phase === "bid") {
            if (this.s.bids.length) return "Healthy, or do you want to play a solo?";
            var self = this;
            return "Waiting for " + this.names.filter(function (_, i) { return !self.s.decided[i]; }).join(", ") + " …";
          }
          if (this.myTurn()) return this.pick >= 0 ? "Tap the card again to play it." : "Your turn – tap a card.";
          var a = this.actor();
          return a === null ? "" : a === this.s.me ? "" : this.names[a] + " is playing …";
        },
        pitter() {
          var b = this.s.bock_round;
          return "🔥 The Pitter won " + (this.s.result.pitter > 1 ? "double" : "a trick") + "! " + (b.left > 1 ? "The next " + b.left + " games count" : "The next game counts") + " ×" + b.factor + ".";
        },
        showResult() { return this.s.phase === "done" && this.settled() && !this.last; },
        canHelp() {
          var self = this;
          if (!this.s.stuck || this.myTurn() || this.s.phase === "done") return false;
          return this.s.phase === "bid" ? this.s.decided.some(function (x, i) { return !x && i !== self.s.me; }) : this.s.turn !== this.s.me;
        },
        face(c) {  // Feld im Kartenbild cards.webp (5 x 5)
          var i = "CSHD".indexOf(c[0]) * 6 + "ATKQJ9".indexOf(c[1]);
          return "background-position:" + (i % 5) * 25 + "% " + Math.floor(i / 5) * 25 + "%";
        },
        cardName(c) { return NAME[c[1]] + " of " + NAME[c[0]]; },
      };
    });
  });
})();
