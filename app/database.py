from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = BASE_DIR / "koinohrista.db"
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
    """Configure SQLite foreign keys and WAL-related pragmas for every connection."""
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.close()


def init_database() -> None:
    """Create all model tables. Safe to call repeatedly."""
    # Importing the models registers every table with SQLAlchemy Base metadata.
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tenant_payments)"))]
        if "utilities_initial_amount" not in cols:
            conn.execute(text("ALTER TABLE tenant_payments ADD COLUMN utilities_initial_amount NUMERIC(10, 2)"))

        cols = [row[1] for row in conn.exec_driver_sql("PRAGMA table_info(apartments)").fetchall()]
        if "includes_utilities" not in cols:
            conn.exec_driver_sql(
                "ALTER TABLE apartments ADD COLUMN includes_utilities BOOLEAN NOT NULL DEFAULT 1"
            )
            conn.exec_driver_sql(
                """
                UPDATE apartments
                SET includes_utilities = (
                    SELECT buildings.includes_utilities
                    FROM buildings
                    WHERE buildings.id = apartments.building_id
                )
                """
            )



def get_db() -> Iterator[Session]:
    """FastAPI database-session dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
