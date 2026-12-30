"""Darts-Bereich: Spiele anlegen, live zählen, Verlauf und Stats. Nur für eingeloggte Mitglieder."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models
from .. import tournaments as tour
from ..auth import require_admin, require_user
from .. import competitors, confirmations, feed
from ..charts import line_chart
from ..competitors import CompetitorError
from ..darts import service
from ..darts.checkouts import checkout_route, is_finishable, min_darts
from ..darts.throws import max_double_darts
from ..darts.engine import MAX_LEGS_TOTAL, MAX_SETS, START_SCORES, DartsError, MatchFormat, set_marks
from ..darts.bot import LEVELS as BOT_LEVELS
from ..darts.modes import MODES, TRAINING, dart_label, new_mode_state
from ..darts.achievements import ACHIEVEMENTS, compute_achievements
from ..darts.rating import START, compute_elo, form_curve
from ..darts.stats import compare_rows, compute_stats, head_to_head, mode_records, player_profile, training_records, bot_records, game_stats
from ..db import get_db
from .common import flash, local_dt, redirect, render
from .tournament_pages import Sport, add_tournament_routes, read_boards, read_format, read_league, read_points

router = APIRouter(prefix="/darts")


def _game(db: Session, game_id: int) -> models.DartsGame:
    game = db.get(models.DartsGame, game_id)
    if game is None:
        raise HTTPException(404)
    return game


def _games_query(status: str | None = None, competitor_id: int | None = None):
    q = select(models.DartsGame).where(models.DartsGame.status != "abandoned")
    if status:
        q = q.where(models.DartsGame.status == status)
    if competitor_id is not None:
        q = q.where(models.DartsGame.id.in_(
            select(models.DartsGamePlayer.game_id).where(models.DartsGamePlayer.competitor_id == competitor_id)))
    return q


def _recent_games(db: Session, limit: int, status: str | None = None, competitor_id: int | None = None,
                  offset: int = 0):
    q = _games_query(status, competitor_id)
    return db.scalars(q.order_by(models.DartsGame.created_at.desc(), models.DartsGame.id.desc())
                      .offset(offset).limit(limit)).all()


def _count_games(db: Session, status: str | None = None, competitor_id: int | None = None) -> int:
    return db.scalar(select(func.count()).select_from(_games_query(status, competitor_id).subquery()))


def _game_summaries(games: list[models.DartsGame]) -> list[dict]:
    """Für Listen: pro Seite (Spieler bzw. Team) Name, Bilder, gewonnene Legs (bzw. Sets) und ob gewonnen."""
    out = []
    for g in games:
        legs = g.score_by_side()
        sides = [{"name": g.side_name(s), "comps": [p.competitor for p in g.side_players(s)], "legs": legs[s],
                  "win": g.status == "finished" and g.winning_side == s} for s in range(g.n_sides)]
        out.append({"game": g, "sides": sides})
    return out


# ---------------------------------------------------------------- Übersicht


@router.get("")
def darts_home(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    me = competitors.competitor_for_user(db, user)
    stats = compute_stats(db, [me.id])
    elo = compute_elo(db)
    return render(request, "darts/home.html", user=user, me=me, my_stats=stats.get(me.id),
                  my_elo=elo.rating(me.id) if me.id in elo.ratings else None, news=feed.news(db, "darts", 6, results=False),
                  live=_game_summaries(_recent_games(db, HOME_LIVE, "live")), live_total=_count_games(db, "live"),
                  running=tour.running(db, "darts"),
                  recent=_game_summaries(_recent_games(db, 8, "finished")))


HOME_LIVE = 4  # so viele laufende Spiele auf der Darts-Startseite, der Rest unter "Games"
PAGE = 25


@router.get("/games")
def darts_games(request: Request, show: str = "all", player: str | None = None, page: int = 1,
                db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    """Alle Spiele - filterbar (laufend / beendet, nur meine oder die eines Spielers), seitenweise."""
    status = {"live": "live", "finished": "finished"}.get(show)
    show = status or "all"
    who = _pick(db, player)
    me = competitors.competitor_for_user(db, user)
    if player == "me":
        who = me
    page = max(1, page)
    cid = who.id if who else None
    total = _count_games(db, status, cid)
    games = _recent_games(db, PAGE, status, cid, offset=(page - 1) * PAGE)
    return render(request, "darts/games.html", user=user, games=_game_summaries(games), show=show, who=who, me=me,
                  page=page, pages=max(1, -(-total // PAGE)), total=total)


# ---------------------------------------------------------------- Neues Spiel

PARTY_MODES = {k: m for k, m in MODES.items() if k not in TRAINING}  # Training gibt es nicht als Turnier


def _bot_ctx(db: Session) -> dict:
    """Für das Formular: feste Bots, gespeicherte eigene Bots und Spieler mit X01-Stats (als Vorlage)."""
    people = competitors.all_competitors(db)
    stats = compute_stats(db, [c.id for c in people])
    return {"bots": BOT_LEVELS, "saved_bots": competitors.saved_bots(db),
            "bot_people": [(c, stats[c.id]) for c in people if c.id in stats and stats[c.id].average]}


BOT_FORM = {"bot_avg": 60, "bot_dbl": 25, "bot_like": "", "bot_basis": "all"}


@router.get("/new")
def new_game_form(request: Request, mode: str = "x01", bot: str = "", bot_id: int = 0, like: int = 0,
                  basis: str = "all", db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    me = competitors.competitor_for_user(db, user)
    pick = (f"bot:{bot}" if bot in (*BOT_LEVELS, "custom", "player") else
            str(bot_id) if bot_id and (b := db.get(models.Competitor, bot_id)) is not None and b.is_bot else None)
    players = [me.id] + ([pick] if pick else [])
    return render(request, "darts/new.html", user=user, competitors=competitors.all_competitors(db),
                  starts=START_SCORES, modes=MODES, **_bot_ctx(db),
                  form={"start": 501, "legs": 3 if not players[1:] else 1, "players": players, "team_size": 1, "sets": 0,
                        "mode": mode if mode in MODES else "x01", "lives": 3, "rounds": 7, "attempts": 10,
                        "scoring": "shared",
                        **BOT_FORM, "bot_like": str(like or me.id), "bot_basis": "last10" if basis == "last10" else "all"})


def _make_bot(db: Session, kind: str, form) -> models.Competitor:
    """bot:custom (Average/Doppelquote) oder bot:player (wie ein Spieler, alle / letzte 10 Spiele)."""
    if kind == "custom":
        return competitors.custom_bot(db, form.get("bot_avg"), form.get("bot_dbl"))
    raw = str(form.get("bot_like", ""))
    like = db.get(models.Competitor, int(raw)) if raw.isdigit() else None
    if like is None or like.is_bot:
        raise DartsError("Choose the player the bot should play like.")
    basis = "last10" if form.get("bot_basis") == "last10" else "all"
    prof = player_profile(db, like.id, last=10 if basis == "last10" else None)
    if prof is None:
        raise DartsError(f"{like.display_name} has no finished X01 games yet – the bot needs some stats to copy.")
    return competitors.custom_bot(db, prof["average"], max(3, min(65, prof["double"])), like=like, basis=basis)


@router.post("/new")
async def new_game(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    form = await request.form()
    try:
        start = int(form.get("start", 501))
        legs = int(form.get("legs", 1))
        sets = int(form.get("sets", 0) or 0)
        team_size = 2 if str(form.get("team_size", "1")) == "2" else 1
        lives, rounds = int(form.get("lives", 3) or 3), int(form.get("rounds", 7) or 7)
        attempts = int(form.get("attempts", 10) or 10)
    except ValueError:
        start, legs, sets, team_size, lives, rounds, attempts = 0, 0, 0, 1, 3, 7, 10
    mode = str(form.get("mode", "x01"))
    mode = mode if mode in MODES else "x01"
    ids, errors, picked = [], [], []
    for i in range(4):
        raw = str(form.get(f"p{i}", "")).strip()
        if raw:
            picked.append(raw)
        guest = str(form.get(f"g{i}", "")).strip()
        try:
            if raw == "guest" and guest:
                ids.append(competitors.create_guest(db, guest).id)
            elif raw in ("bot:custom", "bot:player"):
                ids.append(_make_bot(db, raw[4:], form).id)
            elif raw.startswith("bot:"):
                ids.append(competitors.bot(db, raw[4:]).id)
            elif raw.isdigit():
                ids.append(int(raw))
        except (DartsError, CompetitorError) as e:
            errors.append(str(e))
    try:
        if errors:
            raise DartsError(errors[0])
        if mode != "x01" and any(c.is_bot for c in db.scalars(select(models.Competitor)
                                                              .where(models.Competitor.id.in_(ids)))):
            raise DartsError("Bots only play X01 for now.")
        scoring = "own" if form.get("scoring") == "own" else None
        if mode == "x01":
            game = service.create_game(db, start, legs, ids, user, team_size=team_size, scoring=scoring,
                                       fmt=MatchFormat(legs, sets_to_win=sets))
        else:
            opts = ({"lives": lives} if mode == "killer" else {"rounds": rounds} if mode == "shanghai"
                    else {"attempts": attempts} if mode == "checkout121" else {})
            game = service.create_mode_game(db, mode, ids, user, opts, scoring=scoring)
    except DartsError as e:
        db.rollback()
        return render(request, "darts/new.html", status_code=400, user=user, error=str(e),
                      competitors=competitors.all_competitors(db), starts=START_SCORES, modes=MODES, **_bot_ctx(db),
                      form={"start": start or 501, "legs": legs or 1, "players": picked, "team_size": team_size, "sets": sets,
                            "mode": mode, "lives": lives, "rounds": rounds, "attempts": attempts,
                            "scoring": str(form.get("scoring", "shared")),
                            **{k: str(form.get(k, v)) for k, v in BOT_FORM.items()}})
    return redirect(f"/darts/games/{game.id}")


# ---------------------------------------------------------------- Spiel


def _leg_rounds(visits) -> list[dict]:
    """Aufnahmen eines Legs als Runden: [{position: {"v": Aufnahme, "left": Rest danach}}, ...]."""
    rounds: list[dict] = []
    per_player: dict[int, int] = {}
    for v in visits:
        i = per_player.get(v.position, 0)
        per_player[v.position] = i + 1
        if i == len(rounds):
            rounds.append({})
        rounds[i][v.position] = {"v": v, "left": v.remaining_before - v.score}
    return rounds


def _set_marks(game: models.DartsGame) -> dict[int, tuple[int, int, bool]]:
    """Nur mit Sets: fortlaufende Leg-Nummer -> (Set, Leg im Set, Set damit gewonnen)."""
    fmt = game.match_format
    if not fmt.sets_to_win:
        return {}
    wins = [v for v in game.visits if v.checkout]
    return dict(zip((v.leg_no for v in wins), set_marks([game.side_of(v.position) for v in wins], game.n_sides, fmt.legs_to_win)[1]))


def _legs(game: models.DartsGame) -> list[dict]:
    """Alle Legs eines Spiels: Nummer, Runden, wer es gewonnen hat, mit wie vielen Darts und welchem Finish."""
    out = []
    marks = _set_marks(game)
    for no in sorted({v.leg_no for v in game.visits}):
        vs = [v for v in game.visits if v.leg_no == no]
        co = next((v for v in vs if v.checkout), None)
        winner = darts = None
        if co:
            side = game.side_of(co.position)
            winner = game.side_name(side)
            darts = sum(v.darts for v in vs if game.side_of(v.position) == side)
        set_no, leg_no, _ = marks.get(no, (None, no, False))
        out.append({"no": leg_no, "set": set_no, "rounds": _leg_rounds(vs), "winner": winner, "darts": darts,
                    "checkout": co.score if co else None})
    return out


@router.get("/games/{game_id}")
def game_page(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    game = _game(db, game_id)
    if game.mode != "x01":
        return _mode_page(request, db, user, game)
    state = service.game_state(game)
    # Eine Karte pro Seite (Einzel: pro Spieler, Doppel: pro Team)
    cards = []
    for side in range(state.n_sides):
        members = game.side_players(side)
        positions = {p.position for p in members}
        leg = [v for v in game.visits if v.position in positions and v.leg_no == state.leg_no]
        all_ = [v for v in game.visits if v.position in positions]
        avg = lambda vs: 3 * sum(v.score for v in vs) / sum(v.darts for v in vs) if vs else None  # noqa: E731
        cards.append({
            "side": side, "c": members[0].competitor, "comps": [p.competitor for p in members],
            "name": game.side_name(side), "remaining": state.remaining[side], "legs": state.legs_won[side],
            "sets": state.sets_won[side], "score": state.score[side],
            "turn": not state.finished and state.side(state.turn) == side,
            "thrower": game.players[state.turn].competitor.display_name
                       if state.team_size > 1 and not state.finished and state.side(state.turn) == side else None,
            "leg_avg": avg(leg), "game_avg": avg(all_), "last": leg[-1] if leg else None,
            "darts": sum(v.darts for v in leg),
        })
    rest = state.remaining[state.side(state.turn)] if not state.finished else None
    # Verlauf des laufenden (bzw. letzten) Legs als Runden: [[visit spieler 0, visit spieler 1], ...]
    shown_leg = state.leg_no if not state.finished else (game.visits[-1].leg_no if game.visits else 1)
    rounds = _leg_rounds([v for v in game.visits if v.leg_no == shown_leg])
    legs = _legs(game) if state.finished else []
    # Aufnahmen des Legs für die Eingabeseite: eine Zeile pro Runde, eine Spalte pro Seite, neueste zuerst
    per_side = [[v for v in game.visits if v.leg_no == shown_leg and game.side_of(v.position) == s]
                for s in range(state.n_sides)]
    history = [{"darts": 3 * (i + 1), "visits": [vs[i] if i < len(vs) else None for vs in per_side]}
               for i in range(max(map(len, per_side)))][::-1]
    return render(
        request, "darts/game.html", user=user, game=game, gs=state, cards=cards, throwers=game.players,
        can_score=service.can_score(user, game), can_manage=service.can_manage(user, game),
        can_undo=service.can_undo(user, game), waiting_for=_waiting_for(game, user),
        opponent_call=_opponent_call(game, user), leg_no=state.leg_in_set,
        call_set=state.set_no if not state.finished and state.last_leg_of_set else None,
        match_shot=not state.finished and state.last_leg,
        require={"name": game.players[state.turn].competitor.display_name, "rest": rest}
        if rest and is_finishable(rest) and game.status == "live" else None,
        rest=rest, route=checkout_route(rest) if rest else None,
        finishable=bool(rest and is_finishable(rest)), min_darts=min_darts(rest) if rest else None,
        max_dbl=max_double_darts(rest) if rest else 0,
        rounds=rounds, history=history, starter=state.side(state.leg_starter), shown_leg=shown_leg, legs=legs, n_visits=len(game.visits), tinfo=_tournament_info(db, game),
        game_stats=game_stats(db, game),
    )


ORDINALS = ("", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
            "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth",
            "nineteenth", "twentieth", "twenty-first")


def _opponent_call(game: models.DartsGame, user: models.User) -> dict | None:
    """Was der Ansager auf meinem Handy über die letzte Aufnahme sagt, wenn sie nicht von hier kam:
    Gegner aus der Ferne ("Own phones") oder ein Bot. Text baut darts.js (Zahlen auf Britisch)."""
    if not game.visits:
        return None
    v = game.visits[-1]
    c = game.players[v.position].competitor
    if not (c.is_bot or (game.own_scoring and c.user_id != user.id)):
        return None
    if game.mode != "x01":
        text = "game shot!" if game.status == "finished" else (f"{v.score} points" if v.score else "no score")
        return {"name": c.display_name, "text": text}
    set_no, no, set_won = _set_marks(game).get(v.leg_no, (0, v.leg_no, False))
    no = set_no if set_won else no
    return {"name": c.display_name, "score": v.score, "unit": "set" if set_won else "leg", "bust": v.bust, "checkout": v.checkout,
            "match": v.checkout and game.status == "finished",
            "ordinal": ORDINALS[no] if no < len(ORDINALS) else ""}


def _confirm_by_scoring(db: Session, user: models.User, game: models.DartsGame, seq: int) -> None:
    """Wer seine eigene Aufnahme einträgt, war dabei - offene Bestätigung erledigt sich."""
    v = game.visits[seq] if seq < len(game.visits) else None
    if v is not None and game.players[v.position].competitor.user_id == user.id:
        confirmations.auto_accept(db, user, "darts", game.id)


def _waiting_for(game: models.DartsGame, user: models.User) -> str | None:
    """Jeder zählt selbst, ich spiele mit, bin aber nicht dran: auf wen warten wir?"""
    if not game.own_scoring or game.status != "live" or service.can_score(user, game):
        return None
    if not any(p.competitor.user_id == user.id for p in game.players):
        return None
    p = service.current_thrower(game)
    return p.competitor.display_name if p else None


def _mode_page(request: Request, db: Session, user: models.User, game: models.DartsGame):
    s = service.mode_state(game)
    rows = []
    for p in game.players:
        i = p.position
        rows.append({
            "p": p, "c": p.competitor, "turn": not s.finished and s.turn == i, "won": s.winner == i,
            "points": s.points[i] if s.points else 0,
            "marks": s.marks[i] if s.marks else None,
            "target": s.target[i] if s.target else None,
            "lives": s.lives[i] if s.lives else None, "killer": s.killer[i] if s.killer else None,
            "number": s.numbers[i] if s.numbers else None, "alive": s.alive(i),
            "out": (game.mode == "killer" and not s.alive(i)) or (game.mode == "bobs27" and s.points[i] <= 0),
            "last": next((v for v in reversed(game.visits) if v.position == i), None),
        })
        if game.mode == "bobs27":
            rows[-1].update(round=min(s.rounds_done[i] + 1, 21), bob_target=s.bobs_target(i))
        elif game.mode == "checkout121":
            rows[-1].update(rest=s.rest[i], visit_no=s.attempt_visits[i] + 1, attempt=min(s.attempts[i] + 1, s.n_attempts),
                            hits=s.successes[i], done=s.attempts[i], highest=s.best[i])
    return render(request, "darts/game_mode.html", user=user, game=game, s=s, rows=rows, info=MODES[game.mode],
                  can_score=service.can_score(user, game), can_manage=service.can_manage(user, game),
                  can_undo=service.can_undo(user, game), waiting_for=_waiting_for(game, user),
                  opponent_call=_opponent_call(game, user),
                  n_visits=len(game.visits), dart_label=dart_label,
                  route=checkout_route(s.rest[s.turn]) if game.mode == "checkout121" and not s.finished else None,
                  history=list(reversed(game.visits[-12:])))


@router.post("/games/{game_id}/throws")
async def post_throws(game_id: int, request: Request, db: Session = Depends(get_db),
                      user: models.User = Depends(require_user)):
    game = _game(db, game_id)
    if game.mode == "x01":
        raise HTTPException(400, "X01 games are scored per visit.")
    if not service.can_score(user, game):
        raise HTTPException(403, "Only the players and whoever started the game can score.")
    form = await request.form()
    throws = [t for t in str(form.get("throws", "")).split(",") if t.strip()]
    try:
        seq = int(str(form.get("seq", "-1")))
        result = service.add_mode_visit(db, game, throws, seq)
        _confirm_by_scoring(db, user, game, seq)
        for msg in result["log"]:
            if msg in ("Shanghai!", "Killer!", "Checkout!"):
                flash(request, f"🎯 {msg}")
            elif msg == "bust":
                flash(request, "Bust – no score.", "error")
        if game.status == "finished":
            if game.mode in TRAINING and len(game.players) == 1:
                flash(request, f"🎯 {MODES[game.mode]['name']} finished!")
            else:
                flash(request, f"🏆 {game.side_name(game.winning_side)} wins {MODES[game.mode]['name']}!")
    except (DartsError, ValueError) as e:
        db.rollback()
        flash(request, str(e) if isinstance(e, DartsError) else "Invalid input.", "error")
    return redirect(f"/darts/games/{game.id}")


@router.get("/games/{game_id}/version")
def game_version(game_id: int, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    """Für die Live-Ansicht: ändert sich, sobald jemand eine Aufnahme einträgt."""
    game = _game(db, game_id)
    return JSONResponse({"v": len(game.visits), "status": game.status}, headers={"Cache-Control": "no-store"})


@router.post("/games/{game_id}/visit")
async def post_visit(game_id: int, request: Request, db: Session = Depends(get_db),
                     user: models.User = Depends(require_user)):
    game = _game(db, game_id)
    if game.mode != "x01":
        raise HTTPException(400, "This game is scored dart by dart.")
    if not service.can_score(user, game):
        raise HTTPException(403, "Only the players and whoever started the game can score.")
    form = await request.form()
    throws = [t for t in str(form.get("throws", "")).split(",") if t.strip()]
    try:
        seq = int(str(form.get("seq", "-1")))
        score = None if throws else int(str(form.get("score", "")).strip())
        darts_raw = str(form.get("darts", "")).strip()
        darts = int(darts_raw) if darts_raw and not throws else None
        dd_raw = str(form.get("double_darts", "")).strip()
        double_darts = int(dd_raw) if dd_raw and not throws else None
    except ValueError:
        flash(request, "Please enter a number.", "error")
        return redirect(f"/darts/games/{game.id}")
    try:
        n_before = seq + 1
        visit = service.add_visit(db, game, score, darts, seq, throws=throws or None, double_darts=double_darts,
                                  require_double=True)
        _confirm_by_scoring(db, user, game, seq)
        for bv in game.visits[n_before:]:
            c = game.players[bv.position].competitor
            darts_txt = " · ".join(dart_label(t) for t in bv.throws or [])
            flash(request, f"🤖 {c.display_name}: " + ("bust" if bv.bust else "game shot! 🎯" if bv.checkout
                                                    else str(bv.score)) + f" ({darts_txt})")
        if visit.bust:
            flash(request, "Bust! No score." if throws else f"Bust! {score} was too much – no score.", "error")
        elif game.is_draw:
            flash(request, "🎯 Game shot! It's a draw.")
        elif game.status == "finished":
            team = game.side_name(game.winning_side)
            flash(request, f"🎯 Game shot! {team} {'win' if (game.team_size or 1) > 1 else 'wins'}.")
    except DartsError as e:
        db.rollback()
        flash(request, str(e), "error")
    return redirect(f"/darts/games/{game.id}")


@router.post("/games/{game_id}/undo")
def post_undo(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    game = _game(db, game_id)
    if not service.can_undo(user, game):
        raise HTTPException(403, "You can only undo your own visit.")
    try:
        if service.undo_last(db, game):
            flash(request, "Last visit undone.")
    except DartsError as e:
        db.rollback()
        flash(request, str(e), "error")
    return redirect(f"/darts/games/{game.id}")


@router.post("/games/{game_id}/scoring")
def post_scoring(game_id: int, request: Request, db: Session = Depends(get_db),
                 user: models.User = Depends(require_user)):
    """Zwischen "jeder zählt selbst" und "ein Handy zählt alles" umschalten (z. B. wenn ein Akku leer ist)."""
    game = _game(db, game_id)
    if not service.can_manage(user, game) or game.status != "live":
        raise HTTPException(403)
    game.scoring = None if game.own_scoring else "own"
    db.commit()
    flash(request, "Everyone now enters their own throws." if game.own_scoring
          else "One phone scores for everyone now.")
    return redirect(f"/darts/games/{game.id}")


@router.post("/games/{game_id}/abandon")
def post_abandon(game_id: int, request: Request, db: Session = Depends(get_db),
                 user: models.User = Depends(require_user)):
    game = _game(db, game_id)
    if not service.can_manage(user, game):
        raise HTTPException(403)
    service.abandon(db, game)
    flash(request, "Game abandoned – it doesn't count for the stats.")
    return redirect("/darts")


# ---------------------------------------------------------------- Spieler & Stats


@router.get("/players")
def players_page(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    people = competitors.all_competitors(db)
    stats = compute_stats(db)
    rows = [(c, stats[c.id]) for c in people if c.id in stats]  # nur wer schon geworfen hat
    rows.sort(key=lambda r: (r[1].average is None, -(r[1].average or 0)))
    return render(request, "darts/players.html", user=user, rows=rows, elo=compute_elo(db))


def _pick(db: Session, raw: str | None) -> models.Competitor | None:
    return db.get(models.Competitor, int(raw)) if raw and raw.isdigit() else None


def _frequent_opponents(db: Session, cid: int, limit: int = 6) -> list[models.Competitor]:
    """Gegen wen jemand am häufigsten gespielt hat (ohne Bots) - Vorschläge für den Vergleich."""
    mine = select(models.DartsGamePlayer.game_id).where(models.DartsGamePlayer.competitor_id == cid)
    rows = db.execute(select(models.DartsGamePlayer.competitor_id, func.count())
                      .join(models.Competitor, models.Competitor.id == models.DartsGamePlayer.competitor_id)
                      .where(models.DartsGamePlayer.game_id.in_(mine), models.DartsGamePlayer.competitor_id != cid,
                             models.Competitor.bot_level.is_(None))
                      .group_by(models.DartsGamePlayer.competitor_id)
                      .order_by(func.count().desc(), models.DartsGamePlayer.competitor_id).limit(limit)).all()
    return [db.get(models.Competitor, r[0]) for r in rows]


@router.get("/compare")
def compare_page(request: Request, a: str | None = None, b: str | None = None, db: Session = Depends(get_db),
                 user: models.User = Depends(require_user)):
    ca = _pick(db, a) or competitors.competitor_for_user(db, user)
    cb = _pick(db, b)
    ctx = {"people": competitors.all_competitors(db), "a": ca, "b": cb}
    if ca and not cb:
        ctx["opponents"] = _frequent_opponents(db, ca.id)
    if ca and cb and ca.id != cb.id:
        stats = compute_stats(db, [ca.id, cb.id])
        h2h = head_to_head(db, ca.id, cb.id)
        games = db.scalars(select(models.DartsGame).where(models.DartsGame.id.in_(h2h.game_ids[:5]))
                           .order_by(models.DartsGame.created_at.desc())).all() if h2h.game_ids else []
        rows, h2h_rows = compare_rows(stats.get(ca.id), stats.get(cb.id)), compare_rows(h2h.stats_a, h2h.stats_b)
        ctx.update(rows=rows, h2h=h2h, h2h_rows=None if h2h_rows == rows else h2h_rows,
                   h2h_games=_game_summaries(games))
    return render(request, "darts/compare.html", user=user, **ctx)


@router.get("/players/{competitor_id}")
def player_page(competitor_id: int, request: Request, db: Session = Depends(get_db),
                user: models.User = Depends(require_user)):
    c = db.get(models.Competitor, competitor_id)
    if c is None:
        raise HTTPException(404)
    stats = compute_stats(db, [c.id]).get(c.id)
    users = (db.scalars(select(models.User).order_by(func.lower(models.User.username))).all()
             if user.is_admin and c.is_guest else [])
    elo = compute_elo(db)
    form = form_curve(db, c.id)
    hist = elo.history.get(c.id, [])[-30:]
    earned = {e.key: e for e in compute_achievements(db).get(c.id, [])}
    return render(request, "darts/player.html", user=user, c=c, stats=stats, link_users=users,
                  records=mode_records(db, [c.id]).get(c.id, {}),
                  games=_game_summaries(_recent_games(db, 6, competitor_id=c.id)),
                  games_total=_count_games(db, competitor_id=c.id),
                  elo=elo, form_chart=line_chart(
                      [(p.average, f"{local_dt(p.at):%d.%m.} · {p.average:.1f} avg · {'won' if p.won else 'lost'}",
                        not p.won) for p in form], fmt="{:.0f}"),
                  elo_chart=line_chart(
                      [(p.rating, f"{local_dt(p.at):%d.%m.} · {p.rating:.0f} ({p.delta:+.0f})", p.delta < 0)
                       for p in hist], baseline=START),
                  achievements=ACHIEVEMENTS, earned=earned, training=training_records(db, c.id),
                  vs_bots=bot_records(db, c.id), bot_levels=BOT_LEVELS)


@router.post("/players/{competitor_id}/link")
async def link_guest(competitor_id: int, request: Request, db: Session = Depends(get_db),
                     admin: models.User = Depends(require_admin)):
    """Admin: Gast einem Konto zuordnen (z. B. nachdem sich jemand registriert hat). Stats wandern mit."""
    c = db.get(models.Competitor, competitor_id)
    form = await request.form()
    raw = str(form.get("user_id", ""))
    target = db.get(models.User, int(raw)) if raw.isdigit() else None
    if c is None or target is None or not c.is_guest:
        raise HTTPException(404)
    existing = db.scalar(select(models.Competitor).where(models.Competitor.user_id == target.id))
    if existing is not None:
        def games_of(cid: int) -> set:
            return {(table.__tablename__, gid) for table in (models.DartsGamePlayer, models.BeerpongGamePlayer, models.DokoPlayer)
                    for gid in db.scalars(select(table.game_id).where(table.competitor_id == cid))}
        if games_of(existing.id) & games_of(c.id):
            flash(request, f"“{c.name}” and {target.username} played in the same game – can't merge them.", "error")
            return redirect(f"/darts/players/{c.id}")
        # Das Konto hat schon einen Teilnehmer: dessen (meist leere) Daten auf den Gast übertragen
        for table in (models.DartsGamePlayer, models.DartsVisit, models.BeerpongGamePlayer,
                      models.TournamentEntryMember, models.DokoPlayer):
            db.execute(table.__table__.update().where(table.competitor_id == existing.id).values(competitor_id=c.id))
        db.execute(models.DartsGame.__table__.update().where(models.DartsGame.winner_id == existing.id)
                   .values(winner_id=c.id))
        db.delete(existing)
        db.flush()
    c.user_id = target.id
    db.commit()
    flash(request, f"“{c.name}” is now linked to the account {target.username}.")
    return redirect(f"/darts/players/{c.id}")


# ---------------------------------------------------------------- Turniere


def _tournament_info(db: Session, game: models.DartsGame) -> dict | None:
    if not game.tournament_match_id:
        return None
    tm = db.get(models.TournamentMatch, game.tournament_match_id)
    if tm is None:
        return None
    t = db.get(models.Tournament, tm.tournament_id)
    return {"t": t, "tm": tm, "title": tour.match_title(t, tm)}


def _tournament_form(request: Request, db: Session, user: models.User, league: bool, teams: str = ""):
    return render(request, "darts/tournament_new.html", user=user, competitors=competitors.all_competitors(db),
                  starts=START_SCORES, modes=PARTY_MODES, active_tab="/darts/leagues" if league else "/darts/tournaments",
                  form={"start": 501, "legs": 2, "final_legs": 3, "players": [], "shuffle": True,
                        "name": "", "guests": "", "format": "league" if league else "knockout", "groups": "",
                        "advance": "2", "league_rounds": "1",
                        "boards": 0, "mode": "x01", "teams": "fixed" if teams else "singles", "team_text": teams[:4000], "lives": 3, "rounds": 7,
                        "legs_format": "first_to", "tie_rule": "decider", "sd_extra": 0, "sets": 2, "final_sets": 3,
                        **_points_form(tour.DEFAULT_POINTS)})


def _points_form(points: dict) -> dict:
    return {"pts_win": points["win"], "pts_draw": points["draw"], "pts_loss": points["loss"]}


SUDDEN_DEATH_MAX = 5  # Sudden Death spätestens 5 Legs nach dem Stand N-1:N-1


def _sd_extra(form) -> int:
    v = str(form.get("sd_extra", "0"))
    return min(int(v), SUDDEN_DEATH_MAX) if v.isdigit() else 0


def _read_sets(form, name: str, default: int) -> int:
    raw = str(form.get(name, default))
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_SETS:
        raise DartsError(f"Pick 1-{MAX_SETS} sets.")
    return int(raw)


def _league_format(form, mode: str, legs: int) -> dict:
    """Spielformat einer Darts-Liga: "first to N" oder feste N Legs (gerade Zahl = Unentschieden möglich).
    Bei "first to N" (N >= 2) entscheidet tie_rule, was beim Stand N-1:N-1 passiert: Entscheidungs-Leg
    (normal), Unentschieden oder zwei Legs Vorsprung - dann optional Sudden Death bei sudden_death:sudden_death."""
    fixed = form.get("legs_format") == "fixed" and mode == "x01"
    if fixed and not 1 <= legs <= MAX_LEGS_TOTAL:
        raise DartsError(f"Pick 1-{MAX_LEGS_TOTAL} legs per match.")
    if form.get("legs_format") == "sets" and mode == "x01":  # legs = Legs pro Set, ein Unentschieden gibt es nicht
        sets = _read_sets(form, "sets", 2)
        return {"legs_format": "sets", "sets": sets, "final_sets": sets, "tie_rule": "decider", "sudden_death": 0,
                "draws": False, "legs": legs, "final_legs": legs}
    tie = form.get("tie_rule")
    tie = tie if tie in ("draw", "two_clear") and not fixed and legs >= 2 else "decider"
    extra = _sd_extra(form) if tie == "two_clear" else 0
    return {"legs_format": "fixed" if fixed else "first_to", "tie_rule": tie,
            "sudden_death": legs - 1 + extra if extra else 0,
            "draws": (fixed and legs % 2 == 0) or tie == "draw", "legs": legs, "final_legs": legs, "sets": 0}


def _read_league_format(form, t: models.Tournament) -> dict:
    """Einstellungsseite der Liga: Startpunkte und Legs (nur X01)."""
    s = service.tournament_settings(t)
    if s["mode"] != "x01":
        return {}
    try:
        start, legs = int(form.get("start", s["start"])), int(form.get("legs", s["legs"]))
    except ValueError:
        raise DartsError("Pick a start score and the number of legs.") from None
    if start not in START_SCORES:
        raise DartsError("Pick a start score.")
    fmt = _league_format(form, "x01", legs)
    if fmt["legs_format"] != "fixed" and not 1 <= legs <= 11:
        raise DartsError("Pick 1-11 legs.")
    return {"start": start, **fmt}


@router.get("/tournaments/new")
def new_tournament_form(request: Request, teams: str = "", db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    return _tournament_form(request, db, user, league=False, teams=teams)  # teams: aus dem Team-Generator (Tools)


@router.get("/leagues/new")
def new_league_form(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    return _tournament_form(request, db, user, league=True)


@router.post("/tournaments/new")
async def new_tournament(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    form = await request.form()
    try:
        start, legs, final_legs = int(form.get("start", 501)), int(form.get("legs", 2)), int(form.get("final_legs", 3))
    except ValueError:
        start, legs, final_legs = 0, 0, 0
    players = [int(x) for x in form.getlist("players") if str(x).isdigit()]
    guests_raw = str(form.get("guests", ""))
    keep = {"start": start or 501, "legs": legs or 2, "final_legs": final_legs or 3, "players": players,
            "shuffle": bool(form.get("shuffle")), "name": str(form.get("name", "")), "guests": guests_raw,
            "format": form.get("format") or "knockout", "groups": str(form.get("groups", "")), "advance": str(form.get("advance", "2")),
            "league_rounds": str(form.get("league_rounds", "1")),
            "boards": str(form.get("boards", "0")),
            "mode": form.get("mode") if form.get("mode") in PARTY_MODES else "x01",
            "teams": form.get("teams") if form.get("teams") in ("random", "fixed") else "singles",
            "team_text": str(form.get("team_text", "")),
            "lives": int(form.get("lives") or 3) if str(form.get("lives", "3")).isdigit() else 3,
            "rounds": int(form.get("rounds") or 7) if str(form.get("rounds", "7")).isdigit() else 7,
            "legs_format": form.get("legs_format") if form.get("legs_format") in ("fixed", "sets") else "first_to",
            "sets": str(form.get("sets", "2")), "final_sets": str(form.get("final_sets", "3")),
            "tie_rule": form.get("tie_rule") if form.get("tie_rule") in ("draw", "two_clear") else "decider",
            "sd_extra": _sd_extra(form),
            "pts_win": str(form.get("pts_win", "2")), "pts_draw": str(form.get("pts_draw", "1")),
            "pts_loss": str(form.get("pts_loss", "0"))}
    try:
        mode, teams = keep["mode"], keep["teams"]
        league = keep["format"] == "league"
        fixed = league and mode == "x01" and keep["legs_format"] == "fixed"
        in_sets = mode == "x01" and keep["legs_format"] == "sets"
        if in_sets:
            final_legs = legs  # im Finale zählt final_sets, die Legs pro Set bleiben gleich
        max_legs = MAX_LEGS_TOTAL if fixed else 11
        if mode == "x01" and (start not in START_SCORES or not 1 <= legs <= max_legs or not 1 <= final_legs <= max_legs):
            raise DartsError(f"Pick a start score and 1-{max_legs} legs.")
        if mode != "x01" and teams != "singles":
            raise DartsError("Doubles tournaments are played in X01.")
        groups, advance = read_format(form)
        names = None
        if teams == "fixed":
            entries, names = competitors.parse_teams(db, keep["team_text"])
            if any(len(e) != 2 for e in entries):
                raise DartsError("Doubles teams need exactly 2 players each.")
        else:
            ids = list(players)
            for name in [g.strip() for g in guests_raw.replace(",", "\n").splitlines() if g.strip()]:
                ids.append(competitors.create_guest(db, name).id)
            entries = competitors.random_pairs(ids) if teams == "random" else [[i] for i in ids]
        settings = {"start": start, "legs": legs, "final_legs": final_legs, "boards": read_boards(form),
                    "mode": mode, "team_size": 1 if teams == "singles" else 2}
        if in_sets and not league:
            settings.update(legs_format="sets", sets=_read_sets(form, "sets", 2), final_sets=_read_sets(form, "final_sets", 3))
        if mode == "killer":
            settings["lives"] = keep["lives"]
        if mode == "shanghai":
            settings["rounds"] = keep["rounds"]
        if mode != "x01":  # Partyspiele: ein Spiel pro Match
            settings.update(legs=1, final_legs=1)
            new_mode_state(  # Optionen gleich prüfen (Leben, Runden)
                mode, 2, {"lives": keep["lives"], "rounds": keep["rounds"], "numbers": [1, 2]})
        if league:
            if mode == "x01":
                settings.update(_league_format(form, mode, legs))
            settings["points"] = read_points(form)
        t = tour.create_tournament(db, "darts", keep["name"], entries, settings, user,
                                   shuffle=keep["shuffle"], groups=groups, advance=advance, league_rounds=read_league(form), entry_names=names)
    except (DartsError, CompetitorError, tour.TournamentError) as e:
        db.rollback()
        return render(request, "darts/tournament_new.html", status_code=400, user=user, error=str(e),
                      competitors=competitors.all_competitors(db), starts=START_SCORES, modes=PARTY_MODES, form=keep)
    flash(request, f"{'League' if t.is_league else 'Tournament'} “{t.name}” is on – "
                   f"{len(t.entries)} {'teams' if keep['teams'] != 'singles' else 'players'}.")
    return redirect(f"/darts/tournaments/{t.id}")


def _darts_live_ids(db: Session, match_ids: list[int]) -> set[int]:
    return set(db.scalars(select(models.DartsGame.tournament_match_id).where(
        models.DartsGame.tournament_match_id.in_(match_ids), models.DartsGame.status == "live")))


def _darts_tournament_stats(db: Session, t: models.Tournament) -> dict[int, dict]:
    """Average, 180er ... jedes Spielers, nur aus den Darts-Spielen dieses Turniers (nicht abgebrochen)."""
    game_ids = list(db.scalars(select(models.DartsGame.id).where(
        models.DartsGame.tournament_match_id.in_([m.id for m in t.matches]), models.DartsGame.status != "abandoned")))
    if not game_ids:
        return {}
    stats = compute_stats(db, [c.id for e in t.entries for c in e.competitors], game_ids=game_ids)
    out = {}
    for e in t.entries:
        s = stats.get(e.competitors[0].id) if e.competitors else None
        if s:
            out[e.id] = {"average": s.average, "max180": s.max180, "high_finish": s.high_finish or None,
                         "checkout_pct": s.checkout_pct}
    return out


def _darts_settings(t: models.Tournament) -> str:
    s = service.tournament_settings(t)
    if s["mode"] != "x01":
        return MODES[s["mode"]]["name"]
    doubles = " · doubles" if s.get("team_size") == 2 else ""
    fmt = service.match_format(t)
    if t.is_league and fmt.special:
        return f"{s['start']}{doubles} · {fmt.describe()}"
    if fmt.sets_to_win:
        final = "" if t.is_league or s["final_sets"] == s["sets"] else f" (final {s['final_sets']})"
        return f"{s['start']}{doubles} · first to {s['sets']} set{'s' if s['sets'] != 1 else ''}{final}, {s['legs']} leg{'s' if s['legs'] != 1 else ''} per set"
    final = "" if t.is_league else f", final first to {s['final_legs']}"  # eine Liga hat kein Finale
    return f"{s['start']}{doubles} · first to {s['legs']}{final}"


def _darts_live_status(db: Session, tm: models.TournamentMatch) -> dict | None:
    """Kurzer Live-Stand eines Turnier-Matches für die TV-Ansicht."""
    g = service.tournament_game(db, tm)
    if g is None or g.status != "live":
        return None
    if g.mode == "x01":
        st = service.game_state(g)
        return {"score": " : ".join(str(r) for r in st.remaining),
                "detail": (f"Set {st.set_no} · Leg {st.leg_in_set} · sets {' : '.join(map(str, st.sets_won))}"
                           if st.fmt.sets_to_win else f"Leg {st.leg_no}")
                          + f" · legs {' : '.join(str(x) for x in st.legs_won)}"
                          + (f" · {g.players[st.turn].competitor.display_name} to throw" if not st.finished else "")}
    s = service.mode_state(g)
    if g.mode == "cricket":
        closed = [sum(1 for v in m.values() if v >= 3) for m in s.marks]
        return {"score": " : ".join(str(p) for p in s.points), "detail": f"closed {' : '.join(map(str, closed))} of 7"}
    if g.mode == "atc":
        return {"score": " : ".join("Bull" if x == 25 else str(x) for x in s.target), "detail": "targets"}
    if g.mode == "shanghai":
        return {"score": " : ".join(str(p) for p in s.points), "detail": f"round {s.shanghai_round} – target {s.shanghai_number()}"}
    return {"score": " : ".join(str(x) for x in s.lives), "detail": "lives"}


add_tournament_routes(router, Sport(
    key="darts", base="/darts", icon="🎯", entries_label="players", score_label="legs",
    find_game=service.tournament_game, game_url=lambda g: f"/darts/games/{g.id}",
    start_game=service.start_tournament_game,
    record=lambda db, t, tm, s1, s2, user: service.record_tournament_result(db, t, tm, s1, s2),
    reset=lambda db, t, tm: tour.clear_result(db, t, tm),
    live_match_ids=_darts_live_ids, summary=_darts_settings,
    max_score=lambda t, tm: service.match_format(t, tm).max_legs(),
    manual_hint="For a match played without the app: {unit} won by each player.",
    extra_columns=(("average", "Avg", "avg"), ("max180", "180s", "int"), ("high_finish", "HF", "int"),
                   ("checkout_pct", "CO%", "pct")),
    extra_stats=_darts_tournament_stats, live_status=_darts_live_status,
    league_format_template="darts/_league_format.html", read_league_format=_read_league_format,
    score_unit=lambda t: "sets" if service.sets_for(t) else "legs",
))
