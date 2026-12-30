"""Die Plattform "MÖ Games": welche Bereiche (Unter-Apps) es gibt.

Jeder Bereich hat eine eigene Startadresse, eigene Tabs in der unteren Leiste und optional einen
Admin-Bereich. Konten, Profile, Einladungen und Login teilen sich alle Bereiche.
Ein neuer Bereich wird hier eingetragen - Startseite, Navigation und Admin übernehmen ihn automatisch.
"""

from dataclasses import dataclass, field

PLATFORM_NAME = "MÖ Games"


@dataclass(frozen=True)
class Section:
    key: str
    name: str
    icon: str
    href: str
    tagline: str
    tabs: tuple[tuple[str, str, str], ...] = field(default=())  # (href, icon, label)
    desktop_tabs: tuple[tuple[str, str, str], ...] = field(default=())  # zusätzlich nur in der Desktop-Leiste
    admin_href: str | None = None
    ready: bool = True  # False = auf der Startseite als "kommt bald" gezeigt

    def owns(self, path: str) -> bool:
        return path == self.href or path.startswith(self.href + "/")


SECTIONS: tuple[Section, ...] = (
    Section(
        key="fantasy", name="Fantasy Darts", icon="🏆", href="/fantasy",
        tagline="Build a team for the World Championship and climb the ranking.",
        tabs=(("/fantasy", "🏆", "Ranking"), ("/fantasy/my", "🧩", "My Teams"), ("/fantasy/bracket", "🌳", "Bracket"),
              ("/fantasy/schedule", "📅", "Schedule"), ("/fantasy/players", "🎯", "Players"), ("/fantasy/rules", "📜", "Rules")),
        desktop_tabs=(("/fantasy/insights", "📊", "Insights"),),
        admin_href="/fantasy/admin",
    ),
    Section(
        key="darts", name="Darts", icon="🎯", href="/darts",
        tagline="Play 501 against each other, score on your phone and track your stats.",
        tabs=(("/darts", "🎯", "Play"), ("/darts/games", "🕒", "Games"), ("/darts/tournaments", "🏆", "Tournaments"),
              ("/darts/leagues", "📋", "Leagues"), ("/darts/players", "📈", "Stats")),
    ),
    Section(
        key="beerpong", name="Beer Pong", icon="🍺", href="/beerpong",
        tagline="Count cups live, run tournaments with teams and a bracket.",
        tabs=(("/beerpong", "🍺", "Play"), ("/beerpong/tournaments", "🏆", "Tournaments"),
              ("/beerpong/leagues", "📋", "Leagues"), ("/beerpong/stats", "📈", "Stats")),
    ),
    Section(
        key="doko", name="Doppelkopf", icon="🃏", href="/doko",
        tagline="Play with cards on your phones – or use the score pad with a real deck.",
        tabs=(("/doko", "🃏", "Play"), ("/doko/games", "🕒", "Games"), ("/doko/stats", "📈", "Stats"), ("/doko/rules", "📜", "Scoring")),
    ),
    Section(
        key="tools", name="Tools", icon="🎡", href="/tools",
        tagline="Lucky wheel, team generator, finger picker, dice and more.",
        tabs=(("/tools", "🧰", "All"), ("/tools/wheel", "🎡", "Wheel"), ("/tools/teams", "👥", "Teams"),
              ("/tools/finger", "👆", "Fingers"), ("/tools/dice", "🎲", "Dice")),
        desktop_tabs=(("/tools/order", "🔢", "Order"), ("/tools/coin", "🪙", "Coin"), ("/tools/number", "🔮", "Number")),
    ),
)

# Untere Leiste auf der Startseite und den gemeinsamen Seiten (Account, Profile, Admin)
HOME_TABS: tuple[tuple[str, str, str], ...] = (("/", "🏠", "Home"), ("/account", "👤", "Account"))


def section_for_path(path: str) -> Section | None:
    return next((s for s in SECTIONS if s.ready and s.owns(path)), None)


def tab_active(href: str, path: str, section: Section | None, active: str | None = None) -> bool:
    """Startseite eines Bereichs nur exakt, andere Tabs auch für Unterseiten (z. B. /fantasy/my/new).
    active: eine Seite legt ihren Reiter selbst fest (z. B. Ligen, die unter /tournaments/<id> liegen)."""
    if active:
        return href == active
    if href == "/" or (section and href == section.href):
        return path == href
    return path == href or path.startswith(href + "/") or path.startswith(href + "?")
