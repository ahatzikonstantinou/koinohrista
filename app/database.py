import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.db.migrations_core import _migrate_open_banking
from app.db.migrations_supplies import _match_utility_supply_name

__all__ = [
    "BASE_DIR",
    "DATABASE_PATH",
    "DATABASE_URL",
    "Base",
    "engine",
    "SessionLocal",
    "configure_sqlite",
    "init_database",
    "get_db",
    "_migrate_open_banking",
    "_match_utility_supply_name",
]


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("KOINOHRISTA_DATA_DIR", str(BASE_DIR)))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_PATH = DATA_DIR / "koinohrista.db"
DATABASE_URL = f"sqlite:///{DATABASE_PATH.as_posix()}"

class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@event.listens_for(Engine, "connect")
def configure_sqlite(connection, _connection_record) -> None:
    """Configure SQLite foreign keys, busy timeout, and WAL-related pragmas for every connection."""
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA busy_timeout=5000;")
    cursor.close()


DEFAULT_METERS = [
    ("Ωρομετρητής", "ώρες", 1),
    ("Υδρόμετρο", "m³", 1),
    ("Θερμιδομετρητής", "kWh", 1),
    ("Μετρητής Ρεύματος", "kWh", 1),
]


def init_database() -> None:
    """Create all model tables cleanly and seed essential defaults. Safe to call repeatedly."""
    # Importing the models registers every table with SQLAlchemy Base metadata.
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        for m_name, unit, uses_r in DEFAULT_METERS:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO meter_types (name, unit_name, uses_readings) "
                    "VALUES (:name, :unit, :uses_r)"
                ),
                {"name": m_name, "unit": unit, "uses_r": uses_r},
            )
        conn.execute(
            text("INSERT OR IGNORE INTO system_settings (key, value) VALUES ('currency', 'EUR')")
        )


def get_db() -> Iterator[Session]:
    """FastAPI database-session dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
