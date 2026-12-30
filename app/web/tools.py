"""Tools: Glücksrad, Team-Generator, Finger-Auswahl, Würfel ... - alles läuft im Browser (static/tools.js),
der Server liefert nur die Seiten und die Namen der Mitspieler zum Antippen."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .. import competitors, models
from ..auth import require_user
from ..db import get_db
from .common import render

router = APIRouter(prefix="/tools")

# Schlüssel -> (Icon, Name, Beschreibung); Reihenfolge = Reihenfolge auf der Übersicht
TOOLS = {
    "wheel": ("🎡", "Lucky wheel", "Put in whatever you like and let the wheel decide."),
    "teams": ("👥", "Team generator", "Shuffle everyone into fair teams – and start a tournament with them."),
    "finger": ("👆", "Finger picker", "Everyone puts a finger on the phone, one gets picked."),
    "dice": ("🎲", "Dice", "One to six dice, from 4 to 20 sides."),
    "order": ("🔢", "Random order", "Who goes first, second, third …?"),
    "coin": ("🪙", "Coin flip", "Heads or tails."),
    "number": ("🔮", "Random number", "From … to …, one or several."),
}
NEEDS_NAMES = ("wheel", "teams", "order")


@router.get("")
def tools_home(request: Request, user: models.User = Depends(require_user)):
    return render(request, "tools/home.html", user=user, tools=TOOLS)


@router.get("/{key}")
def tool_page(key: str, request: Request, db: Session = Depends(get_db), user: models.User = Depends(require_user)):
    if key not in TOOLS:
        raise HTTPException(404)
    people = [c.display_name for c in competitors.all_competitors(db)] if key in NEEDS_NAMES else []
    return render(request, f"tools/{key}.html", user=user, tool=TOOLS[key], people=people)
