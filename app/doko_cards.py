"""Doppelkopf mit Karten: geben, ansagen, Stiche, abrechnen, Computer-Spieler. Reine Spiellogik ohne Datenbank.

Karte = Farbe + Wert: C Kreuz, S Pik, H Herz, D Karo; A T K Q J 9 (T = 10). Jede Karte gibt es zweimal.
Ein Blatt ("deal") ist ein JSON-taugliches dict und wird nur über die Funktionen hier verändert. Es enthält alle
Hände - nach außen geht nur view().

Regeln (nach DDV): ohne Neunen (40 Karten, Option: mit); Vorbehalte Solo vor Hochzeit; wer beide Kreuz-Damen hat und nichts sagt,
spielt ein stilles Solo; Hochzeit: der erste fremde Stich unter den ersten drei findet den Partner, sonst Solo;
von zwei gleichen Karten gewinnt die erste (Option: die zweite Herz-10 sticht die erste).
Vereinfacht: Hat eine Partei eine Absage gemacht (keine 90 ...), kann die andere keine eigene mehr machen.
"""

import random

SUITS, RANKS = "CSHD", "ATKQJ9"
EYES = {"A": 11, "T": 10, "K": 4, "Q": 3, "J": 2, "9": 0}
_Q, _J = [s + "Q" for s in SUITS], [s + "J" for s in SUITS]
TRUMPS = {
    "normal": ["HT", *_Q, *_J, "DA", "DT", "DK", "D9"],
    "hearts": ["HT", *_Q, *_J, "HA", "HK", "H9"],
    "spades": ["HT", *_Q, *_J, "SA", "ST", "SK", "S9"],
    "clubs": ["HT", *_Q, *_J, "CA", "CT", "CK", "C9"],
    "queens": _Q, "jacks": _J, "aces": [],
}
TRUMPS["diamonds"] = TRUMPS["normal"]
SOLOS = {"queens": "Queens solo", "jacks": "Jacks solo", "aces": "Aces solo (no trumps)", "clubs": "♣ Clubs solo",
         "spades": "♠ Spades solo", "hearts": "♥ Hearts solo", "diamonds": "♦ Diamonds solo"}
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


def new_deal(dealer: int, nines: bool = False, second_ten: bool = False, rng=None) -> dict:
    cards = deck(nines)
    (rng or random.SystemRandom()).shuffle(cards)
    n = len(cards) // 4
    return {"dealer": dealer, "size": n, "second_ten": second_ten, "hands": [cards[i * n:(i + 1) * n] for i in range(4)],
            "phase": "bid", "bids": [None] * 4, "kind": "normal", "trump": "normal", "re": [], "clear": None,
            "plays": [], "winners": [], "say": {"re": 0, "kontra": 0}, "says": []}


def tricks(d: dict) -> list[list]:
    return [d["plays"][i:i + 4] for i in range(0, len(d["plays"]), 4)]


def current_trick(d: dict) -> list:
    n = len(d["plays"]) % 4
    return d["plays"][-n:] if n else []


def turn(d: dict) -> int | None:
    """Wer muss spielen? (Bei den Vorbehalten sind alle gleichzeitig dran: None.)"""
    if d["phase"] != "play":
        return None
    t = current_trick(d)
    if t:
        return (t[-1][0] + 1) % 4
    return d["winners"][-1] if d["winners"] else (d["dealer"] + 1) % 4


def bid_options(d: dict, seat: int) -> list[str]:
    return ["ok"] + (["wedding"] if d["hands"][seat].count("CQ") == 2 else []) + [f"solo:{k}" for k in SOLOS]


def bid(d: dict, seat: int, what: str) -> None:
    if d["phase"] != "bid" or d["bids"][seat] is not None:
        raise CardError("You have already decided.")
    if what not in bid_options(d, seat):
        raise CardError("That's not possible with your cards.")
    d["bids"][seat] = what
    if None in d["bids"]:
        return
    order = [(d["dealer"] + i) % 4 for i in range(1, 5)]
    solo = next((s for s in order if d["bids"][s].startswith("solo:")), None)
    wedding = next((s for s in order if d["bids"][s] == "wedding"), None)
    queens = [s for s in range(4) if "CQ" in d["hands"][s]]
    if solo is not None:
        d.update(kind="solo", trump=d["bids"][solo][5:], re=[solo])
    elif wedding is not None:
        d.update(kind="wedding", re=[wedding])
    else:
        d.update(kind="silent" if len(queens) == 1 else "normal", re=queens)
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
    if len(d["plays"]) % 4:
        return
    w = trick_winner(d["plays"][-4:], d["trump"], d["second_ten"])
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


def say_options(d: dict, seat: int) -> list[int]:
    """Erlaubte An-/Absagen: 1 Re/Kontra, 2 keine 90, 3 keine 60, 4 keine 30, 5 schwarz."""
    if d["phase"] != "play" or (d["kind"] == "wedding" and d["clear"] is None):
        return []
    mine, other = d["say"][party(d, seat)], d["say"][PARTIES[party(d, seat) == "re"]]
    cards = len(d["hands"][seat]) + (d["clear"] or 0)
    out = []
    for level in range(mine + 1, 6):
        grace = 1 if level == 1 and other else 0  # auf eine Ansage darf man eine Karte später antworten
        if cards < d["size"] - level - grace or (level > 1 and other > 1):
            break
        out.append(level)
    return out


def say(d: dict, seat: int, level: int) -> None:
    if level not in say_options(d, seat):
        raise CardError("It's too late for that announcement.")
    d["say"][party(d, seat)] = level
    d["says"].append([seat, party(d, seat), level])


def known(d: dict, seat: int | None = None) -> list[str | None]:
    """Welche Partei jedes Spielers ist bekannt - öffentlich bzw. aus Sicht von seat?"""
    if d["phase"] == "bid":
        return [None] * 4
    if d["phase"] == "done" or d["kind"] == "solo" or (d["kind"] == "wedding" and d["clear"]):
        return [party(d, s) for s in range(4)]
    if d["kind"] == "wedding":
        return ["re" if s in d["re"] else None for s in range(4)]
    out: list[str | None] = [None] * 4
    queens = [s for s, c in d["plays"] if c == "CQ"]
    for s in queens:
        out[s] = "re"
    for s, p, _ in d["says"]:
        out[s] = p
    if seat is not None:
        out[seat] = party(d, seat)
    if out.count("re") == 2 or len(queens) == 2 or (seat is not None and d["re"] == [seat]):
        out = [p or "kontra" for p in out]
    return out


def result(d: dict) -> dict:
    """Abrechnung in der Form von DokoRound.data (siehe doko.breakdown)."""
    won: dict[str, list] = {"re": [], "kontra": []}
    fox, doko, charlie = [0, 0], [0, 0], [0, 0]
    all_tricks = tricks(d)
    for i, (t, w) in enumerate(zip(all_tricks, d["winners"], strict=True)):
        p = party(d, w)
        side = PARTIES.index(p)
        won[p].append(t)
        doko[side] += eyes(c for _, c in t) >= 40
        fox[side] += sum(c == "DA" and party(d, s) != p for s, c in t)
        if i == len(all_tricks) - 1:
            best = next(c for s, c in t if s == w)
            charlie[side] += best == "CJ"
    e = {p: sum(eyes(c for _, c in t) for t in won[p]) for p in PARTIES}
    sr, sk = d["say"]["re"], d["say"]["kontra"]

    def kept(p: str, level: int) -> bool:  # Absage eingehalten?
        other = PARTIES[p == "re"]
        return not won[other] if level == 5 else e[other] < 90 - 30 * (level - 2)

    if sr > 1:
        winner = "re" if kept("re", sr) else "kontra"
    elif sk > 1:
        winner = "kontra" if kept("kontra", sk) else "re"
    else:
        winner = "re" if e["re"] >= (120 if sk and not sr else 121) else "kontra"
    loser = PARTIES[winner == "re"]
    level = 4 if not won[loser] else sum(e[loser] < limit for limit in (90, 60, 30))
    missed = sum(e[winner] >= limit for limit in (120, 90, 60, 30)[:max(d["say"][loser] - 1, 0)])
    if len(d["re"]) == 1:
        fox, doko, charlie = [0, 0], [0, 0], [0, 0]
    return {"play": [0, 1, 2, 3], "re": list(d["re"]), "winner": winner, "level": level, "say_re": sr, "say_kontra": sk,
            "fox": fox, "doko": doko, "charlie": charlie, "factor": 1, "repeat": False, "manual": None, "missed": missed,
            "eyes": [e["re"], e["kontra"]], "kind": d["kind"], "trump": d["trump"]}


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
        "solo": SOLOS[d["trump"]] if d["kind"] == "solo" and not bidding else None,
        "searching": d["kind"] == "wedding" and not bidding and d["clear"] is None,
        "decided": [b is not None for b in d["bids"]], "bids": bid_options(d, seat) if bidding and seat is not None and d["bids"][seat] is None else [],
        "hand": hand, "legal": sorted(set(legal(d["hands"][seat], current_trick(d), d["trump"]))) if mine else [],
        "left": [len(h) for h in d["hands"]], "plays": d["plays"], "winners": d["winners"], "says": d["says"],
        "party": party(d, seat) if seat is not None and not bidding and not (d["kind"] == "wedding" and d["clear"] is None and seat not in d["re"]) else None,
        "known": known(d), "can_say": say_options(d, seat) if seat is not None else [],
    }


# ---------------------------------------------------------------- Computer-Spieler


def bot_bid(d: dict, seat: int) -> str:
    return "wedding" if d["hands"][seat].count("CQ") == 2 else "ok"


def bot_say(d: dict, seat: int) -> int | None:
    """Re/Kontra nur mit richtig starkem Blatt, Absagen macht der Computer nicht."""
    hand, order = d["hands"][seat], TRUMPS[d["trump"]]
    if 1 not in say_options(d, seat) or d["trump"] != "normal" or len(hand) < d["size"]:
        return None
    strong = sum(c == "HT" or c[1] == "Q" for c in hand)
    return 1 if strong >= 5 and sum(c in order for c in hand) >= 8 else None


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
    best = next(c for s, c in trick if s == w)
    last, value = len(trick) == 3, eyes(c for _, c in trick)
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
