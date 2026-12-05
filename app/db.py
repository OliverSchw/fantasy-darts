from collections.abc import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .settings import get_settings


class Base(DeclarativeBase):
    pass


def _make_engine():
    url = get_settings().sqlalchemy_url
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _):  # SQLite prüft Fremdschlüssel nur mit diesem Pragma
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        return eng
    # pool_pre_ping: Verbindungen nach Pause (Neon scale-to-zero, Serverless) prüfen
    return create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=2, pool_recycle=300)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


# Spalten, die nach der ersten Version dazugekommen sind. create_all() legt nur neue Tabellen an,
# fügt aber keine Spalten zu bestehenden hinzu - das passiert hier (idempotent).
ADDED_COLUMNS = [
    ("matches", "scheduled_at", {"sqlite": "DATETIME", "postgresql": "TIMESTAMP WITH TIME ZONE"}),
    ("users", "avatar_version", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("darts_games", "tournament_match_id", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("tournament_entries", "group_no", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("tournament_matches", "group_no", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("tournament_matches", "matchday", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("competitors", "bot_level", {"sqlite": "VARCHAR(10)", "postgresql": "VARCHAR(10)"}),
    ("competitors", "bot_config", {"sqlite": "JSON", "postgresql": "JSON"}),
    ("darts_visits", "double_darts", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("darts_games", "scoring", {"sqlite": "VARCHAR(8)", "postgresql": "VARCHAR(8)"}),
    ("users", "confirm_games", {"sqlite": "BOOLEAN DEFAULT 0", "postgresql": "BOOLEAN DEFAULT FALSE"}),
    ("tournament_matches", "board", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("darts_games", "team_size", {"sqlite": "INTEGER DEFAULT 1", "postgresql": "INTEGER DEFAULT 1"}),
    ("darts_games", "winner_side", {"sqlite": "INTEGER", "postgresql": "INTEGER"}),
    ("darts_games", "mode", {"sqlite": "VARCHAR(12) DEFAULT 'x01'", "postgresql": "VARCHAR(12) DEFAULT 'x01'"}),
    ("darts_games", "options", {"sqlite": "JSON", "postgresql": "JSON"}),
    ("darts_visits", "throws", {"sqlite": "JSON", "postgresql": "JSON"}),
    ("tournament_matches", "is_draw", {"sqlite": "BOOLEAN DEFAULT 0", "postgresql": "BOOLEAN DEFAULT FALSE"}),
    ("users", "is_scorer", {"sqlite": "BOOLEAN DEFAULT 0", "postgresql": "BOOLEAN DEFAULT FALSE"}),
    ("invites", "created_by_id", {"sqlite": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
                                  "postgresql": "INTEGER REFERENCES users(id) ON DELETE SET NULL"}),
    ("avatars", "full", {"sqlite": "BLOB", "postgresql": "BYTEA"}),
    ("matches", "result_by_id", {"sqlite": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
                                 "postgresql": "INTEGER REFERENCES users(id) ON DELETE SET NULL"}),
]


def migrate(eng=None) -> list[str]:
    eng = eng or engine
    insp = inspect(eng)
    tables = set(insp.get_table_names())
    added = []
    with eng.begin() as conn:
        for table, column, types in ADDED_COLUMNS:
            if table in tables and column not in {c["name"] for c in insp.get_columns(table)}:
                col_type = types.get(eng.dialect.name, "TIMESTAMP")
                # IF NOT EXISTS: auf Vercel starten oft mehrere Instanzen gleichzeitig - die zweite darf
                # nicht abstürzen, weil die erste die Spalte gerade angelegt hat
                if_not = "IF NOT EXISTS " if eng.dialect.name == "postgresql" else ""
                # Namen quotieren: z. B. "full" ist in Postgres ein reserviertes Wort
                q = eng.dialect.identifier_preparer.quote
                conn.execute(text(f"ALTER TABLE {q(table)} ADD COLUMN {if_not}{q(column)} {col_type}"))
                added.append(f"{table}.{column}")
        # Champion Pick ist optional geworden (Bonus 0 = ohne): Pflichtfeld in Postgres aufheben
        if eng.dialect.name == "postgresql" and "teams" in tables:
            col = next((c for c in insp.get_columns("teams") if c["name"] == "champion_pick_id"), None)
            if col is not None and not col["nullable"]:
                conn.execute(text("ALTER TABLE teams ALTER COLUMN champion_pick_id DROP NOT NULL"))
                added.append("teams.champion_pick_id nullable")
    return added


def create_tables(eng=None) -> None:
    from . import models  # noqa: F401  (registriert die Tabellen)
    from sqlalchemy.exc import DBAPIError

    eng = eng or engine
    try:
        Base.metadata.create_all(eng)
    except DBAPIError:
        # Auf Vercel starten oft mehrere Instanzen gleichzeitig: beide sehen eine neue Tabelle als fehlend, die
        # erste legt sie an, die zweite bekommt "already exists" - einfach noch einmal, jetzt ist sie da
        Base.metadata.create_all(eng)
    migrate(eng)
