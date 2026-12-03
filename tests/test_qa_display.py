"""Anzeige-Fixes aus dem WM-2027-Durchlauf: Flaggen, Vergleich am Handy, Underdog-Plätze, Zustand nach dem Finale."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models, sidebets
from app.bracket import save_result
from app.flags import flag_code
from app.main import app
from app.season import season_players
from app.web.common import State


def _team(db, season, user, name, ids, ud):
    t = models.Team(season_id=season.id, user_id=user.id, name=name, is_active=True, playmaker_id=ids[0], underdog_id=ud)
    t.members = [models.TeamPlayer(player_id=i) for i in ids]
    db.add(t)
    db.commit()
    return t


def _play_all(db, season, rules):
    for rnd, tw in enumerate(rules.tournament.sets_to_win, start=1):
        for m in db.scalars(select(models.Match).where(models.Match.season_id == season.id, models.Match.round == rnd)
                            .order_by(models.Match.slot)):
            db.refresh(m)
            save_result(db, rules, m, tw, 0 if m.slot % 2 else 1, {}, {})


def test_flags_macau_and_builder_without_null_image(db, season, rules, make_user):
    assert flag_code("Macau") == "mo"
    make_user("zoe")
    with TestClient(app) as c:
        c.post("/login", data={"username": "zoe", "password": "secret123"})
        page = c.get("/fantasy/my/new").text
        assert 'x-if="p.flag"' in page and 'x-if="byId[pid].flag"' in page
        assert "+ p.flag + '.svg' : ''" not in page  # leeres src lädt sonst die Seite selbst als Bild


def test_underdog_ranks_share_places(db, season, rules, make_user):
    u = make_user("anna")
    ids = [p.id for p in sorted(season_players(db, season).values(), key=lambda p: p.price)][: rules.team.squad_size]
    _team(db, season, u, "Anna", ids, ids[0])
    season.teams_locked = True
    db.commit()
    ud = sidebets.all_underdogs(State(db=db, season=season, rules=rules, user=None))
    assert all(x.points == 0 and x.rank == 1 for x in ud)  # noch keine Punkte: alle teilen Platz 1


def test_after_the_final(db, season, rules, make_user):
    anna, ben = make_user("anna"), make_user("ben")
    players = sorted(season_players(db, season).values(), key=lambda p: p.price)
    ids = [p.id for p in players][: rules.team.squad_size]
    ta = _team(db, season, anna, "Anna Elf", ids, ids[0])
    _team(db, season, ben, "Ben FC", ids[::-1], ids[-1])
    season.teams_locked = True
    db.commit()
    _play_all(db, season, rules)
    st = State(db=db, season=season, rules=rules, user=None)
    champ = st.champion_id
    assert champ is not None
    with TestClient(app) as c:
        c.post("/login", data={"username": "anna", "password": "secret123"})
        page = c.get("/fantasy").text
        assert "Final standings" in page and f"World Champion: {st.players[champ].name}" in page
        assert "still in" not in page.split("Final standings")[1].split("Side bets")[0]
        assert "in total" in page and "so far" not in page
        sb_page = c.get("/fantasy/side-bets").text
        if any(p.id == champ for p in players if p.price <= rules.team.underdog.max_price):
            assert "🏆 champion" in sb_page
        team = c.get(f"/fantasy/teams/{ta.id}").text
        assert ("has the World Champion" if champ in ta.player_ids else "no World Champion") in team
        cmp = c.get(f"/fantasy/compare?a={ta.id}&b={ta.id + 1}").text
        assert 'class="cmp-scores"' in cmp and "still in" not in cmp


def test_schedule_jumps_to_matchday(db, season, rules):
    from datetime import datetime, timedelta, timezone
    ms = list(db.scalars(select(models.Match).where(models.Match.season_id == season.id, models.Match.round == 1)))
    now = datetime.now(timezone.utc)
    ms[0].scheduled_at = now - timedelta(days=2)
    ms[1].scheduled_at = now + timedelta(days=1)
    db.commit()
    with TestClient(app) as c:
        page = c.get("/fantasy/schedule").text
        assert "scrollIntoView" in page
