"""Liga selbst definieren: feste Leg-Anzahl mit Unentschieden, Punkte für Sieg/Unentschieden/Niederlage,
nachträglich anpassen (Punkte jederzeit, Spielformat bis zum ersten Ergebnis)."""

import pytest
from conftest import double_answer
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import competitors, feed, models
from app import tournaments as tour
from app.darts import service
from app.darts.engine import DartsError, new_state, play
from app.darts.rating import compute_elo
from app.main import app

_n = iter(range(10**6))


def _league(db, n, **settings):
    ids = [[competitors.create_guest(db, f"L{next(_n)}").id] for _ in range(n)]
    return tour.create_tournament(db, "darts", "League", ids, {"start": 301, "legs": 2, "final_legs": 2, **settings},
                                  None, league_rounds=1)


def _leg(st, winner):
    """Ein Leg 301: Sieger wirft 180, 81, 40 (Checkout), der andere 0."""
    while True:
        if st.turn == winner:
            rest = st.remaining[winner]
            score = 180 if rest == 301 else (81 if rest == 121 else 40)
            play(st, score, 1 if score == rest else None)
            if score == rest:
                return
        else:
            play(st, 0)


# ---------------------------------------------------------------- Engine


def test_engine_fixed_legs_draw_and_win():
    st = new_state(301, 3, 2, legs_total=4)
    for w in (0, 1, 0):
        _leg(st, w)
        assert not st.finished
    assert st.last_leg
    _leg(st, 1)
    assert st.finished and st.draw and st.winner is None and st.legs_won == [2, 2]
    st = new_state(301, 3, 2, legs_total=4)
    for w in (0, 0, 0):  # 3:0 - es wird trotzdem weitergespielt (alle Legs zählen)
        _leg(st, w)
    assert not st.finished
    _leg(st, 1)
    assert st.finished and st.winner == 0 and not st.draw and st.legs_won == [3, 1]
    st = new_state(301, 2, 2, legs_total=3)  # ungerade: kein Unentschieden möglich
    for w in (0, 0, 1):
        _leg(st, w)
    assert st.winner == 0 and st.legs_won == [2, 1]
    with pytest.raises(DartsError):
        new_state(301, 1, 2, legs_total=13)
    st = new_state(301, 2, 2)  # normal: first to 2 - unverändert
    assert not st.last_leg
    _leg(st, 1)
    assert st.last_leg and not st.finished
    _leg(st, 1)
    assert st.winner == 1


# ---------------------------------------------------------------- Tabelle & Punkte


def test_points_and_draws_in_table(db):
    t = _league(db, 3, legs_format="fixed", legs=4, draws=True, points={"win": 3, "draw": 1, "loss": 0})
    assert tour.allows_draws(t) and tour.points_label(t) == "win 3 · draw 1 · loss 0"
    m1, m2, m3 = sorted(t.group_matches, key=lambda m: m.slot)
    service.record_tournament_result(db, t, m1, 2, 2)
    assert m1.is_draw and m1.is_played and m1.winner_id is None
    with pytest.raises(DartsError):
        service.record_tournament_result(db, t, m2, 3, 0)  # muss 4 Legs ergeben
    service.record_tournament_result(db, t, m2, 3, 1)
    service.record_tournament_result(db, t, m3, 1, 3)
    rows = tour.league_view(t)["rows"]
    assert sum(r.points for r in rows) == 3 + 3 + 1 + 1  # zwei Siege, ein Unentschieden
    assert sum(r.won for r in rows) == 2 and sum(r.lost for r in rows) == 2
    assert sum(r.drawn for r in rows) == 2 and rows[0].points >= rows[1].points >= rows[2].points
    assert t.status == "finished" and t.winner_entry_id == rows[0].entry.id
    # Ergebnis zurücksetzen: Unentschieden weg
    tour.clear_result(db, t, m1)
    assert not m1.is_draw and not m1.is_played and t.status == "running"


def test_no_draw_without_fixed_even_legs(db):
    t = _league(db, 2)  # first to 2 (alte/normale Liga): 2 Punkte pro Sieg
    m = t.group_matches[0]
    assert not tour.allows_draws(t) and tour.points_rule(t) == {"win": 2, "draw": 1, "loss": 0}
    with pytest.raises(ValueError):
        service.record_tournament_result(db, t, m, 2, 2)
    with pytest.raises(tour.TournamentError):
        tour.set_result(db, t, m, 1, 1)
    service.record_tournament_result(db, t, m, 2, 1)
    assert [r.points for r in tour.league_view(t)["rows"]] == [2, 0]
    t2 = tour.create_tournament(db, "darts", "KO", [[competitors.create_guest(db, f"K{next(_n)}").id] for _ in range(2)],
                                {"start": 301, "legs": 2, "final_legs": 2, "draws": True}, None)
    with pytest.raises(tour.TournamentError):
        tour.set_result(db, t2, t2.matches[0], 1, 1)  # K.-o.: nie Unentschieden


@pytest.mark.parametrize("pts", [{"win": 1, "draw": 1, "loss": 0}, {"win": 2, "draw": 0, "loss": 1},
                                 {"win": "x"}, {"win": 11}])
def test_invalid_points(pts):
    with pytest.raises(tour.TournamentError):
        tour.clean_points(pts)


# ---------------------------------------------------------------- Web: anlegen, spielen, anpassen


@pytest.fixture
def olli(db, make_user):
    make_user("olli")
    with TestClient(app) as c:
        c.post("/login", data={"username": "olli", "password": "secret123"})
        yield c


def _play_legs(c, db, game, winners):
    for w in winners:
        start_legs = sum(service.game_state(game).legs_won)
        while game.status == "live" and sum(service.game_state(game).legs_won) == start_legs:
            st = service.game_state(game)
            me = st.side(st.turn)
            if me == w:
                rest = st.remaining[me]
                score = 180 if rest == 301 else (81 if rest == 121 else 40)
                data = {"score": score, "seq": len(game.visits)}
                if score == rest:
                    data["darts"] = 1
            else:
                data = {"score": 0, "seq": len(game.visits)}
            dbl = double_answer(game, data["score"], data.get("darts"))
            if dbl is not None:
                data["double_darts"] = dbl
            c.post(f"/darts/games/{game.id}/visit", data=data)
            db.refresh(game)


def test_create_play_draw_and_adjust(olli, db):
    form = olli.get("/darts/leagues/new").text
    assert 'name="legs_format" value="fixed"' in form and 'name="pts_win"' in form and 'name="pts_draw"' in form
    r = olli.post("/darts/tournaments/new", data={
        "name": "Thursday League", "start": 301, "legs": 4, "final_legs": 4, "legs_format": "fixed",
        "guests": "Anna, Ben, Carl", "format": "league", "league_rounds": "1",
        "pts_win": "3", "pts_draw": "1", "pts_loss": "0"}, follow_redirects=False)
    assert r.status_code == 303, r.text[:500]
    t = db.scalar(select(models.Tournament).where(models.Tournament.name == "Thursday League"))
    assert t.settings["legs_format"] == "fixed" and t.settings["draws"] is True
    assert t.settings["points"] == {"win": 3, "draw": 1, "loss": 0}
    page = olli.get(f"/darts/tournaments/{t.id}").text
    assert "301 · 4 legs (draws possible)" in page and "win 3 · draw 1 · loss 0" in page and 'title="drawn">D<' in page

    # Spiel in der App: 2:2 -> Unentschieden
    tm = sorted(t.group_matches, key=lambda m: m.slot)[0]
    olli.post(f"/darts/tournaments/{t.id}/matches/{tm.id}/play")
    game = service.tournament_game(db, tm)
    assert game.legs_total == 4 and game.legs_to_win == 3
    assert "4 legs" in olli.get(f"/darts/games/{game.id}").text
    _play_legs(olli, db, game, [0, 1, 0, 1])
    db.refresh(game)
    db.refresh(tm)
    assert game.status == "finished" and game.is_draw and game.winner_id is None
    assert tm.is_draw and (tm.score1, tm.score2) == (2, 2)
    assert "🤝" in olli.get(f"/darts/games/{game.id}").text and "Draw" in olli.get(f"/darts/games/{game.id}").text
    assert "🤝" in olli.get(f"/darts/tournaments/{t.id}/matches/{tm.id}").text
    rows = tour.league_view(t)["rows"]
    assert [r.points for r in rows if r.played] == [1, 1]
    # Elo: Unentschieden bei gleicher Stärke -> keine Änderung, aber gezählt
    elo = compute_elo(db, [game])
    assert all(abs(v) < 1e-9 for v in elo.deltas[game.id].values())
    assert any(i.icon == "🤝" for i in feed.news(db, "darts", 20))

    # Einstellungen: Punkte ändern geht immer, Format nach dem ersten Ergebnis nicht mehr
    sp = olli.get(f"/darts/tournaments/{t.id}/settings").text
    assert "League settings" in sp and "can't be changed any more" in sp
    olli.post(f"/darts/tournaments/{t.id}/settings", data={
        "name": "Thursday League 2", "start": 301, "legs": 4, "legs_format": "fixed",
        "pts_win": "2", "pts_draw": "1", "pts_loss": "0"})
    db.refresh(t)
    assert t.name == "Thursday League 2" and t.settings["points"]["win"] == 2
    r = olli.post(f"/darts/tournaments/{t.id}/settings", data={
        "name": "Thursday League 2", "start": 501, "legs": 3, "legs_format": "first_to",
        "pts_win": "2", "pts_draw": "1", "pts_loss": "0"}, follow_redirects=True)
    assert "only be changed before the first result" in r.text
    db.refresh(t)
    assert t.settings["start"] == 301 and t.settings["legs_format"] == "fixed"


def test_settings_before_results_and_rights(olli, db, make_user):
    t = _league(db, 3)
    t.created_by_id = db.scalar(select(models.User.id).where(models.User.username == "olli"))
    db.commit()
    r = olli.post(f"/darts/tournaments/{t.id}/settings", data={
        "name": "Renamed", "start": 501, "legs": 6, "legs_format": "fixed", "pts_win": "3", "pts_draw": "1", "pts_loss": "0"})
    db.refresh(t)
    assert t.settings["legs_format"] == "fixed" and t.settings["legs"] == 6 and t.settings["draws"] is True
    assert t.settings["start"] == 501 and tour.points_label(t) == "win 3 · draw 1 · loss 0"
    make_user("eve")
    with TestClient(app) as c:
        c.post("/login", data={"username": "eve", "password": "secret123"})
        assert c.get(f"/darts/tournaments/{t.id}/settings").status_code == 403
        assert c.post(f"/darts/tournaments/{t.id}/settings", data={"name": "x"}).status_code == 403
    ko = tour.create_tournament(db, "darts", "Cup", [[competitors.create_guest(db, f"C{next(_n)}").id] for _ in range(2)],
                                {"start": 301, "legs": 1, "final_legs": 1}, None)
    assert olli.get(f"/darts/tournaments/{ko.id}/settings").status_code in (403, 404)


def test_beerpong_league_points(olli, db):
    r = olli.post("/beerpong/tournaments/new", data={
        "name": "Pong Liga", "mode": "random", "guests": "A, B, C, D", "format": "league", "league_rounds": "1",
        "cups": 6, "pts_win": "3", "pts_loss": "1"}, follow_redirects=False)
    assert r.status_code == 303
    t = db.scalar(select(models.Tournament).where(models.Tournament.name == "Pong Liga"))
    assert t.settings["points"] == {"win": 3, "draw": 1, "loss": 1} and not tour.allows_draws(t)
    tour.set_result(db, t, t.group_matches[0], 6, 2)
    assert sorted(r.points for r in tour.league_view(t)["rows"]) == [1, 3]
    page = olli.get(f"/beerpong/tournaments/{t.id}").text
    assert "win 3 · loss 1" in page and 'title="drawn"' not in page
    assert "League settings" in olli.get(f"/beerpong/tournaments/{t.id}/settings").text
