"""Turniere (gemeinsam für Darts und Bierpong): K.-o. oder Gruppenphase + K.-o.

K.-o.: Setzliste wie im Profisport - 1 gegen den Letzten, 2 gegen den Vorletzten ... so verteilt, dass sich
die Topgesetzten erst spät treffen. Ist die Teilnehmerzahl keine Zweierpotenz, bekommen die
Topgesetzten ein Freilos (bye) und stehen direkt in Runde 2.

Gruppenphase: Einträge werden nach Setzliste "in Schlangenlinie" auf die Gruppen verteilt (A B C C B A ...),
in jeder Gruppe spielt jeder gegen jeden. Tabelle: Siege, dann Differenz (Legs bzw. Becher), dann
erzielte Legs/Becher, dann direkter Vergleich. Sind alle Gruppenspiele gespielt, entsteht der K.-o.-Baum
automatisch - bei zwei Qualifikanten pro Gruppe über Kreuz (A1-B2, B1-A2), damit sich Gruppengegner
nicht gleich wiedersehen.
"""

import random
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from . import models, push  # push: Benachrichtigung, wenn ein Match eine Scheibe bekommt


class TournamentError(ValueError):
    """Meldung für den User."""


GROUP_LETTERS = "ABCDEFGHIJKLMNOP"


def group_label(group_no: int) -> str:
    return f"Group {GROUP_LETTERS[group_no]}"


def bracket_order(size: int) -> list[int]:
    """Setzplätze in Baum-Reihenfolge, z. B. 8 -> [1, 8, 4, 5, 2, 7, 3, 6]."""
    order = [1, 2]
    while len(order) < size:
        n = 2 * len(order) + 1
        order = [x for s in order for x in (s, n - s)]
    return order[:size] if size > 1 else [1]


def round_title(round_no: int, num_rounds: int) -> str:
    left = num_rounds - round_no
    return {0: "Final", 1: "Semi-finals", 2: "Quarter-finals"}.get(left, f"Round of {2 ** (left + 1)}")


def match_title(t: models.Tournament, m: models.TournamentMatch) -> str:
    if t.is_league:
        return f"Matchday {m.matchday}" if m.matchday else "League"
    return group_label(m.group_no) if m.group_no is not None else round_title(m.round, t.num_rounds)


def is_final(t: models.Tournament, m: models.TournamentMatch) -> bool:
    return m.group_no is None and t.num_rounds > 0 and m.round == t.num_rounds


DEFAULT_POINTS = {"win": 2, "draw": 1, "loss": 0}


def points_rule(t: models.Tournament) -> dict:
    """Punkte pro Sieg / Unentschieden / Niederlage (Liga einstellbar, sonst 2/1/0)."""
    return {**DEFAULT_POINTS, **((t.settings or {}).get("points") or {})}


def allows_draws(t: models.Tournament) -> bool:
    """Unentschieden gibt es nur in Ligen, deren Spiele eine feste, gerade Zahl an Legs haben (Darts)."""
    return t.is_league and bool((t.settings or {}).get("draws"))


def suggested_groups(n: int) -> int:
    """Vorschlag: Gruppen mit 3-5 Einträgen."""
    return max(1, min(len(GROUP_LETTERS), round(n / 4)))


# ---------------------------------------------------------------- Anlegen


def create_tournament(db: Session, sport: str, name: str, entries: list[list[int]], settings: dict,
                      created_by: models.User | None, shuffle: bool = False,
                      entry_names: list[str | None] | None = None,
                      groups: int | None = None, advance: int = 2,
                      league_rounds: int | None = None) -> models.Tournament:
    """entries = Teilnehmer-ID-Listen (1 pro Eintrag bei Darts, mehrere bei Bierpong-Teams), in Setz-Reihenfolge.
    groups = Anzahl Gruppen (None = reines K.-o.), advance = Qualifikanten pro Gruppe.
    league_rounds = 1 (Hinrunde) oder 2 (Hin- und Rückrunde): Liga statt K.-o. / Gruppen."""
    name = " ".join(name.split())
    if not 1 <= len(name) <= 80:
        raise TournamentError("The tournament needs a name (max. 80 characters).")
    n = len(entries)
    if not 2 <= n <= 64:
        raise TournamentError("A tournament needs 2 to 64 entries.")
    flat = [cid for e in entries for cid in e]
    if len(flat) != len(set(flat)):
        raise TournamentError("Each player can only be entered once.")
    if league_rounds is not None:
        if league_rounds not in (1, 2):
            raise TournamentError("A league has one round or a home and away round.")
        if n > MAX_LEAGUE:
            raise TournamentError(f"A league can have at most {MAX_LEAGUE} entries.")
        groups = None
    elif groups is not None:
        if not 1 <= groups <= len(GROUP_LETTERS):
            raise TournamentError(f"Choose 1 to {len(GROUP_LETTERS)} groups.")
        if n < 2 * groups:
            raise TournamentError(f"{groups} groups need at least {2 * groups} entries (2 per group).")
        smallest = n // groups
        if not 1 <= advance < smallest:
            raise TournamentError(f"With groups of {smallest} at most {smallest - 1} can go through per group.")
        if groups * advance < 2:
            raise TournamentError("At least two entries must reach the knockout stage.")

    names = list(entry_names or [None] * n)
    order = list(range(n))
    if shuffle:
        random.shuffle(order)
    settings = dict(settings)
    if league_rounds is not None:
        settings.update(format="league", groups=1, rounds=league_rounds)
    elif groups is not None:
        settings.update(format="groups", groups=groups, advance=advance)

    t = models.Tournament(sport=sport, name=name, settings=settings,
                          created_by_id=created_by.id if created_by else None)
    t.entries = [models.TournamentEntry(seed=seed, name=names[i], members=[
                     models.TournamentEntryMember(position=p, competitor_id=cid) for p, cid in enumerate(entries[i])])
                 for seed, i in enumerate(order, start=1)]
    db.add(t)
    db.flush()

    if league_rounds is not None:
        _build_groups(t, 1, league_rounds)
    elif groups is None:
        _build_bracket(t, _seeded_slots(t.entries))
    else:
        _build_groups(t, groups)
    assign_boards(t)
    db.commit()
    db.refresh(t)
    from . import confirmations  # hier, um einen Import-Kreis zu vermeiden
    confirmations.request(db, "tournament", t.id, flat, created_by, ("League" if t.is_league else "Tournament")
                          + f" “{t.name}”", f"/{'beerpong' if sport == 'beerpong' else 'darts'}/tournaments/{t.id}")
    return t


def _seeded_slots(entries: list[models.TournamentEntry]) -> list[models.TournamentEntry | None]:
    """Einträge (beste zuerst) auf die Plätze von Runde 1 verteilen; None = Freilos."""
    size = 1
    while size < len(entries):
        size *= 2
    return [entries[s - 1] if s <= len(entries) else None for s in bracket_order(size)]


def _build_bracket(t: models.Tournament, slots: list[models.TournamentEntry | None]) -> None:
    """K.-o.-Baum aus den Plätzen von Runde 1 (Länge = Zweierpotenz) anlegen, Freilose auflösen."""
    size = len(slots)
    rounds = size.bit_length() - 1
    first = []
    for r in range(1, rounds + 1):
        for s in range(size >> r):
            m = models.TournamentMatch(round=r, slot=s)
            if r == 1:
                a, b = slots[2 * s], slots[2 * s + 1]
                m.entry1_id, m.entry2_id = (a.id if a else None), (b.id if b else None)
                first.append(m)
            t.matches.append(m)
    for m in first:
        if (m.entry1_id is None) != (m.entry2_id is None):  # Freilos
            m.bye = True
            advance_winner(t, m, m.entry1_id or m.entry2_id, 0, 0)


def _round_robin(items: list) -> list[tuple]:
    """Jeder gegen jeden, nach Spieltagen geordnet (Kreis-Methode): [(Spieltag, a, b), ...].
    Der erste Eintrag wechselt Heim/Auswärts, damit niemand immer zuerst wirft."""
    xs = list(items) + ([None] if len(items) % 2 else [])
    n = len(xs)
    pairs = []
    for day in range(1, n):
        for i in range(n // 2):
            a, b = xs[i], xs[n - 1 - i]
            if i == 0 and day % 2 == 0:
                a, b = b, a
            if a is not None and b is not None:
                pairs.append((day, a, b))
        xs = [xs[0], xs[-1], *xs[1:-1]]
    return pairs


MAX_LEAGUE = 24


def _build_groups(t: models.Tournament, groups: int, rounds: int = 1) -> None:
    by_group: dict[int, list[models.TournamentEntry]] = {g: [] for g in range(groups)}
    for i, e in enumerate(t.entries):  # Schlangenlinie: A B C C B A A B C ...
        lap, pos = divmod(i, groups)
        e.group_no = pos if lap % 2 == 0 else groups - 1 - pos
        by_group[e.group_no].append(e)
    slot = 0
    for g, members in by_group.items():
        first = _round_robin(members)
        days = max((d for d, _, _ in first), default=0)
        legs = first + [(d + days, b, a) for d, a, b in first] if rounds == 2 else first  # Rückrunde getauscht
        for day, a, b in legs:
            t.matches.append(models.TournamentMatch(round=0, slot=slot, group_no=g, matchday=day,
                                                    entry1_id=a.id, entry2_id=b.id))
            slot += 1


# ---------------------------------------------------------------- Ergebnisse


def _match_at(t: models.Tournament, round_no: int, slot: int) -> models.TournamentMatch | None:
    return next((m for m in t.matches if m.round == round_no and m.slot == slot and m.group_no is None), None)


def next_match(t: models.Tournament, m: models.TournamentMatch) -> models.TournamentMatch | None:
    if m.group_no is not None:
        return None
    return _match_at(t, m.round + 1, m.slot // 2)


def knockout_started(t: models.Tournament) -> bool:
    return bool(t.ko_matches)


def advance_winner(t: models.Tournament, m: models.TournamentMatch, winner_id: int | None, s1: int, s2: int) -> None:
    """Ergebnis setzen. K.-o.: Sieger rückt weiter. Gruppe: letztes Gruppenspiel -> K.-o.-Baum entsteht.
    winner_id None = Unentschieden (nur Liga)."""
    if winner_id is None and not (t.is_league and m.group_no is not None):
        raise TournamentError("Only league matches can end in a draw.")
    m.winner_id, m.score1, m.score2 = winner_id, s1, s2
    m.is_draw = winner_id is None
    m.updated_at = datetime.now(timezone.utc)
    if m.group_no is not None:
        if t.is_league:
            _settle_league(t)
        elif not knockout_started(t) and all(x.is_played for x in t.group_matches):
            _build_bracket(t, _knockout_slots(t))
    else:
        nxt = next_match(t, m)
        if nxt is None:  # Finale
            t.status, t.winner_entry_id, t.finished_at = "finished", winner_id, datetime.now(timezone.utc)
        elif m.slot % 2 == 0:
            nxt.entry1_id = winner_id
        else:
            nxt.entry2_id = winner_id
    assign_boards(t)


def _settle_league(t: models.Tournament) -> None:
    """Liga: sind alle Spiele gespielt, ist der Tabellenerste Meister (nach Änderungen neu bestimmt)."""
    if all(x.is_played for x in t.group_matches):
        leader = standings(t)[0][0].entry.id
        if t.winner_entry_id != leader:
            t.status, t.winner_entry_id, t.finished_at = "finished", leader, datetime.now(timezone.utc)
    elif t.status == "finished":
        t.status, t.winner_entry_id, t.finished_at = "running", None, None


def can_change(t: models.Tournament, m: models.TournamentMatch) -> bool:
    """K.-o.: solange das Folgematch kein Ergebnis hat. Gruppe: solange der K.-o. nicht begonnen hat."""
    if m.bye:
        return False
    if m.group_no is not None:
        return not knockout_started(t)
    nxt = next_match(t, m)
    return nxt is None or not nxt.is_played


def _locked_reason(t: models.Tournament, m: models.TournamentMatch) -> str:
    if m.group_no is not None:
        return "The knockout stage has already started – reset it first."
    return "The next match already has a result – reset that one first."


def set_result(db: Session, t: models.Tournament, m: models.TournamentMatch, score1: int, score2: int) -> None:
    """Ergebnis eintragen (Legs bzw. Becher)."""
    if m.entry1_id is None or m.entry2_id is None:
        raise TournamentError("Both sides of this match are not known yet.")
    if m.is_played and not can_change(t, m):
        raise TournamentError(_locked_reason(t, m))
    if score1 < 0 or score2 < 0:
        raise TournamentError("Scores can't be negative.")
    if score1 == score2:
        if not allows_draws(t):
            raise TournamentError("Enter a result with a winner (no draws).")
        advance_winner(t, m, None, score1, score2)
    else:
        advance_winner(t, m, m.entry1_id if score1 > score2 else m.entry2_id, score1, score2)
    db.commit()


def clear_result(db: Session, t: models.Tournament, m: models.TournamentMatch, commit: bool = True) -> None:
    if not m.is_played:
        return
    if not can_change(t, m):
        raise TournamentError(_locked_reason(t, m))
    if m.group_no is None:
        nxt = next_match(t, m)
        if nxt is None:
            t.status, t.winner_entry_id, t.finished_at = "running", None, None
        elif m.slot % 2 == 0:
            nxt.entry1_id = None
        else:
            nxt.entry2_id = None
    m.winner_id, m.score1, m.score2, m.updated_at = None, 0, 0, datetime.now(timezone.utc)
    m.is_draw = False
    m.board = None  # Match muss neu gespielt werden -> kommt wieder in die Warteschlange
    if t.is_league:
        _settle_league(t)
    assign_boards(t)
    if commit:
        db.commit()


def reset_knockout(db: Session, t: models.Tournament) -> None:
    """K.-o.-Baum wieder entfernen (nur mit Gruppenphase und solange dort nichts gespielt ist)."""
    if not t.has_groups or not knockout_started(t):
        raise TournamentError("There is no knockout stage to reset.")
    if any(m.is_played and not m.bye for m in t.ko_matches):
        raise TournamentError("Knockout matches already have results – reset those first.")
    for m in t.ko_matches:
        t.matches.remove(m)
        db.delete(m)
    t.status, t.winner_entry_id, t.finished_at = "running", None, None
    assign_boards(t)
    db.commit()


# ---------------------------------------------------------------- Gruppentabellen


@dataclass
class Standing:
    entry: models.TournamentEntry
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    score_for: int = 0
    score_against: int = 0
    points: int = 0
    beaten: set = field(default_factory=set)  # IDs der geschlagenen Gegner (direkter Vergleich)

    @property
    def diff(self) -> int:
        return self.score_for - self.score_against


def standings(t: models.Tournament) -> dict[int, list[Standing]]:
    """Gruppentabellen, bereits sortiert: Punkte, Differenz, erzielte Legs/Becher, direkter Vergleich."""
    pts = points_rule(t)
    table: dict[int, dict[int, Standing]] = {}
    for e in t.entries:
        if e.group_no is not None:
            table.setdefault(e.group_no, {})[e.id] = Standing(e)
    for m in t.group_matches:
        if not m.is_played:
            continue
        a, b = table[m.group_no][m.entry1_id], table[m.group_no][m.entry2_id]
        for me, other, sf, sa in ((a, b, m.score1, m.score2), (b, a, m.score2, m.score1)):
            me.played += 1
            me.score_for += sf
            me.score_against += sa
            if m.is_draw:
                me.drawn += 1
                me.points += pts["draw"]
            elif m.winner_id == me.entry.id:
                me.won += 1
                me.points += pts["win"]
                me.beaten.add(other.entry.id)
            else:
                me.lost += 1
                me.points += pts["loss"]
    out = {}
    for g, rows in sorted(table.items()):
        rows = sorted(rows.values(), key=lambda s: (-s.points, -s.diff, -s.score_for, s.entry.seed))
        # Direkter Vergleich bei Gleichstand in Punkten, Differenz und erzielten Punkten (zwei Einträge)
        for i in range(len(rows) - 1):
            x, y = rows[i], rows[i + 1]
            if (x.points, x.diff, x.score_for) == (y.points, y.diff, y.score_for) and x.entry.id in y.beaten:
                rows[i], rows[i + 1] = y, x
        out[g] = rows
    return out


def _knockout_slots(t: models.Tournament) -> list[models.TournamentEntry | None]:
    advance = int(t.settings.get("advance", 2))
    table = standings(t)
    groups = [table[g] for g in sorted(table)]
    q = [[rows[r].entry for r in range(min(advance, len(rows)))] for rows in groups]
    n_groups = len(q)
    power_of_two = n_groups >= 2 and n_groups & (n_groups - 1) == 0
    if advance == 2 and power_of_two:
        # Über Kreuz: A1-B2 und C1-D2 in der oberen Hälfte, B1-A2 und D1-C2 in der unteren
        top = [x for i in range(0, n_groups, 2) for x in (q[i][0], q[i + 1][1])]
        bottom = [x for i in range(0, n_groups, 2) for x in (q[i + 1][0], q[i][1])]
        return top + bottom
    # Sonst: erst alle Gruppensieger (nach Bilanz), dann alle Zweiten ... in die normale Setzliste
    by_rank = []
    for r in range(advance):
        rank_rows = [rows[r] for rows in groups if r < len(rows)]
        by_rank += [s.entry for s in sorted(rank_rows, key=lambda s: (-s.points, -s.diff, -s.score_for))]
    return _seeded_slots(by_rank)


# ---------------------------------------------------------------- Anzeige & Rechte


def can_organize(user: models.User | None, t: models.Tournament) -> bool:
    return user is not None and (user.is_admin or t.created_by_id == user.id)


def entry_by_id(t: models.Tournament, entry_id: int | None) -> models.TournamentEntry | None:
    return next((e for e in t.entries if e.id == entry_id), None)


def columns(t: models.Tournament) -> list[dict]:
    """Für die Baum-Anzeige: K.-o.-Runden als Spalten, Matches paarweise gruppiert (für die Verbindungslinien)."""
    n = t.num_rounds
    cols = []
    for r in range(1, n + 1):
        ms = sorted((m for m in t.ko_matches if m.round == r), key=lambda m: m.slot)
        cols.append({"round": r, "title": round_title(r, n), "groups": [ms[i:i + 2] for i in range(0, len(ms), 2)]})
    return cols


def group_view(t: models.Tournament) -> list[dict]:
    """Für die Anzeige: pro Gruppe Tabelle (mit Markierung der Qualifikanten) und Spiele."""
    advance = int((t.settings or {}).get("advance", 2))
    table = standings(t)
    return [{"no": g, "label": "Table" if t.is_league else group_label(g), "rows": rows,
             "advance": 1 if t.is_league else advance,
             "matches": [m for m in t.group_matches if m.group_no == g]}
            for g, rows in table.items()]


def league_view(t: models.Tournament) -> dict:
    """Liga: Tabelle und Spieltage (der erste mit offenen Spielen ist der aktuelle)."""
    days: dict[int, list[models.TournamentMatch]] = {}
    for m in sorted(t.group_matches, key=lambda m: (m.matchday or 0, m.slot)):
        days.setdefault(m.matchday or 0, []).append(m)
    current = next((d for d, ms in days.items() if not all(m.is_played for m in ms)), None)
    rows = standings(t).get(0, [])
    return {"rows": rows, "current": current, "rounds": int(t.settings.get("rounds", 1)),
            "draws": allows_draws(t) or any(r.drawn for r in rows), "points_label": points_label(t),
            "days": [{"no": d, "matches": ms, "done": all(m.is_played for m in ms), "current": d == current}
                     for d, ms in days.items()]}


def league_summary(t: models.Tournament) -> dict:
    """Für die Ligaliste: aktueller Spieltag und Tabellenführer."""
    view = league_view(t)
    rows = view["rows"]
    return {"current": view["current"], "days": len(view["days"]),
            "leader": rows[0].entry if rows and rows[0].played else None,
            "played": sum(1 for m in t.group_matches if m.is_played), "total": len(t.group_matches)}


def points_label(t: models.Tournament) -> str:
    """z. B. "win 3 · draw 1 · loss 0" (Unentschieden nur, wenn möglich)."""
    p = points_rule(t)
    parts = [f"win {p['win']}"] + ([f"draw {p['draw']}"] if allows_draws(t) else []) + [f"loss {p['loss']}"]
    return " · ".join(parts)


def clean_points(points: dict) -> dict:
    """Punkte für Sieg / Unentschieden / Niederlage prüfen (ganze Zahlen, Sieg > Unentschieden >= Niederlage)."""
    clean = {}
    for k in ("win", "draw", "loss"):
        raw = points.get(k)
        try:
            clean[k] = DEFAULT_POINTS[k] if raw in (None, "") else int(raw)
        except (TypeError, ValueError):
            raise TournamentError("Points must be whole numbers.") from None
        if not -10 <= clean[k] <= 10:
            raise TournamentError("Points must be between -10 and 10.")
    if not clean["win"] > clean["draw"] >= clean["loss"]:
        raise TournamentError("A win must be worth more than a draw, and a draw at least as much as a loss.")
    return clean


def update_league(db: Session, t: models.Tournament, name: str, points: dict, format_settings: dict | None = None) -> None:
    """Liga nachträglich anpassen: Name und Punkte jederzeit (die Tabelle rechnet neu),
    Spielformat (format_settings, z. B. Legs) nur, solange noch kein Ergebnis eingetragen ist."""
    if not t.is_league:
        raise TournamentError("Only leagues can be changed like this.")
    name = " ".join(name.split())
    if not 1 <= len(name) <= 80:
        raise TournamentError("The league needs a name (max. 80 characters).")
    settings = dict(t.settings or {})
    # Ältere Ligen haben nicht alle Schlüssel gespeichert - fehlende zählen mit ihrem Standardwert
    defaults = {"start": 501, "legs": 2, "legs_format": "first_to", "tie_rule": "decider", "sudden_death": 0, "sets": 0}
    if format_settings and any(settings.get(k, defaults[k]) != format_settings[k] for k in defaults if k in format_settings):
        if any(m.is_played for m in t.matches):
            raise TournamentError("The match format can only be changed before the first result.")
        settings.update(format_settings)
    settings["points"] = clean_points(points)
    t.name, t.settings = name, settings
    _settle_league(t)  # Meister neu bestimmen (Punkte können die Reihenfolge ändern)
    db.commit()


def format_label(t: models.Tournament) -> str:
    if t.is_league:
        return "league" + (" · home & away" if int(t.settings.get("rounds", 1)) == 2 else "")
    return "groups + knockout" if t.has_groups else "knockout"


def running(db: Session, sport: str, limit: int = 3) -> list[models.Tournament]:
    return list(db.scalars(select(models.Tournament).where(models.Tournament.sport == sport,
                                                           models.Tournament.status == "running")
                           .order_by(models.Tournament.created_at.desc()).limit(limit)))


# ---------------------------------------------------------------- Turnier-Stats pro Teilnehmer


@dataclass
class EntryResult:
    entry: models.TournamentEntry
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    score_for: int = 0
    score_against: int = 0
    out_round: int | None = None  # K.-o.-Runde, in der verloren wurde
    out_in_groups: bool = False
    place: str = "Still in"
    rank: int = 0  # für die Sortierung: 0 = Champion, kleiner = besser

    @property
    def diff(self) -> int:
        return self.score_for - self.score_against


def entry_results(t: models.Tournament) -> list[EntryResult]:
    """Bilanz und Platzierung jedes Eintrags über das ganze Turnier (Gruppe + K.-o., ohne Freilose)."""
    res = {e.id: EntryResult(e) for e in t.entries}
    for m in t.matches:
        if not m.is_played or m.bye:
            continue
        for eid, sf, sa in ((m.entry1_id, m.score1, m.score2), (m.entry2_id, m.score2, m.score1)):
            r = res[eid]
            r.played += 1
            r.score_for += sf
            r.score_against += sa
            if m.is_draw:
                r.drawn += 1
            elif m.winner_id == eid:
                r.won += 1
            else:
                r.lost += 1
                if m.group_no is None:
                    r.out_round = m.round
    if t.is_league:
        done = all(m.is_played for m in t.group_matches)
        for pos, st in enumerate(standings(t).get(0, []), start=1):
            r = res[st.entry.id]
            r.rank = pos - 1
            r.place = "Champion" if done and pos == 1 else f"{pos}{_ordinal(pos)}"
        return sorted(res.values(), key=lambda r: r.rank)
    n = t.num_rounds
    in_ko = {eid for m in t.ko_matches for eid in (m.entry1_id, m.entry2_id) if eid}
    for r in res.values():
        if t.winner_entry_id == r.entry.id:
            r.place, r.rank = "Champion", 0
        elif r.out_round is not None:
            left = n - r.out_round  # 0 = im Finale verloren
            r.place = "Runner-up" if left == 0 else round_title(r.out_round, n).replace("Round of", "Last")
            r.rank = 1 + left
        elif t.has_groups and knockout_started(t) and r.entry.id not in in_ko:
            r.out_in_groups, r.place, r.rank = True, "Group stage", 100
        else:
            r.place, r.rank = "Still in", 50
    return sorted(res.values(), key=lambda r: (r.rank, -r.won, -r.diff, -r.score_for, r.entry.seed))


def _ordinal(n: int) -> str:
    return "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def organizes_match(db: Session, match_id: int | None, user: models.User | None) -> bool:
    """Ist der User Organisator des Turniers, zu dem dieses Match gehört?"""
    if not match_id or user is None:
        return False
    tm = db.get(models.TournamentMatch, match_id)
    return tm is not None and can_organize(user, db.get(models.Tournament, tm.tournament_id))


def hall_of_fame(db: Session, sport: str, leagues: bool | None = None) -> list[tuple[models.Competitor, int]]:
    """Titel pro Teilnehmer (bei Teams zählt der Titel für jedes Mitglied).
    leagues=True nur Ligen, False nur Turniere, None beides."""
    titles: dict[int, int] = {}
    people: dict[int, models.Competitor] = {}
    pending = None
    for t in db.scalars(select(models.Tournament).where(models.Tournament.sport == sport,
                                                        models.Tournament.status == "finished")):
        if leagues is not None and t.is_league != leagues:
            continue
        if pending is None:
            from .confirmations import pending_tournament_pairs
            pending = pending_tournament_pairs(db)
        champ = entry_by_id(t, t.winner_entry_id)
        for c in champ.competitors if champ else []:
            if (t.id, c.id) in pending:
                continue  # noch nicht bestätigt
            titles[c.id] = titles.get(c.id, 0) + 1
            people[c.id] = c
    return sorted(((people[cid], n) for cid, n in titles.items()), key=lambda x: (-x[1], x[0].display_name.lower()))


# ---------------------------------------------------------------- Scheiben / Tische


def board_count(t: models.Tournament) -> int:
    return int((t.settings or {}).get("boards") or 0)


def _playable(m: models.TournamentMatch) -> bool:
    return m.entry1_id is not None and m.entry2_id is not None and not m.is_played and not m.bye


def _queue_key(t: models.Tournament):
    """Reihenfolge der Warteschlange: Gruppenspiele nach Spieltag, innerhalb eines Spieltags die Gruppen
    abwechselnd (A, B, C, A, B, C ...), danach K.-o. nach Runde."""
    per_round: dict[int, int] = {}
    index: dict[int, int] = {}
    seen: dict[int, int] = {}
    for g in {e.group_no for e in t.entries if e.group_no is not None}:
        per_round[g] = max(1, sum(1 for e in t.entries if e.group_no == g) // 2)
    for m in sorted(t.group_matches, key=lambda m: m.slot):
        index[m.id or id(m)] = seen.get(m.group_no, 0)
        seen[m.group_no] = seen.get(m.group_no, 0) + 1

    def key(m: models.TournamentMatch):
        if m.group_no is not None:
            k = index.get(m.id or id(m), 0)
            per = per_round.get(m.group_no, 1)
            day = m.matchday if m.matchday is not None else k // per
            return (0, day, k % per, m.group_no)  # Spieltag, dann Gruppen abwechselnd (A, B, A, B ...)
        return (1, m.round, m.slot, 0)
    return key


BOARD_CALLS = push.BOARD_CALLS  # Session.info: Matches, die gerade eine Scheibe bekommen haben


def assign_boards(t: models.Tournament) -> None:
    """Freie Scheiben mit den nächsten spielbaren Matches belegen (ohne dass jemand doppelt spielt)."""
    n = board_count(t)
    if n <= 0:
        return
    for m in t.matches:
        if m.board is None or m.is_played:
            continue
        # Scheiben, die es nicht (mehr) gibt, und Matches, denen (z. B. nach einem Reset davor) wieder ein
        # Gegner fehlt, geben ihre Scheibe frei - sie kommen später ganz normal wieder in die Warteschlange.
        if m.board > n or not _playable(m):
            m.board = None
    active = [m for m in t.matches if m.board is not None and _playable(m)]
    busy_boards = {m.board for m in active}
    busy_entries = {eid for m in active for eid in (m.entry1_id, m.entry2_id)}
    queue = sorted((m for m in t.matches if m.board is None and _playable(m)), key=_queue_key(t))
    for board in range(1, n + 1):
        if board in busy_boards:
            continue
        nxt = next((m for m in queue if m.entry1_id not in busy_entries and m.entry2_id not in busy_entries), None)
        if nxt is None:
            break
        nxt.board = board
        queue.remove(nxt)
        busy_entries |= {nxt.entry1_id, nxt.entry2_id}
        sess = object_session(t)
        if sess is not None:  # nach dem Commit bekommen die Spieler eine Push-Nachricht (app/push.py)
            sess.info.setdefault(BOARD_CALLS, []).append(nxt)


def set_boards(db: Session, t: models.Tournament, n: int) -> None:
    if not 0 <= n <= 32:
        raise TournamentError("Choose between 0 (no boards) and 32.")
    t.settings = {**(t.settings or {}), "boards": n}
    if n == 0:
        for m in t.matches:
            if not m.is_played:
                m.board = None
    assign_boards(t)
    db.commit()


def board_view(t: models.Tournament, limit: int = 6) -> dict:
    """Für die Anzeige: was auf welcher Scheibe läuft, und was als Nächstes kommt."""
    n = board_count(t)
    on_board = {m.board: m for m in t.matches if m.board is not None and _playable(m)}
    queue = sorted((m for m in t.matches if m.board is None and _playable(m)), key=_queue_key(t))
    return {"n": n, "boards": [(b, on_board.get(b)) for b in range(1, n + 1)], "queue": queue[:limit],
            "waiting": len(queue)}
