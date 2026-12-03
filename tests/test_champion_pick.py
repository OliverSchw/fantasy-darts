"""Champion Pick abschaltbar: Bonus 0 = wird nicht abgefragt, zählt nicht, steht nirgends (WM 2027 ohne)."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.bracket import save_result
from app.config_store import save_rules, season_rules
from app.main import app
from app.rules import load_rules
from tests.test_web import _team_form


def _login(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


def test_wm2027_has_no_champion_pick():
    assert not load_rules("wm2027").team.champion_pick.enabled
    assert load_rules("wm2026").team.champion_pick.enabled  # alte Saison bleibt wie gespielt


def test_without_champion_pick(db, season, rules, make_user):
    off = rules.model_copy(deep=True)
    off.team.champion_pick.bonus = 0
    save_rules(db, season, off)
    make_user("zoe")
    c = _login("zoe")
    try:
        page = c.get("/fantasy/my/new").text
        assert 'name="champion_pick_id"' not in page and "Champion pick" not in page
        form = _team_form(db, season, rules, "Zoe XI")
        form.pop("champion_pick_id")
        r = c.post("/fantasy/my/new", data=form, follow_redirects=False)
        assert r.status_code == 303
        team = db.scalar(select(models.Team).where(models.Team.name == "Zoe XI"))
        assert team.champion_pick_id is None
        # auch ein mitgeschickter Pick wird ignoriert
        c.post(f"/fantasy/my/{team.id}/edit", data={**form, "champion_pick_id": form["player_ids"][0]})
        db.expire_all()
        assert db.get(models.Team, team.id).champion_pick_id is None
        for url in ("/fantasy/my", f"/fantasy/teams/{team.id}", "/fantasy/rules"):
            text = c.get(url).text
            assert "Champion pick" not in text and "champion pick" not in text, url
        season.teams_locked = True
        db.commit()
        for url in ("/fantasy", "/fantasy/insights", f"/fantasy/compare?a={team.id}&b={team.id}",
                    f"/fantasy/players/{form['player_ids'][0]}"):
            r = c.get(url)
            assert r.status_code == 200 and "Champion pick" not in r.text, url
    finally:
        c.__exit__(None, None, None)


def test_bonus_only_when_enabled(db, season, rules, make_user):
    """Mit Bonus: +bonus für den richtigen Tipp; mit 0 nichts - auch nicht für alte Teams, die einen Pick haben."""
    from app.scoring import player_scores, team_score
    from app.season import season_players
    u = make_user("max")
    ids = [p.id for p in sorted(season_players(db, season).values(), key=lambda p: p.price)[: rules.team.squad_size]]
    t = models.Team(season_id=season.id, user_id=u.id, name="Max", is_active=True, playmaker_id=ids[-1],
                    underdog_id=ids[0], champion_pick_id=ids[0])
    t.members = [models.TeamPlayer(player_id=i) for i in ids]
    db.add(t)
    db.commit()
    matches = list(db.scalars(select(models.Match).where(models.Match.season_id == season.id)))
    scores = player_scores(rules, matches)
    from app.scoring import champion_id
    assert champion_id(scores) is None and team_score(rules, t, scores).champion_bonus == 0  # noch kein Weltmeister
    off = rules.model_copy(deep=True)
    off.team.champion_pick.bonus = 0
    t.champion_pick_id = None
    assert team_score(off, t, scores).champion_bonus == 0 == team_score(rules, t, scores).champion_bonus  # kein Pick + kein Weltmeister ≠ Treffer
    assert season_rules(db, season).team.champion_pick.enabled
