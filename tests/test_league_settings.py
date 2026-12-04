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


# ---------------------------------------------------------------- Gleichstand vor dem letzten Leg


from app.darts.engine import MatchFormat  # noqa: E402


def test_format_draw_at_n_minus_one():
    f = MatchFormat(6, draw_at=5)
    assert f.outcome([5, 5]) == ("draw", None) and f.outcome([6, 4]) == ("win", 0) and f.outcome([5, 4]) is None
    assert f.valid_final(5, 5) and f.valid_final(4, 6) and not f.valid_final(6, 5) and not f.valid_final(5, 4)
    assert f.draws_possible and f.describe() == "first to 6 legs · 5:5 is a draw"
    st = new_state(301, 2, 2, fmt=MatchFormat(2, draw_at=1))
    _leg(st, 0)
    assert st.last_leg  # Leg-Gewinn von Seite 1 -> 1:1 = Unentschieden, beendet das Spiel
    _leg(st, 1)
    assert st.finished and st.draw and st.winner is None and st.legs_won == [1, 1]


def test_format_two_clear_legs():
    f = MatchFormat(6, win_by=2)
    assert f.outcome([6, 5]) is None and f.outcome([7, 5]) == ("win", 0) and f.outcome([6, 4]) == ("win", 0)
    assert f.outcome([9, 10]) is None and f.outcome([9, 11]) == ("win", 1)
    assert f.valid_final(7, 5) and f.valid_final(10, 12) and f.valid_final(6, 3)
    assert not f.valid_final(6, 5) and not f.valid_final(8, 5) and not f.valid_final(5, 5)
    assert not f.draws_possible
    sd = MatchFormat(6, win_by=2, sudden_death=7)  # bei 7:7 entscheidet ein Leg
    assert sd.outcome([7, 7]) is None and sd.outcome([8, 7]) == ("win", 0) and sd.outcome([7, 8]) == ("win", 1)
    assert sd.outcome([7, 6]) is None and sd.valid_final(8, 7) and not sd.valid_final(9, 7)
    assert sd.describe() == "first to 6 legs · two clear legs (sudden death at 7:7)"
    # im Spiel: first to 2, zwei Legs Vorsprung
    st = new_state(301, 2, 2, fmt=MatchFormat(2, win_by=2))
    for w in (0, 1, 0):
        _leg(st, w)
    assert not st.finished and st.legs_won == [2, 1] and st.side(st.turn) == 1 and not st.last_leg  # 2:2 ginge weiter
    _leg(st, 0)
    assert st.finished and st.winner == 0 and st.legs_won == [3, 1]


@pytest.mark.parametrize("fmt,sides", [(MatchFormat(6, draw_at=4), 2), (MatchFormat(6, draw_at=5), 3),
                                       (MatchFormat(6, win_by=3), 2), (MatchFormat(6, win_by=2, sudden_death=5), 2),
                                       (MatchFormat(6, draw_at=5, win_by=2), 2), (MatchFormat(3, legs_total=4, win_by=2), 2)])
def test_format_invalid(fmt, sides):
    with pytest.raises(DartsError):
        fmt.check(sides)


def _rule_league(db, legs, **rule):
    t = _league(db, 2, legs=legs, final_legs=legs, legs_format="first_to", **rule)
    return t, t.group_matches[0]


def test_league_tie_rule_draw_manual_and_played(olli, db):
    t, tm = _rule_league(db, 3, tie_rule="draw", draws=True)
    assert service.match_format(t, tm) == MatchFormat(3, draw_at=2)
    with pytest.raises(DartsError, match="can't be a final score"):
        service.record_tournament_result(db, t, tm, 3, 2)
    service.record_tournament_result(db, t, tm, 2, 2)
    assert tm.is_draw and [r.points for r in tour.league_view(t)["rows"]] == [1, 1]
    # gespielt: first to 2, 1:1 = Unentschieden
    t2, tm2 = _rule_league(db, 2, tie_rule="draw", draws=True)
    t2.created_by_id = db.scalar(select(models.User.id).where(models.User.username == "olli"))
    db.commit()
    olli.post(f"/darts/tournaments/{t2.id}/matches/{tm2.id}/play")
    game = service.tournament_game(db, tm2)
    assert game.options == {"draw_at": 1} and "1:1 is a draw" in olli.get(f"/darts/games/{game.id}").text
    _play_legs(olli, db, game, [0, 1])
    db.refresh(game)
    db.refresh(tm2)
    assert game.status == "finished" and game.is_draw and tm2.is_draw and (tm2.score1, tm2.score2) == (1, 1)
    assert all(abs(v) < 1e-9 for v in compute_elo(db, [game]).deltas[game.id].values())


def test_league_two_clear_legs_played_and_manual(olli, db):
    t, tm = _rule_league(db, 2, tie_rule="two_clear", sudden_death=3)
    t.created_by_id = db.scalar(select(models.User.id).where(models.User.username == "olli"))
    db.commit()
    assert service.match_format(t, tm) == MatchFormat(2, win_by=2, sudden_death=3)
    for a, b in ((2, 1), (3, 3), (5, 3)):
        with pytest.raises(DartsError):
            service.record_tournament_result(db, t, tm, a, b)
    olli.post(f"/darts/tournaments/{t.id}/matches/{tm.id}/play")
    game = service.tournament_game(db, tm)
    assert game.options == {"win_by": 2, "sudden_death": 3}
    _play_legs(olli, db, game, [0, 1, 0])  # 2:1 - weiter
    db.refresh(game)
    assert game.status == "live"
    _play_legs(olli, db, game, [1, 0, 1])  # 2:2, 3:2, 3:3 - Sudden Death
    db.refresh(game)
    assert game.status == "live" and service.game_state(game).last_leg
    _play_legs(olli, db, game, [1])  # 3:4
    db.refresh(game)
    db.refresh(tm)
    assert game.status == "finished" and (tm.score1, tm.score2) == (3, 4) and tm.winner_id == tm.entry2_id
    # von Hand: 4:2 ist ein mögliches Ergebnis
    t2, tm2 = _rule_league(db, 2, tie_rule="two_clear", sudden_death=0)
    service.record_tournament_result(db, t2, tm2, 4, 2)
    assert tm2.winner_id == tm2.entry1_id


def test_web_create_and_change_tie_rule(olli, db):
    form = olli.get("/darts/leagues/new").text
    assert 'name="tie_rule" value="two_clear"' in form and 'name="sd_extra"' in form
    r = olli.post("/darts/tournaments/new", data={
        "name": "Draw League", "start": 501, "legs": 6, "final_legs": 6, "legs_format": "first_to",
        "tie_rule": "draw", "guests": "Anna, Ben", "format": "league", "league_rounds": "1",
        "pts_win": "3", "pts_draw": "1", "pts_loss": "0"}, follow_redirects=False)
    assert r.status_code == 303
    t = db.scalar(select(models.Tournament).where(models.Tournament.name == "Draw League"))
    assert t.settings["tie_rule"] == "draw" and t.settings["draws"] is True and t.settings["sudden_death"] == 0
    assert "501 · first to 6 legs · 5:5 is a draw" in olli.get(f"/darts/tournaments/{t.id}").text
    # Einstellungen: auf "2 Legs Vorsprung, Sudden Death bei 7:7" ändern (noch kein Ergebnis)
    sp = olli.get(f"/darts/tournaments/{t.id}/settings").text
    assert '"tie": "draw"' in sp
    olli.post(f"/darts/tournaments/{t.id}/settings", data={
        "name": "Draw League", "start": 501, "legs": 6, "legs_format": "first_to", "tie_rule": "two_clear",
        "sd_extra": "2", "pts_win": "3", "pts_draw": "1", "pts_loss": "0"})
    db.refresh(t)
    assert t.settings["tie_rule"] == "two_clear" and t.settings["sudden_death"] == 7 and t.settings["draws"] is False
    assert "two clear legs (sudden death at 7:7)" in olli.get(f"/darts/tournaments/{t.id}").text
    assert '"sdx": 2' in olli.get(f"/darts/tournaments/{t.id}/settings").text
    # feste Legs schalten die Regel ab; "first to 1" auch
    olli.post(f"/darts/tournaments/{t.id}/settings", data={
        "name": "Draw League", "start": 501, "legs": 1, "legs_format": "first_to", "tie_rule": "draw",
        "pts_win": "3", "pts_draw": "1", "pts_loss": "0"})
    db.refresh(t)
    assert t.settings["tie_rule"] == "decider" and not t.settings["draws"]
