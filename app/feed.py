"""Neuigkeiten (Startseite und Darts): was zuletzt passiert ist - aus den vorhandenen Daten zusammengestellt.

Turniersieger (Darts und Beer Pong), beendete Spiele (mit Elo-Änderung), 180er, Finishes ab 100,
neu erreichte Erfolge und Fantasy Darts (Führungswechsel, Match des Tages, Ausgeschiedene, Neun-Darter,
bester Underdog, Turnierende). Nichts wird extra gespeichert.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .confirmations import pending_pairs, pending_tournament_pairs
from .darts.achievements import compute_achievements
from .darts.modes import TRAINING
from .darts.rating import aware, compute_elo

DAYS = 30


@dataclass
class Item:
    at: datetime
    icon: str
    text: str
    url: str | None = None
    sport: str = "darts"
    result: bool = False  # einfaches Spielergebnis (auf der Darts-Seite stehen die ohnehin unter "Recent games")


def _since() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=DAYS)


def _game_title(g: models.DartsGame) -> str:
    from .darts.modes import MODES
    return MODES[g.mode]["name"] if g.mode != "x01" else str(g.start_score)


def darts_items(db: Session, since: datetime) -> list[Item]:
    items: list[Item] = []
    elo = compute_elo(db)
    games = db.scalars(select(models.DartsGame).where(models.DartsGame.status == "finished",
                                                      models.DartsGame.finished_at >= since)).all()
    pend = pending_pairs(db)
    for g in games:
        at = aware(g.finished_at or g.created_at)
        if at < since or g.n_sides < 2 or g.mode in TRAINING or g.has_bot:
            continue
        if g.winning_side is None and not (g.is_draw and g.n_sides == 2):
            continue
        if any((g.id, p.competitor_id) in pend for p in g.players):
            continue  # noch nicht von allen bestätigt
        if g.winning_side is None:  # Unentschieden (Liga mit fester Leg-Anzahl)
            legs = [sum(1 for v in g.visits if v.checkout and g.side_of(v.position) == s) for s in range(2)]
            items.append(Item(at, "🤝", f"{g.side_name(0)} drew with {g.side_name(1)} {legs[0]}:{legs[1]}"
                                        f" ({_game_title(g)})", f"/darts/games/{g.id}", result=True))
            continue
        win = g.winning_side
        losers = [g.side_name(s) for s in range(g.n_sides) if s != win]
        score = ""
        if g.mode == "x01" and g.n_sides == 2:
            won = g.score_by_side()
            score = f" {won[win]}:{won[1 - win]}" + (" in sets" if g.match_format.sets_to_win else "")
        delta = elo.deltas.get(g.id, {}).get(g.side_players(win)[0].competitor_id)
        extra = f" · +{delta:.0f} Elo" if delta and round(delta) > 0 else ""
        items.append(Item(at, "🎯", f"{g.side_name(win)} beat {' & '.join(losers) if len(losers) < 3 else 'everyone'}"
                                    f"{score} ({_game_title(g)}){extra}", f"/darts/games/{g.id}", result=True))
    # Würfe: 180er und hohe Finishes (auch aus laufenden Spielen)
    q = (select(models.DartsVisit, models.DartsGame)
         .join(models.DartsGame, models.DartsGame.id == models.DartsVisit.game_id)
         .where(models.DartsGame.status != "abandoned", models.DartsGame.mode == "x01",
                (models.DartsVisit.score == 180) | (models.DartsVisit.checkout & (models.DartsVisit.score >= 100))))
    names: dict[int, str] = {}
    for v, g in db.execute(q):
        at = aware(v.created_at)
        if at < since:
            continue
        who = next(p.competitor for p in g.players if p.competitor_id == v.competitor_id)
        if who.is_bot or (g.id, v.competitor_id) in pend:
            continue  # die Würfe der Bots sind keine Neuigkeit
        name = names.get(v.competitor_id) or who.display_name
        names[v.competitor_id] = name
        if v.checkout:
            items.append(Item(at, "🧨", f"{name} checked out {v.score}", f"/darts/games/{g.id}"))
        else:
            items.append(Item(at, "🔥", f"{name} threw a 180", f"/darts/games/{g.id}"))
    # neue Erfolge (ohne die, die schon als Wurf oben stehen)
    shown = {"ton80", "ton_out", "champion"}
    people = {c.id: c for c in db.scalars(select(models.Competitor))}
    for cid, earned in compute_achievements(db).items():
        for e in earned:
            if e.at >= since and e.key not in shown and cid in people:
                items.append(Item(e.at, e.icon, f"{people[cid].display_name} unlocked “{e.name}”",
                                  f"/darts/players/{cid}"))
    return items


def tournament_items(db: Session, since: datetime) -> list[Item]:
    items = []
    pend_t = pending_tournament_pairs(db)
    for t in db.scalars(select(models.Tournament).where(models.Tournament.winner_entry_id.is_not(None))):
        at = aware(t.finished_at or t.created_at)
        entry = next((e for e in t.entries if e.id == t.winner_entry_id), None)
        if at < since or entry is None or any((t.id, c.id) in pend_t for c in entry.competitors):
            continue
        base = "/beerpong" if t.sport == "beerpong" else "/darts"
        items.append(Item(at, "🏆", f"{entry.display_name} won {t.name}", f"{base}/tournaments/{t.id}", t.sport))
    return items


def beerpong_items(db: Session, since: datetime) -> list[Item]:
    items = []
    pend = pending_pairs(db, "beerpong")
    for g in db.scalars(select(models.BeerpongGame).where(models.BeerpongGame.status == "finished",
                                                          models.BeerpongGame.winner_side.is_not(None))):
        at = aware(g.finished_at or g.created_at)
        if at < since or any((g.id, p.competitor_id) in pend for p in g.players):
            continue
        w = g.winner_side
        hits = (g.hits1, g.hits2) if w == 1 else (g.hits2, g.hits1)
        items.append(Item(at, "🍺", f"{g.team_name(w)} beat {g.team_name(3 - w)} {hits[0]}:{hits[1]}",
                          f"/beerpong/games/{g.id}", "beerpong", result=True))
    return items


def doko_items(db: Session, since: datetime) -> list[Item]:
    from . import doko
    items = []
    pend = pending_pairs(db, "doko")
    for g in db.scalars(select(models.DokoGame).where(models.DokoGame.status == "finished")):
        at = aware(g.finished_at or g.created_at)
        if at < since or g.has_bot or any((g.id, p.competitor_id) in pend for p in g.players):
            continue
        top = [r for r in doko.standings(g) if r["rank"] == 1]
        who = _names([r["competitor"].display_name for r in top])
        items.append(Item(at, "🃏", f"{who} won the Doppelkopf table ({doko.signed(g, top[0]['total'])},"
                                    f" {_plural(len(g.rounds), 'round')})", f"/doko/games/{g.id}", "doko", result=True))
    return items


# ---------------------------------------------------------------- 🏆 Fantasy Darts

NINE = "ninedarter"


def _plural(n: int, word: str = "team") -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def fantasy_items(db: Session, since: datetime) -> list[Item]:
    """Fantasy Darts der aktiven Saison - erst nach dem Sperren (vorher sind die Teams geheim).

    Pro Spieltag (Tag, an dem Ergebnisse eingetragen wurden): Führungswechsel, Match des Tages (die meisten
    Punkte für die Teams), ausgeschiedene Spieler, die viele Teams haben (eine Zeile), neuer bester Underdog.
    Pro Match: Neun-Darter. Am Ende: Weltmeister und Fantasy-Sieger.
    """
    from . import sidebets
    from .config_store import season_rules
    from .scoring import multiplier, player_scores, side_points
    from .season import SeasonNotImported, get_season
    from .web.common import State, _fmt_points as pts, local_date

    try:
        season = get_season(db)
    except SeasonNotImported:
        return []
    state = State(db, season, season_rules(db, season), None)
    teams = state.active_teams
    if not teams or not state.locked:
        return []
    rules, players = state.rules, state.players
    final = rules.tournament.num_rounds
    played = sorted((m for m in state.matches if m.is_played and m.updated_at and m.p1_id and m.p2_id),
                    key=lambda m: aware(m.updated_at))
    if not played:
        return []
    owners: dict[int, list[models.Team]] = {}
    for t in teams:
        for pid in t.player_ids:
            owners.setdefault(pid, []).append(t)
    min_hit = max(2, -(-len(teams) // 4))  # "trifft viele": mind. 2 Teams bzw. ein Viertel aller Teams
    underdog_on = sidebets.settings(db, season)["underdog"]

    def name(pid: int) -> str:
        return players[pid].name

    def won_pts(m: models.Match) -> float:
        w1 = m.winner_id == m.p1_id
        return side_points(rules, m.round, True, m.sets_p1 if w1 else m.sets_p2, m.sets_p2 if w1 else m.sets_p1,
                           (m.stats_p1 if w1 else m.stats_p2) or {})

    def score_line(m: models.Match) -> str:
        w1 = m.winner_id == m.p1_id
        loser = m.p2_id if w1 else m.p1_id
        a, b = (m.sets_p1, m.sets_p2) if w1 else (m.sets_p2, m.sets_p1)
        return f"{name(m.winner_id)} {a}–{b} {name(loser)}"

    items: list[Item] = []
    days: dict = {}
    for m in played:
        days.setdefault(local_date(m.updated_at), []).append(m)
        at = aware(m.updated_at)
        if at < since:
            continue
        url = f"/fantasy/matches/{m.id}"
        for pid, stats in ((m.p1_id, m.stats_p1), (m.p2_id, m.stats_p2)):
            if int((stats or {}).get(NINE, 0) or 0):
                k = len(owners.get(pid, []))
                items.append(Item(at, "💎", f"Nine-darter by {name(pid)}!" + (f" · in {_plural(k)}" if k else ""),
                                  url, "fantasy"))
        if m.round == final:
            items.append(Item(at, "🏆", f"{name(m.winner_id)} wins the {rules.name}", url, "fantasy"))

    prev_leaders: list[int] | None = None
    prev_best: set[int] = set()
    upto: list[models.Match] = []
    for ms in days.values():
        upto += ms
        at = aware(ms[-1].updated_at) + timedelta(seconds=1)  # nach den Matches des Tages
        scores = player_scores(rules, upto)
        rows = state._ranked(scores)
        top = [r for r in rows if r["rank"] == 1 and r["points"] > 0]
        leaders = sorted(r["team"].id for r in top)
        finished = any(m.round == final for m in ms)
        if at >= since:
            if finished and top:
                who = _names([r["team"].user.username for r in top])
                team = f"{top[0]['team'].name}, " if len(top) == 1 else ""
                items.append(Item(at, "🏁", f"{who} win{'s' if len(top) == 1 else ''} Fantasy Darts"
                                            f" ({team}{pts(top[0]['points'])} pts)", "/fantasy", "fantasy"))
            elif top and leaders != prev_leaders:
                if len(top) == 1:
                    t = top[0]["team"]
                    text = f"{t.user.username} takes the lead in Fantasy Darts ({t.name}, {pts(top[0]['points'])} pts)"
                elif len(top) <= 3:
                    text = (f"{_names([r['team'].user.username for r in top])} share the lead in Fantasy Darts"
                            f" ({pts(top[0]['points'])} pts)")
                else:
                    text = f"{len(top)} teams share the lead in Fantasy Darts ({pts(top[0]['points'])} pts)"
                items.append(Item(at, "👑", text, "/fantasy", "fantasy"))
            # Ausgeschieden: eine Zeile pro Spieltag, die meistgewählten zuerst
            out = sorted(((len(owners.get(lo, [])), lo) for m in ms if m.round < final
                          for lo in [m.p2_id if m.winner_id == m.p1_id else m.p1_id]), key=lambda x: (-x[0], name(x[1])))
            out = [(k, lo) for k, lo in out if k >= min_hit]
            if out:
                shown = [f"{name(lo)} ({_plural(k) if i == 0 else k})" for i, (k, lo) in enumerate(out[:3])]
                more = f" +{len(out) - 3} more" if len(out) > 3 else ""
                items.append(Item(at, "💥", f"Out: {', '.join(shown)}{more}", f"/fantasy/players/{out[0][1]}",
                                  "fantasy"))
            # Match des Tages: die meisten Punkte für die Teams (Punkte des Siegers x Multiplikatoren der Besitzer)
            impact = {m.id: won_pts(m) * sum(multiplier(rules, t, m.winner_id) for t in owners.get(m.winner_id, []))
                      for m in ms if m.round < final}
            if impact and max(impact.values()) > 0 and len(ms) > 1:
                m = max((m for m in ms if m.id in impact), key=lambda m: impact[m.id])
                k = len(owners[m.winner_id])
                items.append(Item(aware(m.updated_at), "⚡", f"Match of the day: {score_line(m)} · "
                                  f"+{pts(won_pts(m))} pts for {_plural(k)}", f"/fantasy/matches/{m.id}", "fantasy"))
        if underdog_on:
            picked = {t.underdog_id for t in teams if t.underdog_id}
            best_pts = max((scores[p].points for p in picked if p in scores), default=0)
            best = {p for p in picked if p in scores and scores[p].points == best_pts} if best_pts > 0 else set()
            if at >= since and best and best != prev_best and not finished:
                pids = sorted(best, key=name)
                who = _names(sorted({t.user.username for p in pids for t in teams if t.underdog_id == p}))
                verb = "is" if len(pids) == 1 else "are"
                items.append(Item(at, "🐶", f"{_names([name(p) for p in pids])} {verb} now the best underdog pick"
                                            f" ({pts(best_pts)} pts) – {who}", "/fantasy/side-bets#underdog",
                                  "fantasy"))
            prev_best = best
        prev_leaders = leaders
    return items


def news(db: Session, sport: str | None = None, limit: int = 12, results: bool = True) -> list[Item]:
    """Die neuesten Ereignisse (sport = "darts" / "beerpong" / "doko" / "fantasy" / None für alles;
    results=False ohne Spielergebnisse)."""
    since = _since()
    items = tournament_items(db, since)
    if sport in (None, "fantasy"):
        items += fantasy_items(db, since)
    if sport in (None, "darts"):
        items += darts_items(db, since)
    if sport in (None, "beerpong"):
        items += beerpong_items(db, since)
    if sport in (None, "doko"):
        items += doko_items(db, since)
    items = [i for i in items if (not sport or i.sport == sport) and (results or not i.result)]
    return sorted(items, key=lambda i: i.at, reverse=True)[:limit]
