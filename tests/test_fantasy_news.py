"""Fantasy Darts in den News: erst nach dem Sperren, pro Spieltag zusammengefasst, am Ende Sieger."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import feed, models
from app.bracket import save_result
from app.main import app
from app.season import season_players

SINCE = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _team(db, season, user, name, ids, pm, ud):
    t = models.Team(season_id=season.id, user_id=user.id, name=name, is_active=True, playmaker_id=pm, underdog_id=ud)
    t.members = [models.TeamPlayer(player_id=i) for i in ids]
    db.add(t)
    db.commit()
    return t


def _round(db, season, rnd):
    return list(db.scalars(select(models.Match).where(models.Match.season_id == season.id, models.Match.round == rnd)
                           .order_by(models.Match.slot)))


def _play(db, rules, m, at, p1_wins=True, stats_p1=None):
    db.refresh(m)
    tw = rules.tournament.sets_to_win[m.round - 1]
    save_result(db, rules, m, tw if p1_wins else 0, 0 if p1_wins else tw, stats_p1 or {}, {})
    m.updated_at = at
    db.commit()


def _setup(db, season, rules, make_user):
    """Zwei Teams mit denselben Spielern aus den ersten Matches - so trifft jedes Ausscheiden beide."""
    r1 = _round(db, season, 1)
    ids = [x for m in r1[: rules.team.squad_size // 2 + 1] for x in (m.p1_id, m.p2_id)][: rules.team.squad_size]
    a, b = make_user("anna"), make_user("ben")
    _team(db, season, a, "Anna XI", ids, ids[0], ids[1])
    _team(db, season, b, "Ben XI", ids, ids[2], ids[3])
    return r1


def test_nothing_before_lock(db, season, rules, make_user):
    r1 = _setup(db, season, rules, make_user)
    _play(db, rules, r1[0], datetime.now(timezone.utc) - timedelta(hours=1))
    assert feed.fantasy_items(db, SINCE) == []


def test_matchday_items(db, season, rules, make_user):
    r1 = _setup(db, season, rules, make_user)
    season.teams_locked = True
    db.commit()
    day1 = datetime.now(timezone.utc) - timedelta(days=3)
    _play(db, rules, r1[0], day1, stats_p1={"ninedarter": 1})       # Spieler 0 (Anna Playmaker) gewinnt
    _play(db, rules, r1[1], day1 + timedelta(minutes=30), p1_wins=False)  # Spieler 3 (Ben Underdog) gewinnt
    items = feed.fantasy_items(db, SINCE)
    icons = [i.icon for i in items]
    assert icons.count("👑") == 1 and icons.count("⚡") == 1 and icons.count("💥") == 1 and "💎" in icons
    players = season_players(db, season)
    nine = next(i for i in items if i.icon == "💎")
    assert players[r1[0].p1_id].name in nine.text and "2 teams" in nine.text
    out = next(i for i in items if i.icon == "💥")
    assert out.text.startswith("Out: ") and players[r1[0].p2_id].name in out.text and "(2 teams)" in out.text
    lead = next(i for i in items if i.icon == "👑")
    assert "anna" in lead.text  # Playmaker hat den Neun-Darter
    assert any(i.icon == "🐶" and players[r1[1].p2_id].name in i.text and "ben" in i.text for i in items)
    assert all(i.sport == "fantasy" for i in items)
    # zweiter Spieltag ohne Führungswechsel: kein neues 👑
    _play(db, rules, r1[2], day1 + timedelta(days=1))
    _play(db, rules, r1[3], day1 + timedelta(days=1, minutes=30))
    assert [i.icon for i in feed.fantasy_items(db, SINCE)].count("👑") == 1
    # auf der Startseite, aber nicht auf der Darts-Seite
    assert any(i.sport == "fantasy" for i in feed.news(db, limit=50))
    assert not any(i.sport == "fantasy" for i in feed.news(db, "darts", 50))


def test_tournament_end(db, season, rules, make_user):
    _setup(db, season, rules, make_user)
    season.teams_locked = True
    db.commit()
    start = datetime.now(timezone.utc) - timedelta(days=20)
    for rnd in range(1, rules.tournament.num_rounds + 1):
        for m in _round(db, season, rnd):
            _play(db, rules, m, start + timedelta(days=2 * rnd, minutes=m.slot))
    items = feed.fantasy_items(db, SINCE)
    final = _round(db, season, rules.tournament.num_rounds)[0]
    champ = season_players(db, season)[final.winner_id].name
    assert any(i.icon == "🏆" and champ in i.text for i in items)
    end = next(i for i in items if i.icon == "🏁")
    assert "Fantasy Darts" in end.text
    assert max(items, key=lambda i: i.at).icon == "🏁"


def test_hub_shows_fantasy_news(db, season, rules, make_user):
    r1 = _setup(db, season, rules, make_user)
    season.teams_locked = True
    db.commit()
    _play(db, rules, r1[0], datetime.now(timezone.utc) - timedelta(hours=2))
    with TestClient(app) as c:
        c.post("/login", data={"username": "anna", "password": "secret123"})
        page = c.get("/").text
        assert "📰 News" in page and "takes the lead in Fantasy Darts" in page
