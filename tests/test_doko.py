"""Doppelkopf: Punkte, Kartenregeln, Tisch in der App (nichts verraten!), Punkteblock, Stats, Bestätigen, Backup."""

import json
import random
from contextlib import nullcontext

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import backup, beerpong, competitors, confirmations, doko, feed, models
from app import doko_cards as dc
from app.main import app

BASE = {"play": [0, 1, 2, 3], "re": [0, 1], "winner": "re"}


def _r(**kw):
    return doko.clean_round({**BASE, **kw}, 4)


# ---------------------------------------------------------------- Punkte


@pytest.mark.parametrize("kw,points", [
    ({}, [1, 1, -1, -1]),
    ({"winner": "kontra"}, [-2, -2, 2, 2]),  # gegen die Alten
    ({"level": 2, "say_re": 1, "say_kontra": 1}, [7, 7, -7, -7]),  # 1 + 2 (unter 60) + 2 Re + 2 Kontra
    ({"fox": [1, 0], "charlie": [0, 1], "doko": [2, 0]}, [3, 3, -3, -3]),
    ({"fox": [0, 2]}, [-1, -1, 1, 1]),  # Sonderpunkte der Verlierer überwiegen
    ({"re": [2], "level": 4, "fox": [1, 0]}, [-5, -5, 15, -5]),  # Solo: dreifach, keine Sonderpunkte
    ({"re": [2], "winner": "kontra"}, [1, 1, -3, 1]),  # Solo: kein "gegen die Alten"
    ({"factor": 2, "level": 1}, [4, 4, -4, -4]),
    ({"manual": 7, "factor": 4, "level": 3}, [7, 7, -7, -7]),
])
def test_round_points(kw, points):
    p = doko.round_points(_r(**kw))
    assert [p[i] for i in range(4)] == points
    plus = doko.round_points(_r(**kw), "plus")
    assert [plus[i] for i in range(4)] == [max(x, 0) for x in points]


@pytest.mark.parametrize("kw", [{"re": []}, {"re": [0, 1, 2]}, {"re": [7]}, {"winner": ""}, {"level": 9}, {"say_re": 2}, {"fox": ["x", 0]},
                                {"factor": 3}, {"manual": -1}])
def test_invalid_rounds(kw):
    with pytest.raises(doko.DokoError):
        _r(**kw)


def test_five_at_the_table():
    with pytest.raises(doko.DokoError):
        doko.clean_round({**BASE, "play": [0, 1, 2]}, 5)
    with pytest.raises(doko.DokoError):  # wer aussetzt, kann nicht Re sein
        doko.clean_round({**BASE, "play": [1, 2, 3, 4]}, 5)
    d = doko.clean_round({**BASE, "play": [0, 1, 3, 4]}, 5)
    assert set(doko.round_points(d)) == {0, 1, 3, 4}
    d = doko.clean_round({**BASE, "play": [0, 1, 2, 3, 4], "level": 1}, 5)  # alle fünf: 2 gegen 3
    assert doko.round_points(d) == {0: 2, 1: 2, 2: -2, 3: -2, 4: -2}
    d = doko.clean_round({**BASE, "play": [0, 1, 2, 3, 4], "re": [2]}, 5)  # Solo: vierfach
    assert doko.round_points(d) == {0: -1, 1: -1, 2: 4, 3: -1, 4: -1}


# ---------------------------------------------------------------- Karten


def test_tricks():
    win = lambda cards, trump="normal", **kw: dc.trick_winner(list(enumerate(cards)), trump, **kw)  # noqa: E731
    assert win(["CA", "CT", "CK", "CA"]) == 0  # gleiche Karte: die erste
    assert win(["CA", "D9", "CK", "DA"]) == 3  # Trumpf sticht, Karo-Ass über Karo-9
    assert win(["CA", "SA", "HK", "S9"]) == 0  # andere Farbe sticht nicht
    assert win(["CQ", "HT", "HT", "SQ"]) == 1 and win(["CQ", "HT", "HT", "SQ"], second_ten=True) == 2
    assert win(["DK", "CQ", "DA", "HT"], "queens") == 1 and win(["HK", "HT", "HA", "DA"], "queens") == 2
    assert win(["CJ", "CQ", "HT", "SJ"], "jacks") == 0
    assert win(["CA", "HT", "CQ", "SQ"], "clubs") == 0 and win(["DA", "CJ", "SQ", "HT"], "clubs") == 1  # nur Kreuz ist Trumpf
    assert win(["CJ", "CQ", "CK", "CT"], "clubs") == 3 and win(["HK", "HT", "HQ", "CJ"], "clubs") == 3
    assert dc.legal(["CQ", "SQ", "HT", "SK"], [[0, "SA"]], "clubs") == ["SQ", "SK"]  # Pik-Dame ist hier Pik
    assert dc.eyes(dc.deck()) == 240 and len(dc.deck()) == 40 and len(dc.deck(True)) == 48


def test_follow_suit():
    hand = ["HT", "CQ", "DA", "HA", "SK"]
    assert dc.legal(hand, [[0, "DK"]], "normal") == ["HT", "CQ", "DA"]
    assert dc.legal(hand, [[0, "HK"]], "normal") == ["HA"]  # Herz-10 ist Trumpf
    assert dc.legal(hand, [[0, "HK"]], "queens") == ["HT", "HA"]
    assert dc.legal(hand, [[0, "CA"]], "normal") == hand


def _deal(hands, dealer=3, bids=None):
    d, bids = dc.new_deal(dealer, rng=random.Random(1), players=len(hands)), bids or ("ok",) * len(hands)
    d["hands"], d["size"] = [list(h) for h in hands], len(hands[0])
    for s in range(len(hands)):
        dc.bid(d, s, bids[s])
    return d


def test_parties_wedding_silent_and_solo():
    w = [["CQ", "CQ", "D9"], ["SA", "SA", "SK"], ["HA", "HT", "HK"], ["CA", "CA", "CK"]]
    d = _deal(w)
    assert d["kind"] == "silent" and d["re"] == [0]
    assert dc.view(d, 1)["kind"] == "normal" and dc.view(d, 0)["kind"] == "silent"  # nur er selbst weiß es
    d = _deal(w, bids=("wedding", "ok", "ok", "ok"))
    assert d["re"] == [0] and dc.say_options(d, 0) == []  # erst nach der Klärung ansagen
    assert dc.view(d, 1)["party"] is None and dc.view(d, 0)["party"] == "re"
    for s, c in ((0, "D9"), (1, "SA"), (2, "HT"), (3, "CA")):
        dc.play(d, s, c)
    assert d["re"] == [0, 2] and d["clear"] == 1 and dc.known(d) == ["re", "kontra", "re", "kontra"]
    d = _deal(w, bids=("wedding", "solo:jacks", "solo:queens", "ok"))
    assert d["kind"] == "solo" and d["re"] == [1] and d["trump"] == "jacks"  # Solo vor Hochzeit, der erste zählt
    assert dc.turn(d) == 1  # der Solist kommt raus (nicht der Platz hinter dem Geber)
    for bad in ("wedding", "solo:clubs", "solo:aces"):
        with pytest.raises(dc.CardError):
            _deal(w, bids=("ok", bad, "ok", "ok"))


def test_kreuzfloete_needs_every_club():
    hand, rest = ["CA", "CT", "CK", "CQ", "CJ"], ["CA", "CT", "CK", "CQ", "CJ"]
    d = dc.new_deal(0, rng=random.Random(1))
    d["hands"], d["size"] = [hand, rest[:4] + ["SA"], ["HA"] * 5, ["DA"] * 5], 5
    assert dc.bid_options(d, 0) == ["ok", "solo:queens", "solo:jacks", "solo:clubs"]
    assert dc.bid_options(d, 1) == dc.bid_options(d, 2) == ["ok", "solo:queens", "solo:jacks"]
    dc.bid(d, 0, "solo:clubs")
    for s in (1, 2, 3):
        dc.bid(d, s, "ok")
    assert dc.view(d, 2)["solo"] == "Kreuzflöte" and dc.turn(d) == 0
    dc.play(d, 0, "CK")
    dc.play(d, 1, "CT")
    with pytest.raises(dc.CardError):
        dc.play(d, 3, "DA")  # nicht dran
    dc.play(d, 2, "HA")
    dc.play(d, 3, "DA")  # Karo ist hier kein Trumpf
    assert d["winners"] == [1]


def test_five_players_the_heart_tens_are_re():
    d = _deal([["CQ", "D9"], ["HT", "SA"], ["CQ", "HK"], ["HT", "CA"], ["SK", "CK"]], dealer=4)
    assert d["re"] == [1, 3] and d["kind"] == "normal"
    for s, c in enumerate(("CQ", "HT", "CQ")):
        dc.play(d, s, c)
    assert dc.known(d) == [None, "re", None, None, None] and dc.known(d, 3) == ["kontra", "re", "kontra", "re", "kontra"]
    both = [["HT", "HT"], ["CQ", "SA"], ["CQ", "HK"], ["SA", "CA"], ["SK", "CK"]]
    d = _deal(both, dealer=4)
    assert d["kind"] == "silent" and d["re"] == [0] and dc.view(d, 1)["kind"] == "normal"
    assert _deal(both, dealer=4, bids=("wedding", "ok", "ok", "ok", "ok"))["kind"] == "wedding"
    assert dc.new_deal(0, True, players=5)["size"] == 8  # zu fünft immer ohne Neunen


def test_unanswered_wedding_is_a_solo():
    d = _deal([["CQ", "CQ", "HT"], ["SA", "SA", "SK"], ["HA", "HA", "HK"], ["CA", "CA", "CK"]], bids=("wedding", "ok", "ok", "ok"))
    dc.run_bots(d, {0, 1, 2, 3})
    r = dc.result(d)
    assert d["phase"] == "done" and d["winners"] == [0, 0, 0] and r["re"] == [0]
    assert abs(doko.round_points(r)[0]) == 3 * abs(doko.round_points(r)[1])


def test_only_re_kontra_and_bock():
    seed = 5
    d = dc.new_deal(3, rng=random.Random(5))
    while sorted(h.count("CQ") for h in d["hands"]) != [0, 0, 1, 1]:
        d = dc.new_deal(3, rng=random.Random(seed := seed + 1))
    for s in range(4):
        dc.bid(d, s, "ok")
    re, re2 = d["re"]
    ko, ko2 = (s for s in range(4) if s not in d["re"])
    assert dc.say_options(d, re) == [1]
    for bad in (2, 5, "bock", ""):  # keine Absagen, Bock erst nach Re und Kontra
        with pytest.raises(dc.CardError):
            dc.say(d, re, bad)
    dc.say(d, re, 1)
    assert dc.known(d)[re] == "re" and dc.say_options(d, re) == dc.say_options(d, re2) == []
    d["hands"][ko] = d["hands"][ko][:8]
    assert dc.say_options(d, ko) == [1]  # Antwort eine Karte später erlaubt
    d["hands"][ko2] = d["hands"][ko2][:7]
    assert dc.say_options(d, ko2) == []
    dc.say(d, ko, 1)
    assert dc.say_options(d, re) == dc.say_options(d, ko) == ["bock"]
    d["hands"][re2] = d["hands"][re2][:6]
    assert dc.say_options(d, re2) == []  # zu spät
    dc.say(d, re, "bock")
    assert all(dc.say_options(d, s) == [] for s in range(4))
    r = dc.result(_played([(0, ["CT"] * 4)], say=(1, 1)) | {"bock": True})
    assert (r["say_re"], r["say_kontra"], r["factor"]) == (1, 1, 2)
    assert doko.round_value(r) == 2 * sum(n for _, n in doko.breakdown(r))


def _played(won_by, say=(0, 0), re=(0, 1)):
    """Fertiges Blatt: won_by = [(Gewinner, vier Karten in Sitzreihenfolge), …]"""
    return {"hands": [[]] * 4, "kind": "normal", "trump": "normal", "re": list(re), "say": {"re": say[0], "kontra": say[1]},
            "plays": [[s, c] for _, cards in won_by for s, c in enumerate(cards)], "winners": [w for w, _ in won_by]}


def test_result_of_a_round():
    ace, ten, nil = ["CA"] * 4, ["CT"] * 4, ["C9"] * 4  # 44, 40, 0 Augen
    fox = ["CJ", "DA", "DA", "D9"]
    r = dc.result(_played([(0, ace), (1, ten), (0, ten), (2, ten), (0, fox)]))
    assert r["winner"] == "re" and r["eyes"] == [148, 40] and r["level"] == 2
    assert r["fox"] == [1, 0]  # der eigene Fuchs von Platz 1 zählt nicht
    assert r["doko"] == [3, 1] and r["charlie"] == [1, 0]
    # genau 120 : 120
    even = [(0, ten)] * 3 + [(2, ten)] * 3 + [(2, nil)]
    assert dc.result(_played(even))["winner"] == "kontra"
    assert dc.result(_played(even, say=(0, 1)))["winner"] == "re"  # nur Kontra angesagt: Re reichen 120
    assert dc.result(_played(even, say=(1, 1)))["winner"] == "kontra"


def test_pitter_wins_tricks():
    win = lambda cards, trump="normal": dc.trick_winner(list(enumerate(cards)), trump)  # noqa: E731
    assert win(["SA", "DK", "ST", "DK"]) == 3 and win(["DK", "DK", "SA", "ST", "SK"]) == 1  # der zweite schlägt den ersten
    assert win(["DK", "DK", "DT", "SA"]) == 2 and win(["DK", "DK", "SA", "SA"], "clubs") == 0
    one, both, none = ["SA", "DK", "ST", "SK"], ["SA", "DK", "ST", "DK"], ["SA", "DK", "DT", "DK"]
    assert dc.result(_played([(1, one)]))["pitter"] == 1 and dc.result(_played([(3, both)]))["pitter"] == 2
    assert dc.result(_played([(2, none)]))["pitter"] == 0
    assert dc.result(_played([(0, ["DK", "SA", "ST", "SK"])]) | {"trump": "queens", "kind": "solo"})["pitter"] == 0


def test_bock_rounds(db, people, cids):
    """Pitter: so viele Spiele wie Spieler doppelt, Überlappung vierfach, nie mehr."""
    guest = competitors.create_guest(db, "Kurt").id
    g = doko.create_game(db, [*cids, guest], people[0], cents=10)
    base, seen = {"play": [0, 1, 2, 3, 4], "re": [0, 1], "winner": "re"}, []
    for pitter in (1, 0, 1, 0, 0, 0, 2, 1, 0, 0, 0, 0, 0, 0):
        f = doko.bock_factors(g)[0]
        seen.append(f)
        doko.save_round(db, g, {**base, "pitter": pitter, "factor": f}, g.version)
    assert seen == [1, 2, 2, 4, 4, 4, 2, 4, 4, 4, 4, 4, 2, 1]
    assert doko.totals(g) == [42, 42, -42, -42, -42]
    assert doko.bock_state(g) is None and sum(doko.balances(g)) == 0  # 2 gegen 3: gegen den Schnitt abgerechnet
    assert doko.balances(g) == [504, 504, -336, -336, -336]
    doko.save_round(db, g, {**base, "pitter": 2}, g.version)
    assert doko.bock_state(g) == {"factor": 4, "left": 5}


def test_bock_round_in_the_app(db, people, cids):
    g = doko.create_game(db, cids, people[0], cards=True, rng=random.Random(1))
    g.rounds.append(models.DokoRound(seq=0, dealer=0, data={**_r(), "pitter": 1}))
    g.deal = {**dc.new_deal(1, rng=random.Random(2)), "at": g.deal["at"]}
    db.commit()
    assert doko.table_view(g, 0)["bock_round"] == {"factor": 2, "left": 4}
    for s in range(4):
        doko.act(db, g, s, "bid", "ok")
    while g.deal["phase"] == "play":
        s = dc.turn(g.deal)
        doko.act(db, g, s, "play", dc.bot_card(g.deal, s))
    v = doko.table_view(g, 0)
    assert v["result"]["factor"] == 2 == g.rounds[1].data["factor"] and v["result"]["value"] == 2 * sum(n for _, n in v["result"]["parts"])


def test_doppelkopf_needs_fifty_with_five():
    def score(cards):
        return dc.result({**_played([(0, cards)]), "hands": [[]] * len(cards)})["doko"]
    assert score(["CT"] * 4) == [1, 0] and score(["CA", "CA", "CT", "CK"]) == [0, 0]
    assert score(["CA", "CA", "CT", "CT", "CK"]) == [0, 0]  # 46 reichen zu fünft nicht
    assert score(["CA", "CA", "CT", "CT", "HT"]) == [1, 0]


def test_many_random_deals_add_up():
    for i in range(300):
        rng = random.Random(i)
        n = 4 + i % 2
        nines = i % 4 == 0
        d = dc.new_deal(i % n, nines, i % 3 == 0, rng, n)
        if i % 5 == 0:
            dc.bid(d, 1, rng.choice(dc.bid_options(d, 1)))
        dc.run_bots(d, set(range(n)))
        r = dc.result(d)
        pts = doko.round_points(r)
        assert sum(r["eyes"]) == 240 and len(pts) == n
        assert sum(pts.values()) == (0 if n == 4 or len(r["re"]) == 1 else pts[next(s for s in range(n) if s not in r["re"])])
        assert sorted(c for _, c in d["plays"]) == sorted(dc.deck(nines))
        if d["kind"] == "solo":
            assert d["plays"][0][0] == d["re"][0]


# ---------------------------------------------------------------- Tisch


@pytest.fixture
def people(db, make_user):
    return [make_user(n) for n in ("olli", "kevin", "anna", "tim")]


@pytest.fixture
def cids(db, people):
    return [competitors.competitor_for_user(db, u).id for u in people]


@pytest.fixture
def phones(people):
    out = []
    for u in people:
        c = TestClient(app)
        c.post("/login", data={"username": u.username, "password": "secret123"})
        out.append(c)
    return out


def _hand_play(phones, url, seats):
    """Ein ganzes Blatt über die Handys spielen; gibt die letzten Ansichten zurück."""
    for i in seats:
        phones[i].post(f"{url}/act", data={"what": "bid", "value": "ok"})
    for _ in range(60):
        st = phones[seats[0]].get(f"{url}/state").json()
        if st["phase"] == "done":
            return st
        me = phones[st["turn"]].get(f"{url}/state").json()
        r = phones[st["turn"]].post(f"{url}/act", data={"what": "play", "value": me["legal"][0], "n": len(me["plays"])}).json()
        assert r["error"] is None
    raise AssertionError("round never ended")


def test_four_phones_play_a_round(db, people, cids, phones):
    r = phones[0].post("/doko/new", data={"play": "cards", "nines": "1", "count": "zero", "cents": "10",
                                          **{f"p{i}": c for i, c in enumerate(cids)}}, follow_redirects=False)
    url = r.headers["location"]
    g = db.scalar(select(models.DokoGame))
    hands = [list(h) for h in g.deal["hands"]]
    for i, c in enumerate(phones):  # jeder sieht nur die eigenen Karten
        st = c.get(f"{url}/state").json()
        assert sorted(st["hand"]) == sorted(hands[i]) and "hands" not in st and "re" not in st and st["known"] == [None] * 4
        page = c.get(url).text
        assert page.count('"hand":') == 1 and '"hands"' not in page
    st = _hand_play(phones, url, [0, 1, 2, 3])
    assert sum(st["result"]["points"]) == 0 and st["totals"] == st["result"]["points"] and sum(st["result"]["eyes"]) == 240
    assert phones[1].post(f"{url}/act", data={"what": "next"}).json()["round"] == 2
    db.expire_all()
    assert len(g.rounds) == 1 and g.deal["dealer"] == 1 and g.deal["phase"] == "bid"
    assert "Score pad" in phones[2].get(f"{url}/sheet").text
    # Punkteblock-Eingaben sind hier gesperrt
    assert phones[0].get(f"{url}/round", follow_redirects=False).status_code == 303
    phones[0].post(f"{url}/round", data={"re": ["0", "1"], "winner": "re", "v": g.version})
    db.expire_all()
    assert len(g.rounds) == 1
    phones[3].post(f"{url}/finish")
    db.expire_all()
    assert g.status == "finished" and "Same players again" in phones[0].get(url).text
    assert doko.compute_stats(db)[cids[0]].rounds == 1
    assert phones[0].get(f"{url}/state").json()["status"] == "finished"


def test_secrets_stay_secret_during_play(db, people, cids, phones):
    """Zu keinem Zeitpunkt verrät die Ansicht fremde Karten, das stille Solo oder die Partei der anderen."""
    for seed in range(40):
        n = 4 + seed % 2
        d = dc.new_deal(seed % 4, seed % 4 == 0, rng=random.Random(seed), players=n)
        for s in range(n):
            dc.bid(d, s, "ok")
        while d["phase"] == "play":
            shown = [s for s, c in d["plays"] if c == dc.re_card(d)] + [s for s, _, _ in d["says"]]
            for seat in (*range(n), None):
                v = dc.view(d, seat)
                assert not {"hands", "re", "bids_all"} & set(v)
                for s in range(n):
                    if v["known"][s] == "re":
                        assert s in shown
                    if v["known"][s] == "kontra":
                        assert len([x for x, c in d["plays"] if c == dc.re_card(d)]) == 2 or s in shown
                if d["kind"] == "silent" and seat not in d["re"]:
                    assert v["kind"] == "normal" and v["soloist"] is None
            s = dc.turn(d)
            dc.play(d, s, dc.bot_card(d, s))


def test_bots_fill_the_table_and_rules_are_enforced(db, people, cids, phones):
    url = phones[0].post("/doko/new", data={"play": "cards", "count": "zero", "p1": cids[0]}, follow_redirects=False).headers["location"]
    g = db.scalar(select(models.DokoGame))
    assert [p.competitor.is_bot for p in g.players] == [True, False, True, True] and g.deal["size"] == 10
    st = phones[0].get(f"{url}/state").json()
    assert st["decided"] == [True, False, True, True] and st["me"] == 1
    act = lambda c, **kw: c.post(f"{url}/act", data=kw)  # noqa: E731
    st = act(phones[0], what="bid", value="ok").json()
    assert st["turn"] == 1 and st["error"] is None
    missing = next(c for c in dc.deck(False) if c not in st["hand"])
    assert "don't have" in act(phones[0], what="play", value=missing).json()["error"]
    assert "moved on" in act(phones[0], what="play", value=st["legal"][0], n=30).json()["error"]
    wrong = [c for c in st["hand"] if c not in st["legal"]]
    if wrong:
        assert "follow suit" in act(phones[0], what="play", value=wrong[0]).json()["error"]
    assert act(phones[1], what="play", value=st["legal"][0]).status_code == 403  # sitzt nicht am Tisch
    watcher = phones[1].get(f"{url}/state").json()
    assert watcher["hand"] == [] and watcher["me"] is None and watcher["party"] is None
    assert phones[1].get(url).status_code == 200
    done = _hand_play({1: phones[0], 0: phones[0]}, url, [1])
    assert done["result"]
    phones[0].post(f"{url}/finish")
    assert not doko.compute_stats(db)  # Tische mit Computer zählen nicht
    assert not [i for i in feed.news(db) if i.sport == "doko"]
    again = phones[0].get(f"/doko/new?again={g.id}").text
    assert f'"{cids[0]}"' in again or f"&#34;{cids[0]}&#34;" in again
    assert all(not c.is_bot for c in competitors.all_competitors(db))


def test_five_seats_in_the_app(db, people, cids, phones):
    form = {"play": "cards", "count": "zero", "cents": "10", "nines": "1", "p0": cids[0], "p1": cids[1], "p2": "", "p3": cids[2], "p4": ""}
    url = phones[0].post("/doko/new", data=form, follow_redirects=False).headers["location"]
    g = db.scalar(select(models.DokoGame))
    assert len(g.players) == 5 and g.deal["size"] == 8 and [p.competitor.is_bot for p in g.players] == [False, False, True, False, True]
    st = _hand_play({0: phones[0], 1: phones[1], 3: phones[2]}, url, [0, 1, 3])
    assert len(st["result"]["points"]) == 5 and sum(st["result"]["eyes"]) == 240 and len(st["plays"]) == 40
    assert phones[1].post(f"{url}/act", data={"what": "next"}).json()["dealer"] == 1
    phones[0].post(f"{url}/finish")
    assert phones[0].get(url).status_code == 200
    assert phones[0].get(f"/doko/new?again={g.id}").status_code == 200


def test_computer_helps_when_someone_is_away(db, people, cids):
    g = doko.create_game(db, cids, people[0], cards=True, rng=random.Random(3))
    with pytest.raises(doko.DokoError):
        doko.act(db, g, 0, "auto")
    g.deal = {**g.deal, "at": "2026-01-01T00:00:00+00:00"}
    db.commit()
    doko.act(db, g, 0, "auto")
    assert g.deal["bids"][0] is None and all(b is not None for b in g.deal["bids"][1:])  # nie für sich selbst
    doko.act(db, g, 0, "bid", "ok")
    assert g.deal["phase"] == "play" and dc.turn(g.deal) == 1
    g.deal = {**g.deal, "at": "2026-01-01T00:00:00+00:00"}
    db.commit()
    doko.act(db, g, 0, "auto")
    assert len(g.deal["plays"]) == 1


def test_card_table_needs_members(db, people, cids):
    guest = competitors.create_guest(db, "Kurt").id
    with pytest.raises(doko.DokoError):
        doko.create_game(db, [*cids[:3], guest], people[0], cards=True)
    with pytest.raises(doko.DokoError):
        doko.create_game(db, [*cids, guest], people[0], cards=True)
    bots = [b.id for b in doko.bots(db)][:3]
    with pytest.raises(doko.DokoError):  # am Punkteblock sitzen keine Computer
        doko.create_game(db, [cids[0], *bots], people[0])


# ---------------------------------------------------------------- Punkteblock


def test_score_pad(db, people, cids, phones):
    olli, _, _, tim = phones
    url = olli.post("/doko/new", data={"play": "pad", "count": "zero", "cents": "10", **{f"p{i}": c for i, c in enumerate(cids)},
                                       "p4": "guest", "g4": "Kurt"}, follow_redirects=False).headers["location"]
    g = db.scalar(select(models.DokoGame))
    assert "Round 1" in olli.get(f"{url}/round").text
    data = {"play": ["1", "2", "3", "4"], "re": ["1"], "winner": "re", "level": "1", "v": "0"}
    olli.post(f"{url}/round", data=data)
    db.expire_all()
    assert doko.totals(g) == [0, 6, -2, -2, -2] and doko.next_dealer(g) == 1
    page = tim.post(f"{url}/round", data=data).text  # veralteter Stand: nichts doppelt
    db.expire_all()
    assert "meantime" in page and len(g.rounds) == 1
    olli.post(f"{url}/round", data={"play": ["0", "2", "3", "4"], "re": ["0", "2"], "winner": "kontra", "repeat": "1", "v": "1"})
    db.expire_all()
    assert doko.totals(g) == [-2, 6, -4, 0, 0] and doko.next_dealer(g) == 1
    rid = g.rounds[1].id
    assert "Correct round" in olli.get(f"{url}/rounds/{rid}").text
    olli.post(f"{url}/rounds/{rid}", data={"play": ["0", "2", "3", "4"], "re": ["0", "2"], "winner": "re", "by_hand": "1", "manual": "4", "v": "2"})
    db.expire_all()
    assert doko.totals(g) == [4, 6, 2, -6, -6]
    olli.post(f"{url}/finish")
    page = olli.get(url).text
    assert "Who pays whom" in page and "€0.60" in page
    db.expire_all()
    pay = doko.settle(g)
    assert round(sum(x for _, _, x in pay), 2) == 1.2 and len(pay) <= 4
    assert "kevin won the Doppelkopf table (+6, 2 rounds)" in olli.get("/").text
    st = doko.compute_stats(db)[cids[1]]
    assert (st.tables_won, st.rounds, st.solos, st.solos_won, st.points) == (1, 1, 1, 1, 6)
    for path in ("/doko", "/doko/games", "/doko/stats", "/doko/rules"):
        assert olli.get(path).status_code == 200
    olli.post(f"{url}/reopen")
    olli.post(f"{url}/rounds/{rid}/delete", data={"v": "5"})
    db.expire_all()
    assert len(g.rounds) == 1 and g.status == "live"


def test_only_the_table_can_write(db, people, cids, phones, make_user):
    make_user("fremd")
    g = doko.create_game(db, cids, people[0])
    with TestClient(app) as c:
        c.post("/login", data={"username": "fremd", "password": "secret123"})
        assert c.get(f"/doko/games/{g.id}").status_code == 200
        assert c.get(f"/doko/games/{g.id}/round").status_code == 403
        assert c.post(f"/doko/games/{g.id}/finish").status_code == 403


def test_errors_on_a_new_table(db, people, cids, phones):
    for data, text in (({"play": "pad", "p0": cids[0]}, "4 to 6 players"), ({"play": "cards", "p0": cids[0], "p1": cids[0]}, "only sit"),
                       ({"play": "cards", "p0": cids[0], "cents": "1.5"}, "whole cents")):
        r = phones[0].post("/doko/new", data={"count": "zero", **data})
        assert r.status_code == 400 and text in r.text
    assert db.scalar(select(models.DokoGame.id)) is None


# ---------------------------------------------------------------- Zusammenspiel


def test_confirm_and_decline(db, people, cids):
    people[1].confirm_games = True
    db.commit()
    g = doko.create_game(db, cids, people[0])
    doko.save_round(db, g, BASE, 0)
    doko.finish(db, g)
    assert cids[1] not in doko.compute_stats(db) and cids[0] in doko.compute_stats(db)
    assert confirmations.describe(db, confirmations.pending_for(db, people[1])[0])["title"] == "Doppelkopf"
    confirmations.decline(db, people[1], "doko", g.id)
    db.refresh(g)
    assert g.players[1].competitor.display_name == "kevin (guest)" and cids[1] not in doko.compute_stats(db)


def test_backup_keeps_the_tables(db, people, cids, tmp_path):
    from app.db import Base
    g = doko.create_game(db, cids, people[0], cents=5)
    doko.save_round(db, g, {**BASE, "level": 2}, 0)
    data = json.loads(json.dumps(backup.export_platform(db)))
    engine = create_engine(f"sqlite:///{tmp_path / 'r.db'}")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as fresh:
        assert backup.restore_platform(fresh, data, {})
        fresh.commit()
        ng = fresh.scalar(select(models.DokoGame))
        assert doko.totals(ng) == doko.totals(g) and ng.options["cents"] == 5


def test_linking_a_guest_moves_all_games(db, people, cids, make_user):
    """Gast -> Konto: auch Beer Pong und Doppelkopf des Kontos wandern mit."""
    boss = make_user("boss", admin=True)
    guest = competitors.create_guest(db, "Timmy")
    db.commit()
    doko.create_game(db, cids, boss)
    beerpong.create_game(db, 6, [cids[3]], [cids[0]], boss)
    with TestClient(app) as c:
        c.post("/login", data={"username": "boss", "password": "secret123"})
        c.post(f"/darts/players/{guest.id}/link", data={"user_id": people[3].id})
    db.expire_all()
    assert db.get(models.Competitor, cids[3]) is None and guest.user_id == people[3].id
    assert db.scalar(select(models.DokoPlayer.competitor_id).where(models.DokoPlayer.position == 3)) == guest.id
