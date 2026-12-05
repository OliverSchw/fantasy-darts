"""Fantasy-Nebenwertungen: Strafzone, bester Underdog, 180er-Tipp."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models, sidebets
from app.bracket import T180, save_result
from app.main import app
from app.season import season_players
from app.web.common import State


def _match(db, season, rnd, slot):
    return db.scalar(select(models.Match).where(
        models.Match.season_id == season.id, models.Match.round == rnd, models.Match.slot == slot))


def _team(db, season, user, name, player_ids, underdog_id):
    t = models.Team(season_id=season.id, user_id=user.id, name=name, is_active=True,
                    playmaker_id=player_ids[0], underdog_id=underdog_id, champion_pick_id=player_ids[0])
    t.members = [models.TeamPlayer(player_id=pid) for pid in player_ids]
    db.add(t)
    db.commit()
    return t


@pytest.fixture
def setup(db, season, rules, make_user):
    """4 Teams; Match 1 der 1. Runde: Spieler 1 schlägt Spieler 2 klar (mit 180ern)."""
    m = _match(db, season, 1, 0)
    p_win, p_lose = m.p1_id, m.p2_id
    others = [p.id for p in season_players(db, season).values() if p.id not in (p_win, p_lose)]
    users = [make_user(n) for n in ("anna", "ben", "carl", "dora")]
    teams = [
        _team(db, season, users[0], "Anna XI", [p_win] + others[0:2], p_win),  # bester Underdog
        _team(db, season, users[1], "Ben FC", [p_win] + others[2:4], p_win),   # gleicher Underdog
        _team(db, season, users[2], "Carl United", [p_lose] + others[4:6], p_lose),
        _team(db, season, users[3], "Dora Darts", others[6:9], others[6]),
    ]
    save_result(db, rules, m, 3, 0, {T180: 4}, {T180: 2})
    return users, teams, m


def _state(db, user=None):
    from app.season import get_season
    from app.config_store import season_rules
    season = get_season(db)
    return State(db=db, season=season, rules=season_rules(db, season), user=user)


def test_penalty_zone(db, setup):
    st = _state(db)
    rows = st.leaderboard()
    zone = sidebets.penalty_zone(rows, 2)
    names = [r["team"].name for r in zone["teams"]]
    assert set(names) == {"Carl United", "Dora Darts"} and all(r["points"] == 0 for r in zone["teams"])
    assert zone["safe_points"] > 0 and all(r["to_safety"] == zone["safe_points"] for r in zone["teams"])
    # Gleichstand an der Linie ist sicher: die beiden Führenden nie in der Zone, zwei Letzte gleichauf = sicher
    assert {r["team"].name for r in sidebets.penalty_zone(rows, 3)["teams"]} == {"Carl United", "Dora Darts"}
    assert sidebets.penalty_zone(rows, 1)["teams"] == []
    assert sidebets.penalty_zone(rows, 0)["teams"] == [] and sidebets.penalty_zone(rows, 9)["teams"] == []
    # zu Beginn (alle 0 Punkte) ist niemand in der Zone
    start = [{"team": r["team"], "points": 0} for r in rows]
    assert sidebets.penalty_zone(start, 2)["teams"] == []


def test_best_underdog(db, setup):
    users, teams, m = setup
    ud = sidebets.underdogs(_state(db))
    assert ud[0].player.id == m.p1_id and {t.user.username for t in ud[0].owners} == {"anna", "ben"}
    assert ud[0].points > 0 and not ud[0].eliminated
    loser = next(u for u in ud if u.player.id == m.p2_id)
    assert loser.eliminated and loser.points == 0
    # alle möglichen Underdogs (Preis bis zur Grenze), auch ungewählte
    st = _state(db)
    every = sidebets.all_underdogs(st)
    limit = st.rules.team.underdog.max_price
    eligible = {p.id for p in st.players.values() if p.price <= limit}
    assert eligible <= {u.player.id for u in every}
    assert any(not u.owners for u in every)  # ungewählte sind dabei
    assert [u.points for u in every] == sorted((u.points for u in every), reverse=True)
    picked = {u.player.id: {t.user.username for t in u.owners} for u in every if u.owners}
    assert picked[m.p1_id] == {"anna", "ben"}


def test_180_count_and_tips(db, season, setup):
    users, teams, m = setup
    t = sidebets.total_180s(db, season, [m])
    assert t == {"value": 6, "official": False, "counted": 6, "tracked": 1, "played": 1, "total_matches": 1,
                 "projected": None, "target": 6}
    allm = list(db.scalars(select(models.Match).where(models.Match.season_id == season.id)))
    t = sidebets.total_180s(db, season, allm)
    # 6 in einem 3:0 ("first to 3" -> 3 von 5 möglichen Sätzen): 2 pro Satz, Matches gehen im Schnitt 60 % der Sätze
    from app.config_store import season_rules
    tw = season_rules(db, season).tournament.sets_to_win
    open_sets = sum(0.6 * (2 * tw[x.round - 1] - 1) for x in allm if not x.is_played)
    assert t["per_set"] == 2 and t["share"] == pytest.approx(0.6)
    # pro Spieler und Satz 1 im Schnitt; der Sieger (4 in 3 Sätzen) liegt drüber -> etwas mehr als "2 pro Satz"
    assert round(6 + 2 * open_sets) <= t["projected"] <= round(6 + 2 * open_sets) * 1.02 and t["target"] == t["projected"]
    # spätere Runden zählen mehr: ein offenes Finale (first to 7) bringt mehr als ein offenes Erstrundenspiel
    assert 0.6 * (2 * tw[-1] - 1) > 0.6 * (2 * tw[0] - 1)
    # wer viele 180er wirft und weiter ist, hebt die Hochrechnung stärker als nur um seine eigenen 180er
    save_result(db, season_rules(db, season), m, 3, 0, {T180: 14}, {T180: 2})
    t2 = sidebets.total_180s(db, season, allm)
    assert t2["counted"] == 16 and t2["projected"] - t["projected"] > 10
    save_result(db, season_rules(db, season), m, 3, 0, {T180: 4}, {T180: 2})
    sidebets.save_settings(db, season, {"total180": 900})
    assert sidebets.total_180s(db, season, [m])["value"] == 900
    sidebets.save_settings(db, season, {"total180": None})
    # Tipps
    sidebets.save_tip(db, season, users[0], "10", locked=False)
    sidebets.save_tip(db, season, users[1], 2, locked=False)
    sidebets.save_tip(db, season, users[2], "6", locked=False)
    sidebets.save_tip(db, season, users[0], "8", locked=False)  # ändern statt zweiter Tipp
    assert len(sidebets.tips(db, season)) == 3
    with pytest.raises(sidebets.TipError):
        sidebets.save_tip(db, season, users[3], "7", locked=True)
    with pytest.raises(sidebets.TipError):
        sidebets.save_tip(db, season, users[3], "-3", locked=False)
    with pytest.raises(sidebets.TipError):
        sidebets.save_tip(db, season, users[3], "abc", locked=False)
    rk = sidebets.tip_ranking(sidebets.tips(db, season), 6)
    assert rk[0]["tip"].user.username == "carl" and rk[1]["diff"] == 2 and rk[2]["diff"] == 4
    tied = sidebets.tip_ranking(sidebets.tips(db, season), 5)  # anna (8) ±3, ben (2) ±3, carl (6) ±1
    assert tied[0]["rank"] == 1 and tied[1]["rank"] == tied[2]["rank"] == 2


def _login(name):
    c = TestClient(app)
    c.__enter__()
    c.post("/login", data={"username": name, "password": "secret123"})
    return c


def test_pages(db, season, setup, make_user):
    users, teams, m = setup
    c = _login("anna")
    try:
        r = c.post("/fantasy/side-bets/tip", data={"value": "950"})
        assert "Tip saved" in r.text
        page = c.get("/fantasy/side-bets").text
        assert "How many 180s?" in page and 'value="950"' in page and "Change tip" in page
        assert "become visible once the teams are locked" in page  # Underdogs erst nach dem Sperren
        rank = c.get("/fantasy").text
        assert "Side bets" in rank and "180s tip" in rank and "your tip: 950" in rank
        assert "penalty zone" in rank and "to safety" in rank
        season.teams_locked = True
        db.commit()
        page = c.get("/fantasy/side-bets").text
        assert "anna, ben" in page and "still in" in page  # bester Underdog und Besitzer
        assert "Best pick:" in page and "Best possible underdog:" in page and "players who could be an underdog" in page
        assert "950" in page and "Change tip" not in page  # Tipps sichtbar, nicht mehr änderbar
        assert "Tips are closed" in c.post("/fantasy/side-bets/tip", data={"value": "1"}).text
    finally:
        c.__exit__(None, None, None)
    admin = make_user("boss", admin=True)
    ca = _login("boss")
    try:
        assert "💰 Side bets" in ca.get("/fantasy/admin").text
        ca.post("/fantasy/admin/side-bets", data={"penalty_amount": "5", "underdog": "1", "total180": "777"})
        cfg = sidebets.settings(db, season)
        assert cfg["penalty"] == [5] and cfg["penalty_places"] == 1 and not cfg["tip180"] and cfg["total180"] == 777
        assert "180s tip" not in ca.get("/fantasy").text  # ausgeschaltet
        rules_page = ca.get("/fantasy/rules").text
        assert "the last 1 in the ranking pay (last €5)" in rules_page and "180s tip" not in rules_page
        assert "stake back" not in rules_page
        form = ca.get(f"/fantasy/bracket/match/{m.id}").text
        assert 'name="p1_t180"' in form and 'value="4"' in form
        ca.post(f"/fantasy/bracket/match/{m.id}", data={"sets_p1": 3, "sets_p2": 1, "p1_t180": "5", "p2_t180": "1"})
        db.expire_all()
        mm = db.get(models.Match, m.id)
        assert mm.stats_p1[T180] == 5 and mm.stats_p2[T180] == 1
    finally:
        ca.__exit__(None, None, None)


def test_first_team_needs_180_tip(db, season, rules, make_user):
    from tests.test_web import _team_form
    make_user("zoe")
    c = _login("zoe")
    try:
        assert 'name="tip180"' in c.get("/fantasy/my/new").text  # noch kein Tipp -> Feld im Team-Builder
        form = _team_form(db, season, rules, "Zoe XI")
        form.pop("tip180")
        r = c.post("/fantasy/my/new", data=form, follow_redirects=False)
        assert r.status_code == 400 and "how many 180s will be thrown" in r.text
        assert sidebets.my_tip(db, season, db.scalar(select(models.User).where(models.User.username == "zoe"))) is None
        r = c.post("/fantasy/my/new", data={**form, "tip180": "1020"}, follow_redirects=False)
        assert r.status_code == 303
        zoe = db.scalar(select(models.User).where(models.User.username == "zoe"))
        assert sidebets.my_tip(db, season, zoe).value == 1020
        assert 'name="tip180"' not in c.get("/fantasy/my/new").text  # schon getippt -> nicht mehr gefragt
        # ausgeschaltetes Tippspiel fragt nicht
        sidebets.save_settings(db, season, {"tip180": False})
        make_user("max")
    finally:
        c.__exit__(None, None, None)
    c2 = _login("max")
    try:
        assert 'name="tip180"' not in c2.get("/fantasy/my/new").text
    finally:
        c2.__exit__(None, None, None)


def test_180_tip_same_number_first_come_first_served(db, season, rules, make_user, monkeypatch):
    """Gleiche Zahl ist erlaubt (nichts verrät, was andere getippt haben) - wer sie zuerst getippt hat, liegt vorn."""
    from datetime import datetime, timedelta, timezone
    monkeypatch.setitem(sidebets.REFERENCE_180, season.key, ("World Championship 2026", 1127))
    anna, ben, carl = make_user("anna"), make_user("ben"), make_user("carl")
    sidebets.save_tip(db, season, anna, "950", locked=False)
    sidebets.save_tip(db, season, ben, "950", locked=False)
    sidebets.save_tip(db, season, carl, "970", locked=False)
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tips = {t.user.username: t for t in sidebets.tips(db, season)}
    tips["anna"].updated_at, tips["ben"].updated_at, tips["carl"].updated_at = t0, t0 + timedelta(hours=1), t0
    db.commit()
    rows = sidebets.tip_ranking(sidebets.tips(db, season), 960)
    got = [(r["tip"].user.username, r["rank"], r["later"]) for r in rows]
    assert got == [("anna", 1, 0), ("carl", 1, 0), ("ben", 3, 1)]  # 950 und 970 gleich weit weg, Ben später
    # den eigenen Tipp erneut speichern ändert den Zeitpunkt nicht, eine neue Zahl schon
    sidebets.save_tip(db, season, anna, "950", locked=False)
    assert sidebets.my_tip(db, season, anna).updated_at.replace(tzinfo=timezone.utc) == t0
    sidebets.save_tip(db, season, anna, "951", locked=False)
    sidebets.save_tip(db, season, anna, "950", locked=False)  # zurück auf 950: jetzt nach Ben
    rows = sidebets.tip_ranking(sidebets.tips(db, season), 950)
    assert [(r["tip"].user.username, r["rank"]) for r in rows] == [("ben", 1), ("anna", 2), ("carl", 3)]

    from tests.test_web import _team_form
    make_user("zoe")
    c = _login("zoe")
    try:
        page = c.get("/fantasy/side-bets").text
        assert "Already taken" not in page and ">950<" not in page and "anna" not in page.split("How many 180s?")[1]
        assert "Whoever tipped it first is ahead" in page and 'placeholder="e.g. 1127"' in page
        assert "World Championship 2026 had <strong>1127</strong>" in page
        c.post("/fantasy/side-bets/tip", data={"value": "970"})
        zoe = db.scalar(select(models.User).where(models.User.username == "zoe"))
        assert sidebets.my_tip(db, season, zoe).value == 970  # gleiche Zahl wie Carl ist erlaubt
        sidebets.save_settings(db, season, {"tip180": True})
        make_user("max")
    finally:
        c.__exit__(None, None, None)
    c = _login("max")
    try:
        form_page = c.get("/fantasy/my/new").text
        assert 'placeholder="e.g. 1127"' in form_page and "World Championship 2026 had" in form_page
        r = c.post("/fantasy/my/new", data={**_team_form(db, season, rules, "Max XI"), "tip180": "950"},
                   follow_redirects=False)
        assert r.status_code == 303
    finally:
        c.__exit__(None, None, None)
    # nach dem Sperren: Liste mit "tipped later"
    season.teams_locked = True
    db.commit()
    c = _login("zoe")
    try:
        assert "tipped later" in c.get("/fantasy/side-bets").text
    finally:
        c.__exit__(None, None, None)


def test_split_by_place():
    # Letzter 10, Vorletzter 5, Drittletzter 5: zwei gleichauf auf den letzten beiden Plätzen teilen 15
    assert sidebets.split_by_place([["a"], ["b"], ["c"]], [10, 5, 5]) == [10, 5, 5]
    assert sidebets.split_by_place([["a", "b"], ["c"]], [10, 5, 5]) == [7.5, 5]
    assert sidebets.split_by_place([["a"], ["b", "c", "d"]], [10, 5, 5]) == [10, 3.33]  # Platz 4 gibt es nicht
    assert sidebets.split_by_place([["a"], ["b"]], [None, 5]) == [None, 5]
    assert sidebets.split_by_place([["a"]], []) == [None]
    assert sidebets.parse_amount("7,50") == 7.5 and sidebets.parse_amount("€ 10") == 10
    assert sidebets.parse_amount("") is None and sidebets.parse_amount("abc") is None and sidebets.parse_amount("-3") is None


def test_penalty_amounts_per_place(db, setup):
    rows = _state(db).leaderboard()  # Anna/Ben vorn, Carl/Dora mit 0 Punkten gleichauf hinten
    zone = sidebets.penalty_zone(rows, [10, 5])
    assert {r["team"].name: r["pays"] for r in zone["teams"]} == {"Carl United": 7.5, "Dora Darts": 7.5}
    assert all(r["pays"] is None for r in rows if not r["penalty"])
    # einzeln: der Letzte zahlt den ersten Betrag
    fake = [{"team": n, "points": p} for n, p in (("A", 30), ("B", 20), ("C", 10), ("D", 0))]
    z = sidebets.penalty_zone(fake, [10, 5, 2])
    assert [(r["team"], r["pays"]) for r in z["teams"]] == [("B", 2), ("C", 5), ("D", 10)]


def test_underdog_split_and_180_payouts(db, setup):
    users, teams, m = setup
    best = [u for u in sidebets.underdogs(_state(db))][:1]
    assert sidebets.underdog_share(best, 50) == 25  # Anna und Ben haben ihn -> geteilt
    assert sidebets.underdog_share(best, None) is None

    def rows(*tips):  # (Name, Abstand, Platz)
        return [{"tip": n, "diff": d, "rank": r} for n, d, r in tips]
    cfg = {"tip180_jackpot": 50}
    # genau getroffen: nur der eine bekommt den Jackpot
    r = rows(("anna", 0, 1), ("ben", 3, 2))
    assert sidebets.tip_payouts(r, cfg, final=True) == {"jackpot": True, "to_ranking": 0}
    assert [x["wins"] for x in r] == [50, None]
    # während des Turniers (gegen die Hochrechnung) wird nichts vergeben
    r = rows(("anna", 0, 1), ("ben", 3, 2))
    assert sidebets.tip_payouts(r, cfg, final=False) == {"jackpot": False, "to_ranking": 0}
    assert [x["wins"] for x in r] == [None, None]
    # keiner genau: die nächsten Tipps bekommen nichts, die 50 € gehen ins Ranking
    r = rows(("anna", 2, 1), ("ben", 5, 2))
    assert sidebets.tip_payouts(r, cfg, final=True) == {"jackpot": False, "to_ranking": 50}
    assert [x["wins"] for x in r] == [None, None]
    assert sidebets.tip_payouts([], cfg, final=True)["to_ranking"] == 50  # keiner hat getippt
    assert sidebets.tip_payouts(r, {"tip180_jackpot": None}, final=True)["to_ranking"] == 0


def test_ranking_prizes_with_unclaimed_jackpot():
    def lb(*pts):
        return [{"team": i, "points": p} for i, p in enumerate(pts)]
    rows = lb(300, 200, 100, 50)
    assert sidebets.ranking_prizes(rows, [100, 60, 40]) == [100, 60, 40]
    assert [r["prize"] for r in rows] == [100, 60, 40, None]
    # nicht gewonnener 180er-Jackpot: im Verhältnis dazu (100/60/40 + 50 -> 125/75/50)
    sidebets.ranking_prizes(rows, [100, 60, 40], bonus=50)
    assert [r["prize"] for r in rows] == [125, 75, 50, None]
    # Gleichstand auf Platz 2 und 3: (60 + 40) / 2
    rows = lb(300, 200, 200, 50)
    sidebets.ranking_prizes(rows, [100, 60, 40])
    assert [r["prize"] for r in rows] == [100, 50, 50, None]
    # noch keine Punkte / keine Beträge: nichts
    rows = lb(0, 0)
    assert sidebets.ranking_prizes(rows, [100]) == [] and rows[0]["prize"] is None
    assert sidebets.ranking_prizes(lb(5, 3), []) == []


def test_old_settings_and_admin_form(db, season, setup, make_user):
    from app.config_store import set_setting
    # alte Einstellung (Anzahl + Texte wie "stake back") wird übernommen, Texte verschwinden
    set_setting(db, f"sidebets:{season.key}", {"penalty_places": 2, "penalty_note": "€5", "underdog_note": "stake back",
                                                "tip180_note": "stake back", "total180": None})
    cfg = sidebets.settings(db, season)
    assert cfg["penalty"] == [None, None] and "underdog_note" not in cfg and cfg["tip180_jackpot"] == 50
    make_user("boss", admin=True)
    ca = _login("boss")
    try:
        page = ca.get("/fantasy/admin").text
        assert 'name="penalty_amount"' in page and 'name="tip180_jackpot"' in page and 'value="50"' in page
        assert "stake back" not in page and "Last place" in page
        ca.post("/fantasy/admin/side-bets", data={
            "penalty_amount": ["10", "5", ""], "underdog": "1", "underdog_prize": "20", "tip180": "1",
            "tip180_jackpot": "50", "prize": ["100", "60,50", "", ""], "total180": ""})
        cfg = sidebets.settings(db, season)
        assert cfg["penalty"] == [10, 5, None] and cfg["underdog_prize"] == 20
        assert cfg["tip180_jackpot"] == 50 and cfg["prizes"] == [100, 60.5] and "tip180_prizes" not in cfg
        from app.config_store import get_setting
        assert not set(sidebets.OLD_KEYS) & set(get_setting(db, f"sidebets:{season.key}"))
        season.teams_locked = True
        db.commit()
        side = ca.get("/fantasy/side-bets").text
        assert "last €10 · 2nd to last €5" in side and "Exactly right: €50" in side
        assert "go into the" in side and "ranking prizes" in side
        assert "€10 each (€20 split 2 ways)" in side  # Anna und Ben teilen den Underdog-Gewinn
        assert "pays €" in side and "stake back" not in side
        home = ca.get("/fantasy").text
        assert "→ €10 each" in home and "stake back" not in home and "pays €" in home
        assert 'class="sb-pay prize"' in home and "€80.25" in home  # Anna und Ben gleichauf vorn: (100 + 60.50) / 2
        rules_page = ca.get("/fantasy/rules").text
        assert "wins €20 – several picked it: split" in rules_page and "Exactly right: €50" in rules_page
        assert "Ranking prizes:</strong> 1st €100 · 2nd €60.50" in rules_page
    finally:
        ca.__exit__(None, None, None)
