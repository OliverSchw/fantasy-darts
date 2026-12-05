"""Fantasy: Seite "Side bets" (Strafzone, bester Underdog, 180er-Tipp) und Admin-Einstellungen dazu."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from .. import models, sidebets
from ..auth import require_admin, require_user
from .common import State, flash, get_state, redirect, render

router = APIRouter()


@router.get("/fantasy/side-bets")
def side_bets(request: Request, state: State = Depends(get_state)):
    return render(request, "sidebets.html", state, sb=sidebets.overview(state))


@router.post("/fantasy/side-bets/tip")
async def save_tip(request: Request, state: State = Depends(get_state), user: models.User = Depends(require_user)):
    form = await request.form()
    try:
        sidebets.save_tip(state.db, state.season, user, form.get("value", ""), state.locked)
        flash(request, "🎯 Tip saved – you can change it until the teams are locked.")
    except sidebets.TipError as e:
        state.db.rollback()
        flash(request, str(e), "error")
    back = str(form.get("next") or "/fantasy/side-bets")
    return redirect(back if back.startswith("/fantasy") else "/fantasy/side-bets")


@router.post("/fantasy/admin/side-bets")
async def admin_side_bets(request: Request, state: State = Depends(get_state),
                          admin: models.User = Depends(require_admin)):
    form = await request.form()

    def num(key, lo, hi):
        raw = str(form.get(key, "")).strip()
        if raw == "":
            return None
        try:
            return max(lo, min(hi, int(raw)))
        except ValueError:
            return None

    def amounts(key):
        return [sidebets.parse_amount(v) for v in form.getlist(key)][:sidebets.MAX_PLACES]

    prizes = amounts("tip180_prize")
    while prizes and prizes[-1] is None:  # leere Zeilen am Ende zählen nicht
        prizes.pop()
    sidebets.save_settings(state.db, state.season, {
        "penalty": amounts("penalty_amount"),
        "underdog": bool(form.get("underdog")),
        "underdog_prize": sidebets.parse_amount(form.get("underdog_prize")),
        "tip180": bool(form.get("tip180")),
        "tip180_jackpot": sidebets.parse_amount(form.get("tip180_jackpot")),
        "tip180_prizes": prizes,
        "total180": num("total180", 0, sidebets.TIP_MAX),
    })
    flash(request, "Side bets saved.")
    return redirect("/fantasy/admin#side-bets")
