"""Doppelkopf mit Karten: geben, ansagen, Stiche, abrechnen, Computer-Spieler. Reine Spiellogik ohne Datenbank.

Karte = Farbe + Wert: C Kreuz, S Pik, H Herz, D Karo; A T K Q J 9 (T = 10). Jede Karte gibt es zweimal.
Ein Blatt ("deal") ist ein JSON-taugliches dict und wird nur über die Funktionen hier verändert. Es enthält alle
Hände - nach außen geht nur view().

Hausregeln der Runde:
- ohne Neunen (40 Karten; zu viert auch mit Neunen möglich)
- Re sind zu viert die beiden Kreuz-Damen, zu fünft die beiden Herz-10 (dann 2 gegen 3)
- Solos: Damen, Buben, Kreuzflöte (nur Kreuz ist Trumpf, alles andere Fehl; nur, wer jede Kreuz-Karte mindestens einmal hat). Der Solist kommt raus.
- Wer beide Re-Karten hat, sagt eine Hochzeit an (der erste fremde Stich unter den ersten drei findet den Partner, sonst
  allein) oder spielt still ein Solo. Solo geht vor Hochzeit.
- Ansagen nur Re und Kontra, danach "Bock" (die Runde zählt doppelt). Keine Absagen.
- Pitter = Karo-König: Holt er einen Stich, folgt eine Bockrunde (siehe doko.bock_factors); gewinnt er gegen den anderen
  Pitter im selben Stich, zählt das doppelt. Nur, wo Karo Trumpf ist - also nicht im Solo mit Vorbehalt.
- Von zwei gleichen Karten gewinnt die erste, beim Pitter die zweite (Option: auch die zweite Herz-10 sticht die erste).
"""

import random

SUITS, RANKS = "CSHD", "ATKQJ9"
EYES = {"A": 11, "T": 10, "K": 4, "Q": 3, "J": 2, "9": 0}
_Q, _J = [s + "Q" for s in SUITS], [s + "J" for s in SUITS]
TRUMPS = {
    "normal": ["HT", *_Q, *_J, "DA", "DT", "DK", "D9"],
    "clubs": ["CA", "CT", "CK", "CQ", "CJ", "C9"],
    "queens": _Q, "jacks": _J,
    # gibt es nicht mehr zur Auswahl, nur damit ein schon laufendes Blatt zu Ende gespielt werden kann:
    "hearts": ["HT", *_Q, *_J, "HA", "HK", "H9"], "spades": ["HT", *_Q, *_J, "SA", "ST", "SK", "S9"], "aces": [],
}
TRUMPS["diamonds"] = TRUMPS["normal"]
SOLOS = {"queens": "Queens solo", "jacks": "Jacks solo", "clubs": "Kreuzflöte"}
BOCK = "bock"
PITTER = "DK"
PARTIES = ("re", "kontra")


class CardError(ValueError):
    """Meldung für den Spieler."""


# ---------------------------------------------------------------- Karten


def deck(nines: bool = False) -> list[str]:
    return [s + r for s in SUITS for r in RANKS if nines or r != "9"] * 2


def category(card: str, trump: str) -> str:
    """Was bedient werden muss: "T" für Trumpf, sonst die Farbe."""
    return "T" if card in TRUMPS[trump] else card[0]


def legal(hand: list[str], trick: list, trump: str) -> list[str]:
    if not trick:
        return list(hand)
    need = category(trick[0][1], trump)
    return [c for c in hand if category(c, trump) == need] or list(hand)


def beats(new: str, best: str, trump: str, second_ten: bool = False) -> bool:
    if new == best == PITTER and PITTER in TRUMPS[trump]:
        return True  # der zweite Pitter schlägt den ersten
    order = TRUMPS[trump]
    if new in order:
        if best not in order:
            return True
        return order.index(new) < order.index(best) or (new == best == "HT" and second_ten)
    return best not in order and new[0] == best[0] and RANKS.index(new[1]) < RANKS.index(best[1])


def trick_winner(trick: list, trump: str, second_ten: bool = False) -> int:
    seat, best = trick[0]
    for s, c in trick[1:]:
        if beats(c, best, trump, second_ten):
            seat, best = s, c
    return seat


def eyes(cards) -> int:
    return sum(EYES[c[1]] for c in cards)


def sort_hand(hand: list[str], trump: str) -> list[str]:
    order = TRUMPS[trump]
    return sorted(hand, key=lambda c: (0, order.index(c)) if c in order else (1 + SUITS.index(c[0]), RANKS.index(c[1])))


# ---------------------------------------------------------------- Ablauf


def new_deal(dealer: int, nines: bool = False, second_ten: bool = False, rng=None, players: int = 4) -> dict:
    cards = deck(nines and players == 4)
    (rng or random.SystemRandom()).shuffle(cards)
    n = len(cards) // players
    return {"dealer": dealer, "size": n, "second_ten": second_ten, "hands": [cards[i * n:(i + 1) * n] for i in range(players)],
            "phase": "bid", "bids": [None] * players, "kind": "normal", "trump": "normal", "re": [], "clear": None,
            "plays": [], "winners": [], "say": {"re": 0, "kontra": 0}, "bock": False, "says": []}


def seats(d: dict) -> int:
    return len(d["hands"])


def re_card(d: dict) -> str:
    """Wer diese Karte hat, ist Re."""
    return "HT" if seats(d) == 5 else "CQ"


def tricks(d: dict) -> list[list]:
    return [d["plays"][i:i + seats(d)] for i in range(0, len(d["plays"]), seats(d))]


def current_trick(d: dict) -> list:
    n = len(d["plays"]) % seats(d)
    return d["plays"][-n:] if n else []


def turn(d: dict) -> int | None:
    """Wer muss spielen? (Bei den Vorbehalten sind alle gleichzeitig dran: None.)"""
    if d["phase"] != "play":
        return None
    t = current_trick(d)
    if t:
        return (t[-1][0] + 1) % seats(d)
    if d["winners"]:
        return d["winners"][-1]
    return d["re"][0] if d["kind"] == "solo" else (d["dealer"] + 1) % seats(d)


def bid_options(d: dict, seat: int) -> list[str]:
    hand = d["hands"][seat]
    flute = {c for h in d["hands"] for c in h if c[0] == "C"} <= set(hand)  # jede Kreuz-Karte mindestens einmal
    return ["ok"] + (["wedding"] if hand.count(re_card(d)) == 2 else []) + [f"solo:{k}" for k in SOLOS if k != "clubs" or flute]


def bid(d: dict, seat: int, what: str) -> None:
    if d["phase"] != "bid" or d["bids"][seat] is not None:
        raise CardError("You have already decided.")
    if what not in bid_options(d, seat):
        raise CardError("That's not possible with your cards.")
    d["bids"][seat] = what
    if None in d["bids"]:
        return
    order = [(d["dealer"] + i) % seats(d) for i in range(1, seats(d) + 1)]
    solo = next((s for s in order if d["bids"][s].startswith("solo:")), None)
    wedding = next((s for s in order if d["bids"][s] == "wedding"), None)
    holders = [s for s in range(seats(d)) if re_card(d) in d["hands"][s]]
    if solo is not None:
        d.update(kind="solo", trump=d["bids"][solo][5:], re=[solo])
    elif wedding is not None:
        d.update(kind="wedding", re=[wedding])
    else:
        d.update(kind="silent" if len(holders) == 1 else "normal", re=holders)
    d["phase"] = "play"


def play(d: dict, seat: int, card: str) -> None:
    if d["phase"] != "play" or turn(d) != seat:
        raise CardError("It's not your turn.")
    hand = d["hands"][seat]
    if card not in hand:
        raise CardError("You don't have that card.")
    if card not in legal(hand, current_trick(d), d["trump"]):
        raise CardError("You have to follow suit.")
    hand.remove(card)
    d["plays"].append([seat, card])
    if len(d["plays"]) % seats(d):
        return
    w = trick_winner(d["plays"][-seats(d):], d["trump"], d["second_ten"])
    d["winners"].append(w)
    if d["kind"] == "wedding" and d["clear"] is None:
        if w != d["re"][0]:
            d["re"], d["clear"] = sorted([d["re"][0], w]), len(d["winners"])
        elif len(d["winners"]) == 3:
            d["clear"] = 3  # niemand hat ihn genommen: allein gegen alle
    if not any(d["hands"]):
        d["phase"] = "done"


def party(d: dict, seat: int) -> str:
    return "re" if seat in d["re"] else "kontra"


def say_options(d: dict, seat: int) -> list:
    """Was darf seat gerade ansagen? 1 = Re bzw. Kontra (vor der zweiten eigenen Karte, als Antwort eine Karte später),
    danach "bock": wenn beide Seiten angesagt haben, darf jeder einmal verdoppeln (noch eine Karte später)."""
    if d["phase"] != "play" or (d["kind"] == "wedding" and d["clear"] is None):
        return []
    p = party(d, seat)
    mine, other = d["say"][p], d["say"][PARTIES[p == "re"]]
    played = d["size"] - len(d["hands"][seat]) - (d["clear"] or 0)
    if not mine:
        return [1] if played <= (2 if other else 1) else []
    return [BOCK] if other and not d.get("bock") and played <= 3 else []


def say(d: dict, seat: int, what) -> None:
    if what not in say_options(d, seat):
        raise CardError("It's too late for that announcement.")
    if what == BOCK:
        d["bock"] = True
    else:
        d["say"][party(d, seat)] = 1
    d["says"].append([seat, party(d, seat), what])


def known(d: dict, seat: int | None = None) -> list[str | None]:
    """Welche Partei jedes Spielers ist bekannt - öffentlich bzw. aus Sicht von seat?"""
    if d["phase"] == "bid":
        return [None] * seats(d)
    if d["phase"] == "done" or d["kind"] == "solo" or (d["kind"] == "wedding" and d["clear"]):
        return [party(d, s) for s in range(seats(d))]
    if d["kind"] == "wedding":
        return ["re" if s in d["re"] else None for s in range(seats(d))]
    out: list[str | None] = [None] * seats(d)
    shown = [s for s, c in d["plays"] if c == re_card(d)]
    for s in shown:
        out[s] = "re"
    for s, p, _ in d["says"]:
        out[s] = p
    if seat is not None:
        out[seat] = party(d, seat)
    if out.count("re") == 2 or len(shown) == 2 or (seat is not None and d["re"] == [seat]):
        out = [p or "kontra" for p in out]
    return out


def best_card(trick: list, winner: int) -> str:
    return next(c for s, c in trick if s == winner)


def result(d: dict) -> dict:
    """Abrechnung in der Form von DokoRound.data (siehe doko.breakdown)."""
    won: dict[str, list] = {"re": [], "kontra": []}
    fox, doko, charlie, pitter = [0, 0], [0, 0], [0, 0], 0
    all_tricks = tricks(d)
    for i, (t, w) in enumerate(zip(all_tricks, d["winners"], strict=True)):
        p = party(d, w)
        side = PARTIES.index(p)
        won[p].append(t)
        doko[side] += eyes(c for _, c in t) >= 10 * seats(d)  # 40, zu fünft 50
        fox[side] += sum(c == "DA" and party(d, s) != p for s, c in t)
        if best_card(t, w) == PITTER and PITTER in TRUMPS[d["trump"]]:
            pitter += sum(c == PITTER for _, c in t)
        if i == len(all_tricks) - 1:
            charlie[side] += best_card(t, w) == "CJ"
    e = {p: sum(eyes(c for _, c in t) for t in won[p]) for p in PARTIES}
    sr, sk = d["say"]["re"], d["say"]["kontra"]
    winner = "re" if e["re"] >= (120 if sk and not sr else 121) else "kontra"
    loser = PARTIES[winner == "re"]
    level = 4 if not won[loser] else sum(e[loser] < limit for limit in (90, 60, 30))
    if len(d["re"]) == 1:
        fox, doko, charlie = [0, 0], [0, 0], [0, 0]
    return {"play": list(range(seats(d))), "re": list(d["re"]), "winner": winner, "level": level, "say_re": sr, "say_kontra": sk,
            "fox": fox, "doko": doko, "charlie": charlie, "factor": 2 if d.get("bock") else 1, "repeat": False, "manual": None,
            "pitter": pitter, "eyes": [e["re"], e["kontra"]], "kind": d["kind"], "trump": d["trump"]}


# ---------------------------------------------------------------- Was ein Spieler sehen darf


def view(d: dict, seat: int | None) -> dict:
    """Alles für den Bildschirm von seat (None = Zuschauer) - ohne fremde Karten und ohne verdeckte Parteien."""
    bidding = d["phase"] == "bid"
    hand = sort_hand(d["hands"][seat], d["trump"]) if seat is not None else []
    mine = seat is not None and turn(d) == seat
    kind = d["kind"] if d["kind"] != "silent" or d["phase"] == "done" or (seat is not None and d["re"] == [seat]) else "normal"
    return {
        "phase": d["phase"], "dealer": d["dealer"], "turn": turn(d), "size": d["size"], "trump": d["trump"],
        "kind": "normal" if bidding else kind, "soloist": d["re"][0] if d["kind"] in ("solo", "wedding") and not bidding else None,
        "solo": SOLOS.get(d["trump"], "Solo") if d["kind"] == "solo" and not bidding else None,
        "searching": d["kind"] == "wedding" and not bidding and d["clear"] is None,
        "decided": [b is not None for b in d["bids"]], "bids": bid_options(d, seat) if bidding and seat is not None and d["bids"][seat] is None else [],
        "hand": hand, "legal": sorted(set(legal(d["hands"][seat], current_trick(d), d["trump"]))) if mine else [],
        "left": [len(h) for h in d["hands"]], "plays": d["plays"], "winners": d["winners"], "says": d["says"],
        "party": party(d, seat) if seat is not None and not bidding and not (d["kind"] == "wedding" and d["clear"] is None and seat not in d["re"]) else None,
        "known": known(d), "can_say": say_options(d, seat) if seat is not None else [],
    }


# ---------------------------------------------------------------- Computer-Spieler


def bot_bid(d: dict, seat: int) -> str:
    return "wedding" if d["hands"][seat].count(re_card(d)) == 2 else "ok"


def bot_say(d: dict, seat: int) -> int | None:
    """Re/Kontra nur mit richtig starkem Blatt, Bock sagt der Computer nie."""
    hand, order = d["hands"][seat], TRUMPS[d["trump"]]
    if 1 not in say_options(d, seat) or d["trump"] != "normal" or len(hand) < d["size"]:
        return None
    strong = sum(c == "HT" or c[1] == "Q" for c in hand)
    return 1 if strong * 2 >= len(hand) and sum(c in order for c in hand) * 4 >= len(hand) * 3 else None


def bot_card(d: dict, seat: int) -> str:
    """Einfache Heuristik mit dem Wissen, das ein Mensch auf diesem Platz auch hätte."""
    trump, order, hand, trick = d["trump"], TRUMPS[d["trump"]], d["hands"][seat], current_trick(d)
    cards = legal(hand, trick, trump)
    if len(set(cards)) == 1:
        return cards[0]
    side = known(d, seat)
    power = lambda c: order.index(c) if c in order else 50 + RANKS.index(c[1])  # noqa: E731  klein = stark
    cheap = lambda c: (EYES[c[1]] + (8 if c == "DA" and trump == "normal" else 0), -power(c))  # noqa: E731  wegwerfen
    if not trick:
        led = {category(t[0][1], trump) for t in tricks(d)}
        aces = [c for c in cards if c[1] == "A" and c not in order and c[0] not in led]
        if aces:
            return min(aces, key=lambda c: sum(x[0] == c[0] and x not in order for x in hand))
        gone = [c for _, c in d["plays"]] + hand
        high = [c for c in cards if c in order and all(gone.count(b) >= 2 for b in order[:order.index(c)])]
        if high and side[seat] == "re":
            return high[0]
        small = [c for c in cards if EYES[c[1]] < 10] or cards
        return min(small, key=lambda c: (c not in order, cheap(c)))
    w = trick_winner(trick, trump, d["second_ten"])
    best = best_card(trick, w)
    last, value = len(trick) == seats(d) - 1, eyes(c for _, c in trick)
    friend = side[w] is not None and side[w] == side[seat]
    if friend and (last or best[1] == "A" and best not in order or best in order[:3]):
        fat = [c for c in cards if c not in order[:9]] or cards  # Volle zum Partner, hohe Trümpfe behalten
        return max(fat, key=lambda c: (EYES[c[1]], power(c)))
    winning = [c for c in cards if beats(c, best, trump, d["second_ten"])]
    if winning and not friend:
        if last:
            return max(winning, key=lambda c: (EYES[c[1]] >= 10, power(c)))  # Fuchs/Zehn heimbringen, sonst knapp stechen
        if value >= 10 or category(trick[0][1], trump) != "T":
            safe = [c for c in winning if c not in ("DA", "DT") or trump != "normal"] or winning
            strong = sorted(safe, key=power)
            return strong[0] if value >= 14 and len(trick) == 1 else strong[-1]
    return min(cards, key=cheap)


def run_bots(d: dict, bots: set[int]) -> None:
    """Computer entscheiden und spielen, bis ein Mensch dran ist (oder das Blatt zu Ende)."""
    if d["phase"] == "bid":
        for s in bots:
            if d["phase"] == "bid" and d["bids"][s] is None:
                bid(d, s, bot_bid(d, s))
    while (s := turn(d)) in bots:
        level = bot_say(d, s)
        if level:
            say(d, s, level)
        play(d, s, bot_card(d, s))
