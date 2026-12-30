"""Gemeinsame Turnier-Seiten für alle Sportarten (Liste, Baum/Gruppen, Match, Ergebnis, Reset, Löschen).

Jede Sportart beschreibt in einem `Sport`-Adapter nur, was bei ihr anders ist: wie ein Spiel zum Match
gestartet wird, wie ein Ergebnis von Hand gespeichert wird, und wie die Punkte heißen (Legs / Becher).
"""

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from .. import tournaments as tour
from ..auth import require_user
from ..db import get_db
from .common import flash, redirect, render


@dataclass(frozen=True)
class Sport:
    key: str  # "darts" | "beerpong" - gleich Tournament.sport
    base: str  # URL-Präfix des Bereichs, z. B. "/darts"
    icon: str
    entries_label: str  # "players" | "teams"
    score_label: str  # "legs" | "cups"
    find_game: Callable  # (db, tm) -> Spiel oder None (neuestes nicht abgebrochenes)
    game_url: Callable  # (game) -> URL
    start_game: Callable  # (db, t, tm, user) -> Spiel; wirft ValueError mit Meldung
    record: Callable  # (db, t, tm, s1, s2, user) -> None; Ergebnis von Hand
    reset: Callable  # (db, t, tm) -> None
    live_match_ids: Callable  # (db, [match_id]) -> set der Match-IDs mit laufendem Spiel
    summary: Callable  # (t) -> kurze Beschreibung der Einstellungen
    max_score: Callable  # (t, tm) -> höchster sinnvoller Wert im Ergebnis-Formular
    manual_hint: str  # Erklärung im Formular "Ergebnis von Hand" ({unit} = was gezählt wird)
    # Zusatzspalten der Turnier-Stats: ((Schlüssel, Überschrift, Format), ...) und
    # extra_stats(db, t) -> {entry_id: {Schlüssel: Wert}}
    extra_columns: tuple = ()
    extra_stats: Callable | None = None
    board_label: str = "Board"  # "Board" (Darts) / "Table" (Beer Pong)
    live_status: Callable | None = None  # (db, tm) -> {"score": "121 : 241", "detail": "Leg 2 · 1:0"} für die TV-Ansicht
    # Liga-Einstellungen: Template-Teil fürs Spielformat und (form, t) -> Einstellungen (wirft ValueError)
    league_format_template: str | None = None
    read_league_format: Callable | None = None
    score_unit: Callable | None = None  # (t) -> was in diesem Turnier gezählt wird, falls nicht immer score_label

    def label(self, t: models.Tournament) -> str:
        """"players" / "teams" für dieses Turnier (ein Darts-Doppelturnier hat Teams)."""
        return "teams" if any(len(e.members) > 1 for e in t.entries) else self.entries_label

    def unit(self, t: models.Tournament) -> str:
        """Was die Ergebnisse dieses Turniers zählen: "legs", "sets" oder "cups"."""
        return self.score_unit(t) if self.score_unit else self.score_label

    def hint(self, t: models.Tournament) -> str:
        return self.manual_hint.format(unit=self.unit(t))


def add_tournament_routes(router: APIRouter, sp: Sport) -> None:
    """Hängt die Turnier-Routen unter <router-Präfix>/tournaments an."""

    def _tournament(db: Session, tid: int) -> models.Tournament:
        t = db.get(models.Tournament, tid)
        if t is None or t.sport != sp.key:
            raise HTTPException(404)
        return t

    def _tmatch(t: models.Tournament, mid: int) -> models.TournamentMatch:
        tm = next((m for m in t.matches if m.id == mid), None)
        if tm is None:
            raise HTTPException(404)
        return tm

    def _tab(t):
        return f"{sp.base}/leagues" if t.is_league else f"{sp.base}/tournaments"

    def _organizer_only(user, t):
        if not tour.can_organize(user, t):
            raise HTTPException(403, "Only the organizer of this tournament can do that.")

    def _all(db):
        return db.scalars(select(models.Tournament).where(models.Tournament.sport == sp.key)
                          .order_by(models.Tournament.created_at.desc(), models.Tournament.id.desc())).all()

    @router.get("/tournaments", name=f"{sp.key}_tournaments")
    def tournaments_list(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
        ts = [t for t in _all(db) if not t.is_league]
        return render(request, "tournament/list.html", user=user, sp=sp, tournaments=ts, entry_by_id=tour.entry_by_id,
                      format_label=tour.format_label, leagues=False,
                      fame=tour.hall_of_fame(db, sp.key, leagues=False))

    @router.get("/leagues", name=f"{sp.key}_leagues")
    def leagues_list(request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
        ls = [t for t in _all(db) if t.is_league]
        return render(request, "tournament/list.html", user=user, sp=sp, tournaments=ls, entry_by_id=tour.entry_by_id,
                      format_label=tour.format_label, leagues=True, summary=tour.league_summary,
                      fame=tour.hall_of_fame(db, sp.key, leagues=True))

    @router.get("/tournaments/{tid:int}", name=f"{sp.key}_tournament")
    def tournament_page(tid: int, request: Request, db: Session = Depends(get_db),
                        user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        return render(request, "tournament/page.html", user=user, sp=sp, t=t, active_tab=_tab(t), cols=tour.columns(t),
                      groups=tour.group_view(t) if t.has_groups else [],
                      live=sp.live_match_ids(db, [m.id for m in t.matches]),
                      winner=tour.entry_by_id(t, t.winner_entry_id), organizer=tour.can_organize(user, t),
                      ko_started=tour.knockout_started(t), match_title=tour.match_title,
                      results=tour.entry_results(t), extra=sp.extra_stats(db, t) if sp.extra_stats else {},
                      bv=tour.board_view(t), league=tour.league_view(t) if t.is_league else None,
                      plays=any(c.user_id == user.id for e in t.entries for c in e.competitors))

    @router.get("/tournaments/{tid:int}/matches/{mid:int}", name=f"{sp.key}_tournament_match")
    def match_page(tid: int, mid: int, request: Request, db: Session = Depends(get_db),
                   user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        tm = _tmatch(t, mid)
        game = sp.find_game(db, tm)
        return render(request, "tournament/match.html", user=user, sp=sp, t=t, active_tab=_tab(t), tm=tm, title=tour.match_title(t, tm),
                      game=game, game_url=sp.game_url(game) if game else None,
                      organizer=tour.can_organize(user, t), changeable=tour.can_change(t, tm),
                      max_score=sp.max_score(t, tm), locked_reason=tour._locked_reason(t, tm))

    @router.post("/tournaments/{tid:int}/matches/{mid:int}/play")
    def match_play(tid: int, mid: int, request: Request, db: Session = Depends(get_db),
                   user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        tm = _tmatch(t, mid)
        players = {c.user_id for e in (tm.entry1, tm.entry2) if e for c in e.competitors}
        if not (tour.can_organize(user, t) or user.id in players):
            raise HTTPException(403, "Only the organizer and the players of this match can start it.")
        try:
            game = sp.start_game(db, t, tm, user)
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
            return redirect(f"{sp.base}/tournaments/{t.id}/matches/{tm.id}")
        return redirect(sp.game_url(game))

    @router.post("/tournaments/{tid:int}/matches/{mid:int}/result")
    async def match_result(tid: int, mid: int, request: Request, db: Session = Depends(get_db),
                           user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        tm = _tmatch(t, mid)
        _organizer_only(user, t)
        form = await request.form()
        try:
            s1, s2 = int(form.get("score1", "")), int(form.get("score2", ""))
        except ValueError:
            flash(request, "Please enter numbers.", "error")
            return redirect(f"{sp.base}/tournaments/{t.id}/matches/{tm.id}")
        try:
            sp.record(db, t, tm, s1, s2, user)
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
            return redirect(f"{sp.base}/tournaments/{t.id}/matches/{tm.id}")
        flash(request, "Result saved." + (" 🏆 The knockout stage is drawn!" if tm.group_no is not None
                                          and tour.knockout_started(t) else ""))
        return redirect(f"{sp.base}/tournaments/{t.id}")

    @router.post("/tournaments/{tid:int}/matches/{mid:int}/reset")
    def match_reset(tid: int, mid: int, request: Request, db: Session = Depends(get_db),
                    user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        tm = _tmatch(t, mid)
        _organizer_only(user, t)
        try:
            sp.reset(db, t, tm)
            flash(request, "Result reset.")
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
        return redirect(f"{sp.base}/tournaments/{t.id}/matches/{tm.id}")

    @router.get("/tournaments/{tid:int}/tv", name=f"{sp.key}_tournament_tv")
    def tv_page(tid: int, request: Request, partial: int = 0, db: Session = Depends(get_db),
                user: models.User = Depends(require_user)):
        """Vollbild für Fernseher/Beamer: Scheiben mit Live-Ständen, Warteschlange, Ergebnisse, Gruppen/Baum."""
        t = _tournament(db, tid)
        bv = tour.board_view(t, limit=8)
        live = sp.live_match_ids(db, [m.id for m in t.matches])
        status = {m.id: sp.live_status(db, m) for _, m in bv["boards"] if m and m.id in live} if sp.live_status else {}
        recent = sorted((m for m in t.matches if m.is_played and not m.bye and m.updated_at),
                        key=lambda m: m.updated_at, reverse=True)[:6]
        return render(request, "tournament/tv_inner.html" if partial else "tournament/tv.html", user=user, sp=sp, t=t,
                      bv=bv, live=live, status=status, recent=recent, cols=tour.columns(t),
                      groups=tour.group_view(t) if t.has_groups else [], match_title=tour.match_title,
                      winner=tour.entry_by_id(t, t.winner_entry_id))

    @router.post("/tournaments/{tid:int}/boards")
    async def boards_update(tid: int, request: Request, db: Session = Depends(get_db),
                            user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        _organizer_only(user, t)
        form = await request.form()
        try:
            tour.set_boards(db, t, read_boards(form))
            n = tour.board_count(t)
            flash(request, f"{n} {sp.board_label.lower()}{'s' if n != 1 else ''} – matches are assigned automatically."
                  if n else f"{sp.board_label}s turned off.")
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
        return redirect(f"{sp.base}/tournaments/{t.id}")

    @router.post("/tournaments/{tid:int}/knockout/reset")
    def knockout_reset(tid: int, request: Request, db: Session = Depends(get_db),
                       user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        _organizer_only(user, t)
        try:
            tour.reset_knockout(db, t)
            flash(request, "Knockout stage removed – group results can be changed again.")
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
        return redirect(f"{sp.base}/tournaments/{t.id}")

    @router.get("/tournaments/{tid:int}/settings", name=f"{sp.key}_league_settings")
    def league_settings(tid: int, request: Request, db: Session = Depends(get_db),
                        user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        _organizer_only(user, t)
        if not t.is_league:
            raise HTTPException(404)
        tsettings = dict(t.settings or {})
        return render(request, "tournament/settings.html", user=user, sp=sp, t=t, active_tab=_tab(t),
                      points=tour.points_rule(t), has_results=any(m.is_played for m in t.matches), tsettings=tsettings,
                      allow_draw_field=bool(sp.league_format_template) and (tsettings.get("mode") or "x01") == "x01")

    @router.post("/tournaments/{tid:int}/settings")
    async def league_settings_save(tid: int, request: Request, db: Session = Depends(get_db),
                                   user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        _organizer_only(user, t)
        if not t.is_league:
            raise HTTPException(404)
        form = await request.form()
        try:
            fmt = sp.read_league_format(form, t) if sp.read_league_format else None
            tour.update_league(db, t, str(form.get("name", "")), read_points(form), fmt)
            flash(request, "League settings saved – the table is updated.")
        except ValueError as e:
            db.rollback()
            flash(request, str(e), "error")
            return redirect(f"{sp.base}/tournaments/{t.id}/settings")
        return redirect(f"{sp.base}/tournaments/{t.id}")

    @router.post("/tournaments/{tid:int}/delete")
    def tournament_delete(tid: int, request: Request, db: Session = Depends(get_db),
                          user: models.User = Depends(require_user)):
        t = _tournament(db, tid)
        _organizer_only(user, t)
        name, kind, back = t.name, "League" if t.is_league else "Tournament", _tab(t)
        db.delete(t)
        db.commit()
        flash(request, f"{kind} “{name}” deleted. Its games stay in the history.")
        return redirect(back)


def read_format(form) -> tuple[int | None, int]:
    """Turnierformat aus dem Formular: (Anzahl Gruppen oder None für reines K.-o./Liga, Qualifikanten pro Gruppe)."""
    if form.get("format") != "groups":
        return None, 2
    try:
        return int(form.get("groups", 2)), int(form.get("advance", 2))
    except ValueError:
        raise tour.TournamentError("Choose the number of groups and how many go through.") from None


def read_league(form) -> int | None:
    """Liga-Runden aus dem Formular: 1 (Hinrunde), 2 (Hin- und Rückrunde) oder None (kein Liga-Format)."""
    if form.get("format") != "league":
        return None
    return 2 if str(form.get("league_rounds", "1")) == "2" else 1


def read_points(form) -> dict:
    """Punkte für Sieg / Unentschieden / Niederlage aus dem Formular (geprüft)."""
    return tour.clean_points({"win": form.get("pts_win"), "draw": form.get("pts_draw"), "loss": form.get("pts_loss")})


def read_boards(form) -> int:
    """Anzahl Scheiben/Tische aus dem Formular (0 = keine automatische Zuordnung)."""
    raw = str(form.get("boards", "0") or "0").strip()
    if not raw.isdigit():
        raise tour.TournamentError("The number of boards must be a whole number.")
    return int(raw)
