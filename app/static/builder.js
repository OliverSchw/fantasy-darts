// Team-Builder (Alpine.js). Die Regeln kommen vom Server; geprüft wird dort nochmal alles.
document.addEventListener("alpine:init", () => {
  const cfg = JSON.parse(document.getElementById("builder-data").textContent);
  const EPS = 0.001;

  Alpine.data("teamBuilder", () => ({
    players: cfg.players,
    byId: Object.fromEntries(cfg.players.map((p) => [p.id, p])),
    budget: cfg.budget,
    squadSize: cfg.squadSize,
    selected: [...cfg.initial.selected],
    playmaker: cfg.initial.playmaker,
    underdog: cfg.initial.underdog,
    champion: cfg.initial.champion,
    name: cfg.initial.name,
    q: "",
    sort: "price_desc",
    onlySelected: false,
    submitting: false,
    view: location.hash === "#draw" ? "draw" : "list",
    draw: cfg.draw,
    roundNames: cfg.draw.roundNames,
    // Paare, die sich innerhalb eines Abschnitts treffen (bis einschl. dieser Runde), gelten als "früh"
    clashMaxRound: Math.round(Math.log2(Math.max(cfg.draw.matchesPerSection, 1))) + 1,

    sectionLabel(p) {
      if (p.pos === null || p.pos === undefined) return "";
      return this.draw.sections[Math.floor(p.pos / (2 * this.draw.matchesPerSection))] || "";
    },
    get drawSections() {
      const per = this.draw.matchesPerSection;
      return this.draw.sections.map((label, i) => {
        const matches = this.draw.matches.slice(i * per, (i + 1) * per);
        const count = matches.flat().filter((id) => this.isSel(id)).length;
        return { label, matches, count };
      });
    },
    // Runde, in der sich zwei Spieler treffen würden: Bitlänge von (pos_a XOR pos_b)
    get clashes() {
      const sel = this.selected.map((id) => this.byId[id]).filter((p) => p.pos !== null && p.pos !== undefined);
      const out = [];
      for (let i = 0; i < sel.length; i++) {
        for (let j = i + 1; j < sel.length; j++) {
          const round = 32 - Math.clz32(sel[i].pos ^ sel[j].pos);
          if (round <= this.clashMaxRound) {
            const [a, b] = sel[i].pos < sel[j].pos ? [sel[i], sel[j]] : [sel[j], sel[i]];
            out.push({ a, b, round });
          }
        }
      }
      return out.sort((x, y) => x.round - y.round || x.a.pos - y.a.pos);
    },

    init() {
      // Rollen zurücksetzen, wenn der Spieler abgewählt wird
      this.$watch("selected", () => {
        if (!this.selected.includes(this.playmaker)) this.playmaker = null;
        if (!this.selected.includes(this.underdog)) this.underdog = null;
      });
    },

    get byPrice() {
      return [...this.players].sort((a, b) => b.price - a.price || a.name.localeCompare(b.name));
    },
    get visible() {
      const q = this.q.trim().toLowerCase();
      let list = this.players.filter(
        (p) =>
          (!this.onlySelected || this.isSel(p.id)) &&
          (!q || p.name.toLowerCase().includes(q) || (p.nation || "").toLowerCase().includes(q))
      );
      const cmp = {
        price_desc: (a, b) => b.price - a.price || a.name.localeCompare(b.name),
        price_asc: (a, b) => a.price - b.price || a.name.localeCompare(b.name),
        name: (a, b) => a.name.localeCompare(b.name),
      }[this.sort];
      return list.sort(cmp);
    },
    get spent() {
      return this.selected.reduce((sum, id) => sum + this.byId[id].price, 0);
    },
    get remaining() {
      return this.budget - this.spent;
    },
    isSel(id) {
      return this.selected.includes(id);
    },
    canAdd(p) {
      return this.selected.length < this.squadSize && p.price <= this.remaining + EPS;
    },
    toggle(id) {
      if (this.isSel(id)) this.selected = this.selected.filter((x) => x !== id);
      else if (this.canAdd(this.byId[id])) this.selected = [...this.selected, id];
    },
    eligible(maxPrice) {
      return this.selected
        .map((id) => this.byId[id])
        .filter((p) => p.price <= maxPrice + EPS)
        .sort((a, b) => b.price - a.price);
    },
    get playmakerOk() {
      return this.playmaker && this.eligible(cfg.pmMax).some((p) => p.id === this.playmaker);
    },
    get underdogOk() {
      return this.underdog && this.eligible(cfg.udMax).some((p) => p.id === this.underdog);
    },
    get valid() {
      return (
        this.selected.length === this.squadSize &&
        this.remaining >= -EPS &&
        this.playmakerOk &&
        this.underdogOk &&
        (!cfg.champion || !!this.champion) &&
        this.name.trim().length > 0
      );
    },
  }));
});
