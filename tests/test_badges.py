"""Auszeichnungen, die der Admin vergibt (z. B. ⭐ Fantasy Darts winner 2026)."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.main import app


def _login(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


def test_admin_gives_award_shown_on_profile_and_ranking(db, season, rules, make_user):
    from tests.test_features import _team_form
    olli = make_user("olli")
    make_user("boss", admin=True)
    c = _login("olli")
    ca = _login("boss")
    try:
        c.post("/fantasy/my/new", data=_team_form(db, season, rules, "Bulls"))
        # nur Admins
        assert c.post(f"/admin/users/{olli.id}/badges", data={"icon": "⭐", "label": "x"}).status_code == 403
        page = ca.get("/admin/users").text
        assert f'action="/admin/users/{olli.id}/badges"' in page and "Fantasy Darts winner 2026" in page  # Platzhalter
        assert "<option>⭐</option>" in page and "🏆" not in page.split("Awards")[1]  # Stern zuerst, kein Pokal
        r = ca.post(f"/admin/users/{olli.id}/badges", data={"icon": "⭐", "label": "  Fantasy Darts   winner 2026 "},
                    follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/admin/users#user-{olli.id}"
        ca.post(f"/admin/users/{olli.id}/badges", data={"icon": "<script>", "label": "Most 180s 2026"})  # unbekanntes Symbol
        ca.post(f"/admin/users/{olli.id}/badges", data={"icon": "🥇", "label": "   "})  # leer -> nichts
        db.expire_all()
        got = [(b.icon, b.label) for b in db.scalars(select(models.Badge).order_by(models.Badge.id))]
        assert got == [("⭐", "Fantasy Darts winner 2026"), ("⭐", "Most 180s 2026")]

        profile = ca.get(f"/users/{olli.id}").text
        assert "🏅 Awards" in profile and "Fantasy Darts winner 2026" in profile
        assert 'class="ubadge" title="Fantasy Darts winner 2026"' in profile
        assert 'title="Fantasy Darts winner 2026"' in c.get("/fantasy").text  # Symbol neben dem Namen im Ranking
        assert "🏅 Awards" not in ca.get(f"/users/{db.scalar(select(models.User).where(models.User.username == 'boss')).id}").text

        bid = db.scalar(select(models.Badge.id).where(models.Badge.label == "Most 180s 2026"))
        assert c.post(f"/admin/badges/{bid}/delete").status_code == 403
        ca.post(f"/admin/badges/{bid}/delete")
        assert ca.post("/admin/badges/9999/delete").status_code == 404
        db.expire_all()
        assert [b.label for b in db.scalars(select(models.Badge))] == ["Fantasy Darts winner 2026"]
    finally:
        c.__exit__(None, None, None)
        ca.__exit__(None, None, None)
    # User gelöscht -> Auszeichnungen weg
    uid = olli.id
    db.delete(db.get(models.User, uid))
    db.commit()
    assert db.scalar(select(models.Badge)) is None


def test_badges_in_backup(db, season, make_user):
    from app.backup import export_backup
    u = make_user("olli")
    db.add(models.Badge(user_id=u.id, icon="⭐", label="Fantasy Darts winner 2026"))
    db.commit()
    data = export_backup(db, season)
    assert next(x for x in data["users"] if x["username"] == "olli")["badges"] == [
        {"icon": "⭐", "label": "Fantasy Darts winner 2026"}]
