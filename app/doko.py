"""Doppelkopf: Tische, Punkte und Stats. Gespielt wird entweder mit Karten in der App (Logik in doko_cards.py, 4 oder
5 Plätze, freie Plätze übernimmt der Computer) oder mit echten Karten - dann ist die App der Punkteblock für 4-6 Leute.

Gezählt wird:
  gewonnen 1 · gegen die Alten 1 (Kontra gewinnt, kein Solo) · keine 90 / keine 60 / keine 30 / schwarz je 1 ·
  Re angesagt 2 · Kontra angesagt 2 · Sonderpunkte Fuchs, Doppelkopf,
  Charlie je 1 für die Partei, die sie macht (nicht im Solo).
Der Solist bekommt bzw. zahlt so viel wie alle Gegner zusammen (zu viert das Dreifache, zu fünft das Vierfache). Zu fünft
im normalen Spiel (2 gegen 3) bekommt jeder Gewinner die Punkte und jeder Verlierer dasselbe als Minus. Bock: Faktor 2,
4 oder 8. Wer anders zählt, gibt die Punkte selbst ein.

Dieselbe Rechnung steht für die Vorschau in static/doko.js - Änderungen immer an beiden Stellen.
"""

import copy
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import confirmations, models, push
from . import doko_cards as dc

MIN_PLAYERS, MAX_PLAYERS = 4, 6
LEVELS = ("Over 90", "Under 90", "Under 60", "Under 30", "Black")  # Augen der Verlierer
SAYS = ("Nothing", "{party}", "No 90", "No 60", "No 30", "Black")  # ab 2: Absagen, nur noch in alten Runden
EXTRAS = (("fox", "Fox caught", "Fuchs"), ("doko", "Doppelkopf", "40+ points in one trick, with five players 50+"),
          ("charlie", "Charlie", "last trick with the jack of clubs"))
FACTORS = (1, 2, 4, 8)  # Bockrunde ×2, doppelt ×4, dazu ggf. ein angesagtes Bock
COUNTS = ("zero", "plus")
BOT_NAMES = ("Karl", "Heidi", "Günther", "Erika")  # Computer-Spieler
STUCK_AFTER = 45  # Sekunden, nach denen der Computer für jemanden spielen darf


class DokoError(ValueError):
    """Meldung für den User."""


# ---------------------------------------------------------------- Rechnen


def breakdown(d: dict) -> list[tuple[str, int]]:
    """Woraus sich der Spielwert zusammensetzt (aus Sicht der Gewinner)."""
    if d.get("manual") is not None:
        return [("Entered by hand", d["manual"])]
    solo, re_won = len(d["re"]) == 1, d["winner"] == "re"
    parts = [("Won", 1)]
    if not re_won and not solo:
        parts.append(("Against the old ones", 1))
    parts += [(name, 1) for name in LEVELS[1:d["level"] + 1]]
    for key, party in (("say_re", "Re"), ("say_kontra", "Kontra")):
        n = d[key]
        if n:
            parts.append((f"{party} announced", 2))
        if n > 1:
            parts.append((f"{party}: {SAYS[n].lower()} announced", n - 1))
    if d.get("missed"):
        parts.append(("Their announcement missed", d["missed"]))
    if not solo:
        for key, name, _ in EXTRAS:
            r, k = d[key]
            for n, sign in ((r, 1 if re_won else -1), (k, -1 if re_won else 1)):
                if n:
                    parts.append((f"{name}{f' ×{n}' if n > 1 else ''}", sign * n))
    return parts


def round_value(d: dict) -> int:
    """Punkte pro Kopf für die Gewinner (kann durch Sonderpunkte der Verlierer auch negativ sein)."""
    return sum(n for _, n in breakdown(d)) * (1 if d.get("manual") is not None else d.get("factor", 1))


def round_points(d: dict, count: str = "zero") -> dict[int, int]:
    """{Platz: Punkte} für alle, die mitgespielt haben. zero = Plus/Minus, plus = nur die Gewinner schreiben auf."""
    v = round_value(d) * (1 if d["winner"] == "re" else -1)  # aus Sicht von Re
    solo = len(d["re"]) == 1
    out = {}
    for p in d["play"]:
        own = v * (len(d["play"]) - 1 if solo else 1) if p in d["re"] else -v
        out[p] = own if count == "zero" else max(own, 0)
    return out


def won_round(d: dict, pos: int) -> bool:
    return (pos in d["re"]) == (d["winner"] == "re")


def clean_round(raw: dict, n_players: int) -> dict:
    """Eingaben einer Runde prüfen. Ergebnis = was in DokoRound.data steht."""
    def num(key, lo, hi, value=None):
        v = raw.get(key) if value is None else value
        try:
            v = int(v or 0)
        except (TypeError, ValueError):
            raise DokoError("Invalid input.") from None
        if not lo <= v <= hi:
            raise DokoError("Invalid input.")
        return v

    seats = set(range(n_players))
    play = sorted(set(raw.get("play") or [])) if n_players > 4 else sorted(seats)
    if len(play) not in (4, 5) or not set(play) <= seats:
        raise DokoError("Four or five play a round.")
    re = sorted(set(raw.get("re") or []))
    if len(re) not in (1, 2) or not set(re) <= set(play):
        raise DokoError("Who was Re? Pick two players – or one for a solo.")
    if raw.get("winner") not in ("re", "kontra"):
        raise DokoError("Who won – Re or Kontra?")
    d = {"play": play, "re": re, "winner": raw["winner"], "level": num("level", 0, 4),
         "say_re": num("say_re", 0, 1), "say_kontra": num("say_kontra", 0, 1), "factor": num("factor", 1, 8) if raw.get("factor") else 1,
         "repeat": bool(raw.get("repeat")), "pitter": num("pitter", 0, 2), "manual": None}
    if d["factor"] not in FACTORS:
        raise DokoError("Invalid input.")
    for key, _, _ in EXTRAS:
        pair = raw.get(key) or (0, 0)
        d[key] = [0, 0] if len(re) == 1 else [num(key, 0, 4, pair[0] or 0), num(key, 0, 4, pair[1] or 0)]
    if raw.get("manual") not in (None, ""):
        d["manual"] = num("manual", 0, 200)
    return d


# ---------------------------------------------------------------- Tisch


def bots(db: Session) -> list[models.Competitor]:
    """Die Computer-Spieler (werden beim ersten Mal angelegt)."""
    out = []
    for i, name in enumerate(BOT_NAMES):
        c = db.scalar(select(models.Competitor).where(models.Competitor.bot_level == f"doko{i}"))
        if c is None:
            c = models.Competitor(name=f"Bot {name}", bot_level=f"doko{i}")
            db.add(c)
            db.flush()
        out.append(c)
    return out


def create_game(db: Session, ids: list[int], created_by: models.User | None, count: str = "zero", cents: int = 0,
                cards: bool = False, nines: bool = False, second_ten: bool = False, rng=None) -> models.DokoGame:
    """cards=True: in der App spielen - vier oder fünf Plätze, nur Mitglieder mit Konto oder Computer (bots())."""
    if cards and len(ids) not in (4, 5):
        raise DokoError("Four or five players sit at the table – free seats can be played by the computer.")
    if not MIN_PLAYERS <= len(ids) <= MAX_PLAYERS:
        raise DokoError("Doppelkopf needs 4 to 6 players at the table.")
    if len(set(ids)) != len(ids):
        raise DokoError("Each player can only sit at the table once.")
    people = db.scalars(select(models.Competitor).where(models.Competitor.id.in_(ids))).unique().all()
    if len(people) != len(ids) or any(c.is_bot and not (cards and c.bot_level.startswith("doko")) for c in people):
        raise DokoError("Unknown player.")
    if cards and any(c.is_guest for c in people):
        raise DokoError("Guests have no phone login – pick members or the computer.")
    if cards and all(c.is_bot for c in people):
        raise DokoError("At least one real player, please.")
    if count not in COUNTS or not 0 <= cents <= 100:
        raise DokoError("Invalid input.")
    g = models.DokoGame(options={"count": count, "cents": cents if count == "zero" else 0,
                                 **({"cards": True, "nines": nines and len(ids) == 4, "second_ten": second_ten} if cards else {})},
                        created_by_id=created_by.id if created_by else None)
    g.players = [models.DokoPlayer(position=i, competitor_id=cid) for i, cid in enumerate(ids)]
    db.add(g)
    db.flush()
    db.refresh(g, ["players"])
    if cards:
        g.deal = _fresh_deal(g, rng)
    db.commit()
    confirmations.request(db, "doko", g.id, ids, created_by, "Doppelkopf", f"/doko/games/{g.id}")
    if cards and created_by is not None:
        others = [c.user_id for c in people if c.user_id and c.user_id != created_by.id]
        try:
            push.send_to_users(db, others, "🃏 Doppelkopf", f"{created_by.username} is waiting for you at the table.",
                               f"/doko/games/{g.id}", tag=f"doko-{g.id}")
        except Exception:  # Push darf nie das Anlegen stören
            pass
    return g


# ---------------------------------------------------------------- Karten in der App


def seat_of(g: models.DokoGame, user: models.User | None) -> int | None:
    return next((p.position for p in g.players if user is not None and p.competitor.user_id == user.id), None)


def _bot_seats(g: models.DokoGame) -> set[int]:
    return {p.position for p in g.players if p.competitor.is_bot}


def _stamp(d: dict) -> dict:
    d["at"] = datetime.now(timezone.utc).isoformat()
    return d


def _fresh_deal(g: models.DokoGame, rng=None) -> dict:
    opt = g.options or {}
    d = dc.new_deal(next_dealer(g), opt.get("nines", False), opt.get("second_ten", False), rng, len(g.players))
    dc.run_bots(d, _bot_seats(g))
    return _stamp(d)


def stuck(g: models.DokoGame) -> bool:
    """Tut sich seit einer Weile nichts? Dann darf der Computer für den Betreffenden weiterspielen."""
    return bool(g.deal) and g.deal["phase"] != "done" and \
        datetime.now(timezone.utc) - datetime.fromisoformat(g.deal["at"]) > timedelta(seconds=STUCK_AFTER)


def act(db: Session, g: models.DokoGame, seat: int, what: str, value: str = "", n: int | None = None, rng=None) -> None:
    """Eine Aktion am Kartentisch: bid, play, say, next (neues Blatt), auto (Computer spielt für den, der fehlt).
    n = Anzahl gespielter Karten, die der Bildschirm kannte (gegen doppelte Tipps)."""
    db.refresh(g, with_for_update=True)
    if g.status != "live" or not g.in_app or not g.deal:
        raise DokoError("This table is closed.")
    d = copy.deepcopy(g.deal)
    try:
        if what == "next":
            if d["phase"] != "done":
                raise DokoError("This round isn't over yet.")
            d = _fresh_deal(g, rng)
        elif what == "bid":
            dc.bid(d, seat, value)
        elif what == "play":
            if n is not None and n != len(d["plays"]):
                raise DokoError("The table has moved on – please look again.")
            dc.play(d, seat, value)
        elif what == "say":
            dc.say(d, seat, int(value) if value.isdecimal() else value)
        elif what == "auto":
            if not stuck(g):
                raise DokoError("Give them a little more time.")
            if d["phase"] == "bid":
                for s in range(dc.seats(d)):
                    if d["phase"] == "bid" and d["bids"][s] is None and s != seat:
                        dc.bid(d, s, dc.bot_bid(d, s))
            elif dc.turn(d) != seat:
                dc.play(d, dc.turn(d), dc.bot_card(d, dc.turn(d)))
        else:
            raise DokoError("Invalid input.")
        dc.run_bots(d, _bot_seats(g))
    except dc.CardError as e:
        raise DokoError(str(e)) from None
    if d["phase"] == "done" and g.deal["phase"] != "done":
        data = dc.result(d)
        data["factor"] *= bock_factors(g)[0]
        g.rounds.append(models.DokoRound(seq=g.rounds[-1].seq + 1 if g.rounds else 0, dealer=d["dealer"], data=data))
    g.deal = _stamp(d)
    g.version += 1
    db.commit()


def table_view(g: models.DokoGame, seat: int | None) -> dict:
    """Zustand des Kartentischs für einen Spieler (JSON fürs Handy) - nur, was er sehen darf."""
    out = {"v": g.version, "status": g.status, "me": seat, "round": len(g.rounds) + (g.deal["phase"] != "done"),
           "totals": totals(g), "stuck": stuck(g), "bock_round": bock_state(g), **dc.view(g.deal, seat)}
    if g.deal["phase"] == "done" and g.rounds:
        r = g.rounds[-1].data
        pts = round_points(r, count_mode(g))
        out["result"] = {"winner": r["winner"], "eyes": r["eyes"], "re": r["re"], "kind": r["kind"], "parts": breakdown(r),
                         "factor": r["factor"], "pitter": r.get("pitter", 0), "value": round_value(r), "points": [pts[p.position] for p in g.players]}
    return out


def can_manage(user: models.User | None, g: models.DokoGame) -> bool:
    if user is None or g.status == "abandoned":
        return False
    return user.is_admin or g.created_by_id == user.id or any(p.competitor.user_id == user.id for p in g.players)


def next_dealer(g: models.DokoGame) -> int:
    if not g.rounds:
        return 0
    last = g.rounds[-1]
    return last.dealer if last.data.get("repeat") else (last.dealer + 1) % len(g.players)


def bock_factors(g: models.DokoGame) -> list[int]:
    """Faktoren der nächsten Spiele durch Bockrunden. Jeder Stich mit einem Pitter macht die folgenden Spiele - so viele,
    wie Leute am Tisch sitzen - doppelt; überlappen sich Bockrunden, zählt es vierfach, mehr nicht."""
    n = len(g.players)
    won = [r.data.get("pitter", 0) for r in g.rounds]
    return [2 ** min(sum(won[max(len(won) + k - n, 0):]), 2) for k in range(n)]


def bock_state(g: models.DokoGame) -> dict | None:
    """Für die Anzeige: Faktor des nächsten Spiels und wie viele Spiele er noch gilt."""
    f = bock_factors(g)
    return {"factor": f[0], "left": f.count(f[0])} if f[0] > 1 else None


def default_play(g: models.DokoGame, dealer: int) -> list[int]:
    """Wer spielt mit? Bis zu fünft alle; zu sechst setzt der Geber aus und der gegenüber."""
    n = len(g.players)
    out = {dealer, (dealer + 3) % 6} if n == 6 else set()
    return [i for i in range(n) if i not in out]


def _lock(db: Session, g: models.DokoGame, version: int) -> None:
    """Zeile sperren: von zwei gleichzeitigen Eingaben gewinnt die erste, die zweite sieht die neue Version."""
    db.refresh(g, with_for_update=True)
    if version != g.version:
        raise DokoError("Someone else changed the score pad in the meantime – please check the latest rounds.")
    if g.status != "live":
        raise DokoError("This table is closed.")


def save_round(db: Session, g: models.DokoGame, raw: dict, version: int, round_id: int | None = None) -> models.DokoRound:
    _lock(db, g, version)
    if g.in_app:
        raise DokoError("The app writes the score at this table.")
    data = clean_round(raw, len(g.players))
    if round_id is None:
        r = models.DokoRound(seq=g.rounds[-1].seq + 1 if g.rounds else 0, dealer=next_dealer(g), data=data)
        g.rounds.append(r)
    else:
        r = next((x for x in g.rounds if x.id == round_id), None)
        if r is None:
            raise DokoError("This round doesn't exist any more.")
        r.data = data
    g.version += 1
    db.commit()
    return r


def delete_round(db: Session, g: models.DokoGame, version: int, round_id: int) -> None:
    _lock(db, g, version)
    if g.in_app:
        raise DokoError("The app writes the score at this table.")
    r = next((x for x in g.rounds if x.id == round_id), None)
    if r is None:
        raise DokoError("This round doesn't exist any more.")
    g.rounds.remove(r)
    g.version += 1
    db.commit()


def finish(db: Session, g: models.DokoGame) -> None:
    db.refresh(g, with_for_update=True)
    if g.status != "live":
        raise DokoError("This table is closed.")
    if not g.rounds:
        raise DokoError("Enter at least one round first.")
    g.status, g.finished_at = "finished", datetime.now(timezone.utc)
    g.version += 1
    db.commit()


def reopen(db: Session, g: models.DokoGame) -> None:
    db.refresh(g, with_for_update=True)
    if g.status != "finished":
        raise DokoError("This table is still open.")
    g.status, g.finished_at = "live", None
    g.version += 1
    db.commit()


def abandon(db: Session, g: models.DokoGame) -> None:
    db.refresh(g, with_for_update=True)
    g.status = "abandoned"
    g.version += 1
    db.commit()


# ---------------------------------------------------------------- Auswertung


def count_mode(g: models.DokoGame) -> str:
    return (g.options or {}).get("count", "zero")


def signed(g: models.DokoGame, n: int) -> str:
    return f"{n:+d}" if count_mode(g) == "zero" and n else str(n)


def totals(g: models.DokoGame, count: str | None = None) -> list[int]:
    out = [0] * len(g.players)
    for r in g.rounds:
        for pos, n in round_points(r.data, count or count_mode(g)).items():
            out[pos] += n
    return out


def balances(g: models.DokoGame) -> list[int] | None:
    """Geld pro Platz in Cent (Summe 0) oder None. Abgerechnet wird gegen den Durchschnitt des Tisches - zu viert ist der
    immer 0, zu fünft (2 gegen 3) nicht."""
    cents = (g.options or {}).get("cents", 0)
    if not cents:
        return None
    tot, n = totals(g), len(g.players)
    exact = [(t * n - sum(tot)) * cents for t in tot]  # n-fach, damit es ganze Zahlen bleiben
    out = [x // n for x in exact]
    for i in sorted(range(n), key=lambda i: -(exact[i] % n))[:-sum(out)] if sum(out) else []:
        out[i] += 1  # Rundungs-Cents an die größten Reste
    return out


def standings(g: models.DokoGame) -> list[dict]:
    """Rangliste des Tisches: Platz, Punkte, gewonnene Runden, ggf. Geld (€)."""
    tot, money = totals(g), balances(g)
    rows = [{"pos": p.position, "competitor": p.competitor, "total": tot[p.position],
             "won": sum(won_round(r.data, p.position) for r in g.rounds if p.position in r.data["play"]),
             "played": sum(p.position in r.data["play"] for r in g.rounds),
             "money": money[p.position] / 100 if money else None} for p in g.players]
    for row in rows:
        row["rank"] = 1 + sum(t > row["total"] for t in tot)
    return sorted(rows, key=lambda r: (r["rank"], r["pos"]))


def sheet(g: models.DokoGame) -> list[dict]:
    """Der Block: pro Runde der neue Stand jedes Platzes, Punkte der Runde, Solist, Geber."""
    run, out = [0] * len(g.players), []
    for i, r in enumerate(g.rounds):
        pts = round_points(r.data, count_mode(g))
        for pos, n in pts.items():
            run[pos] += n
        out.append({"r": r, "no": i + 1, "points": pts, "totals": list(run), "value": round_value(r.data),
                    "solo": r.data["re"][0] if len(r.data["re"]) == 1 else None})
    return out


def settle(g: models.DokoGame) -> list[tuple[models.Competitor, models.Competitor, float]]:
    """Wer zahlt wem wie viel? Möglichst wenige Zahlungen (größter Verlierer an größten Gewinner)."""
    bal = dict(enumerate(balances(g) or []))
    who = {p.position: p.competitor for p in g.players}
    out = []
    while any(bal.values()):
        lo, hi = min(bal, key=bal.get), max(bal, key=bal.get)
        amount = min(-bal[lo], bal[hi])
        bal[lo] += amount
        bal[hi] -= amount
        out.append((who[lo], who[hi], amount / 100))
    return out


@dataclass
class DokoStats:
    competitor_id: int
    tables: int = 0
    tables_won: int = 0
    rounds: int = 0
    won: int = 0
    points: int = 0  # immer Plus/Minus gerechnet, damit alle Tische vergleichbar sind
    solos: int = 0
    solos_won: int = 0

    @property
    def win_pct(self) -> float:
        return 100 * self.won / self.rounds if self.rounds else 0

    @property
    def per_round(self) -> float:
        return self.points / self.rounds if self.rounds else 0


def compute_stats(db: Session, competitor_ids: list[int] | None = None) -> dict[int, DokoStats]:
    """Nur abgeschlossene Tische ohne Computer-Spieler; noch nicht bestätigte zählen für den Betreffenden nicht."""
    stats: dict[int, DokoStats] = {}
    pend = confirmations.pending_pairs(db, "doko")
    for g in db.scalars(select(models.DokoGame).where(models.DokoGame.status == "finished")):
        if g.has_bot:
            continue
        rank = {row["pos"]: row["rank"] for row in standings(g)}
        for p in g.players:
            cid = p.competitor_id
            if (competitor_ids is not None and cid not in competitor_ids) or (g.id, cid) in pend:
                continue
            s = stats.setdefault(cid, DokoStats(cid))
            s.tables += 1
            s.tables_won += rank[p.position] == 1
            for r in g.rounds:
                pts = round_points(r.data)
                if p.position not in pts:
                    continue
                won = won_round(r.data, p.position)
                s.rounds += 1
                s.won += won
                s.points += pts[p.position]
                if r.data["re"] == [p.position]:
                    s.solos += 1
                    s.solos_won += won
    return stats


def best_pairs(db: Session, limit: int = 5, min_rounds: int = 5) -> list[dict]:
    """Welche zwei gewinnen zusammen am häufigsten? (normale Spiele, abgeschlossene Tische)"""
    played, won, people = Counter(), Counter(), {}
    pend = confirmations.pending_pairs(db, "doko")
    for g in db.scalars(select(models.DokoGame).where(models.DokoGame.status == "finished")):
        if g.has_bot:
            continue
        cid = {p.position: p.competitor_id for p in g.players if (g.id, p.competitor_id) not in pend}
        people.update({p.competitor_id: p.competitor for p in g.players})
        for r in g.rounds:
            if len(r.data["re"]) != 2:
                continue
            for team, side in ((r.data["re"], "re"), ([p for p in r.data["play"] if p not in r.data["re"]], "kontra")):
                if len(team) == 2 and all(p in cid for p in team):
                    key = tuple(sorted(cid[p] for p in team))
                    played[key] += 1
                    won[key] += r.data["winner"] == side
    rows = [{"a": people[k[0]], "b": people[k[1]], "rounds": n, "won": won[k], "pct": 100 * won[k] / n}
            for k, n in played.items() if n >= min_rounds]
    return sorted(rows, key=lambda r: (-r["pct"], -r["rounds"]))[:limit]
