"""Spielerliste mit Punkten pro Mio, Spielerseite zeigt nach dem Sperren, wer ihn hat (mit Benutzer + Rolle)."""

from fastapi.testclient import TestClient

from app import models
from app.main import app
from app.season import season_players


def _team(db, season, rules, user, name, ids, pm, ud):
    t = models.Team(season_id=season.id, user_id=user.id, name=name, is_active=True, playmaker_id=pm, underdog_id=ud)
    t.members = [models.TeamPlayer(player_id=i) for i in ids]
    db.add(t)
    return t


def test_players_table_and_who_picked(db, season, rules, make_user):
    players = sorted(season_players(db, season).values(), key=lambda p: p.price)
    ids = [p.id for p in players[: rules.team.squad_size]]
    star = ids[0]
    anna, ben = make_user("anna"), make_user("ben")
    _team(db, season, rules, anna, "Anna Elf", ids, pm=ids[-1], ud=star)
    _team(db, season, rules, ben, "Bens Truppe", ids, pm=star, ud=ids[1])
    db.commit()
    with TestClient(app) as c:
        page = c.get("/fantasy/players").text
        assert "Pts/M" in page
        before = c.get(f"/fantasy/players/{star}").text
        assert "Anna Elf" not in before  # vor dem Sperren geheim
        season.teams_locked = True
        db.commit()
        text = c.get(f"/fantasy/players/{star}").text
        assert "Picked by 2 teams" in text
        assert text.index("anna") < text.index("Anna Elf") < text.index("ben") < text.index("Bens Truppe")
        assert rules.team.underdog.label in text and rules.team.playmaker.label in text
