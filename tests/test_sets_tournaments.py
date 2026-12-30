"""Turniere und Ligen in Sets: Format, Finale mit eigener Set-Zahl, Ergebnis in Sets, Tabelle, Einstellungen."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import competitors, models
from app import tournaments as tour
from app.darts import service
from app.darts.engine import DartsError
from app.main import app


def _login(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


@pytest.fixture
def olli(db, make_user):
    make_user("olli")
    c = _login("olli")
    yield c
    c.__exit__(None, None, None)


def _win_leg(db, game, side):
    """Seite `side` gewinnt das laufende Leg (301: 180, 121), die andere wirft 0."""
    while True:
        st = service.game_state(game)
        mine = st.side(st.turn) == side
        done = mine and st.remaining[side] == 121
        service.add_visit(db, game, (121 if done else 180) if mine else 0, 3 if done else None, len(game.visits))
        db.refresh(game)
        if done:
            return


def _create(olli, db, names, **data):
    r = olli.post("/darts/tournaments/new", data={
        "name": "Set Cup", "start": 301, "legs": 1, "final_legs": 5, "legs_format": "sets", "sets": 1, "final_sets": 2,
        "guests": ", ".join(names), "pts_win": 2, "pts_draw": 1, "pts_loss": 0, **data}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return db.get(models.Tournament, int(r.headers["location"].rsplit("/", 1)[1]))


def test_knockout_in_sets(olli, db):
    t = _create(olli, db, ["A1", "B1", "C1", "D1"], boards=1)
    assert (t.settings["sets"], t.settings["final_sets"], t.settings["legs"], t.settings["final_legs"]) == (1, 2, 1, 1)
    url = f"/darts/tournaments/{t.id}"
    page = olli.get(url).text
    assert "301 · first to 1 set (final 2), 1 leg per set" in page
    user = db.scalar(select(models.User).where(models.User.username == "olli"))
    semis = [m for m in t.matches if m.round == 1]
    for m in semis:
        g = service.start_tournament_game(db, t, m, user)
        assert g.match_format.sets_to_win == 1
        _win_leg(db, g, 0)
        db.refresh(m)
        assert (m.score1, m.score2) == (1, 0)
    db.refresh(t)
    final = next(m for m in t.matches if m.round == 2)
    g = service.start_tournament_game(db, t, final, user)
    assert g.match_format.sets_to_win == 2
    for side in (0, 1):
        _win_leg(db, g, side)
    tv = olli.get(f"{url}/tv").text
    assert "Set 3 · Leg 1 · sets 1 : 1 · legs 0 : 0" in tv
    _win_leg(db, g, 1)
    db.refresh(final)
    db.refresh(t)
    assert (final.score1, final.score2, final.winner_id) == (1, 2, final.entry2_id) and t.status == "finished"
    # Undo öffnet das Finale wieder
    service.undo_last(db, g)
    db.refresh(final)
    assert not final.is_played and service.game_state(g).sets_won == [1, 1]


def test_manual_result_counts_sets(olli, db):
    t = _create(olli, db, ["A2", "B2", "C2", "D2"], sets=2, final_sets=3, legs=3)
    m = next(m for m in t.matches if m.round == 1)
    page = olli.get(f"/darts/tournaments/{t.id}/matches/{m.id}").text
    assert "sets won by each player" in page and 'max="2"' in page
    for bad in ((3, 1), (2, 2), (1, 0)):
        with pytest.raises(DartsError, match="first to 2 sets"):
            service.record_tournament_result(db, t, m, *bad)
    service.record_tournament_result(db, t, m, 2, 1)
    assert (m.score1, m.score2) == (2, 1)


def test_group_stage_in_sets(olli, db):
    t = _create(olli, db, ["A3", "B3", "C3", "D3"], format="groups", groups=1, advance=2, sets=2, final_sets=3, legs=2)
    assert all(service.match_format(t, m).sets_to_win == 2 for m in t.group_matches)
    assert "sets difference" in olli.get(f"/darts/tournaments/{t.id}").text


def test_league_in_sets(olli, db):
    t = _create(olli, db, ["A4", "B4", "C4"], format="league", sets=2, legs=1, tie_rule="draw")
    url = f"/darts/tournaments/{t.id}"
    assert t.is_league and t.settings["sets"] == 2 and t.settings["draws"] is False and t.settings["tie_rule"] == "decider"
    user = db.scalar(select(models.User).where(models.User.username == "olli"))
    form = {"name": "Set League", "start": 301, "pts_win": 2, "pts_draw": 1, "pts_loss": 0}
    # vor dem ersten Ergebnis änderbar: auf Legs und zurück
    olli.post(f"{url}/settings", data={**form, "legs_format": "first_to", "legs": 2, "sets": 2, "tie_rule": "decider"})
    db.refresh(t)
    assert t.settings["sets"] == 0 and service.match_format(t).sets_to_win == 0
    olli.post(f"{url}/settings", data={**form, "legs_format": "sets", "legs": 2, "sets": 3})
    db.refresh(t)
    assert service.match_format(t).sets_to_win == 3 and t.settings["legs"] == 2
    olli.post(f"{url}/settings", data={**form, "legs_format": "sets", "legs": 1, "sets": 2})
    db.refresh(t)
    m = t.group_matches[0]
    g = service.start_tournament_game(db, t, m, user)
    for side in (0, 1, 0):
        _win_leg(db, g, side)
    db.refresh(m)
    db.refresh(t)
    assert (m.score1, m.score2) == (2, 1)
    top = tour.standings(t)[0][0]
    assert top.entry.id == m.entry1_id and (top.points, top.diff) == (2, 1)
    page = olli.get(url).text
    assert "first to 2 sets, 1 leg per set" in page and "sets difference" in page
    # mit Ergebnis gesperrt; Name und Punkte gehen weiter (gesperrte Felder kommen als hidden mit)
    olli.post(f"{url}/settings", data={**form, "legs_format": "sets", "legs": 1, "sets": 3})
    db.refresh(t)
    assert t.settings["sets"] == 2
    assert 'type="hidden" name="sets" value="2"' in olli.get(f"{url}/settings").text
    olli.post(f"{url}/settings", data={**form, "name": "Renamed", "legs_format": "sets", "legs": 1, "sets": 2, "pts_win": 3})
    db.refresh(t)
    assert t.name == "Renamed" and tour.standings(t)[0][0].points == 3


def test_sets_validation_and_legs_unchanged(olli, db):
    base = {"name": "X", "start": 301, "legs": 2, "final_legs": 3, "guests": "E5, F5", "legs_format": "sets"}
    for bad in ({"sets": 0}, {"sets": 8}, {"sets": "x"}, {"final_sets": 9}):
        r = olli.post("/darts/tournaments/new", data={**base, "sets": 2, "final_sets": 3, **bad})
        assert r.status_code == 400 and "Pick 1-7 sets" in r.text, bad
    ids = [[competitors.create_guest(db, n).id] for n in ("G5", "H5")]
    t = tour.create_tournament(db, "darts", "Old", ids, {"start": 501, "legs": 2, "final_legs": 3}, None)
    m = t.matches[0]
    assert service.sets_for(t, m) == 0 and service.match_format(t, m).legs_to_win == 3
    page = olli.get(f"/darts/tournaments/{t.id}").text
    assert "501 · first to 2, final first to 3" in page
