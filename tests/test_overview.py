"""Übersicht: Spieleliste mit Filtern und Seiten, gekürzte Listen, Vorschläge im Vergleich."""

from fastapi.testclient import TestClient

from app import competitors
from app import tournaments as tour
from app.darts import service
from app.main import app


def _client(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


def test_games_filters_and_paging(db, make_user):
    anna, ben = make_user("anna"), make_user("ben")
    a, b = competitors.competitor_for_user(db, anna).id, competitors.competitor_for_user(db, ben).id
    carl = competitors.create_guest(db, "Carl").id
    for _ in range(27):
        service.create_game(db, 301, 1, [a, carl], anna)
    g = service.create_game(db, 301, 1, [b, carl], anna)
    for i, sc in enumerate((180, 0, 121)):
        service.add_visit(db, g, sc, 3 if sc == 121 else None, i)
    c = _client("anna")
    try:
        page = c.get("/darts/games").text
        assert "28 games" in page and "page 1 of 2" in page and "Older →" in page
        assert "1 of 2" not in c.get("/darts/games?page=2").text.replace("page 2 of 2", "")
        assert "← Newer" in c.get("/darts/games?page=2").text
        fin = c.get("/darts/games?show=finished").text
        assert "1 game<" in fin and f"/darts/games/{g.id}" in fin
        assert "27 games" in c.get("/darts/games?show=live").text
        assert "27 games" in c.get("/darts/games?player=me").text  # anna hat das Ben-Spiel nicht gespielt
        assert "1 game<" in c.get(f"/darts/games?player={b}").text
        assert "No game running" in c.get(f"/darts/games?show=live&player={b}").text
        # Startseite zeigt nur ein paar laufende Spiele, Rest über "All 27 running games"
        home = c.get("/darts").text
        assert "All 27 running games" in home and home.count('class="dgame live"') == 4
        # Profil: wenige letzte Spiele + Link auf alle
        assert f"/darts/games?player={a}" in c.get(f"/darts/players/{a}").text
        # Vergleich: häufigste Gegner als Vorschlag
        cmp = c.get("/darts/compare").text
        assert "Played most against anna" in cmp and f"/darts/compare?a={a}&b={carl}" in cmp
    finally:
        c.__exit__(None, None, None)


def test_tournament_list_sections_and_picker(db, make_user):
    anna = make_user("anna")
    ids = [competitors.create_guest(db, f"G{i}").id for i in range(14)]
    for i in range(8):
        tour.create_tournament(db, "darts", f"Cup {i}", [[x] for x in ids[:4]], {"start": 301, "legs": 1, "final_legs": 1}, anna)
    c = _client("anna")
    try:
        page = c.get("/darts/tournaments").text
        assert "Running" in page and "(8)" in page and "Show 2 more" in page and "Finished" not in page
        form = c.get("/darts/tournaments/new").text
        assert "Find a player" in form and "selected" in form  # viele Spieler -> Suche
        assert "selected" in c.get("/beerpong/tournaments/new").text
    finally:
        c.__exit__(None, None, None)
