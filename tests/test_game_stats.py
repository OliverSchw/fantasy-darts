"""Stats eines einzelnen Darts-Spiels (Tabelle auf der Spielseite)."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import competitors, models
from app.darts import service
from app.darts.stats import game_stats
from app.main import app


def _row(rows, key):
    return next(r for r in rows if r["key"] == key)


def test_game_stats_values(db):
    a, b = (competitors.create_guest(db, n).id for n in ("Anna", "Ben"))
    g = service.create_game(db, 301, 2, [a, b], None)
    # Leg 1: Anna 180, Ben 60, Anna 81 (40 Rest), Ben 100, Anna 40 Checkout mit 1 Dart (Doppel angegeben)
    for i, (sc, d, dd) in enumerate(((180, None, None), (60, None, None), (81, None, 0), (100, None, None), (40, 1, 1))):
        service.add_visit(db, g, sc, d, i, double_darts=dd)
    rows = game_stats(db, g)
    avg = _row(rows, "average")
    assert round(avg["values"][0], 1) == round(3 * 301 / 7, 1) and avg["values"][1] == 80
    assert avg["best"] == [True, False]
    assert _row(rows, "max180")["values"] == [1, 0] and _row(rows, "tons")["values"] == [0, 1]
    assert _row(rows, "legs_won")["values"] == [1, 0]
    assert _row(rows, "high_finish")["values"] == [40, None]
    co = _row(rows, "checkout_pct")
    assert co["values"][0] == 50 and co["extra"][0] == "1/2"
    dbl = _row(rows, "double_pct")
    assert dbl["values"][0] == 100 and dbl["extra"][0] == "1/1"
    assert _row(rows, "best_leg")["values"] == [7, None]
    # Partyspiele und abgebrochene Spiele haben keine Tabelle
    m = service.create_mode_game(db, "atc", [a, b], None)
    assert game_stats(db, m) is None
    g2 = service.create_game(db, 301, 1, [a, b], None)
    assert game_stats(db, g2) is None  # noch keine Aufnahme
    service.add_visit(db, g2, 60, None, 0)
    service.abandon(db, g2)
    assert game_stats(db, g2) is None


def test_game_stats_on_page(db, make_user):
    make_user("olli")
    b = competitors.create_guest(db, "Ben").id
    with TestClient(app) as c:
        c.post("/login", data={"username": "olli", "password": "secret123"})
        me = competitors.competitor_for_user(db, db.scalar(select(models.User))).id
        g = service.create_game(db, 301, 1, [me, b], None)
        assert "Game stats" not in c.get(f"/darts/games/{g.id}").text  # vor der ersten Aufnahme nicht
        service.add_visit(db, g, 140, None, 0)
        page = c.get(f"/darts/games/{g.id}").text
        assert "📊 Game stats" in page and "3-dart average" in page and "140+" in page


def test_undo_near_input_and_all_legs(db, make_user):
    """Undo steht oben bei der Eingabe; ein beendetes Spiel zeigt alle Legs (zugeklappt) statt nur des letzten."""
    from fastapi.testclient import TestClient
    from app import competitors
    from app.darts import service
    from app.main import app
    from tests.conftest import double_answer
    anna, ben = make_user("anna"), make_user("ben")
    a, b = competitors.competitor_for_user(db, anna).id, competitors.competitor_for_user(db, ben).id
    g = service.create_game(db, 301, 2, [a, b], anna)
    seq = 0
    for leg in range(3):  # wer anfängt, gewinnt: Anna Leg 1 und 3, Ben Leg 2
        for sc, d in ((180, None), (0, None), (121, 3)):
            service.add_visit(db, g, sc, d, seq, double_darts=double_answer(g, sc, d))
            seq += 1
    db.refresh(g)
    c = TestClient(app)
    c.__enter__()
    try:
        c.post("/login", data={"username": "anna", "password": "secret123"})
        live = service.create_game(db, 501, 1, [a, b], anna)
        service.add_visit(db, live, 60, None, 0)
        page = c.get(f"/darts/games/{live.id}").text
        assert page.index("Undo last visit") < page.index('class="dg-keys"')  # über dem Ziffernblock
        done = c.get(f"/darts/games/{g.id}").text
        assert g.status == "finished" and "<h3 class=\"dg-legtitle\">Legs</h3>" in done
        assert done.count('class="dg-leg"') == 3 and "out 121" in done and "6 darts" in done
        assert done.index("Undo last visit") < done.index("Game stats")  # im Sieger-Kasten
    finally:
        c.__exit__(None, None, None)
