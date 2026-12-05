"""Fantasy Darts – Admin: Ergebnisse eintragen (auch Scorer), Übersicht, Teams sperren, Export."""

import json
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select

from .. import models, sidebets
from ..rules import load_rules
from ..season import activate_season, available_seasons, import_season
from ..auth import require_admin, require_scorer
from ..backup import export_backup, players_csv, results_csv, teams_csv
from ..bracket import T180, BracketError, delete_result, save_result
from .common import State, flash, get_state, local_dt, redirect, render
from .members import _invite_lists

router = APIRouter()


# ------------------------------------------------------------ Ergebnisse


def _match(state: State, match_id: int) -> models.Match:
    m = state.db.get(models.Match, match_id)
    if m is None or m.season_id != state.season.id:
        raise HTTPException(404)
    return m


@router.get("/fantasy/bracket/match/{match_id}")
def result_form(match_id: int, request: Request, state: State = Depends(get_state),
                scorer: models.User = Depends(require_scorer)):
    m = _match(state, match_id)
    if m.p1_id is None or m.p2_id is None:
        flash(request, "Both players of this match are not known yet.", "error")
        return redirect(f"/fantasy/matches/{m.id}")
    return render(request, "result_form.html", state, m=m, back=request.query_params.get("next"))


@router.post("/fantasy/bracket/match/{match_id}")
async def result_save(match_id: int, request: Request, state: State = Depends(get_state),
                      scorer: models.User = Depends(require_scorer)):
    m = _match(state, match_id)
    form = await request.form()

    def num(key: str) -> int:
        try:
            return max(0, int(form.get(key) or 0))
        except ValueError:
            return 0

    keys = [s.key for s in state.rules.scoring.stats]
    st1, st2 = {k: num(f"p1_{k}") for k in keys}, {k: num(f"p2_{k}") for k in keys}
    if str(form.get("p1_t180", "")).strip() or str(form.get("p2_t180", "")).strip():
        st1[T180], st2[T180] = num("p1_t180"), num("p2_t180")  # leer lassen = nicht gezählt
    try:
        m.result_by_id = scorer.id
        save_result(state.db, state.rules, m, num("sets_p1"), num("sets_p2"), st1, st2)
    except BracketError as e:
        state.db.rollback()
        flash(request, str(e), "error")
        return redirect(f"/fantasy/bracket/match/{m.id}")
    flash(request, "Result saved.")
    if not scorer.is_admin or form.get("next") == "results":
        return redirect("/fantasy/results")
    return redirect(f"/fantasy/bracket?section={state.bracket.section_of_match(m)}")


@router.post("/fantasy/bracket/match/{match_id}/delete")
def result_delete(match_id: int, request: Request, state: State = Depends(get_state),
                  scorer: models.User = Depends(require_scorer)):
    m = _match(state, match_id)
    try:
        m.result_by_id = None
        delete_result(state.db, m)
        flash(request, "Result deleted.")
    except BracketError as e:
        state.db.rollback()
        flash(request, str(e), "error")
    return redirect(f"/fantasy/matches/{m.id}")


# ------------------------------------------------------------ Ergebnis-Liste für Scorer


@router.get("/fantasy/results")
def results_todo(request: Request, state: State = Depends(get_state), scorer: models.User = Depends(require_scorer)):
    """Was gerade einzutragen ist: angefangene Matches ohne Ergebnis, dann die nächsten, dann die letzten Ergebnisse."""
    now = datetime.now(timezone.utc)
    open_ms = [m for m in state.matches if m.p1_id and m.p2_id and not m.is_played]
    started = sorted((m for m in open_ms if m.scheduled_at and local_dt(m.scheduled_at) <= now),
                     key=lambda m: (local_dt(m.scheduled_at), m.round, m.slot))
    upcoming = sorted((m for m in open_ms if not (m.scheduled_at and local_dt(m.scheduled_at) <= now)),
                      key=lambda m: (m.scheduled_at is None, local_dt(m.scheduled_at) or now, m.round, m.slot))
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    recent = sorted((m for m in state.matches if m.is_played),
                    key=lambda m: local_dt(m.updated_at) or epoch, reverse=True)
    return render(request, "results_todo.html", state, started=started, upcoming=upcoming[:12],
                  recent=recent[:10], sb_cfg=sidebets.settings(state.db, state.season),
                  sb_180=sidebets.total_180s(state.db, state.season, state.matches))


@router.post("/fantasy/results/180s")
async def results_180s(request: Request, state: State = Depends(get_state),
                       scorer: models.User = Depends(require_scorer)):
    """Offizielle 180er-Gesamtzahl (z. B. von der PDC) – leer = Summe aus den Matches."""
    raw = str((await request.form()).get("total180", "")).strip()
    try:
        value = None if raw == "" else max(0, min(sidebets.TIP_MAX, int(raw)))
    except ValueError:
        flash(request, "Please enter a whole number.", "error")
        return redirect("/fantasy/results#t180")
    sidebets.save_settings(state.db, state.season, {"total180": value})
    flash(request, f"🎯 180s total set to {value}." if value is not None
          else "🎯 180s total is now added up from the matches.")
    return redirect("/fantasy/results#t180")


# ------------------------------------------------------------ Admin-Seite


@router.get("/fantasy/admin")
def admin_page(request: Request, state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    users = state.db.scalars(select(models.User).order_by(func.lower(models.User.username))).all()
    with_team = {t.user_id for t in state.active_teams}
    total = sum(state.rules.matches_in_round(r) for r in range(1, state.rules.tournament.num_rounds + 1))
    open_invites, _ = _invite_lists(state)
    lock_at = state.rules.lock_at
    now = datetime.now(timezone.utc)
    auto_locked = bool(lock_at) and state.locked and not state.season.teams_locked
    return render(
        request, "admin.html", state,
        n_users=len(users),
        n_teams=len(state.active_teams),
        without_team=[u.username for u in users if u.id not in with_team],
        total_matches=total,
        played=sum(1 for m in state.matches if m.is_played),
        scheduled=sum(1 for m in state.matches if m.scheduled_at),
        # Laut Spielplan schon angefangen, aber noch kein Ergebnis eingetragen
        waiting=sum(1 for m in state.matches
                    if m.scheduled_at and local_dt(m.scheduled_at) <= now and not m.is_played),
        n_open_invites=len(open_invites),
        auto_locked=auto_locked,
        sb_cfg=sidebets.settings(state.db, state.season),
        sb_180=sidebets.total_180s(state.db, state.season, state.matches),
        max_places=sidebets.MAX_PLACES,
        seasons=_season_list(state),
    )


def _season_list(state: State) -> list[dict]:
    imported = {s.key: s for s in state.db.scalars(select(models.Season))}
    out = []
    for key in sorted(set(available_seasons()) | set(imported), reverse=True):
        try:
            name = load_rules(key).name
        except (OSError, ValueError):
            name = key
        n_teams = state.db.scalar(select(func.count(models.Team.id)).where(
            models.Team.season_id == imported[key].id, models.Team.is_active.is_(True))) if key in imported else 0
        out.append({"key": key, "name": name, "imported": key in imported, "active": key == state.season.key,
                    "teams": n_teams, "has_files": key in available_seasons()})
    return out


@router.post("/fantasy/admin/seasons/{key}/import")
def season_import(key: str, request: Request, state: State = Depends(get_state),
                  admin: models.User = Depends(require_admin)):
    if key not in available_seasons():
        raise HTTPException(404)
    if state.db.scalar(select(models.Season.id).where(models.Season.key == key)) is not None:
        flash(request, f"Season “{key}” is already imported.", "error")
        return redirect("/fantasy/admin#seasons")
    try:
        import_season(state.db, key)
        flash(request, f"Season “{key}” imported – activate it when you're ready.")
    except ValueError as e:
        state.db.rollback()
        flash(request, str(e), "error")
    return redirect("/fantasy/admin#seasons")


@router.post("/fantasy/admin/seasons/{key}/activate")
def season_activate(key: str, request: Request, state: State = Depends(get_state),
                    admin: models.User = Depends(require_admin)):
    try:
        activate_season(state.db, key)
        flash(request, f"“{load_rules(key).name}” is now the active season. Everyone can build their teams.")
    except ValueError as e:
        state.db.rollback()
        flash(request, str(e), "error")
    return redirect("/fantasy/admin#seasons")


@router.post("/fantasy/admin/lock")
def set_lock(request: Request, locked: bool = Form(False), state: State = Depends(get_state),
             admin: models.User = Depends(require_admin)):
    state.season.teams_locked = locked
    state.db.commit()
    flash(request, "Teams are now locked." if locked else "Teams are unlocked.")
    return redirect("/fantasy/admin")


# ------------------------------------------------------------ Export & Backup

_CSV_EXPORTS = {"teams": teams_csv, "results": results_csv, "players": players_csv}


@router.get("/fantasy/admin/export/{kind}")
def export(kind: str, state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    stamp = f"{state.season.key}_{date.today().isoformat()}"
    if kind == "backup":
        body = json.dumps(export_backup(state.db, state.season), ensure_ascii=False, indent=1)
        return Response(body, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="fantasy-darts_backup_{stamp}.json"'})
    if kind not in _CSV_EXPORTS:
        raise HTTPException(404)
    body = _CSV_EXPORTS[kind](state.db, state.season, state.rules)
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="fantasy-darts_{kind}_{stamp}.csv"'})
