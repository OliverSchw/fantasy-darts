"""Tools (Glücksrad, Team-Generator ...): Seiten, Startseite, Übergabe der Teams an die Turniere."""

import pytest
from fastapi.testclient import TestClient

from app import competitors, models
from app.main import app
from app.web.tools import TOOLS


@pytest.fixture
def olli(db, make_user):
    make_user("olli")
    with TestClient(app) as c:
        c.post("/login", data={"username": "olli", "password": "secret123"})
        yield c


def test_home_and_overview_link_the_tools(olli, db, season):
    assert 'href="/tools"' in olli.get("/").text
    page = olli.get("/tools").text
    assert all(f'href="/tools/{key}"' in page for key in TOOLS)


@pytest.mark.parametrize("key", TOOLS)
def test_every_tool_page(olli, db, key):
    page = olli.get(f"/tools/{key}")
    assert page.status_code == 200 and TOOLS[key][1] in page.text and "/static/tools.js" in page.text


def test_player_names_are_offered_and_escaped(olli, db, make_user):
    make_user("kevin")
    competitors.create_guest(db, "</script><b>Eve")
    db.commit()
    page = olli.get("/tools/teams").text
    assert "olli" in page and "kevin" in page and "</script><b>Eve" not in page


def test_unknown_tool_and_login(olli, db):
    assert olli.get("/tools/nope").status_code == 404
    with TestClient(app) as guest:
        r = guest.get("/tools/wheel", follow_redirects=False)
        assert r.status_code in (302, 303) and "/login" in r.headers["location"]


@pytest.mark.parametrize("url", ["/beerpong/tournaments/new", "/darts/tournaments/new"])
def test_teams_are_prefilled_in_the_tournament_form(olli, db, url):
    page = olli.get(url, params={"teams": "Bullseyes: Olli, Kevin\nAnna, <b>Tim"}).text
    assert "Bullseyes: Olli, Kevin\nAnna, &lt;b&gt;Tim</textarea>" in page
    assert "&#34;fixed&#34;" in page or '"fixed"' in page
    assert "Bullseyes" not in olli.get(url).text
    assert db.query(models.Tournament).count() == 0
