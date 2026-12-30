"""Doppelkopf-Bereich: Tisch anlegen, Runden eintragen, Block, Stats. Nur für eingeloggte Mitglieder."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import competitors, confirmations, doko, models
from ..auth import require_user
from ..competitors import CompetitorError
from ..db import get_db
from .common import flash, redirect, render

router = APIRouter(prefix="/doko")
ERRORS = (doko.DokoError, CompetitorError)
PER_PAGE = 20


def _game(db: Session, game_id: int) -> models.DokoGame:
    g = db.get(models.DokoGame, game_id)
    if g is None:
        raise HTTPException(404)
    return g


def _managed(db: Session, game_id: int, user: models.User) -> models.DokoGame:
    g = _game(db, game_id)
    if not doko.can_manage(user, g):
        raise HTTPException(403, "Only the players and whoever opened the table can write on the score pad.")
    return g


def _games(db: Session, status: str | None = None, limit: int = PER_PAGE, offset: int = 0) -> list[dict]:
    q = select(models.DokoGame).where(models.DokoGame.status == status if status else models.DokoGame.status != "abandoned")
    games = db.scalars(q.order_by(models.DokoGame.created_at.desc(), models.DokoGame.id.desc()).limit(limit).offset(offset))
    return [{"g": g, "rows": doko.standings(g)} for g in games]


@router.get("")
def home(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    me = competitors.competitor_for_user(db, user)
    return render(request, "doko/home.html", user=user, my_stats=doko.compute_stats(db, [me.id]).get(me.id),
                  live=_games(db, "live"), recent=_games(db, "finished", 5))


@router.get("/games")
def games(request: Request, page: int = 1, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    total = db.scalar(select(func.count()).select_from(models.DokoGame).where(models.DokoGame.status != "abandoned"))
    pages = max(1, -(-total // PER_PAGE))
    page = min(max(page, 1), pages)
    return render(request, "doko/games.html", user=user, games=_games(db, None, PER_PAGE, (page - 1) * PER_PAGE),
                  total=total, page=page, pages=pages)


@router.get("/stats")
def stats(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    st = doko.compute_stats(db)
    rows = sorted(((c, st[c.id]) for c in competitors.all_competitors(db) if c.id in st), key=lambda r: -r[1].per_round)
    return render(request, "doko/stats.html", user=user, rows=rows, pairs=doko.best_pairs(db))


@router.get("/rules")
def rules(request: Request, user: models.User = Depends(require_user)):
    return render(request, "doko/rules.html", user=user)


# ---------------------------------------------------------------- Neuer Tisch


@router.get("/new")
def new_form(request: Request, again: int | None = None, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    form = {"sel": [str(competitors.competitor_for_user(db, user).id)], "count": "zero", "cents": 0, "cards": True, "nines": False}
    old = db.get(models.DokoGame, again) if again else None
    if old is not None:  # noch einmal in derselben Runde
        form = {"sel": ["" if p.competitor.is_bot else str(p.competitor_id) for p in old.players],
                **(old.options or {})}
    return render(request, "doko/new.html", user=user, competitors=competitors.all_competitors(db), form=form)


@router.post("/new")
async def new(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    form = await request.form()
    sel = [str(form.get(f"p{i}", "")).strip() for i in range(doko.MAX_PLAYERS)]
    guests = [str(form.get(f"g{i}", "")).strip() for i in range(doko.MAX_PLAYERS)]
    cents = str(form.get("cents") or "0")
    cards = form.get("play") == "cards"
    if cards:  # vier Plätze oder fünf
        n = 5 if "p4" in form else 4
        sel, guests = sel[:n], guests[:n]
    keep = {"sel": [s for s in sel if s or cards], "guest": [g for s, g in zip(sel, guests, strict=True) if s or cards],
            "count": str(form.get("count", "zero")), "cents": int(cents) if cents.isdecimal() else 0,
            "cards": cards, "nines": bool(form.get("nines")), "second_ten": bool(form.get("second_ten"))}
    try:
        ids, spare = [], []
        if cards:  # leere Plätze übernimmt der Computer
            sel, spare = [s or "bot" for s in sel], doko.bots(db)
        for raw, guest in zip(sel, guests, strict=True):
            if raw == "bot" and spare:
                ids.append(spare.pop(0).id)
            elif raw == "guest" and guest and not cards:
                ids.append(competitors.create_guest(db, guest).id)
            elif raw.isdecimal():
                ids.append(int(raw))
        if not cents.isdecimal():
            raise doko.DokoError("Please enter whole cents per point.")
        g = doko.create_game(db, ids, user, keep["count"], int(cents), cards, keep["nines"], keep["second_ten"])
    except ERRORS as e:
        db.rollback()
        return render(request, "doko/new.html", status_code=400, user=user, error=str(e),
                      competitors=competitors.all_competitors(db), form=keep)
    return redirect(f"/doko/games/{g.id}")


# ---------------------------------------------------------------- Tisch


@router.get("/games/{game_id:int}")
def game(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    g = _game(db, game_id)
    if g.in_app and g.status == "live":
        return render(request, "doko/table.html", user=user, g=g, table=doko.table_view(g, doko.seat_of(g, user)),
                      says=doko.SAYS, solos=doko.dc.SOLOS)
    return sheet(game_id, request, db, user)


@router.get("/games/{game_id:int}/sheet")
def sheet(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    """Der Punkteblock (bei Karten in der App: Zwischenstand und Runden)."""
    g = _game(db, game_id)
    return render(request, "doko/game.html", user=user, g=g, can_manage=doko.can_manage(user, g), rows=doko.standings(g),
                  sheet=doko.sheet(g), dealer=g.players[doko.next_dealer(g)].competitor, settle=doko.settle(g), zero=doko.count_mode(g) == "zero",
                  bock=doko.bock_state(g))


def _state(g: models.DokoGame, user: models.User, error: str | None = None) -> JSONResponse:
    if not g.in_app or g.status != "live":
        return JSONResponse({"v": g.version, "status": g.status, "error": error}, headers={"Cache-Control": "no-store"})
    return JSONResponse({**doko.table_view(g, doko.seat_of(g, user)), "error": error}, headers={"Cache-Control": "no-store"})


@router.get("/games/{game_id:int}/state")
def state(game_id: int, v: int = -1, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    """Stand des Kartentischs. v = bekannte Version: hat sich nichts getan, kommt nur die Versionsnummer zurück."""
    g = _game(db, game_id)
    if v == g.version and g.in_app and g.status == "live":
        return JSONResponse({"v": g.version, "same": True, "stuck": doko.stuck(g)}, headers={"Cache-Control": "no-store"})
    return _state(g, user)


@router.post("/games/{game_id:int}/act")
async def act(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    g = _game(db, game_id)
    seat = doko.seat_of(g, user)
    if seat is None:
        raise HTTPException(403, "You're not sitting at this table.")
    form = await request.form()
    n = str(form.get("n", ""))
    error = None
    try:
        doko.act(db, g, seat, str(form.get("what", "")), str(form.get("value", "")), int(n) if n.isdecimal() else None)
        confirmations.auto_accept(db, user, "doko", g.id)  # wer mitspielt, war dabei
    except ERRORS as e:
        db.rollback()
        db.refresh(g)
        error = str(e)
    return _state(g, user, error)


@router.get("/games/{game_id:int}/version")
def version(game_id: int, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    g = _game(db, game_id)
    return JSONResponse({"v": g.version, "status": g.status}, headers={"Cache-Control": "no-store"})


def _round_form(request: Request, db: Session, user: models.User, g: models.DokoGame, r: models.DokoRound | None,
                data: dict | None = None, error: str | None = None):
    dealer = r.dealer if r else doko.next_dealer(g)
    data = data or (r.data if r else {})
    keep = {"play": data.get("play") or doko.default_play(g, dealer), "re": data.get("re") or [], "winner": data.get("winner") or "",
            "level": data.get("level") or 0, **{k: min(data.get(k) or 0, 1) for k in ("say_re", "say_kontra")},
            **{k: list(data.get(k) or (0, 0)) for k, _, _ in doko.EXTRAS},
            "factor": data.get("factor") or (1 if r else doko.bock_factors(g)[0]), "pitter": data.get("pitter") or 0, "repeat": bool(data.get("repeat")),
            "manual": data["manual"] if data.get("manual") is not None else ""}
    return render(request, "doko/round.html", status_code=400 if error else 200, user=user, g=g, r=r, error=error,
                  no=g.rounds.index(r) + 1 if r else len(g.rounds) + 1, dealer=dealer, keep=keep,
                  names=[p.competitor.display_name for p in g.players], count=doko.count_mode(g),
                  levels=doko.LEVELS, says=doko.SAYS[:2], bock=None if r else doko.bock_state(g), extras=doko.EXTRAS, factors=doko.FACTORS)


def _round_of(g: models.DokoGame, round_id: int) -> models.DokoRound:
    r = next((x for x in g.rounds if x.id == round_id), None)
    if r is None:
        raise HTTPException(404)
    return r


@router.get("/games/{game_id:int}/round")
def round_form(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    g = _managed(db, game_id, user)
    return _round_form(request, db, user, g, None) if g.status == "live" and not g.in_app else redirect(f"/doko/games/{g.id}")


@router.get("/games/{game_id:int}/rounds/{round_id:int}")
def round_edit(game_id: int, round_id: int, request: Request, db: Session = Depends(get_db),
               user: models.User = Depends(require_user)):
    g = _managed(db, game_id, user)
    return _round_form(request, db, user, g, _round_of(g, round_id)) if g.status == "live" and not g.in_app else redirect(f"/doko/games/{g.id}")


def _read_round(form) -> dict:
    ints = lambda key: [int(x) for x in form.getlist(key) if str(x).isdecimal()]  # noqa: E731
    raw = {k: form.get(k) for k in ("winner", "level", "say_re", "say_kontra", "factor", "pitter", "repeat")}
    raw.update(play=ints("play"), re=ints("re"), manual=form.get("manual") if form.get("by_hand") else None)
    for key, _, _ in doko.EXTRAS:
        raw[key] = [form.get(f"{key}_re"), form.get(f"{key}_kontra")]
    if form.get("by_hand") and not str(raw["manual"] or "").strip():
        raise doko.DokoError("Enter the points – or switch “Enter the points myself” off.")
    return raw


async def _save_round(request: Request, db: Session, user: models.User, g: models.DokoGame, r: models.DokoRound | None):
    form = await request.form()
    raw, rid = {}, r.id if r else None
    try:
        raw = _read_round(form)
        v = str(form.get("v", ""))
        doko.save_round(db, g, raw, int(v) if v.isdecimal() else -1, rid)
        if any(p.competitor.user_id == user.id for p in g.players):  # wer selbst aufschreibt, war dabei
            confirmations.auto_accept(db, user, "doko", g.id)
    except ERRORS as e:
        db.rollback()
        flash(request, str(e), "error")
        return redirect(f"/doko/games/{g.id}")
    return redirect(f"/doko/games/{g.id}")


@router.post("/games/{game_id:int}/round")
async def round_save(game_id: int, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    return await _save_round(request, db, user, _managed(db, game_id, user), None)


@router.post("/games/{game_id:int}/rounds/{round_id:int}")
async def round_update(game_id: int, round_id: int, request: Request, db: Session = Depends(get_db),
                       user: models.User = Depends(require_user)):
    g = _managed(db, game_id, user)
    return await _save_round(request, db, user, g, _round_of(g, round_id))


@router.post("/games/{game_id:int}/rounds/{round_id:int}/delete")
async def round_delete(game_id: int, round_id: int, request: Request, db: Session = Depends(get_db),
                       user: models.User = Depends(require_user)):
    g = _managed(db, game_id, user)
    v = str((await request.form()).get("v", ""))
    try:
        doko.delete_round(db, g, int(v) if v.isdecimal() else -1, round_id)
        flash(request, "Round deleted.")
    except ERRORS as e:
        db.rollback()
        flash(request, str(e), "error")
    return redirect(f"/doko/games/{g.id}")


@router.post("/games/{game_id:int}/{action}")
def game_action(game_id: int, action: str, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    act = {"finish": doko.finish, "reopen": doko.reopen, "abandon": doko.abandon}.get(action)
    if act is None:
        raise HTTPException(404)
    g = _managed(db, game_id, user)
    try:
        act(db, g)
    except ERRORS as e:
        db.rollback()
        flash(request, str(e), "error")
        return redirect(f"/doko/games/{g.id}")
    if action == "abandon":
        flash(request, "Table deleted – it doesn't count for the stats.")
        return redirect("/doko")
    return redirect(f"/doko/games/{g.id}")
