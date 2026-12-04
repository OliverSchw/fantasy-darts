"""Rolle "Scorer": darf Fantasy-Ergebnisse und die 180er eintragen - sonst nichts."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models, sidebets
from app.main import app


def _login(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


def _r1(db, season, slot=0):
    return db.scalar(select(models.Match).where(models.Match.season_id == season.id,
                                                models.Match.round == 1, models.Match.slot == slot))


def test_admin_makes_scorer(db, season, make_user):
    make_user("boss", admin=True)
    u = make_user("sam")
    c = _login("boss")
    try:
        page = c.get("/admin/users").text
        assert f'/admin/users/{u.id}/scorer' in page and "Make scorer" in page
        c.post(f"/admin/users/{u.id}/scorer")
        db.expire_all()
        assert db.get(models.User, u.id).is_scorer and not db.get(models.User, u.id).is_admin
        page = c.get("/admin/users").text
        assert "Remove scorer" in page and 'class="badge scorer"' in page
        c.post(f"/admin/users/{u.id}/scorer")
        db.expire_all()
        assert not db.get(models.User, u.id).is_scorer
        # neu anlegen als Scorer
        c.post("/admin/users", data={"username": "neu", "password": "secret123", "is_scorer": "true"})
        neu = db.scalar(select(models.User).where(models.User.username == "neu"))
        assert neu.is_scorer and not neu.is_admin
    finally:
        c.__exit__(None, None, None)


def test_normal_user_cannot_score(db, season, make_user):
    make_user("joe")
    m = _r1(db, season)
    c = _login("joe")
    try:
        assert c.get("/fantasy/results").status_code == 403
        assert c.get(f"/fantasy/bracket/match/{m.id}").status_code == 403
        r = c.post(f"/fantasy/bracket/match/{m.id}", data={"sets_p1": 3, "sets_p2": 0})
        assert r.status_code == 403
        assert c.post("/fantasy/results/180s", data={"total180": "5"}).status_code == 403
        assert "Enter result" not in c.get(f"/fantasy/matches/{m.id}").text
        db.expire_all()
        assert not _r1(db, season).is_played
    finally:
        c.__exit__(None, None, None)


def test_scorer_enters_results_and_180s(db, season, rules, make_user):
    u = make_user("sam")
    u.is_scorer = True
    db.commit()
    m = _r1(db, season)
    target = rules.tournament.sets_to_win[0]
    c = _login("sam")
    try:
        assert "/fantasy/results" in c.get("/fantasy").text  # Menüpunkt
        page = c.get("/fantasy/results").text
        assert "Enter results" in page and f"/fantasy/bracket/match/{m.id}?next=results" in page
        assert "Enter result" in c.get(f"/fantasy/matches/{m.id}").text
        form = c.get(f"/fantasy/bracket/match/{m.id}?next=results").text
        assert 'name="next" value="results"' in form
        r = c.post(f"/fantasy/bracket/match/{m.id}", data={"sets_p1": target, "sets_p2": 1, "p1_t180": 4,
                                                          "p2_t180": 2, "next": "results"},
                   follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/fantasy/results"
        db.expire_all()
        m = _r1(db, season)
        assert m.winner_id == m.p1_id and m.stats_p1["t180"] == 4 and m.result_by_id == u.id
        assert "Result entered by sam" in c.get(f"/fantasy/matches/{m.id}").text
        assert "by sam" in c.get("/fantasy/results").text
        # offizielle 180er-Zahl
        c.post("/fantasy/results/180s", data={"total180": "77"})
        assert sidebets.settings(db, season)["total180"] == 77
        c.post("/fantasy/results/180s", data={"total180": ""})
        assert sidebets.settings(db, season)["total180"] is None
        # korrigieren und löschen geht auch
        c.post(f"/fantasy/bracket/match/{m.id}/delete")
        db.expire_all()
        m = _r1(db, season)
        assert not m.is_played and m.result_by_id is None
        # aber sonst nichts aus dem Admin-Bereich
        for url in ("/admin", "/admin/users", "/fantasy/admin", "/fantasy/admin/players", "/fantasy/admin/rules",
                    "/fantasy/admin/schedule", "/fantasy/admin/export/backup"):
            assert c.get(url).status_code == 403, url
        assert c.post("/fantasy/admin/lock", data={"locked": "true"}).status_code == 403
        assert c.post("/fantasy/admin/side-bets", data={"penalty_places": "3"}).status_code == 403
        db.expire_all()
        assert not db.get(models.Season, season.id).teams_locked
    finally:
        c.__exit__(None, None, None)


def test_results_todo_lists_started_matches(db, season, make_user):
    from datetime import datetime, timedelta, timezone
    make_user("boss", admin=True)
    m0, m1 = _r1(db, season, 0), _r1(db, season, 1)
    m0.scheduled_at = datetime.now(timezone.utc) - timedelta(hours=1)
    m1.scheduled_at = datetime.now(timezone.utc) + timedelta(days=1)
    db.commit()
    c = _login("boss")
    try:
        page = c.get("/fantasy/results").text
        waiting, upcoming = page.split("Next matches")
        assert f"/fantasy/bracket/match/{m0.id}?" in waiting and f"/fantasy/bracket/match/{m1.id}?" in upcoming
        assert "/fantasy/results" in c.get("/fantasy/admin").text
    finally:
        c.__exit__(None, None, None)


def test_deleting_user_keeps_result(db, season, rules, make_user):
    from app.bracket import save_result
    make_user("boss", admin=True)
    uid = make_user("sam").id
    m = _r1(db, season)
    m.result_by_id = uid
    save_result(db, rules, m, rules.tournament.sets_to_win[0], 0, {}, {})
    c = _login("boss")
    try:
        c.post(f"/admin/users/{uid}/delete")
        db.expire_all()
        m = _r1(db, season)
        assert m.is_played and db.get(models.User, uid) is None
        assert c.get(f"/fantasy/matches/{m.id}").status_code == 200
    finally:
        c.__exit__(None, None, None)
