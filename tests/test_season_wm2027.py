"""Saison WM 2027 (PDC World Championship 2026/27): Daten importieren sich sauber und ergeben einen gültigen Baum."""

import csv
from pathlib import Path

from sqlalchemy import select

from app import models
from app.rules import load_rules
from app.season import import_season, season_players

FOLDER = Path(__file__).resolve().parent.parent / "seasons" / "wm2027"


def test_files_consistent():
    players = list(csv.DictReader(open(FOLDER / "players.csv", encoding="utf-8")))
    draw = list(csv.DictReader(open(FOLDER / "draw.csv", encoding="utf-8")))
    names = [p["name"] for p in players]
    assert len(players) == 128 and len(set(names)) == 128
    assert len(draw) == 64
    drawn = [r[c] for r in draw for c in ("player1", "player2")]
    assert sorted(drawn) == sorted(names)
    seeds = sorted(int(p["seed"]) for p in players if p["seed"])
    assert seeds == list(range(1, 33))
    assert draw[0] == {"player1": "Luke Littler", "player2": "Christian Kist"}  # 1. Match laut Auslosung
    # jeder Gesetzte spielt gegen einen Ungesetzten
    seeded = {p["name"] for p in players if p["seed"]}
    assert all(not (r["player1"] in seeded and r["player2"] in seeded) for r in draw)
    rules = load_rules("wm2027")
    cheapest = sorted(float(p["price"]) for p in players)[:rules.team.squad_size]
    assert sum(cheapest) <= rules.team.budget  # ein Team ist baubar
    assert sum(1 for p in players if float(p["price"]) <= rules.team.underdog.max_price) >= 30
    assert rules.name.endswith("2027") and rules.lock_at is not None


def test_import(db):
    season = import_season(db, "wm2027")
    pl = season_players(db, season)
    assert len(pl) == 128
    ms = db.scalars(select(models.Match).where(models.Match.season_id == season.id)).all()
    assert len(ms) == 127
    r1 = sorted((m for m in ms if m.round == 1), key=lambda m: m.slot)
    assert pl[r1[0].p1_id].name == "Luke Littler" and pl[r1[0].p2_id].name == "Christian Kist"


def test_seasons_admin_and_bulk_prices(db, make_user):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.season import active_season_key
    make_user("boss", admin=True)
    with TestClient(app) as c:
        c.post("/login", data={"username": "boss", "password": "secret123"})
        page = c.get("/fantasy/admin").text
        assert "📅 Seasons" in page and "PDC World Darts Championship 2027" in page and "/seasons/wm2027/import" in page
        assert "Activate" not in page.split("📅 Seasons")[1].split("💰")[0]  # erst importieren
        r = c.post("/fantasy/admin/seasons/wm2027/import")
        assert "imported" in r.text
        assert "already" in c.post("/fantasy/admin/seasons/wm2027/import").text  # nicht doppelt
        assert c.post("/fantasy/admin/seasons/nope/import").status_code == 404
        assert active_season_key(db) == "wm2026"
        r = c.post("/fantasy/admin/seasons/wm2027/activate")
        assert "is now the active season" in r.text
        db.expire_all()
        assert active_season_key(db) == "wm2027"
        assert "PDC World Darts Championship 2027" in c.get("/fantasy").text
        # Preise gesammelt einfügen (wie von Zweeler kopiert)
        r = c.post("/fantasy/admin/players/prices", data={"prices": "Luke Littler\t€ 48,5 M\nvan Veen, Gian; 41\nNobody 3"})
        assert "2 prices updated" in r.text and "Not recognised (1): Nobody 3" in r.text
        s27 = db.scalar(select(models.Season).where(models.Season.key == "wm2027"))
        prices = {p.name: p.price for p in season_players(db, s27).values()}
        assert prices["Luke Littler"] == 48.5 and prices["Gian van Veen"] == 41.0
        # zurück zur alten Saison - die ist unverändert da
        c.post("/fantasy/admin/seasons/wm2026/activate")
        assert "PDC World Darts Championship 2026" in c.get("/fantasy").text


def test_price_list_short_first_name():
    """Zweeler schreibt "Crabtree, Cameron" - bei uns heißt er "Cam Crabtree"; nur eindeutige Kurzformen."""
    from types import SimpleNamespace as N
    from app.web.admin_players import parse_price_list
    players = [N(id=1, name="Cam Crabtree"), N(id=2, name="Luke Littler"), N(id=3, name="Luke Humphries"),
               N(id=4, name="Jeffrey de Graaf"), N(id=5, name="Mike De Decker")]
    prices, unknown = parse_price_list("Crabtree, Cameron;5.3\nLittler, Luke;50\nGraaf, Jeffrey de;10.1\n"
                                       "Decker, Mike De;8.2\nLu Humphries 44.5\nSmith, Ross;25.9", players)
    assert prices == {1: 5.3, 2: 50.0, 4: 10.1, 5: 8.2} and len(unknown) == 2  # "Lu" zu kurz, Smith unbekannt


def test_wm2027_zweeler_prices():
    import csv
    rows = {r["name"]: float(r["price"]) for r in csv.DictReader(open("seasons/wm2027/players.csv", newline=""))}
    assert len(rows) == 128 and rows["Luke Littler"] == 50.0 and rows["Luke Humphries"] == 44.5
    assert rows["Cam Crabtree"] == 5.3 and rows["Jose Marques"] == 2.0 and min(rows.values()) == 2.0
