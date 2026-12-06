"""Kern: Mitglieder verwalten, Einladungslinks und gemeinsamer Einladungscode (für alle Bereiche)."""

import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select

from .. import models
from ..auth import clear_login_failures, hash_password, require_admin, require_scorer
from ..avatars import delete_avatar
from ..config_store import INVITE_KEY, get_setting, invite_code, set_setting
from ..settings import get_settings
from .account import MIN_PASSWORD
from .common import State, flash, get_state, redirect, render

router = APIRouter()


def _invite_lists(state: State) -> tuple[list[models.Invite], list[models.Invite]]:
    invites = state.db.scalars(select(models.Invite).order_by(models.Invite.created_at.desc(),
                                                              models.Invite.id.desc())).all()
    open_ = [i for i in invites if i.used_at is None]
    used = sorted((i for i in invites if i.used_at), key=lambda i: i.used_at, reverse=True)
    return open_, used


@router.post("/admin/invite")
def set_invite(request: Request, action: str = Form(...), code: str = Form(""),
               state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    if action == "generate":
        set_setting(state.db, INVITE_KEY, secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8].lower())
        flash(request, "New invite code created. Old links no longer work.")
    elif action == "set":
        code = code.strip()
        if not 4 <= len(code) <= 40:
            flash(request, "Invite code must be 4-40 characters.", "error")
        else:
            set_setting(state.db, INVITE_KEY, code)
            flash(request, "Invite code saved.")
    elif action == "disable":
        set_setting(state.db, INVITE_KEY, None)
        flash(request, "Self-registration via invite code is off."
              + (" (INVITE_CODE in the environment is still active.)" if get_settings().invite_code else ""))
    return redirect("/admin/users#code")


MAX_OPEN_INVITES = 20  # offene Links pro Scorer (Admins unbegrenzt)


def _new_invite(request: Request, state: State, user: models.User, note: str) -> None:
    note = note.strip()
    if len(note) > 60:
        flash(request, "Note can have at most 60 characters.", "error")
        return
    if not user.is_admin:
        n_open = state.db.scalar(select(func.count()).select_from(models.Invite).where(
            models.Invite.created_by_id == user.id, models.Invite.used_at.is_(None)))
        if n_open >= MAX_OPEN_INVITES:
            flash(request, f"You already have {MAX_OPEN_INVITES} unused links – delete some first.", "error")
            return
    state.db.add(models.Invite(token=secrets.token_urlsafe(12), note=note, created_by_id=user.id))
    state.db.commit()
    flash(request, "Personal invite link created" + (f" for “{note}”." if note else "."))


def _delete_invite(request: Request, state: State, user: models.User, invite_id: int) -> None:
    inv = state.db.get(models.Invite, invite_id)
    # Scorer: nur eigene, noch offene Links. Admins: alles.
    if inv is None or (not user.is_admin and (inv.created_by_id != user.id or inv.used_at is not None)):
        raise HTTPException(404)
    state.db.delete(inv)
    state.db.commit()
    flash(request, "Invite link deleted." if inv.used_at is None else "Entry deleted.")


@router.post("/admin/invites")
def create_invite(request: Request, note: str = Form(""), state: State = Depends(get_state),
                  admin: models.User = Depends(require_admin)):
    _new_invite(request, state, admin, note)
    return redirect("/admin/users#invites")


@router.post("/admin/invites/{invite_id}/delete")
def delete_invite(invite_id: int, request: Request, state: State = Depends(get_state),
                  admin: models.User = Depends(require_admin)):
    _delete_invite(request, state, admin, invite_id)
    return redirect("/admin/users#invites")


# Scorer (und Admins) laden Leute über eigene Einmal-Links ein


@router.get("/invites")
def my_invites(request: Request, mine: int = 0, state: State = Depends(get_state),
               user: models.User = Depends(require_scorer)):
    """Scorer und Admins sehen alle Einladungslinks (wer hat wen eingeladen) - löschen dürfen Scorer nur eigene."""
    q = select(models.Invite).order_by(models.Invite.created_at.desc(), models.Invite.id.desc())
    if mine:
        q = q.where(models.Invite.created_by_id == user.id)
    invites = state.db.scalars(q).all()
    open_ = [i for i in invites if i.used_at is None]
    used = sorted((i for i in invites if i.used_at), key=lambda i: i.used_at, reverse=True)
    return render(request, "invites.html", state, open_invites=open_, used_invites=used, only_mine=bool(mine),
                  max_open=None if user.is_admin else MAX_OPEN_INVITES)


@router.post("/invites")
def create_my_invite(request: Request, note: str = Form(""), state: State = Depends(get_state),
                     user: models.User = Depends(require_scorer)):
    _new_invite(request, state, user, note)
    return redirect("/invites")


@router.post("/invites/{invite_id}/delete")
def delete_my_invite(invite_id: int, request: Request, state: State = Depends(get_state),
                     user: models.User = Depends(require_scorer)):
    _delete_invite(request, state, user, invite_id)
    return redirect("/invites")


@router.get("/admin/users")
def admin_users(request: Request, state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    users = state.db.scalars(select(models.User).order_by(func.lower(models.User.username))).all()
    team_counts = dict(
        state.db.execute(
            select(models.Team.user_id, func.count())
            .where(models.Team.season_id == state.season.id)
            .group_by(models.Team.user_id)
        ).all()
    )
    open_invites, used_invites = _invite_lists(state)
    return render(request, "admin_users.html", state, users=users, team_counts=team_counts,
                  open_invites=open_invites, used_invites=used_invites,
                  invite_note={i.used_by_id: i.note for i in used_invites if i.used_by_id and i.note},
                  invite_code=invite_code(state.db),
                  invite_from_env=bool(get_settings().invite_code) and not get_setting(state.db, INVITE_KEY),
                  badge_icons=BADGE_ICONS)


@router.post("/admin/users")
def create_user(request: Request, username: str = Form(...), password: str = Form(...),
                is_admin: bool = Form(False), is_scorer: bool = Form(False), state: State = Depends(get_state),
                admin: models.User = Depends(require_admin)):
    username = username.strip()
    if not username or len(username) > 40:
        flash(request, "Username must be 1-40 characters.", "error")
    elif len(password) < MIN_PASSWORD:
        flash(request, f"Password must have at least {MIN_PASSWORD} characters.", "error")
    elif state.db.scalar(select(models.User).where(func.lower(models.User.username) == username.lower())):
        flash(request, "Username already exists.", "error")
    else:
        state.db.add(models.User(username=username, password_hash=hash_password(password), is_admin=is_admin,
                                 is_scorer=is_scorer and not is_admin))
        state.db.commit()
        flash(request, f"User “{username}” created.")
    return redirect("/admin/users")


def _other_user(state: State, user_id: int, admin: models.User) -> models.User:
    user = state.db.get(models.User, user_id)
    if user is None:
        raise HTTPException(404)
    if user.id == admin.id:
        raise HTTPException(400, "Not possible for your own account.")
    return user


@router.post("/admin/users/{user_id}/admin")
def toggle_admin(user_id: int, request: Request, state: State = Depends(get_state),
                 admin: models.User = Depends(require_admin)):
    user = _other_user(state, user_id, admin)
    user.is_admin = not user.is_admin
    state.db.commit()
    flash(request, f"“{user.username}” is {'now' if user.is_admin else 'no longer'} an admin.")
    return redirect("/admin/users")


@router.post("/admin/users/{user_id}/scorer")
def toggle_scorer(user_id: int, request: Request, state: State = Depends(get_state),
                  admin: models.User = Depends(require_admin)):
    """Scorer = darf Fantasy-Ergebnisse und die 180er eintragen, sonst nichts (Admins dürfen das sowieso)."""
    user = _other_user(state, user_id, admin)
    user.is_scorer = not user.is_scorer
    state.db.commit()
    flash(request, f"“{user.username}” {'can now enter results' if user.is_scorer else 'is no longer a scorer'}.")
    return redirect("/admin/users")


@router.post("/admin/users/{user_id}/password")
def reset_password(user_id: int, request: Request, password: str = Form(...),
                   state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    user = state.db.get(models.User, user_id)
    if user is None:
        raise HTTPException(404)
    if len(password) < MIN_PASSWORD:
        flash(request, f"Password must have at least {MIN_PASSWORD} characters.", "error")
    else:
        user.password_hash = hash_password(password)
        clear_login_failures(state.db, user.username)  # hebt auch eine Login-Sperre auf
        state.db.commit()
        flash(request, f"Password for “{user.username}” changed.")
    return redirect("/admin/users")


@router.post("/admin/users/{user_id}/avatar/delete")
def delete_user_avatar(user_id: int, request: Request, state: State = Depends(get_state),
                       admin: models.User = Depends(require_admin)):
    user = state.db.get(models.User, user_id)
    if user is None:
        raise HTTPException(404)
    delete_avatar(state.db, user)
    flash(request, f"Profile picture of “{user.username}” removed.")
    return redirect("/admin/users")


@router.post("/admin/users/{user_id}/delete")
def delete_user(user_id: int, request: Request, state: State = Depends(get_state),
                admin: models.User = Depends(require_admin)):
    user = _other_user(state, user_id, admin)
    name = user.username
    state.db.delete(user)
    state.db.commit()
    flash(request, f"User “{name}” and their teams deleted.")
    return redirect("/admin/users")


# ------------------------------------------------------------ Auszeichnungen

BADGE_ICONS = ["⭐", "👑", "🥇", "🥈", "🥉", "🎯", "🍺", "🐶", "🔥", "🎉", "💸"]


@router.post("/admin/users/{user_id}/badges")
def add_badge(user_id: int, request: Request, icon: str = Form("⭐"), label: str = Form(""),
              state: State = Depends(get_state), admin: models.User = Depends(require_admin)):
    user = state.db.get(models.User, user_id)
    if user is None:
        raise HTTPException(404)
    label = " ".join(label.split())[:80]
    if not label:
        flash(request, "Please enter what the award is for, e.g. “Fantasy Darts winner 2026”.", "error")
        return redirect(f"/admin/users#user-{user.id}")
    icon = icon if icon in BADGE_ICONS else BADGE_ICONS[0]
    state.db.add(models.Badge(user_id=user.id, icon=icon, label=label))
    state.db.commit()
    flash(request, f"{icon} “{label}” added for {user.username}.")
    return redirect(f"/admin/users#user-{user.id}")


@router.post("/admin/badges/{badge_id}/delete")
def delete_badge(badge_id: int, request: Request, state: State = Depends(get_state),
                 admin: models.User = Depends(require_admin)):
    badge = state.db.get(models.Badge, badge_id)
    if badge is None:
        raise HTTPException(404)
    uid = badge.user_id
    state.db.delete(badge)
    state.db.commit()
    flash(request, "Award removed.")
    return redirect(f"/admin/users#user-{uid}")
