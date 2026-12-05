"""Fantasy-Nebenwertungen, damit es bis zum Schluss spannend bleibt:

- 💸 Strafzone: die letzten Plätze im Ranking zahlen - der Admin trägt pro Platz einen Betrag ein (von unten:
  der Letzte kann mehr zahlen als der Vorletzte). Die Zahl der Beträge = Zahl der Plätze.
- 🐶 Bester Underdog: der Underdog-Pick (Rolle im Team) mit den meisten Punkten - wer ihn hat, bekommt den
  Gewinn (Betrag stellt der Admin ein); haben ihn mehrere, wird geteilt.
- 🎯 180er-Tipp: Wie viele 180er fallen im ganzen Turnier? Tippen bis die Teams gesperrt sind. Nur wer genau
  trifft, bekommt den Jackpot (z. B. 50 €) - sonst geht der Jackpot in die Ranking-Auszahlung (Preisgeld der
  ersten Plätze, im Verhältnis der Beträge). Gezählt wird pro Match im Ergebnis-Formular; der Admin kann
  stattdessen die offizielle Gesamtzahl eintragen.
- 💰 Ranking-Auszahlung: Beträge für die ersten Plätze im Ranking (stellt der Admin ein).

Gleichstand auf Plätzen mit Beträgen: die Beträge dieser Plätze werden zusammengelegt und geteilt.

Einstellungen in app_settings unter "sidebets:<season>".
"""

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .bracket import T180
from .config_store import get_setting, set_setting

# penalty: Beträge ab dem letzten Platz aufwärts (None = Platz zahlt, Betrag offen); prizes: Ranking ab Platz 1
DEFAULTS = {"prizes": [], "penalty": [None, None, None], "underdog": True, "underdog_prize": None,
            "tip180": True, "tip180_jackpot": 50, "total180": None}
TIP_MAX = 5000
MAX_PLACES = 20
OLD_KEYS = ("penalty_places", "penalty_note", "underdog_note", "tip180_note",  # frühere Textfelder ("stake back")
            "tip180_prizes")  # früher: Beträge für die nächsten Tipps - jetzt geht der Jackpot ins Ranking


def settings(db: Session, season: models.Season) -> dict:
    stored = dict(get_setting(db, f"sidebets:{season.key}") or {})
    if "penalty" not in stored and "penalty_places" in stored:  # alte Einstellung: nur die Anzahl der Plätze
        stored["penalty"] = [None] * int(stored["penalty_places"] or 0)
    cfg = {**DEFAULTS, **{k: v for k, v in stored.items() if k not in OLD_KEYS}}
    cfg["penalty_places"] = len(cfg["penalty"])
    return cfg


def save_settings(db: Session, season: models.Season, values: dict) -> None:
    cfg = {k: v for k, v in {**settings(db, season), **values}.items() if k not in OLD_KEYS}
    set_setting(db, f"sidebets:{season.key}", cfg)


def parse_amount(raw) -> float | None:
    """'7,50' / '7.5' / '€ 5' -> 7.5 / 5.0; leer oder Unsinn -> None."""
    txt = str(raw or "").replace("€", "").replace(" ", "").replace(",", ".").strip()
    if not txt:
        return None
    try:
        v = round(float(txt), 2)
    except ValueError:
        return None
    return v if 0 <= v <= 100000 else None


def split_by_place(groups: list[list], amounts: list) -> list[float | None]:
    """Beträge pro Platz auf Gruppen verteilen (eine Gruppe = gleichauf, in Reihenfolge der Plätze).
    Eine Gruppe aus k Teams belegt k Plätze: deren Beträge werden zusammengelegt und durch k geteilt.
    Ergebnis pro Gruppe: Betrag pro Team, None = kein Betrag für diese Plätze."""
    out, pos = [], 0
    for g in groups:
        share = [a for a in amounts[pos:pos + len(g)] if a is not None]
        out.append(round(sum(share) / len(g), 2) if share else None)
        pos += len(g)
    return out


def _groups(rows: list, key) -> list[list]:
    out: list[list] = []
    for r in rows:
        if out and key(out[-1][0]) == key(r):
            out[-1].append(r)
        else:
            out.append([r])
    return out


# ---------------------------------------------------------------- 💸 Strafzone


def penalty_zone(rows: list[dict], amounts) -> dict:
    """Markiert die letzten Teams (so viele wie Beträge). Gleichstand an der Linie gilt als sicher - so steht zu
    Beginn (alle 0 Punkte) niemand in der Zone. Setzt r["penalty"], r["to_safety"] (Punkte bis zur Linie) und
    r["pays"] (Betrag; amounts[0] zahlt der Letzte, Gleichstand in der Zone teilt sich die Beträge)."""
    amounts = [None] * amounts if isinstance(amounts, int) else list(amounts)
    places = len(amounts)
    for r in rows:
        r["penalty"], r["to_safety"], r["pays"] = False, None, None
    if places <= 0 or len(rows) <= places:
        return {"places": places, "amounts": amounts, "teams": [], "safe_points": None}
    line = rows[len(rows) - places - 1]["points"]  # Punkte des letzten sicheren Platzes
    zone = [r for r in rows if r["points"] < line]
    for r in zone:
        r["penalty"], r["to_safety"] = True, line - r["points"]
    groups = _groups(list(reversed(zone)), lambda r: r["points"])  # vom Letzten aufwärts
    for g, pays in zip(groups, split_by_place(groups, amounts)):
        for r in g:
            r["pays"] = pays
    return {"places": places, "amounts": amounts, "teams": zone, "safe_points": line,
            "first_index": rows.index(zone[0]) if zone else None}


# ---------------------------------------------------------------- 🐶 Bester Underdog


@dataclass
class UnderdogPick:
    player: models.Player
    points: float
    eliminated: bool
    owners: list[models.Team] = field(default_factory=list)
    rank: int = 0  # Platz in der Liste aller möglichen Underdogs (gleiche Punkte = gleicher Platz)


def all_underdogs(state) -> list[UnderdogPick]:
    """Alle Spieler, die Underdog sein durften (Preis bis zur Grenze), beste zuerst - mit den Teams, die sie
    als Underdog gewählt haben (leer = keiner). So sieht man auch, wer der beste gewesen wäre."""
    limit = state.rules.team.underdog.max_price
    owners: dict[int, list[models.Team]] = {}
    for t in state.active_teams:
        owners.setdefault(t.underdog_id, []).append(t)
    out = []
    for p in state.players.values():
        if p.price <= limit or p.id in owners:
            sc = state.score(p.id)
            out.append(UnderdogPick(p, sc.points, sc.eliminated, owners.get(p.id, [])))
    out.sort(key=lambda u: (-u.points, u.eliminated, u.player.name))
    for u in out:
        u.rank = 1 + sum(1 for o in out if o.points > u.points)
    return out


def underdogs(state) -> list[UnderdogPick]:
    """Alle Underdog-Picks der aktiven Teams, beste zuerst (Punkte des Spielers ohne Multiplikator)."""
    picks: dict[int, UnderdogPick] = {}
    for t in state.active_teams:
        pid = t.underdog_id
        if pid not in picks:
            sc = state.score(pid)
            picks[pid] = UnderdogPick(state.players[pid], sc.points, sc.eliminated)
        picks[pid].owners.append(t)
    return sorted(picks.values(), key=lambda p: (-p.points, p.eliminated, p.player.name))


# ---------------------------------------------------------------- 🎯 180er-Tipp


def counted_180s(matches) -> tuple[int, int]:
    """(gezählte 180er, Matches mit eingetragener Zahl)."""
    total = tracked = 0
    for m in matches:
        if not m.is_played:
            continue
        s1, s2 = (m.stats_p1 or {}), (m.stats_p2 or {})
        if T180 in s1 or T180 in s2:
            tracked += 1
            total += int(s1.get(T180, 0)) + int(s2.get(T180, 0))
    return total, tracked


def _sets(m) -> int:
    return int(m.sets_p1 or 0) + int(m.sets_p2 or 0)


def total_180s(db: Session, season: models.Season, matches, rules=None) -> dict:
    """Aktueller Stand: offizielle Zahl vom Admin, sonst die Summe aus den Matches.

    Hochrechnung, solange das Turnier läuft - pro offenem Match: erwartete Sätze x 180er pro Satz der beiden Spieler.
    - Erwartete Sätze: spätere Runden gehen über mehr Sätze (first to 3 ... 7); wie lang ein Match im Schnitt ist
      (Anteil der maximal möglichen Sätze), kommt aus den gespielten Matches.
    - 180er pro Satz eines Spielers: seine eigenen bisherigen 180er, mit RATE_PRIOR Sätzen Turnierschnitt geglättet.
      Steht ein Spieler noch nicht fest (spätere Runde), zählt der Schnitt der besten noch dabei gebliebenen
      Spieler - weiter kommen eher die Starken, und die werfen mehr 180er.
    Mit offizieller Zahl (nur Gesamtsumme bekannt) einfach 180er pro Satz x erwartete Sätze."""
    matches = list(matches)
    counted, tracked = counted_180s(matches)
    official = settings(db, season).get("total180")
    played = [m for m in matches if m.is_played]
    total = len(matches)
    value = official if official is not None else counted
    out = {"value": value, "official": official is not None, "counted": counted, "tracked": tracked,
           "played": len(played), "total_matches": total, "projected": None, "target": value}
    if rules is None:
        from .config_store import season_rules
        rules = season_rules(db, season)
    to_win = rules.tournament.sets_to_win
    # Sätze, aus denen der Wert stammt (offiziell: alle gespielten Matches, sonst nur die mit Zählung)
    base = played if official is not None else [m for m in played if T180 in (m.stats_p1 or {}) or T180 in (m.stats_p2 or {})]
    base_sets = sum(_sets(m) for m in base)
    if not base_sets or len(played) >= total:
        return out
    per_set = value / base_sets
    # Anteil der möglichen Sätze, der im Schnitt gespielt wird (z. B. 3-1 in "first to 3" = 4 von 5)
    shares = [_sets(m) / (2 * to_win[m.round - 1] - 1) for m in played if _sets(m)]
    share = sum(shares) / len(shares) if shares else 0.8
    untracked = sum(_sets(m) for m in played if m not in base)  # gespielt, aber ohne 180er-Zahl
    open_matches = [m for m in matches if not m.is_played]
    if official is not None:
        open_sets = sum(share * (2 * to_win[m.round - 1] - 1) for m in open_matches)
        projected = round(value + per_set * (open_sets + untracked))
    else:
        projected = round(value + per_set * untracked + _open_180s(matches, base, open_matches, per_set / 2, share, to_win))
    out.update(projected=projected, target=projected, per_set=per_set, share=share)
    return out


RATE_PRIOR = 4  # so viele Sätze Turnierschnitt kommen zur eigenen 180er-Quote eines Spielers dazu


def _open_180s(matches, base, open_matches, avg, share, to_win) -> float:
    """Erwartete 180er der offenen Matches (avg = 180er pro Spieler und Satz im Turnier)."""
    n180: dict[int, int] = {}
    nsets: dict[int, int] = {}
    for m in base:
        for pid, st in ((m.p1_id, m.stats_p1 or {}), (m.p2_id, m.stats_p2 or {})):
            n180[pid] = n180.get(pid, 0) + int(st.get(T180, 0))
            nsets[pid] = nsets.get(pid, 0) + _sets(m)

    def rate(pid):
        return (n180.get(pid, 0) + RATE_PRIOR * avg) / (nsets.get(pid, 0) + RATE_PRIOR)

    lost = {m.p2_id if m.winner_id == m.p1_id else m.p1_id for m in matches if m.is_played}
    alive = sorted((rate(p) for p in {x for m in matches for x in (m.p1_id, m.p2_id) if x} - lost), reverse=True)
    per_round: dict[int, int] = {}
    for m in matches:
        per_round[m.round] = per_round.get(m.round, 0) + 1
    out = 0.0
    for m in open_matches:
        best = alive[:2 * per_round[m.round]] or [avg]
        unknown = sum(best) / len(best)
        sets = share * (2 * to_win[m.round - 1] - 1)
        out += sets * sum(rate(p) if p else unknown for p in (m.p1_id, m.p2_id))
    return out


def tips(db: Session, season: models.Season) -> list[models.Tip]:
    return list(db.scalars(select(models.Tip).where(models.Tip.season_id == season.id, models.Tip.kind == "t180")))


def my_tip(db: Session, season: models.Season, user: models.User | None) -> models.Tip | None:
    if user is None:
        return None
    return db.scalar(select(models.Tip).where(models.Tip.season_id == season.id, models.Tip.user_id == user.id,
                                              models.Tip.kind == "t180"))


# Vorschlag im Eingabefeld: so viele 180er gab es bei der letzten WM
REFERENCE_180 = {"wm2027": ("World Championship 2026", 1127)}


def reference_180(season: models.Season) -> tuple[str, int] | None:
    return REFERENCE_180.get(season.key)


class TipError(ValueError):
    pass


def check_tip(value) -> int:
    """Prüft einen Tipp (ganze Zahl im erlaubten Bereich) und gibt ihn als int zurück.
    Gleiche Zahlen sind erlaubt (sonst könnte man ausprobieren, was andere getippt haben) - bei gleichem
    Tipp liegt vorn, wer die Zahl zuerst getippt hat."""
    try:
        v = int(str(value).strip())
    except ValueError:
        raise TipError("Enter a whole number.") from None
    if not 0 <= v <= TIP_MAX:
        raise TipError(f"Enter a number between 0 and {TIP_MAX}.")
    return v


def save_tip(db: Session, season: models.Season, user: models.User, value, locked: bool) -> models.Tip:
    if locked:
        raise TipError("Tips are closed – the teams are locked.")
    v = check_tip(value)
    tip = my_tip(db, season, user)
    from datetime import datetime, timezone
    if tip is None:
        tip = models.Tip(season_id=season.id, user_id=user.id, kind="t180", value=v,
                         updated_at=datetime.now(timezone.utc))
        db.add(tip)
    elif tip.value != v:  # updated_at = seit wann diese Zahl getippt ist (zählt bei gleichem Tipp)
        tip.value, tip.updated_at = v, datetime.now(timezone.utc)
    db.commit()
    return tip


def tip_payouts(rows: list[dict], cfg: dict, final: bool) -> dict:
    """180er-Tipp: nur wer genau trifft, bekommt den Jackpot - erst wenn die Zahl feststeht. Bei gleicher Zahl
    liegt vorn, wer sie zuerst getippt hat, also trifft immer höchstens einer. Setzt r["wins"].
    "to_ranking": Jackpot, der in die Ranking-Auszahlung geht (Turnier vorbei, keiner genau)."""
    for r in rows:
        r["wins"] = None
    jackpot = cfg.get("tip180_jackpot")
    if not jackpot or not final:
        return {"jackpot": False, "to_ranking": 0}
    if rows and rows[0]["diff"] == 0:
        rows[0]["wins"] = jackpot
        return {"jackpot": True, "to_ranking": 0}
    return {"jackpot": False, "to_ranking": jackpot}


def ranking_prizes(rows: list[dict], amounts: list, bonus: float = 0) -> list[float | None]:
    """Ranking-Auszahlung: Beträge ab Platz 1, ein Bonus (nicht gewonnener 180er-Jackpot) kommt im Verhältnis der
    Beträge dazu (100/60/40 + 50 -> 125/75/50). Gleichstand teilt. Setzt r["prize"]. Solange noch keiner Punkte hat,
    gibt es nichts zu verteilen."""
    for r in rows:
        r["prize"] = None
    paid = [a or 0 for a in amounts]
    total = sum(paid)
    if not rows or not total or rows[0]["points"] <= 0:
        return []
    eff = [round(a + bonus * a / total, 2) if a else None for a in paid]
    groups = _groups(rows, lambda r: r["points"])
    for g, prize in zip(groups, split_by_place(groups, eff)):
        for r in g:
            r["prize"] = prize
    return eff


def underdog_share(best: list, prize) -> float | None:
    """Gewinn pro Team beim besten Underdog: haben ihn mehrere (oder sind mehrere Picks gleichauf), wird geteilt."""
    owners = sum(len(u.owners) for u in best)
    return round(prize / owners, 2) if prize and owners else None


def tip_ranking(tip_list: list[models.Tip], actual: int) -> list[dict]:
    """Tipps nach Abstand zur (aktuellen) Zahl, mit Platz. Gleicher Abstand von oben und unten = gleicher Platz.
    Dieselbe Zahl mehrfach getippt: wer sie zuerst getippt hat, liegt vorn - die späteren kommen dahinter
    ("later": Zahl war schon vergeben)."""
    order: dict[int, int] = {}  # wie oft die Zahl schon vorher getippt wurde
    rows = []
    for t in sorted(tip_list, key=lambda t: (_aware(t.updated_at), t.id)):
        rows.append({"tip": t, "diff": abs(t.value - actual), "later": order.get(t.value, 0)})
        order[t.value] = order.get(t.value, 0) + 1
    rows.sort(key=lambda r: (r["diff"], r["later"], r["tip"].value, r["tip"].user.username.lower()))
    rank, prev = 0, None
    for i, r in enumerate(rows, start=1):
        if (r["diff"], r["later"]) != prev:
            rank, prev = i, (r["diff"], r["later"])
        r["rank"] = rank
    return rows


def _aware(dt):
    from datetime import timezone
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def overview(state) -> dict:
    """Alles für die Seite und die Kurzübersicht im Ranking."""
    cfg = settings(state.db, state.season)
    rows = state.leaderboard()
    zone = penalty_zone(rows, cfg["penalty"])
    ud = underdogs(state) if cfg["underdog"] else []
    best = [u for u in ud if ud and u.points == ud[0].points and u.points > 0]
    every = all_underdogs(state) if cfg["underdog"] else []
    best_possible = [u for u in every if every and u.points == every[0].points and u.points > 0]
    t180 = total_180s(state.db, state.season, state.matches, state.rules) if cfg["tip180"] else None
    tip_rows = tip_ranking(tips(state.db, state.season), t180["target"]) if t180 else []
    finished = state.champion_id is not None
    # Jackpot nur, wenn die Zahl feststeht (Turnier vorbei) - vorher wird gegen die Hochrechnung gerankt
    payout = tip_payouts(tip_rows, cfg, final=finished)
    ranking_prizes(rows, cfg["prizes"], payout["to_ranking"])
    return {"cfg": cfg, "rows": rows, "zone": zone, "underdogs": ud, "best_underdogs": best, "t180": t180,
            "underdog_share": underdog_share(best, cfg["underdog_prize"]), "jackpot_won": payout["jackpot"], "jackpot_to_ranking": payout["to_ranking"],
            "all_underdogs": every, "best_possible": best_possible,
            "tips": tip_rows, "my_tip": my_tip(state.db, state.season, state.user),
            "reference": reference_180(state.season),
            "finished": finished}
