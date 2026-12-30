"""X01-Spiellogik (301/501/701, Double-Out) als reine Funktionen.

Gespeichert werden nur die Aufnahmen (Visits). Der Spielstand - Rest, Legs, wer dran ist, Sieger -
wird daraus jedes Mal nachgespielt. So kann "Rückgängig" einfach die letzte Aufnahme löschen.
"""

from dataclasses import dataclass, field

from .checkouts import is_finishable, min_darts

# Mit drei Darts nicht erreichbare Punktzahlen
IMPOSSIBLE_SCORES = frozenset({163, 166, 169, 172, 173, 175, 176, 178, 179})
START_SCORES = (301, 501, 701)


class DartsError(ValueError):
    """Ungültige Eingabe - die Meldung ist für den Spieler gedacht."""


@dataclass(frozen=True)
class Visit:
    player: int  # Index in der Spielerreihenfolge
    score: int  # gezählte Punkte (0 bei Bust)
    darts: int  # geworfene Darts (3, beim Checkout 1-3)
    bust: bool = False
    checkout: bool = False


MAX_SETS = 7  # WM-Finale: first to 7 sets
MAX_LEGS_TOTAL = 12  # feste Leg-Anzahl (Liga): höchstens so viele Legs pro Spiel


@dataclass(frozen=True)
class MatchFormat:
    """Wann ein X01-Spiel zu Ende ist (Legs je Seite).

    - first to N (Standard)
    - feste Leg-Anzahl: alle legs_total Legs werden gespielt, Gleichstand = Unentschieden
    - first to N mit draw_at: bei draw_at:draw_at Unentschieden (z. B. first to 6, 5:5 = Unentschieden)
    - first to N mit win_by 2: zwei Legs Vorsprung nötig; optional entscheidet ab
      sudden_death:sudden_death das nächste Leg (Sudden Death)
    - Sets: first to sets_to_win Sets, ein Set gewinnt, wer darin zuerst legs_to_win Legs hat
    """

    legs_to_win: int = 1
    legs_total: int = 0
    draw_at: int = 0
    win_by: int = 1
    sudden_death: int = 0
    sets_to_win: int = 0  # 0 = ohne Sets

    @classmethod
    def from_options(cls, legs_to_win: int, options: dict | None) -> "MatchFormat":
        o = options or {}
        return cls(legs_to_win, int(o.get("legs_total", 0) or 0), int(o.get("draw_at", 0) or 0),
                   int(o.get("win_by", 1) or 1), int(o.get("sudden_death", 0) or 0), int(o.get("sets", 0) or 0))

    def as_options(self) -> dict:
        """Nur was vom Standard abweicht (für DartsGame.options)."""
        return {k: v for k, v in (("legs_total", self.legs_total), ("draw_at", self.draw_at),
                                  ("win_by", self.win_by if self.win_by != 1 else 0),
                                  ("sudden_death", self.sudden_death), ("sets", self.sets_to_win)) if v}

    @property
    def special(self) -> bool:
        return bool(self.legs_total or self.draw_at or self.win_by > 1)

    @property
    def draws_possible(self) -> bool:
        return bool(self.draw_at) or (bool(self.legs_total) and self.legs_total % 2 == 0)

    def check(self, n_sides: int) -> None:
        if not 1 <= self.legs_to_win <= 11:
            raise DartsError("Legs to win must be between 1 and 11.")
        if not 0 <= self.sets_to_win <= MAX_SETS:
            raise DartsError(f"Sets to win must be between 1 and {MAX_SETS}.")
        if self.sets_to_win and self.special:
            raise DartsError("Sets only work with “first to” legs.")
        if self.legs_total and not 1 <= self.legs_total <= MAX_LEGS_TOTAL:
            raise DartsError(f"A game has 1 to {MAX_LEGS_TOTAL} legs.")
        if self.win_by not in (1, 2):
            raise DartsError("Win by one or two clear legs.")
        if (self.draw_at or self.win_by > 1) and (self.legs_total or n_sides != 2):
            raise DartsError("Draws and two clear legs work for two sides with “first to”.")
        if self.draw_at and (self.win_by > 1 or self.draw_at != self.legs_to_win - 1):
            raise DartsError("A draw is only possible one leg before the end (e.g. 5:5 when first to 6).")
        if self.sudden_death and (self.win_by == 1 or not self.legs_to_win <= self.sudden_death <= self.legs_to_win + 10):
            raise DartsError("A sudden-death leg needs “two clear legs” and comes at the earliest at the target score.")

    def outcome(self, legs: list[int]) -> tuple[str, int | None] | None:
        """("win", Seite) / ("draw", None) / None (läuft weiter) für einen Leg-Stand."""
        if self.legs_total:
            if sum(legs) < self.legs_total:
                return None
            best = max(legs)
            leaders = [i for i, n in enumerate(legs) if n == best]
            return ("win", leaders[0]) if len(leaders) == 1 else ("draw", None)
        for side, n in enumerate(legs):
            others = max((x for i, x in enumerate(legs) if i != side), default=0)
            if n >= self.legs_to_win and (n - others >= self.win_by
                                          or (self.sudden_death and others >= self.sudden_death and n > others)):
                return ("win", side)
        if self.draw_at and len(legs) == 2 and legs[0] == legs[1] == self.draw_at:
            return ("draw", None)
        return None

    def valid_final(self, a: int, b: int) -> bool:
        """Ist a:b ein mögliches Endergebnis (Spiel ist zu Ende, der Stand davor war es noch nicht)?"""
        if a < 0 or b < 0 or self.outcome([a, b]) is None:
            return False
        return any(prev[0] >= 0 and prev[1] >= 0 and self.outcome(prev) is None for prev in ([a - 1, b], [a, b - 1]))

    def max_legs(self) -> int:
        """Höchster Stand einer Seite - Legs bzw. Sets (für Eingabefelder)."""
        if self.sets_to_win:
            return self.sets_to_win
        if self.legs_total:
            return self.legs_total
        if self.win_by > 1:
            return (self.sudden_death + 1) if self.sudden_death else self.legs_to_win + 10
        return self.legs_to_win

    def describe(self) -> str:
        if self.legs_total:
            return f"{self.legs_total} legs" + (" (draws possible)" if self.draws_possible else "")
        n = self.legs_to_win
        if self.sets_to_win:
            return (f"first to {self.sets_to_win} set{'s' if self.sets_to_win != 1 else ''}"
                    f" · {n} leg{'s' if n != 1 else ''} per set")
        text = f"first to {n} leg{'s' if n != 1 else ''}"
        if self.draw_at:
            text += f" · {self.draw_at}:{self.draw_at} is a draw"
        if self.win_by > 1:
            text += " · two clear legs"
            if self.sudden_death:
                text += f" (sudden death at {self.sudden_death}:{self.sudden_death})"
        return text


def set_marks(leg_winners: list[int], n_sides: int, legs_per_set: int) -> tuple[list[int], list[tuple[int, int, bool]]]:
    """Ordnet gespielte Legs den Sets zu: (gewonnene Sets je Seite, je Leg (Set-Nr., Leg-Nr. im Set, Set damit gewonnen))."""
    sets, legs, marks = [0] * n_sides, [0] * n_sides, []
    for side in leg_winners:
        legs[side] += 1
        won = legs[side] >= legs_per_set
        marks.append((sum(sets) + 1, sum(legs), won))
        if won:
            sets[side] += 1
            legs = [0] * n_sides
    return sets, marks


@dataclass
class GameState:
    """Positionen = Wurfreihenfolge. Einzel: jede Position ist eine Seite. Doppel (team_size 2): die
    Positionen wechseln die Teams ab (A1, B1, A2, B2) - Seite = Position % Anzahl Seiten.
    remaining, legs_won, sets_won und winner beziehen sich auf Seiten. Mit Sets zählt legs_won nur das laufende Set."""

    start: int
    legs_to_win: int
    n_players: int
    team_size: int = 1
    leg_no: int = 1
    remaining: list[int] = field(default_factory=list)
    legs_won: list[int] = field(default_factory=list)
    sets_won: list[int] = field(default_factory=list)
    turn: int = 0  # Position, die gerade wirft
    winner: int | None = None  # Seite
    fmt: MatchFormat = field(default_factory=MatchFormat)  # wann das Spiel zu Ende ist
    draw: bool = False
    leg_visits: list[Visit] = field(default_factory=list)  # Aufnahmen im laufenden Leg

    @property
    def n_sides(self) -> int:
        return self.n_players // self.team_size

    def side(self, position: int) -> int:
        return position % self.n_sides

    @property
    def legs_total(self) -> int:
        return self.fmt.legs_total

    @property
    def finished(self) -> bool:
        return self.winner is not None or self.draw

    @property
    def last_leg(self) -> bool:
        """Beendet ein Leg-Gewinn des Spielers, der dran ist, das Spiel (für "Game shot and the match")?"""
        side = self.side(self.turn)
        if self.fmt.sets_to_win:
            return self.last_leg_of_set and self.sets_won[side] + 1 >= self.fmt.sets_to_win
        legs = list(self.legs_won)
        legs[side] += 1
        return self.fmt.outcome(legs) is not None

    @property
    def last_leg_of_set(self) -> bool:
        """Gewinnt der Spieler, der dran ist, mit diesem Leg das Set?"""
        return bool(self.fmt.sets_to_win) and self.legs_won[self.side(self.turn)] + 1 >= self.fmt.legs_to_win

    @property
    def set_no(self) -> int:
        return sum(self.sets_won) + 1

    @property
    def leg_in_set(self) -> int:
        """Nummer des laufenden Legs - mit Sets innerhalb des Sets, sonst wie leg_no."""
        return sum(self.legs_won) + 1 if self.fmt.sets_to_win else self.leg_no

    @property
    def score(self) -> list[int]:
        """Der Stand, der das Spiel entscheidet: Sets, falls mit Sets gespielt wird, sonst Legs."""
        return self.sets_won if self.fmt.sets_to_win else self.legs_won

    @property
    def leg_starter(self) -> int:
        """Der Anwurf wandert jedes Leg eine Position weiter (im Doppel: A1, B1, A2, B2 ...).
        Mit Sets: auch jedes Set beginnt der Nächste, egal wie viele Legs das letzte Set hatte."""
        if self.fmt.sets_to_win:
            return (self.set_no - 1 + self.leg_in_set - 1) % self.n_players
        return (self.leg_no - 1) % self.n_players


def new_state(start: int, legs_to_win: int, n_players: int, team_size: int = 1, legs_total: int = 0,
              fmt: MatchFormat | None = None) -> GameState:
    if start not in START_SCORES:
        raise DartsError("Start score must be 301, 501 or 701.")
    if team_size not in (1, 2):
        raise DartsError("Teams have 1 or 2 players.")
    if team_size == 2 and n_players != 4:
        raise DartsError("Doubles need exactly 4 players (2 per team).")
    if not 1 <= n_players <= 4:
        raise DartsError("A game needs 1 to 4 players.")
    fmt = fmt or MatchFormat(legs_to_win, legs_total)
    sides = n_players // team_size
    fmt.check(sides)
    return GameState(start=start, legs_to_win=fmt.legs_to_win, n_players=n_players, team_size=team_size,
                     remaining=[start] * sides, legs_won=[0] * sides, sets_won=[0] * sides, fmt=fmt)


def advance(state: GameState, visit: Visit) -> None:
    """Wendet eine (gültige) Aufnahme auf den Stand an."""
    side = state.side(visit.player)
    state.remaining[side] -= visit.score
    state.leg_visits.append(visit)
    if visit.checkout:
        state.legs_won[side] += 1
        if state.fmt.sets_to_win:
            result = None
            if state.legs_won[side] >= state.fmt.legs_to_win:
                state.sets_won[side] += 1
                if state.sets_won[side] >= state.fmt.sets_to_win:
                    result = ("win", side)
                else:
                    state.legs_won = [0] * state.n_sides
        else:
            result = state.fmt.outcome(state.legs_won)
        if result is not None:
            kind, who = result
            if kind == "win":
                state.winner = who
            else:
                state.draw = True
            return
        state.leg_no += 1
        state.remaining = [state.start] * state.n_sides
        state.leg_visits = []
        state.turn = state.leg_starter
    else:
        state.turn = (state.turn + 1) % state.n_players


def make_visit(state: GameState, score: int, darts: int | None = None) -> Visit:
    """Prüft eine Eingabe für den Spieler, der dran ist, und gibt die zu speichernde Aufnahme zurück.

    - Mehr als der Rest, Rest 1 oder ein nicht ausmachbarer Rest -> Bust (zählt 0, 3 Darts).
    - Genau der Rest -> Checkout; dafür muss angegeben werden, mit wie vielen Darts (1-3).
    """
    if state.finished:
        raise DartsError("This game is already finished.")
    if not isinstance(score, int) or not 0 <= score <= 180 or score in IMPOSSIBLE_SCORES:
        raise DartsError(f"{score} is not possible with three darts.")
    player = state.turn
    rest = state.remaining[state.side(player)]
    if score == rest and is_finishable(rest):
        needed = min_darts(rest)
        if darts is None:
            raise DartsError("How many darts did the checkout take?")
        if not needed <= darts <= 3:
            raise DartsError(f"{rest} needs at least {needed} dart{'s' if needed > 1 else ''}.")
        return Visit(player=player, score=score, darts=darts, checkout=True)
    if score >= rest - 1:  # überworfen, auf 1 gelandet oder Rest nicht per Doppel ausmachbar
        return Visit(player=player, score=0, darts=3, bust=True)
    return Visit(player=player, score=score, darts=3)


def replay(start: int, legs_to_win: int, n_players: int, visits: list[Visit], team_size: int = 1,
           legs_total: int = 0, fmt: MatchFormat | None = None) -> GameState:
    """Spielt gespeicherte Aufnahmen nach. Wirft DartsError, wenn sie nicht zusammenpassen."""
    state = new_state(start, legs_to_win, n_players, team_size, legs_total, fmt)
    for v in visits:
        if state.finished:
            raise DartsError("Visit after the end of the game.")
        if v.player != state.turn:
            raise DartsError("Visits are out of order.")
        advance(state, v)
    return state


def play(state: GameState, score: int, darts: int | None = None) -> Visit:
    """make_visit + anwenden (für Tests und Vorschau)."""
    visit = make_visit(state, score, darts)
    advance(state, visit)
    return visit
